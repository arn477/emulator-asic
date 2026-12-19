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

Status: the arithmetic is checked, place and route has not been run yet.
