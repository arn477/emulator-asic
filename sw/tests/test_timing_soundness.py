"""Soundness of the static timing checker against the golden model.

Random assembly programs (straight-line, forward branches, anchored loops, `.bound` loops on
djnz / br / jmp, `wait` / `wait.t` with `br z`, indirect `jr` / `ret` with `.targets`, calls, FIFO
instructions) are assembled and run on the cycle-accurate model.  Two environments:
- FIFO programs: FIFOs that never stall (the TX FIFO is kept full, the RX FIFO drained -- the
  checker's stated assumption for pull / pop / push / psh);
- shift-register programs (no FIFO instruction): the TX FIFO stays EMPTY, so an `@out` is only
  accepted when the checker proves the OSR is loaded (`mts osr`, `br oe` guard).
The property: if the checker reports no violation and no warning, the lane's sticky LATE flag stays 0.
"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from metronome.asm import AsmError, assemble  # noqa: E402
from metronome.model import Cluster  # noqa: E402

N_PROGRAMS = int(os.environ.get("TIMING_PROP_N", "1500"))


def gen(rng, fifo=True):
    P = rng.choice((3, 4, 5, 6, 8, 10, 12, 16))
    apull = fifo and rng.random() < 0.5
    L = []
    n_label = [0]

    def label():
        n_label[0] += 1
        return "L%d" % n_label[0]

    def at():
        return "@" if rng.random() < 0.4 else ""

    def simple(depth=0):
        r = rng.random()
        if r < 0.22:
            return ["nop"]
        if r < 0.40:
            return ["@nop"]
        if r < 0.47:
            return ["@setp d%d=%d" % (rng.randrange(4), rng.randrange(2))]
        if r < 0.53:
            return ["dly %d" % rng.randrange(0, 7)]
        if r < 0.57:
            return ["dly.t %d" % rng.randrange(1, 3)]
        if r < 0.63:
            return ["%sld r1, [r7+%d]" % (at(), rng.randrange(4))]
        if r < 0.67:
            return ["%sst r1, [r7+%d]" % (at(), rng.randrange(4))]
        if r < 0.71:
            return ["ldi r%d, %d" % (rng.randrange(1, 6), rng.randrange(0, 20))]
        if r < 0.74:
            return ["addi r%d, %d" % (rng.randrange(1, 6), rng.randrange(-3, 4))]
        if r < 0.77:
            return ["cmpi r%d, %d" % (rng.randrange(1, 6), rng.randrange(0, 4))]
        if r < 0.82:
            if not fifo:
                g = label()
                return rng.choice((["ldi r3, %d" % rng.randrange(1, 256), "mts osr, r3"],
                                   ["@out d0", "@out d1, inv"],
                                   ["br oe, " + g, "@out d0", g + ":"]))
            return [rng.choice(("pull", "pop r5", "psh r5", "push"))]
        if r < 0.86 and not fifo:
            return [rng.choice(("@out d0", "@in i0", "@out d1, inv", "@in i0, crc"))]
        if r < 0.90 and apull:
            return [rng.choice(("@out d0", "@in i0", "@out d1, inv", "@in i0, crc"))]
        if r < 0.93 and rng.random() < 0.5:
            cond = rng.choice(("p0", "!p0", "p1", "!p1"))
            w = [rng.choice(("wait %s", "wait.t %s")) % cond]
            if w[0].startswith("wait.t") and rng.random() < 0.8:
                g = label()
                w += ["br %s, %s" % (rng.choice(("z", "!z")), g), rng.choice(("@nop", "nop")), g + ":"]
            return w
        if r < 0.93:
            return ["sync %d" % rng.randrange(1, P + 1)]
        if r < 0.95:
            return ["sync %s" % rng.choice(("1/4", "1/2", "3/4", "1/1"))]
        if r < 0.98:
            return ["call fn%d" % rng.randrange(2)]
        return ["nop"]

    in_fn = False

    def block(k, depth=0):
        out = []
        for _ in range(k):
            r = rng.random()
            if r < 0.12 and depth < 2:
                lab, cnt = label(), rng.randrange(2, 6)
                out.append("ldi r6, %d" % cnt)
                out.append("%s:" % lab)
                body = block(rng.randrange(1, 4), depth + 1)
                if rng.random() < 0.5:
                    body.append("@nop")           # anchored loop
                    out += body
                    out.append("djnz r6, %s" % lab)
                else:
                    out += body + [".bound %d" % (cnt - 1), "djnz r6, %s" % lab]
            elif r < 0.17 and depth == 0:
                lab, cnt, reg = label(), rng.randrange(2, 6), "r6"
                out.append("ldi %s, %d" % (reg, cnt))
                out.append("%s:" % lab)
                body = block(rng.randrange(1, 4), depth + 1)
                if rng.random() < 0.5:
                    out += body + ["addi %s, -1" % reg, ".bound %d" % (cnt - 1), "br !z, %s" % lab]
                else:
                    end = label()
                    out += body + ["addi %s, -1" % reg, "br z, %s" % end, ".bound %d" % (cnt - 1), "jmp %s" % lab, "%s:" % end]
            elif r < 0.185 and depth == 0 and not in_fn:
                # a wait.t loop: every pass may take more than a period, the loop exits through djnz to an `@` (or
                # through the timeout branch to a `sync`)
                lab, y = label(), label()
                out += ["ldi r6, %d" % rng.randrange(2, 7), "%s:" % lab, "dly %d" % rng.randrange(0, P + 2)]
                out += ["nop"] * rng.randrange(0, 3)
                out += ["wait.t %s" % rng.choice(("p0", "!p0", "p1")), "br %s, %s" % (rng.choice(("z", "!z")), y),
                        "djnz r6, %s" % lab, "nop", "@nop", "%s:" % y, "sync %d" % rng.randrange(1, P + 1)]
            elif r < 0.20 and depth < 2 and not in_fn:
                a, b = label(), label()
                out += ["lea r5, %s" % rng.choice((a, b)), ".targets %s, %s" % (a, b), "jr r5"]
                out += block(rng.randrange(1, 3), depth + 1) + ["%s:" % a]
                out += block(rng.randrange(1, 3), depth + 1) + ["%s:" % b]
            elif r < 0.22 and depth < 2 and not in_fn:
                x = label()
                out += ["lea r5, %s" % x, "mts lr, r5", ".targets %s" % x, "ret", "%s:" % x]
            elif r < 0.30:
                lab = label()
                cond = rng.choice(("z", "!z", "c", "!c", "p0", "!p0", "al"))
                out.append("br %s, %s" % (cond, lab))
                out += block(rng.randrange(1, 4), depth + 1)
                out.append("%s:" % lab)
            else:
                out += simple(depth)
        return out

    L.append(".period %d" % P)
    L.append("li r7, 400")           # data base for ld / st: never into the code
    L.append("ldi r0, %d" % P)
    L.append("mts period, r0")
    if apull:
        L.append("ldi r0, 2")
        L.append("mts mode, r0")
    L.append("sync %s" % rng.choice((str(P), str(max(1, P // 2)), "1/1", "1/2")))
    L += block(rng.choice((rng.randrange(3, 9), rng.randrange(6, 30))))
    L.append("halt")
    in_fn = True
    for f in range(2):
        L.append("fn%d:" % f)
        L += [x for x in block(rng.randrange(1, 5), 2) if not x.startswith("call")]
        L.append("ret")
    return "\n".join(L) + "\n"


def run_model(words, cycles=6000, fifo=True):
    c = Cluster()
    c.mem[0][:len(words)] = words
    ln = c.lanes[0]
    rng = random.Random(1)
    for _ in range(cycles):
        hp = {0: (0, rng.randrange(256))} if fifo and len(ln.tx) < 8 else None
        c.step(run=(1, 0, 0, 0), ins=(rng.randrange(2), 0, 0, 0), host_push=hp, host_pop=(0,))
        if ln.halted:
            break
    return ln


class TimingSoundnessProperty(unittest.TestCase):
    def test_no_diagnostic_implies_no_late(self):
        accepted = rejected = 0
        for seed in range(N_PROGRAMS):
            fifo = seed % 3 != 2          # every third program uses no FIFO instruction and an empty TX FIFO
            src = gen(random.Random(seed), fifo)
            try:
                p = assemble(src, filename="rand%d" % seed)
            except AsmError as e:
                if "out of range" not in str(e):      # a long random program can exceed the branch range
                    raise
                continue
            if p.timing_diagnostics():
                rejected += 1
                continue
            accepted += 1
            ln = run_model(p.words, fifo=fifo)
            self.assertEqual(ln.late, 0, "seed %d: checker found nothing but LATE is set\n%s" % (seed, src))
        # the property must not be vacuous
        self.assertGreater(accepted, N_PROGRAMS // 10, (accepted, rejected))
        self.assertGreater(rejected, 0)


def wait_loop(P, B, C, n):
    """A wait.t loop whose pass takes dly B + C nops + wait + br + djnz cycles; exits through djnz to an `@` or through the
    timeout branch to a sync (the shape behind the reviewer's counterexample)."""
    return (".period %d\nldi r0, %d\nmts period, r0\nsync 1\n@nop\nldi r6, %d\nL: dly %d\n%swait.t p1\nbr !z, Y\n"
            "djnz r6, L\nnop\n@nop\nhalt\nY: sync 1\nhalt\n" % (P, P, n, B, "nop\n" * C))


def wait_after_tick(P, B):
    """`dly B` may be longer than the period: the wait then consumes a tick that is already pending."""
    return ".period %d\nsync 1\n@setp d2=0\ndly %d\nwait.t p1\nbr !z, L1\n@nop\nL1: halt\n" % (P, B)


class TimingSoundnessShapes(unittest.TestCase):
    """Deterministic shapes, so that the default run catches a regression of the wait.t handling."""

    def check(self, src, rejected):
        p = assemble(src)
        diags = p.timing_diagnostics()
        if not diags:
            self.assertEqual(run_model(p.words, 1500).late, 0, "checker found nothing but LATE is set\n" + src)
        else:
            rejected.append(src)

    def test_wait_loops(self):
        rejected, n = [], 0
        for P in (3, 4, 5, 6, 8, 10):
            for B in range(0, P + 3):
                for C in range(3):
                    for cnt in (2, 3, 6):
                        n += 1
                        self.check(wait_loop(P, B, C, cnt), rejected)
        self.assertGreater(len(rejected), 0)
        self.assertLess(len(rejected), n)           # not everything is rejected: the check is not vacuous
        for t in ((5, 3, 0, 6), (6, 4, 0, 6), (8, 6, 0, 6)):
            self.assertTrue(assemble(wait_loop(*t)).timing_diagnostics(), t)

    def test_wait_after_the_tick(self):
        rejected, n = [], 0
        for P in (3, 4, 5, 8):
            for B in range(0, P + 3):
                n += 1
                self.check(wait_after_tick(P, B), rejected)
        self.assertTrue(0 < len(rejected) < n)


if __name__ == "__main__":
    unittest.main()
