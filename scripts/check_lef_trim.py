#!/usr/bin/env python3
"""Regression guard for trim_sram_lef.py: the OBS area it removes from the SRAM LEF must hold no real metal.

The IHP SRAM LEF has a Metal4 obstruction band (y 39.085-45.205) between the VDD! and VDDARRAY! segments of
each power column.  trim_sram_lef.py cuts the power columns out of it so that the tile's power stripes can cross
the gap (docs/FLOORPLAN.md).  That is only correct if the macro's GDS has no Metal4 where the obstruction is
removed.  This script recomputes the removed area from the LEF in the PDK and intersects it with the macro's
real shapes, flattened:

  * Metal4  (GDS 50/0)  : must be empty in the removed area;
  * Via3    (GDS 49/0)  : must be empty (nothing lands on Metal4 there from below);
  * Via4    (GDS 66/0) and Metal5 (GDS 67/0): must be empty (nothing lands from above).

It also checks that the removed area is not empty (so the guard cannot pass vacuously), that it lies inside
the original obstruction, and that every PIN section of the LEF is unchanged.

    python3 scripts/check_lef_trim.py <PDK_ROOT>/ihp-sg13cmos5l/libs.ref/sg13cmos5l_sram  [macro]

Needs the `klayout` Python module (pip install klayout).  Exit status 1 on any failure.
"""
import os
import re
import sys

import klayout.db as kdb

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import trim_sram_lef  # noqa: E402

DEFAULT_MACRO = "RM_IHPSG13_1P_256x16_c2_bm_bist"
OBS_LAYER = "Metal4"
# IHP SG13 GDS layer/datatype of the layers that could connect to, or be, the metal in the removed area.
CHECK_LAYERS = {"Metal4": (50, 0), "Via3": (49, 0), "Via4": (66, 0), "Metal5": (67, 0)}


def lef_obs_region(text, layer, dbu):
    """Region (database units) of the OBS RECTs on LAYER."""
    obs = re.search(r"^(\s*OBS\s*\n)(.*?)(^\s*END\s*$)", text, re.S | re.M)
    assert obs, "no OBS section"
    region = kdb.Region()
    current = None
    for line in obs.group(2).splitlines():
        t = line.split()
        if not t:
            continue
        if t[0] == "LAYER":
            current = t[1].rstrip(";")
        elif t[0] == "RECT" and current == layer:
            x1, y1, x2, y2 = (round(float(v) / dbu) for v in t[1:5])
            region.insert(kdb.Box(x1, y1, x2, y2))
    return region.merged()


def pin_sections(text):
    return [m.group(0) for m in re.finditer(r"^\s*PIN\s+(\S+)\s*\n.*?^\s*END\s+\1\s*$", text, re.S | re.M)]


def main(argv):
    if not 1 <= len(argv) <= 2:
        sys.exit(__doc__)
    libdir = argv[0]
    macro = argv[1] if len(argv) > 1 else DEFAULT_MACRO
    lef_path = os.path.join(libdir, "lef", macro + ".lef")
    gds_path = os.path.join(libdir, "gds", macro + ".gds")
    text = open(lef_path).read()
    trimmed, report = trim_sram_lef.trim(text, OBS_LAYER)
    print("\n".join(report))

    layout = kdb.Layout()
    layout.read(gds_path)
    dbu = layout.dbu
    top = layout.cell(macro) or layout.top_cell()

    before = lef_obs_region(text, OBS_LAYER, dbu)
    after = lef_obs_region(trimmed, OBS_LAYER, dbu)
    removed = before - after
    um2 = dbu * dbu
    failures = []
    if removed.is_empty():
        failures.append("the trim removed nothing: the guard would pass vacuously (did the PDK LEF change?)")
    if not (after - before).is_empty():
        failures.append("the trimmed OBS is not a subset of the original OBS")
    if pin_sections(text) != pin_sections(trimmed):
        failures.append("a PIN section of the LEF changed")
    bb = removed.bbox()
    print(f"removed {OBS_LAYER} OBS area: {removed.area() * um2:.3f} um2 in {removed.count()} polygon(s), "
          f"x {bb.left * dbu:.3f}..{bb.right * dbu:.3f}, y {bb.bottom * dbu:.3f}..{bb.top * dbu:.3f}")

    for name, (ln, dt) in CHECK_LAYERS.items():
        idx = layout.find_layer(ln, dt)
        if idx is None:
            print(f"  {name} ({ln}/{dt}): not in the GDS")
            continue
        shapes = kdb.Region(top.begin_shapes_rec(idx)).merged()
        hit = shapes & removed
        print(f"  {name} ({ln}/{dt}): {shapes.area() * um2:.1f} um2 in the macro, {hit.area() * um2:.3f} um2 inside the removed area")
        if not hit.is_empty():
            failures.append(f"{name} ({ln}/{dt}) has {hit.area() * um2:.3f} um2 inside the removed OBS area")
    if "Metal4" in CHECK_LAYERS and layout.find_layer(*CHECK_LAYERS["Metal4"]) is None:
        failures.append("no Metal4 (50/0) in the GDS: wrong layer map?")

    for f in failures:
        print("FAIL:", f)
    print("LEF trim guard:", "FAILED" if failures else "ok")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
