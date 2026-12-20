# Metronome design write-up

This document explains what was built and why. The normative definition is [ISA.md](ISA.md); where this document and
ISA.md differ, ISA.md is right. [VERIFICATION.md](VERIFICATION.md) says what has and has not been checked.

Note on the reasoning: the rationale below was written by the AI tool that did the design, after the design existed.
No experiment compared the alternatives listed in section 9; they are reasons, not measurements.

## 1. Goal and the main decision

The task is a chip that can emulate many different protocols, judged first on flexibility. Two designs were considered
in outline:

1. A fixed-function block per protocol (UART, SPI, I2C ...). Fast to build, each block is small, but the set of protocols is
   fixed at tape-out.
2. A small programmable engine, with the hardware that is expensive or inexact in software (timing, bit coding, CRC)
   built in.

Metronome is option 2. The question for option 2 is what the engine should guarantee. A protocol on a wire is mostly a
set of edges at the right times, so the design makes **edge timing a property of the instruction set**: a program says
where on the timer grid an instruction must happen, and the hardware both enforces it and reports when a program failed
to meet it.

## 2. Structure

Four identical lanes plus shared plumbing (`src/metronome_core.sv`):

- **Lane** (`src/lane.sv` and the three modules it instantiates, 790 non-blank lines in four files): a 16-bit CPU with 8 registers, a 9-bit program counter and a 512 x 16 memory shared
  between program and data. Around the CPU: an 8-bit output shift register (`osr`) and input shift register (`isr`), a CRC
  unit with a 32-bit register and a programmable 32-bit reflected polynomial, a 3-bit run-length counter, a tick timer, a
  free-running cycle counter (`now`), and 5 output slots (D0..D3 and CK) each with a value and an output enable.
  The lane is split into four modules, all with plain ports, which flatten to the same logic:

  | Module | File | Contents |
  |---|---|---|
  | `lane` | `src/lane.sv` | decode, conditions, issue/stall, sequencer, register file and write-back, special-register read, flags and configuration, sticky flags, FIFO side, output slots |
  | `lane_timer` | `src/lane_timer.sv` | tick down-counter with fraction accumulator, SYNC phase, `pend`, `now`, `period`/`frac`, and the `DLY` counter (`DLY.T` counts ticks, so it shares `tick_av`) |
  | `lane_bitio` | `src/lane_bitio.sv` | OSR/ISR shifters with `ocnt`/`icnt`/`otag`, CRC, run length, `last_bit`, NRZI level; one `always_ff` whose assignment order is the priority between overlapping instructions |
  | `lane_alu` | `src/lane_alu.sv` | combinational ALU; one adder shared by ADD/SUB/CMP, DJNZ, ADDI and CMPI through the operand mux |
- **Memory** (`src/lane_mem.sv`): two IHP 256 x 16 SRAM macros per lane, eight in total. Read data is valid one cycle after
  the address.
- **FIFOs** (`src/sync_fifo.sv`): per lane a TX FIFO (host or another lane to this lane) and an RX FIFO (this lane to the host),
  8 entries of 9 bits, `{tag, byte}`. The tag is free for firmware; by convention it marks the last byte of a frame.
- **Host port** (`src/host_spi.sv`, register file in `metronome_core.sv`): SPI mode 0, at most clk/8. The host loads
  programs through a memory port that works only while a lane is idle, starts and stops lanes, pushes and pops FIFOs and
  reads status. The `IRQ` pin is an OR of lane IRQ flags and "RX FIFO not empty" flags.
- **Pins**: inputs pass through a two-flop synchroniser, then each lane picks four inputs from 16 sources with `INSEL`
  (`uio[0..7]`, `ui_in[3..7]`, constants). Outputs go through a registered crossbar: each of the 14 output pins
  (`uo_out[2..7]`, `uio[0..7]`) names a source `{lane, slot}`, an inversion, an open-drain bit and an enable.
  After reset all pins are undriven.

The lanes do not share memory or registers. They interact through FIFO links (`SRC`), through event flags (`CTL`
sets `evt` on any lane), and through the pins.

## 3. The timing model

This is the unusual part, so it is explained in full.

**Tick timer.** Each lane has `period` (16 bits), `frac` (8 bits), a down counter `tcnt`, a fraction accumulator `acc`, and
a `pend` bit. A tick occurs when `tcnt == 0`. After a tick the counter reloads with `period - 1`, plus 1 when the
accumulator `acc + frac` overflows 8 bits. So the average period is `period + frac/256` cycles, and any single interval
is `period` or `period + 1` cycles. `period == 0` disables the timer.

**`@` instructions.** An instruction with the `S` bit set issues only in a cycle where a tick is available: either `tick`
now, or `pend` (a tick that happened earlier and was not consumed). Issuing consumes one tick. If the instruction
issues from `pend` rather than from `tick`, the program was late by at least one cycle, and the sticky `late` flag is
set. An instruction that arrives *early* waits for the tick, which is how firmware paces itself.

**`SYNC`.** `sync n` restarts the grid so that the next tick is `n` cycles after the `SYNC` issues. Firmware uses it
after waiting for an external event (a start bit, a falling SCL edge) so that the grid is aligned to the wire.
`sync 1/4`, `1/2`, `3/4`, `1/1` give a phase as a fraction of the current period.

**Why a flag and not a stall.** The alternative is to make a late `@` instruction an error that halts the lane. The flag
was chosen because a protocol emulator is often asked to be late in a controlled way (a slow host, a FIFO underrun)
and the host can then decide what to do. The cost is that the program must check the flag; the benefit of the design is
that `LATE == 0` is a single bit that summarises the whole run.

**Why the assembler checks it as well.** Dynamic detection tells you after the fact. The assembler's timing checker
(`sw/metronome/timing.py`, [ASM.md](ASM.md)) computes, for every `@` instruction, the worst-case number of cycles of
other instructions between it and the previous anchor (a `sync`, or another `@`), and compares that with the budget (the
`.period` the firmware declares, or the `sync` phase). Costs are 1 cycle per instruction, 2 for `LD`/`ST`, `max(n,1)`
for `DLY`. Negative slack is an error. This works only because instruction time is predictable, which is the reason for
the next rule.

**Every instruction takes one cycle.** `lane.sv` (with its submodules) executes from the memory output directly. In the cycle an instruction
issues, the address of the next instruction (`pc + 1` or the branch target) is already presented to the memory, so the
next word is available in the following cycle. A taken branch therefore costs nothing. The exceptions are the ones in
[ISA.md](ISA.md) section 1: `LD`/`ST` use the memory port for their data access and take a second cycle (`MEM2`), `DLY` waits by
definition, and an instruction that depends on a FIFO or shifter state stalls until that state allows it. Starting a
lane costs one `FETCH` cycle.

This costs something: there is no instruction register pipeline to hide memory latency, so the memory read path and the
decode share one clock period. At 60 MHz (16.6 ns) the post-layout static timing closes in all three corners
(section 8). The critical paths are SRAM data out, decode and issue, SRAM address in.

**Lane clock recovery (`MODE.TRACK`).** When set, a change of `in0` reloads the timer with `max(period/2, 1) - 1`, so the next
tick falls half a period after every edge. For a receiver that samples in the middle of the bit this makes the sample
point follow the sender's clock. Cases where an edge arrives close to a scheduled tick are covered by the rule
that the reload wins over the tick (ISA 3.1, case 2 before case 3). Because an edge can shorten an interval, firmware states its own smaller `.period` to the
timing checker when TRACK is on (the UART receiver uses three quarters).

## 4. Bit-level hardware

These exist because doing them in software costs cycles that the timing model cannot spare.

- **Shifting with side effects.** `OUT` takes 1, 2 or 4 bits from `osr` (LSB or MSB first, `MODE.MSB`) and puts them on a slot,
  optionally inverted, NRZI coded (`b ? hold : toggle`) or NRZ-M coded, optionally on a differential pair (`pair`), and in
  the same cycle sets, clears or toggles the clock slot (`side`). `IN` is the mirror image, with NRZI/NRZ-M decode. A 4-bit
  `OUT`/`IN` is the quad-SPI case.
- **Stuffing.** `stuff` (width code 3) sends the inverse of the last bit without touching `osr`. The `drop` form of `IN`
  samples a bit and updates `bit`, `lvl`, `run` and `crc` without shifting it in (the stuffed bit in USB and CAN).
  The run counter counts ones, or equal bits with `MODE.SAME`, and saturates at 7; condition `stf` compares it with the 3-bit
  `RUNN` field of `MODE`, so a stuff length of 5 or 6 is a firmware constant, not hardware.
- **CRC.** One step per `OUT`/`IN` with the `crc` option: `fb = crc[0] ^ b; crc = (crc >> 1) ^ (fb ? poly : 0)`. The
  register is always the reflected form; MSB-first protocols load the bit-reversed polynomial and read the result
  bit-reversed (`rev`). Any width up to 32 bits works, so one unit serves CRC-5, CRC-15, CRC-16 and the Ethernet CRC-32.
- **Automatic pull and push.** With `MODE.APULL`, when `osr` is empty the lane pops the TX FIFO itself in the same cycle;
  with `APUSH`, a completed byte on `IN` is pushed to the RX FIFO. A byte with its tag set stops automatic pulling,
  which is how firmware sees frame ends. This is the mechanism that lets a lane keep a bit rate of 6 cycles per bit
  without spending an instruction on FIFO traffic.

## 5. Lane-to-lane links

At 10 Mbit/s (6 cycles per bit at 60 MHz) the receiver lane has no spare cycles to store a frame. `SRC` makes a lane's TX
FIFO take its data from another lane's push port instead of the host. The receiving lane (`fw/eth_rx.asm`) decodes
and pushes bytes; a second lane (`fw/eth_rx_buf.asm`) stores them in its own memory and hands the frame to the host
at SPI speed. A lane that is used as a source pushes to all lanes that selected it and no longer fills its own RX
FIFO; its `rxfull` is true when any destination is full, so back-pressure works. This is the only way two lanes
cooperate on a single protocol; it is cheap (a 3-bit `SRC` field per lane) and it keeps lanes identical.

## 6. Instruction set

16-bit fixed-width instructions, 4-bit opcode, with `[11]` as the `@` bit for all opcodes except `BR` (which uses it as an
offset bit) and `DLY`. The full table is in ISA.md section 5. Choices worth explaining:

- **`BR` and `DLY` cannot be `@`.** `BR` needs the extra offset bit (+-64 words), and a branch that waits for a tick would
  break the one-cycle rule. A `DLY.T n` is `n` consecutive `@nop` instead.
- **Conditions are on pin state and FIFO state** (`p0..p3`, `edge`, `txne`, `rxnf`, `oe`, `stf`, `evt`, `bit`, `tag`), so
  protocol loops need no ALU work to decide what to do next.
- **`WAIT.T`** is a wait with a tick timeout; on timeout it sets `Z` and consumes the tick without setting `LATE`. This is
  the idiom for "wait for an edge, but give up after one bit time" and is why timeouts are excluded from the LATE claim.
- **Only unsigned 16-bit arithmetic**, flags `Z` and `C`, no multiply or divide. Protocol firmware needs counters and
  timer reloads; the assembler does constant arithmetic at assembly time (`.equ`, expressions), which is where baud
  rate divisors are computed.
- **Memory is shared program and data**, so firmware can keep tables and buffers (the I2C target keeps a 256-byte EEPROM
  image in words 256..511) and the host can load and read back the same memory over SPI.

## 7. Host interface

All state a host needs is behind an 8-bit register map (ISA.md section 7). The decisions:

- **The host is not on the critical path.** After start, lanes run without the host; the host reads FIFOs and flags.
- **Read side effects commit late.** A FIFO read pops the entry only when the host starts clocking the byte, so ending a
  burst never loses data (`host_spi.sv` header). The `spi_prove` task checks this (see VERIFICATION.md).
- **Faults are sticky and per lane.** `FAULT` holds `LATE` (4 bits) and "host wrote to a full TX FIFO" (4 bits).
- **SPI is oversampled in the system clock domain**, limiting SCK to clk/8, in exchange for a single clock domain and no
  clock-crossing logic.

## 8. Implementation numbers

**Pre-layout synthesis** (`scripts/synth.sh`: yosys + ABC on the IHP SG13CMOS5L library; recorded in
`scripts/synth_baseline.json`, guarded by the CI job `synth_gate`):

- Slow corner (1.08 V, 125 C), ABC target 9000 ps: ABC reports a logic delay of 7150.5 ps. No wire load, no SRAM timing: not an
  STA result.
- Standard-cell area 286780 um2 without the SRAM macros, 116740 um2 of it sequential (2383 flip-flops), 19548 cells. (Splitting
  `lane.sv` into four modules left the flip-flops unchanged; ABC mapped the flattened result 0.4 % smaller in area, 0.7 % in cells
  and 4.6 % in delay than before: 287920 um2, 19683 cells, 7497.7 ps. Part of that is `lane_bitio` taking `sh_extra` from `lane`
  instead of decoding it again.)

**Post-layout** (Tiny Tapeout flow, LibreLane 3.1.0rc1, `gds` run 50638079578 of PR #17 (`pd-review-fixes`); its `GDS_logs` artifact
holds `runs/wokwi/final/metrics.json`). Jobs `gds`, `precheck` (full KLayout DRC), `gl_test` and `pd_gate` pass.
Worst-case figures per corner, with the figures of the previous signoff run (50563759669 on `main`) beside them:

| | Slow (1.08 V, 125 C) | Typical (1.20 V, 25 C) | Fast (1.32 V, -40 C) |
|---|---|---|---|
| Worst setup slack at 16.6 ns | +2.449 ns (was +1.896) | +7.797 ns (was +7.475) | +10.814 ns (was +10.729) |
| Worst hold slack | +0.723 ns (was +0.605) | +0.341 ns (was +0.286) | +0.129 ns (was +0.100) |
| Max-slew violations | 0 (was 231) | 0 (was 82) | 0 (was 36) |
| Max-cap violations | 0 (was 12) | 0 (was 13) | 0 (was 17) |
| Max-fanout violations (limit 8) | 0 (was 21) | 0 (was 21) | 0 (was 21) |

| Other checks | Result |
|---|---|
| Power-grid connectivity (PSM, after `ExtendPowerStripes`) | 0 violations on VPWR and VGND. The 12430 that `design__power_grid_violation__count` showed before come from checking before the SRAM stripes exist ([FLOORPLAN.md](FLOORPLAN.md#power-grid-checks)) |
| IR drop, typical corner, 14.3 mW | **A bound, not a measurement:** the tile DEF has no power-pin geometry, so where the shuttle's top level feeds the stripes is unknown ([FLOORPLAN.md](FLOORPLAN.md#power-grid-checks)). With an ideal source at **one end** of every full-height Metal4 stripe (the gated, pessimistic set; 74 VPWR and 73 VGND stripes): VPWR worst 2.79 mV (0.23 % of 1.2 V), average 1.72 mV; VGND worst 2.80 mV (0.23 %), average 1.76 mV. With sources at **both ends** (the best case this grid can show, which is not conservative): VPWR 0.72 mV, VGND 0.80 mV. Before: 0.01 % with no source locations and a 0 V "supply" on VGND, which meant nothing |
| LVS | clean (0 device, net, pin or property differences) |
| Magic illegal overlaps | 0 (the check is on again) |
| Route DRC errors, antenna violations | 0, 0 |
| DRC | `precheck` runs the full KLayout deck on the whole chip and passes. Magic DRC stays off: on a local run of the first configuration it reported 260553 errors, every one inside an SRAM macro footprint, from the PDK's macro GDS read through Magic's rules. `scripts/magic_drc_summary.py` computes the per-rule counts and the containment from the Magic report, the final DEF and the macro LEF; its output is committed as [magic_drc_summary.txt](magic_drc_summary.txt) (the Magic report itself, 10 MB, is not; the macro placement is fixed, so it is the same for every run). The precheck's own report for run 50638079578 (`precheck_reports/results.md` in the run's artifacts) has no Magic DRC row and a passing "KLayout SG13CMOS5L DRC" row, run on the submitted GDS, which is the merged chip layout with the macros (in `TinyTapeout/tt-support-tools`, `precheck/precheck.py` selects the Magic DRC check for sky130A only; the action is pinned by branch `ttihp27a` of tt-gds-action, tt-support-tools itself has no such ref, so read that file at the revision the action installs, not at `main`) |

- **Max fanout and antenna diodes.** An earlier version of this fix left one fanout violation per corner (`place4062`, 9 loads
  against the limit of 8), explained at the time as a resizer/STA counting difference. That was wrong. The net has 8 real logic
  loads plus `ANTENNA_90`, an `sg13cmos5l_antennanp` diode; STA counts the diode's pin as a load, and `repair_design`
  does not split a net that has 8 logic loads. Antenna diodes enter in two places: `RepairAntennas` (79 diodes, named from
  `ANTENNA_0` up) and the detailed router's own antenna repair, which adds more while routing (`GRT-0015`: 49, 2 and 1 diodes in its
  three iterations; `ANTENNA_90` is one of them). Jumpers only (`GRT_ANTENNA_REPAIR_JUMPER_ONLY` and `DRT_ANTENNA_REPAIR_JUMPER_ONLY`)
  leaves 40 antenna net violations after detailed routing (measured locally), so the diodes stay. The fix is the repair,
  not the limit: `Project.RepairDesignPostAntenna` is `RepairDesignPostGRT` after the antenna repair and the post-route timing
  repair, repairing to `MAX_FANOUT_CONSTRAINT` less `ANTENNA_DIODE_FANOUT_RESERVE` (8 less 1), while the SDC, STA and the CI gate
  keep 8. The cost is buffers on the nets that have exactly 8 loads (about 1440 of them, 10900 um2, and about 1 ns of slow-corner
  setup slack). `scripts/check_pd_metrics.py` allows no fanout violation (`FANOUT_MAX_NETS = 0`).
- **A targeted variant was tried and rejected.** Buffering only the nets that carry a diode would avoid the cost above. OpenROAD
  here has `insert_buffer -load_pins`, but not a per-net fanout limit (`set_max_fanout` takes ports or the design only: pins,
  instances and nets are refused, STA-0100), and the targeted fix is empty in practice: a script that, after `repair_design`, buffers every
  net with a diode and more than 8 loads in total found no net (0 nets, on the same state in which the first signoff run had
  `place4062`), because the violating diodes do not exist yet at that point. The router adds them (see above), after every repair
  step, on nets that cannot be known before routing. Only a margin on the logic loads, which is what the reserve is, covers them; the
  alternative is to repair after detailed routing and route again.
- **Antenna repair rounds.** Detailed routing runs the antenna repair as a loop: check, insert diodes, re-route, until the check is
  clean or `DRT_ANTENNA_REPAIR_ITERS` rounds have run (LibreLane's default is 3; `src/config.json` sets 8). Rounds run only while
  violations remain, so a design that converges early is unaffected. The first run of the split `lane.sv` went 43 -> 3 -> 1 violating
  nets and stopped at the default with one net left (`antenna__violating__nets` 1, Metal2 cumulative area ratio 243.7 against 200
  on a flop D pin); main's run had converged after one round (43 -> 0). With 8 rounds the split went 43 -> 3 -> 1 -> 1 -> 0
  violating nets: four rounds of repair, then a clean final check.
- **Ordering risk.** The reserve buffers are placed before detailed routing, and the detailed router (and, before it, `RepairAntennas`) may
  add diodes and wire afterwards. Nothing re-repairs after that. The guards are the checks on the final layout, all gated by `pd_gate`:
  the post-route STA fanout, slew and cap counts per corner, `antenna__violating__nets`, `antenna__violating__pins` and
  `route__antenna_violation__count` (all 0), and the setup and hold floors.
- Die 1724.16 x 710.64 um = 1.225 mm2 (core 1.208 mm2), utilisation 56.3 % (fill not counted). The 8 SRAM macros are
  225017 um2 (0.225 mm2, 18 % of the die). Standard cells without fill are 455498 um2 (clock buffers, timing-repair buffers
  and antenna cells included), sequential cells 2383 (116740 um2). Timing-repair buffers: 9658 (122537 um2), up from 5152
  (62620 um2): that is the cost of repairing slew and capacitance on long nets (see below).
- Total power in the metrics: 14.3 mW (`power__total`); the flow's activity assumptions are its defaults, so treat it as
  indicative only.

**Why the slew and capacitance violations were there, and what fixed them.** `design__violations` was 0 on the first signoff
run, but the flow's checks for max slew and max cap look at no corner by default (they only warn), and the final STA listed
231 slow-corner slew violations. The worst were on SRAM inputs (`A_DIN`, `A_ADDR`, `A_REN`: 1.64 ns against a 0.595 ns
limit), each net a minimum-size gate (`a21oi_1`) driving two macros 270 um apart. The cause is the resizer's wire model, not
the placement or the RTL. The PDK gives LibreLane no `LAYERS_RC`, so the resizer's per-layer tables (`DumpRCValues`, "Rt. Layer RC
Values" and "Via R Values") were all zero: for `repair_design`'s buffering decisions wires and vias had no resistance at all
(its own debug output: `wire_res=0`). The tech LEF does carry values, which the parasitics estimate uses (0.39 ohm/um and
0.097 fF/um on average), but its capacitance is about 40 % below the extracted one (0.16 fF/um on average, fit below). With
no resistance and that much too little capacitance, `repair_design` computed a load slew of 0.03 ns for a net that STA
put at 0.8 ns, and inserted nothing. The same blindness is the likely reason placement and global-route timing were about 3 ns
optimistic against the final extraction (the closure paragraph below). The fix is in `src/config.json` only:

- `LAYERS_RC` and `VIAS_R`. Capacitance: Metal2 / 3 / 4 = 0.153 / 0.177 / 0.120 fF/um, a least-squares fit of the extracted SPEF
  (OpenRCX) of the first signoff run against the routed length per layer, 11617 nets, r2 0.985; reproduce with
  `scripts/fit_layer_rc.py` (`openroad -python ... lengths <odb> <csv>`, then `python3 ... fit <spef> <csv>`; the fit also gives
  0.092 fF per via). Resistance: the LEF's own `RPERSQ` / width, which the fit confirms (0.515 ohm/um on Metal2-4, r2 1.000; Metal1
  0.135 / 0.16 = 0.844 ohm/um); vias: the LEF's cut resistances (20 ohm; the fit gives 20.0 ohm per via). Metal1 is not fitted:
  signals are routed on Metal2-4 only (`RT_MIN_LAYER` Metal2, the fit sees 0 um of Metal1), so there is no Metal1 wire to
  fit; its capacitance entry is set equal to Metal2's and no routed wire uses it. The tables apply to all three corners, as the
  flow's RCX does.
- Repair margins: slew and cap repaired to 40 % of the limit after placement (`DESIGN_REPAIR_MAX_SLEW_PCT`/`CAP_PCT` 60)
  and to 30 % after global routing (`GRT_DESIGN_REPAIR_*` 70, `RUN_POST_GRT_DESIGN_REPAIR` on). The margin covers the slow
  corner (the resizer works on the placement/GRT parasitics) and the gap to the final extraction.
- A second design repair, `Project.RepairDesignPostAntenna`, after `ResizerTimingPostGRT` (`meta.substituting_steps`): the timing
  repair's buffering and buffer removal had left a few nets over the limits that the first repair had already fixed, and it
  is the pass that reserves a load for antenna diodes.
- `MAX_FANOUT_CONSTRAINT` 8, the library's limit (the PDK sets 10), and the antenna-diode reserve described above.
- `MAX_SLEW_VIOLATION_CORNERS` and `MAX_CAP_VIOLATION_CORNERS` set to every corner (the flow's default is none, so its
  `Checker.MaxSlewViolations` / `MaxCapViolations` only counted nothing), and `SETUP_VIOLATION_CORNERS` set to every corner
  explicitly (the PDK's default is already all), so the flow's own checkers fail on a violation in any corner.
- The CI job `pd_gate` (`scripts/check_pd_metrics.py` on `metrics.json`, self-tested by `lef_trim_guard`) fails on any max-slew
  or max-cap or max-fanout violation, on setup or hold violations, on slack below floors (setup
  +0.5 ns, hold +0.05 ns in every corner; the run has +2.4 and +0.13 at its tightest), on power-grid, route DRC,
  antenna, LVS and overlap errors, and on IR drop above 5 % of the supply the IR report used, on VPWR and on VGND, using the
  pessimistic source set. A missing metric fails the gate. Its `--selftest` (in `lef_trim_guard`) shows that each class of failure is caught.

Hold margins were raised from 0.10 / 0.05 to 0.20 / 0.15 ns (`PL_` / `GRT_RESIZER_HOLD_SLACK_MARGIN`). The final fast-corner
hold slack is +0.14 ns, not the margin: the resizer repairs against its estimate, and the extraction takes some of it back.

**IR drop sources.** `OpenROAD.IRDropReport` is replaced by `Project.IRDropReport` (same analysis, but it records VPWR and VGND; the stock step keeps only the first net) on the pessimistic source files `src/vsrc_VPWR.loc` / `src/vsrc_VGND.loc`, followed by `Project.IRDropReportBestCase` on `src/vsrc_bestcase_*.loc`. A grid fed at both ends of every stripe is the best case the geometry allows, so it is reported but not gated; feeding each stripe at one end (the bottom, which is the worse of the two ends here: top-only gave 2.05 / 2.09 mV) is the pessimistic bound that is gated. The real tile is fed through the shuttle's top-level grid, which this repository does not have, so neither number is a measurement. `scripts/gen_vsrc.tcl` regenerates all four files from an ODB; the supply in them (1.2 V) is the typical-corner supply, and the gate takes the supply for the percentage from the IR report (`ir__supply__net:VPWR`).

**How timing was closed.** The worst setup paths run from the SRAM `A_DOUT` through decode and issue to the SRAM `A_ADDR`; the
SRAM clock-to-output delay alone is 5.3 ns in the slow corner. Before the wire-RC fix, placement and global-route parasitics were
about 3 ns more optimistic than the final extraction, so the resizer saw no setup violation, and hold repair then added delay
to the same paths (PR #7 gives the numbers: -2.55 ns slack after routing with the default settings). PR #7 closed it with
`PL_RESIZER_SETUP_SLACK_MARGIN` and `GRT_RESIZER_SETUP_SLACK_MARGIN` of 4.0, `RUN_POST_GRT_RESIZER_TIMING` and
`PL_TIMING_DRIVEN` on, which are still set. With the wire model corrected, the estimate and the extraction agree much better;
the margins were not reduced, and the slow-corner setup slack rose from +1.9 to +3.4 ns. A design change that lengthens the
SRAM-to-SRAM path will show up first as slow-corner setup slack, and `pd_gate` fails below +0.5 ns.

Before that change an interim run used a 20 ns clock (PR #3) so that the power-grid fix could be checked in isolation.

## 9. Alternatives and what was given up

| Alternative | Reason not taken |
|---|---|
| Stall on a late `@` instead of a flag | A halted lane cannot be asked to continue degraded; the flag keeps the choice with firmware and host. |
| A shared instruction memory for all lanes | Saves area, but couples the lanes' timing. Four private 512-word memories keep each lane's timing independent of the others. The cost is eight SRAM macros, about 18 % of the die. |
| A deeper pipeline for a higher clock | Breaks the one-cycle taken branch, which the static timing check depends on. |
| Fixed CRC polynomials | The CRC unit takes any reflected polynomial up to 32 bits, so USB, CAN and Ethernet firmware use the same hardware. |
| Larger FIFOs | Not evaluated. 8 entries of 9 bits per FIFO, eight FIFOs, were chosen as a default. |
| Signed arithmetic, multiply, shifts by n | Not needed by the protocols attempted; every extra ALU function costs area on the critical path. |

Known weak points of the design, as built:

- `LATE` says that a deadline was missed, not which one.
- With `TRACK` on, the guarantee in the formal proof does not apply, and the static check needs a hand-chosen `.period`.
- Lanes have no interrupts and no hardware call stack (one link register). Firmware that needs nesting must save `lr`.
- The program memory is not protected: a lane's own `ST` can overwrite its program (the formal proofs treat memory as
  arbitrary, so they hold for self-modifying code too).
- Only one source feeds a TX FIFO at a time (host or one lane).
- The `uo_out` pins are always push-pull (the enable bit forces them low); only `uio` pins have output enable and open drain.

## 10. How the pieces were built

See [VERIFICATION.md](VERIFICATION.md#how-ai-tools-were-used) for the process and its limits. In short, the ISA
document was written first, and the RTL, the golden model, the assembler, the tests, the firmware and the formal
properties were each written against it.

## Authors' contribution to the design decisions (TO BE WRITTEN BY THE AUTHORS)

*Placeholder.* Arnav Chaturvedi and Surya Vasudev: state here, in your own words, which of the decisions in this document
you made or changed, and which you reviewed and agreed with.
