#!/usr/bin/env bash
# Fast lint gate: verilator --lint-only -Wall on the RTL, fails on any warning not waived in
# scripts/lint_waivers.vlt. The file list comes from info.yaml (source_files, in order);
# src/sram_bb.v declares the IHP SRAM macro as a black box, so no behavioural model is needed.
set -eu
cd "$(dirname "$0")/.."
files=$(sed -n '/source_files:/,/^[a-z_]*:/p' info.yaml | sed -n 's/^ *- *"\(.*\)".*/src\/\1/p')
[ -n "$files" ] || { echo "no source_files in info.yaml"; exit 2; }
# shellcheck disable=SC2086
verilator --lint-only -Wall --top-module tt_um_metronome scripts/lint_waivers.vlt $files
echo "LINT: clean"
