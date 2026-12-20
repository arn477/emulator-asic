# OpenROAD: PSM connectivity check of the finished power grid (after
# Project.ExtendPowerStripes), one error report per power net, in the format
# OpenROAD.GeneratePDN writes: librelane_plugin_sram_pdn.py counts the "bbox ="
# lines into design__power_grid_violation__count, which Checker.PowerGridViolations gates on.
#
# A check that errors must fail the step: the report of a net is written only after check_power_grid returned,
# an error aborts OpenROAD with a non-zero exit, and the Python side additionally requires the tool's
# "PSM-0040 All shapes on net <net> are connected" line for every net (scripts/pdn_grid_status.py).
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
read_current_odb
source $::env(SCRIPTS_DIR)/openroad/common/set_power_nets.tcl

foreach {net} "$::env(VDD_NETS) $::env(GND_NETS)" {
    set report_file $::env(STEP_DIR)/$net-grid-errors.rpt
    if { [catch {check_power_grid -net $net -error_file $report_file} err] } {
        puts stderr "\[ERROR\] Power grid check of $net failed: $err"
        exit 1
    }
    # check_power_grid writes the file only when it has errors to list; an empty file records a clean, completed check
    if { ![file exists $report_file] } {
        close [open $report_file "w"]
    }
}
