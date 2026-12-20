"""Soundness of the static timing checker against the golden model.

Random assembly programs (straight-line, forward branches, anchored and `.bound` loops, calls,
FIFO instructions) are assembled and run on the cycle-accurate model with FIFOs that never
stall (the TX FIFO is kept full, the RX FIFO drained -- the checker's stated assumption).  The
property: if the checker reports no violation and no warning, the lane's sticky LATE flag stays 0.
"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from metronome.asm import assemble  # noqa: E402
from metronome.model import Cluster  # noqa: E402

N_PROGRAMS = int(os.environ.get("TIMING_PROP_N", "400"))


def gen(rng):
    P = rng.choice((3, 4, 5, 6, 8, 10, 12, 16))
    apull = rng.random() < 0.5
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
            return ["%sld r1, [r2+%d]" % (at(), rng.randrange(4))]
        if r < 0.67:
            return ["%sst r1, [r2+%d]" % (at(), rng.randrange(4))]
        if r < 0.71:
            return ["ldi r%d, %d" % (rng.randrange(1, 6), rng.randrange(0, 20))]
        if r < 0.74:
            return ["addi r%d, %d" % (rng.randrange(1, 6), rng.randrange(-3, 4))]
        if r < 0.77:
            return ["cmpi r%d, %d" % (rng.randrange(1, 6), rng.randrange(0, 4))]
        if r < 0.82:
            return [rng.choice(("pull", "pop r5", "psh r5", "push"))]
        if r < 0.90 and apull:
            return [rng.choice(("@out d0", "@in i0", "@out d1, inv", "@in i0, crc"))]
        if r < 0.93:
            return ["sync %d" % rng.randrange(1, P + 1)]
        if r < 0.95:
            return ["sync %s" % rng.choice(("1/4", "1/2", "3/4", "1/1"))]
        if r < 0.98:
            return ["call fn%d" % rng.randrange(2)]
        return ["nop"]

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
            elif r < 0.25:
                lab = label()
                cond = rng.choice(("z", "!z", "c", "!c", "p0", "!p0", "al"))
                out.append("br %s, %s" % (cond, lab))
                out += block(rng.randrange(1, 4), depth + 1)
                out.append("%s:" % lab)
            else:
                out += simple(depth)
        return out

    L.append(".period %d" % P)
    L.append("ldi r0, %d" % P)
    L.append("mts period, r0")
    if apull:
        L.append("ldi r0, 2")
        L.append("mts mode, r0")
    L.append("sync %s" % rng.choice((str(P), str(max(1, P // 2)), "1/1", "1/2")))
    L += block(rng.randrange(6, 30))
    L.append("halt")
    for f in range(2):
        L.append("fn%d:" % f)
        L += [x for x in block(rng.randrange(1, 5), 2) if not x.startswith("call")]
        L.append("ret")
    return "\n".join(L) + "\n"


def run_model(words, cycles=6000):
    c = Cluster()
    c.mem[0][:len(words)] = words
    ln = c.lanes[0]
    rng = random.Random(1)
    for _ in range(cycles):
        hp = {0: (0, rng.randrange(256))} if len(ln.tx) < 8 else None
        c.step(run=(1, 0, 0, 0), ins=(rng.randrange(2), 0, 0, 0), host_push=hp, host_pop=(0,))
        if ln.halted:
            break
    return ln


class TimingSoundnessProperty(unittest.TestCase):
    def test_no_diagnostic_implies_no_late(self):
        accepted = rejected = 0
        for seed in range(N_PROGRAMS):
            src = gen(random.Random(seed))
            p = assemble(src, filename="rand%d" % seed)
            if p.timing_diagnostics():
                rejected += 1
                continue
            accepted += 1
            ln = run_model(p.words)
            self.assertEqual(ln.late, 0, "seed %d: checker found nothing but LATE is set\n%s" % (seed, src))
        # the property must not be vacuous
        self.assertGreater(accepted, N_PROGRAMS // 10, (accepted, rejected))
        self.assertGreater(rejected, 0)


if __name__ == "__main__":
    unittest.main()
