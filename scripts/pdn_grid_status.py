#!/usr/bin/env python3
"""Violation count of one power net from the output of scripts/pdn_final_check.tcl (no dependencies: the plugin imports it
and CI runs --selftest).

A net counts as clean only if both hold: its error report exists and has no "bbox =" lines, and the check's log carries
OpenROAD's own "PSM-0040 All shapes on net <net> are connected" statement.  A missing report or a missing statement is
a violation, so a check that did not run (or crashed) cannot read as "no violations".
"""
import re
import sys
import tempfile
import os


def net_violations(report_path, log_text, net):
    if not os.path.exists(report_path):
        return 1
    with open(report_path, encoding="utf8") as f:
        count = sum(1 for line in f if "bbox =" in line)
    if not re.search(rf"PSM-0040\].*net {re.escape(net)} are connected", log_text):
        count = max(count, 1)
    return count


def selftest():
    with tempfile.TemporaryDirectory() as d:
        rpt = os.path.join(d, "VPWR.rpt")
        ok_log = "[INFO PSM-0040] All shapes on net VPWR are connected.\n"
        assert net_violations(rpt, ok_log, "VPWR") == 1, "missing report must fail"
        open(rpt, "w").write("")
        assert net_violations(rpt, ok_log, "VPWR") == 0
        assert net_violations(rpt, "", "VPWR") == 1, "missing PSM-0040 must fail"
        assert net_violations(rpt, ok_log, "VGND") == 1, "PSM-0040 of another net must not count"
        open(rpt, "w").write("x bbox = ( 1 2 ) - ( 3 4 )\ny bbox = ( 1 2 ) - ( 3 4 )\n")
        assert net_violations(rpt, ok_log, "VPWR") == 2
    print("pdn_grid_status selftest: ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(__doc__)
