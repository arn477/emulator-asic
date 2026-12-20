#!/usr/bin/env python3
"""Reproduces the LAYERS_RC / VIAS_R numbers of src/config.json: least-squares fit of the extracted SPEF (OpenRCX, the
flow's RCX step) of net capacitance and resistance against the routed length per layer and the via count.

Two steps, the first inside OpenROAD (its Python API reads the ODB), the second plain Python (no numpy):

  # 1. per-net routed length per layer (um) and via count, from the detail-routed ODB
  openroad -python scripts/fit_layer_rc.py lengths <detail-routed .odb> <lengths.csv>
  # 2. fit against the SPEF extracted from the same layout
  python3 scripts/fit_layer_rc.py fit <nom .spef> <lengths.csv>

Inputs of the signoff configuration: runs/<tag>/48-openroad-detailedrouting/*.odb (step number may differ) and
runs/<tag>/58-openroad-rcx/nom/*.nom.spef.  Prints per-layer fF/um and ohm/um, ohm per via, and r2.  Only nets with more
than MIN_LEN um of Metal2-4 are used (shorter ones are dominated by pin and via parasitics).  Units in the config:
kOhm/um, pF/um, kOhm per cut.

Where the config values come from:
  * resistance per um: the tech LEF's own RPERSQ / WIDTH (Metal1 0.135/0.16 = 0.84375 ohm/um, Metal2-4 0.103/0.20 =
    0.515 ohm/um); the fit reproduces 0.515 on Metal2-4 (r2 1.000) and confirms the LEF.  Metal1 resistance is the LEF value.
  * capacitance per um: Metal2/3/4 are the fitted values.  Metal1 is not fitted and cannot be: the flow routes signals on
    Metal2-4 only (RT_MIN_LAYER Metal2; the fit prints Metal1 length 0), so there is no Metal1 wire to fit against.  Its
    entry only has to be non-zero and plausible for the resizer's table; it was set equal to Metal2's.  No routed wire
    uses it.
  * via resistance: the LEF's cut resistance (Cont 0.022, Via1-3 0.02 kOhm), which the resizer table also lacked.
"""
import re
import sys

MIN_LEN = 15.0


def lengths(odb_path, out_path):
    import odb  # only inside OpenROAD

    db = odb.dbDatabase.create()
    odb.read_db(db, odb_path)
    blk = db.getChip().getBlock()
    with open(out_path, "w") as out:
        for n in blk.getNets():
            w = n.getWire()
            if w is None or n.getSigType() != "SIGNAL":
                continue
            d = {"Metal1": 0.0, "Metal2": 0.0, "Metal3": 0.0, "Metal4": 0.0}
            vias = 0
            itr = odb.dbWirePathItr()
            itr.begin(w)
            path = odb.dbWirePath()
            shp = odb.dbWirePathShape()
            while itr.getNextPath(path):
                while itr.getNextShape(shp):
                    s = shp.shape
                    if s.isVia():
                        vias += 1
                    else:
                        nm = s.getTechLayer().getName()
                        if nm in d:
                            d[nm] += max(s.xMax() - s.xMin(), s.yMax() - s.yMin()) / 1000.0
            out.write(f"{n.getName()},{d['Metal1']},{d['Metal2']},{d['Metal3']},{d['Metal4']},{vias}\n")


def read_spef(path):
    txt = open(path).read()
    names = {m.group(1): m.group(2) for m in re.finditer(r"^(\*\d+) (\S+)$", txt, re.M)}
    cap, res, cur, sect = {}, {}, None, None
    for line in txt.splitlines():
        if line.startswith("*D_NET"):
            t = line.split()
            cur = names.get(t[1], t[1]).replace("\\", "")
            cap[cur], res[cur], sect = float(t[2]), 0.0, None
        elif line.startswith("*RES"):
            sect = "R"
        elif line.startswith("*CAP"):
            sect = "C"
        elif line.startswith("*END"):
            sect = None
        elif sect == "R" and cur:
            res[cur] += float(line.split()[3])
    return cap, res


def lstsq(A, y):
    """Normal equations, Gaussian elimination with partial pivoting."""
    n = len(A[0])
    M = [[sum(r[i] * r[j] for r in A) for j in range(n)] + [sum(r[i] * v for r, v in zip(A, y))] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda i: abs(M[i][c]))
        M[c], M[p] = M[p], M[c]
        for i in range(n):
            if i != c:
                f = M[i][c] / M[c][c]
                M[i] = [a - f * b for a, b in zip(M[i], M[c])]
    return [M[i][n] / M[i][i] for i in range(n)]


def fit(spef, csv):
    cap, res = read_spef(spef)
    rows, yc, yr = [], [], []
    m1_total = 0.0
    for line in open(csv):
        t = line.strip().rsplit(",", 5)
        k = t[0].replace("\\", "")
        m1, m2, m3, m4, v = (float(x) for x in t[1:])
        if k in cap and m2 + m3 + m4 > MIN_LEN:
            m1_total += m1
            rows.append([m2, m3, m4, v, 1.0])
            yc.append(cap[k])
            yr.append(res[k])
    print(f"{len(rows)} nets with more than {MIN_LEN} um of Metal2-4; Metal1 routed length in them: {m1_total:.1f} um")
    for name, y, scale, unit in (("capacitance", yc, 1000.0, "fF/um (const: fF)"), ("resistance", yr, 1.0, "ohm/um (const: ohm)")):
        x = lstsq(rows, y)
        mean = sum(y) / len(y)
        ss_res = sum((v - sum(a * b for a, b in zip(r, x))) ** 2 for r, v in zip(rows, y))
        r2 = 1 - ss_res / sum((v - mean) ** 2 for v in y)
        if name == "capacitance":
            print(f"{name}  [{unit}]  M2 {x[0]*scale:.4f}  M3 {x[1]*scale:.4f}  M4 {x[2]*scale:.4f}  per via {x[3]*scale:.4f}  const {x[4]*scale:.4f}  r2 {r2:.3f}")
        else:
            print(f"{name}  [{unit}]  M2 {x[0]:.4f}  M3 {x[1]:.4f}  M4 {x[2]:.4f}  per via {x[3]:.4f}  const {x[4]:.4f}  r2 {r2:.3f}")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "lengths":
        lengths(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 4 and sys.argv[1] == "fit":
        fit(sys.argv[2], sys.argv[3])
    else:
        sys.exit(__doc__)
