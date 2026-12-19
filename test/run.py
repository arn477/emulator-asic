#!/usr/bin/env python3
"""Cross-platform cocotb runner (no make needed).

    python test/run.py [module ...] [-k testcase_regex] [--gl netlist.v] [-j N] [--waves]

Builds once (sim_build/rtl or sim_build/gl), then runs each module in its own copy of the build directory
in parallel (sim_build/<rtl|gl>/run_<pid>/<module>). Exit code is non-zero on any failure; a module with no results counts as a failure.
Prints one line per test and a final `TESTBENCH_RESULT: PASS|FAIL`.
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

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src")
PROJECT_SOURCES = ["isa.sv", "sync_fifo.sv", "lane_mem.sv", "lane.sv", "host_spi.sv",
                   "metronome_core.sv", "tt_um_metronome.sv", "sram_bb.v"]
SRAM_MODEL = [os.path.join(HERE, "sram_model", f) for f in
              ("RM_IHPSG13_1P_256x16_c2_bm_bist.v", "RM_IHPSG13_1P_core_behavioral_bm_bist.v")]
PDK_CELLS = [os.path.join(ROOT, "tools", "ihp", f) for f in ("sg13cmos5l_udp.v", "sg13cmos5l_stdcell.v")]


def sources(gl):
    if gl:
        return SRAM_MODEL + PDK_CELLS + [os.path.abspath(gl), os.path.join(HERE, "tb.v")]
    return SRAM_MODEL + [os.path.join(SRC, f) for f in PROJECT_SOURCES] + [os.path.join(HERE, "tb.v")]


def build_kwargs(gl, waves, build_dir):
    defines = {"FUNCTIONAL": "1", "SIM": "1"}
    if gl:
        defines["GL_TEST"] = "1"
    if waves:
        defines["DUMP"] = "1"
    return dict(hdl_toplevel="tb", build_dir=build_dir, includes=[SRC], defines=defines,
                build_args=["-g2012"], timescale=("1ns", "1ps"), always=False)


def _runner():
    from cocotb_tools.runner import get_runner
    return get_runner("icarus")


def _call(fn, **kw):
    """Call a runner method, tolerating the keyword renames between cocotb 2.x releases."""
    renames = {"sources": "verilog_sources", "test_filter": "testcase"}
    try:
        return fn(**kw)
    except TypeError as e:
        for new, old in renames.items():
            if new in kw and new in str(e):
                kw[old] = kw.pop(new)
        return fn(**kw)


def do_build(gl, waves, build_dir, always):
    r = _runner()
    kw = build_kwargs(gl, waves, build_dir)
    kw["always"] = always
    _call(r.build, sources=sources(gl), **kw)
    return r


def worker(args):
    """Runs one test module. Returns (module, results_xml path or None, error text)."""
    module, gl, waves, build_dir, run_dir, filt = args
    try:
        for p in (HERE, os.path.join(ROOT, "sw")):
            if p not in sys.path:
                sys.path.insert(0, p)
        if os.path.exists(run_dir):
            shutil.rmtree(run_dir, ignore_errors=True)
        shutil.copytree(build_dir, run_dir)
        r = do_build(gl, waves, run_dir, always=False)  # no-op when up to date; sets runner state
        xml = os.path.join(run_dir, "results.xml")
        kw = dict(hdl_toplevel="tb", test_module=module, build_dir=run_dir, test_dir=HERE,
                  results_xml=xml, seed=None, plusargs=[f"+DUMPFILE={os.path.join(run_dir, module + '.fst')}"])
        if waves:
            kw["waves"] = True
        if filt:
            kw["test_filter"] = filt
        _call(r.test, **kw)
        return module, xml, ""
    except BaseException as e:  # noqa: BLE001 - the runner raises on failing tests
        xml = os.path.join(run_dir, "results.xml")
        return module, xml if os.path.exists(xml) else None, f"{type(e).__name__}: {e}"


def parse(xml):
    out = []
    root = ET.parse(xml).getroot()
    for tc in root.iter("testcase"):
        status = "PASS"
        msg = ""
        for child in tc:
            if child.tag in ("failure", "error"):
                status = "FAIL"
                msg = child.get("message") or (child.text or "").strip()
            elif child.tag == "skipped":
                status = "SKIP"
        out.append((tc.get("name"), status, float(tc.get("time") or 0), msg))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("modules", nargs="*", help="test modules (default: every test_*.py)")
    ap.add_argument("-k", dest="filt", help="regex selecting test cases")
    ap.add_argument("--gl", metavar="NETLIST", help="run on this gate-level netlist")
    ap.add_argument("-j", type=int, default=0, help="parallel jobs (default: min(cpus, modules))")
    ap.add_argument("--waves", action="store_true", help="dump <module>.fst in the module's sim_build dir")
    a = ap.parse_args()

    mods = [m[:-3] if m.endswith(".py") else m for m in a.modules]
    mods = [os.path.basename(m) for m in mods]
    if not mods:
        mods = sorted(os.path.basename(f)[:-3] for f in glob.glob(os.path.join(HERE, "test_*.py")))
    if not mods:
        print("no test modules found")
        print("TESTBENCH_RESULT: FAIL")
        return 1

    mode = "gl" if a.gl else "rtl"
    base = os.path.join(HERE, "sim_build", mode)
    # Each invocation works in its own directory, so any number of runs can go in parallel. It is removed
    # after a passing run; a failing run (or --waves) keeps it and prints where it is.
    base = os.path.join(base, f"run_{os.getpid()}")
    build_dir = os.path.join(base, "build")
    t0 = time.time()
    print(f"building {mode} ...", flush=True)
    try:
        do_build(a.gl, a.waves, build_dir, always=True)
    except BaseException as e:  # noqa: BLE001
        print(f"BUILD FAILED: {type(e).__name__}: {e}")
        print("TESTBENCH_RESULT: FAIL")
        return 1

    jobs = a.j if a.j > 0 else min(os.cpu_count() or 1, len(mods))
    tasks = [(m, a.gl, a.waves, build_dir, os.path.join(base, m), a.filt) for m in mods]
    failed = 0
    total = 0
    ctx = multiprocessing.get_context("spawn")
    with cf.ProcessPoolExecutor(max_workers=jobs, mp_context=ctx) as ex:
        for module, xml, err in ex.map(worker, tasks):
            results = []
            if xml and os.path.exists(xml):
                try:
                    results = parse(xml)
                except ET.ParseError as e:
                    err = err or f"unreadable results: {e}"
            if not results:
                failed += 1
                print(f"FAIL {module}::<no results>  {err}")
                continue
            for name, status, secs, msg in results:
                total += 1
                if status == "FAIL":
                    failed += 1
                line = f"{status} {module}::{name} ({secs:.1f}s)"
                if status == "FAIL" and msg:
                    line += "  " + msg.splitlines()[0][:200]
                print(line)
            if err and all(s != "FAIL" for _, s, _, _ in results):
                # runner raised although every parsed test passed: treat as failure
                failed += 1
                print(f"FAIL {module}::<runner>  {err}")
    print(f"{total} tests, {failed} failed, {time.time() - t0:.0f}s")
    if failed or a.waves:
        print(f"logs and waves kept in {base}")
    else:
        shutil.rmtree(base, ignore_errors=True)
    print("TESTBENCH_RESULT: " + ("PASS" if failed == 0 else "FAIL"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
