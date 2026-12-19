"""Lane component tests: OUT / IN codings (NRZ, inverted, NRZI, NRZ-M), stuff and drop, side, pair, wide forms,
run-length counter, USB-style NRZI + bit stuffing round trip."""

import cocotb

from lane_env import BitFeeder, LaneEnv, log_seed

CODES = {"raw": "", "inv": ", inv", "nrzi": ", nrzi", "nrzm": ", nrzm"}


def bit_seq(byte, msb):
    return [(byte >> (7 - i)) & 1 for i in range(8)] if msb else [(byte >> i) & 1 for i in range(8)]


def level(code, b, cur):
    return {"raw": b, "inv": b ^ 1, "nrzi": cur if b else cur ^ 1, "nrzm": cur ^ 1 if b else cur}[code]


@cocotb.test()
async def test_out_codings(dut):
    """OUT with each line code, LSB/MSB first, random data and idle level."""
    rng = log_seed(dut, "out_codings")
    e = LaneEnv(dut)
    await e.start()
    for code in CODES:
        for msb in (0, 1):
            byte = rng.randrange(256)
            idle = rng.getrandbits(1)
            outs = "\n".join(f"o{i}: out d0{CODES[code]}" for i in range(8))
            await e.load(f"""
                ldi r6, {msb}
                mts mode, r6
                setp d0={idle}
                ldi r0, {byte}
                mts osr, r0
                {outs}
                halt
            """)
            await e.run_to_halt()
            cur, exp_levels, bits = idle, [], bit_seq(byte, msb)
            for b in bits:
                cur = level(code, b, cur)
                exp_levels.append(cur)
            got = [post["out"] & 1 for _, post in e.issues([e.label(f"o{i}") for i in range(8)])]
            assert got == exp_levels, f"{code} msb={msb} byte {byte:#04x}: {got} expected {exp_levels}"
            # the lane remembers the logical bit, not the pin level
            assert e.ln.bit_ == bits[-1] and e.ln.ocnt == 0 and e.ln.osr == 0


@cocotb.test()
async def test_in_codings(dut):
    """IN with each code: logical bit, lvl, shift direction, ISR and the APUSH push."""
    rng = log_seed(dut, "in_codings")
    e = LaneEnv(dut)
    await e.start()
    for code in CODES:
        for msb in (0, 1):
            pins = [rng.getrandbits(1) for _ in range(8)]
            ins = "\n".join(f"i{i}: in i0{CODES[code]}" for i in range(8))
            await e.load(f"""
                ldi r6, {msb | 4}
                mts mode, r6
                {ins}
                mfs r1, isr
                halt
            """)
            pcs = [e.label(f"i{i}") for i in range(8)]
            await e.run_to_halt(ins=BitFeeder(pins, pcs))
            lvl, bits = 0, []
            for x in pins:
                b = {"raw": x, "inv": x ^ 1, "nrzi": int(x == lvl), "nrzm": int(x != lvl)}[code]
                lvl = x
                bits.append(b)
            isr = 0
            for b in bits:
                isr = ((isr << 1) | b) & 255 if msb else (isr >> 1) | (b << 7)
            assert e.reg(1) == isr, f"{code} msb={msb}: isr {e.reg(1):#04x} expected {isr:#04x}"
            assert e.ln.bit_ == bits[-1] and e.ln.lvl == pins[-1] and e.ln.icnt == 0
            assert e.ln.rx == [isr], f"APUSH should have pushed {isr:#x}: {e.ln.rx}"
            e.ln.rx.clear()


@cocotb.test()
async def test_wide_in_out(dut):
    """OUT2/OUT4/IN2/IN4: slots, inversion, bit order, ISR packing."""
    rng = log_seed(dut, "wide_in_out")
    e = LaneEnv(dut)
    await e.start()
    for msb in (0, 1):
        byte = rng.randrange(256)
        await e.load(f"""
            ldi r6, {msb}
            mts mode, r6
            ldi r0, {byte}
            mts osr, r0
        a:  out2
        b:  out2 inv
        c:  out4
            halt
        """)
        await e.run_to_halt()
        bits = bit_seq(byte, msb)
        def val(bs):  # first bit is the lowest line
            return sum(b << i for i, b in enumerate(bs)) if not msb else sum(b << (len(bs) - 1 - i) for i, b in enumerate(bs))
        (_, pa), = e.issues(e.label("a"))
        (_, pb), = e.issues(e.label("b"))
        (_, pc), = e.issues(e.label("c"))
        sh = (lambda v, lo, n: (v >> lo) & ((1 << n) - 1))
        if not msb:
            da, db, dc = sh(byte, 0, 2), sh(byte, 2, 2), sh(byte, 4, 4)
        else:
            da, db, dc = sh(byte, 6, 2), sh(byte, 4, 2), sh(byte, 0, 4)
        assert pa["out"] & 3 == da and pb["out"] & 3 == db ^ 3 and pc["out"] & 15 == dc, (pa["out"], pb["out"], pc["out"], byte, msb)
        assert pa["bit_"] == da & 1 and pb["bit_"] == db & 1  # logical bit before inversion
    # wide inputs
    for msb in (0, 1):
        await e.load(f"""
            ldi r6, {msb | 4}
            mts mode, r6
            a: in2
            b: in2 inv
            c: in4
            mfs r1, isr
            halt
        """)
        pa_, pb_, pc_ = 0b10, 0b01, 0b1010
        seq = [pa_, pb_, pc_]
        pcs = [e.label(x) for x in "abc"]
        idx = {"v": 0}
        def feed(env, seq=seq, pcs=pcs):
            ent = [t for t in env.trace if t["issue"] and t["pc"] in pcs]
            return seq[len(ent)] if len(ent) < 3 else 0
        await e.run_to_halt(ins=feed)
        da, db, dc = pa_, pb_ ^ 3, pc_
        isr = 0
        for d, n in ((da, 2), (db, 2), (dc, 4)):
            isr = ((isr << n) | d) & 255 if msb else (isr >> n) | (d << (8 - n))
        assert e.reg(1) == isr and e.ln.rx == [isr], (msb, e.reg(1), isr, e.ln.rx)
        e.ln.rx.clear()


@cocotb.test()
async def test_side_and_pair(dut):
    """`side` (CK: none, 0, 1, toggle) on OUT and IN; `pair` (differential) on each slot."""
    e = LaneEnv(dut)
    await e.start()
    seq = ["", "side=1", "side=0", "side=t", "side=t", "side=0"]
    lines = ["ldi r0, 0xFF", "mts osr, r0"]
    lines += [f"o{i}: out d0, {s}" if s else f"o{i}: out d0" for i, s in enumerate(seq)]
    lines += [f"n{i}: in i0, {s}" if s else f"n{i}: in i0" for i, s in enumerate(seq)]
    lines.append("halt")
    await e.load("\n".join(lines))
    await e.run_to_halt()
    ck, exp = 0, []
    for s in seq:
        ck = {"": ck, "side=1": 1, "side=0": 0, "side=t": ck ^ 1}[s]
        exp.append(ck)
    # asm side=1 means "CK = 1" (ISA code 2); side=0 means "CK = 0" (code 1)
    got_o = [(p["out"] >> 4) & 1 for _, p in e.issues([e.label(f"o{i}") for i in range(len(seq))])]
    got_i = [(p["out"] >> 4) & 1 for _, p in e.issues([e.label(f"n{i}") for i in range(len(seq))])]
    assert got_o == exp, (got_o, exp)
    ck = exp[-1]
    expi = []
    for s in seq:
        ck = {"": ck, "side=1": 1, "side=0": 0, "side=t": ck ^ 1}[s]
        expi.append(ck)
    assert got_i == expi, (got_i, expi)

    # pair: out[slot^1] = !out[slot]
    await e.load("""
        ldi r0, 0x55
        mts osr, r0
        a: out d0, pair
        b: out d1, pair
        c: out d2, pair
        d: out d3, pair
        halt
    """)
    await e.run_to_halt()
    pa, pb, pc, pd = (e.issues(e.label(x))[0][1]["out"] for x in "abcd")
    # bits of 0x55, LSB first: 1, 0, 1, 0
    assert pa & 3 == 0b01      # d0 = 1, d1 = !1
    assert pb & 3 == 0b01      # d1 = 0, d0 = !0
    assert (pc >> 2) & 3 == 0b01 and pc & 3 == 0b01   # d2 = 1, d3 = 0
    assert (pd >> 2) & 3 == 0b01                      # d3 = 0, d2 = 1


@cocotb.test()
async def test_stuff_and_run_counter(dut):
    """OUT stuff: sends !bit without touching osr/ocnt; run counter (ones, and SAME mode); stf condition."""
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
        ldi r6, 0xC0             ; RUNN = 6
        mts mode, r6
        ldi r0, 0xFF
        mts osr, r0
        ldi r4, 8
    bit: out d0, run
        br !stf, nos
    st:  stuff d0, run
    nos: djnz r4, bit
        halt
    """)
    await e.run_to_halt()
    bitpc = e.label("bit")
    stpc = e.label("st")
    seq = []
    for pre, post in e.issues([bitpc, stpc]):
        seq.append(post["out"] & 1)
    # 1 1 1 1 1 1 (stuffed 0) 1 1
    assert seq == [1] * 6 + [0] + [1, 1], seq
    n_st = len(e.issues(stpc))
    assert n_st == 1
    # the stuffed bit does not consume osr: 8 data bits sent, ocnt 0
    assert e.ln.ocnt == 0 and e.ln.osr == 0


@cocotb.test()
async def test_same_mode_run_counter(dut):
    rng = log_seed(dut, "same_mode_run_counter")
    e = LaneEnv(dut)
    await e.start()
    byte = 0b00111100
    ins = "\n".join(f"o{i}: out d0, run" for i in range(8))
    await e.load(f"""
        ldi r6, 0x10             ; SAME
        mts mode, r6
        ldi r0, {byte}
        mts osr, r0
        {ins}
        halt
    """)
    await e.run_to_halt()
    bits = bit_seq(byte, 0)
    run, prev, exp = 0, 0, []
    for b in bits:
        run = min(run + 1, 7) if b == prev else 1
        prev = b
        exp.append(run)
    got = [post["run"] for _, post in e.issues([e.label(f"o{i}") for i in range(8)])]
    assert got == exp, (got, exp)
    # ones-counting mode saturates at 7
    await e.load("""
        ldi r0, 0xFF
        mts osr, r0
        ldi r4, 8
    l:  out d0, run
        djnz r4, l
        halt
    """)
    await e.run_to_halt()
    assert e.ln.run == 7


@cocotb.test()
async def test_drop_bit_destuffing(dut):
    """IN drop (w=3): samples and updates bit/lvl/run/crc, but does not shift, count or push."""
    e = LaneEnv(dut)
    await e.start()
    pins = [1, 1, 1, 1, 1, 1, 0, 1, 1]   # six ones, a stuffed zero, then two more data ones
    await e.load("""
        ldi r6, 0xC4             ; RUNN = 6, APUSH
        mts mode, r6
        ldi r4, 0
    d0: in i0, run
        br !stf, ok
    ds: drop i0, run
    ok: addi r4, 1
        cmpi r4, 8
        br !z, d0
        halt
    """)
    # r4 counts non-dropped bits, but the loop above counts 8 `in`: pin 9 bits are consumed (8 in + 1 drop)
    pcs = [e.label("d0"), e.label("ds")]
    await e.run_to_halt(ins=BitFeeder(pins, pcs))
    assert len(e.issues(e.label("ds"))) == 1
    assert e.ln.rx == [0xFF], f"expected one pushed byte 0xFF, got {e.ln.rx}"
    assert e.ln.icnt == 0
    # the drop sample is the 7th pin sample and has logical bit 0: run was reset by it
    (pre, post), = e.issues(e.label("ds"))
    assert pre["run"] == 6 and post["run"] == 0 and post["bit_"] == 0 and post["isr"] == pre["isr"] and post["icnt"] == pre["icnt"]


def usb_encode(data):
    """NRZI + bit stuffing, LSB first; returns the line levels (start level 0)."""
    levels, cur, ones = [], 0, 0
    for byte in data:
        for i in range(8):
            b = (byte >> i) & 1
            cur = cur if b else cur ^ 1
            levels.append(cur)
            ones = ones + 1 if b else 0
            if ones == 6:
                cur ^= 1
                levels.append(cur)
                ones = 0
    return levels


@cocotb.test()
async def test_nrzi_stuffing_roundtrip(dut):
    """USB-style: transmit random bytes with NRZI + run counter + stuff, check the pins against an
    independent encoder, then receive them with NRZI + drop and get the bytes back."""
    rng = log_seed(dut, "nrzi_stuffing_roundtrip")
    e = LaneEnv(dut)
    await e.start()
    data = [0xFF, 0x7F, rng.randrange(256), 0xFC, rng.randrange(256), 0x3F]
    words = ", ".join(str(b) for b in data)
    await e.load(f"""
        ldi r6, 0xC0             ; RUNN = 6, LSB first
        mts mode, r6
        lea r1, data
        ldi r2, {len(data)}
    byte: ld r0, [r1]
        addi r1, 1
        mts osr, r0
        ldi r4, 8
    bit: out d0, nrzi, run
        br !stf, nos
    st: stuff d0, nrzi, run
    nos: djnz r4, bit
        djnz r2, byte
        halt
    data: .word {words}
    """)
    await e.run_to_halt()
    got = [post["out"] & 1 for _, post in e.issues([e.label("bit"), e.label("st")])]
    exp = usb_encode(data)
    assert got == exp, f"line levels differ\\n got {got}\\n exp {exp}"
    levels = got
    # receive
    await e.load(f"""
        ldi r6, 0xC4             ; RUNN = 6, APUSH
        mts mode, r6
        ldi r2, {len(data) * 8}
    bit: in i0, nrzi, run
        br !stf, nos
    ds: drop i0, nrzi, run
    nos: djnz r2, bit
        halt
    """)
    await e.run_to_halt(ins=BitFeeder(levels, [e.label("bit"), e.label("ds")]))
    assert [b & 0xFF for b in e.ln.rx] == data, f"decoded {e.ln.rx}"
