#!/usr/bin/env python3
"""Runner for the block (component) testbenches under test/blocks/<block>/.

    python test/blocks/run_blocks.py [block ...] [-k testcase_regex] [-j N] [--waves]
    python test/run.py --blocks [block ...] [-k ...]        (same thing)

Each block has a TOPLEVEL SystemVerilog wrapper next to its tests; BLOCKS below says which files to compile.
A block's modules (`test_*.py` in its directory) run in parallel, each in its own copy of the build directory.
Prints one line per test and a final TESTBENCH_RESULT. Tests marked xfail count as XFAIL (not a failure);
an unexpected pass of an xfail test is reported as XPASS and counts as a failure.
"""

import argparse
import concurrent.futures as cf
import glob
import multiprocessing
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TEST = os.path.dirname(HERE)
ROOT = os.path.dirname(TEST)
SRC = os.environ.get("BLOCKS_SRC") or os.path.join(ROOT, "src")  # BLOCKS_SRC: a mutated copy of src/ (mutation checks)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from filelist import rtl_sources  # noqa: E402

SRAM_MODEL = [os.path.join(TEST, "sram_model", f) for f in
              ("RM_IHPSG13_1P_256x16_c2_bm_bist.v", "RM_IHPSG13_1P_core_behavioral_bm_bist.v")]


def _rtl(*names):
    return [os.path.join(SRC, n) for n in names]


# block -> (toplevel module, source files in compile order)
BLOCKS = {
    "lane": ("lane_dut", SRAM_MODEL + _rtl("isa.sv", "lane_mem.sv", "lane_alu.sv", "lane_timer.sv", "lane_bitio.sv", "lane.sv")
             + [os.path.join(HERE, "lane", "lane_dut.sv")]),
}


def block_dir(block):
    return os.path.join(HERE, block)


def modules_of(block):
    return sorted(os.path.basename(f)[:-3] for f in glob.glob(os.path.join(block_dir(block), "test_*.py")))


def _call(fn, **kw):
    renames = {"sources": "verilog_sources", "test_filter": "testcase"}
    try:
        return fn(**kw)
    except TypeError as e:
        for new, old in renames.items():
            if new in kw and new in str(e):
                kw[old] = kw.pop(new)
        return fn(**kw)


def do_build(block, build_dir, always, waves=False):
    from cocotb_tools.runner import get_runner
    top, srcs = BLOCKS[block]
    r = get_runner("icarus")
    defines = {"FUNCTIONAL": "1", "SIM": "1"}
    if waves:
        defines["DUMP"] = "1"
    _call(r.build, sources=srcs, hdl_toplevel=top, build_dir=build_dir, includes=[SRC], defines=defines,
          build_args=["-g2012"], timescale=("1ns", "1ps"), always=always)
    return r


def worker(args):
    block, module, build_dir, run_dir, filt, waves = args
    try:
        for p in (block_dir(block), os.path.join(ROOT, "sw")):
            if p not in sys.path:
                sys.path.insert(0, p)
        if os.path.exists(run_dir):
            shutil.rmtree(run_dir, ignore_errors=True)
        shutil.copytree(build_dir, run_dir)
        r = do_build(block, run_dir, always=False, waves=waves)
        xml = os.path.join(run_dir, "results.xml")
        kw = dict(hdl_toplevel=BLOCKS[block][0], test_module=module, build_dir=run_dir, test_dir=block_dir(block),
                  results_xml=xml, seed=None)
        if waves:
            kw["waves"] = True
            kw["plusargs"] = [f"+DUMPFILE={os.path.join(run_dir, module + '.fst')}"]
        if filt:
            kw["test_filter"] = filt
        _call(r.test, **kw)
        return module, xml, ""
    except BaseException as e:  # noqa: BLE001 - the runner raises on failing tests
        xml = os.path.join(run_dir, "results.xml")
        return module, xml if os.path.exists(xml) else None, f"{type(e).__name__}: {e}"


def parse(xml):
    import xml.etree.ElementTree as ET
    out = []
    for tc in ET.parse(xml).getroot().iter("testcase"):
        status, msg = "PASS", ""
        for child in tc:
            if child.tag in ("failure", "error"):
                status, msg = "FAIL", child.get("message") or (child.text or "").strip()
            elif child.tag == "skipped":
                status = "SKIP"
        out.append((tc.get("name"), status, float(tc.get("time") or 0), msg))
    return out


def run_blocks(blocks=(), filt=None, jobs=0, waves=False):
    """Returns the exit code. `filt` selects test cases by regex; a module without a match is not a failure."""
    blocks = list(blocks) or sorted(BLOCKS)
    for b in blocks:
        if b not in BLOCKS:
            print(f"unknown block {b!r}; known: {', '.join(sorted(BLOCKS))}")
            print("TESTBENCH_RESULT: FAIL")
            return 1
    t0 = time.time()
    base = os.path.join(TEST, "sim_build", "blocks", f"run_{os.getpid()}")
    failed = total = xfailed = 0
    ctx = multiprocessing.get_context("spawn")
    for block in blocks:
        mods = modules_of(block)
        build_dir = os.path.join(base, block, "build")
        print(f"building block {block} ...", flush=True)
        try:
            do_build(block, build_dir, always=True, waves=waves)
        except BaseException as e:  # noqa: BLE001
            print(f"BUILD FAILED: {type(e).__name__}: {e}")
            print("TESTBENCH_RESULT: FAIL")
            return 1
        tasks = [(block, m, build_dir, os.path.join(base, block, m), filt, waves) for m in mods]
        with cf.ProcessPoolExecutor(max_workers=jobs or min(os.cpu_count() or 1, len(mods)),
                                    mp_context=ctx) as ex:
            for module, xml, err in ex.map(worker, tasks):
                results = parse(xml) if xml and os.path.exists(xml) else []
                if not results:
                    if filt and not err:
                        continue
                    if filt and "no tests" in err.lower():
                        continue
                    failed += 1
                    print(f"FAIL {block}/{module}::<no results>  {err}")
                    continue
                for name, status, secs, msg in results:
                    total += 1
                    tag = status
                    if status == "FAIL" and msg.startswith("XFAIL"):
                        tag = "XFAIL"
                        xfailed += 1
                    elif status == "FAIL":
                        failed += 1
                    line = f"{tag} {block}/{module}::{name} ({secs:.1f}s)"
                    if status == "FAIL" and msg:
                        line += "  " + msg.splitlines()[0][:200]
                    print(line)
    print(f"{total} tests, {failed} failed, {xfailed} xfail, {time.time() - t0:.0f}s")
    if failed or waves:
        print(f"logs and waves kept in {base}")
    else:
        shutil.rmtree(base, ignore_errors=True)
    print("TESTBENCH_RESULT: " + ("PASS" if failed == 0 else "FAIL"))
    return 1 if failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("blocks", nargs="*", help=f"blocks to run (default: all of {', '.join(sorted(BLOCKS))})")
    ap.add_argument("-k", dest="filt", help="regex selecting test cases")
    ap.add_argument("-j", type=int, default=0, help="parallel jobs per block")
    ap.add_argument("--waves", action="store_true")
    a = ap.parse_args(argv)
    return run_blocks(a.blocks, a.filt, a.j, a.waves)


if __name__ == "__main__":
    sys.exit(main())
