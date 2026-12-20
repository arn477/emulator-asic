#!/usr/bin/env bash
# Equivalence gate for the lane split: proves that formal/equiv/lane_ref.sv (src/lane.sv as of main c0dba26, before
# the split into lane_alu / lane_timer / lane_bitio) and the current `lane` hierarchy produce identical outputs in
# every cycle, for every input sequence from reset (k-induction, register correspondence as the invariant).
# Ends with EQUIV_RESULT: PASS|FAIL. Logs: build/equiv/corr.log. See docs/VERIFICATION.md section 4.1.
set -u
cd "$(dirname "$0")/.."; . scripts/env.sh
out=build/equiv; rm -rf "$out"; mkdir -p "$out"
(cd formal/equiv && sby -f -d "../../$out/corr" equiv.sby corr) > "$out/corr.log" 2>&1
st=$(grep -oE "DONE \((PASS|FAIL|UNKNOWN|ERROR)" "$out/corr.log" | tail -1 | sed 's/DONE (//'); st=${st:-ERROR}
echo "corr $st"
if [ "$st" = PASS ]; then echo "EQUIV_RESULT: PASS"; exit 0; fi
echo "  see $out/corr.log"; echo "EQUIV_RESULT: FAIL"; exit 1
