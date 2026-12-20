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

Status: place and route passes in the Tiny Tapeout flow (`gds`, `precheck`, `gl_test`; results in [DESIGN.md](DESIGN.md#8-implementation-numbers)), with this floorplan. The first run failed in `OpenROAD.IRDropReport` with 72 PSM-0043 and PSM-0069:
the macro LEF has a Metal4 OBS band (y 39.085-45.205) between the `VDD!` and `VDDARRAY!` segments of each power column, with no metal
under it in the GDS, and the stripes that feed both segments cross it. `SramClassic` (`librelane_plugin_sram_pdn.py`,
`trim_sram_lef.py`, selected by `meta.flow` in `src/config.json`) hands LibreLane a LEF copy with the power columns cut out of that band, and the check passes.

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
IRDropReport step: with `meta.flow` set back to `Classic` it reproduces the 72 shorts, with `SramClassic` both nets are connected.
