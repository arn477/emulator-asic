"""Lane component tests: FIFO interaction (stalls, auto pull / push, tags), events, and random lockstep."""

import cocotb

from lane_env import BitFeeder, LaneEnv, log_seed


@cocotb.test()
async def test_pull_stalls_on_empty_tx(dut):
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
    p:  pull
    o:  out d0
        halt
    """)
    for _ in range(12):
        await e.step()
    assert e.ln.pc == e.label("p") and e.ln.state == "EXEC", "PULL must stall on an empty TX FIFO"
    assert not any(t["pop"] for t in e.trace)
    e.push_tx(0x5A, tag=1)
    rec = await e.step()
    assert rec["pop"] == 1 and rec["issue"], "PULL issues in the first cycle in which the entry is visible"
    await e.run_to_halt()
    assert e.ln.otag == 1 and e.ln.tx == []
    assert [p["out"] & 1 for _, p in e.issues(e.label("o"))] == [0]   # 0x5A bit 0


@cocotb.test()
async def test_out_stalls_on_empty_shifter(dut):
    """OUT with ocnt == 0 stalls (also with APULL while the FIFO is empty); after a push the auto pull loads
    osr in one cycle and the OUT issues in the next."""
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
        ldi r6, 2               ; APULL
        mts mode, r6
    o:  out d0
        halt
    """)
    for _ in range(15):
        await e.step()
    assert e.ln.pc == e.label("o") and e.ln.out & 1 == 0 and e.ln.ocnt == 0
    outs_before = [t for t in e.trace if t["issue"] and t["pc"] == e.label("o")]
    assert not outs_before
    e.push_tx(0x01)
    r1 = await e.step()                  # entry visible: auto pull, OUT still stalled
    assert r1["pop"] == 1 and not r1["issue"], r1
    r2 = await e.step()                  # shifter loaded: OUT issues
    assert r2["issue"] and r2["pc"] == e.label("o") and r2["pop"] == 0
    await e.run_to_halt()
    assert e.ln.out & 1 == 1 and e.ln.ocnt == 7


@cocotb.test()
async def test_autopull_tag_and_claims(dut):
    """Auto pull stops after a tagged byte; PULL restarts it; PULL/POP/MTS OSR in EXEC suppress the pull."""
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
        ldi r6, 2               ; APULL
        mts mode, r6
        ldi r4, 8
    l1: out d0                  ; byte 1 (autopulled), tag 0
        djnz r4, l1
        ldi r4, 8
    l2: out d0                  ; byte 2 (autopulled after byte 1), tag 1: no further pull
        djnz r4, l2
        dly 20
    m:  mfs r5, osr             ; marker: tx must still hold byte 3 here
        pull                    ; explicit pull restarts
    q:  ldi r0, 0xA5
        halt
    """)
    e.push_tx(0x11)
    e.push_tx(0x22, tag=1)
    e.push_tx(0x33)
    marker = e.label("m")
    await e.run_until(lambda x: x.ln.pc == marker and x.ln.state == "EXEC")
    assert e.ln.tx == [0x33], f"auto pull must stop after a tagged byte; tx = {e.ln.tx}"
    assert e.ln.otag == 1 and e.ln.ocnt == 0
    await e.run_to_halt()
    assert e.ln.tx == [] and e.ln.osr == 0x33 and e.ln.otag == 0
    pops = [t["cycle"] for t in e.trace if t["pop"]]
    assert len(pops) == 3, pops

    # MTS OSR / POP in EXEC claim the shifter: no auto pull in that cycle
    await e.load("""
        ldi r6, 2
        mts mode, r6
        ldi r0, 0x77
    c:  mts osr, r0
        halt
    """)
    e.push_tx(0x44)
    await e.run_to_halt()
    # the autopull may take the entry before the MTS is reached (mode set earlier): lockstep decides; require
    # that nothing was lost or double-popped
    assert len(e.ln.tx) + sum(t["pop"] for t in e.trace) == 1
    await e.load("""
        ldi r6, 2
        mts mode, r6
    p:  pop r1
        halt
    """)
    e.push_tx(0x155 & 0x1FF)
    await e.run_to_halt()
    assert e.reg(1) == 0x155 and e.ln.tx == [] and sum(t["pop"] for t in e.trace) == 1


@cocotb.test()
async def test_mts_osr_claims_autopull(dut):
    e = LaneEnv(dut)
    await e.start()
    # APULL on, shifter empty, FIFO non-empty, and the instruction in EXEC is MTS OSR: no pull in that cycle
    await e.load("""
        ldi r6, 2
        mts mode, r6
        ldi r0, 0x77
        nop
    c:  mts osr, r0
        halt
    """)
    c = e.label("c")
    # Hold the push until the lane sits at the MTS, then the entry becomes visible exactly then.
    await e.run_until(lambda x: x.ln.pc == c and x.ln.state == "EXEC")
    e.push_tx(0x44)
    r = await e.step()
    assert r["issue"] and r["pop"] == 0, f"MTS OSR must suppress the auto pull in its cycle: {r}"
    await e.run_to_halt()
    assert e.ln.osr == 0x77 and e.ln.tx == [0x44]


@cocotb.test()
async def test_push_stalls_on_full_rx(dut):
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
        ldi r0, 1
        ldi r4, 9
    l:  psh r0
        addi r0, 1
        djnz r4, l
        halt
    """)
    pc_psh = e.label("l")
    await e.run_until(lambda x: len(x.ln.rx) == 8 and x.ln.pc == pc_psh and x.ln.state == "EXEC", 400)
    for _ in range(10):
        await e.step()
    assert len(e.ln.rx) == 8 and e.ln.pc == pc_psh, "9th PSH must stall on a full RX FIFO"
    assert e.pop_rx() == 1
    rec = await e.step()
    assert rec["issue"] and rec["push"] == 1, "PSH issues the cycle after the FIFO level drops"
    await e.run_to_halt()
    assert len(e.ln.rx) == 8
    # PUSH (tag from arg[0]) stalls the same way
    await e.load("""
        ldi r4, 9
    l:  push tag
        djnz r4, l
        halt
    """)
    await e.run_until(lambda x: len(x.ln.rx) == 8 and x.ln.pc == e.label("l") and x.ln.state == "EXEC", 400)
    for _ in range(5):
        await e.step()
    assert len(e.ln.rx) == 8 and e.ln.pc == e.label("l")
    e.ln.rx.clear()
    await e.run_to_halt()
    assert e.ln.rx[0] >> 8 == 1


@cocotb.test()
async def test_in_apush_stalls_on_full_rx_but_drop_does_not(dut):
    e = LaneEnv(dut)
    await e.start()
    ins = "\n".join(f"i{k}: in i0" for k in range(8))
    await e.load(f"""
        ldi r6, 4                ; APUSH
        mts mode, r6
        {ins}
    d:  drop i0
        halt
    """)
    e.force_rx_full = True
    last = e.label("i7")
    feeder = BitFeeder([1] * 20, [e.label(f"i{k}") for k in range(8)] + [e.label("d")])
    await e.run_until(lambda x: x.ln.pc == last and x.ln.state == "EXEC", 100, ins=feeder)
    for _ in range(10):
        await e.step(ins=feeder)
    assert e.ln.pc == last and e.ln.icnt == 7 and e.ln.isr == 0xFE, "8th IN must stall while RX is full"
    e.force_rx_full = False
    rec = await e.step(ins=feeder)
    assert rec["issue"] and rec["push"] == 1 and rec["pushd"] == 0xFF
    # DROP never stalls, even when the FIFO is full
    await e.load("""
        ldi r6, 4
        mts mode, r6
        in i0
        in i0
    d:  drop i0
        halt
    """)
    e.force_rx_full = True
    await e.run_to_halt(ins=1)
    assert e.ln.icnt == 2 and e.ln.rx == []


@cocotb.test()
async def test_in_without_apush_never_stalls_on_full_rx(dut):
    """With APUSH off an IN that fills the ISR does not touch the RX FIFO, so a full RX must not stall it: the lane
    runs on, nothing is pushed, and the ISR keeps the byte for MFS. (Pins the `m_apush` term of the IN stall: a lane
    that stalled on rx_full whatever the mode would hang here.)"""
    e = LaneEnv(dut)
    await e.start()
    for wide, n in (("in i0", 8), ("in4", 2)):   # 8 single-bit INs, then 2 four-bit INs: icnt reaches 8 either way
        ins = "\n".join(f"i{k}: {wide}" for k in range(n))
        await e.load(f"""
            ldi r6, 0                ; APUSH off
            mts mode, r6
            {ins}
            mfs r1, isr
            halt
        """)
        e.force_rx_full = True
        await e.run_to_halt(100, ins=0xF)
        assert e.ln.icnt == 0, "the 8th bit must complete the byte"
        assert e.reg(1) == 0xFF, f"ISR {e.reg(1):#04x}"
        assert e.ln.rx == [] and not any(t["push"] for t in e.trace), "APUSH off: nothing is pushed"
        assert e.ln.pc > e.label(f"i{n - 1}"), "the lane stalled on a full RX FIFO with APUSH off"


@cocotb.test()
async def test_in4_apush_stall_threshold(dut):
    """IN4 stalls only when icnt + 4 >= 8 and RX is full."""
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
        ldi r6, 4
        mts mode, r6
    a:  in4
    b:  in4
        halt
    """)
    e.force_rx_full = True
    await e.run_until(lambda x: x.ln.pc == e.label("b") and x.ln.state == "EXEC", 50, ins=0xA)
    for _ in range(6):
        await e.step(ins=0xA)
    assert e.ln.pc == e.label("b") and e.ln.icnt == 4, "first IN4 (icnt 0) must not stall; second (4 + 4 >= 8) must"
    e.force_rx_full = False
    await e.run_to_halt(ins=0xA)
    assert e.ln.rx == [0xAA]


@cocotb.test()
async def test_event_and_irq_flags(dut):
    """evt: set by input (wins over WAIT evt clearing it in the same cycle) or by CTL; irq: CTL, cleared by input."""
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
    w:  wait evt
        ctl irq, evt1
        halt
    """)
    for _ in range(5):
        await e.step()
    assert e.ln.pc == e.label("w") and e.ln.evt == 0
    rec = await e.step(evt_set=1)
    for _ in range(2):
        rec = await e.step()
    await e.run_to_halt()
    assert e.ln.irq == 1
    await e.step(run=0, clr_irq=1)
    await e.step(run=0)
    assert e.ln.irq == 0
    # evt set in the same cycle as the consuming WAIT: set wins, flag stays 1
    await e.load("""
    w:  wait evt
        halt
    """)
    await e.step(evt_set=1)
    await e.step()          # FETCH
    rec = await e.step(evt_set=1)       # EXEC of WAIT evt: consumes, but a set arrives in the same cycle
    assert rec["issue"]
    await e.step(run=0)
    assert e.ln.evt == 1, "set must win over the clear by WAIT evt in the same cycle"


@cocotb.test()
async def test_random_programs_lockstep(dut):
    """Random programs (the same generator as scripts/lockstep.py) with random pins and FIFO traffic on a lone
    lane; RTL and model must agree on every cycle, and on the memory at the end."""
    from metronome.randprog import PROFILES, random_program
    rng = log_seed(dut, "random_programs_lockstep")
    e = LaneEnv(dut)
    await e.start()
    for n in range(10):
        prof = PROFILES[n % len(PROFILES)]
        words = random_program(rng, 512, prof)
        await e.load(words)
        ins = rng.getrandbits(4)
        for c in range(1200):
            if rng.random() < 0.05:
                ins = rng.getrandbits(4)
            if rng.random() < 0.04 and len(e.ln.tx) < 8:
                e.push_tx(rng.getrandbits(8), rng.getrandbits(1))
            if rng.random() < 0.03:
                e.pop_rx()
            await e.step(run=1 if rng.random() < 0.97 else 0, ins=ins,
                         evt_set=int(rng.random() < 0.01), clr_late=int(rng.random() < 0.02),
                         clr_irq=int(rng.random() < 0.02))
        for _ in range(3):
            await e.step(run=0)
        dut._log.info("random program %d (%s): pc %d now %d late %d", n, prof, e.ln.pc, e.ln.now, e.ln.late)
        await e.check_mem()
