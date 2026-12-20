"""10BASE-T firmware tests: fw/eth_tx.asm (lane 2), fw/eth_rx.asm + fw/eth_rx_buf.asm (lanes 0 and 1).

The device at the other end is the independent model in models/eth10.py (it checks the half-bit grid, preamble, FCS,
TP_IDL, link pulses).  Payloads are random with a fixed seed.  The chip's link pulse interval is shortened with the
LP_PERIOD / LP_COUNT defines because 16 ms of simulated time takes minutes; the model's interval window is widened
around the shortened value in that one test (and only there).
"""

import os
import random
import re

import cocotb
from cocotb.triggers import Timer

from harness import CLK_PS, Chip, R_SRC0
from metronome.hostiface import eth_tx_zero_region  # the board helper zeroes the same region
from models import eth10
from models.eth10 import (Eth10Receiver, Eth10Transmitter, append_fcs, eth_fcs, parse_udp_frame, udp_frame)

TX, RXA, RXB = 2, 0, 1  # lanes
HERE = os.path.dirname(os.path.abspath(__file__))
FW = os.path.join(os.path.dirname(HERE), "fw")
SEED = 0xE10


def payload(rng, n):
    return bytes(rng.randrange(256) for _ in range(n))


async def new_chip(dut):
    c = Chip(dut)
    c.spi_div = 8  # fastest legal SPI keeps the simulation short
    await c.start()
    return c


async def setup_tx(c, **defines):
    await c.load_asm(TX, "eth_tx.asm", reset=True, **defines)
    # Host interface of eth_tx.asm: the frame buffer (words BUF+4 .. 511) starts out zero. The send loop prefetches the
    # word after the one it is sending, so at the end of a frame it reads the word after the image; the lane cannot
    # be written by the host while it runs, so that word has to be zero from the load (SRAM powers up random).
    await c.zero_mem(TX, *eth_tx_zero_region(defines.get("BUF", 128)))
    await c.route_out("uo2", TX, "d0")
    await c.route_out("uo3", TX, "d1")
    await c.run(TX)


async def setup_rx(c, **defines):
    await c.load_asm(RXB, "eth_rx_buf.asm", reset=True, **defines)
    await c.load_asm(RXA, "eth_rx.asm", reset=True)
    await c.route_in(RXA, i0="ui3")
    await c.write(R_SRC0, 0x40)  # lane 1 is fed by lane 0 (value 4+0 in bits 6:4), lane 0 by the host
    await c.run(RXB)
    await c.run(RXA)
    await c.cycles(200)  # the firmware needs about 40 cycles to reach its first wait


def tx_capacity(buf=128):
    """Largest frame (bytes from the host, without FCS) eth_tx.asm can hold."""
    return 2 * (510 - (buf + 4))


async def tx_frame(c, rx, frame, timeout_us=8000):
    task = cocotb.start_soon(rx.recv_frame(timeout_us=timeout_us))
    await c.send(TX, frame, tag_last=True)
    return await task


async def rx_frame(c, timeout_us=20000):
    """Reads one report from lane B: returns (status, payload)."""
    hdr = await c.recv_tagged(RXB, 3, timeout_us)
    status, ln = hdr[0][1], hdr[1][1] | hdr[2][1] << 8
    assert hdr[0][0] == 0 and hdr[1][0] == 0 and hdr[2][0] == (1 if ln == 0 else 0), f"header tags {hdr}"
    body = []
    if 0 < ln <= 100:
        body = await c.recv_tagged(RXB, ln, timeout_us)
    elif ln:  # long frame: bulk read, then check the tag of the last byte only
        body = [(0, b) for b in await c.recv(RXB, ln - 1, timeout_us)] if ln > 1 else []
        body += await c.recv_tagged(RXB, 1, timeout_us)
    assert all(t == 0 for t, _ in body[:-1]) and (not body or body[-1][0] == 1), "tag must mark only the last byte"
    return status, bytes(b for _, b in body)


# ---------------------------------------------------------------------------------------------------- transmit

@cocotb.test()
async def test_tx_frames(dut):
    """Minimum, padded, odd length and largest frame; every half bit on the grid, no LATE."""
    c = await new_chip(dut)
    await setup_tx(c)
    rng = random.Random(SEED)
    rx = Eth10Receiver(c, "uo2", "uo3")
    cap = tx_capacity()
    cases = [("minimum 60", 60), ("padded 20", 20), ("odd 61", 61), ("odd 99", 99), ("two bytes", 2),
             ("largest %d" % cap, cap)]
    for name, n in cases:
        data = payload(rng, n)
        got = await tx_frame(c, rx, data)
        exp = data + bytes(max(0, 60 - n))
        assert got == exp, f"{name}: frame differs ({len(got)} vs {len(exp)} bytes)"
        assert rx.last_fcs == eth_fcs(exp)
        assert 250_000 <= rx.last_tp_idl_ps <= 400_000, f"TP_IDL {rx.last_tp_idl_ps} ps"
        await c.check_no_late()
        dut._log.info("TX %-12s ok, max edge deviation %.2f ns, rate error %.1f ppm, TP_IDL %.0f ns",
                      name, rx.last_max_dev_ps / 1e3, rx.last_ppm, rx.last_tp_idl_ps / 1e3)
    dut._log.info("TX max deviation over all frames: %.2f ns", rx.max_dev_ns)
    assert rx.max_dev_ns < 1.0
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_tx_never_reads_unwritten_ram(dut):
    """After the very first frame the lane state holds no X: the firmware must not load RAM it never wrote.

    The send loop prefetches the next word; at the last word of a frame that is the word after the image. If nothing
    ever wrote it (first frame after power-up) the lane loads RAM contents that are random on silicon (X in simulation)
    into r3 and the OSR. No pin depends on them, but a gate-level run can pass the X on to a pin (it did, on one mapping
    of the logic), and 'no pin depends on it' should not rest on that. Later frames hide it: their buffer is already
    written by earlier ones, so this test is about the first."""
    c = await new_chip(dut)
    await setup_tx(c)
    rx = Eth10Receiver(c, "uo2", "uo3")
    frame = payload(random.Random(SEED + 12), 60)
    got = await tx_frame(c, rx, frame)
    assert got == frame
    await c.cycles(2000)
    await c.check_lane_state_known(TX)


@cocotb.test()
async def test_tx_back_to_back(dut):
    """Two queued frames, and a third one: gap between frames at least 9.6 us."""
    c = await new_chip(dut)
    await setup_tx(c)
    rng = random.Random(SEED + 1)
    rx = Eth10Receiver(c, "uo2", "uo3")
    events = []  # (time ps, differential level)

    async def monitor():
        from cocotb.simtime import get_sim_time
        while True:
            await c.pin_change("uo2", "uo3")
            events.append((get_sim_time("ps"), c.pin("uo2") - c.pin("uo3")))

    mon = cocotb.start_soon(monitor())
    frames = [payload(rng, 60), payload(rng, 75), payload(rng, 60)]

    async def host():
        for f in frames:
            await c.send(TX, f, tag_last=True)

    h = cocotb.start_soon(host())
    got = []
    for _ in frames:
        got.append(await rx.recv_frame(timeout_us=4000))
    await h
    mon.cancel()
    assert got == [f + bytes(max(0, 60 - len(f))) for f in frames]
    # uo2 and uo3 are separate nets: in a zero-delay gate-level run one can move a delta cycle before the other, which
    # shows as a differential 0 of zero duration. Only the settled level at each instant counts.
    settled = {}
    for t, lvl in events:
        settled[t] = lvl
    events = sorted(settled.items())
    gaps = [events[i + 1][0] - events[i][0] for i in range(len(events) - 1) if events[i][1] == 0]
    assert len(gaps) >= 2
    dut._log.info("inter-frame gaps: %s us", ["%.2f" % (g / 1e6) for g in gaps])
    assert all(g >= 9_600_000 for g in gaps), gaps
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_tx_largest_default_buffer(dut):
    """The README's 756-byte transmit limit is the default build (BUF 128): that frame is sent, one byte more is dropped."""
    c = await new_chip(dut)
    await setup_tx(c)
    rng = random.Random(SEED + 11)
    rx = Eth10Receiver(c, "uo2", "uo3")
    cap = tx_capacity()
    assert cap == 756, cap
    data = payload(rng, cap)
    assert await tx_frame(c, rx, data) == data
    await c.send(TX, payload(rng, cap + 1), tag_last=True)
    await rx.expect_no_activity(300)
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_tx_overflow_and_recovery(dut):
    """A frame that does not fit the buffer is dropped completely; the next one is sent."""
    c = await new_chip(dut)
    await setup_tx(c, BUF=400)
    rng = random.Random(SEED + 2)
    rx = Eth10Receiver(c, "uo2", "uo3")
    cap = tx_capacity(400)
    data = payload(rng, cap)
    assert await tx_frame(c, rx, data) == data
    await c.send(TX, payload(rng, cap + 1), tag_last=True)
    await rx.expect_no_activity(300)
    data = payload(rng, 70)
    assert await tx_frame(c, rx, data) == data
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_tx_link_pulses(dut):
    """Link pulses while idle, with the interval shortened by defines; default interval checked statically."""
    src = open(os.path.join(FW, "eth_tx.asm"), encoding="utf-8").read()
    per = int(re.search(r"^\.equ\s+LP_PERIOD\s+(\d+)", src, re.M).group(1))
    cnt = int(re.search(r"^\.equ\s+LP_COUNT\s+(\d+)", src, re.M).group(1))
    assert per * cnt == 960_000, "default interval must be 16 ms at 60 MHz"

    c = await new_chip(dut)
    lpp, lpc = 60, 20  # 1200 cycles = 20 us
    await setup_tx(c, LP_PERIOD=lpp, LP_COUNT=lpc)
    rx = Eth10Receiver(c, "uo2", "uo3")
    exp = lpp * lpc * CLK_PS
    save = eth10.LP_INT_MIN_PS, eth10.LP_INT_MAX_PS
    eth10.LP_INT_MIN_PS, eth10.LP_INT_MAX_PS = int(exp * 0.9), int(exp * 1.1)
    try:
        widths = [await rx.wait_link_pulse(timeout_us=100) for _ in range(4)]
        assert all(80 <= w <= 120 for w in widths), widths
        iv = [rx.link_pulses[i + 1][0] - rx.link_pulses[i][0] for i in range(len(rx.link_pulses) - 1)]
        dut._log.info("link pulse widths %s ns, intervals %s us (expected %.2f)", widths,
                      ["%.3f" % (x / 1e6) for x in iv], exp / 1e6)
        assert all(abs(x - exp) < 2 * CLK_PS for x in iv), iv
        # a frame in between, then pulses resume
        data = payload(random.Random(SEED + 3), 64)
        task = cocotb.start_soon(rx.recv_frame(timeout_us=2000))
        await c.send(TX, data, tag_last=True)
        assert await task == data
        eth10.LP_INT_MIN_PS = 0
        eth10.LP_INT_MAX_PS = int(10 * exp)
        await rx.wait_link_pulse(timeout_us=200)
        await c.check_no_late()
    finally:
        eth10.LP_INT_MIN_PS, eth10.LP_INT_MAX_PS = save
    await c.check_ran_lanes_known()


# ---------------------------------------------------------------------------------------------------- receive

@cocotb.test()
async def test_rx_frames(dut):
    """Minimum, odd and largest frames, with clock offsets and jitter."""
    c = await new_chip(dut)
    await setup_rx(c)
    rng = random.Random(SEED + 4)
    cases = [(60, 0, 0), (61, 100, 3), (64, -100, 3), (77, 100, 6), (60, -100, 6), (1, 0, 0), (5, 50, 4)]
    for n, ppm, jit in cases:
        tx = Eth10Transmitter(c, "ui3", "ui4", ppm=ppm, jitter_ns=jit, seed=n)
        data = payload(rng, n)
        await tx.send(data)
        status, got = await rx_frame(c)
        assert (status & 0xF, got) == (1, data), f"n={n} ppm={ppm} jitter={jit}: status {status:#x}, got {len(got)} bytes"
        dut._log.info("RX %3d bytes, %+4d ppm, %d ns jitter ok", n, ppm, jit)
    # largest that fits (800 byte buffer minus the FCS), then one more byte
    tx = Eth10Transmitter(c, "ui3", "ui4", ppm=-100, jitter_ns=3, seed=9)
    cap = 2 * (512 - 112) - 4
    data = payload(rng, cap)
    await tx.send(data)
    status, got = await rx_frame(c)
    assert (status, got) == (1, data), f"largest {cap}: status {status:#x}"
    dut._log.info("RX largest %d ok", cap)
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_rx_overflow(dut):
    """Frame longer than the buffer: delivered truncated and flagged (status bit 3)."""
    c = await new_chip(dut)
    await setup_rx(c, BUF=400)
    rng = random.Random(SEED + 8)
    tx = Eth10Transmitter(c, "ui3", "ui4", ppm=30, jitter_ns=2, seed=3)
    cap = 2 * (512 - 400) - 4
    data = payload(rng, cap)
    await tx.send(data)
    assert await rx_frame(c) == (1, data)
    await tx.send(data + b"\x55")
    status, got = await rx_frame(c)
    assert status == 9 and got == data, f"overflow: status {status:#x}, {len(got)} bytes"
    data = payload(rng, 64)
    await tx.send(data)
    assert await rx_frame(c) == (1, data)
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_rx_jitter_margin(dut):
    """How much edge jitter is tolerated (uniform +-N ns on every edge), at +-100 ppm."""
    c = await new_chip(dut)
    await setup_rx(c)
    rng = random.Random(SEED + 5)
    ok_max = 0
    for jit in (3, 7):
        for ppm in (100, -100):
            tx = Eth10Transmitter(c, "ui3", "ui4", ppm=ppm, jitter_ns=jit, seed=jit * 7 + ppm)
            data = payload(rng, 60)
            await tx.send(data)
            status, got = await rx_frame(c)
            assert (status & 0xF, got) == (1, data), f"jitter +-{jit} ns, {ppm} ppm: status {status:#x}"
        ok_max = jit
    dut._log.info("RX frames ok up to +-%d ns jitter at +-100 ppm", ok_max)
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_rx_bad_fcs_and_link_pulses(dut):
    """A frame with a wrong FCS is delivered and flagged; link pulses are ignored; the next frame is fine."""
    c = await new_chip(dut)
    await setup_rx(c)
    rng = random.Random(SEED + 6)
    tx = Eth10Transmitter(c, "ui3", "ui4")
    for _ in range(3):
        await tx.link_pulse()
        await tx.idle_for(2000)
    data = payload(rng, 80)
    await tx.send(data, bad_fcs=True)
    status, got = await rx_frame(c)
    assert status == 0 and got == data, f"bad FCS: status {status:#x}, {len(got)} bytes"
    await tx.link_pulse()
    await tx.idle_for(5000)
    data = payload(rng, 62)
    await tx.send(data)
    status, got = await rx_frame(c)
    assert status == 1 and got == data
    # short preamble (3 bytes) is still accepted
    data = payload(rng, 64)
    await tx.send(data, preamble_bytes=3)
    status, got = await rx_frame(c)
    assert status == 1 and got == data
    await tx.idle_for(2000)
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_rx_udp(dut):
    c = await new_chip(dut)
    await setup_rx(c)
    msg = b"Hello from a 10BASE-T programmable protocol chip! " * 3
    frame = udp_frame("02:00:00:00:00:01", "02:00:00:00:00:02", "192.168.1.10", "192.168.1.20", 4242, 5005, msg, ident=7)
    tx = Eth10Transmitter(c, "ui3", "ui4", ppm=60, jitter_ns=2)
    await tx.send(frame)
    status, got = await rx_frame(c)
    assert status == 1
    info = parse_udp_frame(got)
    assert info["payload"] == msg and info["dport"] == 5005 and info["sport"] == 4242
    dut._log.info("UDP packet of %d bytes received, payload ok", len(got))
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_tx_to_rx_loop(dut):
    """TX lane drives uio0, RX lane listens to uio0 on the same chip, and the model watches the TX pair too."""
    c = await new_chip(dut)
    await setup_rx(c)
    await setup_tx(c)
    await c.route_out("uio0", TX, "d0")
    await c.route_in(RXA, i0="uio0")
    rx = Eth10Receiver(c, "uo2", "uo3")
    rng = random.Random(SEED + 7)
    for n in (60, 33, 61, 120):
        data = payload(rng, n)
        task = cocotb.start_soon(rx.recv_frame(timeout_us=6000))
        await c.send(TX, data, tag_last=True)
        assert await task == data + bytes(max(0, 60 - n))
        status, got = await rx_frame(c)
        assert status == 1 and got == data + bytes(max(0, 60 - n)), f"loop {n}: status {status:#x}"
        dut._log.info("loop %3d bytes ok", n)
    await c.check_no_late()
    await c.check_ran_lanes_known()
