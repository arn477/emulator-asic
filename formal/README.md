# Formal verification (SymbiYosys)

Run everything with `scripts/formal.sh` (at most 4 tasks at once, about 80 s wall clock, ends with
`FORMAL_RESULT: PASS|FAIL`). One task: `scripts/formal.sh lane_late`. Logs and traces: `build/formal/`.
Tool chain: oss-cad-suite (`. scripts/env.sh`), yosys with the `slang` frontend, SymbiYosys, engine
`smtbmc bitwuzla`. `src/` is not modified: the properties live in wrapper modules that instantiate the RTL
and read internal signals through hierarchical references (`dut.pend`, `dut.r[i]`, ...).

| File | Contents |
|---|---|
| `lane_props.sv`, `lane.sby` | wrapper + properties for `lane` (one define per task) |
| `fifo_props.sv`, `fifo.sby` | `sync_fifo` |
| `spi_props.sv`, `spi.sby` | `host_spi` |
| `equiv/` , `../scripts/equiv.sh` | equivalence proof of the lane split: `lane_ref.sv` (frozen pre-split `lane`), `lane_equiv.sv` (miter), `equiv.sby` |
| `teeth.py` | mutation check: breaks a copy of the RTL under `build/formal_teeth/`, requires a failure |

## Memory abstraction and environment

`mem_rdata` is a free input every cycle, so every theorem holds for **every program** (including
self-modifying ones). The only constraint is physical: the memory is a synchronous RAM, so if the address was the
same in the last two cycles and nothing was written, `mem_rdata` does not change (an instruction cannot change
under a stall). All other lane inputs (`run`, `rst`, `in`, FIFO flags and head, `evt_set`, `irq_clr`) are free.
Cycle 0 is a reset cycle (assumed); `rst` may be asserted again at any time.

## What is proven

Status key: **unbounded** = proved by k-induction (base case to the stated depth, induction step passes), so it
holds for all time from reset. All lane properties are proved this way; nothing is bounded-only except `lane_latek`.

| Task | Theorem | Property (all from docs/ISA.md, with its own decode, not the RTL's) | Result |
|---|---|---|---|
| `lane_grid` | 1 Grid | An instruction with effective S (`ir[11]`, not BR/DLY) issues only when `tick \|\| pend`. The next `pend` equals `pend && tick` after a consumer, `0` after SYNC, `pend \|\| tick` otherwise, and is held while `!go`: exactly one tick consumed per consumer, none otherwise. | unbounded (depth 8) |
| `lane_late` | 2 LATE soundness | Shadow timer (absolute cycle count since the SYNC, next tick time built by repeated addition of PERIOD; never reads `tcnt/pend/late`). `bad` = some @-event (S issue, or a counted `DLY.T` cycle) was not on `phase + k*PERIOD` in order (a skipped tick counts as off-grid). Proved: `bad -> late` (LATE clear means every @ was exactly on its slot, k = 0,1,2,... in order, including the @SYNC rule) and `late -> bad \|\| unk` (no false alarms). Invariants proved: `tcnt == tickt - since`, `pend == owed`, `acc == 0`, `period != 0`. | unbounded (depth 12) |
| `lane_latek` | 2, closed form | Same direction (an event off the grid implies `late`), but with the explicit formula `since == phase + nev*PERIOD` (32-bit multiply). | **BMC depth 24 only** (multiplier not inductive), about 70 s |
| `lane_single` | 3 Single cycle | `issue` equals the ISA condition in every cycle (all ops, DLY included). In the first EXEC cycle every non-DLY instruction without stall and without S wait issues. Next cycle: state is EXEC (MEM2 for LD/ST), `pc` equals the spec next pc (BR taken or not, DJNZ, JMP/CALL/RET/JR), `lr` correct, `mem_addr` is the next pc in the issue cycle (the fetch is concurrent, so a taken branch costs no cycle). FETCH/MEM2 never issue; IDLE->FETCH iff go; EXEC && !go -> IDLE. | unbounded (depth 8) |
| `lane_out` | 4 Outputs | Exact next value of `out`/`oe` for OUT (all widths, codings, pair, side/CK), IN (CK only), SETP/SETE, TGL. With no issue (stall, wait, paused, halted, FETCH, MEM2) `out` and `oe` are unchanged. | unbounded (depth 8) |
| `lane_fifo` | 5 FIFO discipline | `!(rx_push && rx_full)`, `!(tx_pop && tx_empty)`, `rx_push`/`tx_pop` equal the ISA conditions (incl. auto-pull and its PULL/POP/MTS OSR exclusion), nothing when `!go`, `ocnt <= 8`, `icnt <= 7`. **Assumption:** an issued `MTS CNT` writes `ocnt <= 8` and `icnt <= 7`. | unbounded (depth 8) |
| `lane_timer` | extra | Exact next `tcnt`, `acc`, `late`, `now` per ISA 3.1 (SYNC, TRACK, tick with fraction, decrement). | unbounded (depth 8) |
| `fifo_prove` | sync_fifo | An arbitrary but constant index is tracked through the queue (anyconst-style, input held constant by an assumption): the entry is never corrupted or reordered (data at its position, and equal to the pushed value when it reaches the head). Level equals accepted pushes minus pops, `level <= 8`, `full`/`empty` flags exact, `wptr - rptr == level`. Push-when-full and pop-when-empty are ignored. | unbounded (depth 14) |
| `spi_prove` | host_spi | `rd_commit` only after a `rd_load` (ghost `loaded`), at most once per load (ghost counter), never while CS_n is seen high, and a load outstanding when CS_n rises is forgotten (no commit at the next byte start). `sck/mosi/cs_n/rdata/no_inc` free, no SCK rate assumed. | unbounded (depth 64 set; fast) |

## Assumptions and scope (read these)

* `lane_late`/`lane_latek` assume the host never clears LATE (`late_clr = 0`), as the claim is about a sticky flag.
* The timer theorem covers a SYNC issued with `period != 0`, `frac == 0`, `mode.TRACK == 0`. If a SYNC is issued
  otherwise, or the program later writes PERIOD/FRAC/MODE by MTS, or a `WAIT.T` times out, the shadow disarms
  and sets `unk` (the claim says nothing from then on). `WAIT.T` timeouts consume a tick without setting LATE by
  specification, so they are outside the "@ on grid" claim.
* The shadow counts cycles with `go` true (the timer freezes while paused or halted, ISA 3.1). Counters are 32 bit
  with equality comparisons, so wrap-around cannot make the proof unsound.
* Before the first SYNC (`!armed`) any @-event sets `unk`: LATE may be set freely.
* Only the lane, `sync_fifo`, `host_spi` are verified here; `metronome_core` wiring (links, `dest`, `rx_full`
  merging) is not covered by these proofs.
* Properties use immediate assertions; they hold from cycle 1 on.

## Non-vacuity (cover)

`lane_cover` (BMC depth 40) reaches all 15 cover points: S issue, SYNC, three on-grid @ events with LATE clear,
an off-grid @ setting LATE, two ticks available, taken BR, taken DJNZ, LD/ST, DLY, SETE, 4-bit OUT, RX push, TX pop,
WAIT.T timeout, LATE set while running. `fifo_cover` (4 points, incl. tracked entry at position 3 in a full FIFO)
and `spi_cover` (3 points, incl. CS_n rising with a load outstanding) all reached.

## Teeth (`py formal/teeth.py`, 30 mutants)

Each mutant is applied to a copy of the RTL and must make its task fail (`CAUGHT`):
T1 S-bit ignores tick / tick not consumed; T2 DLY.T never sets LATE, LATE ignores pend, tick one cycle late, SYNC
phase off by one, period reload off by one, LATE not sticky, LATE never set (closed form); T3 taken BR stalls,
BR target off by one, OUT stalls on stuff bit, CALL link wrong; T4 paused lane drives outputs, SETP writes `oe`,
IN touches D0; T5 IN pushes into full FIFO, auto-pull pops empty FIFO, PSH ignores full, MTS OSR loads 9;
timer TRACK reload off by one; FIFO overwrite when full / pointer skip / level wrong on push+pop; SPI commit not
gated by load / `is_data` survives CS_n high / two commits per byte; equivalence proof (`formal/equiv`): a one-bit change in
`lane_alu`, `lane_timer` or `lane_bitio`.

## Findings

No RTL bug was found: all theorems hold on the current `src/`.
