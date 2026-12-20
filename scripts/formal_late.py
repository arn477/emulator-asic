#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Per-firmware formal LATE proof driver (docs/VERIFICATION.md, "Per-firmware LATE proof").

    formal_late.py [-j N] [--only NAME[,NAME...]] [--list] [--kind proof,reach,teeth]

Reads formal/late/firmware.toml. For every firmware in fw/ the table says either `proved` (unbounded PDR proof,
via SymbiYosys `abc pdr`, that LATE is never set and the code words are never written) or `excluded` with a
written reason. A proved entry also carries
  * teeth (optional): variants that the static checker rejects (or that drop an assumption) and that must FAIL formally,
  * reach: a non-vacuity run that must FAIL (the N-th @ instruction issues under the same assumptions); for a
    firmware without any @ the run with n = 1 must instead PASS (no @ can issue).
The ROM of each job is assembled from fw/<name>.asm with the normal assembler (no --force), so a build the static
timing checker rejects cannot be proved; teeth variants with `force = true` must be rejected by the assembler
without --force (checked) and are only then assembled with it.

PDR's run time varies a lot between runs of the same input (it restarts on wall-clock timers), so a run that hits
its cap is started again, `attempts` times (table); a PASS or FAIL is never retried.

CI fails when a proved entry does not prove, a teeth or reach job does not behave as required, the table and
fw/ disagree (stale), or a tool is missing. Needs the OSS CAD Suite (sby, yosys with slang) on PATH.
"""
import argparse
import concurrent.futures as cf
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from filelist import rtl_sources  # noqa: E402

TABLE = os.path.join(ROOT, "formal", "late", "firmware.toml")
HARNESS = os.path.join(ROOT, "formal", "late", "late_fw.sv")
BUILD = os.path.join(ROOT, "build", "formal_late")
ALL_ASSUME = ("RUN1", "FIFOA", "NOFULL")


def lane_sources(top="lane"):
    """The RTL files `top` needs, in info.yaml order: the closure of module instantiations and package uses
    (`pkg::`) starting at the file that defines `top`. Passing the whole file list instead makes PDR many times
    slower on the same design (i2c_ctrl: under a minute against more than 25 minutes), so it matters."""
    texts = {}
    for p in rtl_sources():
        t = open(p, encoding="utf-8").read()
        t = re.sub(r"//[^\n]*|/\*.*?\*/", "", t, flags=re.S)
        texts[p] = t
    defs = {}  # module / package name -> file
    for p, t in texts.items():
        for m in re.finditer(r"^\s*(?:module|package)\s+(\w+)", t, flags=re.M):
            defs[m.group(1)] = p
    if top not in defs:
        raise SystemExit(f"formal_late: no file in info.yaml defines module {top}")
    need, todo = set(), [defs[top]]
    while todo:
        p = todo.pop()
        if p in need:
            continue
        need.add(p)
        for name, q in defs.items():
            if q not in need and (re.search(rf"\b{name}\s*::", texts[p])
                                  or re.search(rf"^\s*{name}\s*(#\s*\(.*?\)\s*)?\w+\s*\(", texts[p],
                                               flags=re.M | re.S)):
                todo.append(q)
    return [p for p in rtl_sources() if p in need]


class Job:
    def __init__(self, fw, kind, variant, defines, assume, expect, timeout, force=False, reach_n=0, attempts=1):
        self.fw, self.kind, self.variant = fw, kind, variant
        self.defines, self.assume, self.expect = list(defines), list(assume), expect
        self.timeout, self.force, self.reach_n = timeout, force, reach_n
        self.attempts = attempts
        self.id = f"{fw}.{kind}" + (f".{variant}" if variant else "")
        self.status, self.secs, self.note, self.ok = "-", 0.0, "", False


def load_table():
    with open(TABLE, "rb") as f:
        t = tomllib.load(f)
    d = t.get("defaults", {})
    return d, t.get("firmware", [])


def check_stale(entries, on_disk=None):
    """Table and fw/ must name the same firmware; names unique. Returns the list of problems."""
    if on_disk is None:
        on_disk = {f[:-4] for f in os.listdir(os.path.join(ROOT, "fw")) if f.endswith(".asm")}
    names = [e["name"] for e in entries]
    errs = []
    for n in sorted(set(names)):
        if names.count(n) > 1:
            errs.append(f"STALE TABLE: {n} appears more than once in formal/late/firmware.toml")
    for n in sorted(on_disk - set(names)):
        errs.append(f"STALE TABLE: fw/{n}.asm is not in formal/late/firmware.toml (add it as proved or excluded)")
    for n in sorted(set(names) - on_disk):
        errs.append(f"STALE TABLE: formal/late/firmware.toml names {n}, but fw/{n}.asm does not exist")
    for e in entries:
        if e.get("expect") not in ("proved", "excluded"):
            errs.append(f"BAD ENTRY: {e['name']}: expect must be 'proved' or 'excluded'")
        elif e["expect"] == "excluded" and not e.get("reason", "").strip():
            errs.append(f"BAD ENTRY: {e['name']}: an excluded entry needs a written reason")
        elif e["expect"] == "proved":
            if "reach" not in e or not e["reach"]:
                errs.append(f"BAD ENTRY: {e['name']}: a proved entry needs a reach check")
    return errs


def make_jobs(defaults, entries):
    jobs = []
    d_assume = defaults.get("assume", list(ALL_ASSUME))
    for e in entries:
        if e["expect"] != "proved":
            continue
        n = e["name"]
        assume = e.get("assume", d_assume)
        defs = e.get("defines", [])
        att = e.get("attempts", defaults.get("attempts", 1))
        j = Job(n, "proof", "", defs, assume, "PASS", e.get("timeout", defaults.get("timeout", 900)), attempts=att)
        jobs.append(j)
        reaches = e["reach"] if isinstance(e["reach"], list) else [e["reach"]]
        for r in reaches:
            rj = Job(n, "reach", r.get("name", f"n{r.get('n', 1)}"), r.get("defines", defs), assume,
                     "PASS" if r.get("unreachable") else "FAIL", r.get("timeout", defaults.get("reach_timeout", 600)),
                     reach_n=r.get("n", 1), attempts=att)
            jobs.append(rj)
        for t in e.get("teeth", []):
            tj = Job(n, "teeth", t["name"], t.get("defines", defs), t.get("assume", assume), "FAIL",
                     t.get("timeout", defaults.get("teeth_timeout", 600)), force=t.get("force", False), attempts=att)
            jobs.append(tj)
    return jobs


def asm_cmd(fw, defines, *extra):
    cmd = [sys.executable, "-m", "metronome.asm", os.path.join(ROOT, "fw", fw + ".asm")]
    for d in defines:
        cmd += ["-D", d]
    return cmd + list(extra)


def run(cmd, **kw):
    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "sw"))
    return subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=ROOT, **kw)


def make_rom(job, d):
    """Assemble and write rom.svh. Returns an error string or None."""
    hexf, lst = os.path.join(d, "img.hex"), os.path.join(d, "list.txt")
    base = run(asm_cmd(job.fw, job.defines, "-o", hexf))
    open(os.path.join(d, "asm.log"), "w").write(base.stdout + base.stderr)
    if job.force:
        if base.returncode == 0:
            return "teeth build is accepted by the static checker (expected a rejection)"
        base = run(asm_cmd(job.fw, job.defines, "--force", "-o", hexf))
    if base.returncode != 0 or not os.path.exists(hexf):
        return "assembler rejected the build: " + (base.stderr.strip().splitlines() or ["?"])[-1]
    r = run(asm_cmd(job.fw, job.defines, "--list") + (["--force"] if job.force else []))
    open(lst, "w").write(r.stdout)
    words = [l.strip() for l in open(hexf) if l.strip()]
    code = []
    for l in r.stdout.splitlines():
        m = re.match(r"([0-9A-F]{3})  [0-9A-F]{4}  (.*)", l)
        if m and "(nop fill)" not in m.group(2):
            code.append(int(m.group(1), 16))
    if not words or not code:
        return "empty image or listing"
    s = "function automatic [15:0] rom(input [8:0] a);\n  case (a)\n"
    s += "".join("    9'd%d: rom = 16'h%s;\n" % (i, w) for i, w in enumerate(words))
    s += "    default: rom = 16'h0000;\n  endcase\nendfunction\n"
    s += "function automatic iscode(input [8:0] a);\n  case (a)\n"
    s += "".join("    9'd%d: iscode = 1'b1;\n" % a for a in code)
    s += "    default: iscode = 1'b0;\n  endcase\nendfunction\n"
    open(os.path.join(d, "rom.svh"), "w").write(s)
    return None


def write_sby(job, d):
    flags = [f"-D{a}" for a in job.assume]
    if job.reach_n:
        flags.append(f"-DREACH_N={job.reach_n}")
    paths = lane_sources()
    srcs = [os.path.basename(p) for p in paths]
    files = [os.path.relpath(p, d) for p in paths]
    open(os.path.join(d, "job.sby"), "w").write(
        "[options]\nmode prove\ndepth 40\nmulticlock off\n\n[engines]\nabc pdr\n\n[script]\nplugin -i slang\n"
        f"read_slang {' '.join(flags)} --top late_fw {' '.join(srcs)} late_fw.sv\nprep -top late_fw\n\n[files]\n"
        + "".join(f"{os.path.abspath(os.path.join(d, p))}\n" for p in files)
        + f"{HARNESS}\n{os.path.join(d, 'rom.svh')}\n")


def run_sby(job, d):
    log = open(os.path.join(d, "sby.log"), "w")
    p = subprocess.Popen(["sby", "-f", "-d", os.path.join(d, "sby"), os.path.join(d, "job.sby")], stdout=log,
                         stderr=subprocess.STDOUT, cwd=d, start_new_session=True)
    try:
        p.wait(timeout=job.timeout)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        return "TIMEOUT"
    log = open(os.path.join(d, "sby.log")).read()
    # The engine's own verdict first: PDR can return FAIL without a trace, and sby then ends with DONE (ERROR).
    m = re.findall(r"engine_0 \(abc pdr\) returned (PASS|FAIL)", log) or re.findall(r"DONE \((PASS|FAIL|UNKNOWN|ERROR)", log)
    return m[-1] if m else "ERROR"


def do_job(job):
    d = os.path.join(BUILD, job.id)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    t0 = time.time()
    err = make_rom(job, d)
    if err:
        job.status, job.note = "BUILD", err
    else:
        write_sby(job, d)
        # PDR restarts on wall-clock timers, so its run time varies by a factor of 10 or more from run to run on the
        # same input. A timeout is retried (a fresh run, not a longer one); a PASS or FAIL is final at once.
        for attempt in range(1, job.attempts + 1):
            job.status = run_sby(job, d)
            if attempt > 1 and job.status != "TIMEOUT":
                job.note = f"attempt {attempt}"
            if job.status != "TIMEOUT":
                break
    job.secs = time.time() - t0
    job.ok = job.status == job.expect
    return job


def table(jobs, entries):
    rows = [("firmware", "check", "assumptions", "expected", "result", "time", "")]
    for j in jobs:
        what = j.kind + (f":{j.variant}" if j.variant else "") + (f" (n={j.reach_n})" if j.reach_n else "")
        rows.append((j.fw, what, " ".join(j.assume) or "(none)", j.expect, j.status, f"{j.secs:.0f}s",
                     ("ok" if j.ok else "BAD") + (f" {j.note}" if j.note else "")))
    for e in entries:
        if e["expect"] == "excluded":
            rows.append((e["name"], "excluded", "-", "-", "-", "-", e["reason"].strip().split("\n")[0]))
    w = [max(len(r[i]) for r in rows) for i in range(6)]
    for i, r in enumerate(rows):
        print("  ".join(c.ljust(w[k]) for k, c in enumerate(r[:6])) + "  " + r[6])
        if i == 0:
            print("  ".join("-" * x for x in w))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-j", type=int, default=os.cpu_count() or 2, help="parallel jobs (each is single threaded)")
    ap.add_argument("--only", help="comma separated firmware names")
    ap.add_argument("--kind", help="comma separated subset of proof,reach,teeth")
    ap.add_argument("--list", action="store_true", help="print the jobs and exit")
    args = ap.parse_args()

    defaults, entries = load_table()
    errs = check_stale(entries)
    if errs:
        print("\n".join(errs))
        print("FORMAL_LATE_RESULT: FAIL")
        return 1
    for tool in ("sby", "yosys"):
        if not shutil.which(tool) and not args.list:
            print(f"missing tool: {tool} (put the OSS CAD Suite on PATH)")
            print("FORMAL_LATE_RESULT: FAIL")
            return 1
    jobs = make_jobs(defaults, entries)
    if args.only:
        want = set(args.only.split(","))
        jobs = [j for j in jobs if j.fw in want]
    if args.kind:
        jobs = [j for j in jobs if j.kind in args.kind.split(",")]
    if args.list:
        for j in jobs:
            print(j.id, "expect", j.expect, "assume", ",".join(j.assume), "timeout", j.timeout)
        return 0
    os.makedirs(BUILD, exist_ok=True)
    jobs.sort(key=lambda j: -j.timeout)  # long jobs first
    t0 = time.time()
    with cf.ThreadPoolExecutor(args.j) as ex:
        futs = [ex.submit(do_job, j) for j in jobs]
        for f in cf.as_completed(futs):
            j = f.result()
            print(f"[{time.time() - t0:5.0f}s] {j.id}: {j.status} (expected {j.expect}) {j.secs:.0f}s", flush=True)
    jobs.sort(key=lambda j: (j.fw, j.kind != "proof", j.kind != "reach", j.variant))
    print()
    table(jobs, entries)
    proved = sorted({j.fw for j in jobs if j.kind == "proof" and j.ok})
    bad = [j for j in jobs if not j.ok]
    excl = [e["name"] for e in entries if e["expect"] == "excluded"]
    ran = {j.fw for j in jobs}
    skipped = [e["name"] for e in entries if e["expect"] == "proved" and e["name"] not in ran]
    print(f"\n{len(proved)} proved, {len(excl)} excluded (no proof: {', '.join(excl) or '-'})")
    if skipped:
        print(f"not run in this selection ({len(skipped)}): {', '.join(skipped)}")
    for j in bad:
        print(f"FAILED: {j.id}: got {j.status}, expected {j.expect}. Log: {os.path.relpath(BUILD, ROOT)}/{j.id}/sby.log")
    print(f"total {time.time() - t0:.0f}s")
    print("FORMAL_LATE_RESULT:", "FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
