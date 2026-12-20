"""Scenarios for the independent cross-check (scripts/sigrok_check.py): each test runs a firmware against the usual
model, records the resolved pin levels to <XCHECK_OUT>/<name>.vcd (Chip.vcd_start) and the stimulus / expected
transfer to <XCHECK_OUT>/<name>.json. The VCD is then decoded by sigrok's own protocol decoders, which are not
written by us.

Not named test_*.py on purpose: the default `py test/run.py` does not pick it up. Run it with
    py test/run.py xcheck_scenarios            (or: py scripts/sigrok_check.py, which does this and decodes)
Output directory: env XCHECK_OUT (default build/xcheck).
"""

import json
import os
import random

import cocotb

import test_uart
from harness import Chip, ROOT, CLK_PER_US
from models.uart import UartRx, UartTx

OUT = os.environ.get("XCHECK_OUT", os.path.join(ROOT, "build", "xcheck"))


async def start(dut, name, nets):
    os.makedirs(OUT, exist_ok=True)
    c = Chip(dut)
    await c.start()
    c.vcd_start(os.path.join(OUT, name + ".vcd"), nets)
    return c


def finish(c, name, **expect):
    c.vcd_stop()
    with open(os.path.join(OUT, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(expect, f)


# -------------------------------------------------------------------------------------------------------- UART
@cocotb.test()
async def uart_tx(dut):
    """Chip transmits (fw/uart_tx.asm, 115200 8N1) on uo2: bytes the host queued."""
    c = await start(dut, "uart_tx", {"txd": "uo2"})
    data = test_uart.payload(77, 12)
    await test_uart.fresh_lane(c)
    await c.load_asm(0, "uart_tx.asm", BAUD=115200)
    await c.route_out(test_uart.TX_PIN, 0, "d0")
    rx = UartRx(c, test_uart.TX_PIN, 115200)
    await c.run(0)
    await c.send(0, data)
    got = await rx.read(len(data), timeout_us=len(data) * 12 * 1e6 / 115200 + 500)
    assert got == data
    finish(c, "uart_tx", baud=115200, data=data)


@cocotb.test()
async def uart_rx(dut):
    """Chip receives (fw/uart_rx.asm, 115200 8N1) on ui3: bytes the model sends."""
    c = await start(dut, "uart_rx", {"rxd": "ui3"})
    data = test_uart.payload(78, 12)
    tx = await test_uart.rx_start(c, "uart_rx.asm", 115200, BAUD=115200, TRACK=0)
    reader = cocotb.start_soon(c.recv_tagged(0, len(data), timeout_us=len(data) * 10 * 1e6 / 115200 + 500))
    await tx.send(data)
    got = await reader
    assert [b for _, b in got] == data
    finish(c, "uart_rx", baud=115200, data=data)


# -------------------------------------------------------------------------------------------------------- SPI
import test_spi  # noqa: E402
from models.spi import SpiController, SpiTarget  # noqa: E402,F401


async def spi_ctrl_scenario(dut, mode):
    name = f"spi_ctrl_mode{mode}"
    c = await start(dut, name, {"sck": "uo2", "cs": "uo3", "mosi": "uo4", "miso": "ui3"})
    c.spi_div = 8
    n, seed, frames = 6, 10 + mode, 2
    await test_spi.ctrl_generic(c, mode, 1_000_000, n, seed, frames=frames)
    finish(c, name, mode=mode,
           frames=[{"mosi": test_spi.rand_bytes(seed + f, n), "miso": test_spi.rand_bytes(seed + 100, n)}
                   for f in range(frames)])


@cocotb.test()
async def spi_ctrl_mode0(dut):
    await spi_ctrl_scenario(dut, 0)


@cocotb.test()
async def spi_ctrl_mode1(dut):
    await spi_ctrl_scenario(dut, 1)


@cocotb.test()
async def spi_ctrl_mode2(dut):
    await spi_ctrl_scenario(dut, 2)


@cocotb.test()
async def spi_ctrl_mode3(dut):
    await spi_ctrl_scenario(dut, 3)


@cocotb.test()
async def spi_target(dut):
    """Chip is the SPI target (mode 0); the model is the controller."""
    c = await start(dut, "spi_target", {"sck": "ui3", "mosi": "ui4", "cs": "ui5", "miso": "uo2"})
    c.spi_div = 8
    n, seed = 6, 50
    await test_spi.target_case(c, 1_000_000, n, seed, cs_setup_ns=200)
    finish(c, "spi_target", frames=[{"mosi": test_spi.rand_bytes(seed, n),
                                     "miso": test_spi.rand_bytes(seed + 100, n)}])


# -------------------------------------------------------------------------------------------------------- I2C
import test_i2c  # noqa: E402
from models.i2c import I2cChecker, I2cController, I2cEeprom, _Bus  # noqa: E402


class BusLog:
    """What the wire did, as the (cycle-accurate) model bus watcher saw it: START / repeated START / STOP and the
    nine bits of every byte. Turned into [kind, value, acked] items: ["S"], ["Sr"], ["P"], ["B", byte, acked]."""

    def __init__(self, c):
        self.items, self.bits = [], []
        self.bus = _Bus(c, test_i2c.SCL, test_i2c.SDA, I2cChecker(None, False), self._ev)

    def _ev(self, e):
        if e[0] == "start":
            self.items.append(["Sr" if e[1] else "S"])
            self.bits = []
        elif e[0] == "stop":
            self.items.append(["P"])
        elif e[0] == "bit":
            self.bits.append(e[1])
            if len(self.bits) == 9:
                v = int("".join(map(str, self.bits[:8])), 2)
                self.items.append(["B", v, self.bits[8] == 0])
                self.bits = []


async def i2c_ctrl_scenario(dut, speed, stretch_ns):
    name = f"i2c_ctrl_{speed}"
    c = await start(dut, name, {"sda": test_i2c.SDA, "scl": test_i2c.SCL})
    sp = test_i2c.SPEEDS[speed]
    rng = random.Random(0x12C0 + len(speed))
    mem = bytes(rng.randrange(256) for _ in range(256))
    ee = I2cEeprom(c, test_i2c.SCL, test_i2c.SDA, test_i2c.ADDR, mem=mem, mode=sp["mode"])
    log = BusLog(c)
    ctrl = await test_i2c.setup_ctrl(c, sp)

    async def stretch():
        ee.stretch_ps = stretch_ns * 1000

    await test_i2c.scenario(ctrl, test_i2c.RefEeprom(mem), rng, between=stretch)
    await c.cycles(200)
    await c.check_no_late()
    finish(c, name, items=log.items)


@cocotb.test()
async def i2c_ctrl_100k(dut):
    await i2c_ctrl_scenario(dut, "100k", 12000)


@cocotb.test()
async def i2c_ctrl_400k(dut):
    await i2c_ctrl_scenario(dut, "400k", 5000)


@cocotb.test()
async def i2c_ctrl_1M(dut):
    await i2c_ctrl_scenario(dut, "1M", 3000)


async def i2c_target_scenario(dut, speed):
    name = f"i2c_target_{speed}"
    c = await start(dut, name, {"sda": test_i2c.SDA, "scl": test_i2c.SCL})
    sp = test_i2c.SPEEDS[speed]
    rng = random.Random(0x7A60 + len(speed))
    mem = test_i2c.window_mem(rng)
    ctl = I2cController(c, test_i2c.SCL, test_i2c.SDA, mode=sp["mode"], hz=sp["hz"])
    log = BusLog(c)
    await test_i2c.setup_target(c, mem)
    await test_i2c.target_scenario(c, ctl, test_i2c.RefEeprom(mem), rng, full=True)
    await c.cycles(200)
    finish(c, name, items=log.items)


@cocotb.test()
async def i2c_target_100k(dut):
    await i2c_target_scenario(dut, "100k")


@cocotb.test()
async def i2c_target_400k(dut):
    await i2c_target_scenario(dut, "400k")


# -------------------------------------------------------------------------------------------------------- USB
import test_usb  # noqa: E402
from models import usb_ls  # noqa: E402


@cocotb.test()
async def usb_enumeration(dut):
    """Low-speed enumeration, a descriptor read and an interrupt IN poll; D+ = uio0, D- = uio1."""
    c, h = await test_usb.new_chip(dut)
    c.vcd_start(os.path.join(OUT, "usb_enumeration.vcd"), {"dp": "uio0", "dm": "uio1"})
    log = []
    tx, rx = h._tx, h._rx

    async def tx_log(payload):
        p = usb_ls.parse_packet(bytes(payload))
        log.append({"dir": "H", "pid": p.pid, "kind": p.kind, "addr": p.addr, "ep": p.ep, "data": p.data.hex()
                    if p.kind == "data" else ""})
        if p.kind == "data":
            log[-1]["data"] = bytes(payload[1:-2]).hex()
        return await tx(payload)

    async def rx_log(*a, **k):
        p = await rx(*a, **k)
        if p is not None:
            log.append({"dir": "D", "pid": p.pid, "kind": p.kind, "addr": p.addr, "ep": p.ep, "data": p.data.hex()})
        return p

    h._tx, h._rx = tx_log, rx_log
    await h.bus_reset()
    await h.enumerate(addr=5, reset=False)
    await h.control_read(5, 0, test_usb.get_desc(0x81, 0x22, 0, 50), 50)     # HID report descriptor, 7 packets
    await h.control_write_nodata(5, 0, bytes([0, 9, 1, 0, 0, 0, 0, 0]))      # SET_CONFIGURATION
    r = await h.in_(5, 1)                                                     # NAK or a report
    log.append({"dir": "note", "pid": r.pid})
    await c.cycles(600)
    finish(c, "usb_enumeration", packets=log)


# -------------------------------------------------------------------------------------------------------- CAN
import test_can  # noqa: E402
from models.can import CanNode  # noqa: E402,F401


@cocotb.test()
async def can_rx(dut):
    """Model node sends standard, extended and remote frames to the chip, which ACKs (500 kbit/s)."""
    c, node = await test_can.setup(dut, 500000)
    c.vcd_start(os.path.join(OUT, "can_rx.vcd"), {"can": test_can.RX})
    rng = random.Random(1)
    frames = []
    for i in range(10):
        if i % 5 == 4:
            cid, data = rng.randrange(0x7F0) << 18 | rng.randrange(1 << 18), bytes(rng.randrange(256) for _ in range(rng.randrange(1, 9)))
            ack = await node.send(cid, data, ext=True)
            frames.append(dict(id=cid, ext=True, rtr=False, dlc=len(data), data=data.hex(), acked=ack))
        else:
            cid, data = test_can.rnd_frame(rng, ["rand", "zero", "ones", "alt", "rand"][i % 5])
            rtr = i % 7 == 6
            # remote frames with DLC 0: sigrok 0.5.3 mis-decodes RTR frames with DLC > 0 (it still expects data bytes)
            ack = await node.send(cid, b"" if rtr else data, rtr=rtr, dlc=0 if rtr else None)
            frames.append(dict(id=cid, ext=False, rtr=rtr, dlc=0 if rtr else len(data),
                               data="" if rtr else data.hex(), acked=ack))
        await test_can.record(c)
    await c.cycles(2000)
    finish(c, "can_rx", baud=500000, frames=frames)


@cocotb.test()
async def can_tx(dut):
    """Chip transmits standard and remote frames; the model ACKs (500 kbit/s)."""
    c, node = await test_can.setup(dut, 500000)
    c.vcd_start(os.path.join(OUT, "can_tx.vcd"), {"can": test_can.RX})
    rng = random.Random(4)
    frames = []
    for i in range(8):
        cid, data = test_can.rnd_frame(rng, ["rand", "zero", "ones", "alt", "rand"][i % 5])
        rtr = i % 7 == 6
        dlc = len(data)
        if rtr:
            data, dlc = b"", 0      # sigrok 0.5.3 mis-decodes remote frames with DLC > 0
        task = cocotb.start_soon(node.recv(timeout_us=20000))
        await c.send(0, test_can.host_frame(cid, data, rtr, dlc))
        f = await task
        assert f.acked
        await test_can.record(c)
        frames.append(dict(id=cid, ext=False, rtr=rtr, dlc=dlc, data=data.hex(), acked=True))
    await c.cycles(2000)
    finish(c, "can_tx", baud=500000, frames=frames)


# -------------------------------------------------------------------------------------------------------- concurrent
import test_concurrent  # noqa: E402


@cocotb.test()
async def concurrent_nominal(dut):
    """Four protocols at once on four lanes (test_concurrent.nominal_controllers: UART TX 115200, SPI controller
    1 MHz, I2C controller 400 kHz, CAN 500 kbit/s), one capture; sigrok decodes all four decoders from it."""
    log = []
    uart, spi, i2c, can = test_concurrent.nominal_controllers()

    def capture(c):
        nets = {"txd": uart.pin, "sck": spi.pins[0], "cs": spi.pins[1], "mosi": spi.pins[2], "miso": spi.pins[3],
                "sda": test_i2c.SDA, "scl": test_i2c.SCL, "can": can.rx}
        assert (i2c.sda, i2c.scl) == (test_i2c.SDA, test_i2c.SCL)
        c.vcd_start(os.path.join(OUT, "concurrent_nominal.vcd"), nets)
        log.append(BusLog(c))

    c = await test_concurrent.run_set(dut, [uart, spi, i2c, can], "sigrok capture", on_chip=capture)
    await c.cycles(200)
    finish(c, "concurrent_nominal",
           uart=dict(baud=uart.baud, data=uart.sent),
           spi=dict(frames=spi.expected_frames()),
           i2c=dict(items=log[0].items),
           can=dict(baud=can.baud, frames=can.sent))


# -------------------------------------------------------------------------------------------------------- misc
import test_misc  # noqa: E402
import test_debug  # noqa: E402
from models.misc import make_rom  # noqa: E402,F401


@cocotb.test()
async def ps2(dut):
    """Chip as PS/2 host: three scancode bytes from the keyboard model, then the Reset command (0xFF)."""
    c = await test_misc.new_chip(dut)
    dev = await test_misc.ps2_setup(c)
    c.vcd_start(os.path.join(OUT, "ps2.vcd"), {"clk": "uio2", "data": "uio3"})
    rng = random.Random(0x9522)
    data = [0x1C, 0xF0, rng.randrange(256)]
    task = cocotb.start_soon(dev.send(*data))
    got = await c.recv_tagged(0, len(data), timeout_us=3000)
    await task
    assert [b for _, b in got] == data
    task = cocotb.start_soon(dev.handle_command())
    await c.send(0, [0xFF])
    await c.recv_tagged(0, 3, timeout_us=4000)
    await task
    await c.cycles(2000)
    finish(c, "ps2", device_to_host=data, host_to_device=[0xFF], device_reply=[0xFA, 0xAA])


@cocotb.test()
async def onewire(dut):
    """Chip as 1-Wire master: reset/presence, READ ROM (0x33), 8 ROM bytes."""
    c = await test_misc.new_chip(dut)
    dev, rom = await test_misc.ow_setup(c)   # standard 64 us read slots (sigrok rejects slots shorter than 60 us)
    c.vcd_start(os.path.join(OUT, "onewire.vcd"), {"owr": "uio4"})
    await c.send(0, [0x00])
    assert await c.recv_tagged(0, 1, timeout_us=2000) == [(1, 1)]
    await c.send(0, [0x01, 1, 0x33])
    await c.send(0, [0x02, 8])
    got = await c.recv_tagged(0, 8, timeout_us=6000)
    assert bytes(b for _, b in got) == rom
    await c.cycles(2000)
    finish(c, "onewire", command=0x33, rom=rom.hex())


@cocotb.test()
async def ws2812(dut):
    """Chip drives a WS2812 string: 1, 5 and 3 LEDs, random colours."""
    from models.misc import Ws2812Strip
    c = await test_misc.new_chip(dut)
    rng = random.Random(0x2812)
    await c.route_out("uo2", 0, "d0")
    strip = Ws2812Strip(c, "uo2")
    await c.load_asm(0, "ws2812.asm")
    await c.run(0)
    c.vcd_start(os.path.join(OUT, "ws2812.vcd"), {"din": "uo2"})
    sent = []
    for n in (1, 5, 3):
        leds = [tuple(rng.randrange(256) for _ in range(3)) for _ in range(n)]
        await c.send(0, [b for led in leds for b in led], tag_last=True)
        assert await strip.read(timeout_us=400) == leds
        sent.append(leds)
    await c.cycles(2000)
    finish(c, "ws2812", strings=sent, order="GRB")


@cocotb.test()
async def dmx512(dut):
    """Chip is a DMX512 controller (fw/dmx512.asm): one full packet (start code + 512 slots, the length sigrok's decoder
    needs to see the end of a packet) and one short packet that sigrok decodes up to its last slot."""
    import test_dmx512
    from models.dmx512 import DmxReceiver
    os.makedirs(OUT, exist_ok=True)
    c = Chip(dut)
    await c.start()
    rx = await test_dmx512.setup(c)
    await c.cycles(100)                      # the firmware has put the line to MARK; before that the pad is not driven
    c.vcd_start(os.path.join(OUT, "dmx512.vcd"), {"dmx": "uo2"})
    rng = random.Random(0x512)
    packets = [[0x00] + [rng.randrange(256) for _ in range(512)], [0x00] + [rng.randrange(256) for _ in range(5)]]
    # One slot per 50 us from the host, so there is a few us of mark between slots (the firmware's "host is slower"
    # path). sigrok 0.5.3 loses sync on gapless slots (it misses a start edge that falls on the sample it is
    # switching state in); the gapless case is checked by the model in test_dmx512.py instead.
    for p in packets:
        for i, b in enumerate(p):
            await c.send(0, [b], tag_last=(i == len(p) - 1))
            # 130 cycles: an allowance for the SPI write, so the pacing is about 50 us per slot
            await c.cycles((200 if i == 0 else 50) * CLK_PER_US - 130)   # i == 0: the lane is sending BREAK and MAB
    await c.cycles(300 * CLK_PER_US)
    assert [p["slots"] for p in rx.packets()] == packets
    finish(c, "dmx512", packets=packets)


@cocotb.test()
async def jtag(dut):
    """Chip as JTAG host: reset, IDCODE read, an IR scan and a 20 bit DR scan with random data."""
    from models.misc import JtagTap
    c = await test_debug.new_chip(dut)
    dr = {"v": 0xA5A5A}
    regs = {2: (20, lambda: dr["v"], lambda v: dr.update(v=v)), 3: (7, 0x55, None)}
    tap, _ = await test_debug.jtag_setup(c, regs=regs)
    c.vcd_start(os.path.join(OUT, "jtag.vcd"), {"tck": "uo2", "tms": "uo3", "tdi": "uo4", "tdo": "ui3"})
    h = test_debug.JtagHost(c)
    rng = random.Random(0x17A6)
    await h.reset()
    scans = []
    idc = await h.shift_dr(0, 32)
    scans.append(dict(reg="DR", bits=32, tdi=0, tdo=idc))
    ir = await h.shift_ir(2, 4)
    scans.append(dict(reg="IR", bits=4, tdi=2, tdo=ir))
    v1 = rng.getrandbits(20)
    out = await h.shift_dr(v1, 20)
    scans.append(dict(reg="DR", bits=20, tdi=v1, tdo=out))
    assert idc == 0x1BA00477 and out == 0xA5A5A
    await c.cycles(400)
    finish(c, "jtag", scans=scans)


@cocotb.test()
async def swd(dut):
    """Chip as SWD host: line reset + JTAG-to-SWD switch, DPIDR read, CTRL/STAT write and read back."""
    c = await test_debug.new_chip(dut)
    tgt, _ = await test_debug.swd_setup(c)
    c.vcd_start(os.path.join(OUT, "swd.vcd"), {"swclk": "uo2", "swdio": "uio1"})
    h = test_debug.SwdHost(c)
    await h.switch()
    reqs = []
    ack, dpidr, ok = await h.read(0, 0x0)
    reqs.append(dict(apndp=0, rnw=1, addr=0, ack=ack, data=dpidr))
    cs = 0x05A5A5A5
    ack = await h.write(0, 0x4, cs)
    reqs.append(dict(apndp=0, rnw=0, addr=4, ack=ack, data=cs))
    ack, v, ok = await h.read(0, 0x4)
    reqs.append(dict(apndp=0, rnw=1, addr=4, ack=ack, data=v))
    assert dpidr == 0x2BA01477 and v == cs
    await c.cycles(400)
    finish(c, "swd", requests=reqs)
