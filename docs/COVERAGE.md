# Coverage of the RTL

All numbers come from `scripts/coverage.py` (one command, about 4 minutes on an 18-core machine in the
`metronome-dev` container; it prints the same tables). Run it as `py scripts/coverage.py` after `. scripts/env.sh`.
CI runs it in `.github/workflows/coverage.yaml` (the coverage values are informational and uploaded as an artifact; the
job fails if any lockstep seed or cocotb test fails).
The figures below are from one run of `scripts/coverage.py` with the CI parameters (64 seeds x 8000 cycles, plus the whole
cocotb protocol suite: 101 tests in 12 modules on both simulators, all passing and every lockstep seed matching the model) on
the branch that split `lane.sv` into four modules (`lane-split`, base commit c0dba26 of `main`). They are a snapshot of
that commit's suite, not a gate: re-run the script to refresh them whenever the tests or the RTL change.

## Method

Two stimulus sources are measured separately and together ("union"):

* **lockstep**: `test/lockstep/tb_lockstep.sv` with the seeds of `scripts/lockstep.py`. Random programs, pins and host
  traffic. Host strobes are *forced* inside the core, so the SPI block and the SPI-visible read path are not exercised.
* **cocotb**: every `test/test_*.py` (host, SPI, I2C, UART, CAN, USB, Ethernet, bridge, debug, misc).

Each source is simulated twice from the same RTL, because one simulator did not do both jobs:

* **Code coverage: Verilator** (`--coverage-line --coverage-toggle`; cocotb runs on Verilator through its runner).
  Only `src/*.sv` is counted (not the testbenches nor the SRAM model). A *line point* is a basic block or an
  if/else/case arm, so this number already includes branch coverage. A *toggle point* is one bit changing in one
  direction (0->1 or 1->0). Figures are sums over all instances of a module (4 lanes, 4 FIFO pairs, ...); points are merged
  across the two testbenches by hierarchy, so "union" is a true union. Expression and FSM coverage were not measured.
* **Functional coverage: Icarus** plus `test/coverage/fcov.sv`, an extra root module that only reads the design
  (hierarchical references, no changes to `src/` or the testbenches). It samples every cycle: each *issued* instruction on each
  lane (not stalled ones), stalls and their causes, host register reads (at the load strobe) and writes, FIFO/SRC/pin/IRQ
  conditions. The list of bins counted as "possible" is `catalogue()` in `scripts/coverage.py`; it follows `docs/ISA.md`.

Bins are not "hit with a checked result". They only say the stimulus reached that case. In the coverage run every
lockstep seed is also replayed on the golden model and compared on every cycle and at the end (the same check as
`scripts/lockstep.py`), and every cocotb test must pass on both simulators; the script exits non-zero otherwise. What the
bins count is the stimulus, though: cocotb tests check only what their authors asserted.

## Code coverage (union of both sources)

| Module | Line points | Toggle points |
|---|---|---|
| host_spi | 16/16 (100%) | 144/146 (98.6%) |
| lane (4 instances) | 116/116 (100%) | 1261/1268 (99.4%) |
| lane_alu (4 instances) | 16/16 (100%) | 202/202 (100%) |
| lane_bitio (4 instances) | 49/49 (100%) | 452/454 (99.6%) |
| lane_timer (4 instances) | 18/18 (100%) | 386/406 (95.1%) |
| lane_mem | 3/3 | 154/154 |
| metronome_core | 64/64 (100%) | 2351/2518 (93.4%) |
| sync_fifo (8 instances) | 13/13 | 216/216 |
| tt_um_metronome | 1/1 | 87/90 (96.7%) |
| **Total** | **296/296 (100%)** | **5253/5454 (96.3%)** |

Per source: lockstep alone 281/296 line (94.9%), 4597/5454 toggle (84.3%); cocotb alone 294/296 line (99.3%),
4800/5454 toggle (88.0%). Lockstep misses 15 line points, all in the SPI block and the host-register decode that it bypasses;
cocotb misses 2 in `lane` (see below).
The lane split changed the toggle totals, not the tested behaviour: a signal that crosses a module boundary is a toggle point in
both modules, so the denominator grew from 4802 to 5454. The line points (296) and the functional bins (432 of 437, the same five
unhit) are unchanged. Neither source alone covers everything.

100% line coverage is a statement about reachability of code, not about correctness. It says nothing about
combinations of conditions (expression coverage was not measured) or about values.

## Functional coverage

432 of 437 bins hit (98.9%) in the union; lockstep alone 355 (81.2%), cocotb alone 311 (71.2%).

| Group | Bins | lockstep | cocotb | union |
|---|---|---|---|---|
| opcodes (op x S bit) | 30 | 30 | 20 | 30 |
| OUT code x width (NRZ, NRZ-inv, NRZI, NRZ-M x 1/2/4 bit/stuff) | 16 | 16 | 7 | 16 |
| OUT side / pair / crc / run / slot | 11 | 11 | 8 | 11 |
| IN code x width (incl. drop) | 16 | 16 | 5 | 16 |
| IN side / crc / run / slot | 10 | 10 | 6 | 10 |
| SETP / SETE | 2 | 2 | 2 | 2 |
| WAIT conditions x invert | 32 | 32 | 8 | 32 |
| WAIT.T outcome (true / timeout) | 2 | 2 | 2 | 2 |
| BR conditions x invert | 32 | 32 | 23 | 32 |
| branch outcomes (BR, DJNZ taken / not) | 4 | 4 | 4 | 4 |
| JMP / CALL / RET / JR | 4 | 4 | 4 | 4 |
| ALU functions (incl. 2 reserved encodings) | 16 | 16 | 14 | 16 |
| LD/ST x memory bank | 4 | 4 | 4 | 4 |
| MFS/MTS special registers | 32 | 32 | 19 | 32 |
| misc sub-opcodes | 8 | 8 | 8 | 8 |
| CTL argument bits | 8 | 7 | 5 | 8 |
| SYNC / DLY variants | 6 | 6 | 4 | 6 |
| MODE bits seen set | 8 | 8 | 8 | 8 |
| stall causes | 9 | 9 | 6 | 9 |
| timer / lane conditions (TRACK re-centre, fractional carry, LATE set, auto pull/push, halt, ...) | 13 | 11 | 12 | 13 |
| host register writes | 46 | 31 | 45 | 46 |
| host register reads | 56 | 4 | 50 | 51 |
| SRC links (lane<-lane, lane<-host, linked push delivered) | 24 | 24 | 12 | 24 |
| input source selections written (INSEL 0-15) | 16 | 16 | 14 | 16 |
| pin configuration (open drain, invert, constant, enable) | 7 | 0 | 7 | 7 |
| events / IRQ / FIFO full / TX overflow fault / empty read | 25 | 20 | 14 | 25 |

Key conditions: LATE set, TX overflow fault (all 4 lanes), TX and RX FIFO full (all 4 lanes), host read of an empty RX
FIFO, S-bit waiting for a tick, LRST of a running lane, IRQ pin by both causes: all hit.

Bins that count more than they mean: the ALU reserved functions 14 and 15, MFS/MTS registers 14 and 15, wide OUT/IN with
codings NRZI/NRZ-M (the spec treats them as plain), and self-links (lane k fed by lane k) are included in the totals
because the encodings exist. The percentages would be slightly different if they were excluded; they are all hit.

## Uncovered items

Functional (the complete list of never-hit bins):

* Host reads of `PC` for lanes 0, 1 and 3 (0x13, 0x17, 0x1F) and of `DATAT` for lanes 2 and 3 (0x19, 0x1D).
  The cocotb suite reads `PC` and `DATAT` only for some lanes; lockstep never reads through SPI at all.

Code, line points: none are uncovered in the union. cocotb alone misses 2 lane points, lockstep alone 15 points of
`host_spi` / `metronome_core` (the forced host path). Lanes are cross-checked against the model, but the SPI shifter is
only exercised by hand-written cocotb tests, which is the weaker of the two checks.

Toggle points never hit in the union (201 of 5454), from `build/coverage/uncovered.txt`:

* `metronome_core`: bits of the output-pin config registers and the slot/value muxes that never change
  (`uio_cfg`, `uo_cfg`, `slot_v`, `slot_oe`: about 12 points per signal group). Not every pin config byte value is
  written; some pin/lane/slot combinations are never routed. `in_src` and one `uo` pin bit also never toggle.
* `lane_timer` (and `period` in `lane`): a few bits of `period`, `half_m1`, `phase`, `phase_m1`, `phase_x4` (probably the upper bits of the 16-bit period: the
  report names the signal, not the bit position, so check `build/coverage/annotated/` before relying on this), two `lane_id` bits (the
  id is a constant per instance, so a point per direction is unreachable by design) and one `sh_n` bit (`lane_bitio`).
* `tt_um_metronome`: `ena` never goes low and one `uo_out` bit never toggles. `ena` low is an unreachable point
  for this design.
* `host_spi`: one bit of `addr` in one direction.

Several of these are constants by construction (`lane_id`, `ena`, `in_src` constants) and are unreachable points, so the
real toggle number is somewhat higher than 95.9%. Nothing was excluded, to keep the number honest.

## Not measured

* Expression, condition (MC/DC) and FSM coverage. Verilator can report some; they were left out because the
  point counts are inflated by wide vector expressions and the result would be harder to read.
* Coverage on the gate-level netlist, and of the formal proofs (those prove properties, they are not counted here).
* Coverage of cross products. The bins are mostly one-dimensional (e.g. OUT code x width is crossed, but OUT code x side
  x pair is not). A program using all 4 x 4 x 4 x 2 combinations was not demanded.
* Per-lane differences: lane instances are merged. A bin hit on lane 0 only counts as hit.
  (FIFO-full, overflow and link bins are per lane because they are the ones where lanes differ in the RTL.)
* Whether the bits that toggle are observed by any check. Mutation testing (`scripts/mutate.py`) is the tool for that.

## Lint

`scripts/lint.sh` runs `verilator --lint-only -Wall` (under 1 s). Real findings: none. Four warnings are waived in
`scripts/lint_waivers.vlt`, each with a comment: `DECLFILENAME` for the SRAM black-box file, and three
`UNUSEDSIGNAL` for bits that are deliberately not used (`sel_pc[8]`, bit 6 of the `uo` pin config byte which is only
defined for `uio`, and the two fraction bits of `phase_x4`, now in `lane_timer.sv`).
