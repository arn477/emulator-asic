#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Randomised power-up state: run the cocotb suite on Verilator with random initial values.

    python scripts/randinit.py [--seeds 3] [--seed-base 1] [-j N] [--suite protocols|blocks|all]
                               [module ...]

Tiny Tapeout flops do not start at 0, so the design has to reach a known state through rst_n alone. Icarus starts
every flop at X (and the tests drive rst_n anyway), but a 2-state simulator with a random start catches reset bugs
that X-propagation hides. The RTL is built once with `--x-assign unique --x-initial unique` and every test module
then runs once per seed with `+verilator+rand+reset+2 +verilator+seed+<N>` (every flop and every memory word,
including the behavioural SRAM model, starts random; the cocotb seed is <N> too). The seed is printed with every
failure; re-run one case with `--seed-base N --seeds 1 <module>`.

Exit code is non-zero on any failure that is not listed in XFAIL below. An XFAIL entry that passes for every seed is
reported as XPASS and also fails the run, so the list cannot go stale.
"""
import argparse
import concurrent.futures as cf
import glob
import multiprocessing
import os
import shutil
import sys
import time
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST = os.path.join(ROOT, "test")
# RANDINIT_SRC / --src: a modified copy of src/ (to check that the run really catches a reset bug)
SRC = os.path.abspath(os.environ.get("RANDINIT_SRC") or os.path.join(ROOT, "src"))
os.environ["BLOCKS_SRC"] = SRC   # test/blocks/run_blocks.py reads its sources from here
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from filelist import rtl_sources  # noqa: E402

# Known failures under random power-up: "<suite>/<module>::<test>" -> why. Real reset bugs belong here only until
# the RTL is fixed (the entry then XPASSes and has to be deleted). Empty on purpose when everything passes.
XFAIL = {
}

SRAM = [os.path.join(TEST, "sram_model", f) for f in
        ("RM_IHPSG13_1P_256x16_c2_bm_bist.v", "RM_IHPSG13_1P_core_behavioral_bm_bist.v")]
# --x-assign/--x-initial unique: 'x' in the RTL and uninitialised variables get random values (the SRAM model's
# `reg memory` and `dr_r` included: SRAM contents may legitimately be random until the program is loaded).
VL_FLAGS = ["--x-assign", "unique", "--x-initial", "unique", "--timing", "-Wno-fatal", "-Wno-lint", "-Wno-style",
            "-j", "0"]
DEFINES = {"FUNCTIONAL": "1", "SIM": "1"}

RUNNER = {}   # build state inherited by the forked workers


def suites():
    """suite -> (toplevel, sources, includes, directory with the test_*.py)."""
    sys.path.insert(0, os.path.join(TEST, "blocks"))
    from run_blocks import BLOCKS
    out = {"protocols": ("tb", SRAM + rtl_sources(SRC) + [os.path.join(TEST, "tb.v")], TEST)}
    for name, (top, srcs) in BLOCKS.items():
        out[f"block-{name}"] = (top, srcs, os.path.join(TEST, "blocks", name))
    return out


def job(a):
    suite, module, seed, build_dir, run_dir, test_dir, top = a
    sys.path[:0] = [test_dir, os.path.join(ROOT, "sw")]
    os.environ["PYTHONPATH"] = os.pathsep.join([test_dir, os.path.join(ROOT, "sw")])
    shutil.rmtree(run_dir, ignore_errors=True)
    os.makedirs(run_dir)
    xml = os.path.join(run_dir, "results.xml")
    err = ""
    log = os.open(os.path.join(run_dir, "sim.log"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    os.dup2(log, 1)    # the simulator's own output goes to <run_dir>/sim.log, not the console
    os.dup2(log, 2)
    try:
        RUNNER["r"].test(hdl_toplevel=top, test_module=module, build_dir=build_dir, test_dir=run_dir,
                         results_xml=xml, seed=seed,
                         plusargs=["+verilator+rand+reset+2", f"+verilator+seed+{seed}"])
    except BaseException as e:  # noqa: BLE001 - the runner raises on failing tests
        err = f"{type(e).__name__}: {e}"
    res = []
    if os.path.exists(xml):
        for tc in ET.parse(xml).getroot().iter("testcase"):
            msg = ""
            ok = True
            for c in tc:
                if c.tag in ("failure", "error"):
                    ok = False
                    msg = (c.get("message") or c.text or "").strip().splitlines()[0:1]
                    msg = msg[0][:200] if msg else ""
            res.append((tc.get("name"), ok, msg))
    return suite, module, seed, res, err


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("modules", nargs="*", help="test modules (default: every test_*.py)")
    ap.add_argument("--seeds", type=int, default=3, help="number of seeds per module (default 3)")
    ap.add_argument("--seed-base", type=int, default=int(os.environ.get("RANDINIT_SEED_BASE", "1")),
                    help="first seed (env RANDINIT_SEED_BASE; CI may pass the run number)")
    ap.add_argument("-j", type=int, default=min(os.cpu_count() or 2, 8))
    ap.add_argument("--suite", choices=["protocols", "blocks", "all"], default="all")
    ap.add_argument("--src", help="use this directory instead of src/ (a scratch copy with an injected bug)")
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "randinit"))
    a = ap.parse_args()
    if a.src:   # re-exec so that SRC (read at import) and BLOCKS_SRC see it
        os.environ["RANDINIT_SRC"] = a.src
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + [x for i, x in enumerate(sys.argv[1:])
                 if x != "--src" and sys.argv[1:][i - 1] != "--src"])
    from cocotb_tools.runner import get_runner
    RUNNER["r"] = get_runner("verilator")
    base = a.out
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base)
    seeds = list(range(a.seed_base, a.seed_base + a.seeds))
    known = {os.path.basename(f)[:-3] for _, (_, _, d) in suites().items() for f in glob.glob(os.path.join(d, "test_*.py"))}
    unknown = [m for m in a.modules if (os.path.basename(m)[:-3] if m.endswith(".py") else os.path.basename(m)) not in known]
    if unknown:   # a typo must not turn into a green run of zero tests
        sys.exit(f"randinit: unknown test module(s): {', '.join(unknown)}; known: {', '.join(sorted(known))}")
    t0 = time.time()
    tasks = []
    for suite, (top, srcs, tdir) in suites().items():
        if (a.suite == "protocols") != (suite == "protocols") and a.suite != "all":
            continue
        for p in (tdir, os.path.join(ROOT, "sw")):
            if p not in sys.path:
                sys.path.insert(0, p)
        os.environ["PYTHONPATH"] = os.pathsep.join([tdir, os.path.join(ROOT, "sw")])
        bd = os.path.join(base, suite, "build")
        os.makedirs(bd)
        saved = os.dup(1), os.dup(2)
        blog = os.open(os.path.join(bd, "build.log"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        os.dup2(blog, 1)
        os.dup2(blog, 2)
        try:
            RUNNER["r"].build(sources=srcs, hdl_toplevel=top, build_dir=bd, includes=[SRC], defines=DEFINES,
                              build_args=VL_FLAGS, timescale=("1ns", "1ps"), always=True)
        except BaseException:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            print(open(os.path.join(bd, "build.log")).read()[-3000:])
            raise
        finally:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
        mods = a.modules or sorted(os.path.basename(f)[:-3] for f in glob.glob(os.path.join(tdir, "test_*.py")))
        mods = [os.path.basename(m)[:-3] if m.endswith(".py") else os.path.basename(m) for m in mods]
        mods = [m for m in mods if os.path.exists(os.path.join(tdir, m + ".py"))]
        for m in mods:
            for s in seeds:
                tasks.append((suite, m, s, bd, os.path.join(base, suite, f"{m}_s{s}"), tdir, top))
    print(f"built in {time.time() - t0:.0f}s; {len(tasks)} runs (seeds {seeds[0]}..{seeds[-1]}), -j {a.j}", flush=True)

    seen = {}      # "suite/module::test" -> {seed: (ok, msg)}
    errs = []
    ctx = multiprocessing.get_context("fork")
    with cf.ProcessPoolExecutor(a.j, mp_context=ctx) as ex:
        for suite, module, seed, res, err in ex.map(job, tasks):
            for name, ok, msg in res:
                seen.setdefault(f"{suite}/{module}::{name}", {})[seed] = (ok, msg)
            if not res:
                errs.append(f"{suite}/{module} seed {seed}: no results {err[:200]}")
    bad = xfail = xpass = 0
    for key, by_seed in sorted(seen.items()):
        fails = {s: m for s, (ok, m) in by_seed.items() if not ok}
        if key in XFAIL:
            if fails:
                xfail += 1
                print(f"XFAIL {key} (seeds {sorted(fails)}): {XFAIL[key]}")
            else:
                xpass += 1
                print(f"XPASS {key}: passes for every seed, remove it from XFAIL ({XFAIL[key]})")
        elif fails:
            bad += 1
            for s, m in sorted(fails.items()):
                print(f"FAIL {key}  seed {s}  {m}")
    for e in errs:
        bad += 1
        print("FAIL " + e)
    if not tasks:
        print("FAIL no test runs were selected (check --suite and the module names)")
        bad += 1
    n = len(seen)
    print(f"{n} tests x {len(seeds)} seeds (random power-up), {bad} failed, {xfail} xfail, {xpass} xpass, "
          f"{time.time() - t0:.0f}s")
    if bad or xpass:
        fseeds = sorted({s for by_seed in seen.values() for s, (ok, _) in by_seed.items() if not ok})
        print(f"seeds that failed: {fseeds}; seed base of this run: {a.seed_base}")
        print(f"reproduce: python scripts/randinit.py --seed-base <seed> --seeds 1 <module>   (logs: {base})")
    else:
        shutil.rmtree(base, ignore_errors=True)
    print("RANDINIT_RESULT: " + ("PASS" if not (bad or xpass) else "FAIL"))
    return 1 if (bad or xpass) else 0


if __name__ == "__main__":
    sys.exit(main())
