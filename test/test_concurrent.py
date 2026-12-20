"""Several protocols at the same time, one per lane, each checked by its own independent model.

Every test loads different firmware into the four lanes, routes each lane to its own pins, starts them with one write
to RUN and lets one host task per lane feed and drain that lane's FIFOs. The host tasks share the one SPI port
(`Chip` serialises them transaction by transaction), so the host port, the pin crossbar and the four memories are all
busy at once. The pass criteria are the ones of the single-protocol tests, per lane:

- the data in both directions, compared with what the model sent or expected (UART, SPI, I2C, CAN models of test/models/);
- the timing limits each model enforces on the wire (UART edge error, SPI setup/hold and maximum rate, I2C bus timing
  per speed mode, CAN edge positions), which fail the test inside the model;
- at the end FAULT == 0 (no lane was LATE, no host push into a full TX FIFO) and every FIFO is empty again.

What was run, at which rates, and the host bandwidth arithmetic of the stress tests: docs/VERIFICATION.md section 9.
"""

import random

import cocotb
from cocotb.simtime import get_sim_time
from cocotb.triggers import First, Timer

from harness import Chip, CLK_PER_US, CLK_PS, R_SRC0
from models.can import CanNode
from models.i2c import I2cController, I2cEeprom
from models.spi import SpiController, SpiTarget
from models.uart import UartRx, UartTx, _now_ps, _sleep_until
from test_bridge import watch
from test_can import host_frame, record, rnd_frame, std_rec
from test_i2c import ADDR, SPEEDS, RefEeprom, scenario, setup_ctrl, setup_target, target_scenario, window_mem
from test_spi import recv_frame, rand_bytes
from test_uart import payload


# ----------------------------------------------------------------------------------------------- framework

class Agent:
    """One protocol on one lane: `setup` (serial: firmware, routing, model), `run` (concurrent: host traffic and the
    checks), `summary` (a line for the log)."""

    lane = 0
    poll = 300         # idle cycles between two FIFO level checks of this agent's host task

    @property
    def lanes(self):
        return [self.lane]

    async def setup(self, c):
        raise NotImplementedError

    async def run(self, c):
        raise NotImplementedError

    def summary(self):
        return ""


async def paced(period_us, n, t0):
    """Yields 0..n-1, the i-th no earlier than t0 + i * period_us."""
    for i in range(n):
        await _sleep_until(t0 + int(i * period_us * 1e6))
        yield i


async def join_all(tasks):
    """Waits for every task; the first one that fails ends the test with its own exception."""
    pending = list(tasks)
    while pending:
        await First(*[t.complete for t in pending])
        for t in [t for t in pending if t.done()]:
            t.result()
            pending.remove(t)


async def run_set(dut, agents, name, spi_div=8, on_chip=None):
    """Starts all agents on one chip together, checks every lane at the end and logs the host port use.
    `on_chip(c)` runs once the chip is up, before any agent sets up (the sigrok scenario starts its capture there)."""
    lanes = [lane for a in agents for lane in a.lanes]
    assert sorted(lanes) == sorted(set(lanes)), "one agent per lane"
    c = Chip(dut)
    await c.start()
    c.spi_div = spi_div
    if on_chip:
        on_chip(c)
    for a in agents:
        await a.setup(c)
    await c.run(*lanes)
    await c.cycles(100)
    t0, h0 = _now_ps(), c.host_stats()
    try:
        await join_all([cocotb.start_soon(a.run(c)) for a in agents])
    finally:                         # the port use is the first thing to look at when a lane did not keep up
        span_us = (_now_ps() - t0) / 1e6
        h = c.host_stats()
        busy = (h["cycles"] - h0["cycles"]) / (span_us * CLK_PER_US)
        dut._log.info(f"{name}: {len(lanes)} lanes, {span_us:.0f} us of simulated time, host port busy {100 * busy:.0f} % "
                      f"({h['xfers'] - h0['xfers']} transactions, {h['bytes'] - h0['bytes']} bytes clocked)")
    for a in agents:
        dut._log.info(f"  lane {'+'.join(map(str, a.lanes))}: {a.summary()}")
    await c.check_no_late()          # FAULT: late of any lane, host write to a full TX FIFO
    for lane in range(4):
        tx, rx = await c.tx_level(lane), await c.rx_level(lane)
        assert (tx, rx) == (0, 0), f"lane {lane}: FIFO levels TX {tx} RX {rx} at the end, expected both empty"
    return c


# ----------------------------------------------------------------------------------------------- agents

SPI_MAX_HZ = 7_500_000     # documented limit of spi_ctrl.asm (README): the model fails any SCK period shorter than this.
# (At the byte boundaries of a frame the firmware restarts its tick grid, so the SCK period there is shorter than the
# configured one, e.g. 667 ns at a configured 1 MHz; it never gets below the documented maximum.)

class UartTxAgent(Agent):
    """uart_tx.asm: the host streams bursts of bytes, UartRx decodes the pin (data and edge positions)."""

    def __init__(self, lane, pin, baud, burst, period_us, bursts, seed, tol_pct=4.0):
        self.lane, self.pin, self.baud = lane, pin, baud
        self.burst, self.period_us, self.bursts, self.seed, self.tol_pct = burst, period_us, bursts, seed, tol_pct

    async def setup(self, c):
        await c.load_asm(self.lane, "uart_tx.asm", reset=True, BAUD=self.baud)
        await c.route_out(self.pin, self.lane, "d0")
        self.model = UartRx(c, self.pin, self.baud, tol_pct=self.tol_pct)

    async def run(self, c):
        data = payload(self.seed, self.burst * self.bursts)
        n = len(data)
        t0 = _now_ps()
        reader = cocotb.start_soon(self.model.read(n, timeout_us=2 * self.period_us + 1000))
        async for i in paced(self.period_us, self.bursts, t0):
            await c.send(self.lane, data[i * self.burst:(i + 1) * self.burst])
        got = await reader
        self.model._task.cancel()
        assert got == data, f"UART TX {self.baud}: sent {data} got {got}"
        self.sent = data

    def summary(self):
        return f"UART TX {self.baud} baud on {self.pin}, {self.burst * self.bursts} bytes; {self.model.report()}"


class UartRxAgent(Agent):
    """uart_rx.asm: UartTx sends bursts, the host drains the RX FIFO and checks bytes and tags (0 = no framing error)."""

    def __init__(self, lane, pin, baud, burst, period_us, bursts, seed, poll=300):
        self.lane, self.pin, self.baud = lane, pin, baud
        self.burst, self.period_us, self.bursts, self.seed, self.poll = burst, period_us, bursts, seed, poll

    async def setup(self, c):
        self.model = UartTx(c, self.pin, self.baud)       # drives the idle level before the lane starts
        await c.load_asm(self.lane, "uart_rx.asm", reset=True, BAUD=self.baud)
        await c.route_in(self.lane, i0=self.pin)

    async def run(self, c):
        data = payload(self.seed, self.burst * self.bursts)
        t0 = _now_ps()
        reader = cocotb.start_soon(c.recv_tagged(self.lane, len(data), timeout_us=(self.bursts + 2) * self.period_us + 1000,
                                                 poll=self.poll))
        async for i in paced(self.period_us, self.bursts, t0):
            await self.model.send(data[i * self.burst:(i + 1) * self.burst])
        got = await reader
        assert [b for _, b in got] == data, f"UART RX {self.baud}: sent {data} got {[b for _, b in got]}"
        assert all(t == 0 for t, _ in got), f"framing error tags {got}"

    def summary(self):
        return f"UART RX {self.baud} baud on {self.pin}, {self.burst * self.bursts} bytes, bursts of {self.burst}"


class SpiCtrlAgent(Agent):
    """spi_ctrl.asm against SpiTarget: every frame checked both ways (MOSI as the target saw it, MISO as the host
    read it), the target model enforces setup and hold and a maximum SCK rate."""

    def __init__(self, lane, pins, hz, mode, n, period_us, frames, seed, poll=300):
        self.lane, self.pins, self.hz, self.mode = lane, pins, hz, mode
        self.n, self.period_us, self.frames, self.seed, self.poll = n, period_us, frames, seed, poll

    async def setup(self, c):
        sck, csn, mosi, miso = self.pins
        await c.load_asm(self.lane, "spi_ctrl.asm", reset=True, MODE=self.mode, SCK_HZ=self.hz)
        await c.route_out(sck, self.lane, "ck")
        await c.route_out(csn, self.lane, "d1")
        await c.route_out(mosi, self.lane, "d0")
        await c.route_in(self.lane, i0=miso)
        self.replies = [rand_bytes(self.seed + 100 + f, self.n) for f in range(self.frames)]
        self.model = SpiTarget(c, sck, mosi, miso, csn, mode=self.mode, max_hz=SPI_MAX_HZ,
                               tx_data=self.reply_for)

    def reply_for(self, txn, i, rx):
        """The model asks for byte i of transaction txn (it also asks for the byte after the last one: 0xFF fill)."""
        return self.replies[txn][i] if txn < self.frames and i < self.n else 0xFF

    def expected_frames(self):
        """[{"mosi", "miso"}] per frame, for the sigrok cross-check."""
        return [{"mosi": rand_bytes(self.seed + f, self.n), "miso": self.replies[f]} for f in range(self.frames)]

    async def run(self, c):
        t0 = _now_ps()
        async for f in paced(self.period_us, self.frames, t0):
            data = rand_bytes(self.seed + f, self.n)
            got = []
            for i in range(0, self.n, 8):                    # chunks of 8: the FIFOs hold 8
                chunk = data[i:i + 8]
                await c.send(self.lane, chunk, tag_last=i + 8 >= self.n)
                got += await recv_frame(c, len(chunk), self.lane, self.poll)
            await self.model.wait_transactions(f + 1)
            assert self.model.transactions[f] == data, f"SPI {self.hz} Hz: target saw {self.model.transactions[f]} want {data}"
            assert [b for _, b in got] == self.replies[f], f"SPI {self.hz} Hz: host read {[b for _, b in got]} want {self.replies[f]}"
            assert [t for t, _ in got] == [0] * (self.n - 1) + [1], f"tags {got}"
        assert not self.model.errors, self.model.errors

    def summary(self):
        return (f"SPI controller mode {self.mode} {self.hz / 1e6:g} MHz on {','.join(self.pins)}, {self.frames} frames of "
                f"{self.n} bytes, min SCK period {self.model.min_period_ns:.1f} ns")


class SpiTargetAgent(Agent):
    """spi_target.asm against SpiController (mode 0): the host queues the reply, the model clocks the frame."""

    def __init__(self, lane, pins, hz, n, period_us, frames, seed, poll=300):
        self.lane, self.pins, self.hz = lane, pins, hz
        self.n, self.period_us, self.frames, self.seed, self.poll = n, period_us, frames, seed, poll

    async def setup(self, c):
        sck, mosi, csn, miso = self.pins
        await c.load_asm(self.lane, "spi_target.asm", reset=True)
        await c.route_out(miso, self.lane, "d0")
        await c.route_in(self.lane, i0=sck, i1=mosi, i2=csn)
        self.model = SpiController(c, sck, mosi, miso, csn, mode=0, hz=self.hz, cs_setup_ns=200)

    async def run(self, c):
        t0 = _now_ps()
        async for f in paced(self.period_us, self.frames, t0):
            reply, data = rand_bytes(self.seed + 100 + f, self.n), rand_bytes(self.seed + f, self.n)
            await c.send(self.lane, reply)
            rx = await self.model.xfer(data)
            got = await recv_frame(c, self.n, self.lane, self.poll)
            assert rx == reply, f"SPI target {self.hz} Hz: master read {rx} want {reply}"
            assert [b for _, b in got] == data, f"SPI target {self.hz} Hz: chip got {[b for _, b in got]} want {data}"
            assert [t for t, _ in got] == [0] * (self.n - 1) + [1], f"tags {got}"

    def summary(self):
        return f"SPI target mode 0 {self.hz / 1e6:g} MHz on {','.join(self.pins)}, {self.frames} frames of {self.n} bytes"


class I2cCtrlAgent(Agent):
    """i2c_ctrl.asm against an EEPROM model: the scenario of test_i2c.py (write over a page end, random read, NACK,
    current-address read, clock stretching); the model checks the bus timing of the speed mode."""

    def __init__(self, lane, speed, sda, scl, seed, rounds=1, poll=300):
        self.lane, self.speed, self.sda, self.scl = lane, speed, sda, scl
        self.seed, self.rounds, self.poll = seed, rounds, poll

    async def setup(self, c):
        sp = SPEEDS[self.speed]
        self.rng = random.Random(self.seed)
        mem = bytes(self.rng.randrange(256) for _ in range(256))
        self.model = I2cEeprom(c, self.scl, self.sda, ADDR, mem=mem, mode=sp["mode"])
        self.ref = RefEeprom(mem)
        self.ctrl = await setup_ctrl(c, sp, self.lane, self.sda, self.scl, self.poll)

    async def run(self, c):
        stretch = {"100k": 12000, "400k": 5000, "1M": 3000}[self.speed]

        async def stretch_on():
            self.model.stretch_ps = stretch * 1000

        for _ in range(self.rounds):
            self.model.stretch_ps = 0
            await scenario(self.ctrl, self.ref, self.rng, between=stretch_on)
        assert bytes(self.model.mem) == bytes(self.ref.mem), "EEPROM contents differ from the reference"

    def summary(self):
        return f"I2C controller {self.speed} on {self.sda}/{self.scl}, {self.rounds} scenario(s)"


class I2cTargetAgent(Agent):
    """i2c_target.asm against I2cController (the model checks the chip's bus timing); the target's memory is
    written and read back through the host memory port while the other lanes run."""

    def __init__(self, lane, speed, sda, scl, seed, full=True):
        self.lane, self.speed, self.sda, self.scl, self.seed, self.full = lane, speed, sda, scl, seed, full

    async def setup(self, c):
        sp = SPEEDS[self.speed]
        self.rng = random.Random(self.seed)
        mem = window_mem(self.rng)
        self.ref = RefEeprom(mem)
        self.model = I2cController(c, self.scl, self.sda, mode=sp["mode"], hz=sp["hz"])
        await setup_target(c, mem, self.lane, self.sda, self.scl)

    async def run(self, c):
        await target_scenario(c, self.model, self.ref, self.rng, lane=self.lane, full=self.full)

    def summary(self):
        return f"I2C target {self.speed} on {self.sda}/{self.scl}"


class CanAgent(Agent):
    """can.asm against CanNode: frames both ways, alternating (a bus carries one frame at a time). The chip's own
    frames are checked at the model (ID, DLC, data, ACK) and in the chip's report (0x10); the model's frames are
    checked in the chip's receive records."""

    def __init__(self, lane, tx, rx, baud, frames, seed, ndata=None, max_tx_data=8, poll=300, ppm=0):
        self.lane, self.tx, self.rx, self.baud, self.ppm = lane, tx, rx, baud, ppm
        self.frames, self.seed, self.ndata, self.max_tx_data, self.poll = frames, seed, ndata, max_tx_data, poll

    async def setup(self, c):
        await c.route_out(self.tx, self.lane, "d0")
        await c.route_in(self.lane, i0=self.rx)
        # As test_can.py: with ppm == 0 the model's edge limit is 3 %, with a clock error 7 % (the grid of the model
        # drifts against the chip's edges). At 1 Mbit/s the chip's own edges are up to 2 cycles (3.4 %) off the
        # model's grid even with ppm == 0, alone on the chip too (test_can.tx_frames(dut, 1000000, 0, ...) fails the
        # 3 % limit), so the 1 Mbit/s runs here use the +-0.5 % of test_tx_1m_minus / test_rx_1m_plus.
        self.node = CanNode(c, self.tx, self.rx, self.baud * (1 + self.ppm * 1e-6), tol_pct=3.0 if self.ppm == 0 else 7.0)
        await c.load_asm(self.lane, "can.asm", reset=True, BAUD=self.baud)

    async def run(self, c):
        await c.cycles(60_000_000 // self.baud * 14)      # bus hunt: 11 recessive bits and margin
        rng = random.Random(self.seed)
        self.sent = []        # every frame on the bus, for the sigrok cross-check
        for i in range(self.frames):
            cid, data = rnd_frame(rng, ["rand", "zero", "ones", "alt", "rand"][i % 5])
            if self.ndata is not None:
                data = bytes(rng.randrange(256) for _ in range(self.ndata))
            if i % 2 == 0:                                # model -> chip
                ack = await self.node.send(cid, data)
                assert ack is True, f"CAN frame {i}: not ACKed"
                got = await record(c, 20000, self.lane, self.poll)
                assert got == std_rec(cid, data), f"CAN frame {i}: chip received {got} expected {std_rec(cid, data)}"
                self.node._ptr = len(self.node._t)        # the chip's ACK edge belongs to this frame (as in test_can.py)
                self.sent.append(dict(id=cid, ext=False, rtr=False, dlc=len(data), data=data.hex(), acked=True))
            else:                                         # chip -> model
                data = data[:self.max_tx_data]
                task = cocotb.start_soon(self.node.recv(timeout_us=20000))
                await c.send(self.lane, host_frame(cid, data))
                f = await task
                assert (f.id, f.ext, f.rtr, f.dlc, f.data) == (cid, False, False, len(data), data), f"CAN frame {i}: {f}"
                assert f.acked
                self.sent.append(dict(id=cid, ext=False, rtr=False, dlc=len(data), data=data.hex(), acked=True))
                assert await record(c, 20000, self.lane, self.poll) == [0x10]

    def summary(self):
        return (f"CAN {self.baud // 1000} kbit/s{f' ({self.ppm / 1e4:+g} % clock error)' if self.ppm else ''} on "
                f"{self.tx}/{self.rx}, {self.frames} frames, both directions, max edge error {self.node.max_edge_err_ns:.1f} ns")


# ----------------------------------------------------------------------------------------------- nominal rates

def nominal_controllers():
    return [
        UartTxAgent(0, "uo2", 115200, burst=8, period_us=800, bursts=3, seed=1),
        SpiCtrlAgent(1, ("uo3", "uo4", "uo5", "ui3"), 1_000_000, 0, n=12, period_us=300, frames=6, seed=10),
        I2cCtrlAgent(2, "400k", "uio0", "uio1", seed=20),
        CanAgent(3, "uio2", "uio3", 500_000, frames=6, seed=30),
    ]


@cocotb.test()
async def test_nominal_controllers(dut):
    """UART transmitter 115200, SPI controller 1 MHz, I2C controller 400 kHz, CAN 500 kbit/s, all at once."""
    await run_set(dut, nominal_controllers(), "nominal controllers")


@cocotb.test()
async def test_nominal_targets(dut):
    """UART receiver 115200, SPI target 2 MHz, I2C target 400 kHz, CAN 500 kbit/s, all at once."""
    await run_set(dut, [
        UartRxAgent(0, "ui4", 115200, burst=8, period_us=800, bursts=3, seed=2),
        SpiTargetAgent(1, ("ui5", "ui6", "ui7", "uo2"), 2_000_000, n=6, period_us=300, frames=6, seed=11),
        I2cTargetAgent(2, "400k", "uio0", "uio1", seed=21),
        CanAgent(3, "uio2", "uio3", 500_000, frames=6, seed=31),
    ], "nominal targets")


@cocotb.test()
async def test_nominal_uart_duplex(dut):
    """UART TX and RX at 115200 on two lanes, SPI controller (mode 3, 2 MHz) and I2C controller (100 kHz) beside them."""
    await run_set(dut, [
        UartTxAgent(0, "uo2", 115200, burst=8, period_us=800, bursts=4, seed=3),
        UartRxAgent(1, "ui3", 115200, burst=8, period_us=800, bursts=4, seed=4),
        SpiCtrlAgent(2, ("uo3", "uo4", "uo5", "ui4"), 2_000_000, 3, n=10, period_us=300, frames=8, seed=12),
        I2cCtrlAgent(3, "100k", "uio0", "uio1", seed=22),
    ], "uart duplex")


@cocotb.test()
async def test_four_uarts(dut):
    """Four UARTs at four different rates (two transmit, two receive): every output pin and input of the crossbar
    in use at the same time with unrelated bit clocks."""
    await run_set(dut, [
        UartTxAgent(0, "uo2", 115200, burst=8, period_us=800, bursts=3, seed=5),
        UartTxAgent(1, "uio0", 921600, burst=8, period_us=200, bursts=8, seed=6),
        UartRxAgent(2, "ui3", 230400, burst=8, period_us=400, bursts=4, seed=7),
        UartRxAgent(3, "uio1", 3_000_000, burst=8, period_us=200, bursts=8, seed=8),
    ], "four UARTs")



# ----------------------------------------------------------------------------------------------- stress

# Rates: the fastest documented (README table) for each protocol that the host can still serve. A lane runs its
# frames at the full wire rate; how often a frame starts is set by `period_us`, the host port is shared, so the
# sustained byte rate is limited by it (arithmetic and measured port use: docs/VERIFICATION.md section 9).

@cocotb.test()
async def test_stress_controllers(dut):
    """UART receiver 3 Mbaud, SPI controller 7.5 MHz, I2C controller 1 MHz (fast-mode plus), CAN 1 Mbit/s, all at once,
    the host draining and feeding all four lanes."""
    await run_set(dut, [
        UartRxAgent(0, "ui4", 3_000_000, burst=8, period_us=300, bursts=6, seed=40, poll=600),
        SpiCtrlAgent(1, ("uo3", "uo4", "uo5", "ui3"), 7_500_000, 0, n=8, period_us=150, frames=12, seed=41, poll=600),
        I2cCtrlAgent(2, "1M", "uio0", "uio1", seed=42, rounds=2, poll=900),
        CanAgent(3, "uio2", "uio3", 1_000_000, frames=6, seed=43, ndata=8, max_tx_data=6, poll=600, ppm=-5000),
    ], "stress controllers")


@cocotb.test()
async def test_stress_targets(dut):
    """UART transmitter 3 Mbaud, SPI target 5 MHz, I2C target 1 MHz, CAN 1 Mbit/s, all at once."""
    await run_set(dut, [
        UartTxAgent(0, "uo2", 3_000_000, burst=8, period_us=60, bursts=16, seed=44, tol_pct=5.0),
        SpiTargetAgent(1, ("ui5", "ui6", "ui7", "uo3"), 5_000_000, n=8, period_us=100, frames=12, seed=45, poll=300),
        I2cTargetAgent(2, "1M", "uio0", "uio1", seed=46),
        CanAgent(3, "uio2", "uio3", 1_000_000, frames=6, seed=47, ndata=8, max_tx_data=6, poll=300, ppm=-5000),
    ], "stress targets")


# ----------------------------------------------------------------------------------------------- lane to lane

class BridgeAgent(Agent):
    """bridge_uart_rx.asm on `lane` hands each UART byte to bridge_spi_tx.asm on `lane + 1` through the SRC link (the
    host does nothing per byte); SpiTarget checks the SPI side. As in test_bridge.py the CS_n fall comes less than 12
    cycles after the centre of the last data bit."""

    def __init__(self, lane, baud, sck_hz, n, seed):
        self.lane, self.baud, self.sck_hz, self.n, self.seed = lane, baud, sck_hz, n, seed

    @property
    def lanes(self):
        return [self.lane, self.lane + 1]

    async def setup(self, c):
        a, b = self.lane, self.lane + 1
        self.uart = UartTx(c, "ui3", self.baud)
        await c.route_in(a, i0="ui3")
        await c.route_out("uio0", b, "d0")   # MOSI
        await c.route_out("uio1", b, "d1")   # CS_n
        await c.route_out("uio2", b, "ck")   # SCK
        await c.write(R_SRC0 + b // 2, (4 + a) << (4 * (b % 2)))   # lane b's TX FIFO is fed by lane a (4 + a)
        self.spi = SpiTarget(c, "uio2", "uio0", "uio3", "uio1", mode=0, max_hz=self.sck_hz * 1.05)
        await c.load_asm(a, "bridge_uart_rx.asm", reset=True, BAUD=self.baud)
        await c.load_asm(b, "bridge_spi_tx.asm", reset=True, SCK_HZ=self.sck_hz)

    async def run(self, c):
        await c.cycles(100)
        cs_log = []
        cocotb.start_soon(watch(c, "uio1", cs_log))
        data = payload(self.seed, self.n)
        starts = []
        for b in data:
            starts.append(_now_ps())
            await self.uart.send(b)           # back to back
        await self.spi.wait_transactions(self.n, timeout_us=200)
        assert self.spi.rx_bytes == data, f"SPI got {self.spi.rx_bytes} expected {data}"
        assert [len(t) for t in self.spi.transactions] == [1] * self.n, "one CS_n pulse per byte"
        assert not self.spi.errors, self.spi.errors
        falls = [t for t, v in cs_log if v == 0]
        assert len(falls) == self.n
        lat = [(f - (s + 8.5 * self.uart.bit_ps)) / 1000.0 for f, s in zip(falls, starts)]
        self.lat = (min(lat) / (CLK_PS / 1000), max(lat) / (CLK_PS / 1000))
        assert max(lat) < 12 * CLK_PS / 1000, f"bridge latency {self.lat} cycles"

    def summary(self):
        return (f"UART {self.baud} baud -> link -> SPI {self.sck_hz / 1e6:g} MHz, {self.n} bytes with no host traffic, "
                f"last data bit -> CS_n fall {self.lat[0]:.1f}..{self.lat[1]:.1f} cycles")


class TriggerAgent(Agent):
    """trigger_match.asm on `lane` watches a UART line for 0x5A and signals `lane + 1` (event link), which
    drives a pulse of exactly WIDTH cycles DELAY cycles later (jitter at most 2 cycles against the start bit)."""

    def __init__(self, lane, pin, out, baud, n, seed, delay=100, width=12):
        self.lane, self.pin, self.out, self.baud, self.n, self.seed = lane, pin, out, baud, n, seed
        self.delay, self.width = delay, width

    @property
    def lanes(self):
        return [self.lane, self.lane + 1]

    async def setup(self, c):
        a, b = self.lane, self.lane + 1
        self.uart = UartTx(c, self.pin, self.baud)
        await c.route_in(a, i0=self.pin)
        await c.route_out(self.out, b, "d0")
        await c.load_asm(a, "trigger_match.asm", reset=True, BAUD=self.baud, MATCH=0x5A)
        await c.load_asm(b, "trigger_pulse.asm", reset=True, DELAY=self.delay, WIDTH=self.width)

    async def run(self, c):
        await c.cycles(100)
        log = []
        cocotb.start_soon(watch(c, self.out, log))
        rng = random.Random(self.seed)
        starts = []
        for i in range(self.n):
            b = 0x5A if rng.random() < 0.4 else rng.choice([x for x in range(256) if x != 0x5A])
            await Timer(rng.randrange(0, 4 * CLK_PS), "ps")      # random phase against the chip clock
            t0 = _now_ps()
            await self.uart.send(b)
            if b == 0x5A:
                starts.append(t0)
            await Timer(20, "us")
        rises = [t for t, v in log if v == 1]
        falls = [t for t, v in log if v == 0]
        assert len(rises) == len(starts) and len(falls) == len(rises), f"{len(rises)} pulses for {len(starts)} matches"
        lat = [(r - s) / 1000.0 for r, s in zip(rises, starts)]
        wid = [(f - r) / 1000.0 for r, f in zip(rises, falls)]
        cyc = CLK_PS / 1000.0
        assert all(abs(w - self.width * cyc) < 0.05 for w in wid), f"pulse width must be {self.width} cycles: {wid}"
        self.jitter = (max(lat) - min(lat)) / cyc
        assert self.jitter <= 2, f"trigger-to-pulse jitter {self.jitter} cycles"
        self.pulses = len(rises)

    def summary(self):
        return (f"UART {self.baud} baud match -> event link -> pulse on {self.out}: {self.pulses} pulses of "
                f"{self.width} cycles, jitter {self.jitter:.2f} cycles")


@cocotb.test()
async def test_link_bridge_with_i2c_and_can(dut):
    """The UART to SPI bridge (two lanes, SRC link, no host traffic per byte) beside an I2C controller (400 kHz) and a
    CAN node (500 kbit/s) that keep the host port busy."""
    await run_set(dut, [
        BridgeAgent(0, 921600, 4_000_000, n=48, seed=50),
        I2cCtrlAgent(2, "400k", "uio4", "uio5", seed=51),
        CanAgent(3, "uio6", "uio7", 500_000, frames=6, seed=52),
    ], "bridge + I2C + CAN")


@cocotb.test()
async def test_two_links(dut):
    """Two lane pairs at once: UART to SPI bridge on lanes 0 and 1, UART match to timed pulse trigger on lanes 2 and 3."""
    await run_set(dut, [
        BridgeAgent(0, 921600, 4_000_000, n=32, seed=53),
        TriggerAgent(2, "ui4", "uo2", 460800, n=24, seed=54),
    ], "two links")


# ----------------------------------------------------------------------------------------------- memory port

class SwapAgent(Agent):
    """Reprograms its lane three times through the host memory port (stop, write, read back, reset, restart) while
    the other lanes run, and checks each program on the pin: uart_tx.asm at three bit rates."""

    def __init__(self, lane, pin, bauds, seed):
        self.lane, self.pin, self.bauds, self.seed = lane, pin, bauds, seed

    async def setup(self, c):
        await c.route_out(self.pin, self.lane, "d0")

    async def run(self, c):
        self.words = 0
        for k, baud in enumerate(self.bauds):
            prog = await c.load_asm(self.lane, "uart_tx.asm", reset=True, BAUD=baud)
            back = await c.read_mem(self.lane, len(prog.words))
            assert back == list(prog.words), f"lane {self.lane}: memory read back differs from what was written"
            self.words += len(prog.words)
            model = UartRx(c, self.pin, baud)
            await c.run(self.lane)
            data = payload(self.seed + k, 6)
            reader = cocotb.start_soon(model.read(len(data), timeout_us=2000))
            await c.send(self.lane, data)
            got = await reader
            model._task.cancel()
            assert got == data, f"UART TX {baud}: sent {data} got {got}"
            await c.cycles(2000)

    def summary(self):
        return f"reprogrammed through the memory port at run time ({self.words} words written and read back), UART TX at {self.bauds}"


@cocotb.test()
async def test_reprogram_while_running(dut):
    """The host memory port is shared by all lanes: lane 3 is stopped, rewritten and restarted three times while a
    UART receiver, an SPI controller and a CAN node keep running on lanes 0 to 2."""
    await run_set(dut, [
        UartRxAgent(0, "ui3", 115200, burst=8, period_us=800, bursts=6, seed=60),
        SpiCtrlAgent(1, ("uo3", "uo4", "uo5", "ui4"), 1_000_000, 0, n=8, period_us=300, frames=12, seed=61),
        CanAgent(2, "uio0", "uio1", 500_000, frames=6, seed=62),
        SwapAgent(3, "uo2", (230400, 921600, 3_000_000), seed=63),
    ], "reprogram while running")



# ----------------------------------------------------------------------------------------------- the check has teeth

@cocotb.test()
async def test_starved_lane_loses_data_and_the_others_do_not(dut):
    """Negative control for the data checks. Lane 0 receives a 12-byte burst at 3 Mbaud that the host does not drain
    (the RX FIFO holds 8): the lane stalls on the full FIFO, misses the rest of the burst, and the comparison with what
    was sent fails (a stalled `push` is not a late `@`, so FAULT stays 0: the data check is what catches it). Lanes 1
    and 2, an SPI controller and a UART transmitter running beside it, still pass their checks."""
    c = Chip(dut)
    await c.start()
    c.spi_div = 8
    rx = UartRxAgent(0, "ui4", 3_000_000, burst=12, period_us=100, bursts=1, seed=70)
    spi = SpiCtrlAgent(1, ("uo3", "uo4", "uo5", "ui3"), 2_000_000, 0, n=8, period_us=100, frames=6, seed=71)
    tx = UartTxAgent(2, "uo2", 921600, burst=8, period_us=100, bursts=6, seed=72)
    for a in (rx, spi, tx):
        await a.setup(c)
    await c.run(0, 1, 2)
    await c.cycles(100)
    t = [cocotb.start_soon(spi.run(c)), cocotb.start_soon(tx.run(c))]
    sent = payload(70, 12)
    await rx.model.send(sent)                   # nobody reads lane 0's FIFO meanwhile
    await join_all(t)
    got = []
    for _ in range(20):                         # now drain it until it stays empty
        lvl = await c.rx_level(0)
        got += await c.read(0x10, lvl) if lvl else []
        await c.cycles(2000)
    assert got != sent and got == sent[:len(got)] and len(got) < len(sent), \
        f"expected the burst to be cut short, sent {sent} got {got}"
    await c.check_no_late()
