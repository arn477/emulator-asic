#!/usr/bin/env bash
# Expose the container's IHP cell views where scripts/synth.sh and test/run.py --gl look for them (tools/ihp/,
# which is gitignored). The links point into the container, so they dangle on the host; that is harmless.
set -eu
cd "$(dirname "$0")/.."
uv sync --frozen --group test
lib=$PDK_ROOT/$PDK/libs.ref/sg13cmos5l_stdcell
mkdir -p tools/ihp
for f in "$lib"/lib/*.lib "$lib"/verilog/*.v; do ln -sf "$f" tools/ihp/; done
echo "tools/ihp ->"; ls tools/ihp
echo "pins (.devcontainer/versions.env):"; grep -E '^[A-Z0-9_]+=' .devcontainer/versions.env | sed 's/^/  /'
for t in iverilog yosys sby bitwuzla verilator; do printf '%-10s %s\n' "$t" "$(command -v $t || echo MISSING)"; done
iverilog -V | head -1
python3 -c "import cocotb; print('cocotb', cocotb.__version__)"
