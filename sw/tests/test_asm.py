import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from metronome.asm import assemble, AsmError, assemble_line  # noqa: E402
from metronome.asm import main as asm_main  # noqa: E402
from metronome.disasm import disassemble  # noqa: E402
from metronome import isa  # noqa: E402


def asm1(line, **kw):
    p = assemble(line + "\n", **kw)
    return p.words


# (source, expected words) -- every value computed by hand from docs/ISA.md
ENC = [
    # OUT
    ("out d0", [0x0000]), ("@out d0", [0x0800]),
    ("out d1, side=1, crc, run, inv, pair", [0x05B4]),
    ("out d2, side=0", [0x0208]), ("out d3, side=t, nrzi", [0x064C]),
    ("out d0, nrzm", [0x0060]), ("out d0, inv", [0x0020]),
    ("out2", [0x0001]), ("out2, side=1", [0x0401]), ("out2 inv", [0x0021]),
    ("out4 side=t", [0x0602]), ("@out4", [0x0802]),
    ("stuff d3", [0x000F]), ("stuff d0, crc, run", [0x0183]),
    # IN
    ("in i0", [0x1000]), ("in i2, side=0, crc, nrzi", [0x1348]), ("in i1, run, nrzm", [0x10E4]),
    ("in2 inv", [0x1021]), ("in4", [0x1002]), ("in4 side=1", [0x1402]),
    ("drop i1", [0x1007]), ("@in i3, inv", [0x1820 | 0xC]),
    # SETP / SETE / TGL
    ("setp d0=1, ck=1", [0x2231]), ("sete d1=0", [0x2440]), ("setp 0x1F, 5", [0x2000 | (31 << 5) | 5]),
    ("setp d3=1, d2=0", [0x2000 | (12 << 5) | 8]), ("@setp ck=0", [0x2800 | (16 << 5)]),
    ("sete 3, 3", [0x2400 | (3 << 5) | 3]),
    ("tgl d0, d1", [0xE103]), ("tgl 0x10", [0xE110]), ("tgl ck", [0xE110]),
    # WAIT
    ("wait z", [0x3001]), ("wait.t !oe", [0x303B]), ("@wait p0", [0x3804]), ("wait al", [0x3000]),
    ("wait !al", [0x3010]), ("wait edge", [0x3008]), ("wait nz", [0x3011]), ("wait tag", [0x300F]),
    ("wait txne", [0x3009]), ("wait rxnf", [0x300A]), ("wait stf", [0x300C]), ("wait evt", [0x300D]),
    ("wait bit", [0x300E]), ("wait bd", [0x3003]), ("wait c", [0x3002]), ("wait p3", [0x3007]),
    # BR
    ("br al, $", [0x4000]), ("br z, $-1", [0x4FE1]), ("br !z, $+3", [0x4071]), ("br c, $+63", [0x4000 | (63 << 5) | 2]),
    ("br c, $-64", [0x4000 | (0x40 << 5) | 2]),
    # JMP group
    ("jmp 0x1FF", [0x51FF]), ("call 5", [0x5205]), ("ret", [0x5400]), ("jr r3", [0x5603]), ("@jmp 0", [0x5800]),
    ("@ret", [0x5C00]),
    # DJNZ
    ("djnz r2, $-2", [0x62FE]), ("djnz r0, $", [0x6000]), ("djnz r7, $+127", [0x6000 | 0x700 | 127]),
    # data
    ("ldi r1, 0x55", [0x7155]), ("ldih r7, 0xAB", [0x87AB]), ("addi r0, -1", [0x90FF]), ("addi r2, 127", [0x927F]),
    ("cmpi r3, 10", [0xA30A]), ("@ldi r0, 1", [0x7801]),
    ("li r0, 0x1234", [0x7034, 0x8012]), ("li r2, 7", [0x7207]), ("lea r1, 5", [0x7105, 0x8100]),
    ("li r3, -1", [0x73FF, 0x83FF]),
    # ALU
    ("mov r0, r0", [0xB000]), ("add r1, r2", [0xB04A]), ("sub r3, r4", [0xB000 | (2 << 6) | (3 << 3) | 4]),
    ("and r0, r1", [0xB000 | (3 << 6) | 1]), ("or r0, r1", [0xB000 | (4 << 6) | 1]),
    ("xor r5, r6", [0xB000 | (5 << 6) | (5 << 3) | 6]), ("cmp r1, r1", [0xB000 | (6 << 6) | 9]),
    ("tst r2, r3", [0xB000 | (7 << 6) | 0x13]), ("shl r0", [0xB200]), ("shr r1", [0xB000 | (9 << 6) | 9]),
    ("shlb r1, r2", [0xB000 | (10 << 6) | 0xA]), ("not r0, r7", [0xB000 | (11 << 6) | 7]),
    ("swap r4", [0xB000 | (12 << 6) | 0x24]), ("rev r7", [0xB37F]), ("@mov r1, r2", [0xB800 | 0xA]),
    # LD / ST
    ("ld r1, [r2+3]", [0xC0A3]), ("st r1, [r2+3]", [0xC4A3]), ("ld r0, [r7]", [0xC070]), ("st r7, [r0+15]", [0xC000 | 0x400 | 0x380 | 15]),
    # MFS / MTS
    ("mfs r1, now", [0xD08A]), ("mts period, r3", [0xD580]), ("mts lr, r0", [0xD407]), ("mfs r0, stat", [0xD00D]),
    ("mfs r0, 15", [0xD00F]), ("mts mode, r1", [0xD482 | 0]), ("mfs r2, pins", [0xD10B]), ("mfs r0, cnt", [0xD00C]),
    ("mts osr, r1", [0xD488]), ("mts isr, r1", [0xD489]), ("mfs r0, crcl", [0xD003]), ("mts crch, r0", [0xD404]),
    ("mfs r0, polyl", [0xD005]), ("mfs r0, polyh", [0xD006]), ("mts frac, r0", [0xD401]),
    # misc
    ("nop", [0xE000]), ("@nop", [0xE800]), ("pull", [0xE200]), ("push", [0xE300]), ("push tag", [0xE301]),
    ("pop r5", [0xE405]), ("psh r6", [0xE506]), ("sync 40", [0xE628]), ("sync 3/4", [0xE682]),
    ("sync 1/4", [0xE680]), ("sync 1/2", [0xE681]), ("sync 1/1", [0xE683]), ("sync 127", [0xE67F]),
    ("ctl evt0, irq", [0xE711]), ("halt", [0xE780]), ("sev 2", [0xE704]), ("ctl clr, crcinit", [0xE760]),
    ("ctl", [0xE700]), ("ctl evt1, evt3", [0xE70A]), ("@sync 10", [0xEE0A]), ("@pull", [0xEA00]),
    # DLY
    ("dly 10", [0xF00A]), ("dly.t 3", [0xF103]), ("dly 0", [0xF000]), ("dly 255", [0xF0FF]),
]


class Encodings(unittest.TestCase):
    def test_table(self):
        # a couple of expected values above are written as sums; recompute from the table check
        for src, exp in ENC:
            with self.subTest(src=src):
                self.assertEqual(asm1(src), exp, src)

    def test_case_insensitive_and_comments(self):
        p = assemble("Loop: LDI R1, 5 ; comment\n  // another\n  BR AL, Loop\n")
        self.assertEqual(p.words, [0x7105, 0x4FE0 | 0])
        self.assertEqual(p.labels["Loop"], 0)

    def test_expressions(self):
        p = assemble(".equ A 3\n.equ B (A+1)*2 << 1\nldi r0, B | 1\nldi r1, 7/2 + 7%4 + ~0 + -(-2)\n")
        self.assertEqual(p.words, [0x7000 | (16 | 1), 0x7100 | (3 + 3 - 1 + 2)])

    def test_forward_label_and_li(self):
        p = assemble("li r0, end\njmp end\n.org 300\nend: nop\n")
        self.assertEqual(p.words[0:3], [0x7000 | (300 & 255), 0x8000 | (300 >> 8), 0x5000 | 300])
        self.assertEqual(len(p.words), 301)
        self.assertEqual(p.words[100], 0xE000)

    def test_data_directives(self):
        p = assemble('.word 1, -1, 0xABCD\n.byte 1, 2, "ab\\n"\n.byte 7\n')
        self.assertEqual(p.words, [1, 0xFFFF, 0xABCD, 0x0201, 0x6261, 0x000A, 0x0007])

    def test_defines(self):
        p = assemble(".equ N 3\nldi r0, N\n", defines={"N": 9})
        self.assertEqual(p.words, [0x7009])
        p = assemble("ldi r0, N\n", defines={"N": 4})
        self.assertEqual(p.words, [0x7004])

    def test_branch_wraps_mod_512(self):
        p = assemble(".org 0\nbr al, 511\n.org 511\nnop\n")
        self.assertEqual(p.words[0], 0x4000 | (0x7F << 5))

    def test_listing(self):
        p = assemble("a: nop\nb: halt\n")
        self.assertIn("E780", p.listing())
        self.assertIn("b:", p.listing())

    def test_hex(self):
        self.assertEqual(assemble("nop\nhalt\n").hex(), "e000\ne780\n")


class Errors(unittest.TestCase):
    def bad(self, src, frag, line=None):
        with self.assertRaises(AsmError) as cm:
            assemble(src, filename="t.asm")
        s = str(cm.exception)
        self.assertIn(frag, s)
        self.assertTrue(s.startswith("t.asm:"), s)
        if line is not None:
            self.assertEqual(cm.exception.line, line)

    def test_range(self):
        self.bad("nop\nldi r0, 256\n", "out of range", 2)
        self.bad("ldi r0, -1\n", "out of range", 1)
        self.bad("addi r0, 128\n", "out of range")
        self.bad("addi r0, -129\n", "out of range")
        self.bad("cmpi r0, 256\n", "out of range")
        self.bad("ld r0, [r1+16]\n", "out of range")
        self.bad("sync 128\n", "out of range")
        self.bad("dly 256\n", "out of range")
        self.bad("jmp 512\n", "out of range")
        self.bad("li r0, 70000\n", "16 bits")
        self.bad("setp 32, 0\n", "out of range")
        self.bad("setp d0=2\n", "out of range")
        self.bad("sev 4\n", "out of range")
        self.bad(".org 600\n", "out of range")

    def test_branch_range(self):
        self.bad("br al, far\n.org 100\nfar: nop\n", "out of range", 1)
        self.bad("djnz r0, far\n.org 200\nfar: nop\n", "out of range", 1)
        assemble("br al, far\n.org 63\nfar: nop\n")
        self.bad("br al, far\n.org 64\nfar: nop\n", "out of range")

    def test_labels(self):
        self.bad("jmp nowhere\n", "undefined symbol 'nowhere'", 1)
        self.bad("x: nop\nx: nop\n", "duplicate", 2)
        self.bad("r3: nop\n", "register")
        self.bad(".equ A 1\nA: nop\n", "duplicate")

    def test_options(self):
        self.bad("out d0, bogus\n", "unknown or invalid option 'bogus'")
        self.bad("out d0, side=2\n", "bad side value")
        self.bad("out d0, inv, nrzi\n", "conflicting")
        self.bad("out d0, crc, crc\n", "duplicate")
        self.bad("out2 crc\n", "invalid option")
        self.bad("out4 pair\n", "invalid option")
        self.bad("in i0, pair\n", "invalid option")
        self.bad("out d4\n", "expected pin")
        self.bad("in d0\n", "expected pin")
        self.bad("out\n", "needs a pin")

    def test_misc(self):
        self.bad("frob r0\n", "unknown mnemonic", 1)
        self.bad(".bogus 1\n", "unknown directive")
        self.bad("ldi r8, 1\n", "register")
        self.bad("ldi r0\n", "operand")
        self.bad("ldi r0, 1 +\n", "expression")
        self.bad("ldi r0, 1/0\n", "division by zero")
        self.bad("@br al, $\n", "'@'")
        self.bad("@dly 3\n", "'@'")
        self.bad("@wait.t z\n", "'@'")
        self.bad("@.word 1\n", "'@'")
        self.bad("@li r0, 1\n", "'@'")
        self.bad("wait maybe\n", "unknown condition")
        self.bad("sync 2/4\n", "unsupported sync fraction")
        self.bad("ctl bogus\n", "unknown ctl flag")
        self.bad("ld r0, r1\n", "memory operand")
        self.bad("nop\n.org 0\nnop\n", "already used", 3)
        self.bad(".org 511\nlea r0, 1\n", "exceeds")
        self.bad(".byte\n", "at least one")
        self.bad('.byte "abc\n', "unterminated")
        self.bad("setp d0=1, d0=0\n", "twice")


def _words_sample():
    rnd = random.Random(1234)
    s = set(rnd.sample(range(65536), 24000))
    # make sure every opcode and misc/ALU/special combination shows up
    s.update(op << 12 for op in range(16))
    s.update(0xE000 | (sub << 8) for sub in range(8))
    s.update(0xB000 | (fn << 6) for fn in range(16))
    s.update(0xD000 | (to << 10) | sr for to in range(2) for sr in range(16))
    return sorted(s)


class RoundTrip(unittest.TestCase):
    def test_round_trip(self):
        n_canon = 0
        for w in _words_sample():
            t = disassemble(w)
            self.assertEqual(assemble_line(t), [w], "0x%04X -> %s" % (w, t))
            if isa.is_canonical(w):
                n_canon += 1
                self.assertFalse(t.startswith(".word"), "canonical word 0x%04X became %s" % (w, t))
            else:
                self.assertTrue(t.startswith(".word"), "non-canonical word 0x%04X became %s" % (w, t))
        self.assertGreater(n_canon, 5000)

    def test_round_trip_with_pc(self):
        rnd = random.Random(7)
        for _ in range(3000):
            w = rnd.choice([0x4000, 0x6000, 0x5000, 0x4FE0]) | rnd.randrange(0x1000)
            pc = rnd.randrange(512)
            t = disassemble(w, pc)
            self.assertEqual(assemble_line(t, pc), [w], "0x%04X @%d -> %s" % (w, pc, t))

    def test_text(self):
        self.assertEqual(disassemble(0x05B4), "out d1, side=1, crc, run, inv, pair")
        self.assertEqual(disassemble(0x4FE1), "br z, $-1")
        self.assertEqual(disassemble(0x4FE1, 10), "br z, 0x009")
        self.assertEqual(disassemble(0xE780), "halt")
        self.assertEqual(disassemble(0xE001), ".word 0xE001")


def timing_of(src, **kw):
    p = assemble(src, **kw)
    return p, {e.addr: e for e in p.timing}


class Timing(unittest.TestCase):
    def test_ok(self):
        p, t = timing_of(".period 10\nsync 10\n@out d0\nnop\nnop\n@out d0\nhalt\n")
        self.assertEqual((t[1].kind, t[1].slack), ("ok", 9))
        self.assertEqual((t[4].kind, t[4].slack), ("ok", 7))
        self.assertEqual(t[4].path, [1, 2, 3, 4])

    def test_boundary_and_violation(self):
        p, t = timing_of(".period 4\nsync 4\n@out d0\nnop\nnop\nnop\n@out d0\nhalt\n")
        self.assertEqual((t[5].kind, t[5].slack), ("ok", 0))
        p, t = timing_of(".period 4\nsync 4\n@out d0\nnop\nnop\nnop\nnop\n@out d0\nhalt\n")
        self.assertEqual((t[6].kind, t[6].slack), ("violation", -1))
        self.assertTrue(any(s == "error" for s, _ in p.timing_diagnostics()))

    def test_sync_budget_exact(self):
        # sync 3: next tick at n+3 -> two instructions of cost fit, three do not
        p, t = timing_of(".period 50\nsync 3\nnop\nnop\n@out d0\nhalt\n")
        self.assertEqual(t[3].slack, 0)
        p, t = timing_of(".period 50\nsync 3\nnop\nnop\nnop\n@out d0\nhalt\n")
        self.assertEqual(t[4].slack, -1)

    def test_loop(self):
        src = ".period 8\nsync 8\nldi r0, 3\nloop: @out d0\nnop\ndjnz r0, loop\nhalt\n"
        p, t = timing_of(src)
        self.assertEqual((t[2].kind, t[2].slack), ("ok", 5))   # via self loop: nop + djnz
        src = ".period 3\nsync 3\nldi r0, 3\nloop: @out d0\nnop\ndjnz r0, loop\nhalt\n"
        p, t = timing_of(src)
        self.assertEqual((t[2].kind, t[2].slack), ("ok", 0))
        src = ".period 2\nsync 2\nldi r0, 3\nloop: @out d0\nnop\ndjnz r0, loop\nhalt\n"
        p, t = timing_of(src)
        self.assertEqual((t[2].kind, t[2].slack), ("violation", -1))

    def test_call_ret(self):
        src = ".period 10\nsync 10\ncall f\n@out d0\nhalt\nf: nop\nnop\nret\n"
        p, t = timing_of(src)
        self.assertEqual((t[2].kind, t[2].slack), ("ok", 10 - 1 - 4))
        self.assertEqual(t[2].path, [0, 1, 4, 5, 6, 2])

    def test_return_matching(self):
        # f called from two sites; only the matching return may be followed
        src = (".period 10\nsync 10\ncall f\n@out d0\nsync 10\ncall f\nnop\nnop\nnop\n@out d1\nhalt\n"
               "f: ret\n")
        p, t = timing_of(src)
        self.assertEqual(t[2].slack, 10 - 1 - 2)            # call + ret
        self.assertEqual(t[8].slack, 10 - 1 - 5)

    def test_nested_call(self):
        src = (".period 20\nsync 20\ncall a\n@out d0\nhalt\n"
               "a: mfs r7, lr\ncall b\nmts lr, r7\nret\nb: nop\nret\n")
        p, t = timing_of(src)
        # call a, mfs, call b, nop, ret, mts, ret = 7 instructions
        self.assertEqual(t[2].slack, 20 - 1 - 7)

    def test_recursion(self):
        src = ".period 10\nsync 10\ncall f\n@out d0\nhalt\nf: nop\ncall f\nret\n"
        p, t = timing_of(src)
        self.assertNotIn(2, t)   # recursion never returns with a single lr; analysis terminates

    def test_jmp_out_of_subroutine(self):
        # leaving a subroutine with jmp (never ret) used to grow the call stack forever
        src = (".period 10\nmain: sync 10\ncall f\nnop\n@out d0\njmp main\n"
               "f: nop\nbr z, esc\nret\nesc: jmp main\n")
        t0 = time.time()
        p, t = timing_of(src)
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(p.notes, [])
        self.assertEqual(t[3].kind, "ok")

    def test_nested_call_overwrites_lr(self):
        # a calls b without saving lr: b's ret returns into a, a's ret then loops back into a
        src = (".period 20\nsync 20\ncall a\n@out d0\nhalt\n"
               "a: call b\n@out d1\nret\nb: nop\nret\n")
        p, t = timing_of(src)
        # single lr: a's ret returns to a+1 forever, so the @out after `call a` is unreachable
        self.assertNotIn(2, t)
        self.assertEqual(t[5].slack, 20 - 1 - 4)  # call a, call b, nop, ret(b)
        self.assertEqual(t[5].kind, "ok")

    def test_saved_restored_lr(self):
        src = (".period 20\nsync 20\ncall a\n@out d0\nhalt\n"
               "a: mfs r7, lr\ncall b\nmts lr, r7\nret\nb: nop\nret\n")
        p, t = timing_of(src)
        self.assertEqual(t[2].slack, 20 - 1 - 7)
        # restore from a clobbered register: unknown lr, still sound (any call site)
        src = (".period 20\nsync 20\ncall a\n@out d0\nhalt\n"
               "a: mfs r7, lr\nldi r7, 1\nmts lr, r7\nret\n")
        p, t = timing_of(src)
        self.assertEqual(t[2].slack, 20 - 1 - 5)
        self.assertEqual(t[2].kind, "ok")

    def test_recursion_with_anchor_is_bounded(self):
        src = ".period 10\nsync 10\ncall f\nhalt\nf: @out d0\ncall f\nret\n"
        p, t = timing_of(src)
        self.assertEqual(t[3].kind, "ok")

    def test_dly(self):
        p, t = timing_of(".period 20\nsync 20\ndly 10\n@out d0\nhalt\n")
        self.assertEqual(t[2].slack, 20 - 1 - 10)
        p, t = timing_of(".period 20\nsync 20\ndly 0\n@out d0\nhalt\n")
        self.assertEqual(t[2].slack, 20 - 1 - 1)
        p, t = timing_of(".period 20\nsync 20\n@out d0\ndly.t 3\n@out d0\nhalt\n")
        self.assertEqual((t[2].kind, t[2].slack), ("ok", 19))   # dly.t is an @ instruction and an anchor
        self.assertEqual(t[3].slack, 19)

    def test_ld_cost(self):
        p, t = timing_of(".period 10\nsync 10\nld r0, [r1]\n@out d0\nhalt\n")
        self.assertEqual(t[2].slack, 10 - 1 - 2)
        p, t = timing_of(".period 10\nsync 10\n@ld r0, [r1]\n@out d0\nhalt\n")
        self.assertEqual(t[2].slack, 10 - 1 - 1)   # MEM2 cycle after an @ld anchor

    def test_sync_fraction(self):
        p, t = timing_of(".period 40\nsync 3/4\nnop\nnop\nnop\nnop\nnop\n@out d0\nhalt\n")
        self.assertEqual(t[6].slack, 30 - 1 - 5)
        p, t = timing_of(".period 40\nsync 1/4\n" + "nop\n" * 10 + "@out d0\nhalt\n")
        self.assertEqual(t[11].slack, 10 - 1 - 10)
        self.assertEqual(t[11].kind, "violation")
        p, t = timing_of(".period 40\nsync 1/1\n@out d0\nhalt\n")
        self.assertEqual(t[1].slack, 39)

    def test_wait_unanchored(self):
        p, t = timing_of(".period 10\nsync 10\nwait p0\n@out d0\nhalt\n")
        self.assertEqual(t[2].kind, "unanchored")
        self.assertIsNone(t[2].slack)
        p, t = timing_of(".period 10\nsync 10\nwait.t p0\n@out d0\nhalt\n")
        self.assertEqual(t[2].kind, "unanchored")
        p, t = timing_of(".period 10\nwait p0\nsync 10\n@out d0\nhalt\n")
        self.assertEqual(t[2].kind, "ok")

    def test_entry_unanchored(self):
        p, t = timing_of(".period 10\n@out d0\nhalt\n")
        self.assertEqual(t[0].kind, "unanchored")

    def test_unbounded_loop(self):
        p, t = timing_of(".period 10\nsync 10\nspin: br !p0, spin\n@setp d0=1\nhalt\n")
        self.assertEqual(t[2].kind, "unbounded")
        self.assertEqual(sum(1 for s, _ in p.timing_diagnostics() if s == "warning"), 1)

    def test_loop_with_anchor_is_bounded(self):
        p, t = timing_of(".period 10\nsync 10\nspin: @nop\nbr !p0, spin\nhalt\n")
        self.assertEqual(t[1].kind, "ok")

    def test_period_zero_is_off(self):
        p, t = timing_of("sync 10\nnop\n@out d0\nhalt\n")
        self.assertEqual(t, {})

    def test_period_changes(self):
        src = ".period 100\nsync 100\n@out d0\n.period 4\nnop\nnop\nnop\nnop\n@out d0\nhalt\n"
        p, t = timing_of(src)
        # anchor @out has period 100 -> budget 100 for the second
        self.assertEqual(t[6].slack, 100 - 1 - 4)

    def test_assumptions(self):
        p, t = timing_of(".period 10\nsync 10\npull\n@out d0\nhalt\n")
        self.assertTrue(any("pull" in a for a in p.assumptions))
        self.assertEqual(t[2].slack, 10 - 1 - 1)

    def test_branches_take_worst_path(self):
        src = ".period 10\nsync 10\nbr z, short\nnop\nnop\nnop\nshort: @out d0\nhalt\n"
        p, t = timing_of(src)
        self.assertEqual(t[5].slack, 10 - 1 - 4)

    def test_fast_on_512_words(self):
        rnd = random.Random(5)
        lines = [".period 20", "sync 20"]
        n = 0
        while n < 500:
            r = rnd.random()
            lab = "L%d" % n
            if r < 0.15:
                lines.append("%s: br z, L%d" % (lab, min(n + rnd.randrange(1, 20), 499)))
            elif r < 0.25:
                lines.append("%s: call f" % lab)
            elif r < 0.5:
                lines.append("%s: @out d0" % lab)
            elif r < 0.55:
                lines.append("%s: br !p0, L%d" % (lab, max(n - rnd.randrange(0, 8), 0)))
            else:
                lines.append("%s: nop" % lab)
            n += 1
        lines += ["halt", "f: nop", "ret"]
        t0 = time.time()
        p = assemble("\n".join(lines) + "\n")
        dt = time.time() - t0
        self.assertGreater(len(p.words), 500)
        self.assertLess(dt, 1.0)


def diags(src, kind=None, **kw):
    p = assemble(src, **kw)
    return p, [t for s, t in p.timing_diagnostics() if kind is None or s == kind]


class TimingSoundness(unittest.TestCase):
    """Indirect control flow, stalls, strictness, period cross-check, branch ranges."""

    NOPS9 = "nop\n" * 9

    def test_jr_target_is_checked(self):
        src = ".period 8\nsync 8\nlea r1, h\njr r1\n.org 100\nh: " + self.NOPS9 + "@setp d0=1\nhalt\n"
        p, _ = diags(src)
        self.assertTrue(any(e.kind == "violation" for e in p.timing))
        self.assertTrue(any("without .targets" in w for _, w in p.warnings))

    def test_jr_targets_directive(self):
        src = (".period 8\nsync 8\nlea r1, h\n.targets h\njr r1\n.org 100\nh: " + self.NOPS9 +
               "@setp d0=1\nhalt\n")
        p, _ = diags(src)
        self.assertTrue(any(e.kind == "violation" for e in p.timing))
        self.assertEqual(p.warnings, [])

    def test_jump_table_entry_outside_targets(self):
        src = (".period 8\nsync 8\nlea r1, tab\nld r1, [r1+0]\n.targets h1\njr r1\nh1: halt\nh2: halt\n"
               "tab: .word h1, h2\n")
        p, _ = diags(src)
        self.assertTrue(any("no .targets list" in w for _, w in p.warnings))
        ok = src.replace(".targets h1", ".targets h1, h2")
        p, _ = diags(ok)
        self.assertEqual(p.warnings, [])

    def test_wait_t_entered_after_the_tick(self):
        # dly 4 > P: the tick after the `@setp` is already pending when `wait.t` starts, so the wait ends at once and
        # the `@nop` behind it cannot have a full period (found by the property test)
        src = ".period 3\nsync 1\n@setp d2=0\ndly 4\nwait.t p1\nbr !z, L1\n@nop\nL1: halt\n"
        p, _ = diags(src)
        self.assertTrue(any(e.kind == "violation" for e in p.timing))
        ok = src.replace("dly 4", "dly 1")
        p, _ = diags(ok)
        self.assertEqual([e.kind for e in p.timing], ["ok", "ok"])

    def test_wait_t_loop_accumulates_lateness(self):
        # every pass of the loop takes more than a period (dly 3 + wait + br + djnz > 5): the lateness of the wait grows
        # until it has lost its phase, so the `@nop` behind the loop cannot be proven
        src = (".period 5\nldi r0, 5\nmts period, r0\nsync 1\n@nop\nldi r6, 3\nL: dly 3\nwait.t p1\nbr !z, Y\n"
               "djnz r6, L\nnop\n@nop\nhalt\nY: sync 1\nhalt\n")
        p, _ = diags(src)
        self.assertTrue(p.timing_diagnostics())
        ok = src.replace("dly 3", "dly 0")      # a pass of 3 cycles stays inside the period
        p, _ = diags(ok)
        self.assertEqual(p.timing_diagnostics(), [])

    def test_wait_t_without_anchor_leaves_next_unanchored(self):
        p, _ = diags(".period 8\nwait.t p0\nbr !z, L1\n@nop\nL1: halt\n")
        self.assertTrue(any(e.kind == "unanchored" for e in p.timing))

    def test_targets_needs_jr(self):
        with self.assertRaises(AsmError):
            assemble(".targets x\nnop\nx: halt\n")

    def test_ret_through_untracked_lr(self):
        src = (".period 8\nsync 8\nlea r1, h\nmts lr, r1\nret\n.org 100\nh: " + self.NOPS9 +
               "@setp d0=1\nhalt\n")
        p, _ = diags(src)
        self.assertTrue(any(e.kind == "violation" for e in p.timing))
        self.assertTrue(any("untracked lr" in w for _, w in p.warnings))

    def test_out_after_nothing_warns(self):
        p, w = diags(".period 8\nsync 8\n@nop\n@out d0\nhalt\n", "warning")
        self.assertEqual(len([x for x in w if "may stall" in x]), 1)

    def test_out_safe_patterns(self):
        for pre in ("pull\n", "ldi r0, 1\nmts osr, r0\n", "ldi r0, 2\nmts mode, r0\n"):
            p, w = diags(".period 8\n" + pre + "sync 8\n@out d0\nhalt\n", "warning")
            self.assertEqual(w, [], pre)
        # br !oe proves the OSR is not empty on that edge
        p, w = diags(".period 8\nsync 8\nbr oe, end\n@out d0\nend: halt\n", "warning")
        self.assertEqual(w, [])
        # ... and a stall is possible again once the bits are used up
        p, w = diags(".period 8\npull\nsync 8\n" + "@out d0\n" * 9 + "halt\n", "warning")
        self.assertEqual(w, [])      # loaded on every path: bit count only an assumption
        self.assertTrue(any("bit count" in a for a in p.assumptions))

    def test_in_with_apush(self):
        p, _ = diags(".period 8\nldi r0, 4\nmts mode, r0\nsync 8\n@in i0\nhalt\n")
        self.assertTrue(any("full RX FIFO" in a for a in p.assumptions))
        p, _ = diags(".period 8\nldi r0, 2\nmts mode, r0\nsync 8\n@in i0\nhalt\n")
        self.assertFalse(any("full RX FIFO" in a for a in p.assumptions))

    def test_period_mismatch(self):
        src = ".period 10\nldi r0, 12\nmts period, r0\nsync 10\n@setp d0=1\nhalt\n"
        p, w = diags(src, "warning")
        self.assertEqual(len([x for x in w if "PERIOD = 12" in x]), 0)    # .period < PERIOD is pessimistic
        self.assertTrue(any("PERIOD = 12" in n for n in p.notes))
        src = ".period 12\nldi r0, 10\nmts period, r0\nsync 12\n@setp d0=1\nhalt\n"
        p, w = diags(src, "warning")
        self.assertEqual(len([x for x in w if "PERIOD = 10" in x]), 2)     # sync and @setp
        src = ".period 10\nldi r0, 10\nmts period, r0\nsync 10\n@setp d0=1\nhalt\n"
        p, w = diags(src, "warning")
        self.assertEqual(w, [])

    def test_bound(self):
        base = ".period 20\nsync 20\n@nop\nldi r0, 3\nl: nop\naddi r0, -1\n%sbr !z, l\n@nop\nhalt\n"
        p, w = diags(base % "", "warning")
        self.assertTrue(any("loop with no anchor" in x for x in w))
        p, w = diags(base % ".bound 3\n", "warning")
        self.assertFalse(any("loop with no anchor" in x for x in w))
        # 4 body executions x 3 cycles + ... ; a bound that is too large becomes a violation
        p, _ = diags(base % ".bound 9\n")
        self.assertTrue(any(e.kind == "violation" for e in p.timing))

    def test_wait_t_timeout_edge_is_anchored(self):
        src = (".period 10\nsync 10\nwait.t p0\nbr !z, got\n@setp d0=1\nhalt\ngot: @setp d0=0\nhalt\n")
        p, t = timing_of(src)
        self.assertEqual(t[3].kind, "ok")           # Z = 1: the wait consumed a tick
        self.assertEqual(t[3].slack, 10 - 1 - 1)
        self.assertEqual(t[5].kind, "unanchored")   # condition true: nothing consumed

    def test_branch_target_range(self):
        with self.assertRaises(AsmError):
            assemble("br al, 517\n")
        with self.assertRaises(AsmError):
            assemble("t: djnz r0, t+512\n")

    def test_cli_exit_codes(self):
        import contextlib
        import io
        import tempfile
        src = ".period 8\nsync 8\n@nop\n@out d0\nhalt\n"            # warning only
        bad = ".period 4\nsync 4\n" + "nop\n" * 6 + "@setp d0=1\nhalt\n"  # error
        with tempfile.TemporaryDirectory() as d:
            ws, bs, out = [os.path.join(d, n) for n in ("w.asm", "b.asm", "o.hex")]
            with open(ws, "w") as f:
                f.write(src)
            with open(bs, "w") as f:
                f.write(bad)

            def run(*a):
                e = io.StringIO()
                with contextlib.redirect_stderr(e), contextlib.redirect_stdout(io.StringIO()):
                    rc = asm_main(list(a))
                return rc, e.getvalue()
            rc, err = run(ws, "-o", out)
            self.assertEqual(rc, 0)
            self.assertIn("may stall", err)
            self.assertIn("timing not proven", err)
            self.assertEqual(run(ws, "-o", out, "--strict")[0], 1)
            os.remove(out)
            self.assertEqual(run(bs, "-o", out)[0], 1)
            self.assertFalse(os.path.exists(out))
            rc, err = run(bs, "-o", out, "--force")
            self.assertEqual(rc, 0)
            self.assertIn("--force", err)
            self.assertTrue(os.path.exists(out))
            self.assertEqual(run(os.path.join(d, "missing.asm"))[0], 2)

    def test_all_firmware_is_clean_under_strict(self):
        import glob
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "fw")
        files = sorted(glob.glob(os.path.join(root, "*.asm")))
        self.assertGreaterEqual(len(files), 22)
        for f in files:
            with open(f, encoding="utf-8") as fh:
                p = assemble(fh.read(), filename=f)
            self.assertEqual(p.timing_diagnostics(), [], f)
            if f.endswith("can.asm"):    # RX / TX buffers start at 0x1E0: code must not reach them
                self.assertLessEqual(len(p.words), 0x1E0)

    def test_spi_ctrl_assembles_strict_over_its_whole_rate_range(self):
        """spi_ctrl.asm: the byte-boundary delay is two DLYs up to 510 cycles and a loop above (both strict clean, no .bound),
        and a rate below CLK / 131072 (PER does not fit the 16-bit PERIOD register) stops the assembler on the named constant."""
        f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "fw", "spi_ctrl.asm")
        with open(f, encoding="utf-8") as fh:
            src = fh.read()
        for hz in (458, 500, 5000, 20000, 33333, 46000, 46600, 46650, 46700, 46760, 46800, 46900, 47000, 100000, 1000000, 7500000):
            for mode in range(4):
                p = assemble(src, defines={"SCK_HZ": hz, "MODE": mode}, filename=f)
                self.assertEqual(p.timing_diagnostics(), [], f"{hz} Hz mode {mode}")
        for hz in (457, 100):
            with self.assertRaises(AsmError) as cm:
                assemble(src, defines={"SCK_HZ": hz}, filename=f)
            self.assertIn("division by zero", str(cm.exception))
            line = int(str(cm.exception).split(":")[1])
            self.assertIn("SCK_HZ_BELOW_MINIMUM", src.splitlines()[line - 1])


if __name__ == "__main__":
    unittest.main()
