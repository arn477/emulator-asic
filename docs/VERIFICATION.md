# Verification write-up

This document says what was checked, how, and what was not. Numbers come from files in this repository or from commands
run while writing it; results that were still being collected carry a `RESULT` marker in double braces.

## How AI tools were used

- The design and its integration were done by Claude (Claude Code): the specification [ISA.md](ISA.md), the RTL in `src/`,
  the integration of the parts, and the debugging.
- Claude Sonnet subagents, run in parallel, wrote the firmware (`fw/`), the golden model and assembler (`sw/metronome/`),
  the cocotb tests and device models (`test/`), the formal properties (`formal/`) and the scripts. - **Independent authorship is the main separation mechanism.** The golden model's header says it was "written only from
  docs/ISA.md (no RTL consulted)". The formal properties say they were "written against docs/ISA.md" with their own
  decode, "independent of the RTL's own decode". The device models in `test/models/` were required (`test/README.md`)
  not to import anything from `sw/` or read the ISA. I could not verify these statements independently; they are what
  the files and the task descriptions say.
- **The weak point of that separation:** all of the authors are instances of the same AI model family, working from the
  same specification, so a misreading of the specification that the model makes consistently would appear in the RTL,
  the model and the properties alike. Where the specification was ambiguous, the model marks it with `# AMBIGUITY`
  (2 occurrences in `sw/metronome/model.py`; the second is a decision about a lane linked to another lane ignoring host
  pushes). ISA.md was the reference: if a check failed it was a disagreement to be resolved against the document, but
  the document itself has not been reviewed by anyone against a real device or an outside specification.
- **No human review of the RTL, the proofs or the tests is claimed here.**

TODO (repository owner): describe your own part in the project and in the review of this work, in your own words. Do not
leave this section as written if it is not true.

## What is verified, and how

| Layer | Method | What it covers |
|---|---|---|
| Specification | `docs/ISA.md` | Normative. Everything else is measured against it. |
| Assembler and model | `py -m pytest -q sw/tests` | 42 assembler tests and 99 golden-model tests with hand-derived values. Run while writing this: 42 passed, 99 passed. |
| RTL against model | Random lockstep, `scripts/lockstep.py` | Whole-state comparison of 4 lanes every cycle |
| The lockstep check itself | Mutation test, `scripts/mutate.py` | 39 planted RTL bugs, each must be detected |
| Lane, FIFO, host SPI | Formal, SymbiYosys, `scripts/formal.sh` | 12 tasks, most unbounded |
| The proofs themselves | `formal/teeth.py` | 27 planted bugs, each must make its task fail |
| Whole chip, protocols | cocotb tests against independent bus models | See the table below |
| Gate level | `test/run.py --gl` | 11 tests on the synthesized netlist |

### 1. Golden model

`sw/metronome/model.py` (720 lines) is a cycle-accurate Python model of a cluster of four lanes, with FIFOs and links,
written from ISA.md only. It is the reference that the RTL is compared against, and also what `scripts/lockstep.py`
replays traces on. Its own tests (`sw/tests/test_model.py`, 99 tests) check the model against values derived by hand from
the specification, so that the model is not merely compared with the RTL.

### 2. Random lockstep

`test/lockstep/tb_lockstep.sv` runs random programs on all four lanes of `tt_um_metronome`, with random pin inputs and
random host traffic, and writes one trace line per clock: the inputs of that cycle and the whole state of every lane
(state, `pc`, `r0`-`r7`, flags, `lr`, shifters and counters, CRC and polynomial, output slots and enables, the timer
registers, mode, `dact`/`dcnt`, sticky flags, `now`, and the level and head of both FIFOs). `scripts/lockstep.py` replays the
trace on `Cluster` and compares everything before every clock edge. Programs come from `sw/metronome/randprog.py`, which
has five profiles (mixed, shift, timer, control, data) with different instruction weights. Per seed the testbench
also sets random `SRC` links (the `links` variable in the testbench).

Limits of this check, from the testbench source:

- Host register strobes (`h_wr`, `h_addr`, ...) are `force`d at the output of the SPI block, so they can hit any cycle but
  the SPI shifter is not exercised. The SPI block is covered by `test_host.py` and by its formal task.
- It compares lane state and FIFO state. The pin crossbar (outputs, `UIOCFG`/`UOCFG`) is not part of the compared state;
  it is covered by `test_host.py` (`test_pin_routing_outputs`, `test_pin_routing_inputs`).
- The result is only as good as the programs reach the interesting states. The script reports the number of distinct
  instruction variants issued, and the mutation test below measures what the programs can detect.

Result: 64 seeds, 512776 cycles x 4 lanes compared, 99 instruction variants issued, 0 failed. An earlier run of 150 seeds
(1201842 cycles x 4 lanes) also had 0 failures. Default parameters are 16 seeds of 8000 cycles.

The check also compares the full contents of all four memories at the end of every seed, and the host deliberately resets
lanes in the cycle in which they store, push or signal.

**It found a real RTL flaw.** If the host reset a lane in the same cycle in which that lane issued `CTL evt`, the event
still reached the other lane. Stores and pushes to a linked lane had the same gap. ISA.md did not say what should happen. The
RTL now blocks all three (`metronome_core.sv`), ISA.md states the rule (register `LRST`), and three mutants check it.

### 3. Mutation test of the lockstep check

`scripts/mutate.py` copies `src/` for each mutant, applies one textual change, runs the lockstep check on it and requires a
failure. There are 39 mutants, in `lane.sv` (timer, `pend`/`late`, TRACK, SYNC, autopull, NRZI, drop, stuffing, run
counter, CRC tap, differential pair, MSB nibble order, `DJNZ`, `CMPI`, `SHLB`, reserved ALU functions, `LD` offset, call
link, event priority, `MTS CNT` against autopull, `DLY` when paused, `PUSH` and `icnt`), in `sync_fifo.sv` (accepts a push
when full) and in `metronome_core.sv` (linked lane ignores full, linked data also in RX, event routed to the wrong lane,
lane id, and a lane under reset that still signals, stores or pushes). A mutant whose pattern is not found is reported `STALE`, one that does not run `BROKEN`; only `caught` counts.

Result: 39/39 mutants caught. Each mutant gets 10 seeds; one that survives gets a second try with 40. Earlier versions of the stimulus
missed some mutants (run counter saturation, event set against clear, store during reset); the random programs and the
host traffic were improved until all were caught, so this number measures the final stimulus, not a first attempt.

### 4. Formal verification

`scripts/formal.sh` runs the tasks in `formal/*.sby` with SymbiYosys (yosys with the slang frontend, engine
`smtbmc bitwuzla`). The RTL is not modified: the properties are in wrapper modules (`formal/lane_props.sv`,
`fifo_props.sv`, `spi_props.sv`) that instantiate it and read internal signals by hierarchical reference. The
specification-level decode inside the properties is written separately from the RTL's decode.

Last recorded run (`build/formal/*.result`, all current at the time of writing): **12 of 12 tasks PASS**.

| Task | Mode and depth | What is proved | Time |
|---|---|---|---|
| `lane_grid` | prove (k-induction), 8 | An instruction with the `@` bit issues only when `tick \|\| pend`; exactly one tick is consumed per consuming instruction and none otherwise. | 3 s |
| `lane_late` | prove, 12 | `LATE` soundness and completeness against an independent shadow timer: if `LATE` is clear every `@` event was on its grid slot, in order; `LATE` is set for no other reason. | 6 s |
| `lane_latek` | **bmc, depth 24** | The same soundness direction (`bad -> late`) with a closed-form check `since == phase + k*PERIOD` (32-bit multiply). Bounded only. | 67 s |
| `lane_single` | prove, 8 | The issue condition for every opcode, one cycle per instruction, next `pc` for every branch kind, `lr`, fetch concurrent with issue (taken branches cost no cycle), state machine transitions. | 3 s |
| `lane_out` | prove, 8 | Exact next value of `out`/`oe` for `OUT` (all widths, codings, pair, side), `IN` (CK only), `SETP`/`SETE`, `TGL`; unchanged when nothing issues. | 2 s |
| `lane_fifo` | prove, 8 | No push when full, no pop when empty; push and pop conditions equal the ISA's (including autopull and its exclusions); `ocnt <= 8`, `icnt <= 7`. | 3 s |
| `lane_timer` | prove, 8 | Exact next `tcnt`, `acc`, `late`, `now` per ISA 3.1. | 4 s |
| `lane_cover` | cover, 40 | 15 reachability points (non-vacuity): see below. | 16 s |
| `fifo_prove` | prove, 14 | A tracked entry is never corrupted or reordered; level equals pushes minus pops; `full`/`empty` exact; push when full and pop when empty are ignored. | 3 s |
| `fifo_cover` | cover | 4 points | 1 s |
| `spi_prove` | prove | `rd_commit` only after a `rd_load`, at most once per load, never while `CS_n` is high; a load outstanding when `CS_n` rises is forgotten. No SCK rate assumed. | 3 s |
| `spi_cover` | cover | 3 points | 2 s |

Depths for `fifo_prove` and `spi_prove` are taken from `formal/README.md`; the other depths are from `formal/lane.sby` and
the engine command lines in the logs (`-t 24` for `lane_latek`).

**Assumptions, exactly as in `formal/lane_props.sv`:**

1. Cycle 0 is a reset cycle (`assume (rst)` while `!f_past`); `rst` may be asserted at any later time.
2. The memory is abstract: `mem_rdata` is a free input every cycle (so the theorems hold for every program, including
   self-modifying ones), with one constraint: if the address was the same in the last two cycles and nothing was written
   in them, `mem_rdata` does not change.
3. All other lane inputs (`run`, `rst`, `in`, FIFO flags and head, `evt_set`, `irq_clr`) are free.
4. `lane_late` and `lane_latek` are built with `-DLATE_NOCLR`: **the host never clears `LATE`** (`late_clr = 0`). In the
   other tasks `late_clr` is free.
5. The `LATE` theorems only make a claim after the shadow timer is **armed**, which happens when a **`SYNC`** issues with
   **`period != 0`**, **`frac == 0`** (an **integer period**) and **`MODE.TRACK` off**. A `SYNC` issued otherwise
   disarms it. Before the first `SYNC`, any `@` event sets the "unknown" flag, so `LATE` may be set freely. While armed, a `WAIT.T`
   timeout or an `MTS` to `PERIOD`, `FRAC` or `MODE` disarms the shadow and sets "unknown": from then on the proof says nothing.
   `WAIT.T` timeouts consume a tick without setting `LATE` by specification, so they are outside the claim.
6. **`lane_latek` is bounded model checking to depth 24 only** (the 32-bit multiplier is not inductive). It proves only
   `bad -> late`, not the no-false-alarm direction, and only for runs of at most 24 cycles from reset or from the SYNC.
7. The shadow counts cycles in which the lane is running (`go`); counters are 32 bits wide with equality comparisons so
   wrap-around does not make the proof unsound.
8. `lane_fifo` assumes that an issued `MTS CNT` writes `ocnt <= 8` and `icnt <= 7` (an `assume` on the written register).
9. `fifo_prove` tracks one arbitrary but constant entry and holds its pushed value constant by assumption.

**What the formal proofs do not cover:** the wiring in `metronome_core.sv` (links, `dest`, `rx_full` merging, pin
crossbar, register file); `isa.sv`; the SRAM macros; the `TRACK` timer behaviour beyond the exact next-state check in
`lane_timer`; fractional periods for the on-grid claim; `lane_latek` beyond depth 24. The properties use immediate
assertions and hold from cycle 1 on.

**Non-vacuity.** `lane_cover` reaches all 15 cover points in `lane_props.sv` (an `@` issue, `SYNC`, three on-grid `@`
events with `LATE` clear, an off-grid `@` setting `LATE`, two ticks available, taken `BR`, taken `DJNZ`, `LD`/`ST`, `DLY`,
`SETE`, 4-bit `OUT`, RX push, TX pop, `WAIT.T` timeout, `LATE` set while running); `fifo_cover` and `spi_cover` reach
theirs. Without these, a proof could pass because its premises can never hold.

**Teeth of the proofs.** `python formal/teeth.py` plants one bug at a time in a copy of the RTL (under `build/formal_teeth/`,
never in `src/`) and requires the named task to fail. The script contains 27 mutants. The agent that wrote the proofs reported
27/27 caught. The only saved log is from just before the last edit of the script: 26/27, with one closed-form mutant that
was then replaced. A rerun was not possible, because Windows Smart App Control began to block the
unsigned SymbiYosys launchers on the development machine. `verify.yaml` runs both `formal.sh` and `teeth.py` on GitHub.

The last local formal run (12/12 PASS) was before the reset fix in `metronome_core.sv`. The files the proofs cover
(`lane.sv`, `sync_fifo.sv`, `host_spi.sv`) have not changed since that run.

**Findings.** `formal/README.md` records no RTL bug found by the proofs.

### 5. Protocol tests against independent device models

`test/run.py` runs cocotb modules on the Icarus simulation of `tt_um_metronome` at 60 MHz. The tests use only the chip's pins
(host SPI on `ui_in[2:0]`/`uo_out[1:0]`, protocol pins through `Chip.pin`/`Chip.drive`), so the same tests can be run on a
gate-level netlist. The device at the other end of each wire is a Python model in `test/models/` that checks the timing
limits of the protocol it models and fails the test on a violation. Tests call `Chip.load_asm`, which fails on assembler
timing violations, and most call `check_no_late()` (asserts the `FAULT` register has no `LATE` bit).

| Module | Tests | Firmware | Model |
|---|---|---|---|
| `test_host.py` | 10: ID and version, register read/write, memory, restart rule, auto-increment, FIFOs and overflow, lane reset, IRQ pin, output routing, input routing | none | none (host port) |
| `test_uart.py` | 10: TX at 9600, 115200, 1M and 3M and a fast case; RX at 9600, 115200, with +-2 % clock error and 400 ns jitter, with 1M/3M and TRACK; framing errors; auto-baud | `uart_tx`, `uart_rx`, `uart_autobaud` | `models/uart.py` |
| `test_spi.py` | 5: controller modes and rates, flash JEDEC read, quad read, target | `spi_ctrl`, `spi_target`, `qspi_read` | `models/spi.py` |
| `test_i2c.py` | 9: controller, target, and both together, each at 100 kHz, 400 kHz and 1 MHz | `i2c_ctrl`, `i2c_target` | `models/i2c.py` |
| `test_usb.py` | 10: enumeration, STALL and recovery, address and toggles, bad packets, bus reset, interrupt reports, stuffing, clock tolerance, jitter margin | `usb_ls_device` | `models/usb_ls.py` (USB host) |
| `test_ethernet.py` | 10: TX frames, back to back, overflow and recovery, link pulses, RX frames, RX overflow, RX jitter margin, bad FCS, UDP, TX to RX loop | `eth_tx`, `eth_rx`, `eth_rx_buf` | `models/eth10.py` |
| `test_debug.py` | 4: JTAG IDCODE, JTAG scan and bypass, SWD DPIDR and registers, SWD WAIT/FAULT and line reset | `jtag`, `swd` | `models/misc.py` (`JtagTap`, `SwdTarget`) |
| `test_misc.py` | 4: PS/2 receive, PS/2 send, 1-Wire ROM read, WS2812 | `ps2_host`, `onewire`, `ws2812` | `models/misc.py` |
| `test_bridge.py` | 4: UART to SPI bridge at two speeds, byte-match trigger at two delays | `bridge_*`, `trigger_*` | `models/uart.py`, `models/spi.py` |
| `test_can.py` | 12: RX at 500k, 1M and 125k with clock offsets; TX at three rates; no ACK; arbitration loss, win and loss on a late bit; CRC error; form and stuff error | `can` | `models/can.py` |

(Counts are of `async def test_*` functions in the files at the time of writing; other agents were editing `test/` then.)
The CI workflow `test.yaml` runs `test_host` (the Tiny Tapeout job); `verify.yaml` runs everything else. `verify.yaml` has not been run yet.

Results: 78 of 78 tests pass on the RTL (19 December 2026), run in parallel groups with `-k`.

The models are independent in the sense above, but they are still written for this project. A test passing means the
firmware agrees with a model of the protocol that another instance of the same AI wrote from its understanding of the
protocol standard, not that a real device would accept the chip's signals. The USB, Ethernet and CAN models are the
largest of these and the most likely to share a misreading with the firmware.

### 6. Gate-level simulation

`test/run.py --gl netlist.v` builds the same tests on a gate-level netlist plus the IHP cell models in `tools/ihp/`. The
CI job `gl_test` in `.github/workflows/gds.yaml` does this on the Tiny Tapeout netlist after place and route. Locally,
`scripts/synth.sh` produces a yosys netlist (`build/syn/slow_1p08V_125C/netlist.v`). On that netlist 11 of 11 selected tests
pass: five host tests (ID, FIFOs, lane reset, output and input routing), WS2812, JTAG IDCODE, SWD registers, UART transmit at
1 and 3 Mbaud, UART receive at 115200, and USB STALL and recovery. This is a zero-delay simulation of the synthesized
gates before place and route. The other protocol tests were not run on gates.

### 7. Synthesis estimate

`scripts/synth.sh` (yosys, ABC, IHP SG13CMOS5L slow corner library): chip area 287919.95 um2 for standard cells (SRAM macros
not counted, about 40 % sequential), ABC delay 7497.68 ps (target 9000 ps; clock period in `src/config.json` is 16.6 ns).
Pre-layout, no wire load, no SRAM timing: **this is not a timing result**.

## What is NOT verified

- **No place and route has been run locally.** The GDS flow (`gds.yaml`), precheck and gate-level job have not been run.
  The floorplan (`docs/FLOORPLAN.md`) is arithmetic only: "the arithmetic is checked, place and route has not been run yet".
- **Timing is pre-layout only:** no static timing analysis with real wires and the SRAM macro timing, no hold check, no
  clock tree.
- **Core wiring is not formal.** `metronome_core.sv` (links, event routing, crossbar, host register file, `ovf` flags,
  IRQ) is covered by the lockstep check (links, events, lane state), by `test_host.py`, and by the protocol tests, but
  by no proof.
- **No silicon and no real-device test.** All devices on the other end of the wire are models.
- **The `@` guarantee is conditional** (assumptions 4 to 6 above). For a fractional period, with `TRACK` on, after a
  `WAIT.T` timeout or a write to the timer registers, `LATE == 0` is not proved to mean "on the grid". ISA.md states the
  guarantee without these conditions.
- **FIFO stalls are outside the static timing check** (assembler assumption lists) and `lane_latek` is bounded to 24 cycles.
- **Reset and clock domain behaviour, power, the I/O pad behaviour of open-drain pins and metastability** of the two-flop
  input synchroniser are not simulated or analysed beyond the RTL.
- **Host SPI beyond clk/8** is not specified or tested. `test_spi.py` uses the host harness setting `spi_div` for it.
- **Any property outside the specification** is not checked, by construction: if ISA.md is wrong or ambiguous, the RTL,
  model and proofs can agree and still be wrong.
- **No human review** of the RTL, firmware, tests or proofs is claimed in this document.

## Reproduce

```
. scripts/env.sh
py -m pytest -q sw/tests
py scripts/lockstep.py --seeds 16 --cycles 8000
py scripts/mutate.py
scripts/formal.sh
py formal/teeth.py
py test/run.py
scripts/synth.sh
```

`scripts/formal.sh` ends with `FORMAL_RESULT: PASS|FAIL`, `test/run.py` with `TESTBENCH_RESULT: PASS|FAIL`. Setup
requirements for a fresh clone (`tools/` is untracked) are in the README.
