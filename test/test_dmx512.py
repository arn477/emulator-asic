"""DMX512-A controller firmware (fw/dmx512.asm) against the receiver model in test/models/dmx512.py.

This is the test module of docs/NEW_PROTOCOL.md. The model is written from the standard and does not import
anything from sw/ or fw/. Besides the protocol tests there is a documented negative test: the same firmware at a
bit rate that is too fast for its longest instruction path fails the static timing check, and when it is run
anyway the hardware's sticky LATE flag (FAULT bit 0) is set.
"""

import os

import cocotb

import harness
from harness import Chip, R_FAULT, ROOT
from models.dmx512 import DmxReceiver, check_packet_timing, BIT_PS

LANE = 0
PIN = "uo2"
CYCLE_GRID_PS = 240 * harness.CLK_PS   # 240 cycles of the simulated 60 MHz clock (CLK_PS = 16666 ps, so 3.99984 us, not 4 us)
SLOT_US = 44                      # 11 bits at 4 us
BREAK_MAB_US = 116                # BREAK_US 100 + MAB_US 16 (firmware defaults)


async def new_chip(dut):
    c = Chip(dut)
    await c.start()
    return c


async def setup(c, **defines):
    await c.load_asm(LANE, "dmx512.asm", **defines)
    await c.route_out(PIN, LANE, "d0")
    rx = DmxReceiver(c, PIN)
    await c.run(LANE)
    return rx


def slots(seed, n):
    import random
    rng = random.Random(seed)
    return [rng.randrange(256) for _ in range(n)]


async def send_packet(c, data):
    await c.send(LANE, data, tag_last=True)


async def settle(c, n_slots):
    """Waits until a packet of n_slots slots (start code included) has been sent, plus a little."""
    await c.cycles(int((BREAK_MAB_US + n_slots * SLOT_US + 20) * harness.CLK_PER_US))


@cocotb.test()
async def test_dmx_packets(dut):
    """Short, medium and start-code-only packets back to back. The 3-slot and 1-slot packets are padded by the
    firmware to the 1204 us minimum break-to-break, which the model checks (check_packet_timing)."""
    c = await new_chip(dut)
    rx = await setup(c)
    sent = [[0x00] + slots(1, 2), [0x00] + slots(2, 29), [0xCC], [0x00] + slots(3, 5)]
    for pkt in sent:
        await send_packet(c, pkt)
    await c.cycles(int(2000 * harness.CLK_PER_US))
    pk = rx.packets()
    assert [p["slots"] for p in pk] == sent, [p["slots"] for p in pk]
    errs = check_packet_timing(pk)
    assert not errs, errs
    gaps = [(b["start_ps"] - a["start_ps"]) / 1e6 for a, b in zip(pk, pk[1:])]
    dut._log.info("break %.1f us, MAB %.1f us, break-to-break %s us",
                  pk[0]["break_us"], pk[0]["mab_us"], [round(g, 1) for g in gaps])
    assert all(abs(p["break_us"] - 100) < 0.1 and abs(p["mab_us"] - 16) < 0.1 for p in pk)
    # The firmware's bit time is exactly 240 cycles; the model only enforces the standard's 2 %, so pin the exact
    # grid here: every edge from the first BREAK edge to the end of the start code lies within 50 ns of a multiple of 240 clock cycles.
    t0 = pk[0]["start_ps"]
    window = [t for t, _ in rx.edges if t0 <= t < t0 + (29 + 10.5) * BIT_PS]
    assert len(window) == 4, window                      # break fall and rise, start code fall and rise
    for t in window:
        off = (t - t0) % CYCLE_GRID_PS
        assert min(off, CYCLE_GRID_PS - off) < 50_000, f"edge {off / 1000:.1f} ns off the 240-cycle grid"
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_dmx_long_packet(dut):
    """One packet of 100 slots + start code, host keeping the TX FIFO filled (gapless slots), then a second break.
    (The full 512 slots are in the sigrok scenario, test/xcheck_scenarios.py: 120 s of simulation is too long here.)"""
    c = await new_chip(dut)
    rx = await setup(c)
    data = [0x00] + slots(7, 100)
    await send_packet(c, data)
    await send_packet(c, [0x00, 0x11])
    await c.cycles(int((BREAK_MAB_US * 2 + 102 * SLOT_US + 200) * harness.CLK_PER_US))
    pk = rx.packets()
    assert pk[0]["slots"] == data and pk[1]["slots"] == [0x00, 0x11]
    # gapless: every edge of the first packet sits on the exact 240-cycle grid (within 50 ns of a multiple of 240 cycles from its BREAK)
    t0 = pk[0]["start_ps"]
    edges = [t for t, _ in rx.edges if t0 <= t < pk[1]["start_ps"] - 3 * BIT_PS]
    assert len(edges) > 100, len(edges)
    for t in edges:
        off = (t - t0) % CYCLE_GRID_PS
        assert min(off, CYCLE_GRID_PS - off) < 50_000, f"edge {(t - t0) / 1000:.1f} ns after the break is {off / 1000:.1f} ns off the grid"
    assert not check_packet_timing(pk), check_packet_timing(pk)
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_dmx_slow_host(dut):
    """The host is slower than one slot per 44 us: the line stays high between slots (legal), the next slot starts on
    a fresh grid, nothing is late."""
    c = await new_chip(dut)
    rx = await setup(c)
    data = [0x00, 0x55, 0xAA, 0x01]
    await c.send(LANE, data[:2])
    await c.cycles(int(300 * harness.CLK_PER_US))      # 7 slot times of silence
    await c.send(LANE, data[2:3])
    await c.cycles(int(100 * harness.CLK_PER_US))
    await c.send(LANE, data[3:], tag_last=True)
    await c.cycles(int(1500 * harness.CLK_PER_US))
    pk = rx.packets()
    assert [p["slots"] for p in pk] == [data], pk
    assert not pk[0]["errors"], pk[0]["errors"]
    errs = check_packet_timing(pk)
    assert not errs, errs
    await c.check_no_late()
    await c.check_ran_lanes_known()


def tick_build(baud, minpkt_us=20):
    """Defines of a build at `baud`; the us values are shortened so the tick counts stay inside dly/cmpi ranges.
    The default MINPKT_US is long enough that the padding loop runs for a 4-slot packet."""
    return {"BAUD": baud, "BREAK_US": 10, "MAB_US": 1, "MINPKT_US": minpkt_us}


@cocotb.test()
async def test_dmx_late_threshold(dut):
    """NEGATIVE TEST (docs/NEW_PROTOCOL.md section 4): the static checker and the hardware flag agree at the threshold.
    The padding loop runs 4 instructions between two deadlines (jmp, cmpi, br, addi) and the stop-bit path 3 (br, br,
    pull), so the tick must be at least 5 cycles. The static checker accepts a 12 Mbaud build (5-cycle tick) and
    rejects 15 Mbaud (4 cycles) and 20 Mbaud (3 cycles). Run on the chip, the accepted builds and the nominal 250 kbaud
    build leave FAULT at 0, and the rejected ones set LATE (FAULT bit 0), except a rejected build whose violating path
    is never executed (the checker is pessimistic). FAULT is checked to be 0 after load and
    routing, before each run, so a stale flag cannot pass for a result."""
    sw = os.path.join(ROOT, "sw")
    import sys
    if sw not in sys.path:
        sys.path.insert(0, sw)
    from metronome.asm import assemble

    c = await new_chip(dut)
    with open(os.path.join(ROOT, "fw", "dmx512.asm"), encoding="utf-8") as f:
        src = f.read()
    await c.route_out(PIN, LANE, "d0")

    # (name, defines, rejected by the static checker, LATE expected at run time)
    builds = [("250 kbaud (nominal)", {}, False, False),
              ("12 Mbaud, 5-cycle tick", tick_build(12_000_000), False, False),
              ("15 Mbaud, 4-cycle tick", tick_build(15_000_000), True, True),
              ("20 Mbaud, 3-cycle tick", tick_build(20_000_000), True, True),
              # the checker is path-based and pessimistic: with MINPKT_US=10 the 4-cycle build is rejected, but the
              # padding loop (the violating path) is never entered, so nothing is late
              ("15 Mbaud, 4-cycle tick, no padding", tick_build(15_000_000, 10), True, False)]
    for name, defines, rejected, late in builds:
        prog = assemble(src, defines=defines, filename="dmx512.asm")
        bad = [t for t in prog.timing if t.kind == "violation"]
        dut._log.info("%s: static %d violation(s), worst slack %s", name, len(bad), min((t.slack for t in bad), default="n/a"))
        assert bool(bad) == rejected, f"{name}: static checker {'accepted' if not bad else 'rejected'}"
        await c.stop(LANE)
        await c.reset_lanes(LANE)
        await c.write(R_FAULT, 0xFF)
        await c.load(LANE, prog.words, 0)                      # Chip.load_asm would refuse the rejected builds
        assert await c.read1(R_FAULT) == 0, f"{name}: FAULT not clear before the run"
        await c.send(LANE, [0x00, 0x12, 0x34, 0x56], tag_last=True)   # queued before the run: the slots are gapless
        await c.run(LANE)
        await c.cycles(int(1500 * harness.CLK_PER_US) if not defines else 6000)
        fault = await c.read1(R_FAULT)
        dut._log.info("%s: FAULT 0x%02X", name, fault)
        assert bool(fault & 1) == late, f"{name}: FAULT 0x{fault:02X}, LATE must be {'set' if late else 'clear'}"
    await c.check_ran_lanes_known()
