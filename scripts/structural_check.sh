#!/usr/bin/env bash
# Structural RTL checks with Yosys (no simulation): check -assert (multiple drivers, combinational loops, undriven
# wires), no latches, a single clock domain, no new flip-flops without reset (scripts/noreset_allowlist.txt), and
# every input (ui_in, uio_in, rst_n) reaching state only through its named synchroniser flop. Details: scripts/structural_check.py.
# Usage: scripts/structural_check.sh [src dir]     (default src/; the file list is always info.yaml's)
set -euo pipefail
cd "$(dirname "$0")/.."
src=${1:-src}
out=build/structural; mkdir -p "$out"
files=$(python3 scripts/filelist.py --prefix "$src" --sep " ")
sed "s|{SRC}|$files|; s|{OUT}|$out|" scripts/structural_check.ys > "$out/run.ys"
yosys -q -l "$out/yosys.log" -s "$out/run.ys" > "$out/out.txt" 2>&1 || { tail -30 "$out/out.txt"; echo "STRUCTURAL: FAIL (yosys check -assert or elaboration)"; exit 1; }
python3 scripts/structural_check.py "$out"
