"""Shared cocotb harness for the Metronome chip (cocotb 2.x).

Everything goes through the real pins (host SPI on ui_in[2:0] / uo_out[1:0]), so the same tests run on
the RTL and on the gate-level netlist. See test/README.md for the API contract.

Pin names: "ui0".."ui7", "uo0".."uo7", "uio0".."uio7".

Pin ownership: one background task (`_bg`) is the only writer of `ui_in` and `uio_in`. SPI, `drive()` and
external models only change state in the Chip object and kick the task. The level of a uio pin as seen by
the chip (and by `pin()`) is resolved from `uio_out`/`uio_oe`, the model drivers and the pull.

The host port is one SPI bus, so tasks that serve different lanes at the same time (test_concurrent.py) share it
transaction by transaction: `_xfer` holds a lock for the whole CS_n frame, and the sequences that need more than one
transaction to be atomic (RUN read-modify-write, memory port address + data) hold their own lock. Single-task tests
never wait on a lock, so they behave exactly as before. `host_stats()` reports how busy the port was.
"""

import os
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.simtime import get_sim_time
from cocotb.triggers import ClockCycles, Edge, Event, First, Lock
from cocotb.types import LogicArray

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CLK_PS = 16666  # 60 MHz rounded to an even number of ps
CLK_PER_US = 60  # clock cycles per microsecond

# Host register addresses (docs/ISA.md section 7). The map lives in sw/metronome/regs.py.
_SW = os.path.join(ROOT, "sw")
if _SW not in sys.path:
    sys.path.insert(0, _SW)
from metronome import regs as _regs  # noqa: E402

R_ID, R_VERSION, R_RUN, R_LRST = (_regs.addr(n) for n in ("ID", "VERSION", "RUN", "LRST"))
R_FAULT, R_IRQ, R_EVT, R_IRQEN = (_regs.addr(n) for n in ("FAULT", "IRQ", "EVT", "IRQEN"))
R_MEMLANE, R_MEMADRL, R_MEMADRH, R_MEMDATA = (_regs.addr(n) for n in ("MEMLANE", "MEMADRL", "MEMADRH", "MEMDATA"))
R_SRC0, R_SRC1, R_STATE = (_regs.addr(n) for n in ("SRC0", "SRC1", "STATE"))
R_UIOCFG, R_UOCFG, R_INSEL = (_regs.addr(n) for n in ("UIOCFG", "UOCFG", "INSEL01"))


def r_data(n):
    return _regs.addr("DATA", n)


def r_datat(n):
    return _regs.addr("DATAT", n)


def r_level(n):
    return _regs.addr("LEVEL", n)


def r_pc(n):
    return _regs.addr("PC", n)


SLOTS = {"d0": 0, "d1": 1, "d2": 2, "d3": 3, "ck": 4}
IN_CONST = {"0": 13, "1": 14}


def _split(name):
    for kind in ("uio", "ui", "uo"):
        if name.startswith(kind) and name[len(kind):].isdigit():
            i = int(name[len(kind):])
            if 0 <= i <= 7:
                return kind, i
    raise ValueError(f"bad pin name {name!r}")


def _bits(handle):
    """Value of an 8-bit signal as a list, LSB first, of 0, 1 or None (X/Z/U/...)."""
    s = str(handle.value)
    s = s[-8:].rjust(8, "X")
    return [1 if c == "1" else 0 if c == "0" else None for c in reversed(s)]


class VcdRecorder:
    """Minimal VCD writer for a few 1-bit nets (timescale 1 ns)."""

    def __init__(self, path, nets):
        from cocotb.simtime import get_sim_time
        self._now = lambda: round(get_sim_time("ps") / 1000)
        self.nets = dict(nets)
        self.ids = {n: chr(33 + i) for i, n in enumerate(self.nets)}
        self.last = {}
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.f = open(path, "w", encoding="ascii")
        self.f.write("$timescale 1 ns $end\n$scope module tb $end\n")
        for n, i in self.ids.items():
            self.f.write(f"$var wire 1 {i} {n} $end\n")
        self.f.write("$upscope $end\n$enddefinitions $end\n")
        self.t = None

    def sample(self, chip):
        ch = []
        for n, pin in self.nets.items():
            v = chip.pin_raw(pin)
            c = "x" if v is None else str(v)
            if self.last.get(n) != c:
                self.last[n] = c
                ch.append(f"{c}{self.ids[n]}\n")
        if ch:
            t = self._now()
            if self.t is not None and t <= self.t:
                t = self.t + 1 if t < self.t else t  # same ns: merge into the current time stamp
            if t != self.t:
                self.f.write(f"#{t}\n")
                self.t = t
            self.f.writelines(ch)

    def close(self):
        self.f.write(f"#{self._now() + 1}\n")
        self.f.close()


class Chip:
    def __init__(self, dut):
        self.dut = dut
        self.spi_div = 10  # SCK = clk / spi_div (must be >= 8)
        self.cs_gap = 4  # idle clocks after CS_n goes high
        self._spi = {"sck": 0, "mosi": 0, "csn": 1}
        self._ui_drv = {}  # i -> 0/1 for ui3..ui7
        self._uio_drv = {}  # i -> (value, od)
        self._pull = {("ui", i): 0 for i in range(8)}
        self._pull.update({("uio", i): 1 for i in range(8)})
        self._chg = Event()
        self._kick = Event()
        self._insel = [0] * 8  # shadow of INSEL registers (reset value 0)
        self._levels = {}
        self._vcd = None  # VcdRecorder or None (opt-in, see vcd_start)
        self._bus_lock = Lock()  # one CS_n frame on the host SPI port at a time
        self._run_lock = Lock()  # RUN read-modify-write
        self._mem_lock = Lock()  # memory port: MEMLANE, address and data registers are shared by all lanes
        self._host_cycles = 0  # clock cycles the host port was busy (CS_n low until the idle gap has passed)
        self._host_xfers = 0
        self._host_bytes = 0

    # ------------------------------------------------------------------ pins

    def _uio_raw(self, i):
        """Resolved level of uio pin i: 0, 1 or None (unknown). Raises on push-pull contention."""
        oe = _bits(self.dut.uio_oe)[i]
        out = _bits(self.dut.uio_out)[i]
        chip = None  # not driving (oe 0, or oe X/Z which is treated as released)
        if oe == 1:
            chip = out if out is not None else "x"
        mod = self._uio_drv.get(i)
        if chip == "x":
            return None
        if chip is not None and mod is not None:
            v, od = mod
            if v != chip:
                if od:  # open drain 0 wins
                    return 0
                raise AssertionError(f"contention on uio{i}: chip drives {chip}, model drives {v}")
            return chip
        if chip is not None:
            return chip
        if mod is not None:
            return mod[0]
        return self._pull[("uio", i)]

    def pin_raw(self, name):
        """Level 0/1, or None when the chip drives X/Z on it."""
        kind, i = _split(name)
        if kind == "uo":
            return _bits(self.dut.uo_out)[i]
        if kind == "uio":
            return self._uio_raw(i)
        if i < 3:
            return self._spi[("sck", "mosi", "csn")[i]]
        return self._ui_drv.get(i, self._pull[("ui", i)])

    def pin(self, name) -> int:
        """Resolved level of a pin as seen outside the chip. Fails the test on X/Z."""
        v = self.pin_raw(name)
        if v is None:
            raise AssertionError(f"pin {name} is X/Z")
        return v

    def drive(self, name, value, od=False):
        """Drive an external level onto ui3..ui7 or uio0..uio7. value 0, 1 or None (release).
        od=True: open-drain, only 0 has an effect and it wins over the chip's drive."""
        kind, i = _split(name)
        if kind == "uo" or (kind == "ui" and i < 3):
            raise ValueError(f"{name} is an output or owned by the SPI host")
        if value not in (0, 1, None):
            raise ValueError("value must be 0, 1 or None")
        if kind == "ui":
            if value is None:
                self._ui_drv.pop(i, None)
            else:
                self._ui_drv[i] = value
        else:
            if value is None or (od and value == 1):
                self._uio_drv.pop(i, None)
            else:
                self._uio_drv[i] = (value, od)
        self._poke()

    def set_pull(self, name, value):
        kind, i = _split(name)
        if kind == "uo":
            raise ValueError("uo pins have no pull")
        self._pull[(kind, i)] = int(value)
        self._poke()

    async def pin_change(self, *names):
        """Returns the name of a pin when the resolved level of any of them changes."""
        before = {n: self.pin_raw(n) for n in names}
        while True:
            await self._chg.wait()
            for n in names:
                if self.pin_raw(n) != before[n]:
                    return n

    def _poke(self):
        self._kick.set()

    async def _bg(self):
        """The only writer of ui_in and uio_in. Also reports changes of any pin."""
        dut = self.dut
        while True:
            self._write_inputs()
            levels = {f"{k}{i}": self.pin_raw(f"{k}{i}") for i in range(8) for k in ("uo", "uio", "ui")}
            if levels != self._levels:
                self._levels = levels
                if self._vcd:
                    self._vcd.sample(self)
                ev, self._chg = self._chg, Event()
                ev.set()
            kick = self._kick
            await First(dut.uo_out.value_change, dut.uio_out.value_change, dut.uio_oe.value_change, kick.wait())
            if kick.is_set():
                self._kick = Event()

    def _write_inputs(self):
        ui = self._spi["sck"] | self._spi["mosi"] << 1 | self._spi["csn"] << 2
        for i in range(3, 8):
            ui |= self._ui_drv.get(i, self._pull[("ui", i)]) << i
        self.dut.ui_in.value = ui
        chars = []
        for i in reversed(range(8)):
            v = self._uio_raw(i)
            chars.append("X" if v is None else str(v))
        s = "".join(chars)
        self.dut.uio_in.value = int(s, 2) if "X" not in s else LogicArray(s)

    # ------------------------------------------------------- waveform dump

    def vcd_start(self, path, nets):
        """Opt-in: records the resolved level of selected pins (what a logic analyser on the pad would see,
        including open-drain wired-AND and the external models' drive) to a VCD file with 1 ns resolution, for
        scripts/sigrok_check.py. nets: {vcd_name: pin_name}; X/Z is written as x. Call after start()."""
        self._vcd = VcdRecorder(path, nets)
        self._vcd.sample(self)

    def vcd_stop(self):
        if self._vcd:
            self._vcd.close()
            self._vcd = None

    # ------------------------------------------------------------- start up

    async def cycles(self, n):
        if n > 0:
            await ClockCycles(self.dut.clk, n)

    async def start(self):
        dut = self.dut
        self._spi = {"sck": 0, "mosi": 0, "csn": 1}
        self._ui_drv.clear()
        self._uio_drv.clear()
        self._insel = [0] * 8
        dut.ena.value = 1
        dut.rst_n.value = 0
        dut.ui_in.value = 0x04  # CS_n high, before the background task runs
        dut.uio_in.value = 0xFF
        cocotb.start_soon(Clock(dut.clk, CLK_PS, unit="ps").start())
        cocotb.start_soon(self._bg())
        await ClockCycles(dut.clk, 10)
        dut.rst_n.value = 1
        await ClockCycles(dut.clk, 10)

    # ----------------------------------------------------------------- SPI

    def _spi_set(self, **kw):
        self._spi.update(kw)
        self._poke()

    async def _xfer(self, tx):
        """One CS_n-framed transaction, SPI mode 0, MSB first. Returns one MISO byte (or None) per tx byte."""
        async with self._bus_lock:
            return await self._xfer_locked(tx)

    async def _xfer_locked(self, tx):
        half = max(self.spi_div // 2, 4)
        t0 = get_sim_time("ps")
        self._spi_set(csn=0, sck=0, mosi=0)
        await self.cycles(half)
        rx = []
        for byte in tx:
            val = 0
            ok = True
            for k in range(7, -1, -1):
                self._spi_set(sck=0, mosi=(byte >> k) & 1)
                await self.cycles(half)
                m = self.pin_raw("uo0")  # sampled just before the rising edge
                if m is None:
                    ok = False
                else:
                    val = (val << 1) | m
                self._spi_set(sck=1)
                await self.cycles(half)
            self._spi_set(sck=0)
            rx.append(val if ok else None)
        await self.cycles(half)
        self._spi_set(csn=1, mosi=0)
        await self.cycles(self.cs_gap)
        self._host_cycles += round((get_sim_time("ps") - t0) / CLK_PS)
        self._host_xfers += 1
        self._host_bytes += len(tx)
        return rx

    def host_stats(self):
        """Host SPI port use so far: {"xfers", "bytes" (every byte clocked, headers and dummies included), "cycles"
        (clock cycles the port was busy, the idle gap after CS_n included)}."""
        return {"xfers": self._host_xfers, "bytes": self._host_bytes, "cycles": self._host_cycles}

    async def write(self, addr, *data):
        data = [int(b) & 0xFF for b in data]
        await self._xfer([0x80 | (addr & 0x7F)] + data)

    async def read(self, addr, n=1):
        rx = await self._xfer([addr & 0x7F, 0] + [0] * n)
        out = rx[2:]
        if any(b is None for b in out):
            raise AssertionError(f"read of reg 0x{addr:02X} returned X/Z bits: {out}")
        return out

    async def read1(self, addr):
        return (await self.read(addr, 1))[0]

    # -------------------------------------------------------- lane control

    async def _wait_idle(self, lanes, timeout=2000):
        mask = sum(1 << l for l in lanes)
        st = 0
        for _ in range(timeout // 100 + 1):
            st = await self.read1(R_STATE)
            if (st >> 4) & mask == mask:
                return
            await self.cycles(20)
        raise AssertionError(f"lanes {list(lanes)} did not become idle (STATE=0x{st:02X})")

    async def _set_run(self, lanes, on):
        async with self._run_lock:
            cur = await self.read1(R_RUN)
            m = sum(1 << l for l in lanes)
            await self.write(R_RUN, (cur | m) if on else (cur & ~m))

    async def run(self, *lanes):
        await self._set_run(lanes, True)

    async def stop(self, *lanes):
        await self._set_run(lanes, False)

    async def reset_lanes(self, *lanes):
        await self.write(R_LRST, sum(1 << l for l in lanes))
        await self.cycles(4)

    async def _mem_setup(self, lane, addr):
        await self.write(R_MEMLANE, lane)
        await self.write(R_MEMADRL, addr & 0xFF, (addr >> 8) & 1)

    async def load(self, lane, words, base=0, reset=False):
        """Stops the lane and writes its memory (low byte, then high byte of each word)."""
        await self.stop(lane)
        await self._wait_idle([lane])
        data = []
        for w in words:
            data += [w & 0xFF, (w >> 8) & 0xFF]
        async with self._mem_lock:
            await self._mem_setup(lane, base)
            for i in range(0, len(data), 64):  # keep transactions short
                await self.write(R_MEMDATA, *data[i:i + 64])
        if reset:
            await self.reset_lanes(lane)

    async def read_mem(self, lane, n, base=0):
        """Reads n words of a lane's memory (stops the lane first)."""
        await self.stop(lane)
        await self._wait_idle([lane])
        out = []
        left = 2 * n
        async with self._mem_lock:
            await self._mem_setup(lane, base)
            while left:
                k = min(left, 64)
                out += await self.read(R_MEMDATA, k)
                left -= k
        return [out[i] | out[i + 1] << 8 for i in range(0, len(out), 2)]

    async def load_asm(self, lane, path, reset=False, **defines):
        """Assembles fw/<path>, loads it into the lane, returns the Program. Timing violations fail the test."""
        sw = os.path.join(ROOT, "sw")
        if sw not in sys.path:
            sys.path.insert(0, sw)
        from metronome.asm import assemble  # lazy: host-only tests do not need the assembler

        full = path if os.path.isabs(path) or os.path.exists(path) else os.path.join(ROOT, "fw", path)
        with open(full, encoding="utf-8") as f:
            src = f.read()
        prog = assemble(src, defines=defines, filename=full)
        # the same gate as `--strict`: negative slack, unanchored / unbounded `@`, indirect jumps without .targets,
        # stall-capable @out / @in and the other checker warnings all fail
        bad = prog.timing_diagnostics()
        assert not bad, f"timing diagnostics in {path}: " + "; ".join(text for _, text in bad)
        await self.load(lane, prog.words, 0, reset=reset)
        return prog

    # ------------------------------------------------------------ pin config

    @staticmethod
    def _slot(slot):
        return slot if isinstance(slot, int) else SLOTS[slot]

    async def route_out(self, pin, lane, slot, *, invert=False, od=False):
        kind, i = _split(pin)
        if kind == "uio":
            addr = R_UIOCFG + i
        elif kind == "uo" and i >= 2:
            addr = R_UOCFG + (i - 2)
        else:
            raise ValueError(f"cannot route to {pin}")
        cfg = (lane << 3 | self._slot(slot)) | (int(invert) << 5) | (int(od) << 6) | 0x80
        await self.write(addr, cfg)

    @staticmethod
    def _insrc(p):
        if p in IN_CONST:
            return IN_CONST[p]
        kind, i = _split(p)
        if kind == "uio":
            return i
        if kind == "ui" and 3 <= i <= 7:
            return 8 + i - 3
        raise ValueError(f"{p} cannot be a lane input")

    async def route_in(self, lane, i0=None, i1=None, i2=None, i3=None):
        """None leaves an input as it is (the shadow starts at the reset value 0 = uio0)."""
        cur = self._insel
        for k, p in enumerate((i0, i1, i2, i3)):
            if p is not None:
                cur[2 * lane + k // 2] &= ~(0xF << (4 * (k % 2)))
                cur[2 * lane + k // 2] |= self._insrc(p) << (4 * (k % 2))
        await self.write(R_INSEL + 2 * lane, cur[2 * lane], cur[2 * lane + 1])

    # ----------------------------------------------------------------- FIFOs

    async def tx_level(self, lane):
        return (await self.read1(r_level(lane))) & 0xF

    async def rx_level(self, lane):
        return (await self.read1(r_level(lane))) >> 4

    async def send(self, lane, data, tag_last=False):
        """Pushes bytes to the lane's TX FIFO, waiting while it is full."""
        if isinstance(data, int):
            data = [data]
        data = [b & 0xFF for b in data]
        i = 0
        stalls = 0
        while i < len(data):
            room = 8 - await self.tx_level(lane)
            if room <= 0:
                stalls += 1
                assert stalls < 5000, "TX FIFO never drained"
                await self.cycles(50)
                continue
            chunk = data[i:i + room]
            i += len(chunk)
            if tag_last and i == len(data):
                if chunk[:-1]:
                    await self.write(r_data(lane), *chunk[:-1])
                await self.write(r_datat(lane), chunk[-1])
            else:
                await self.write(r_data(lane), *chunk)

    async def recv(self, lane, n, timeout_us=1000, poll=20):
        """Pops n bytes from the lane's RX FIFO. `poll` is the idle time in cycles between two LEVEL reads; tasks that
        share the host port with other lanes use a long one so that polling does not take the whole port."""
        out = []
        deadline = get_sim_time("ps") + timeout_us * 1_000_000
        while len(out) < n:
            k = min(await self.rx_level(lane), n - len(out))
            if k:
                out += await self.read(r_data(lane), k)
                continue
            assert get_sim_time("ps") < deadline, f"recv timeout on lane {lane}: got {len(out)} of {n} bytes"
            await self.cycles(poll)
        return out

    async def recv_tagged(self, lane, n, timeout_us=1000, poll=20):
        out = []
        deadline = get_sim_time("ps") + timeout_us * 1_000_000
        while len(out) < n:
            k = min(await self.rx_level(lane), n - len(out))
            if k:
                for _ in range(k):  # the level was read once: k entries are there
                    tag = (await self.read1(r_datat(lane))) & 1
                    byte = await self.read1(r_data(lane))
                    out.append((tag, byte))
                continue
            assert get_sim_time("ps") < deadline, f"recv_tagged timeout on lane {lane}: got {len(out)} of {n}"
            await self.cycles(poll)
        return out

    async def check_no_late(self):
        f = await self.read1(R_FAULT)
        assert f == 0, f"FAULT = 0x{f:02X} (late [3:0], host TX overflow [7:4])"
