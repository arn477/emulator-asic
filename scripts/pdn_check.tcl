# OpenROAD: connectivity check of the power grid in a step's .odb (the same PSM
# check IRDropReport runs, minus the solve).  Usage: ODB=<file.odb> openroad -exit scripts/pdn_check.tcl
read_db $::env(ODB)
set bad 0
foreach net {VPWR VGND} {
    puts "== check_power_grid -net $net"
    if { [catch { check_power_grid -net $net } err] } {
        puts "FAIL $net: $err"
        incr bad
    } else {
        puts "OK $net"
    }
}
if { $bad } { exit 1 }
