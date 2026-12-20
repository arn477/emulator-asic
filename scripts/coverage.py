#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Coverage of the RTL by the verification suite: code coverage and ISA / host-interface functional coverage.

    python scripts/coverage.py [--seeds 64] [--cycles 8000] [-j N] [--skip-lockstep] [--skip-cocotb]

Two stimulus sources are measured, each in two simulators built from the same sources:

  lockstep  the random lockstep testbench (test/lockstep/tb_lockstep.sv), same seeds and cycles as scripts/lockstep.py
  cocotb    every test_*.py in test/ (the protocol and host suite)

  * Code coverage (line, branch, toggle) comes from Verilator (`--coverage-line --coverage-toggle`; cocotb runs
    on Verilator through its runner). Per-module numbers are sums over all instances of the module. The behavioural
    SRAM model and the testbenches are excluded; only src/*.sv is counted.
  * Functional coverage comes from Icarus: test/coverage/fcov.sv is an extra root module that reads the design
    hierarchically and counts every issued instruction variant, stall cause, host register access, link,
    pin option and FIFO/fault condition. The bin catalogue (what counts as "possible") is BINS below.

Outputs go to build/coverage/: summary.txt (the table printed at the end), uncovered.txt (every uncovered
RTL line and every functional bin never hit), annotated/ (verilator_coverage --annotate of everything merged),
and the raw data. Every lockstep run (Verilator and Icarus) is replayed on the golden model and compared on every cycle
and at the end (the same check as scripts/lockstep.py), and every cocotb test of both simulators must pass. Exit code
is non-zero when any run failed, so a measurement of a broken design cannot pass as a coverage figure; coverage values
themselves are not gated.
"""
import argparse
import collections
import concurrent.futures as cf
import glob
import multiprocessing
import os
import random
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sw"))
from filelist import rtl_sources  # noqa: E402
import lockstep as lockstep_check  # noqa: E402  (scripts/lockstep.py: model replay of a trace)

TEST = os.path.join(ROOT, "test")
SRC = os.path.join(ROOT, "src")
FCOV = os.path.join(TEST, "coverage", "fcov.sv")
TBL = os.path.join(TEST, "lockstep", "tb_lockstep.sv")
SRAM = [os.path.join(TEST, "sram_model", f) for f in
        ("RM_IHPSG13_1P_256x16_c2_bm_bist.v", "RM_IHPSG13_1P_core_behavioral_bm_bist.v")]
PROFILES = ["mixed", "shift", "timer", "control", "data"]  # same as scripts/lockstep.py
VL_FLAGS = ["--coverage-line", "--coverage-toggle", "--timing", "-Wno-fatal", "-Wno-lint", "-Wno-style",
            "-DSIM", "-DFUNCTIONAL"]


def run(cmd, **kw):
    p = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if p.returncode:
        raise RuntimeError(f"{' '.join(cmd[:3])} failed:\n{(p.stdout + p.stderr)[-1500:]}")
    return p


# ------------------------------------------------------------------ lockstep
def gen_programs(seed, d):
    """Writes the programs of a seed (same draw as scripts/lockstep.py) and returns a golden-model Cluster loaded with them."""
    from metronome.randprog import random_program
    from metronome.model import Cluster
    os.makedirs(d, exist_ok=True)
    rng = random.Random(seed)
    cl = Cluster()
    for k in range(4):
        words = random_program(rng, 512, PROFILES[(seed + k) % len(PROFILES)])
        cl.mem[k][:] = words
        for b in range(2):
            with open(os.path.join(d, f"lane{k}_{b}.hex"), "w") as f:
                f.write("\n".join(f"{w:04x}" for w in words[256 * b:256 * b + 256]) + "\n")
    return cl


def replay(d, cl, cycles, out):
    """Model replay of the trace the simulator just wrote; returns an error text or None."""
    if "TRACE_DONE" not in out:
        return "simulation did not finish: " + out[-300:]
    n, _, err = lockstep_check.check(os.path.join(d, "trace.txt"), cl)
    if err is None and n < cycles:
        err = f"only {n} cycles compared"
    return err or lockstep_check.check_memory(d, cl)


def lockstep_job(job):
    seed, cycles, base = job
    d = os.path.join(base, f"s{seed}")
    cl = gen_programs(seed, d)
    rel = f"s{seed}"
    r = subprocess.run([os.path.join(base, "vl", "Vtb_lockstep"), f"+SEED={seed}", f"+CYCLES={cycles}",
                        f"+DIR={rel}", f"+verilator+coverage+file+{os.path.join(base, f'cov_{seed}.dat')}"],
                       cwd=base, capture_output=True, text=True)
    err = replay(d, cl, cycles, r.stdout)
    if err:
        err = "verilator: " + err
    cl = gen_programs(seed, d)   # a fresh model for the Icarus run, which writes its own trace
    r = subprocess.run(["vvp", os.path.join(base, "l.vvp"), f"+SEED={seed}", f"+CYCLES={cycles}", f"+DIR={rel}",
                        f"+FCOV={os.path.join(base, f'fcov_{seed}.txt')}"], cwd=base, capture_output=True, text=True)
    err = err or (("icarus: " + e) if (e := replay(d, cl, cycles, r.stdout)) else None)
    shutil.rmtree(d, ignore_errors=True)
    return seed, err


def lockstep(a, out):
    base = os.path.join(out, "lockstep")
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base)
    srcs = rtl_sources(SRC, exclude=("sram_bb.v",)) + SRAM + [TBL]
    t = time.time()
    with cf.ThreadPoolExecutor(2) as ex:   # the two builds are independent
        f1 = ex.submit(run, ["verilator", "--binary", "-j", "0", "--top-module", "tb_lockstep", "-Mdir",
                             os.path.join(base, "vl")] + VL_FLAGS + srcs)
        f2 = ex.submit(run, ["iverilog", "-g2012", "-DSIM", "-DFUNCTIONAL", "-DCORE=tb_lockstep.dut.u_core",
                             "-s", "tb_lockstep", "-s", "fcov", "-o", os.path.join(base, "l.vvp")] + srcs + [FCOV])
        f1.result(), f2.result()
    print(f"lockstep: built in {time.time() - t:.0f}s, running {a.seeds} seeds x {a.cycles} cycles", flush=True)
    t = time.time()
    bad = 0
    with cf.ProcessPoolExecutor(a.j) as ex:
        for seed, err in ex.map(lockstep_job, [(s, a.cycles, base) for s in range(1, a.seeds + 1)]):
            if err:
                bad += 1
                print(f"FAIL lockstep seed {seed}: {err}")
    print(f"lockstep: done in {time.time() - t:.0f}s", flush=True)
    return {"dat": sorted(glob.glob(os.path.join(base, "cov_*.dat"))),
            "fcov": sorted(glob.glob(os.path.join(base, "fcov_*.txt"))),
            "info": f"{a.seeds} seeds x {a.cycles} cycles, each compared with the model ({bad} failed)",
            "failed": bad}


# --------------------------------------------------------------------- cocotb
RUNNERS = {}   # kind -> cocotb runner that did the build; inherited by the forked workers


def cocotb_job(job):
    """One test module, run in its own empty directory (that is where Verilator writes coverage.dat)."""
    kind, module, build_dir, run_dir, fcov_file = job
    os.environ["PYTHONPATH"] = os.pathsep.join([TEST, os.path.join(ROOT, "sw")])
    shutil.rmtree(run_dir, ignore_errors=True)
    os.makedirs(run_dir)
    xml = os.path.join(run_dir, "results.xml")
    kw = dict(hdl_toplevel="tb", test_module=module, build_dir=build_dir, test_dir=run_dir, results_xml=xml,
              seed=None, plusargs=[f"+FCOV={fcov_file}"] if fcov_file else [])
    err = ""
    try:
        RUNNERS[kind].test(**kw)
    except BaseException as e:  # noqa: BLE001 - the runner raises on failing tests
        err = f"{type(e).__name__}: {e}"
    n = bad = 0
    if os.path.exists(xml):
        for tc in ET.parse(xml).getroot().iter("testcase"):
            n += 1
            bad += any(c.tag in ("failure", "error") for c in tc)
    elif err:
        bad = 1
    return module, n, bad, err


def cocotb(a, out):
    base = os.path.join(out, "cocotb")
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base)
    for p in (TEST, os.path.join(ROOT, "sw")):
        sys.path.insert(0, p)
    os.environ["PYTHONPATH"] = os.pathsep.join([TEST, os.path.join(ROOT, "sw")])
    from cocotb_tools.runner import get_runner
    mods = sorted(os.path.basename(f)[:-3] for f in glob.glob(os.path.join(TEST, "test_*.py")))
    srcs = SRAM + rtl_sources(SRC, exclude=("sram_bb.v",)) + [os.path.join(TEST, "tb.v")]
    t = time.time()
    common = dict(hdl_toplevel="tb", includes=[SRC], timescale=("1ns", "1ps"), always=True)
    vb, ib = os.path.join(base, "build_vl"), os.path.join(base, "build_iv")
    vkw = dict(sources=srcs, defines={"FUNCTIONAL": "1", "SIM": "1"}, build_args=VL_FLAGS + ["-j", "0"], **common)
    ikw = dict(sources=srcs + [FCOV], defines={"FUNCTIONAL": "1", "SIM": "1", "CORE": "tb.user_project.u_core"},
               build_args=["-g2012", "-s", "fcov"], **common)
    RUNNERS["verilator"], RUNNERS["icarus"] = get_runner("verilator"), get_runner("icarus")
    RUNNERS["verilator"].build(build_dir=vb, **vkw)
    RUNNERS["icarus"].build(build_dir=ib, **ikw)
    print(f"cocotb: built in {time.time() - t:.0f}s, running {len(mods)} modules on Verilator and Icarus",
          flush=True)
    t = time.time()
    jobs = []
    for m in mods:
        jobs.append(("verilator", m, vb, os.path.join(base, "vl_" + m), None))
        jobs.append(("icarus", m, ib, os.path.join(base, "iv_" + m), os.path.join(base, f"fcov_{m}.txt")))
    ctx = multiprocessing.get_context("fork")   # workers reuse the runners (and their build state) from here
    tests = fails = 0   # tests: per simulator; fails: over both simulators
    with cf.ProcessPoolExecutor(a.j, mp_context=ctx) as ex:
        for job, (module, n, bad, err) in zip(jobs, ex.map(cocotb_job, jobs)):
            if job[0] == "verilator":
                tests += n
            fails += bad
            if bad:
                print(f"cocotb {job[0]} {module}: {bad} failed {err[:200]}")
    print(f"cocotb: done in {time.time() - t:.0f}s", flush=True)
    return {"dat": sorted(glob.glob(os.path.join(base, "vl_*", "coverage.dat"))),
            "fcov": sorted(glob.glob(os.path.join(base, "fcov_*.txt"))),
            "info": f"{tests} tests in {len(mods)} modules on Verilator and Icarus, {fails} failed",
            "failed": fails}


def reuse(out, name, dat, fcov):
    base = os.path.join(out, name)
    return {"dat": sorted(glob.glob(os.path.join(base, dat))), "fcov": sorted(glob.glob(os.path.join(base, fcov))),
            "info": "(data of an earlier run)"}


# ------------------------------------------------------------- code coverage
def parse_dat(path):
    """{key: count} for one verilator coverage.dat."""
    pts = {}
    with open(path, "rb") as f:
        for line in f:
            if not line.startswith(b"C '"):
                continue
            key, _, cnt = line[3:].rstrip().rpartition(b"' ")
            # The same point has a different hierarchy in the two testbenches; drop the testbench part
            key = re.sub(r"\x01h\x02(?:tb_lockstep\.dut|tb\.user_project)", "\x01h\x02dut", key.decode("latin-1"))
            pts[key] = pts.get(key, 0) + int(cnt)
    return pts


def field(key, name):
    m = re.search(r"\x01" + name + r"\x02([^\x01]*)", "\x01" + key)
    return m.group(1) if m else ""


def merge(dats):
    tot = collections.Counter()
    for d in dats:
        tot.update(parse_dat(d))
    return tot


def code_table(pts):
    """{module: {type: [hit, total]}} for the DUT sources (src/), plus uncovered line list."""
    res = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0]))
    unc = collections.defaultdict(set)
    tog = collections.defaultdict(collections.Counter)
    for key, c in pts.items():
        f = field(key, "f")
        if os.path.realpath(os.path.dirname(f)) != os.path.realpath(SRC):
            continue
        typ = field(key, "t")
        mod = re.sub(r"__pi\w+$", "", field(key, "page").split("/", 1)[-1])
        if typ not in ("line", "toggle"):
            continue
        res[mod][typ][1] += 1
        if c:
            res[mod][typ][0] += 1
        elif typ == "line":
            unc[(os.path.basename(f), typ)].add(int(field(key, "l") or 0))
        else:
            sig = re.sub(r"\[\d+\]", "[]", field(key, "o").split(":")[0]) + ":" + field(key, "o").split(":")[-1]
            tog[mod][sig] += 1
    return res, unc, tog


def pct(h, t):
    return f"{100.0 * h / t:5.1f}%" if t else "   n/a"


def ranges(nums):
    out, nums = [], sorted(nums)
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] <= nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ", ".join(out)


# ---------------------------------------------------------------- functional
CN = ["NRZ", "NRZ-inv", "NRZI", "NRZ-M"]
WN = ["1bit", "2bit", "4bit", "stuff/drop"]
COND = ["al", "z", "c", "bd", "p0", "p1", "p2", "p3", "edge", "txne", "rxnf", "oe", "stf", "evt", "bit", "tag"]
OPS = ["OUT", "IN", "SET", "WAIT", "BR", "JMP", "DJNZ", "LDI", "LDIH", "ADDI", "CMPI", "ALU", "MEM", "SREG",
       "MISC", "DLY"]
ALU = ["MOV", "ADD", "SUB", "AND", "OR", "XOR", "CMP", "TST", "SHL", "SHR", "SHLB", "NOT", "SWAP", "REV",
       "res14", "res15"]
SREG = ["PERIOD", "FRAC", "MODE", "CRCL", "CRCH", "POLYL", "POLYH", "LR", "OSR", "ISR", "NOW", "PINS", "CNT",
        "STAT", "res14", "res15"]
MISC = ["NOP", "TGL", "PULL", "PUSH", "POP", "PSH", "SYNC", "CTL"]
MODE = ["MSB", "APULL", "APUSH", "TRACK", "SAME", "RUNN0", "RUNN1", "RUNN2"]
CTLB = ["evt lane0", "evt lane1", "evt lane2", "evt lane3", "irq", "clear isr/icnt/run", "crc=FFFFFFFF", "halt"]
SIDE = ["none", "CK=0", "CK=1", "CK toggle"]
SLOT = ["D0", "D1", "D2", "D3"]
STALL = ["OUT w/o data (ocnt==0)", "IN APUSH w/ RX full", "WAIT cond false", "DLY counting", "PULL TX empty",
         "POP TX empty", "PUSH RX full", "PSH RX full", "@ waiting for tick (no other stall)"]
COND2 = {0: "TRACK re-centre on edge", 1: "fractional carry tick", 2: "pending tick held", 3: "LATE set",
         4: "automatic pull", 5: "automatic push (IN, APUSH)", 7: "DLY.T counting a tick",
         8: "lane halted by CTL", 9: "run bit set on a halted lane", 10: "@ issues with tick+pend (lateness)",
         11: "CRC register non-zero", 12: "run counter saturated (7)", 13: "MEM2 state (LD/ST)"}
EVENT = {20: "IRQ pin asserted", 21: "IRQ pin via lane irq flag", 22: "IRQ pin via RX not empty",
         23: "LRST write", 24: "LRST of a running lane", 25: "evt flag set (any)", 26: "CTL sets an event",
         27: "WAIT evt consumes the event", 28: "host sets an event (EVT write)"}
for _k in range(4):
    EVENT[_k] = f"TX FIFO full, lane {_k}"
    EVENT[4 + _k] = f"RX FIFO full, lane {_k}"
    EVENT[8 + _k] = f"TX overflow fault set (host push into full), lane {_k}"
    EVENT[16 + _k] = f"host reads empty RX FIFO, lane {_k}"
PIN = {0: "UIO pin enabled", 1: "UIO open-drain", 2: "UIO inverted", 3: "UIO constant slot (5-7)",
       4: "UIO output enable asserted", 5: "UO pin enabled", 6: "UO inverted"}

# Host registers (docs/ISA.md section 7): what can sensibly be written / read.
REGN = {0: "ID", 1: "VERSION", 2: "RUN", 3: "LRST", 4: "FAULT", 5: "IRQ", 6: "EVT", 7: "IRQEN", 8: "MEMLANE",
        9: "MEMADRL", 10: "MEMADRH", 11: "MEMDATA", 12: "SRC01", 13: "SRC23", 14: "STATE"}
HW = [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13] + [0x10 + 4 * n + j for n in range(4) for j in (0, 1)] \
    + list(range(0x20, 0x28)) + list(range(0x2A, 0x30)) + list(range(0x30, 0x38))
HR = [0, 1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14] + [0x10 + 4 * n + j for n in range(4) for j in range(4)] \
    + list(range(0x20, 0x28)) + list(range(0x2A, 0x30)) + list(range(0x30, 0x38))


def regname(a):
    if a in REGN:
        return f"0x{a:02X} {REGN[a]}"
    if 0x10 <= a < 0x20:
        return f"0x{a:02X} {['DATA', 'DATAT', 'LEVEL', 'PC'][a & 3]} lane {(a >> 2) & 3}"
    if 0x20 <= a < 0x28:
        return f"0x{a:02X} UIOCFG{a & 7}"
    if 0x2A <= a < 0x30:
        return f"0x{a:02X} UOCFG{a & 7}"
    return f"0x{a:02X} INSEL{a & 7}"


def catalogue():
    """{group: {(cat, val): name}}: every bin that is legal and therefore expected to be hit."""
    g = collections.OrderedDict()

    def add(group, cat, d):
        g.setdefault(group, {}).update({(cat, v): n for v, n in d.items()})

    ops = {}
    for o in range(16):
        for s in (0, 1):
            if s and o in (4, 15):   # BR: bit 11 is the offset; DLY ignores it
                continue
            ops[o * 2 + s] = ("@" if s else "") + OPS[o]
    add("opcodes (op x S bit)", 0, ops)
    add("OUT code x width", 1, {c * 4 + w: f"OUT {CN[c]} {WN[w]}" for c in range(4) for w in range(4)})
    add("OUT side/pair/crc/run/slot", 2, {i: f"OUT side {SIDE[i]}" for i in range(4)})
    add("OUT side/pair/crc/run/slot", 3, {0: "OUT pair (p)", 1: "OUT crc (c)", 2: "OUT run (r)"})
    add("OUT side/pair/crc/run/slot", 4, {i: f"OUT slot {SLOT[i]}" for i in range(4)})
    add("IN code x width", 5, {c * 4 + w: f"IN {CN[c]} {WN[w]}" for c in range(4) for w in range(4)})
    add("IN side/crc/run/slot", 6, {i: f"IN side {SIDE[i]}" for i in range(4)})
    add("IN side/crc/run/slot", 7, {1: "IN crc (c)", 2: "IN run (r)"})
    add("IN side/crc/run/slot", 8, {i: f"IN slot {i}" for i in range(4)})
    add("SETP/SETE", 9, {0: "SETP", 1: "SETE"})
    add("WAIT conditions (x invert)", 10, {i + 16 * v: f"WAIT {'!' if v else ''}{COND[i]}"
                                           for v in (0, 1) for i in range(16)})
    add("WAIT.T outcome", 11, {0: "WAIT.T condition true", 1: "WAIT.T timeout"})
    add("BR conditions (x invert)", 12, {i + 16 * v: f"BR {'!' if v else ''}{COND[i]}"
                                         for v in (0, 1) for i in range(16)})
    add("branch outcomes", 13, {0: "BR not taken", 1: "BR taken", 2: "DJNZ falls through", 3: "DJNZ taken"})
    add("JMP kinds", 14, {0: "JMP", 1: "CALL", 2: "RET", 3: "JR"})
    add("ALU functions", 15, {i: f"ALU {ALU[i]}" for i in range(16)})
    add("LD/ST (x memory bank)", 16, {0: "LD bank0", 1: "LD bank1", 2: "ST bank0", 3: "ST bank1"})
    add("MFS/MTS special registers", 17, {i + 16 * t: f"{'MTS' if t else 'MFS'} {SREG[i]}"
                                          for t in (0, 1) for i in range(16)})
    add("misc sub-opcodes", 18, {i: MISC[i] for i in range(8)})
    add("CTL argument bits", 19, {i: f"CTL {CTLB[i]}" for i in range(8)})
    add("SYNC / DLY variants", 20, {0: "SYNC constant phase", 1: "SYNC period-relative phase"})
    add("SYNC / DLY variants", 21, {0: "DLY n>0", 1: "DLY n=0", 2: "DLY.T n>0", 3: "DLY.T n=0"})
    add("MODE bits seen set", 22, {i: f"MODE.{MODE[i]}" for i in range(8)})
    add("stall causes", 23, {i: STALL[i] for i in range(9)})
    add("timer / lane conditions", 24, {k: v for k, v in COND2.items()})
    add("host register writes", 25, {a: "W " + regname(a) for a in HW})
    add("host register writes", 25, {128 + n: f"W MEMDATA lane {n}" for n in range(4)})
    add("host register reads", 26, {a: "R " + regname(a) for a in HR})
    add("host register reads", 26, {128 + n: f"R MEMDATA lane {n}" for n in range(4)})
    src = {lane * 4 + s: f"SRC lane{lane} <- lane{s}" for lane in range(4) for s in range(4)}
    src.update({16 + lane: f"SRC lane{lane} <- host" for lane in range(4)})
    src.update({32 + lane: f"linked push delivered into lane{lane}" for lane in range(4)})
    add("SRC links", 27, src)
    add("input source selections written", 28, {i: f"INSEL source {i}" for i in range(16)})
    add("pin configuration", 29, PIN)
    add("events, IRQ, FIFO and fault conditions", 30, EVENT)
    return g


def read_fcov(files):
    c = collections.Counter()
    for f in files:
        for line in open(f):
            a = line.split()
            if len(a) == 3:
                c[(int(a[0]), int(a[1]))] += int(a[2])
    return c


def func_table(bins, hits):
    """rows (group, [hit, total] per source) and the never-hit bin names."""
    rows, missing = [], []
    for grp, d in bins.items():
        r = [grp, len(d)] + [sum(1 for k in d if h[k]) for h in hits]
        rows.append(r)
        for k, n in d.items():
            if not hits[-1][k]:
                missing.append(f"{grp}: {n}")
    return rows, missing


# ----------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", type=int, default=64)
    ap.add_argument("--cycles", type=int, default=8000)
    ap.add_argument("-j", type=int, default=min(os.cpu_count() or 2, 8))
    ap.add_argument("--skip-lockstep", action="store_true")
    ap.add_argument("--skip-cocotb", action="store_true")
    ap.add_argument("--reuse", action="store_true", help="do not simulate; re-evaluate the data already in --out")
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "coverage"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    t0 = time.time()
    srcs = {}
    if not a.skip_lockstep:
        srcs["lockstep"] = lockstep(a, a.out) if not a.reuse else reuse(a.out, "lockstep", "cov_*.dat", "fcov_*.txt")
    if not a.skip_cocotb:
        srcs["cocotb"] = cocotb(a, a.out) if not a.reuse else reuse(a.out, "cocotb", "vl_*/coverage.dat",
                                                                   "fcov_*.txt")
    names = list(srcs)
    lines = []

    def emit(s=""):
        lines.append(s)
        print(s)

    emit("")
    emit("=" * 78)
    for n in names:
        emit(f"{n:9s}: {srcs[n]['info']}")

    # ---- code coverage
    sets = {n: srcs[n]["dat"] for n in names}
    if len(names) > 1:
        sets["union"] = sum((srcs[n]["dat"] for n in names), [])
    tabs, uncs, togs = {}, {}, {}
    for n, dats in sets.items():
        tabs[n], uncs[n], togs[n] = code_table(merge(dats))
    emit("")
    emit("CODE COVERAGE (Verilator; points hit / points total, summed over instances of a module;\n  a line point is a basic block or an if/else/case arm, so it includes branch coverage)")
    cols = list(sets)
    for typ in ("line", "toggle"):
        emit("")
        emit(f"{typ} coverage".ljust(26) + "".join(f"{c:>22s}" for c in cols))
        mods = sorted({m for n in cols for m in tabs[n] if typ in tabs[n][m]})
        tot = {n: [0, 0] for n in cols}
        for m in mods:
            cells = ""
            for n in cols:
                h, t = tabs[n][m][typ] if typ in tabs[n][m] else (0, 0)
                tot[n][0] += h
                tot[n][1] += t
                cells += f"{pct(h, t):>8s} {h:>5d}/{t:<6d}"
            emit(f"  {m:24s}{cells}")
        emit("  " + "TOTAL".ljust(24) + "".join(f"{pct(*tot[n]):>8s} {tot[n][0]:>5d}/{tot[n][1]:<6d}" for n in cols))

    # ---- functional coverage
    emit("")
    emit("FUNCTIONAL COVERAGE (Icarus + test/coverage/fcov.sv; bins hit / bins possible)")
    bins = catalogue()
    hits = [read_fcov(srcs[n]["fcov"]) for n in names]
    if len(names) > 1:
        hits.append(read_fcov(sum((srcs[n]["fcov"] for n in names), [])))
    rows, missing = func_table(bins, hits)
    emit("")
    emit("group".ljust(44) + "bins" + "".join(f"{c:>10s}" for c in cols))
    tot = [0] * (len(hits) + 1)
    for r in rows:
        emit(f"  {r[0]:42s}{r[1]:4d}" + "".join(f"{h:10d}" for h in r[2:]))
        tot = [x + y for x, y in zip(tot, r[1:])]
    emit("  " + "TOTAL".ljust(42) + f"{tot[0]:4d}" + "".join(f"{h:10d}" for h in tot[1:]))
    emit("  " + "TOTAL %".ljust(46) + "".join(f"{100.0 * h / tot[0]:9.1f}%" for h in tot[1:]))

    # ---- files
    with open(os.path.join(a.out, "uncovered.txt"), "w") as f:
        last = cols[-1]
        f.write(f"# RTL line points never hit ({last}); Verilator line numbers, src/*.sv\n")
        for (fn, typ), nums in sorted(uncs[last].items()):
            f.write(f"{fn} {typ}: {ranges(nums)}\n")
        f.write(f"\n# Toggle points never hit ({last}): signal[] direction x number of bit points\n")
        for m, c in sorted(togs[last].items()):
            f.write(f"{m}: " + ", ".join(f"{k} x{v}" for k, v in sorted(c.items())) + "\n")
        f.write(f"\n# Functional bins never hit ({last})\n")
        f.write("\n".join(missing) + "\n")
    if shutil.which("verilator_coverage") and sets[cols[-1]]:
        shutil.rmtree(os.path.join(a.out, "annotated"), ignore_errors=True)
        merged = os.path.join(a.out, "merged.dat")
        try:
            run(["verilator_coverage", "--write", merged] + sets[cols[-1]])
            run(["verilator_coverage", "--annotate", os.path.join(a.out, "annotated"), merged])
        except RuntimeError as e:
            emit(f"annotate skipped: {e}")
    with open(os.path.join(a.out, "summary.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    emit("")
    emit(f"{len(missing)} functional bins never hit; details in {os.path.relpath(a.out, ROOT)}/uncovered.txt")
    emit(f"total time {time.time() - t0:.0f}s")
    failed = sum(srcs[n].get("failed", 0) for n in names)
    if failed:
        emit(f"COVERAGE: FAIL ({failed} failed runs; coverage figures above are not valid)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
