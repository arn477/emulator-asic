# Verification write-up

This document says what was checked, how, and what was not. Every number below comes from a file in this repository or
from a CI run, and is paired with the command or CI job that reproduces it. Unless stated otherwise the CI figures are
from the runs of the workflows `verify` (run 50652612141), `gl_smoke`, `lint` and `synth_gate` on commit `843b17c` of the
branch `review-backlog` (PR #19; `gh run list --repo arn477/emulator-asic --branch review-backlog`); the post-layout figures are from `gds` run 50638079578 (PR #17).

## How AI tools were used

- **The architecture is the authors' own.** Arnav Chaturvedi and Surya Vasudev planned it and keep refining it.
- Claude (Claude Code) implemented it: the written specification [ISA.md](ISA.md), the RTL in `src/`, the integration of
  the parts, and the debugging.
- Claude Sonnet subagents, run in parallel, wrote the firmware (`fw/`), the golden model and assembler (`sw/metronome/`),
  the cocotb tests and device models (`test/`), the formal properties (`formal/`) and the scripts.
- **Independent authorship is the main separation mechanism.** The golden model's header says it was "written only from
  docs/ISA.md (no RTL consulted)". The formal properties say they were "written against docs/ISA.md" with their own
  decode, "independent of the RTL's own decode". The device models in `test/models/` were required (`test/README.md`)
  not to import anything from `sw/` or read the ISA. I could not verify these statements independently; they are what
  the files and the task descriptions say.
- **The weak point of that separation:** the RTL, the model, the properties and the tests were all written by instances of the same AI
  model family (Claude), working from the same specification, so a misreading of the specification that the model makes consistently would appear in the RTL,
  the model and the properties alike. Where the specification was ambiguous, the model marks it with `# AMBIGUITY`
  (2 occurrences in `sw/metronome/model.py`; the second is a decision about a lane linked to another lane ignoring host
  pushes). ISA.md was the reference: if a check failed it was a disagreement to be resolved against the document, but
  the document itself has not been reviewed by anyone against a real device or an outside specification.
- **No human review of the RTL, the proofs or the tests is claimed here.**

### Second phase: audit, implementation and hardening (December 2026)

After the first version existed, the work continued in one Claude Code session directed by Surya Vasudev. Claude Code
(Claude Opus) planned the work, briefed Claude Sonnet subagents, checked their results, and opened the pull requests.
Each pull request (#1 to #18) was merged only after the authors approved it.

- **Audit.** Five Sonnet subagents audited the repository independently and in parallel: the RTL, the Tiny Tapeout flow
  and submission, the toolchain, the verification, and the firmware and write-up. Their findings set the work list.
- **Work done by subagents and checked by Claude Code:**
  - environment: the devcontainer and uv-managed Python
  - single sources of truth: the file list from `info.yaml`, the register map in `regs.py`, generated ISA tables and a
    parity test against the RTL
  - verification: Verilator lint, line, toggle and functional coverage, lane block tests, a gate-level smoke list (and
    the Icarus `delayed_*` net workaround it needed), random power-up runs, Yosys structural checks, a synthesis
    regression gate, a Basys 3 fit and pin-map check in CI (no timing)
  - physical implementation: diagnosing the first place-and-route failures, the SRAM power-grid fix (the LEF trim and
    flow adapted from kdp1965/ihp-um-janestreet-prism, which documents the same problem), a local hardening script, and
    timing closure at 60 MHz through flow settings
  - firmware: the SPI controller's CS setup delay and the lane-to-lane SPI test
  - documentation updates
- **Decisions made by the authors:**
  - the architecture itself, which they continue to refine
  - which audit findings to act on
  - keeping 60 MHz signoff instead of relaxing to 50 MHz
  - rejecting a test-side workaround for the SPI first-byte failure in favour of fixing the firmware
  - the repository layout
- **Evidence that does not depend on the AI models agreeing with each other.** Several of the checks added in this phase
  are not affected by the same-model-family weakness above, because the verdict comes from a tool, not from a model's
  reading of the specification:
  - the Tiny Tapeout precheck (DRC), LVS and post-layout static timing
  - Verilator lint
  - the Yosys structural checks
  - the random power-up runs, which check that reset works whatever the flops power up as

  The functional tests and proofs still carry that weakness.

## Authors' contribution and review (TO BE WRITTEN BY THE AUTHORS)

*Placeholder.* Arnav Chaturvedi and Surya Vasudev: state here, in your own words, what you decided, what you wrote or
changed yourselves, and what you reviewed (RTL, proofs, tests, firmware) and how. Do not leave this section as it is if
the statement "no human review is claimed" above and below is no longer true.

## What is verified, and how

| Layer | Method | What it covers |
|---|---|---|
| Specification | `docs/ISA.md` | Normative. Everything else is measured against it. |
| Assembler, model, ISA parity | `cd sw && python3 -m unittest discover -s tests` (CI: `verify`, entry `unit`) | 187 tests: 58 assembler and timing checker, 99 golden model (hand-derived values), 6 against published CRC vectors, 3 soundness tests of the timing checker (random programs plus deterministic wait.t shapes), 7 byte-spacing sweeps of the CAN prefetch (`test_can_fetch.py`), 14 parity tests that `isa.sv` and the RTL register decode match `isa.py` and `regs.py`; the same run checks that the generated tables in `docs/ISA.md` are current. |
| RTL against model | Random lockstep, `scripts/lockstep.py` | Whole-state comparison of 4 lanes every cycle |
| The lockstep check itself | Mutation test, `scripts/mutate.py` | 40 planted RTL bugs, each must be detected (39 by the lockstep, one by the lane block tests) |
| Lane, FIFO, host SPI | Formal, SymbiYosys, `scripts/formal.sh` (CI: `formal`) | 12 tasks, most unbounded |
| The proofs themselves | `formal/teeth.py` | 30 planted bugs, each must make its task fail |
| Lane split is behaviour-preserving | Equivalence proof, `scripts/equiv.sh` (CI: `equiv`) | the pre-split `lane` (frozen) against `lane` + `lane_timer` + `lane_bitio` + `lane_alu`: all outputs equal for every input sequence, k-induction |
| Whole chip, protocols | `py test/run.py` (CI: `protocols`) | 102 cocotb tests against independent bus models, see the table in section 5 |
| Lane on its own | `py test/run.py --blocks` (CI: `blocks`) | 35 cocotb tests of one lane against the golden model (`test/blocks/lane/`) |
| Independent of our code | `py scripts/sigrok_check.py` (CI: `sigrok`), the `test_published.py` files | sigrok's protocol decoders on the pin levels, and published CRC / USB / Ethernet known answers: section 8 |
| Power-up state | `py scripts/randinit.py --seeds 3` (CI: `randinit`) | 136 cocotb and block tests x 3 seeds (the CI run passes `--seed-base` = the run number, so the seeds change from run to run; a failure prints its seed) on Verilator with random initial values in every flop and memory: 0 failed |
| Structure | `bash scripts/structural_check.sh` (CI: `structural`) | Yosys checks: no multiple drivers, loops or latches, one clock, every async input (host SCK/MOSI/CS_n, `rst_n`, the protocol pins) only through its named synchroniser flop, unreset flops only from `scripts/noreset_allowlist.txt` |
| Lint, coverage | `scripts/lint.sh`, `scripts/coverage.py` (CI: `lint`, `coverage`) | Verilator lint with commented waivers; coverage numbers in [COVERAGE.md](COVERAGE.md) |
| Gate level, pre-layout | `py test/run.py --smoke --gl build/syn/slow_1p08V_125C/netlist.v` after `scripts/synth.sh` (CI: `gl_smoke`) | The 32 tests of `test/gl_tests.txt` on the synthesized netlist |
| Gate level, post-layout | Tiny Tapeout `gl_test` job in `gds.yaml` | The same 32 tests (`make GATES=yes`) on the post-layout netlist |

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

Result: 64 seeds, 512776 cycles x 4 lanes compared, 99 instruction variants issued, 0 failed. Reproduce:
`py scripts/lockstep.py --seeds 64 --cycles 8000` (CI job `lockstep`). The default is 16 seeds of 8000 cycles.

The check also compares the full contents of all four memories at the end of every seed, and the host deliberately resets
lanes in the cycle in which they store, push or signal.

**It found a real RTL flaw.** If the host reset a lane in the same cycle in which that lane issued `CTL evt`, the event
still reached the other lane. Stores and pushes to a linked lane had the same gap. ISA.md did not say what should happen. The
RTL now blocks all three (`metronome_core.sv`), ISA.md states the rule (register `LRST`), and three mutants check it.

### 3. Mutation test of the lockstep check

`scripts/mutate.py` copies `src/` for each mutant, applies one textual change, runs the lockstep check on it and requires a
failure. There are 40 mutants, in `lane.sv`, `lane_timer.sv`, `lane_bitio.sv` and `lane_alu.sv` (timer, `pend`/`late`, TRACK, SYNC, autopull, NRZI, drop, stuffing, run
counter, CRC tap, differential pair, MSB nibble order, `DJNZ`, `CMPI`, `SHLB`, reserved ALU functions, `LD` offset, call
link, event priority, `MTS CNT` against autopull, `DLY` when paused, `PUSH` and `icnt`), in `sync_fifo.sv` (accepts a push
when full) and in `metronome_core.sv` (linked lane ignores full, linked data also in RX, event routed to the wrong lane,
lane id, and a lane under reset that still signals, stores or pushes). One mutant (`IN` stalling on a full RX FIFO with APUSH off) needs a directed situation that the random programs never reach, so it is marked `blocks` and must be caught by the lane block tests instead (`test_in_without_apush_never_stalls_on_full_rx`). A mutant whose pattern is not found is reported `STALE`, one that does not run `BROKEN`; only `caught` counts.

Result: 40/40 mutants caught. Each mutant gets 10 seeds; one that survives gets a second try with 40. Earlier versions of the stimulus
missed some mutants (run counter saturation, event set against clear, store during reset); the random programs and the
host traffic were improved until all were caught, so this number measures the final stimulus, not a first attempt.

### 4. Formal verification

`scripts/formal.sh` runs the tasks in `formal/*.sby` with SymbiYosys (yosys with the slang frontend, engine
`smtbmc bitwuzla`). The RTL is not modified: the properties are in wrapper modules (`formal/lane_props.sv`,
`fifo_props.sv`, `spi_props.sv`) that instantiate it and read internal signals by hierarchical reference. The
specification-level decode inside the properties is written separately from the RTL's decode.

CI job `formal` of that `verify` run (`bash scripts/formal.sh`, ends with `FORMAL_RESULT: PASS`): **12 of 12 tasks PASS**. Times below are
from that run; they vary by several seconds from run to run (`lane_latek` took 37 s, 46 s and 49 s in three runs).

| Task | Mode and depth | What is proved | Time |
|---|---|---|---|
| `lane_grid` | prove (k-induction), 8 | An instruction with the `@` bit issues only when `tick \|\| pend`; exactly one tick is consumed per consuming instruction and none otherwise. | 2 s |
| `lane_late` | prove, 12 | `LATE` soundness and completeness against an independent shadow timer: if `LATE` is clear every `@` event was on its grid slot, in order; `LATE` is set for no other reason. | 3 s |
| `lane_latek` | **bmc, depth 24** | The same soundness direction (`bad -> late`) with a closed-form check `since == phase + k*PERIOD` (32-bit multiply). Bounded only. | 46 s |
| `lane_single` | prove, 8 | The issue condition for every opcode, one cycle per instruction, next `pc` for every branch kind, `lr`, fetch concurrent with issue (taken branches cost no cycle), state machine transitions. | 2 s |
| `lane_out` | prove, 8 | Exact next value of `out`/`oe` for `OUT` (all widths, codings, pair, side), `IN` (CK only), `SETP`/`SETE`, `TGL`; unchanged when nothing issues. | 1 s |
| `lane_fifo` | prove, 8 | No push when full, no pop when empty; push and pop conditions equal the ISA's (including autopull and its exclusions); `ocnt <= 8`, `icnt <= 7`. | 1 s |
| `lane_timer` | prove, 8 | Exact next `tcnt`, `acc`, `late`, `now` per ISA 3.1. | 1 s |
| `lane_cover` | cover, 40 | 15 reachability points (non-vacuity): see below. | 7 s |
| `fifo_prove` | prove, 14 | A tracked entry is never corrupted or reordered; level equals pushes minus pops; `full`/`empty` exact; push when full and pop when empty are ignored. | 2 s |
| `fifo_cover` | cover | 4 points | under 1 s |
| `spi_prove` | prove | `rd_commit` only after a `rd_load`, at most once per load, never while `CS_n` is high; a load outstanding when `CS_n` rises is forgotten. No SCK rate assumed. | 2 s |
| `spi_cover` | cover | 3 points | 1 s |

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
never in `src/`) and requires the named task to fail. The script contains 30 mutants (three of them plant a one-bit change in `lane_alu`, `lane_timer` and `lane_bitio` and require the
equivalence proof of section 4.1 to fail). CI job `formal-teeth` (same run)
prints `TEETH: 30/30 mutants caught`.

**Findings.** `formal/README.md` records no RTL bug found by the proofs.

#### 4.1 Equivalence of the lane split

`lane.sv` was split into `lane`, `lane_timer`, `lane_bitio` and `lane_alu` without intending any change of behaviour. The proof
that this holds is `scripts/equiv.sh` (CI job `equiv`): `formal/equiv/lane_ref.sv` is `lane.sv` of main `c0dba26` before the
split, frozen, with the module renamed `lane_ref`; `formal/equiv/lane_equiv.sv` instantiates it and the current `lane` on the same
free inputs (including `mem_rdata`, so every program) and asserts that all 15 outputs are equal in every cycle. The proof is a
k-induction proof whose strengthening invariant is the register correspondence: each of the 41 state words of the reference equals
the one that took it over (by name; the moved ones are `u_timer.*` and `u_bitio.*`). The invariant is inductive by itself, so base
case from reset plus one induction step prove output equality for all time; the base case runs 12 cycles. Cycle 0 is a reset cycle,
as in `formal/lane_props.sv`. Teeth: three mutants in `formal/teeth.py` plant a one-bit change in `lane_alu`, `lane_timer` and
`lane_bitio`; the proof must fail with a counterexample from reset.
An invariant-free attempt (`abc pdr`, 7 minutes, frame 7) did not converge, so the proof depends on the correspondence; it is
checked, not assumed (it is itself asserted and proved inductive).

This gate belongs to the refactor, not to the chip: after any intended RTL change `lane_ref.sv` no longer describes the lane. Once
the split is merged, `formal/equiv/lane_ref.sv` and the `equiv` entry of `verify.yaml` are to be deleted; `lane_equiv.sv`,
`equiv.sby` and `scripts/equiv.sh` remain as the template for the next behaviour-preserving refactor, which supplies its own
frozen reference and its own correspondence list.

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
| `test_spi.py` | 9: controller modes and rates, flash JEDEC read, quad read, target, controller lane to target lane (first byte checked), the lower bound of `CS_SETUP`, and the two documented rate limits (target at 6 MHz and lane to lane at 5 MHz must fail) | `spi_ctrl`, `spi_target`, `qspi_read` | `models/spi.py` |
| `test_i2c.py` | 9: controller, target, and both together, each at 100 kHz, 400 kHz and 1 MHz | `i2c_ctrl`, `i2c_target` | `models/i2c.py` |
| `test_usb.py` | 10: enumeration, STALL and recovery, address and toggles, bad packets, bus reset, interrupt reports, stuffing, clock tolerance, jitter margin | `usb_ls_device` | `models/usb_ls.py` (USB host) |
| `test_ethernet.py` | 12: TX frames, back to back, the largest frame at the default buffer (756 bytes), overflow and recovery, link pulses, no X in the transmit lane after the first frame (`test_tx_never_reads_unwritten_ram`), RX frames, RX overflow, RX jitter margin, bad FCS, UDP, TX to RX loop | `eth_tx`, `eth_rx`, `eth_rx_buf` | `models/eth10.py` |
| `test_debug.py` | 4: JTAG IDCODE, JTAG scan and bypass, SWD DPIDR and registers, SWD WAIT/FAULT and line reset | `jtag`, `swd` | `models/misc.py` (`JtagTap`, `SwdTarget`) |
| `test_misc.py` | 4: PS/2 receive, PS/2 send, 1-Wire ROM read, WS2812 | `ps2_host`, `onewire`, `ws2812` | `models/misc.py` |
| `test_published.py` | 3: captured Ethernet frame received and transmitted, USB-IF data packets accepted (section 8) | `eth_rx`, `eth_tx`, `usb_ls_device` | `models/eth10.py`, `models/usb_ls.py` |
| `test_bridge.py` | 4: UART to SPI bridge at two speeds, byte-match trigger at two delays | `bridge_*`, `trigger_*` | `models/uart.py`, `models/spi.py` |
| `test_dmx512.py` | 4: DMX512 packets with padding to the minimum packet time, a 101-slot gapless packet, a slow host (marks between slots), and the negative test that the 15 and 20 Mbaud builds are rejected by the static checker and set `LATE` while 12 Mbaud is accepted and clean (`docs/NEW_PROTOCOL.md`) | `dmx512` | `models/dmx512.py` |
| `test_can.py` | 23: RX at 500k, 1M and 125k with clock offsets; TX at three rates; no ACK; arbitration loss, win and loss on a late bit; CRC error; form and stuff error; back-to-back frames at 1M, 500k and 125k (4, 6 and 8 data bytes, late and drip-fed host bytes: LATE == 0, gap envelopes). The prefetch is also swept on the golden model by `sw/tests/test_can_fetch.py` (host byte spacing 1 to 150 cycles, idle / receiving / transmitting, arbitration loss, error frames, 6 and 8 data bytes) | `can` | `models/can.py` |

Every protocol test also ends with `Chip.check_ran_lanes_known()`: no lane it started may hold X or Z in its registers, OSR, ISR or flags, which
would mean its firmware used RAM that nothing wrote (lane memory powers up random). The one exception is `test_i2c.py`'s `both` (3 tests):
the target's prefetch reads the byte after the last one the controller reads, which the test never loaded; see the comment there.

(Counts are of `def test_*` functions in the files; they add up to the 102 that CI reports, with the 3 tests of `test_published.py`, section 8.)
The CI workflow `test.yaml` runs `test_host` (the Tiny Tapeout job); `verify.yaml` runs the rest.

Result: CI job `verify`, entry `protocols` (`py test/run.py`): `102 tests, 0 failed`.

The models are independent in the sense above, but they are still written for this project. A test passing means the
firmware agrees with a model of the protocol that another instance of the same AI wrote from its understanding of the
protocol standard, not that a real device would accept the chip's signals. The USB, Ethernet and CAN models are the
largest of these and the most likely to share a misreading with the firmware.

### 6. Gate-level simulation

`test/run.py --gl netlist.v` builds the same tests on a gate-level netlist plus the IHP cell models in `tools/ihp/`. The
tests that run on gates are listed once, in `test/gl_tests.txt`: all ten `test_host` tests and at least one test of every
protocol family (UART TX and RX, SPI, I2C, USB, CAN, Ethernet TX and RX, JTAG/SWD, PS/2, WS2812, the UART bridge and the
published CRC/frame vectors), 32 in all. Both gate-level runs read that file (`test/gl_support.py`): `py test/run.py --smoke`
and, with `GATES=yes`, `test/Makefile`. The RTL run of `make` (the Tiny Tapeout `test` job) still runs `test_host`. A name in the list that matches no test would be
dropped silently by cocotb, so `gl_support.py check` fails on it (called by the Makefile before simulating, and by `gl_smoke`), and
`--smoke` fails if a listed test did not run. The `gds` workflow also starts when `gl_tests.txt` or `gl_support.py` change, but not
for `test_*.py` edits (a 45-minute hardening run each).

- **Synthesized netlist, before layout** (`.github/workflows/gl_smoke.yaml`): `scripts/synth.sh` writes
  `build/syn/slow_1p08V_125C/netlist.v`, then `py test/run.py --smoke --gl <netlist>` runs the list with one process per
  module (32 of 32 pass in 358 s on 18 cores; the slowest module, `test_ethernet`, needs about 6 minutes of CPU, so a 4-core CI runner takes longer). This is a zero-delay simulation.
- **Post-layout netlist** (job `gl_test` in `.github/workflows/gds.yaml`): the Tiny Tapeout flow copies the netlist after
  place and route to `test/gate_level_netlist.v` and runs `GATES=yes make`, one simulation that runs the 32 tests in
  sequence. Checked locally on the netlist of the `tt_submission` artifact of gds run 50563759669 (main, PR #7), with the
  PDK cell models of the container: 32 of 32 pass in 872 s (about 15 minutes).

The whole suite as it was then (82 tests; it has 102 now) was also run once on the synthesized netlist, 12 modules in parallel, to choose the list: 81 passed and `test_tx_back_to_back`
failed. The cause was in the test, not the netlist: it watches the two Ethernet TX pins and measured gaps from every
instant at which the differential level was 0. In a zero-delay gate-level simulation `uo2` can change one delta cycle before
`uo3`, which shows as a level of 0 that lasts zero time. The test now keeps only the settled level of each instant, and passes
on RTL and on gates. The slowest tests (`test_usb.test_enumeration` 717 s, CAN receive at 125 kbit/s and 500 kbit/s, Ethernet
receive of long frames, `test_onewire_rom_read`) are not in the list, to keep the post-layout job near 15 minutes.

Icarus before version 13 does not drive the `delayed_<pin>` nets that `$setuphold` creates in the IHP flip-flop models, so
every flip-flop reads X (it prints "delayed signal ... will not be driven"). With Icarus 12, `GATES=yes make` on the model from
the PDK failed all ten `test_host` tests with "read of reg ... returned X/Z bits". `run.py` and `test/Makefile` therefore use a
copy of the model in which those nets are wired to the pins (`shim_cells` in `test/gl_support.py`, one implementation for
both) when `iverilog` is older than 13. The Tiny Tapeout `gl_test` action installs Icarus 13.0 (the `TinyTapeout/iverilog`
release, built from upstream tag `v13_0`), uses the unmodified model of PDK version `e73adb40`, whose stdcell Verilog file is byte-identical to
the container's `b1dafc43`, and passes without a shim. Icarus 13.0 built from upstream `v13_0` drives the nets: with it,
`GATES=yes make` on the unmodified PDK model and the post-layout netlist of gds run 50563759669 prints no "will not be
driven" warning and runs without the shim: all 32 tests pass in 1096 s (arm64 container with Icarus 13.0 `v13_0`, cocotb 2.1.0). The shim is not used there because it would add a
second driver.

### 7. Synthesis estimate

`scripts/synth.sh` (yosys, ABC, IHP SG13CMOS5L slow corner library) is recorded in `scripts/synth_baseline.json`: 286780 um2 of
standard cells (SRAM macros not counted, 116740 um2 of it sequential, 19548 cells), ABC delay 7150.5 ps (ABC target 9000 ps;
clock period in `src/config.json` is 16.6 ns). The CI job `synth_gate` fails if area, cell count, delay or the area of any module moves more than 0.5 %
from that baseline, in either direction (synthesis is deterministic, so the baseline ratchets: an optimisation must refresh it). Pre-layout, no wire load, no SRAM timing: **this is not a timing result**; for post-layout timing see
[DESIGN.md](DESIGN.md#8-implementation-numbers).

### 8. Independent cross-checks (sigrok decoders and published vectors)

**The weakness this addresses.** The RTL, golden model, formal properties, firmware, device models and tests were all written
by the same AI model family from the same spec. A consistent misreading of a protocol standard would therefore pass every check
above (a common-mode failure). The checks in this section take their verdict from sources we did not write.

| What | Checked against | Where |
|---|---|---|
| Pin-level behaviour of UART TX/RX, SPI controller (modes 0 to 3) and target, I2C controller and target (100 kHz, 400 kHz, 1 MHz; addresses, R/W, ACK/NACK, data, repeated START), USB low-speed (SYNC, PID, address/endpoint, data, CRC5 and CRC16 validity, request layer), CAN (ID, extended ID, RTR, DLC, data, ACK slot), 1-Wire (reset/presence, READ ROM, 8 ROM bytes), PS/2 (data, parity, stop), JTAG (TAP states, IDCODE, IR and DR scans), SWD (line reset, JTAG-to-SWD, DPIDR, CTRL/STAT, parity), WS2812 (colours, reset latch), DMX512 (break, MAB, start code and all 512 slots) | libsigrokdecode 0.5.3 decoders (`uart`, `spi`, `i2c`, `usb_signalling`/`usb_packet`/`usb_request`, `can`, `onewire_link`/`onewire_network`, `ps2`, `jtag`, `swd`, `rgb_led_ws281x`, `dmx512`), run by `sigrok-cli` on a VCD of the resolved pin levels (open-drain wired-AND included) | `scripts/sigrok_check.py`, scenarios in `test/xcheck_scenarios.py` (not a `test_*` module, so `py test/run.py` skips it). CI job `verify`, entry `sigrok`, 21 scenarios, 206 s of simulation and decoding in the run cited above. |
| CAN CRC-15 of every decoded frame (sigrok's CAN decoder does not check it) | the third-party `crccheck` library (uv group `xcheck`) | `scripts/sigrok_check.py` |
| CRC-5/USB, CRC-8/MAXIM-DOW, CRC-15/CAN, CRC-16/USB, CRC-32/ISO-HDLC: check value over `123456789` and residue | RevEng CRC catalogue (https://reveng.sourceforge.io/crc-catalogue/all.htm) | golden model (`sw/tests/test_published.py`) and the RTL CRC unit, set up like the firmware does (`test/blocks/lane/test_published.py`) |
| CRC5 of five token packets, CRC16 of two data packets, and the bit-exact NRZ packets | USB-IF, "Cyclic Redundancy Checks in USB" (https://www.usb.org/sites/default/files/crcdes.pdf, pages 5 and 6) | the same two files, plus `test/test_published.py`: the USB device firmware answers the published data packets and ignores a copy with one flipped bit |
| A real Ethernet frame (102 bytes, FCS 0x86B44CE6) | https://github.com/jwbensley/Ethernet-CRC32 (`P1.txt`; its README prints "Calculated CRC: 0x86b44ce6, Frame FCS: 0x86b44ce6") | received through `eth_rx` byte for byte with FCS (accepted), with one FCS bit flipped (flagged), and transmitted through `eth_tx` (FCS on the wire equals the capture); also through the CRC unit of the model and the RTL |

All sources and verbatim values are in `test/published_vectors.py`. The expected values in these checks were fetched, not
computed by this repository; the stimulus (the payload a test sends) is the repository's own, only the decoding or the
known answer is independent. To run: `py scripts/sigrok_check.py` (needs `sigrok-cli`, in the dev container) and
the three `test_published.py` files. Each check was shown to fail on a corrupted input (a dropped pin transition in a VCD,
a wrong published value), not committed.

**Not covered.** sigrok has no 10BASE-T (Manchester) decoder, so Ethernet relies on the captured frame and the catalogue
residue; QSPI and the SPI-flash command layer, auto-baud, and clock-error or jitter cases are not decoded (sigrok's timing is
not tolerance-tested). Decoder limitations that shaped the scenarios: sigrok 0.5.3's CAN decoder does not check the CRC and
mis-decodes remote frames with DLC > 0 (the scenarios use DLC 0), warns for identifiers 0x7F0 to 0x7FF (CAN 2.0 forbids them; the tests now use only legal IDs, 0x7EF for the
all-recessive stuffing case, and any sigrok warning fails the check; `can.asm` itself does not reject them), its PS/2 decoder needs one more falling clock edge to finish a frame, and its 1-Wire decoder requires
standard 60 us slots (the existing test shortens read slots to 40 us for speed; the scenario uses the firmware's default 64 us).
The DMX512 decoder only ends a packet after 512 slots and loses sync on slots with no mark between them (reproduced on an ideal synthetic waveform), so that scenario sends a full packet with the host feeding one slot per 50 us; the gapless case is checked by `test/models/dmx512.py`.
These checks still share the stimulus with the tests and do not replace a test against real devices.

## What is NOT verified

- **Post-layout timing is the Tiny Tapeout flow's own STA** (OpenROAD, three corners, extracted parasitics). It was not
  cross-checked with a second tool, and the protocol tests were not simulated with back-annotated delays.
- **Closure at 60 MHz depends on flow settings** (resizer slack margins, post-global-route repair, timing-driven placement,
  all in `src/config.json`), as explained in [DESIGN.md](DESIGN.md#8-implementation-numbers). Hold slack in the fast corner
  is only +0.13 ns.
- **Core wiring is not formal.** `metronome_core.sv` (links, event routing, crossbar, host register file, `ovf` flags,
  IRQ) is covered by the lockstep check (links, events, lane state), by `test_host.py`, and by the protocol tests, but
  by no proof.
- **No silicon and no real-device test.** All devices on the other end of the wire are models.
- **The `@` guarantee is conditional** (assumptions 4 to 6 above). For a fractional period, with `TRACK` on, after a
  `WAIT.T` timeout or a write to the timer registers, `LATE == 0` is not proved to mean "on the grid". ISA.md states the
  guarantee without these conditions.
- **FIFO stalls are outside the static timing check** (they are listed as assumptions in the assembler's output; `.bound` is an author assertion; the checker's soundness is tested against the golden model on random programs and on deterministic wait.t shapes (wait loops, a wait entered after its tick) in `sw/tests/test_timing_soundness.py`, not proved; `.targets` and `.bound` are author claims) and `lane_latek` is bounded to 24 cycles.
- **Four unrelated protocols running at once on the four lanes** have not been tested together.
- **Reset and clock domain behaviour, power, the I/O pad behaviour of open-drain pins and metastability** of the two-flop
  input synchroniser are not simulated or analysed beyond the RTL.
- **Host SPI beyond clk/8** is not specified or tested. `test_spi.py` uses the host harness setting `spi_div` for it.
- **Any property outside the specification** is not checked, by construction: if ISA.md is wrong or ambiguous, the RTL,
  model and proofs can agree and still be wrong.
- **No human review** of the RTL, firmware, tests or proofs is claimed in this document.

## Reproduce

Everything below runs in the dev container (`.devcontainer/`) or on a machine set up as described in the README, and in CI
on every push (`.github/workflows/verify.yaml` and the others named above).

```
. scripts/env.sh
(cd sw && python3 -m unittest discover -s tests)   # 187 tests
py test/run.py                                     # 102 protocol tests
py test/run.py --blocks                            # 35 lane block tests
py scripts/sigrok_check.py                         # needs sigrok-cli; about 3.5 minutes
py scripts/lockstep.py --seeds 64 --cycles 8000
py scripts/mutate.py
bash scripts/formal.sh
py formal/teeth.py
bash scripts/equiv.sh
py scripts/randinit.py --seeds 3
bash scripts/structural_check.sh
bash scripts/lint.sh
py scripts/coverage.py
scripts/synth.sh && py test/run.py --smoke --gl build/syn/slow_1p08V_125C/netlist.v
```

`scripts/formal.sh` ends with `FORMAL_RESULT: PASS|FAIL`, `test/run.py` with `TESTBENCH_RESULT: PASS|FAIL`. Tool setup for a
fresh clone is in the README.
