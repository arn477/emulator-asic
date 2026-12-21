"""SPI firmware tests: fw/spi_ctrl.asm, fw/spi_target.asm, fw/qspi_read.asm against the independent SPI models."""

import random

import cocotb

from harness import Chip, CLK_PS
from models.spi import SpiController, SpiFlash, SpiTarget

# Pin plan. Chip as controller with a generic device: SCK, CS_n, MOSI outputs on uo pins, MISO on ui3.
SCK, CSN, MOSI, MISO = "uo2", "uo3", "uo4", "ui3"
# Chip as controller with a flash: IO0..IO3 on uio0..3
IO = ["uio0", "uio1", "uio2", "uio3"]
# Chip as target: SCK, MOSI, CS_n inputs on ui3..5, MISO output on uo2.
T_SCK, T_MOSI, T_CSN, T_MISO = "ui3", "ui4", "ui5", "uo2"


async def new_chip(dut):
    c = Chip(dut)
    await c.start()
    return c


async def fresh_lane(c):
    await c.stop(0)
    await c.reset_lanes(0)


def rand_bytes(seed, n):
    rng = random.Random(seed)
    return [rng.randrange(256) for _ in range(n)]


class DataMismatch(AssertionError):
    """A transfer that completed (every byte arrived, in time) with the wrong values: what the documented rate and
    setup limits look like. A timeout or a setup failure is a different exception and never counts as one."""

    def __init__(self, msg, got, want):
        super().__init__(msg)
        self.got, self.want = got, want


async def recv_frame(c, n, lane=0, poll=20, timeout_us=1000):
    """Reads n bytes, in bulk, tags only for the last one (that is where the frame protocol puts it)."""
    first = await c.recv(lane, n - 1, poll=poll, timeout_us=timeout_us) if n > 1 else []
    last = await c.recv_tagged(lane, 1, poll=poll, timeout_us=timeout_us)
    return [(0, b) for b in first] + last


def frame_timeout_us(n, hz):
    """Time allowed for n bytes at hz: 16 half periods a byte, half as much again, plus 500 us for the host port, at least 1 ms."""
    return max(1000, int(n * 16 * 1e6 / (2 * hz) * 1.5) + 500)


async def ctrl_frame(c, data, lane=0, poll=20, timeout_us=1000):
    """Sends one frame through spi_ctrl (CS_n framed by the tag on the last byte), in chunks of 8 so the
    8-entry FIFOs never block each other. Returns [(tag, byte)] received."""
    got = []
    for i in range(0, len(data), 8):
        chunk = data[i:i + 8]
        await c.send(lane, chunk, tag_last=(i + 8 >= len(data)))
        got += await recv_frame(c, len(chunk), lane, poll, timeout_us)
    return got


def check_half_periods(tgt, hz, what="", upper=False):
    """Every high and every low phase of SCK the target model saw (frame edges and byte boundaries alike) lasts at least
    the configured half period, to the clock cycle: a tick grid with a fractional period alternates between the cycle
    counts just below and just above the exact value, so the bound is the whole cycles below it.
    upper=True also bounds them from above (only where the host cannot stall the controller): a phase inside a byte is at most
    the half period rounded up, the idle phase at a byte boundary (every 16th phase) at most max(half period rounded up, 11 cycles = the
    fastest path through spi_ctrl.asm; 12 with CPHA=1), the same in all four modes."""
    half_cycles = 30_000_000 / hz            # CLK / (2 * SCK_HZ), clock 60 MHz
    ck = CLK_PS / 1000.0
    floor_ns = int(half_cycles + 1e-9) * ck
    assert tgt.min_high_ns is not None and tgt.min_low_ns is not None, "no SCK phase was measured"
    assert tgt.min_high_ns >= floor_ns - 0.05 and tgt.min_low_ns >= floor_ns - 0.05, \
        f"{what}{hz} Hz: SCK high {tgt.min_high_ns:.1f} ns / low {tgt.min_low_ns:.1f} ns, configured half period {half_cycles * CLK_PS / 1000:.1f} ns"
    # CS_n stays low at least one half period after the last SCK edge of a frame (two with CPHA=1: the tick of hold)
    assert tgt.cs_hold_ns, f"{what}{hz} Hz: no frame end was measured"
    assert min(tgt.cs_hold_ns) >= floor_ns - 0.05, \
        f"{what}{hz} Hz: CS_n high {min(tgt.cs_hold_ns):.1f} ns after the last SCK edge, configured half period {half_cycles * ck:.1f} ns"
    if not upper:
        return
    ceil_cycles = int(half_cycles - 1e-9) + 1
    inner_ns = ceil_cycles * ck + 0.05
    boundary_ns = max(ceil_cycles, 11 + tgt.cpha) * ck + 0.05
    assert any(i % 16 == 0 and i > 0 for i, _ in tgt.phases), f"{what}{hz} Hz: no byte boundary was measured"
    for i, w in tgt.phases:
        edge = i % 16 == 0 and i > 0
        limit = boundary_ns if edge else inner_ns
        assert w <= limit, \
            f"{what}{hz} Hz: SCK phase {i} ({'byte boundary' if edge else 'inside a byte'}) is {w:.1f} ns, limit {limit:.1f} ns " \
            f"(half period {half_cycles * ck:.1f} ns)"


async def ctrl_generic(c, mode, hz, n, seed, frames=1):
    """spi_ctrl against SpiTarget: both directions and the CS_n framing."""
    await fresh_lane(c)
    await c.load_asm(0, "spi_ctrl.asm", MODE=mode, SCK_HZ=hz)
    await c.route_out(SCK, 0, "ck")
    await c.route_out(CSN, 0, "d1")
    await c.route_out(MOSI, 0, "d0")
    await c.route_in(0, i0=MISO)
    reply = rand_bytes(seed + 100, n)
    # Up to 8 bytes the whole first frame is in the TX FIFO before the lane starts, so the host port cannot stall it
    # between bytes (at 7.5 MHz the chip is as fast as the port): every phase can then be bounded from above.
    preload = n <= 8
    if preload:
        await c.send(0, rand_bytes(seed, n), tag_last=True)
    else:
        await c.run(0)
        await c.cycles(100)
    tgt = SpiTarget(c, SCK, MOSI, MISO, CSN, mode=mode, tx_data=reply)
    if preload:
        await c.run(0)
    for frame in range(frames):
        data = rand_bytes(seed + frame, n)
        if preload and frame == 0:
            got = await recv_frame(c, n, 0, 20, frame_timeout_us(n, hz))
        else:
            got = await ctrl_frame(c, data, timeout_us=frame_timeout_us(min(n, 8), hz))
        await tgt.wait_transactions(frame + 1)
        assert tgt.transactions[frame] == data, f"mode {mode} {hz} Hz: target saw {tgt.transactions[frame]} want {data}"
        assert [b for _, b in got] == reply, f"mode {mode} {hz} Hz: chip read {[b for _, b in got]} want {reply}"
        assert [t for t, _ in got] == [0] * (n - 1) + [1], f"tags {got}"
    tgt._task.cancel()
    bnd = [w for i, w in tgt.phases if i % 16 == 0 and i > 0]
    if bnd:
        c.dut._log.info(f"mode {mode} {hz} Hz: byte boundary idle phase {min(bnd):.1f}..{max(bnd):.1f} ns, half period {30e6 / hz * CLK_PS / 1000:.1f} ns, CS_n high {min(tgt.cs_hold_ns):.1f} ns after the last edge")
    check_half_periods(tgt, hz, f"mode {mode} ", upper=preload and frames == 1 and n > 1)
    await c.check_no_late()
    return tgt


@cocotb.test()
async def test_ctrl_modes(dut):
    """All four SPI modes at 1 MHz; 12-byte frames (two chunks, CS_n stays low across them)."""
    c = await new_chip(dut)
    c.spi_div = 8
    for mode in range(4):
        await ctrl_generic(c, mode, 1_000_000, 12, 10 + mode, frames=2 if mode == 0 else 1)


@cocotb.test()
async def test_ctrl_low_rates(dut):
    """Below about 47 kHz the byte boundary is filled by a loop (BR > 510 cycles): every phase still equals the half period."""
    c = await new_chip(dut)
    c.spi_div = 8
    for hz, mode in ((40_000, 0), (20_000, 3), (33_333, 1), (12_345, 2)):
        tgt = await ctrl_generic(c, mode, hz, 3, 27)
        dut._log.info(f"mode {mode} {hz/1e3:.0f} kHz ok: high {tgt.min_high_ns:.1f} low {tgt.min_low_ns:.1f} ns")


@cocotb.test()
async def test_ctrl_switch_between_dly_and_loop(dut):
    """The boundary delay BR is two DLYs up to 510 cycles and a loop above (about 46.8 kHz): BR 509 to 514 at 46.6 to 46.9 kHz,
    every phase exact on both sides, in modes 0 and 1."""
    c = await new_chip(dut)
    c.spi_div = 8
    for hz in (46_900, 46_820, 46_760, 46_700, 46_620, 46_560):     # BR 509, 510, 511, 512, 513, 514
        for mode in (0, 1):
            await ctrl_generic(c, mode, hz, 2, 40 + mode)


@cocotb.test()
async def test_ctrl_rates(dut):
    """SCK rates in every mode. 7.5 MHz (half period 4 cycles) is the fastest that works in all modes."""
    c = await new_chip(dut)
    c.spi_div = 8
    await ctrl_generic(c, 0, 100_000, 3, 29)
    await ctrl_generic(c, 0, 50_000, 3, 28)      # two DLYs fill the boundary up to about 47 kHz
    for hz in (2_500_000, 4_000_000, 5_000_000, 7_500_000):     # 4 MHz: a half period of 7.5 cycles
        for mode in range(4):
            tgt = await ctrl_generic(c, mode, hz, 4, 30 + mode)
            dut._log.info(f"mode {mode} {hz/1e6:.2f} MHz ok: min SCK period {tgt.min_period_ns:.1f} ns, "
                          f"high {tgt.min_high_ns:.1f} low {tgt.min_low_ns:.1f}")


# ------------------------------------------------------------------ chip as controller of a flash

FLASH = bytes(rand_bytes(77, 256))


async def flash_start(c, fw, mode=0, hz=2_000_000, quad=False, **defines):
    await fresh_lane(c)
    await c.load_asm(0, fw, **defines)
    await c.route_out(SCK, 0, "ck")
    await c.route_out(CSN, 0, "d1")
    await c.route_out(IO[0], 0, "d0")
    if quad:
        await c.route_in(0, i0=IO[0], i1=IO[1], i2=IO[2], i3=IO[3])
    else:
        await c.route_in(0, i0=IO[1])
    await c.run(0)
    await c.cycles(100)
    return SpiFlash(c, SCK, CSN, IO[0], IO[1], IO[2], IO[3], mem=FLASH, mode=mode)


@cocotb.test()
async def test_flash_jedec_read(dut):
    """JEDEC id (0x9F) and plain read (0x03) through spi_ctrl, mode 0 and mode 3."""
    c = await new_chip(dut)
    c.spi_div = 8
    for mode, hz in ((0, 4_000_000), (3, 3_000_000)):
        fl = await flash_start(c, "spi_ctrl.asm", mode=mode, MODE=mode, SCK_HZ=hz)
        got = await ctrl_frame(c, [0x9F, 0, 0, 0])
        assert [b for _, b in got][1:] == [0xEF, 0x40, 0x16], f"JEDEC {got}"
        addr = 0x2A
        got = await ctrl_frame(c, [0x03, 0, 0, addr] + [0] * 12)
        assert [b for _, b in got][4:] == list(FLASH[addr:addr + 12]), f"read {got}"
        assert [t for t, _ in got] == [0] * 15 + [1]
        assert (0x03, addr) in fl.core.log
        fl._task.cancel()
        await c.check_no_late()


# ------------------------------------------------------------------ quad read

async def qspi_read(c, hz, addr, count):
    fl = await flash_start(c, "qspi_read.asm", quad=True, SCK_HZ=hz)
    await c.send(0, [addr >> 16 & 255, addr >> 8 & 255, addr & 255, count & 255])
    n = count or 256
    got = await recv_frame(c, n)
    want = [FLASH[(addr + i) % len(FLASH)] for i in range(n)]
    assert [b for _, b in got] == want, f"qspi {hz} Hz addr {addr:#x}: {[b for _, b in got][:16]} want {want[:16]}"
    assert [t for t, _ in got] == [0] * (n - 1) + [1]
    assert (0x6B, addr % len(FLASH)) in fl.core.log
    fl._task.cancel()
    await c.check_no_late()
    return fl


@cocotb.test()
async def test_qspi_read(dut):
    c = await new_chip(dut)
    c.spi_div = 8
    await qspi_read(c, 4_000_000, 0x10, 20)
    await qspi_read(c, 15_000_000, 0xF0, 16)     # half period 2 cycles; wraps around the 256 byte flash
    await qspi_read(c, 1_000_000, 0x00, 0)       # COUNT 0 = 256 bytes


# ------------------------------------------------------------------ chip as target

async def target_case(c, hz, n, seed, queued=None, cs_setup_ns=None):
    await fresh_lane(c)
    await c.load_asm(0, "spi_target.asm")
    await c.route_out(T_MISO, 0, "d0")
    await c.route_in(0, i0=T_SCK, i1=T_MOSI, i2=T_CSN)
    ctl = SpiController(c, T_SCK, T_MOSI, T_MISO, T_CSN, mode=0, hz=hz, cs_setup_ns=cs_setup_ns)
    await c.run(0)
    await c.cycles(100)
    reply = rand_bytes(seed + 100, n if queued is None else queued)
    data = rand_bytes(seed, n)
    if reply:
        await c.send(0, reply)
    rx = await ctl.xfer(data)
    got = await recv_frame(c, n)
    want_rx = (reply + [0xFF] * n)[:n]
    if rx != want_rx:
        raise DataMismatch(f"target {hz} Hz: master read {rx} want {want_rx}", rx, want_rx)
    if [b for _, b in got] != data:
        raise DataMismatch(f"target {hz} Hz: chip got {[b for _, b in got]} want {data}", [b for _, b in got], data)
    assert [t for t, _ in got] == [0] * (n - 1) + [1], f"tags {got}"
    await c.check_no_late()


@cocotb.test()
async def test_target(dut):
    c = await new_chip(dut)
    c.spi_div = 8
    for hz in (100_000, 1_000_000, 2_000_000, 5_000_000):
        await target_case(c, hz, 6, 50, cs_setup_ns=200)
    await target_case(c, 1_000_000, 6, 51, queued=3)       # 0xFF filler when the TX FIFO runs dry
    await target_case(c, 1_000_000, 6, 52, queued=0)


# ------------------------------------------------------------------ chip as controller and target

async def lane_to_lane(c, hz, n, seed, cs_setup=None):
    """spi_ctrl on lane 0 against spi_target on lane 1 through the uio pins (the pin level seen by an input is the
    resolved level, so an output routed to a uio pin loops back). Nothing but the firmware gives the target its CS_n
    setup time here, and the first reply byte has bit 7 = 0 so that a MISO read before the target drives it shows."""
    await c.stop(0, 1)
    await c.reset_lanes(0, 1)
    ctrl_defs = {} if cs_setup is None else {"CS_SETUP": cs_setup}
    await c.load_asm(0, "spi_ctrl.asm", SCK_HZ=hz, **ctrl_defs)
    await c.load_asm(1, "spi_target.asm")
    await c.route_out("uio0", 0, "d0")      # MOSI
    await c.route_out("uio1", 0, "d1")      # CS_n
    await c.route_out("uio2", 0, "ck")      # SCK
    await c.route_out("uio3", 1, "d0")      # MISO
    await c.route_in(0, i0="uio3")
    await c.route_in(1, i0="uio2", i1="uio0", i2="uio1")
    miso, mosi = rand_bytes(seed, n), rand_bytes(seed + 1, n)
    miso[0] &= 0x7F
    await c.send(1, miso)
    await c.run(1)
    await c.run(0)
    await c.cycles(100)
    await c.send(0, mosi, tag_last=True)
    got0 = await recv_frame(c, n)
    got1 = await recv_frame(c, n, 1)
    if [b for _, b in got0] != miso:
        raise DataMismatch(f"{hz} Hz: controller read {[b for _, b in got0]} want {miso}", [b for _, b in got0], miso)
    if [b for _, b in got1] != mosi:
        raise DataMismatch(f"{hz} Hz: target read {[b for _, b in got1]} want {mosi}", [b for _, b in got1], mosi)
    await c.check_no_late()


@cocotb.test()
async def test_ctrl_to_target(dut):
    """spi_ctrl against spi_target on two lanes, first byte included (the CS_n setup of spi_ctrl is what lets the
    target present bit 7 in time)."""
    c = await new_chip(dut)
    c.spi_div = 8
    for hz in (1_000_000, 2_500_000):      # lane to lane the delays of both lanes add up: 5 MHz is too fast
        await lane_to_lane(c, hz, 6, 7)


# spi_target.asm (header, "CS setup") needs CS_n low 10 cycles before the master's first MISO sample; spi_ctrl.asm
# samples MISO 3 cycles after the start of its tick grid, which starts CS_SETUP cycles after CS_n falls.
TARGET_CS_SETUP_CYCLES = 10
CTRL_SAMPLE_AFTER_GRID = 3
CS_SETUP_MIN = TARGET_CS_SETUP_CYCLES - CTRL_SAMPLE_AFTER_GRID


@cocotb.test()
async def test_ctrl_cs_setup_lower_bound(dut):
    """The default CS_SETUP of spi_ctrl is not slack to be trimmed: the target needs CS_SETUP + 3 >= 10 cycles, so 7
    works and every value below it makes the first reply byte (bit 7 read from the idle-high MISO) come back wrong."""
    c = await new_chip(dut)
    c.spi_div = 8
    await lane_to_lane(c, 1_000_000, 6, 7, cs_setup=CS_SETUP_MIN)          # at the minimum: transfers
    for cs in (CS_SETUP_MIN - 1, 5):
        try:
            await lane_to_lane(c, 1_000_000, 6, 7, cs_setup=cs)
        except DataMismatch as e:
            # the transfer completed; the only wrong thing is bit 7 of the first reply byte, which the target had not
            # driven yet (MISO still idles high, and the first reply byte of this test has bit 7 = 0)
            assert e.got and e.want and e.got[0] ^ e.want[0] == 0x80, \
                f"CS_SETUP={cs}: expected only bit 7 of the first byte to differ, got {e.got} want {e.want}"
            continue
        raise AssertionError(f"CS_SETUP={cs} (below the minimum {CS_SETUP_MIN}) still transferred: "
                             f"fw/spi_target.asm's 10-cycle CS setup no longer binds, update the header and this test")



# ------------------------------------------------------------------ rate limits stated in the README

async def must_fail(coro, what):
    """The README says this combination fails; if it starts to work, the README (and the firmware header) is stale."""
    try:
        await coro
    except DataMismatch as e:   # only a completed transfer with wrong data; a timeout or setup error propagates
        return str(e)[:160]
    raise AssertionError(f"{what} passed; the limit in README.md and the firmware header is out of date")


@cocotb.test()
async def test_target_6mhz_fails(dut):
    """spi_target needs a half period of 6 cycles or more: 5 MHz (6 cycles) works (test_target), 6 MHz (5 cycles) does not."""
    c = await new_chip(dut)
    c.spi_div = 8
    why = await must_fail(target_case(c, 6_000_000, 8, 60, cs_setup_ns=200), "spi_target at 6 MHz SCK")
    dut._log.info("spi_target at 6 MHz fails as documented: %s", why)


@cocotb.test()
async def test_lane_to_lane_5mhz_fails(dut):
    """Controller lane to target lane: 2.5 MHz works (test_ctrl_to_target), 5 MHz does not, the delays of both add up."""
    c = await new_chip(dut)
    c.spi_div = 8
    why = await must_fail(lane_to_lane(c, 5_000_000, 6, 7), "spi_ctrl to spi_target at 5 MHz SCK")
    dut._log.info("lane to lane at 5 MHz fails as documented: %s", why)
