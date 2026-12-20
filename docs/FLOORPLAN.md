# Floorplan

Die of an 8x4 tile on SG13CMOS5L, from Tiny Tapeout's `tt_block_8x4_pgvdd.def`: **1724.16 x 710.64 um** (1.225 mm2).
All signal pins are on the top edge at its left end (x = 29 to 191 um).

Each `RM_IHPSG13_1P_256x16_c2_bm_bist` macro is 236.8 x 118.78 um, with its signal pins on the bottom edge in orientation `N` and on
the top edge in `FS`. The eight macros take 0.225 mm2.

```
 pins
 |||||                                      +--------+--------+
 +-----                                     | mem3.0 | mem3.1 |   y = 585.90  (N, pins down)
                                            +--------+--------+
                 one open logic region, every macro pin faces it

 +--------+--------+--------+--------+--------+--------+
 | mem0.0 | mem0.1 | mem1.0 | mem1.1 | mem2.0 | mem2.1 |          y = 3.78    (FS, pins up)
 +--------+--------+--------+--------+--------+--------+
 x=3.36   273.12   542.88   812.64  1082.40  1352.16
```

- `x = 3.36 + n * 11.24` um with n a multiple of 4 puts the 44.96 um power stripes on the macros' own power columns, as required by the
  SRAM example. The columns are 24 x 11.24 = 269.76 um apart, which leaves 33 um between macros.
- Macros that share a column have the same x, because the power stripes run the full height of the tile.
- The top row ends at 704.68 um, inside the core area (706.86 um), and starts far to the right of the signal pins.
- The instance names in `src/config.json` are `u_core.u_mem<lane>.bank<0|1>`. The memories are written out, not generated, so
  the names have no brackets to escape.

Status: place and route passes in the Tiny Tapeout flow (`gds`, `precheck`, `gl_test`; results in [DESIGN.md](DESIGN.md#8-implementation-numbers)), with this floorplan.

## SRAM power: ExtendPowerStripes, and the LEF trim on top of it

The competition brief says to fix the SRAM power stripes with `ExtendPowerStripes` and not to edit only the LEF. Both are done, and
they do different jobs:

- **`Project.ExtendPowerStripes`** (`librelane_plugin_sram_pdn.py`, `odb_stripes.py`) is the fix the brief asks for: the tile's Metal4
  power stripes are extended over every macro and land on the macro's own power columns, so the SRAM is powered by real metal in the
  layout. Without it the macros would not be connected to the grid at all (6375 + 6055 PSM violations after `pdngen`).
- **`trim_sram_lef.py`** is an additional correction of a conservative PDK abstract. The macro LEF has a Metal4 OBS band (y 39.085-45.205)
  between the `VDD!` and `VDDARRAY!` segments of each power column, and the extended stripes that feed both segments cross it. OpenROAD's
  power-grid check treats every OBS shape as metal, so the first run failed in `OpenROAD.IRDropReport` with 72 PSM-0043 and PSM-0069
  (a short between the stripe and the "obstruction"), although the GDS has no metal there. `SramClassic` hands LibreLane a LEF copy in
  which the power columns are cut out of that band (275 um2 of OBS, x 4.26..232.54 um). Pins are unchanged. The stripes, and the
  real metal of the macro that they connect to, are untouched; the trim removes only an obstruction that covers no metal.
- **The trim is checked against the GDS in CI.** `scripts/check_lef_trim.py` (job `lef_trim_guard`) recomputes the removed area from the
  PDK's LEF and intersects it with the macro's flattened GDS: Metal4 (50/0), Via3 (49/0), Via4 and Metal5 inside it must all be empty
  (measured: 0.000 um2 of Metal4 and of Via3), the removed area must not be empty, and the PIN sections must be unchanged. It reads
  `RM_IHPSG13_1P_256x16_c2_bm_bist` at `IHP_PDK_REF` of `.devcontainer/versions.env`. That is now the single PDK pin: the gds job fails
  if the commit that LibreLane's ciel installed (`tt_submission/pdk.json`) differs from it, and the dev container and the other jobs use it too, so the earlier
  mismatch (container `b1dafc43...`, gds flow `e73adb40...`) no longer exists; the guard fetches the views through the `setup-ihp-views` action (`sram: true`). If a PDK update changes the abstract, the guard fails
  rather than the trim silently removing something real.

The approach (the LEF trim, the stripe extension and the `SramClassic` flow) is taken from Ken Pettit's
[kdp1965/ihp-um-janestreet-prism](https://github.com/kdp1965/ihp-um-janestreet-prism), the project the brief cites; the files say so in their headers.

## Power-grid checks

- **Connectivity.** `OpenROAD.GeneratePDN` runs a PSM connectivity check right after `pdngen`, before `ExtendPowerStripes` has connected the
  macros, so the 12430 violations it records are an artefact of checking too early (6375 on VPWR, 6055 on VGND: every macro `VDD!`,
  `VDDARRAY!` and `VSS!` pin is still unconnected then). `Project.CheckExtendedPowerGrid` runs the same check after `ExtendPowerStripes`, replaces
  the metric, and `Checker.PowerGridViolations` (`ERROR_ON_PDN_VIOLATIONS`, back to its default of on) gates on it: the count is 0, and
  `IRDropReport` reports "All shapes on net VPWR/VGND are connected" (PSM-0040).
  The check cannot mask its own failure: `scripts/pdn_final_check.tcl` writes a net's error report only after `check_power_grid` returned and
  exits non-zero if it raised (demonstrated by pointing it at a net that does not exist: PSM-0028, exit status 1, no report), and
  the Python side (`scripts/pdn_grid_status.py`, self-tested in `lef_trim_guard`) counts a net as a violation unless its report exists and the log
  holds OpenROAD's own "PSM-0040 All shapes on net ... are connected" line for that net, VPWR and VGND alike.
- **IR drop is a bound, not a measurement.** `VSRC_LOC_FILES` was unset, so PSM used the whole top layer as the supply and gave 0.01 % drop and a 0 V
  "supply" on VGND. The tile's power pins carry no geometry in Tiny Tapeout's tile DEF (`tt_block_8x4_pgvdd.def` has VPWR/VGND special nets
  only), so where the shuttle's top level feeds these stripes is not known here, and no choice of source locations is conservative by
  construction. Two ideal-source sets are therefore reported, both generated from the final ODB by `scripts/gen_vsrc.tcl`
  (a 2 um tap on every full-height Metal4 stripe): sources at **both ends** of each stripe (`src/vsrc_bestcase_*.loc`), the least drop this
  grid can show, which is a best case and not a conservative one; and at **one end only**, the bottom (`src/vsrc_VPWR.loc`, `src/vsrc_VGND.loc`), the
  pessimistic bound that `VSRC_LOC_FILES` points to, so it is what `Project.IRDropReport` and the CI gate use. Feeding from the top end
  instead gives a smaller drop (2.05 / 2.09 mV against 2.78 / 2.79 on the final layout of the first signoff run). Both nets are in the gate and in `metrics.json`. The numbers are in
  [DESIGN.md](DESIGN.md#8-implementation-numbers).

## Local place and route

`scripts/harden_local.sh` runs the gds workflow's LibreLane (3.1.0rc1, Docker image, native on Apple silicon) on the same merged
config. It fetches tt-support-tools into `tt/` at the commit `TT_TOOLS_REF` and builds `.venv-tt` on first use (both git-ignored);
needs `docker` and `uv`. The LibreLane version, that commit and the other tool pins come from `.devcontainer/versions.env`, the
file the gds workflow reads too (the action's own default for the tt-support-tools ref is the moving branch `main`, so `gds.yaml`
passes the pin explicitly). The LibreLane tools themselves (OpenROAD, Yosys, Magic, KLayout) are not in the dev container, which
would add several GB: they run in the `ghcr.io/librelane/librelane` image of that version.

```
scripts/harden_local.sh pdn            # synthesis .. Project.ExtendPowerStripes + PSM connectivity check (about 4 min)
scripts/harden_local.sh place          # .. detailed placement
scripts/harden_local.sh full           # everything, IRDropReport included (CI takes about 50 min)
scripts/harden_local.sh resume place   # continue runs/local from its last finished step to the given target (pdn|place|full)
scripts/harden_local.sh check          # only the connectivity check on runs/local
```

`TAG=x` uses `runs/x`. The check (`scripts/pdn_check.tcl`, `check_power_grid`) reports the same PSM-0043 / PSM-0069 as the
IRDropReport step: with `meta.flow` set back to `Classic` it reproduces the 72 shorts, with `SramClassic` both nets are connected. The `pdn` target stops after `ExtendPowerStripes`; the full flow also runs `Project.CheckExtendedPowerGrid`.
