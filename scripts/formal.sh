#!/usr/bin/env bash
# Runs every SymbiYosys task in formal/ (at most 4 at once). Ends with FORMAL_RESULT: PASS|FAIL.
# Usage: scripts/formal.sh [task-name ...]   e.g. scripts/formal.sh lane_late spi_prove
set -u
cd "$(dirname "$0")/.."; . scripts/env.sh
out=build/formal; mkdir -p "$out"
ALL="lane:grid lane:late lane:latek lane:single lane:out lane:fifo lane:timer lane:cover
fifo:prove fifo:cover spi:prove spi:cover"
sel=""
if [ $# -gt 0 ]; then
  for t in "$@"; do for j in $ALL; do [ "${j%%:*}_${j##*:}" = "$t" ] && sel="$sel $j"; done; done
else sel="$ALL"; fi
[ -z "$sel" ] && { echo "no matching task"; echo "FORMAL_RESULT: FAIL"; exit 1; }

run_one() {
  j=$1; f=${j%%:*}; t=${j##*:}; d=build/formal/${f}_$t; s=$(date +%s)
  (cd formal && sby -f -d "../$d" "$f.sby" "$t") > "$d.log" 2>&1
  e=$(( $(date +%s) - s ))
  st=$(grep -oE "DONE \((PASS|FAIL|UNKNOWN|ERROR)" "$d.log" | tail -1 | sed 's/DONE (//'); st=${st:-ERROR}
  echo "$st ${f}_$t ${e}s" > "$d.result"
}
export -f run_one
rm -f $out/*.result
echo $sel | tr ' ' '\n' | xargs -P 4 -I{} bash -c 'run_one {}'

fail=0
printf '%-16s %-8s %s\n' TASK STATUS TIME
for j in $sel; do
  n=${j%%:*}_${j##*:}; r=$(cat $out/$n.result 2>/dev/null || echo "ERROR $n ?")
  set -- $r; printf '%-16s %-8s %s\n' "$2" "$1" "$3"
  [ "$1" = PASS ] || { fail=1; echo "  see $out/$n.log"; }
done
if [ $fail = 0 ]; then echo "FORMAL_RESULT: PASS"; else echo "FORMAL_RESULT: FAIL"; fi
exit $fail
