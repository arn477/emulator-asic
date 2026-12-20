#!/usr/bin/env python3
"""Gate on the physical-design metrics of a Tiny Tapeout hardening run (runs/wokwi/final/metrics.json).

LibreLane's own checkers cover most of this, but two things used to slip through: `design__violations` did not count
max-slew, max-cap or max-fanout violations (231 slow-corner slew violations on the first signoff run), and the flow's
setup/hold checkers looked at some corners only.  This gate fails on any of the following, in every corner:

  * max-slew and max-cap violations (any count above 0), max-fanout violations (more than FANOUT_MAX_NETS, which is 0);
  * setup or hold violations, or worst slack below a floor: setup >= SETUP_FLOOR_NS, hold >= HOLD_FLOOR_NS.  The floors are
    well under what the current closure gives; they exist so that tool or flow drift that erases the resizer-margin-based
    closure (src/config.json: PL/GRT_RESIZER_SETUP_SLACK_MARGIN 4.0, hold margins) fails CI before slack reaches zero;

and, once, on: power-grid connectivity violations, route DRC errors, antenna violations, LVS differences, illegal overlaps,
and IR drop on either VPWR or VGND above IR_DROP_MAX_PCT of the supply.  A metric that is missing fails the gate (a check that did
not run is not a pass).

    python3 scripts/check_pd_metrics.py runs/wokwi/final/metrics.json [--summary]
    python3 scripts/check_pd_metrics.py --selftest
"""
import json
import re
import sys

SETUP_FLOOR_NS = 0.5
HOLD_FLOOR_NS = 0.05
IR_DROP_MAX_PCT = 5.0

# Max fanout: no allowance.  (The first signoff configuration left one net at 9 loads against the library's 8: eight logic
# loads plus an antenna diode, which STA counts and the resizer does not.  Project.RepairDesignPostAntenna repairs to one
# load fewer so that the diode fits; docs/DESIGN.md section 8.)
FANOUT_MAX_NETS = 0

# IR drop is gated on both power nets, as a percentage of the supply the IR report itself used.  The two source sets are
# described in docs/DESIGN.md section 8: the pessimistic one (ir__drop__worst__net:*) is gated, the best-case one
# (ir__drop__worst__bestcase__net:*) must be present and is reported.
IR_NETS = ("VPWR", "VGND")

ZERO_PER_CORNER = [
    "design__max_slew_violation__count",
    "design__max_cap_violation__count",
    "timing__setup_vio__count",
    "timing__hold_vio__count",
]
ZERO_GLOBAL = [
    "design__power_grid_violation__count",
    "route__drc_errors",
    "route__antenna_violation__count",
    "antenna__violating__nets",
    "antenna__violating__pins",
    "magic__illegal_overlap__count",
    "design__lvs_error__count",
    "design__lvs_device_difference__count",
    "design__lvs_net_difference__count",
    "design__lvs_unmatched_device__count",
    "design__lvs_unmatched_net__count",
    "design__lvs_unmatched_pin__count",
    "design__violations",
]


def corners(m):
    return sorted({k.split("corner:")[1] for k in m if k.startswith("timing__setup__ws__corner:")})


def check(m):
    fails = []
    cs = corners(m)
    if len(cs) < 3:
        fails.append(f"expected 3 timing corners, found {cs}")
    for c in cs:
        for base in ZERO_PER_CORNER:
            k = f"{base}__corner:{c}"
            if k not in m:
                fails.append(f"{k}: missing")
            elif m[k] != 0:
                fails.append(f"{k} = {m[k]} (must be 0)")
        k = f"design__max_fanout_violation__count__corner:{c}"
        if k not in m:
            fails.append(f"{k}: missing")
        elif m[k] > FANOUT_MAX_NETS:
            fails.append(f"{k} = {m[k]} (allowed: {FANOUT_MAX_NETS}, see FANOUT_MAX_NETS)")
        for base, floor in (("timing__setup__ws", SETUP_FLOOR_NS), ("timing__hold__ws", HOLD_FLOOR_NS)):
            k = f"{base}__corner:{c}"
            if k not in m:
                fails.append(f"{k}: missing")
            elif m[k] < floor:
                fails.append(f"{k} = {m[k]:.3f} ns (floor {floor} ns)")
    for k in ZERO_GLOBAL:
        if k not in m:
            fails.append(f"{k}: missing")
        elif m[k] != 0:
            fails.append(f"{k} = {m[k]} (must be 0)")
    # The percentage is of the VPWR supply, for both rails: ir__supply__net:VGND is the ground rail's own "supply" (0 V),
    # and a ground bounce is a loss of VPWR - VGND headroom just as a VPWR droop is.
    supply = m.get("ir__supply__net:VPWR")
    if not supply:
        fails.append("ir__supply__net:VPWR: missing or zero")
    for net in IR_NETS:
        for k in (f"ir__drop__worst__net:{net}", f"ir__drop__worst__bestcase__net:{net}"):
            if k not in m:
                fails.append(f"{k}: missing")
        k = f"ir__drop__worst__net:{net}"
        if k in m and supply:
            pct = 100.0 * m[k] / supply
            if pct > IR_DROP_MAX_PCT:
                fails.append(f"{k} = {m[k]*1000:.1f} mV = {pct:.2f} % of {supply} V (limit {IR_DROP_MAX_PCT} %)")
    return fails


def summary(m):
    print("corner | setup ws | hold ws | max slew | max cap | max fanout")
    for c in corners(m):
        print(f"{c} | {m[f'timing__setup__ws__corner:{c}']:.3f} | {m[f'timing__hold__ws__corner:{c}']:.3f} | "
              f"{m.get(f'design__max_slew_violation__count__corner:{c}')} | {m.get(f'design__max_cap_violation__count__corner:{c}')} | "
              f"{m.get(f'design__max_fanout_violation__count__corner:{c}')}")
    for k in ("ir__supply__net:VPWR",) + tuple(f"ir__drop__{w}{v}__net:{n}" for v in ("", "__bestcase") for n in IR_NETS for w in ("worst", "avg")) + (
              "design__power_grid_violation__count", "route__drc_errors",
              "design__lvs_error__count", "magic__illegal_overlap__count", "power__total"):
        print(f"{k} = {m.get(k)}")


def selftest():
    """A passing set of metrics passes; each class of failure is caught."""
    good = {}
    for c, (su, ho) in {"nom_slow_1p08V_125C": (1.9, 0.6), "nom_typ_1p20V_25C": (7.5, 0.3), "nom_fast_1p32V_m40C": (10.7, 0.15)}.items():
        good[f"timing__setup__ws__corner:{c}"] = su
        good[f"timing__hold__ws__corner:{c}"] = ho
        for b in ZERO_PER_CORNER:
            good[f"{b}__corner:{c}"] = 0
    for k in ZERO_GLOBAL:
        good[k] = 0
    for c in list(good):
        if c.startswith("timing__setup__ws__corner:"):
            good["design__max_fanout_violation__count__corner:" + c.split(":")[1]] = FANOUT_MAX_NETS
    good["ir__supply__net:VPWR"] = 1.2
    for n in IR_NETS:
        good[f"ir__drop__worst__net:{n}"] = 0.003
        good[f"ir__drop__worst__bestcase__net:{n}"] = 0.0008
    assert check(good) == [], check(good)
    bad = [
        ("design__max_slew_violation__count__corner:nom_slow_1p08V_125C", 1),
        ("design__max_cap_violation__count__corner:nom_typ_1p20V_25C", 1),
        ("design__max_fanout_violation__count__corner:nom_fast_1p32V_m40C", 1),
        ("timing__setup__ws__corner:nom_slow_1p08V_125C", 0.2),
        ("timing__hold__ws__corner:nom_fast_1p32V_m40C", 0.0),
        ("timing__hold_vio__count__corner:nom_typ_1p20V_25C", 3),
        ("design__power_grid_violation__count", 12430),
        ("design__lvs_error__count", 1),
        ("antenna__violating__nets", 1),
        ("antenna__violating__pins", 2),
        ("route__antenna_violation__count", 1),
        ("ir__drop__worst__net:VPWR", 0.2),
        ("ir__drop__worst__net:VGND", 0.2),
        ("ir__supply__net:VPWR", 0.0),
    ]
    for k, v in bad:
        m = dict(good)
        m[k] = v
        assert check(m), f"{k}={v} was not caught"
    for k in list(good):
        m = dict(good)
        del m[k]
        assert check(m), f"missing {k} was not caught"
    print("check_pd_metrics selftest: ok")


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 1:
        sys.exit(__doc__)
    m = json.load(open(args[0]))
    if "--summary" in argv:
        summary(m)
    fails = check(m)
    for f in fails:
        print("FAIL:", f)
    print("PD metrics gate:", f"FAILED ({len(fails)})" if fails else "ok")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
