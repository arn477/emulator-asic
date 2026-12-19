"""Lane component tests: LATE flag (docs/ISA.md sections 3.1 and 7), DLY and its state across stop/restart."""

import cocotb

from lane_env import LaneEnv, log_seed

PERIOD = 10


def late_prog(gap):
    """SYNC at cycle n gives ticks at n+10, n+20 ...; `dly gap` then @nop. gap 9 hits tick 1 exactly."""
    return f"""
        ldi r0, {PERIOD}
        mts period, r0
        sync {PERIOD}
        dly {gap}
    at: @nop
        halt
    """


async def run_late(e, gap, clr_at=None, extra=8):
    """Run the program; returns (cycle of the @nop issue, list of `late` after every cycle)."""
    await e.load(late_prog(gap))
    late, at_cycle = [], None
    at = e.label("at")
    for _ in range(80):
        n = e.cycle
        rec = await e.step(clr_late=1 if clr_at is not None and n == clr_at else 0)
        if rec["issue"] and rec["pc"] == at:
            at_cycle = n
        if at_cycle is not None and n >= at_cycle + extra:
            break
    await e.step()
    late = [t["rtl"]["late"] for t in e.trace]   # late BEFORE each cycle (i.e. after the previous one)
    return at_cycle, late


@cocotb.test()
async def test_late_on_and_off_grid(dut):
    e = LaneEnv(dut)
    await e.start()
    at, late = await run_late(e, PERIOD - 1)
    assert at is not None and not any(late), f"on-grid @nop must not set LATE (issued cycle {at}, late {late})"
    at, late = await run_late(e, PERIOD)
    assert at is not None
    assert not any(late[:at + 1]), "LATE must be 0 until the @ instruction issues"
    assert all(late[at + 1:]), f"LATE must be set after the off-grid @nop at cycle {at} and stay set: {late[at:]}"
    # one cycle late is enough, and a wait of a whole period too
    at, late = await run_late(e, PERIOD + 5)
    assert late[at + 1] == 1


@cocotb.test()
async def test_late_clear_and_set_wins(dut):
    e = LaneEnv(dut)
    await e.start()
    at, _ = await run_late(e, PERIOD)
    # clear input in a later cycle clears the flag
    _, late = await run_late(e, PERIOD, clr_at=at + 1)
    assert late[at + 1] == 1 and late[at + 2] == 0 and not any(late[at + 2:]), late[at:]
    # clear in the very cycle in which the flag is set: setting wins
    _, late = await run_late(e, PERIOD, clr_at=at)
    assert late[at + 1] == 1, "set must win over a same-cycle clear"
    assert late[at + 2] == 1, "the flag stays set after a clear that lost"
    # clear one cycle before the set has no effect on the later set
    _, late = await run_late(e, PERIOD, clr_at=at - 1)
    assert late[at + 1] == 1
    # holding clear asserted: the late set still gets through for exactly one cycle, then is cleared
    await e.load(late_prog(PERIOD))
    seen = []
    for _ in range(40):
        rec = await e.step(clr_late=1)
        seen.append(rec["rtl"]["late"])
    assert 1 in seen, "late must pulse even when clear is held"


@cocotb.test()
async def test_wait_timeout_does_not_set_late(dut):
    e = LaneEnv(dut)
    await e.start()
    await e.load(f"""
        ldi r0, {PERIOD}
        mts period, r0
        sync {PERIOD}
        dly 25
        wait.t p0               ; condition false, tick pending (late by two ticks): timeout, not LATE
        halt
    """)
    await e.run_to_halt()
    assert e.ln.late == 0 and e.ln.Z == 1


@cocotb.test()
async def test_dly_counts_and_tick_mode(dut):
    e = LaneEnv(dut)
    await e.start()
    for n in (0, 1, 2, 7, 40):
        await e.load(f"""
            mfs r1, now
            dly {n}
            mfs r2, now
            halt
        """)
        await e.run_to_halt()
        assert e.reg(2) - e.reg(1) == max(n, 1) + 1, f"dly {n}: mfs..mfs {e.reg(2) - e.reg(1)}"
    # DLY.T n: ends on the n-th tick
    await e.load(f"""
        ldi r0, {PERIOD}
        mts period, r0
        sync {PERIOD}
        mfs r1, now
        dly.t 3
        mfs r2, now
        halt
    """)
    await e.run_to_halt()
    assert e.reg(2) - e.reg(1) == 3 * PERIOD, e.reg(2) - e.reg(1)


@cocotb.test()
async def test_dly_across_stop_and_restart(dut):
    """DLY 20 interrupted by run=0 for a while. docs/ISA.md section 5.6: `dact`/`dcnt` hold the count, the
    restarted lane re-fetches the DLY and resumes with the remaining count. Observed behaviour is asserted
    (and compared to the golden model cycle by cycle)."""
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
    d:  dly 20
        ldi r1, 1
        halt
    """)
    # FETCH + 5 EXEC cycles of the DLY (the first step only leaves IDLE)
    for _ in range(7):
        await e.step(run=1)
    assert e.ln.dact == 1 and e.ln.dcnt == 15, (e.ln.dact, e.ln.dcnt)
    # stop: the lane leaves EXEC, state is held
    for _ in range(12):
        await e.step(run=0)
    assert e.ln.state == "IDLE" and e.ln.dact == 1 and e.ln.dcnt == 15
    # restart and count the cycles spent in the DLY
    start = len(e.trace)
    await e.run_to_halt()
    exec_cycles = sum(1 for t in e.trace[start:] if t["pc"] == 0 and t["state"] == "EXEC")
    assert e.reg(1) == 1
    assert exec_cycles == 15, f"resumed DLY took {exec_cycles} more cycles, expected the remaining 15 (not 20)"


@cocotb.test()
async def test_dly_stale_count_when_memory_is_rewritten(dut):
    """The audit (lane.sv:539-547) noted dact/dcnt survive run=0. Per ISA.md that is the specified state, so a
    host that rewrites the program of a stopped lane without LRST leaves a stale count: a *different* DLY
    at the stopped pc starts with the old remaining count. This pins down that behaviour (RTL == model == the
    literal text of 5.6) so a future change is a conscious decision; ISA.md should state it explicitly."""
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
        dly 30
        halt
    """)
    for _ in range(12):
        await e.step(run=1)          # IDLE->FETCH, FETCH->EXEC, 10 EXEC cycles: 20 left
    for _ in range(3):
        await e.step(run=0)
    assert e.ln.state == "IDLE" and (e.ln.dact, e.ln.dcnt) == (1, 20)
    from lane_env import asm
    await e.fill_mem(asm("dly 3\nldi r1, 7\nhalt"))     # host rewrites memory, no LRST
    start = len(e.trace)
    await e.run_to_halt()
    exec_cycles = sum(1 for t in e.trace[start:] if t["pc"] == 0 and t["state"] == "EXEC")
    assert exec_cycles == 20, f"stale count: new `dly 3` ran {exec_cycles} cycles (3 if the state were cleared)"
    # after an LRST the same program runs the requested 3 cycles
    await e.reset_lane()
    start = len(e.trace)
    await e.run_to_halt()
    assert sum(1 for t in e.trace[start:] if t["pc"] == 0 and t["state"] == "EXEC") == 3
