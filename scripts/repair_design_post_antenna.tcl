# OpenROAD: the post-global-route design repair (a copy of LibreLane's repair_design_postgrt.tcl) with the max-fanout limit
# lowered by ANTENNA_DIODE_FANOUT_RESERVE for the repair only.
#
# Why: RepairAntennas (which runs before this step) puts an antenna diode on the net it repairs.  STA counts the
# diode's pin as a load, the resizer's repair_design does not, so a net with MAX_FANOUT_CONSTRAINT logic loads plus a
# diode is a max-fanout violation (9 against 8, net4062 in the first signoff run) that repair_design cannot see.  Repairing
# to one load fewer leaves room for the diode.  The limit in the SDC, which STA and the CI gate check, stays at
# MAX_FANOUT_CONSTRAINT.
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
source $::env(SCRIPTS_DIR)/openroad/common/resizer.tcl

read_current_odb

set_propagated_clock [all_clocks]
set_dont_touch_objects

source $::env(SCRIPTS_DIR)/openroad/common/set_rc.tcl
source $::env(SCRIPTS_DIR)/openroad/common/grt.tcl
estimate_parasitics -global_routing

set repair_fanout [expr {int($::env(MAX_FANOUT_CONSTRAINT)) - int($::env(ANTENNA_DIODE_FANOUT_RESERVE))}]
puts "\[INFO\] Repairing to max fanout $repair_fanout (limit $::env(MAX_FANOUT_CONSTRAINT) less $::env(ANTENNA_DIODE_FANOUT_RESERVE) for an antenna diode)"
set_max_fanout $repair_fanout [current_design]

set arg_list [list]
lappend arg_list -verbose
lappend arg_list -max_wire_length $::env(GRT_DESIGN_REPAIR_MAX_WIRE_LENGTH)
lappend arg_list -slew_margin $::env(GRT_DESIGN_REPAIR_MAX_SLEW_PCT)
lappend arg_list -cap_margin $::env(GRT_DESIGN_REPAIR_MAX_CAP_PCT)
if { $::env(GRT_DESIGN_REPAIR_MAX_UTILIZATION) > 0 } {
    lappend arg_list -max_utilization $::env(GRT_DESIGN_REPAIR_MAX_UTILIZATION)
}
log_cmd repair_design {*}$arg_list

source $::env(SCRIPTS_DIR)/openroad/common/dpl.tcl
unset_dont_touch_objects
if { $::env(GRT_DESIGN_REPAIR_RUN_GRT) } {
    source $::env(SCRIPTS_DIR)/openroad/common/grt.tcl
}

write_views
