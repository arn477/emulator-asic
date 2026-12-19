#!/usr/bin/env bash
# test/requirements.txt is what Tiny Tapeout's own jobs install; it is generated from uv.lock.
#   bash scripts/check_requirements.sh          fail if it drifted
#   bash scripts/check_requirements.sh --write  regenerate
set -eu
cd "$(dirname "$0")/.."
gen() {
    echo "# Generated from uv.lock by scripts/check_requirements.sh --write. Do not edit by hand."
    uv export --frozen --only-group test --no-hashes --no-emit-project --no-header --no-annotate
}
if [ "${1:-}" = "--write" ]; then
    gen > test/requirements.txt
else
    gen | diff -u test/requirements.txt - || { echo "test/requirements.txt is out of date: run scripts/check_requirements.sh --write" >&2; exit 1; }
fi
