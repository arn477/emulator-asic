# Builds the Basys 3 bitstream without a project. Run from the repository root:
#   vivado -mode batch -source fpga/basys3/build.tcl -tclargs lint    RTL lint only (a few seconds)
#   vivado -mode batch -source fpga/basys3/build.tcl                  synthesis, place, route, bitstream
#   vivado -mode batch -source fpga/basys3/build.tcl -tclargs check   same flow on a Zynq-7010, no bitstream: the same
#                                       logic fabric and speed grade, for a Vivado without Artix-7 device files
# Everything lands in build/basys3. The script fails if timing is not met or a DRC error is left.
set mode [lindex $argv 0]
set part xc7a35tcpg236-1
set out  build/basys3
if {$mode eq "check"} {
    set part xc7z010clg400-1
    set out  build/basys3_check
}
if {[llength [get_parts -quiet $part]] == 0} {
    if {$mode eq "lint"} {
        set part xc7z010clg400-1
        puts "NOTE: no Artix-7 device files, linting for $part"
    } else {
        puts "BUILD_RESULT: FAIL  Vivado has no device files for $part. Add Artix-7 with the AMD installer (fpga/basys3/README.md)."
        exit 1
    }
}
file mkdir $out
# RTL list from info.yaml (single source of truth); sram_fpga.sv replaces the sram_bb.v blackbox.
set in_list 0
set fh [open info.yaml r]
foreach line [split [read $fh] "\n"] {
    if {[regexp {^\s*source_files:\s*$} $line]} { set in_list 1; continue }
    if {!$in_list} continue
    if {[regexp {^\s+-\s*["']?([^"'\s]+)["']?} $line -> f]} {
        if {$f ne "sram_bb.v"} { read_verilog -sv src/$f }
    } elseif {[string trim $line] ne ""} break
}
close $fh
read_verilog -sv [glob fpga/basys3/*.sv]
read_xdc fpga/basys3/timing.xdc
if {$part eq "xc7a35tcpg236-1"} { read_xdc fpga/basys3/basys3.xdc }

if {$mode eq "lint"} {
    synth_design -top basys3_top -part $part -lint -file $out/lint.csv
    puts "LINT_DONE"
    exit 0
}

synth_design -top basys3_top -part $part
write_checkpoint -force $out/synth.dcp
report_utilization -file $out/synth_utilization.rpt
opt_design
place_design
phys_opt_design
route_design
write_checkpoint -force $out/routed.dcp
report_utilization    -file $out/utilization.rpt
report_timing_summary -file $out/timing.rpt -max_paths 5
report_methodology    -file $out/methodology.rpt
report_cdc            -file $out/cdc.rpt
report_drc            -file $out/drc.rpt

set wns  [get_property SLACK [get_timing_paths -setup]]
set whs  [get_property SLACK [get_timing_paths -hold]]
set open [llength [get_nets -hierarchical -filter {ROUTE_STATUS == UNROUTED || ROUTE_STATUS == CONFLICTS}]]
set errs [llength [get_drc_violations -quiet -filter {SEVERITY =~ "*Error*"}]]
puts "RESULT WNS=$wns WHS=$whs UNROUTED=$open DRC_ERRORS=$errs"
if {$wns < 0 || $whs < 0 || $open > 0 || $errs > 0} {
    puts "BUILD_RESULT: FAIL"
    exit 1
}
if {$mode ne "check"} { write_bitstream -force $out/metronome_basys3.bit }
puts "BUILD_RESULT: PASS"
