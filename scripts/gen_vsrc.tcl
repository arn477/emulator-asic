# Writes the PSM voltage-source files from a Project.ExtendPowerStripes (or later) .odb:
#   ODB=<file.odb> OUT=src [VDD=1.2] [PESSIMISTIC_END=bottom|top] openroad -exit -no_init scripts/gen_vsrc.tcl
#
# The tile DEF carries no power-pin geometry, so where the supply enters is an assumption (docs/DESIGN.md section 8).
# Two source sets are written, both ideal (no resistance in the tap itself), one 2 um tap per stripe end, on every
# full-height Metal4 stripe:
#   vsrc_<net>.loc            the pessimistic set: one end of each stripe only (PESSIMISTIC_END, default bottom), the
#                             set that VSRC_LOC_FILES points to and that check_pd_metrics.py gates on;
#   vsrc_bestcase_<net>.loc   the best case: both ends of each stripe (IRDROP_BESTCASE_VSRC_LOC_FILES).
# VDD is the typical-corner supply, which is the corner IRDropReport runs at.
read_db $::env(ODB)
set blk [ord::get_db_block]
set die [$blk getDieArea]
set H [expr {[$die yMax] / 1000.0}]
set vdd [expr {[info exists ::env(VDD)] ? $::env(VDD) : 1.2}]
set end [expr {[info exists ::env(PESSIMISTIC_END)] ? $::env(PESSIMISTIC_END) : "bottom"}]
set y_bot 3.8
set y_top [format %.3f [expr {$H - 3.8}]]
foreach {net volt} [list VPWR $vdd VGND 0] {
    set xs {}
    foreach w [[$blk findNet $net] getSWires] {
        foreach b [$w getWires] {
            if { [$b isVia] || [[$b getTechLayer] getName] ne "Metal4" } continue
            # full-height stripes only: the short pieces over a macro's bit-cell arrays are not taps
            if { ([$b yMax] - [$b yMin]) / 1000.0 < $H * 0.9 } continue
            lappend xs [format %.3f [expr {([$b xMin] + [$b xMax]) / 2000.0}]]
        }
    }
    set xs [lsort -unique -real $xs]
    set f [open $::env(OUT)/vsrc_$net.loc w]
    set g [open $::env(OUT)/vsrc_bestcase_$net.loc w]
    foreach x $xs {
        # x, y, tap edge length, voltage
        puts $f "$x,[expr {$end eq "top" ? $y_top : $y_bot}],2,$volt"
        puts $g "$x,$y_bot,2,$volt"
        puts $g "$x,$y_top,2,$volt"
    }
    close $f
    close $g
    puts "$net: [llength $xs] stripes"
}
