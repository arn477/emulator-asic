"""Lane component tests: ALU and flags, LD/ST, CRC unit. Every test runs in lockstep with the golden model
(lane_env.LaneEnv) and, on top, checks expected values computed independently in Python from docs/ISA.md."""

import cocotb

from lane_env import BitFeeder, M16, log_seed

# ---------------------------------------------------------------- independent references


def alu_ref(fn, a, b, bit):
    """(result or None if not written, zero flag or None if unchanged, carry or None if unchanged)."""
    if fn == 0:
        res, c = b, None
    elif fn == 1:
        res, c = (a + b) & M16, (a + b) >> 16
    elif fn in (2, 6):
        res, c = (a - b) & M16, int(a >= b)
    elif fn in (3, 7):
        res, c = a & b, None
    elif fn == 4:
        res, c = a | b, None
    elif fn == 5:
        res, c = a ^ b, None
    elif fn == 8:
        res, c = (b << 1) & M16, b >> 15
    elif fn == 9:
        res, c = b >> 1, b & 1
    elif fn == 10:
        res, c = ((b << 1) | bit) & M16, b >> 15
    elif fn == 11:
        res, c = ~b & M16, None
    elif fn == 12:
        res, c = ((b & 255) << 8) | (b >> 8), None
    elif fn == 13:
        res, c = int(f"{b & 255:08b}"[::-1], 2), None
    else:
        return None, None, None  # reserved: no effect
    wr = None if fn in (6, 7) else res
    return wr, int(res == 0), c


MNEMONIC = {0: "mov", 1: "add", 2: "sub", 3: "and", 4: "or", 5: "xor", 6: "cmp", 7: "tst", 8: "shl", 9: "shr",
            10: "shlb", 11: "not", 12: "swap", 13: "rev"}
EDGE = [(0, 0), (0xFFFF, 1), (0x8000, 0x8000), (5, 5), (0x1234, 0x00FF), (0xFFFF, 0xFFFF), (3, 5), (5, 3),
        (0x00FF, 0xFF00), (0x0001, 0x8001)]


def crc_ref(bits, poly, init, width=32):
    """Reflected bitwise CRC register (the lane's `crc`), fed with logical bits."""
    c = init
    for b in bits:
        fb = (c ^ b) & 1
        c = (c >> 1) ^ (poly if fb else 0)
    return c


def bits_lsb(data):
    return [(byte >> i) & 1 for byte in data for i in range(8)]


def rev(v, n):
    return int(f"{v:0{n}b}"[::-1], 2)


# ---------------------------------------------------------------- ALU


@cocotb.test()
async def test_alu_all_functions(dut):
    """Every ALU function (and the reserved codes) on edge-case and random operands: result, Z, C, and that
    flags/registers not named in the table are left alone."""
    from lane_env import LaneEnv
    rng = log_seed(dut, "alu_all_functions")
    e = LaneEnv(dut)
    await e.start()
    for fn in range(16):
        cases = list(EDGE) + [(rng.getrandbits(16), rng.getrandbits(16)) for _ in range(8)]
        lines, labels = [], []
        for i, (a, b) in enumerate(cases):
            lines.append(f"li r1, {a}")
            lines.append(f"li r2, {b}")
            lines.append(f"li r3, {rng.getrandbits(16)}")  # disturb nothing
            lines.append(f"c{i}:")
            if fn < 14:
                lines.append(f"  {MNEMONIC[fn]} r1, r2")
            else:
                lines.append(f"  .word {0xB000 | (fn << 6) | (1 << 3) | 2}")  # fn 14/15, rd=r1, rs=r2
            labels.append(f"c{i}")
        lines.append("halt")
        await e.load("\n".join(lines))
        await e.run_to_halt()
        for i, (a, b) in enumerate(cases):
            (pre, post), = e.issues(e.label(f"c{i}"))
            assert (pre["r1"], pre["r2"]) == (a, b)
            wr, z, c = alu_ref(fn, a, b, pre["bit_"])
            assert post["r1"] == (pre["r1"] if wr is None else wr), \
                f"fn {fn} {a:#x},{b:#x}: r1 {post['r1']:#x} expected {pre['r1'] if wr is None else wr:#x}"
            assert post["r2"] == b
            assert post["Z"] == (pre["Z"] if z is None else z), f"fn {fn} {a:#x},{b:#x}: Z {post['Z']}"
            assert post["C"] == (pre["C"] if c is None else c), f"fn {fn} {a:#x},{b:#x}: C {post['C']}"
    dut._log.info("ALU: 16 functions x %d operand pairs checked", len(EDGE) + 8)


@cocotb.test()
async def test_addi_cmpi_flags(dut):
    from lane_env import LaneEnv
    rng = log_seed(dut, "addi_cmpi_flags")
    e = LaneEnv(dut)
    await e.start()
    cases = [(0, 0), (0xFFFF, 1), (0xFFFF, -1), (0, -1), (5, -5), (0x7FFF, 127), (0x8000, -128)]
    cases += [(rng.getrandbits(16), rng.randrange(-128, 128)) for _ in range(10)]
    ccases = [(0, 0), (5, 5), (5, 6), (6, 5), (0xFFFF, 255), (200, 255), (255, 255), (256, 255)]
    ccases += [(rng.getrandbits(16), rng.randrange(256)) for _ in range(8)]
    lines = []
    for i, (a, k) in enumerate(cases):
        lines += [f"li r1, {a}", f"a{i}:", f"  addi r1, {k}"]
    for i, (a, k) in enumerate(ccases):
        lines += [f"li r1, {a}", f"k{i}:", f"  cmpi r1, {k}"]
    lines.append("halt")
    await e.load("\n".join(lines))
    await e.run_to_halt()
    for i, (a, k) in enumerate(cases):
        (pre, post), = e.issues(e.label(f"a{i}"))
        t = a + (k & M16)
        assert post["r1"] == t & M16 and post["C"] == (t >> 16) and post["Z"] == int(t & M16 == 0), (a, k, post)
    for i, (a, k) in enumerate(ccases):
        (pre, post), = e.issues(e.label(f"k{i}"))
        assert post["r1"] == a and post["Z"] == int(a == k) and post["C"] == int(a >= k), (a, k, post)


# ---------------------------------------------------------------- LD / ST


@cocotb.test()
async def test_ldst_data_and_timing(dut):
    from lane_env import LaneEnv
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
        li   r1, 0xBEEF
        ldi  r2, 200
        st   r1, [r2+3]        ; mem[203]
        ld   r3, [r2+3]
        li   r2, 0x1285        ; only (rs+imm) mod 512 counts: 0x1285 + 15 = 0x1294 -> address 148
        ldi  r4, 0x5A
        st   r4, [r2+15]
        ld   r5, [r2+15]
        ldi  r0, 220
        mfs  r4, now
        nop
        mfs  r6, now
        sub  r6, r4            ; mfs + nop: 2 cycles
        mfs  r7, now
        ld   r5, [r0]
        mfs  r1, now
        sub  r1, r7            ; mfs + ld: 3 cycles
        mfs  r7, now
        st   r5, [r0+1]
        mfs  r2, now
        sub  r2, r7            ; mfs + st: 3 cycles
        halt
    """)
    await e.run_to_halt()
    assert e.reg(3) == 0xBEEF
    assert e.ln.mem[203] == 0xBEEF
    assert e.ln.mem[148] == 0x5A, f"mem[148] = {e.ln.mem[148]:#x}: address must ignore rs bits above 8"
    assert e.reg(6) == 2
    assert e.reg(1) == 3, f"mfs+ld took {e.reg(1)} cycles, expected 3 (LD is two cycles)"
    assert e.reg(2) == 3, f"mfs+st took {e.reg(2)} cycles, expected 3 (ST is two cycles)"
    await e.check_mem()


@cocotb.test()
async def test_ldst_wrap_and_selfmodify(dut):
    from lane_env import LaneEnv
    e = LaneEnv(dut)
    await e.start()
    await e.load("""
        li   r5, 510
    w:  ld   r1, [r5+3]         ; (510+3) mod 512 = 1
        li   r6, 0x7577         ; ldi r5, 0x77
        lea  r7, target
        st   r6, [r7]           ; overwrite the next instruction; MEM2 already fetches the new word
    target:
        ldi  r5, 0x11
        halt
    """)
    await e.run_to_halt()
    expect = e.ln.mem[1]
    assert e.reg(1) == expect, f"wrapped load: r1 {e.reg(1):#x} mem[1] {expect:#x}"
    assert e.reg(5) == 0x77, f"store-to-next-instruction: r5 = {e.reg(5):#x}, expected the new word (0x77)"
    await e.check_mem()


# ---------------------------------------------------------------- CRC unit


def crc_program(chunks, poly, init, extra=""):
    """chunks: [(value, nbits<=8)], bits sent LSB first through OUT with the crc option."""
    s = [f"li r6, {poly & 0xFFFF}", "mts polyl, r6", f"li r6, {poly >> 16}", "mts polyh, r6",
         f"li r6, {init & 0xFFFF}", "mts crcl, r6", f"li r6, {init >> 16}", "mts crch, r6"]
    for i, (v, n) in enumerate(chunks):
        s += [f"ldi r0, {v}", "mts osr, r0", f"ldi r4, {n}", f"b{i}:", "  out d0, crc", f"  djnz r4, b{i}"]
    s += ["mfs r1, crcl", "mfs r2, crch", "halt"]
    return "\n".join(s) + extra


async def run_crc(e, chunks, poly, init):
    await e.load(crc_program(chunks, poly, init))
    await e.run_to_halt()
    return e.reg(1) | e.reg(2) << 16


@cocotb.test()
async def test_crc_known_polynomials(dut):
    """CRC-16/USB and CRC-32 check values over "123456789", CRC-5/USB against an independent MSB-first model."""
    from lane_env import LaneEnv
    e = LaneEnv(dut)
    await e.start()
    data = list(b"123456789")
    chunks = [(b, 8) for b in data]
    # CRC-16/USB: poly 0x8005 (reflected 0xA001), init 0xFFFF, xorout 0xFFFF, check 0xB4C8
    got = await run_crc(e, chunks, 0xA001, 0xFFFF)
    assert got ^ 0xFFFF == 0xB4C8, f"CRC-16/USB {got ^ 0xFFFF:#06x}"
    # CRC-32: reflected 0xEDB88320, init/xorout 0xFFFFFFFF, check 0xCBF43926
    got = await run_crc(e, chunks, 0xEDB88320, 0xFFFFFFFF)
    assert got ^ 0xFFFFFFFF == 0xCBF43926, f"CRC-32 {got ^ 0xFFFFFFFF:#010x}"
    # CRC-5/USB: poly 0x05 (reflected 0x14), init 0x1F, 11 bits LSB first, result sent complemented
    for addr, endp in [(0x15, 0xE), (0x3A, 0xA), (0x00, 0x0), (0x7F, 0xF)]:
        v = addr | endp << 7
        got = await run_crc(e, [(v & 0xFF, 8), (v >> 8, 3)], 0x14, 0x1F)
        c = 0x1F  # independent: MSB-first shift register, poly x^5+x^2+1
        for i in range(11):
            b = (v >> i) & 1
            c = ((c << 1) ^ 0x05) & 0x1F if ((c >> 4) & 1) ^ b else (c << 1) & 0x1F
        assert got == rev(c, 5), f"CRC-5 addr {addr:#x} endp {endp:#x}: {got:#x} vs {rev(c, 5):#x}"
        assert (got ^ 0x1F) == rev(c ^ 0x1F, 5)


@cocotb.test()
async def test_crc_random_data(dut):
    from lane_env import LaneEnv
    rng = log_seed(dut, "crc_random_data")
    e = LaneEnv(dut)
    await e.start()
    for poly, init in [(0xA001, 0xFFFF), (0xEDB88320, 0xFFFFFFFF), (0x8408, 0), (rng.getrandbits(32) | 1, rng.getrandbits(32))]:
        data = [rng.randrange(256) for _ in range(rng.randrange(1, 16))]
        got = await run_crc(e, [(b, 8) for b in data], poly, init)
        assert got == crc_ref(bits_lsb(data), poly, init), f"poly {poly:#x}: {got:#x}"
    # partial bytes
    chunks = [(rng.randrange(1 << n), n) for n in (3, 8, 1, 5, 7)]
    bits = [(v >> i) & 1 for v, n in chunks for i in range(n)]
    got = await run_crc(e, chunks, 0xA001, 0xFFFF)
    assert got == crc_ref(bits, 0xA001, 0xFFFF)


@cocotb.test()
async def test_crc_on_input_and_msb_and_ctl_init(dut):
    """IN feeds the CRC with the logical bit (also with NRZ coding); CTL crcinit; MSB-first mode."""
    from lane_env import LaneEnv
    rng = log_seed(dut, "crc_on_input")
    e = LaneEnv(dut)
    await e.start()
    bits = [rng.getrandbits(1) for _ in range(16)]
    ins = "\n".join(f"i{k}: in i0, crc" for k in range(16))
    await e.load(f"""
        li r6, 0xA001
        mts polyl, r6
        ctl crcinit
        {ins}
        mfs r1, crcl
        mfs r2, crch
        halt
    """)
    pcs = [e.label(f"i{k}") for k in range(16)]
    await e.run_to_halt(ins=BitFeeder(bits, pcs))
    assert e.reg(1) | e.reg(2) << 16 == crc_ref(bits, 0xA001, 0xFFFFFFFF)
    # inverted input coding: the CRC sees the logical (inverted) bit
    ins = "\n".join(f"j{k}: in i0, crc, inv" for k in range(16))
    await e.load(f"""
        li r6, 0xA001
        mts polyl, r6
        ctl crcinit
        {ins}
        mfs r1, crcl
        halt
    """)
    pcs = [e.label(f"j{k}") for k in range(16)]
    await e.run_to_halt(ins=BitFeeder(bits, pcs))
    assert e.reg(1) == crc_ref([b ^ 1 for b in bits], 0xA001, 0xFFFFFFFF) & 0xFFFF
    # MSB first: the CRC sees bits in MSB-first order
    await e.load("""
        ldi r6, 1
        mts mode, r6
        li r6, 0xA001
        mts polyl, r6
        ctl crcinit
        ldi r0, 0xA5
        mts osr, r0
        ldi r4, 8
    l:  out d0, crc
        djnz r4, l
        mfs r1, crcl
        halt
    """)
    await e.run_to_halt()
    assert e.reg(1) == crc_ref([int(c) for c in f"{0xA5:08b}"], 0xA001, 0xFFFFFFFF) & 0xFFFF


@cocotb.test()
async def test_random_alu_programs(dut):
    """Random ALU/immediate/LD/ST soup, lockstep against the model (the compare is the test)."""
    from lane_env import LaneEnv
    rng = log_seed(dut, "random_alu_programs")
    e = LaneEnv(dut)
    await e.start()
    for _ in range(4):
        lines = [f"li r{i}, {rng.getrandbits(16)}" for i in range(7)] + ["li r7, 300"]
        for _ in range(60):
            k = rng.randrange(6)
            rd, rs = rng.randrange(7), rng.randrange(7)  # r7 is the fixed store base
            if k < 3:
                lines.append(f"{rng.choice(list(MNEMONIC.values()))} r{rd}, r{rs}")
            elif k == 3:
                lines.append(f"addi r{rd}, {rng.randrange(-128, 128)}")
            elif k == 4:
                lines.append(f"cmpi r{rd}, {rng.randrange(256)}")
            else:
                if rng.random() < 0.5:
                    lines.append(f"ld r{rd}, [r{rs}+{rng.randrange(16)}]")
                else:
                    lines.append(f"st r{rd}, [r7+{rng.randrange(16)}]")  # 300..315, clear of the code
        lines.append("halt")
        await e.load("\n".join(lines))
        await e.run_to_halt(max_cycles=800)
        await e.check_mem()
