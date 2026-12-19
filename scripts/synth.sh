#!/usr/bin/env bash
# Synthesis estimate on the IHP CMOS5L cells: area and (pre-layout) critical path.
# Usage: scripts/synth.sh [slow_1p08V_125C|typ_1p20V_25C] [target ps]
set -e
cd "$(dirname "$0")/.."; . scripts/env.sh
corner=${1:-slow_1p08V_125C}; ps=${2:-9000}
lib=tools/ihp/sg13cmos5l_stdcell_$corner.lib
out=build/syn/$corner; mkdir -p "$out"
SRC="src/isa.sv src/sync_fifo.sv src/lane_mem.sv src/lane.sv src/host_spi.sv src/metronome_core.sv src/tt_um_metronome.sv src/sram_bb.v"
yosys -q -l "$out/yosys.log" -p "
  read_verilog -sv $SRC
  synth -top tt_um_metronome -flatten -noabc
  dfflibmap -liberty $lib
  abc -liberty $lib -D $ps -constr scripts/abc.constr -showtmp
  opt_clean -purge
  tee -o $out/stat.txt stat -liberty $lib
  write_verilog -noattr $out/netlist.v" > "$out/out.txt" 2>&1 || { tail -20 "$out/out.txt"; exit 1; }
grep -E "Delay|Chip area|sequential" "$out/yosys.log" "$out/stat.txt" | tail -5
