#!/usr/bin/env python3
"""Summarise a Magic DRC report (LibreLane's Magic.DRC step, reports/drc.magic.rpt): errors per rule, and how many lie
completely inside the footprint of a macro instance (read from the final DEF and the macro's LEF SIZE).

    python3 -I scripts/magic_drc_summary.py <drc.magic.rpt> <final .def> <macro .lef> [macro cell name]

Prints a table and exits 1 if any error lies (even partly) outside every macro footprint.  The committed result for
the signoff layout is docs/magic_drc_summary.txt; docs/DESIGN.md section 8 explains why Magic DRC is not run in the flow.
"""
import re
import sys
from collections import Counter

TOL = 0.005  # um


def macro_boxes(def_path, lef_path, cell):
    lef = open(lef_path).read()
    m = re.search(rf"MACRO\s+{re.escape(cell)}\b.*?SIZE\s+([\d.]+)\s+BY\s+([\d.]+)", lef, re.S)
    w, h = float(m[1]), float(m[2])
    dbu = float(re.search(r"UNITS\s+DISTANCE\s+MICRONS\s+(\d+)", open(def_path).read())[1])
    boxes = []
    for line in open(def_path):
        m = re.match(rf"\s*-\s+(\S+)\s+{re.escape(cell)}\s+\+\s+\w+\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+(\w+)", line)
        if m:
            assert m[4] in ("N", "S", "FN", "FS"), f"rotated macro {m[1]} ({m[4]}) not handled"
            x, y = int(m[2]) / dbu, int(m[3]) / dbu
            boxes.append((m[1], x, y, x + w, y + h))
    return boxes


def main(argv):
    if len(argv) not in (3, 4):
        sys.exit(__doc__)
    rpt, def_path, lef_path = argv[:3]
    cell = argv[3] if len(argv) == 4 else "RM_IHPSG13_1P_256x16_c2_bm_bist"
    boxes = macro_boxes(def_path, lef_path, cell)
    rx = re.compile(r"^\s*([\d.\-]+)um\s+([\d.\-]+)um\s+([\d.\-]+)um\s+([\d.\-]+)um\s*$")
    per_rule, inside, outside = Counter(), Counter(), []
    rule, prev_dash = None, False
    lines = open(rpt).read().split("\n")
    for i, line in enumerate(lines):
        if line.startswith("-----"):
            # a rule heading is the line between two dashed lines
            if i >= 2 and lines[i - 2].startswith("-----") and lines[i - 1].strip():
                rule = lines[i - 1].strip()
            continue
        m = rx.match(line)
        if not m or rule is None:
            continue
        x0, y0, x1, y1 = (float(v) for v in m.groups())
        per_rule[rule] += 1
        if any(x0 >= bx0 - TOL and y0 >= by0 - TOL and x1 <= bx1 + TOL and y1 <= by1 + TOL for _, bx0, by0, bx1, by1 in boxes):
            inside[rule] += 1
        else:
            outside.append((rule, x0, y0, x1, y1))
    print(f"macro instances of {cell}: {len(boxes)}")
    for n, x0, y0, x1, y1 in boxes:
        print(f"  {n}: ({x0:.3f}, {y0:.3f}) - ({x1:.3f}, {y1:.3f}) um")
    print(f"{'rule':<90} {'errors':>8} {'inside macros':>14}")
    for r, n in per_rule.most_common():
        print(f"{r[:90]:<90} {n:>8} {inside[r]:>14}")
    tot, tin = sum(per_rule.values()), sum(inside.values())
    print(f"{'total':<90} {tot:>8} {tin:>14}")
    print(f"errors not completely inside a macro footprint: {len(outside)}")
    for o in outside[:20]:
        print("  ", o)
    return 1 if outside else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
