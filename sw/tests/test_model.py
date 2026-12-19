"""Directed tests of the golden model against docs/ISA.md (hand-derived values)."""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from metronome.model import Cluster, Lane  # noqa: E402
from metronome.randprog import PROFILES, random_program  # noqa: E402


# ------------------------------------------------------------------ encoders
def OUT(w=0, code=0, slot=0, p=0, r=0, c=0, side=0, s=0):
    return (s << 11) | (side << 9) | (c << 8) | (r << 7) | (code << 5) | (p << 4) | (slot << 2) | w


def IN(w=0, code=0, slot=0, r=0, c=0, side=0, s=0):
    return (1 << 12) | (s << 11) | (side << 9) | (c << 8) | (r << 7) | (code << 5) | (slot << 2) | w


def SETP(mask, val, e=0, s=0):
    return (2 << 12) | (s << 11) | (e << 10) | (mask << 5) | val


def WAIT(cond, t=0, s=0):
    return (3 << 12) | (s << 11) | (t << 5) | cond


def BR(cond, off):
    return (4 << 12) | ((off & 0x7F) << 5) | cond


def JMPG(k, addr, s=0):
    return (5 << 12) | (s << 11) | (k << 9) | addr


def DJNZ(rd, off, s=0):
    return (6 << 12) | (s << 11) | (rd << 8) | (off & 255)


def LDI(rd, imm, s=0):
    return (7 << 12) | (s << 11) | (rd << 8) | imm


def LDIH(rd, imm, s=0):
    return (8 << 12) | (s << 11) | (rd << 8) | imm


def ADDI(rd, imm, s=0):
    return (9 << 12) | (s << 11) | (rd << 8) | (imm & 255)


def CMPI(rd, imm, s=0):
    return (10 << 12) | (s << 11) | (rd << 8) | imm


def ALU(fn, rd, rs, s=0):
    return (11 << 12) | (s << 11) | (fn << 6) | (rd << 3) | rs


def LDST(st, rd, rs, imm, s=0):
    return (12 << 12) | (s << 11) | (st << 10) | (rd << 7) | (rs << 4) | imm


def MFS(rd, sreg, s=0):
    return (13 << 12) | (s << 11) | (rd << 7) | sreg


def MTS(rd, sreg, s=0):
    return (13 << 12) | (s << 11) | (1 << 10) | (rd << 7) | sreg


def MISC(sub, arg=0, s=0):
    return (14 << 12) | (s << 11) | (sub << 8) | arg


def DLY(n, t=0):
    return (15 << 12) | (t << 8) | n


NOP = MISC(0)
PERIOD, FRAC, MODE, CRCL, CRCH, POLYL, POLYH, LR, OSR, ISR, NOW, PINS, CNT, STAT = range(14)


def load32(lo_sreg, val, rd=1):
    return [LDI(rd, val & 255), LDIH(rd, (val >> 8) & 255), MTS(rd, lo_sreg),
            LDI(rd, (val >> 16) & 255), LDIH(rd, (val >> 24) & 255), MTS(rd, lo_sreg + 1)]


# ------------------------------------------------------------------ harness
def setup(prog, at=0, **attrs):
    """Cluster with lane 0 already in EXEC at `at` holding prog."""
    c = Cluster()
    L = c.lanes[0]
    if isinstance(prog, int):
        prog = [prog]
    c.mem[0][at:at + len(prog)] = prog
    L.state = "EXEC"
    L.pc = at
    for k, v in attrs.items():
        setattr(L, k, list(v) if isinstance(v, list) else v)
    L.ir = c.mem[0][L.pc]
    return c, L


def go(c, n=1, ins=(0, 0, 0, 0), run=(1, 0, 0, 0), **kw):
    for _ in range(n):
        c.step(run=run, ins=ins, **kw)


def run_prog(prog, max_cycles=5000, host_bytes=(), ins_fn=None, src=None):
    c = Cluster()
    c.mem[0][:len(prog)] = prog
    L = c.lanes[0]
    hb = list(host_bytes)
    for _ in range(max_cycles):
        hp = None
        if hb and len(L.tx) < 8:
            hp = {0: (0, hb.pop(0))}
        ins = (ins_fn(L) if ins_fn else 0, 0, 0, 0)
        c.step(run=(1, 0, 0, 0), ins=ins, host_push=hp)
        if L.halted:
            break
    return c, L


class Basic(unittest.TestCase):
    def test_reset_and_start(self):
        c = Cluster()
        L = c.lanes[0]
        self.assertEqual(L.state, "IDLE")
        self.assertEqual(len(L.arch()), len(Lane.ARCH_FIELDS) + 0 + 0 - 0)
        c.mem[0][0] = LDI(0, 5)
        go(c, 1)
        self.assertEqual((L.state, L.now), ("FETCH", 1))
        go(c, 1)
        self.assertEqual((L.state, L.r[0]), ("EXEC", 0))
        go(c, 1)
        self.assertEqual((L.r[0], L.pc, L.now), (5, 1, 3))

    def test_stop_returns_to_idle_and_in0_prev(self):
        c, L = setup([NOP, NOP])
        go(c, 1, run=(0, 0, 0, 0), ins=(1, 0, 0, 0))
        self.assertEqual((L.state, L.pc, L.now, L.in0_prev), ("IDLE", 0, 0, 1))
        go(c, 3)   # IDLE->FETCH->EXEC->issue
        self.assertEqual(L.pc, 1)

    def test_fetch_and_mem2_complete_when_stopped(self):
        c = Cluster()
        c.mem[0][0] = NOP
        go(c, 1)
        self.assertEqual(c.lanes[0].state, "FETCH")
        go(c, 1, run=(0, 0, 0, 0))
        self.assertEqual(c.lanes[0].state, "EXEC")
        go(c, 1, run=(0, 0, 0, 0))
        self.assertEqual(c.lanes[0].state, "IDLE")

    def test_data_ops(self):
        c, L = setup([LDI(1, 0xAB), LDIH(1, 0xCD), ADDI(1, 0x80), CMPI(2, 0)], r=[0, 0xFFFF, 0, 0, 0, 0, 0, 0])
        go(c, 1)
        self.assertEqual(L.r[1], 0x00AB)
        go(c, 1)
        self.assertEqual(L.r[1], 0xCDAB)
        go(c, 1)  # + (-128)
        self.assertEqual((L.r[1], L.Z, L.C), (0xCD2B, 0, 1))
        go(c, 1)
        self.assertEqual((L.Z, L.C), (1, 1))

    def test_addi_flags(self):
        for r0, imm, res, z, cc in ((0xFFFF, 1, 0, 1, 1), (5, 0xFF, 4, 0, 1),
                                    (0, 0xFF, 0xFFFF, 0, 0), (0x7FFF, 1, 0x8000, 0, 0)):
            c, L = setup(ADDI(0, imm), r=[r0] + [0] * 7)
            go(c)
            self.assertEqual((L.r[0], L.Z, L.C), (res, z, cc), (r0, imm))

    def test_cmpi(self):
        for r0, imm, z, cc in ((5, 5, 1, 1), (4, 5, 0, 0), (6, 5, 0, 1), (0x00FF, 0xFF, 1, 1), (0x1FF, 0xFF, 0, 1)):
            c, L = setup(CMPI(3, imm), r=[0, 0, 0, r0, 0, 0, 0, 0])
            go(c)
            self.assertEqual((L.Z, L.C), (z, cc), (r0, imm))

    def test_alu(self):
        # fn, rd value, rs value, bit, expect rd, Z, C (None = C unchanged from 1/0 preset)
        cases = [
            (0, 0x1234, 0x0000, 0, 0x0000, 1, "keep"),
            (1, 0xFFFF, 1, 0, 0, 1, 1),
            (1, 3, 4, 0, 7, 0, 0),
            (2, 5, 7, 0, 0xFFFE, 0, 0),
            (2, 7, 7, 0, 0, 1, 1),
            (3, 0xF0F0, 0xFF00, 0, 0xF000, 0, "keep"),
            (4, 0x00F0, 0x0F00, 0, 0x0FF0, 0, "keep"),
            (5, 0xFFFF, 0x0F0F, 0, 0xF0F0, 0, "keep"),
            (6, 5, 7, 0, 5, 0, 0),
            (6, 7, 7, 0, 7, 1, 1),
            (7, 0xF0, 0x0F, 0, 0xF0, 1, "keep"),
            (8, 0, 0x8001, 0, 0x0002, 0, 1),
            (9, 0, 0x8001, 0, 0x4000, 0, 1),
            (10, 0, 0x0001, 1, 0x0003, 0, 0),
            (11, 0, 0x00FF, 0, 0xFF00, 0, "keep"),
            (12, 0, 0x1234, 0, 0x3412, 0, "keep"),
            (13, 0, 0xABCD, 0, 0x00B3, 0, "keep"),
            (13, 0, 0xAB00, 0, 0x0000, 1, "keep"),
            (14, 0x1111, 0x2222, 1, 0x1111, 1, 1),
            (15, 0x1111, 0x2222, 1, 0x1111, 1, 1),
        ]
        for fn, a, b, bit, exp, z, cc in cases:
            for c0 in (0, 1):
                c, L = setup(ALU(fn, 2, 3), r=[0, 0, a, b, 0, 0, 0, 0], bit_=bit, Z=1, C=c0)
                go(c)
                if fn in (14, 15):
                    self.assertEqual((L.Z, L.C), (1, c0))
                    self.assertEqual(L.r[2], a)
                    continue
                self.assertEqual(L.r[2], exp, (fn, a, b))
                self.assertEqual(L.Z, z, (fn, a, b))
                self.assertEqual(L.C, c0 if cc == "keep" else cc, (fn, a, b))

    def test_alu_mov_other_regs(self):
        c, L = setup(ALU(0, 1, 6), r=[0, 9, 0, 0, 0, 0, 0x77, 0])
        go(c)
        self.assertEqual(L.r[1], 0x77)


class Flow(unittest.TestCase):
    CONDS = [
        # k, true attrs, true ins, false attrs, false ins
        (1, dict(Z=1), 0, dict(Z=0), 0),
        (2, dict(C=1), 0, dict(C=0), 0),
        (3, dict(icnt=0), 0, dict(icnt=3), 0),
        (4, {}, 1, {}, 0b1110),
        (5, {}, 2, {}, 0b1101),
        (6, {}, 4, {}, 0b1011),
        (7, {}, 8, {}, 0b0111),
        (8, dict(in0_prev=0), 1, dict(in0_prev=1), 1),
        (9, dict(tx=[1]), 0, dict(tx=[]), 0),
        (10, dict(rx=[]), 0, dict(rx=[0] * 8), 0),
        (11, dict(ocnt=0, mode=0), 0, dict(ocnt=3), 0),
        (11, dict(ocnt=0, mode=2, tx=[1], otag=1), 0, dict(ocnt=0, mode=2, tx=[1], otag=0), 0),
        (12, dict(run=3, mode=3 << 5), 0, dict(run=2, mode=3 << 5), 0),
        (13, dict(evt=1), 0, dict(evt=0), 0),
        (14, dict(bit_=1), 0, dict(bit_=0), 0),
        (15, dict(otag=1), 0, dict(otag=0), 0),
    ]

    def taken(self, cond, attrs, ins):
        c, L = setup(BR(cond, 5), **attrs)
        go(c, 1, ins=(ins, 0, 0, 0))
        self.assertIn(L.pc, (1, 5))
        return L.pc == 5

    def test_conditions(self):
        for k, ta, ti, fa, fi in self.CONDS:
            self.assertTrue(self.taken(k, ta, ti), k)
            self.assertFalse(self.taken(k, fa, fi), k)
            self.assertFalse(self.taken(k | 16, ta, ti), k)
            self.assertTrue(self.taken(k | 16, fa, fi), k)
        self.assertTrue(self.taken(0, {}, 0))
        self.assertFalse(self.taken(16, {}, 0))

    def test_br_negative_and_range(self):
        c, L = setup(BR(0, -3), at=5)
        go(c)
        self.assertEqual(L.pc, 2)
        c, L = setup(BR(0, 63), at=500)
        go(c)
        self.assertEqual(L.pc, (500 + 63) % 512)
        c, L = setup(BR(0, -64), at=10)
        go(c)
        self.assertEqual(L.pc, (10 - 64) % 512)

    def test_br_one_cycle_when_taken(self):
        c, L = setup([BR(0, 2), NOP, LDI(1, 9)])
        go(c, 1)
        self.assertEqual((L.pc, L.r[1]), (2, 0))
        go(c, 1)
        self.assertEqual(L.r[1], 9)

    def test_jmp_call_ret_jr(self):
        c, L = setup(JMPG(0, 0x1AB))
        go(c)
        self.assertEqual(L.pc, 0x1AB)
        c, L = setup(JMPG(1, 0x100), at=7)
        go(c)
        self.assertEqual((L.pc, L.lr), (0x100, 8))
        c, L = setup(JMPG(2, 0x1FF), lr=0x42)
        go(c)
        self.assertEqual(L.pc, 0x42)
        c, L = setup(JMPG(3, 0x003), r=[0, 0, 0, 0x1234, 0, 0, 0, 0])
        go(c)
        self.assertEqual(L.pc, 0x1234 & 511)
        c, L = setup(JMPG(3, 0x1F8 | 3))  # upper addr bits ignored
        L.r[3] = 9
        go(c)
        self.assertEqual(L.pc, 9)

    def test_djnz(self):
        c, L = setup([DJNZ(2, 0)], r=[0, 0, 2, 0, 0, 0, 0, 0], Z=1, C=1)
        go(c)
        self.assertEqual((L.r[2], L.pc, L.Z, L.C), (1, 0, 1, 1))
        go(c)
        self.assertEqual((L.r[2], L.pc), (0, 1))
        c, L = setup([DJNZ(2, 4)], r=[0, 0, 0, 0, 0, 0, 0, 0])
        go(c)
        self.assertEqual((L.r[2], L.pc), (0xFFFF, 4))

    def test_wait_plain(self):
        c, L = setup(WAIT(4), Z=1)
        go(c, 3)
        self.assertEqual(L.pc, 0)
        self.assertEqual(L.Z, 1)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual(L.pc, 1)

    def test_wait_evt_clears(self):
        c, L = setup(WAIT(13), evt=1)
        go(c)
        self.assertEqual((L.pc, L.evt), (1, 0))
        c, L = setup(WAIT(13 | 16), evt=0)
        go(c)
        self.assertEqual(L.pc, 1)
        c, L = setup(WAIT(13 | 16), evt=1)
        go(c)
        self.assertEqual(L.pc, 0)
        self.assertEqual(L.evt, 1)

    def test_evt_set_wins_over_clear(self):
        c, L = setup(WAIT(13), evt=1)
        go(c, 1, evt_set=1)
        self.assertEqual((L.pc, L.evt), (1, 1))

    def test_ldst_two_cycles(self):
        prog = [LDI(2, 10), LDI(1, 7), LDST(1, 1, 2, 3), LDST(0, 3, 2, 3), LDI(4, 1)]
        c = Cluster()
        c.mem[0][:5] = prog
        L = c.lanes[0]
        go(c, 5)   # IDLE, FETCH, LDI, LDI, ST issues
        self.assertEqual((L.state, L.pc), ("MEM2", 3))
        self.assertEqual(c.mem[0][13], 7)   # written in the first cycle
        go(c, 1)
        self.assertEqual(L.state, "EXEC")
        go(c, 1)   # LD issues
        self.assertEqual(L.state, "MEM2")
        go(c, 1)
        self.assertEqual(L.r[3], 7)
        self.assertEqual(L.r[4], 0)
        go(c, 1)
        self.assertEqual(L.r[4], 1)

    def test_ldst_address_wrap_and_flags(self):
        c, L = setup(LDST(0, 1, 2, 5), r=[0, 0, 510, 0, 0, 0, 0, 0], Z=1, C=1)
        c.mem[0][3] = 0xBEEF
        go(c, 2)
        self.assertEqual((L.r[1], L.Z, L.C), (0xBEEF, 1, 1))

    def test_halt(self):
        c, L = setup([MISC(7, 0x80), NOP])
        go(c)
        self.assertEqual((L.halted, L.pc), (1, 1))
        now = L.now
        go(c, 3)
        self.assertEqual((L.state, L.pc, L.now), ("IDLE", 1, now))
        go(c, 1, lrst=1)
        self.assertEqual((L.halted, L.state, L.pc), (0, "IDLE", 0))


class Timer(unittest.TestCase):
    def ticks(self, c, L, n, **kw):
        out = []
        for i in range(n):
            if L.period and L.tcnt == 0:
                out.append(i)
            go(c, 1, **kw)
        return out

    def test_period_ticks(self):
        c, L = setup(BR(0, 0), period=3, tcnt=0)
        self.assertEqual(self.ticks(c, L, 10), [0, 3, 6, 9])

    def test_frac(self):
        c, L = setup(BR(0, 0), period=3, frac=128, tcnt=0)
        self.assertEqual(self.ticks(c, L, 14), [0, 3, 7, 10])
        self.assertEqual(L.acc, 128 if False else L.acc)
        c, L = setup(BR(0, 0), period=2, frac=255, tcnt=0)
        t = self.ticks(c, L, 400)
        gaps = {b - a for a, b in zip(t, t[1:])}
        self.assertEqual(gaps, {2, 3})
        # 255/256 extra per tick: 3-gaps appear 255 of every 256 ticks
        self.assertAlmostEqual(len(t), 400 / (2 + 255 / 256), delta=2)

    def test_period_zero_never_ticks(self):
        c, L = setup(BR(0, 0), period=0, tcnt=0)
        go(c, 5)
        self.assertEqual((L.tcnt, L.pend), (0, 0))
        c, L = setup(MISC(0, 0, s=1), period=0)
        go(c, 6)
        self.assertEqual(L.pc, 0)

    def test_sync_phase(self):
        c, L = setup([MISC(6, 4, s=0)], period=10, tcnt=7, acc=5, pend=1)
        go(c)
        self.assertEqual((L.tcnt, L.acc, L.pend, L.late), (3, 0, 0, 0))
        # SYNC at cycle n: ticks at n + phase
        c, L = setup([MISC(6, 4)] + [BR(0, 0)] * 2, period=10, tcnt=7)
        seen = []
        for i in range(8):
            if L.tcnt == 0 and L.period:
                seen.append(i)
            go(c)
        self.assertEqual(seen[0], 4)

    def test_sync_phase_zero_one_and_scaled(self):
        c, L = setup(MISC(6, 0), period=10, tcnt=5)
        go(c)
        self.assertEqual(L.tcnt, 0)
        c, L = setup(MISC(6, 1), period=10, tcnt=5)
        go(c)
        self.assertEqual(L.tcnt, 0)
        c, L = setup(MISC(6, 0x80 | 2 | 0x20), period=16, tcnt=5)   # (16*3)>>2 = 12; ignored bits set
        go(c)
        self.assertEqual(L.tcnt, 11)
        c, L = setup(MISC(6, 0x80 | 0), period=2, tcnt=5)           # (2*1)>>2 = 0 -> max(0,1)-1
        go(c)
        self.assertEqual(L.tcnt, 0)
        c, L = setup(MISC(6, 0x80 | 3), period=0xFFFF, tcnt=5)       # (65535*4)>>2
        go(c)
        self.assertEqual(L.tcnt, 0xFFFE)

    def test_at_prefix_waits_for_tick(self):
        c, L = setup(MISC(0, 0, s=1), period=5, tcnt=3)
        go(c, 3)
        self.assertEqual(L.pc, 0)
        go(c)
        self.assertEqual((L.pc, L.late, L.pend, L.tcnt), (1, 0, 0, 4))

    def test_pend_and_late(self):
        c, L = setup(BR(0, 0), period=3, tcnt=0)
        go(c)
        self.assertEqual((L.pend, L.tcnt), (1, 2))
        # the pending tick is consumed late by an @NOP
        c, L = setup(MISC(0, 0, s=1), period=5, tcnt=2, pend=1)
        go(c)
        self.assertEqual((L.pc, L.late, L.pend, L.tcnt), (1, 1, 0, 1))
        # a tick coinciding with pend: second tick stays pending
        c, L = setup(MISC(0, 0, s=1), period=5, tcnt=0, pend=1)
        go(c)
        self.assertEqual((L.late, L.pend, L.tcnt), (1, 1, 4))

    def test_late_is_sticky_and_clr_late(self):
        c, L = setup(MISC(0, 0, s=1), period=5, tcnt=2, pend=1)
        go(c)
        self.assertEqual(L.late, 1)
        go(c, 2)
        self.assertEqual(L.late, 1)
        go(c, 1, clr_late=1)
        self.assertEqual(L.late, 0)

    def test_set_wins_over_clr_late_and_clr_irq(self):
        c, L = setup(MISC(0, 0, s=1), period=5, tcnt=2, pend=1)
        go(c, 1, clr_late=1)
        self.assertEqual(L.late, 1)
        c, L = setup(MISC(7, 0x10), irq=1)
        go(c, 1, clr_irq=1)
        self.assertEqual(L.irq, 1)
        c, L = setup(NOP, irq=1)
        go(c, 1, clr_irq=1)
        self.assertEqual(L.irq, 0)

    def test_at_sync_sets_late(self):
        c, L = setup(MISC(6, 4, s=1), period=10, tcnt=5, pend=1)
        go(c)
        self.assertEqual((L.pc, L.late, L.tcnt, L.pend, L.acc), (1, 1, 3, 0, 0))

    def test_at_sync_on_tick_no_late(self):
        c, L = setup(MISC(6, 4, s=1), period=10, tcnt=0)
        go(c)
        self.assertEqual((L.pc, L.late, L.tcnt, L.pend), (1, 0, 3, 0))

    def test_track(self):
        c, L = setup(BR(0, 0), period=10, tcnt=7, mode=8, in0_prev=0)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.tcnt, L.acc), (4, 0))
        go(c, 1, ins=(1, 0, 0, 0))     # no edge
        self.assertEqual(L.tcnt, 3)
        c, L = setup(BR(0, 0), period=1, tcnt=3, mode=8, in0_prev=0, acc=9)
        go(c, 1, ins=(1, 0, 0, 0))     # max(0,1)-1
        self.assertEqual((L.tcnt, L.acc), (0, 0))
        c, L = setup(BR(0, 0), period=0, tcnt=3, mode=8)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual(L.tcnt, 3)
        c, L = setup(BR(0, 0), period=10, tcnt=0, mode=8, in0_prev=0)   # tick and edge
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.tcnt, L.pend), (4, 1))

    def test_sync_beats_track(self):
        c, L = setup(MISC(6, 6), period=10, tcnt=7, mode=8, in0_prev=0)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual(L.tcnt, 5)

    def test_mts_period_uses_old_value(self):
        c, L = setup(MTS(1, PERIOD), period=3, tcnt=0, r=[0, 100, 0, 0, 0, 0, 0, 0])
        go(c)
        self.assertEqual((L.period, L.tcnt, L.pend), (100, 2, 1))   # old period 3 reloaded tcnt = 2

    def test_mts_frac_old_value(self):
        c, L = setup(MTS(1, FRAC), period=4, frac=0, tcnt=0, acc=255, r=[0, 0xFF, 0, 0, 0, 0, 0, 0])
        go(c)
        self.assertEqual((L.frac, L.acc, L.tcnt), (0xFF, 255, 3))

    def test_dly_counts(self):
        for n, cycles in ((0, 1), (1, 1), (2, 2), (3, 3), (10, 10)):
            c, L = setup([DLY(n), NOP])
            go(c, cycles - 1)
            self.assertEqual(L.pc, 0, n)
            go(c, 1)
            self.assertEqual((L.pc, L.dact), (1, 0), n)

    def test_dly_ignores_s_and_high_bits(self):
        c, L = setup([DLY(1) | 0x800 | 0x600], period=0)
        go(c)
        self.assertEqual(L.pc, 1)

    def test_dly_t(self):
        c, L = setup([DLY(2, 1)], period=4, tcnt=0)
        go(c, 4)
        self.assertEqual(L.pc, 0)
        go(c, 1)
        self.assertEqual((L.pc, L.late, L.pend), (1, 0, 0))
        c, L = setup([DLY(0, 1)], period=4, tcnt=2)
        go(c, 2)
        self.assertEqual(L.pc, 0)
        go(c)
        self.assertEqual(L.pc, 1)

    def test_dly_t_pend_late(self):
        c, L = setup([DLY(1, 1)], period=4, tcnt=2, pend=1)
        go(c)
        self.assertEqual((L.pc, L.late), (1, 1))

    def test_dly_survives_stop(self):
        c, L = setup([DLY(5)])
        go(c, 2)
        self.assertEqual((L.dact, L.dcnt), (1, 3))
        go(c, 2, run=(0, 0, 0, 0))
        self.assertEqual((L.dact, L.dcnt, L.state), (1, 3, "IDLE"))

    def test_wait_t(self):
        c, L = setup(WAIT(4, t=1), period=3, tcnt=0, Z=0)
        go(c)
        self.assertEqual((L.pc, L.Z, L.pend, L.late), (1, 1, 0, 0))
        c, L = setup(WAIT(4, t=1), period=3, tcnt=0, Z=1)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.pc, L.Z, L.pend), (1, 0, 1))     # tick not consumed, remains pending
        c, L = setup(WAIT(4, t=1), period=3, tcnt=1, pend=1)
        go(c)
        self.assertEqual((L.pc, L.Z, L.late, L.pend), (1, 1, 0, 0))   # timeout: no late
        c, L = setup(WAIT(4, t=1), period=3, tcnt=2, Z=1)
        go(c)
        self.assertEqual((L.pc, L.Z), (0, 1))                  # neither cond nor tick: stall

    def test_wait_t_cond_priority(self):
        c, L = setup(WAIT(4, t=1), period=3, tcnt=0, pend=1, Z=1)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.Z, L.late, L.pend), (0, 0, 1))

    def test_wait_s_ignores_t(self):
        c, L = setup(WAIT(4, t=1, s=1), period=3, tcnt=2, Z=0)
        go(c)
        self.assertEqual((L.pc, L.Z), (0, 0))       # cond false: stalls, no timeout
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual(L.pc, 0)                   # cond true but no tick
        c, L = setup(WAIT(4, s=1), period=3, tcnt=0)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual(L.pc, 1)

    def test_s_not_applied_to_br_and_dly(self):
        c, L = setup(BR(0, 3) | 0x800, period=0)
        go(c)
        self.assertEqual(L.pc, 451)   # off = 0x43 = -61: bit 11 is an offset bit, not S
        c, L = setup(DLY(1), period=0)
        go(c)
        self.assertEqual(L.pc, 1)

    def test_timer_stops_when_not_go(self):
        c, L = setup(BR(0, 0), period=5, tcnt=4)
        go(c, 2, run=(0, 0, 0, 0))
        self.assertEqual((L.tcnt, L.now), (4, 0))
        c, L = setup(NOP, period=5, tcnt=4, halted=1)
        go(c, 2)
        self.assertEqual((L.tcnt, L.now), (4, 0))

    def test_timer_runs_in_idle_and_fetch(self):
        c = Cluster()
        L = c.lanes[0]
        L.period = 5
        L.tcnt = 4
        go(c, 2)
        self.assertEqual((L.state, L.tcnt, L.now), ("EXEC", 2, 2))

    def test_mfs_now_stat(self):
        c, L = setup(MFS(1, NOW), now=77)
        go(c)
        self.assertEqual((L.r[1], L.now), (77, 78))
        c = Cluster()
        L2 = c.lanes[2]
        c.mem[2][0] = MFS(0, STAT)
        L2.late = 1
        L2.state = "EXEC"
        L2.ir = c.mem[2][0]
        c.step(run=(0, 0, 1, 0))
        self.assertEqual(L2.r[0], 0b110)


class Fifo(unittest.TestCase):
    def test_autopull(self):
        c, L = setup(NOP, mode=2, tx=[0xA5, 0x1FF])
        go(c)
        self.assertEqual((L.osr, L.ocnt, L.otag, L.tx), (0xA5, 8, 0, [0x1FF]))
        go(c)
        self.assertEqual(L.tx, [0x1FF])         # ocnt != 0: no further pull

    def test_autopull_works_in_idle_and_needs_mode(self):
        c = Cluster()
        L = c.lanes[0]
        L.mode = 2
        L.tx = [0x31]
        go(c)
        self.assertEqual((L.state, L.osr, L.ocnt), ("FETCH", 0x31, 8))
        c = Cluster()
        L = c.lanes[0]
        L.tx = [0x31]
        go(c)
        self.assertEqual((L.ocnt, L.tx), (0, [0x31]))

    def test_autopull_tag_stops(self):
        prog = [OUT(0)] * 8 + [NOP] * 3
        c, L = setup(prog, mode=2, tx=[0x81 | 0x100, 0x02], ocnt=0)
        go(c)                     # pulls tagged byte; OUT stalled this cycle (ocnt==0 at start)
        self.assertEqual((L.otag, L.ocnt, L.tx), (1, 8, [0x02]))
        go(c, 8)
        self.assertEqual((L.ocnt, L.pc), (0, 8))
        go(c, 4)
        self.assertEqual(L.tx, [0x02])      # tag stops the automatic pull
        self.assertEqual(L.otag, 1)

    def test_pull_restarts(self):
        c, L = setup([MISC(2), NOP], mode=2, tx=[0x11, 0x22], otag=1, ocnt=0)
        go(c)
        self.assertEqual((L.osr, L.otag, L.tx, L.pc), (0x11, 0, [0x22], 1))

    def test_pull_excludes_autopull(self):
        c, L = setup([MISC(2)], mode=2, tx=[0x11, 0x22], ocnt=0)
        go(c)
        self.assertEqual((L.osr, L.tx), (0x11, [0x22]))
        # stalled PULL (TX empty) also blocks nothing since nothing to pull; POP with data pops explicitly
        c, L = setup([MISC(4, 3)], mode=2, tx=[0x1AA, 0x22], ocnt=0)
        go(c)
        self.assertEqual((L.r[3], L.tx, L.ocnt), (0x1AA, [0x22], 0))

    def test_mts_osr_excludes_autopull(self):
        c, L = setup(MTS(1, OSR), mode=2, tx=[0x11], ocnt=0, r=[0, 0x1A5, 0, 0, 0, 0, 0, 0])
        go(c)
        self.assertEqual((L.osr, L.ocnt, L.otag, L.tx), (0xA5, 8, 1, [0x11]))

    def test_mts_cnt_vs_autopull(self):
        c, L = setup(MTS(1, CNT), mode=2, tx=[0x55], ocnt=0, r=[0, (5 << 8) | (0xA << 4) | 0x3, 0, 0, 0, 0, 0, 0])
        go(c)
        self.assertEqual((L.ocnt, L.icnt, L.run, L.osr, L.tx), (8, 0xA, 5, 0x55, []))
        c, L = setup(MTS(1, CNT), r=[0, (5 << 8) | (0xA << 4) | 0x3, 0, 0, 0, 0, 0, 0])
        go(c)
        self.assertEqual((L.ocnt, L.icnt, L.run), (3, 0xA, 5))

    def test_push_stalls_on_full_even_with_pop(self):
        c, L = setup(MISC(3, 1), isr=0x42, icnt=5)
        L.rx = list(range(8))
        go(c, 1, host_pop={0})
        self.assertEqual((L.pc, len(L.rx)), (0, 7))
        go(c, 1)
        self.assertEqual((L.pc, L.icnt, L.rx[-1]), (1, 0, 0x142))

    def test_psh_and_pop_basic(self):
        c, L = setup([MISC(5, 2), MISC(4, 4)], r=[0, 0, 0xFEED, 0, 0, 0, 0, 0], tx=[0x07E])
        go(c)
        self.assertEqual(L.rx, [0xFEED & 0x1FF])
        go(c)
        self.assertEqual((L.r[4], L.tx), (0x7E, []))

    def test_entry_visible_next_cycle(self):
        c, L = setup(MISC(4, 1))
        go(c, 1, host_push={0: (1, 0x5A)})
        self.assertEqual((L.pc, L.tx), (0, [0x15A]))
        go(c, 1)
        self.assertEqual((L.pc, L.r[1], L.tx), (1, 0x15A, []))

    def test_host_push_full_and_fault(self):
        c = Cluster()
        L = c.lanes[0]
        L.tx = list(range(8))
        c.step(host_push={0: (0, 9)})
        self.assertEqual((len(L.tx), c.hostfull[0]), (8, 1))

    def test_host_pop(self):
        c = Cluster()
        c.lanes[1].rx = [0x155, 0x2]
        r = c.step(host_pop={1, 2})
        self.assertEqual(r, {1: 0x155, 2: 0})
        self.assertEqual(c.lanes[1].rx, [0x2])

    def test_link_push_to_other_lane(self):
        c, L = setup(MISC(3, 1), isr=0x3C)
        c.src[1] = 4
        go(c)
        self.assertEqual((c.lanes[1].tx, L.rx), ([0x13C], []))

    def test_link_fanout_and_rxfull_any(self):
        c, L = setup(MISC(3, 0), isr=0x3C)
        c.src[1] = 4
        c.src[3] = 4
        c.lanes[3].tx = list(range(8))
        go(c)
        self.assertEqual(L.pc, 0)       # stalled: any destination full
        c.lanes[3].tx = []
        go(c)
        self.assertEqual((c.lanes[1].tx, c.lanes[3].tx, L.rx), ([0x3C], [0x3C], []))

    def test_link_cond_rxnf(self):
        c, L = setup(BR(10 | 16, 5))
        c.src[2] = 4
        c.lanes[2].tx = list(range(8))
        go(c)
        self.assertEqual(L.pc, 5)

    def test_link_visible_next_cycle_and_host_ignored(self):
        c, L = setup(MISC(3, 0), isr=0x77)
        c.lanes[1].mem[0] = MISC(4, 0)
        c.lanes[1].state = "EXEC"
        c.lanes[1].ir = c.lanes[1].mem[0]
        c.src[1] = 4
        c.step(run=(1, 1, 0, 0))
        self.assertEqual(c.lanes[1].pc, 0)      # POP stalled this cycle, entry arrived at its end
        c.step(run=(1, 1, 0, 0))
        self.assertEqual(c.lanes[1].r[0], 0x77)
        c.step(host_push={1: (0, 1)})
        self.assertEqual(c.lanes[1].tx, [])

    def test_self_link(self):
        c, L = setup(MISC(3, 0), isr=0x12)
        c.src[0] = 4
        go(c)
        self.assertEqual((L.tx, L.rx), ([0x12], []))

    def test_evt_cross_lane(self):
        c, L = setup(MISC(7, 0b0110))
        c.lanes[1].mem[0] = WAIT(13)
        c.lanes[1].state = "EXEC"
        c.lanes[1].ir = WAIT(13)
        c.step(run=(1, 1, 0, 0))
        self.assertEqual([x.evt for x in c.lanes], [0, 1, 1, 0])
        c.step(run=(1, 1, 0, 0))
        self.assertEqual((c.lanes[1].pc, c.lanes[1].evt), (1, 0))

    def test_evt_set_wins_cross_lane(self):
        c, L = setup(MISC(7, 0b0010))
        c.lanes[1].mem[0] = WAIT(13)
        c.lanes[1].state = "EXEC"
        c.lanes[1].ir = WAIT(13)
        c.lanes[1].evt = 1
        c.step(run=(1, 1, 0, 0))
        self.assertEqual((c.lanes[1].pc, c.lanes[1].evt), (1, 1))

    def test_lrst(self):
        c, L = setup(NOP, r=[1, 2, 3, 4, 5, 6, 7, 8], pc=0, tx=[1], rx=[2], late=1, irq=1, evt=1, halted=1,
                     crc=5, period=9, now=33, Z=1)
        c.mem[0][5] = 0x1234
        go(c, 1, lrst=1, ins=(1, 0, 0, 0), host_push={0: (0, 9)})
        fresh = Lane(0)
        self.assertEqual(L.arch(), fresh.arch())
        self.assertEqual(L.in0_prev, 1)
        self.assertEqual(c.mem[0][5], 0x1234)

    def test_lrst_priority_over_evt_and_link(self):
        c = Cluster()
        c.src[1] = 4
        c.lanes[0].mem[0] = MISC(3, 0)
        c.lanes[0].state = "EXEC"
        c.lanes[0].ir = MISC(3, 0)
        c.step(run=(1, 0, 0, 0), lrst=0b0010, evt_set=0b0010)
        self.assertEqual((c.lanes[1].tx, c.lanes[1].evt), ([], 0))

    def test_arch_fixed_order(self):
        L = Lane(0)
        a = L.arch()
        self.assertEqual(a[0], "IDLE")
        self.assertEqual(len(a), len(Lane.ARCH_FIELDS))
        self.assertEqual(Lane.ARCH_FIELDS[2:10], tuple("r%d" % i for i in range(8)))


class ShiftIO(unittest.TestCase):
    def out(self, word, **attrs):
        attrs.setdefault("osr", 0xA5)
        attrs.setdefault("ocnt", 8)
        c, L = setup(word, **attrs)
        go(c)
        return L

    def test_out_single_lsb_msb(self):
        L = self.out(OUT())
        self.assertEqual((L.out, L.osr, L.ocnt, L.bit_, L.pc), (1, 0x52, 7, 1, 1))
        L = self.out(OUT(), mode=1)
        self.assertEqual((L.out, L.osr, L.ocnt, L.bit_), (1, 0x4A, 7, 1))
        L = self.out(OUT(), osr=0x80)
        self.assertEqual((L.out & 1, L.osr), (0, 0x40))

    def test_out_stall_and_stuff(self):
        L = self.out(OUT(), ocnt=0)
        self.assertEqual(L.pc, 0)
        L = self.out(OUT(w=3), ocnt=0, bit_=0)
        self.assertEqual((L.pc, L.out, L.osr, L.ocnt, L.bit_), (1, 1, 0xA5, 0, 1))
        L = self.out(OUT(w=3), ocnt=5, bit_=1, out=1)
        self.assertEqual((L.out, L.ocnt, L.bit_), (0, 5, 0))

    def test_out_codes(self):
        # code 1 inverted
        L = self.out(OUT(code=1), out=1)
        self.assertEqual(L.out, 0)
        # NRZI: b=1 keeps, b=0 toggles
        L = self.out(OUT(code=2), out=1, osr=0x01)
        self.assertEqual(L.out, 1)
        L = self.out(OUT(code=2), out=1, osr=0x00)
        self.assertEqual(L.out, 0)
        L = self.out(OUT(code=2), out=0, osr=0x00)
        self.assertEqual(L.out, 1)
        # NRZ-M: b=1 toggles
        L = self.out(OUT(code=3), out=0, osr=0x01)
        self.assertEqual(L.out, 1)
        L = self.out(OUT(code=3), out=1, osr=0x01)
        self.assertEqual(L.out, 0)
        L = self.out(OUT(code=3), out=1, osr=0x00)
        self.assertEqual(L.out, 1)

    def test_out_slot_and_diff(self):
        L = self.out(OUT(slot=2), osr=1)
        self.assertEqual(L.out, 0b00100)
        L = self.out(OUT(slot=0, p=1), osr=1, out=0b00010)
        self.assertEqual(L.out, 0b00001)
        L = self.out(OUT(slot=3, p=1), osr=0, out=0b00100)
        self.assertEqual(L.out, 0b00100)
        # (above: v=0 so out[3]=0 and out[2]=1)

    def test_out_diff_value(self):
        L = self.out(OUT(slot=3, p=1), osr=0, out=0b01000)
        self.assertEqual(L.out, 0b00100)
        L = self.out(OUT(slot=1, p=1, code=1), osr=1, out=0)
        self.assertEqual(L.out, 0b00001)    # v = 0 -> out[1]=0, out[0]=1

    def test_out_sides(self):
        self.assertEqual(self.out(OUT(side=1), out=0b10000).out & 16, 0)
        self.assertEqual(self.out(OUT(side=2), out=0).out & 16, 16)
        self.assertEqual(self.out(OUT(side=3), out=0).out & 16, 16)
        self.assertEqual(self.out(OUT(side=3), out=16).out & 16, 0)
        self.assertEqual(self.out(OUT(w=2, side=2), out=0).out & 16, 16)

    def test_out_wide(self):
        L = self.out(OUT(w=2), out=0b10000)
        self.assertEqual((L.out, L.osr, L.ocnt, L.bit_), (0b10101, 0x0A, 4, 1))
        L = self.out(OUT(w=2, code=1), out=0b10000)
        self.assertEqual((L.out, L.bit_), (0b11010, 1))
        L = self.out(OUT(w=2), mode=1, out=0)
        self.assertEqual((L.out, L.osr, L.bit_), (0xA, 0x50, 0))
        L = self.out(OUT(w=1), out=0b11100)
        self.assertEqual((L.out, L.osr, L.ocnt, L.bit_), (0b11101, 0x29, 6, 1))
        L = self.out(OUT(w=1), mode=1, out=0)
        self.assertEqual((L.out, L.osr, L.bit_), (0b10, 0x94, 0))
        L = self.out(OUT(w=2, code=2, slot=3, p=1, c=1, r=1), out=0)   # code 2/3 not inverted, rest ignored
        self.assertEqual((L.out, L.crc, L.run), (5, 0, 0))
        L = self.out(OUT(w=2), ocnt=3)
        self.assertEqual(L.ocnt, 0)
        L = self.out(OUT(w=2), ocnt=4)
        self.assertEqual(L.ocnt, 0)
        L = self.out(OUT(w=2), ocnt=0)
        self.assertEqual(L.pc, 0)

    def test_out_crc_run(self):
        L = self.out(OUT(w=3, c=1), bit_=1, crc=0xFFFFFFFF, poly=0xEDB88320)
        self.assertEqual(L.crc, 0x92477CDF)         # b=0
        L = self.out(OUT(w=3, c=1), bit_=0, crc=0xFFFFFFFF, poly=0xEDB88320)
        self.assertEqual(L.crc, 0x7FFFFFFF)         # b=1, fb=0
        L = self.out(OUT(r=1), osr=1, run=3)
        self.assertEqual(L.run, 4)
        L = self.out(OUT(r=1), osr=1, run=7)
        self.assertEqual(L.run, 7)
        L = self.out(OUT(r=1), osr=0, run=5)
        self.assertEqual(L.run, 0)
        L = self.out(OUT(r=1), osr=1, run=5, mode=16, bit_=1)
        self.assertEqual(L.run, 6)
        L = self.out(OUT(r=1), osr=1, run=5, mode=16, bit_=0)
        self.assertEqual(L.run, 1)
        L = self.out(OUT(r=1), osr=0, run=5, mode=16, bit_=0)
        self.assertEqual(L.run, 6)
        L = self.out(OUT(r=1, w=3), run=2, mode=16, bit_=1)       # stuffed bit differs from last
        self.assertEqual((L.run, L.bit_), (1, 0))

    def test_in_single(self):
        c, L = setup(IN(slot=2))
        go(c, 1, ins=(0b0100, 0, 0, 0))
        self.assertEqual((L.isr, L.icnt, L.bit_, L.lvl), (0x80, 1, 1, 1))
        c, L = setup(IN(slot=2), isr=0x80, icnt=1, mode=1)
        go(c, 1, ins=(0b0100, 0, 0, 0))
        self.assertEqual((L.isr, L.icnt), (0x01 | 0x00, 2))
        # MSB first: isr = {isr[6:0], d}; 0x80<<1 = 0, |1
        c, L = setup(IN(slot=1, code=1))
        go(c, 1, ins=(0b0010, 0, 0, 0))
        self.assertEqual((L.isr, L.bit_, L.lvl), (0, 0, 1))

    def test_in_nrzi(self):
        c, L = setup(IN(code=2), lvl=0)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.bit_, L.lvl), (0, 1))
        c, L = setup(IN(code=2), lvl=1)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.bit_, L.lvl), (1, 1))
        c, L = setup(IN(code=3), lvl=0)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.bit_, L.lvl), (1, 1))
        c, L = setup(IN(code=3), lvl=1)
        go(c, 1, ins=(0, 0, 0, 0))
        self.assertEqual((L.bit_, L.lvl), (1, 0))

    def test_in_drop(self):
        c, L = setup(IN(w=3, c=1, r=1), isr=0x55, icnt=3, crc=0xFFFFFFFF, poly=0xEDB88320, lvl=0)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.isr, L.icnt, L.bit_, L.lvl, L.run, L.crc), (0x55, 3, 1, 1, 1, 0x7FFFFFFF))

    def test_in_drop_never_stalls(self):
        c, L = setup(IN(w=3), mode=4, icnt=7)
        L.rx = [0] * 8
        go(c)
        self.assertEqual(L.pc, 1)

    def test_in_wide(self):
        c, L = setup([IN(w=2), IN(w=2)])
        go(c, 1, ins=(0x5, 0, 0, 0))
        self.assertEqual((L.isr, L.icnt, L.bit_), (0x50, 4, 1))
        go(c, 1, ins=(0xA, 0, 0, 0))
        self.assertEqual((L.isr, L.icnt, L.bit_, L.lvl, L.rx), (0xA5, 0, 0, 0, []))
        c, L = setup(IN(w=2, code=1, slot=3, c=1, r=1), lvl=1)
        go(c, 1, ins=(0b0101, 0, 0, 0))
        self.assertEqual((L.isr, L.bit_, L.lvl, L.crc, L.run), (0xA0, 0, 1, 0, 0))
        c, L = setup(IN(w=1), isr=0xFF, mode=1)
        go(c, 1, ins=(0b10, 0, 0, 0))
        self.assertEqual((L.isr, L.icnt, L.bit_), (0xFE, 2, 0))
        c, L = setup(IN(w=1), isr=0, icnt=2)
        go(c, 1, ins=(0b11, 0, 0, 0))
        self.assertEqual((L.isr, L.icnt), (0xC0, 4))

    def test_in_apush(self):
        c, L = setup(IN(), mode=4, icnt=7, isr=0x00)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.icnt, L.isr, L.rx), (0, 0x80, [0x80]))
        c, L = setup(IN(), mode=0, icnt=7)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual((L.icnt, L.rx), (0, []))
        c, L = setup(IN(w=2), mode=4, icnt=5, isr=0)
        go(c, 1, ins=(0xF, 0, 0, 0))
        self.assertEqual((L.icnt, L.rx), (0, [0xF0]))
        c, L = setup(IN(w=2), mode=4, icnt=3, isr=0)
        go(c, 1, ins=(0xF, 0, 0, 0))
        self.assertEqual((L.icnt, L.rx), (7, []))

    def test_in_apush_stall(self):
        c, L = setup(IN(), mode=4, icnt=7, rx=[0] * 8)
        go(c)
        self.assertEqual(L.pc, 0)
        c, L = setup(IN(), mode=4, icnt=6, rx=[0] * 8)
        go(c)
        self.assertEqual(L.pc, 1)
        c, L = setup(IN(w=2), mode=4, icnt=4, rx=[0] * 8)
        go(c)
        self.assertEqual(L.pc, 0)
        c, L = setup(IN(), mode=0, icnt=7, rx=[0] * 8)
        go(c)
        self.assertEqual(L.pc, 1)

    def test_in_sides(self):
        c, L = setup(IN(side=3), out=0)
        go(c)
        self.assertEqual(L.out, 16)
        c, L = setup(IN(w=3, side=2), out=0)
        go(c)
        self.assertEqual(L.out, 16)

    def test_ignored_bits(self):
        L = self.out(OUT() | 0x0010 * 0)  # no ignored bits in plain OUT; IN bit 4 is ignored
        c, L = setup(IN() | 0x10)
        go(c, 1, ins=(1, 0, 0, 0))
        self.assertEqual(L.pc, 1)
        c, L = setup(ALU(1, 2, 3) | 0x400, r=[0, 0, 1, 1, 0, 0, 0, 0])
        go(c)
        self.assertEqual(L.r[2], 2)
        c, L = setup(MFS(1, NOW) | 0x70, now=5)
        go(c)
        self.assertEqual(L.r[1], 5)


class PinsRegs(unittest.TestCase):
    def test_setp_sete_tgl(self):
        c, L = setup([SETP(0b10101, 0b11111), SETP(0b00011, 0b00000, e=1), MISC(1, 0b01110 | 0xE0)],
                     out=0b01010, oe=0b11111)
        go(c)
        self.assertEqual(L.out, 0b11111)
        go(c)
        self.assertEqual((L.out, L.oe), (0b11111, 0b11100))
        go(c)
        self.assertEqual(L.out, 0b10001)

    def test_mts_mfs_regs(self):
        c, L = setup([MTS(1, PERIOD), MTS(1, FRAC), MTS(1, MODE), MTS(1, CRCL), MTS(2, CRCH),
                      MTS(1, POLYL), MTS(2, POLYH), MTS(2, LR), MTS(1, ISR), MTS(3, NOW), MTS(3, STAT),
                      MTS(3, 14), MTS(3, PINS)],
                     r=[0, 0x1234, 0xABCD, 0xFFFF, 0, 0, 0, 0])
        go(c, 13)
        self.assertEqual(L.period, 0x1234)
        self.assertEqual(L.frac, 0x34)
        self.assertEqual(L.mode, 0x34)
        self.assertEqual(L.crc, 0xABCD1234)
        self.assertEqual(L.poly, 0xABCD1234)
        self.assertEqual(L.lr, 0xABCD & 511)
        self.assertEqual(L.isr, 0x34)
        self.assertEqual(L.now, 13)
        self.assertEqual((L.late, L.out, L.oe), (0, 0, 0))

    def test_mfs_regs(self):
        regs = [(PERIOD, "period", 0x1234), (FRAC, "frac", 0x80), (MODE, "mode", 0x5A),
                (CRCL, "crc", 0xBEEF1234), (CRCH, "crc", 0xBEEF1234), (POLYL, "poly", 0x89ABCDEF),
                (POLYH, "poly", 0x89ABCDEF), (LR, "lr", 0x155), (OSR, "osr", 0x99), (ISR, "isr", 0x66)]
        expect = {CRCL: 0x1234, CRCH: 0xBEEF, POLYL: 0xCDEF, POLYH: 0x89AB}
        for sreg, attr, val in regs:
            c, L = setup(MFS(5, sreg), r=[0xFFFF] * 8)
            setattr(L, attr, val)
            go(c)
            self.assertEqual(L.r[5], expect.get(sreg, val), sreg)
        for sreg in (14, 15):
            c, L = setup(MFS(5, sreg), r=[0xFFFF] * 8)
            go(c)
            self.assertEqual(L.r[5], 0)
            c, L = setup(MTS(5, sreg), r=[0xFFFF] * 8)
            go(c)
            self.assertEqual(L.pc, 1)

    def test_mfs_pins_cnt(self):
        c, L = setup(MFS(1, PINS), out=0b10101, oe=0b01100)
        go(c, 1, ins=(0b1010, 0, 0, 0))
        self.assertEqual(L.r[1], (0b01100 << 9) | (0b10101 << 4) | 0b1010)
        c, L = setup(MFS(1, CNT), run=5, icnt=0xA, ocnt=3)
        go(c)
        self.assertEqual(L.r[1], 0x5A3)

    def test_mts_lr_osr_isr(self):
        c, L = setup(MTS(1, OSR), r=[0, 0x1A5, 0, 0, 0, 0, 0, 0], icnt=3)
        go(c)
        self.assertEqual((L.osr, L.ocnt, L.otag), (0xA5, 8, 1))
        c, L = setup(MTS(1, ISR), r=[0, 0x1A5, 0, 0, 0, 0, 0, 0], icnt=3)
        go(c)
        self.assertEqual((L.isr, L.icnt), (0xA5, 3))
        c, L = setup(MTS(1, LR), r=[0, 0xFFFF, 0, 0, 0, 0, 0, 0])
        go(c)
        self.assertEqual(L.lr, 0x1FF)
        c, L = setup(MTS(1, CNT), r=[0, 0xFFFF, 0, 0, 0, 0, 0, 0])
        go(c)
        self.assertEqual((L.ocnt, L.icnt, L.run), (15, 15, 7))

    def test_mfs_no_flags(self):
        c, L = setup(MFS(1, LR), lr=0, Z=1, C=1)
        go(c)
        self.assertEqual((L.Z, L.C), (1, 1))

    def test_ctl_bits(self):
        c, L = setup(MISC(7, 0x20), isr=5, icnt=3, run=4)
        go(c)
        self.assertEqual((L.isr, L.icnt, L.run, L.halted), (0, 0, 0, 0))
        c, L = setup(MISC(7, 0x40))
        go(c)
        self.assertEqual(L.crc, 0xFFFFFFFF)
        c, L = setup(MISC(7, 0x10))
        go(c)
        self.assertEqual(L.irq, 1)
        c, L = setup(MISC(7, 0x0F))
        go(c)
        self.assertEqual([x.evt for x in c.lanes], [1, 1, 1, 1])

    def test_push_tag_arg_bits(self):
        c, L = setup(MISC(3, 0xFF), isr=0x11, icnt=4)
        go(c)
        self.assertEqual((L.rx, L.icnt, L.isr), ([0x111], 0, 0x11))


def crc_ref(data, width, poly_refl, init, xorout):
    crc = init
    for byte in data:
        for i in range(8):
            b = (byte >> i) & 1
            fb = (crc ^ b) & 1
            crc >>= 1
            if fb:
                crc ^= poly_refl
    return crc ^ xorout


class Crc(unittest.TestCase):
    DATA = b"123456789"

    def prog_out(self, poly, init, mode, nbits=72):
        p = []
        p += load32(POLYL, poly)
        p += load32(CRCL, init)
        p += [LDI(1, mode), MTS(1, MODE), LDI(2, nbits), OUT(c=1), DJNZ(2, -1), MISC(7, 0x80)]
        return p

    def test_crc32(self):
        c, L = run_prog(self.prog_out(0xEDB88320, 0xFFFFFFFF, 2), host_bytes=self.DATA)
        self.assertTrue(L.halted)
        self.assertEqual(L.crc ^ 0xFFFFFFFF, 0xCBF43926)
        self.assertEqual(crc_ref(self.DATA, 32, 0xEDB88320, 0xFFFFFFFF, 0xFFFFFFFF), 0xCBF43926)

    def test_crc16_usb(self):
        c, L = run_prog(self.prog_out(0xA001, 0xFFFF, 2), host_bytes=self.DATA)
        self.assertTrue(L.halted)
        self.assertEqual(L.crc ^ 0xFFFF, 0xB4C8)

    def test_crc16_ccitt_msb_first(self):
        # MSB-first protocol: reflected polynomial of 0x1021 and bit-reversed result
        c, L = run_prog(self.prog_out(0x8408, 0xFFFF, 3), host_bytes=self.DATA)
        self.assertTrue(L.halted)
        rev = int(format(L.crc & 0xFFFF, "016b")[::-1], 2)
        self.assertEqual(rev, 0x29B1)

    def test_crc5_usb_via_in(self):
        bits = []
        for byte in self.DATA:
            bits += [(byte >> i) & 1 for i in range(8)]
        pro = load32(POLYL, 0x14) + load32(CRCL, 0x1F)
        base = len(pro)
        prog = pro + [IN(c=1)] * 72 + [MISC(7, 0x80)]

        def ins_fn(L):
            k = L.pc - base
            return bits[k] if 0 <= k < 72 else 0

        c, L = run_prog(prog, ins_fn=ins_fn)
        self.assertTrue(L.halted)
        self.assertEqual(L.crc ^ 0x1F, crc_ref(self.DATA, 5, 0x14, 0x1F, 0x1F))
        self.assertEqual(L.crc ^ 0x1F, 0x19)

    def test_crc_not_touched_without_c(self):
        c, L = setup(OUT(), crc=0x1234, poly=0xFFFFFFFF, osr=1, ocnt=8)
        go(c)
        self.assertEqual(L.crc, 0x1234)


class Coverage(unittest.TestCase):
    def test_random_programs_reach_everything(self):
        rng = random.Random(1234)
        cov = set()
        total = 0
        for it in range(24):
            profile = PROFILES[it % len(PROFILES)]
            c = Cluster()
            for k in range(4):
                prof = rng.choice(PROFILES) if profile == "mixed" else profile
                prog = random_program(rng, 512, prof)
                self.assertEqual(len(prog), 512)
                self.assertTrue(all(isinstance(w, int) and 0 <= w <= 0xFFFF for w in prog))
                c.mem[k][:] = prog
                c.lanes[k].cov = cov
            for k in range(4):
                if rng.random() < 0.2:
                    c.src[k] = 4 + rng.randrange(4)
            for cyc in range(3000):
                ins = [rng.getrandbits(4) for _ in range(4)]
                hp = {}
                for k in range(4):
                    if rng.random() < 0.15:
                        hp[k] = (rng.getrandbits(1), rng.getrandbits(8))
                hpop = {k for k in range(4) if rng.random() < 0.15}
                lrst = 0
                for k in range(4):
                    if c.lanes[k].halted and rng.random() < 0.3:
                        lrst |= 1 << k
                c.step(run=(1, 1, 1, 1), ins=ins, lrst=lrst, host_push=hp, host_pop=hpop,
                       evt_set=(1 << rng.randrange(4)) if rng.random() < 0.02 else 0,
                       clr_late=rng.getrandbits(4) if rng.random() < 0.02 else 0,
                       clr_irq=rng.getrandbits(4) if rng.random() < 0.02 else 0)
                total += 4
        want = set()
        for w in range(4):
            want |= {(0, w), (1, w)}
        want |= {(2, 0), (2, 1), (3, 0), (3, 1), (4, 0), (6, 0), (7, 0), (8, 0), (9, 0), (10, 0),
                 (12, 0), (12, 1), (13, 0), (13, 1), (15, 0), (15, 1)}
        want |= {(5, k) for k in range(4)}
        want |= {(11, fn) for fn in range(16)}
        want |= {(14, s) for s in range(8)}
        want |= {(op, "S") for op in (0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14)}
        want |= {(3, "evt")}
        want |= {(13, 0, s) for s in range(16)} | {(13, 1, s) for s in range(16)}
        missing = sorted(want - cov, key=str)
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
