#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Random lockstep check of the RTL against the golden model.

    python scripts/lockstep.py [--seeds 16] [--first 1] [--cycles 8000] [-j 8]

Every seed gets new random programs, pins and host traffic. The simulator writes
a trace; this script replays it on sw/metronome/model.py and compares the whole
state of all four lanes before every clock edge, and all memories at the end. Exit code 0 only if every seed ran
to the end and matched.
"""
import argparse
import concurrent.futures as cf
import os
import random
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "sw"))
from metronome.disasm import disassemble  # noqa: E402
from metronome.model import Cluster  # noqa: E402
from metronome.randprog import random_program  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "scripts"))
from filelist import source_names  # noqa: E402
RTL = [n for n in source_names() if n != "sram_bb.v"]  # the behavioural SRAM model replaces the blackbox
SRAM = ["RM_IHPSG13_1P_256x16_c2_bm_bist.v", "RM_IHPSG13_1P_core_behavioral_bm_bist.v"]
PROFILES = ["mixed", "shift", "timer", "control", "data"]
STATES = ["IDLE", "FETCH", "EXEC", "MEM2"]
FIELDS = ([("state", 2), ("pc", 9)] + [(f"r{i}", 16) for i in range(7, -1, -1)]
          + [("Z", 1), ("C", 1), ("lr", 9), ("osr", 8), ("ocnt", 4), ("otag", 1), ("isr", 8), ("icnt", 4),
             ("bit_", 1), ("lvl", 1), ("run", 3), ("crc", 32), ("poly", 32), ("out", 5), ("oe", 5),
             ("period", 16), ("frac", 8), ("tcnt", 16), ("acc", 8), ("pend", 1), ("mode", 8), ("dact", 1),
             ("dcnt", 8), ("late", 1), ("irq", 1), ("evt", 1), ("halted", 1), ("now", 16),
             ("tx_level", 4), ("tx_head", 9), ("rx_level", 4), ("rx_head", 9)])
SLICES = []
_pos = sum(w for _, w in FIELDS)
for _n, _w in FIELDS:
    _pos -= _w
    SLICES.append((_n, _pos, (1 << _w) - 1))


def model_word(ln):
    """Model state packed like the RTL probe."""
    v = STATES.index(ln.state)
    v = (v << 9) | ln.pc
    for i in range(7, -1, -1):
        v = (v << 16) | ln.r[i]
    v = (v << 2) | (ln.Z << 1) | ln.C
    v = (v << 9) | ln.lr
    v = (v << 13) | (ln.osr << 5) | (ln.ocnt << 1) | ln.otag
    v = (v << 12) | (ln.isr << 4) | ln.icnt
    v = (v << 5) | (ln.bit_ << 4) | (ln.lvl << 3) | ln.run
    v = (v << 64) | (ln.crc << 32) | ln.poly
    v = (v << 10) | (ln.out << 5) | ln.oe
    v = (v << 24) | (ln.period << 8) | ln.frac
    v = (v << 24) | (ln.tcnt << 8) | ln.acc
    v = (v << 9) | (ln.pend << 8) | ln.mode
    v = (v << 9) | (ln.dact << 8) | ln.dcnt
    v = (v << 4) | (ln.late << 3) | (ln.irq << 2) | (ln.evt << 1) | ln.halted
    v = (v << 16) | ln.now
    v = (v << 13) | (len(ln.tx) << 9) | (ln.tx[0] if ln.tx else 0)
    return (v << 13) | (len(ln.rx) << 9) | (ln.rx[0] if ln.rx else 0)


POS = {n: (p, m) for n, p, m in SLICES}


def check(trace, cl):
    cov = set()
    for ln in cl.lanes:
        ln.cov = cov
    dp, dm = POS["dcnt"]
    cycles = 0
    issued = [None] * 4
    with open(trace) as f:
        for n, line in enumerate(f):
            t = line.split()
            if len(t) != 18:
                return cycles, cov, f"line {n}: malformed ({len(t)} fields)"
            if t[0] != "0":
                continue
            for k in range(4):
                try:
                    got = int(t[14 + k], 16)
                except ValueError:
                    return cycles, cov, f"cycle {n} lane {k}: X in the RTL state: {t[14 + k]}"
                want = model_word(cl.lanes[k])
                if not cl.lanes[k].dact:  # the delay counter means nothing while no DLY is running
                    got &= ~(dm << dp)
                    want &= ~(dm << dp)
                if got != want:
                    out = [f"cycle {n} lane {k}: last pc {issued[k]}"]
                    if issued[k] is not None:
                        out.append("  " + disassemble(cl.mem[k][issued[k]], issued[k]))
                    for name, p, m in SLICES:
                        a, b = (got >> p) & m, (want >> p) & m
                        if a != b:
                            out.append(f"  {name}: rtl {a:#x} model {b:#x}")
                    return cycles, cov, "\n".join(out)
                issued[k] = cl.lanes[k].pc
            run, lrst = int(t[1], 16), int(t[2], 16)
            ins = [int(c, 16) for c in reversed(t[3])]
            push, data = int(t[5], 16), int(t[6], 16)
            pop = int(t[7], 16)
            cl.src = [int(c, 16) for c in reversed(t[10])]
            cl.step(run=[(run >> k) & 1 for k in range(4)], ins=ins, lrst=lrst, evt_set=int(t[4], 16),
                    host_push={k: (data >> 8, data & 255) for k in range(4) if (push >> k) & 1},
                    host_pop={k for k in range(4) if (pop >> k) & 1},
                    clr_late=int(t[8], 16), clr_irq=int(t[9], 16))
            we = int(t[11], 16)
            for k in range(4):
                if (we >> k) & 1:
                    cl.mem[k][int(t[12], 16)] = int(t[13], 16)
            cycles += 1
    return cycles, cov, None


def check_memory(d, cl):
    """Compare the final contents of all four memories."""
    for k in range(4):
        got = []
        for b in range(2):
            with open(os.path.join(d, f"end{k}_{b}.hex")) as f:
                got += [w for line in f if not line.startswith("//") for w in line.split()]
        if len(got) != 512:
            return f"lane {k}: memory dump has {len(got)} words"
        for a, (g, w) in enumerate(zip(got, cl.mem[k])):
            if g.lower() != f"{w:04x}":
                return f"lane {k}: final memory word {a}: rtl {g} model {w:04x}"
    return None


def one(job):
    seed, cycles, vvp, base = job
    d = os.path.join(base, f"s{seed}")
    os.makedirs(d, exist_ok=True)
    rng = random.Random(seed)
    cl = Cluster()
    names = []
    for k in range(4):
        prof = PROFILES[(seed + k) % len(PROFILES)]
        names.append(prof)
        words = random_program(rng, 512, prof)
        cl.mem[k][:] = words
        for b in range(2):
            with open(os.path.join(d, f"lane{k}_{b}.hex"), "w") as f:
                f.write("\n".join(f"{w:04x}" for w in words[256 * b:256 * b + 256]) + "\n")
    rel = os.path.relpath(d, base).replace("\\", "/")
    p = subprocess.run(["vvp", vvp, f"+SEED={seed}", f"+CYCLES={cycles}", f"+DIR={rel}"], cwd=base,
                       capture_output=True, text=True)
    if "TRACE_DONE" not in p.stdout:
        return seed, 0, set(), "simulation failed: " + (p.stdout + p.stderr)[-400:]
    trace = os.path.join(d, "trace.txt")
    n, cov, err = check(trace, cl)
    if err is None:
        if n < cycles:
            err = f"only {n} cycles compared"
        err = err or check_memory(d, cl)
        os.remove(trace)
    return seed, n, cov, err


def build(base, src_dir):
    os.makedirs(base, exist_ok=True)
    out = os.path.join(base, "lockstep.vvp")
    files = [os.path.join(src_dir, f) for f in RTL] + [os.path.join(ROOT, "test", "sram_model", f) for f in SRAM]
    files.append(os.path.join(ROOT, "test", "lockstep", "tb_lockstep.sv"))
    subprocess.run(["iverilog", "-g2012", "-DSIM", "-DFUNCTIONAL", "-s", "tb_lockstep", "-o", out] + files, check=True)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", type=int, default=16)
    ap.add_argument("--first", type=int, default=1)
    ap.add_argument("--cycles", type=int, default=8000)
    ap.add_argument("-j", type=int, default=6)
    ap.add_argument("--src", default=os.path.join(ROOT, "src"), help="RTL directory (used by the mutation test)")
    ap.add_argument("--work", default=os.path.join(ROOT, "build", "lockstep"))
    a = ap.parse_args()
    vvp = build(a.work, a.src)
    jobs = [(s, a.cycles, vvp, a.work) for s in range(a.first, a.first + a.seeds)]
    bad, total, cov = 0, 0, set()
    with cf.ProcessPoolExecutor(a.j) as ex:
        for seed, n, c, err in ex.map(one, jobs):
            total += n
            cov |= c
            if err:
                bad += 1
                print(f"FAIL seed {seed} after {n} cycles\n{err}")
    print(f"{a.seeds} seeds, {total} cycles x 4 lanes compared, {len(cov)} instruction variants issued, {bad} failed")
    print("TESTBENCH_RESULT: " + ("PASS" if bad == 0 else "FAIL"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
