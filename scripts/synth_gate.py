#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Synthesis regression gate: area, sequential area, cell count and ABC delay against a checked-in baseline.

    python3 scripts/synth_gate.py [--corner slow_1p08V_125C] [--threshold 0.5] [--no-run] [--update-baseline] [--exact]

Runs scripts/synth.sh (flattened Yosys + ABC on the IHP SG13CMOS5L cells; `--no-run` reads the build/syn/<corner>/
outputs of an earlier run instead), extracts the numbers from stat.txt / yosys.log, and runs a second, non-flattened
pass (build/syn/<corner>/modules.txt) for the area of every module on its own. The figures are compared with
scripts/synth_baseline.json. The run fails when the chip area, the sequential area, the cell count or the ABC delay
moves by more than --threshold percent (default 0.5), or when one module moves by more than that AND by at least
MODULE_MIN_UM2 (about one gate: just above float rounding, so a small module cannot grow unnoticed). Synthesis is
bit-exact deterministic for a given tool and PDK version, so the threshold only has to absorb rounding. The gate is a
ratchet: shrinking by more than the threshold fails too, until the baseline is refreshed, so headroom freed by an
optimisation cannot be spent later without anyone noticing. Chip area excludes the SRAM macros (the liberty has no
area for them).

`--exact` demands that every figure equal the baseline (no tolerance): CI uses it on a pull request that edits the baseline
file, so that an edit is only accepted if it is what `--update-baseline` writes for the RTL of that very commit.

`--update-baseline` rewrites scripts/synth_baseline.json from the run: do it in the PR that intentionally changes
area or timing, and say why in the description. Numbers are deterministic for a given Yosys/ABC and PDK version
(pinned in the devcontainer and the workflows); a tool bump changes them and needs a baseline refresh as well.
"""
import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE = os.path.join(ROOT, "scripts", "synth_baseline.json")
MODULE_MIN_UM2 = 1.0     # per-module change below this is rounding (the smallest cell is about 5 um2)
TARGET_PS = 9000         # same default as scripts/synth.sh


def sh(cmd, **kw):
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, **kw)
    if p.returncode:
        sys.exit(f"{' '.join(cmd[:3])} failed:\n{(p.stdout + p.stderr)[-2000:]}")
    return p


def module_name(n):
    n = n.lstrip("\\")
    m = re.match(r"\$paramod(?:\$[0-9a-f]+)?\\(\w+)", n)
    return m.group(1) if m else n


def parse_flat(out):
    stat = open(os.path.join(out, "stat.txt")).read()
    log = open(os.path.join(out, "yosys.log")).read()
    area = float(re.search(r"Chip area for module '\\tt_um_metronome': ([\d.]+)", stat).group(1))
    seq = float(re.search(r"used for sequential elements: ([\d.]+)", stat).group(1))
    cells = int(re.search(r"^\s*(\d+)\s+[\d.E+]+\s+cells", stat, re.M).group(1))
    delay = float(re.findall(r"Delay =\s+([\d.]+) ps", log)[-1])
    return {"area_um2": round(area, 1), "seq_area_um2": round(seq, 1), "cells": cells, "delay_ps": round(delay, 1)}


def parse_modules(path):
    """{module: local area} from a hierarchical `stat -liberty` (area of the module without its submodules)."""
    res, cur = {}, None
    for line in open(path):
        m = re.match(r"=== (.+) ===", line)
        if m:
            cur = m.group(1)
        m = re.search(r"Chip area for module '(.+)': ([\d.]+)", line)
        if m:
            res[module_name(m.group(1))] = round(float(m.group(2)), 1)
    return res


def run_modules(corner, out):
    lib = f"tools/ihp/sg13cmos5l_stdcell_{corner}.lib"
    src = sh([sys.executable, "scripts/filelist.py", "--prefix", "src", "--sep", " "]).stdout.strip()
    ys = (f"read_verilog -sv {src}\n"
          f"synth -top tt_um_metronome -noabc\ndfflibmap -liberty {lib}\n"
          f"abc -liberty {lib} -D {TARGET_PS} -constr scripts/abc.constr\nopt_clean -purge\n"
          f"tee -o {out}/modules.txt stat -liberty {lib}\n")
    sh(["yosys", "-q", "-p", ys])
    mods = parse_modules(os.path.join(ROOT, out, "modules.txt"))
    return mods


def pct(new, old):
    return 100.0 * (new - old) / old if old else 0.0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corner", default="slow_1p08V_125C", choices=["slow_1p08V_125C", "typ_1p20V_25C"])
    ap.add_argument("--threshold", type=float, default=0.5, help="allowed change in percent (default 0.5)")
    ap.add_argument("--no-run", action="store_true", help="read build/syn/<corner>/ of an earlier synth.sh run")
    ap.add_argument("--update-baseline", action="store_true", help="write the measured numbers as the new baseline")
    ap.add_argument("--exact", action="store_true", help="no tolerance: every figure must equal the baseline")
    ap.add_argument("--baseline", default=BASELINE)
    a = ap.parse_args()
    out = os.path.join("build", "syn", a.corner)
    if not a.no_run:
        sh(["bash", "scripts/synth.sh", a.corner])
    os.makedirs(os.path.join(ROOT, out), exist_ok=True)
    cur = parse_flat(os.path.join(ROOT, out))
    cur["modules_um2"] = run_modules(a.corner, out)
    cur["corner"] = a.corner

    if a.update_baseline:
        with open(a.baseline, "w") as f:
            json.dump(cur, f, indent=2, sort_keys=True)
            f.write("\n")
        print(f"baseline written to {os.path.relpath(a.baseline, ROOT)}")
        base = None
    else:
        base = json.load(open(a.baseline))
        if base.get("corner") != a.corner:
            sys.exit(f"baseline is for corner {base.get('corner')}, run with --corner {base.get('corner')}")

    b = base or cur
    fails = []
    if a.exact:
        a.threshold = 0.0
    print(f"{'metric':28s}{'baseline':>14s}{'now':>14s}{'delta':>9s}")
    rows = [("chip area (um2)", "area_um2"), ("  sequential area (um2)", "seq_area_um2"),
            ("cells", "cells"), ("ABC delay (ps)", "delay_ps")]
    for label, k in rows:
        d = pct(cur[k], b[k])
        bad = abs(d) > a.threshold
        print(f"{label:28s}{b[k]:>14,.1f}{cur[k]:>14,.1f}{d:>+8.2f}%" + ("  FAIL" if bad else ""))
        if bad:
            fails.append(f"{label.strip()} {'grew' if d > 0 else 'shrank'} {abs(d):.2f}% (limit {a.threshold}%)")
    print(f"\nper module (local area, um2; modules are synthesised on their own)")
    for m in sorted(set(cur["modules_um2"]) | set(b["modules_um2"])):
        n, o = cur["modules_um2"].get(m, 0.0), b["modules_um2"].get(m, 0.0)
        d = pct(n, o) if o else (100.0 if n else 0.0)
        bad = abs(d) > a.threshold and abs(n - o) >= (0.0 if a.exact else MODULE_MIN_UM2)
        print(f"  {m:26s}{o:>14,.1f}{n:>14,.1f}{d:>+8.2f}%" + ("  FAIL" if bad else ""))
        if bad:
            fails.append(f"module {m} {'grew' if d > 0 else 'shrank'} {abs(d):.2f}% ({n - o:+.1f} um2)")
    for f in fails:
        print("FAIL " + f)
    if fails and base:
        print("If the change is intended (growth or shrink), refresh with --update-baseline in this PR and say why.")
    if base:
        print("SYNTH_GATE: " + ("FAIL" if fails else "PASS"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
