# A Metronome lane compared with an RP2040/RP2350 PIO state machine

The competition brief says: "For inspiration, look at the PIO state machines on the RP2040 or the PRU cores on TI's Sitara parts, and consider what you'd do differently." This page covers the PIO half of that sentence (the PRU cores are not compared). This page says what a Metronome lane
takes from PIO, what it adds, and what PIO can do that a lane cannot. Every PIO statement cites the datasheet section; every
lane statement cites [ISA.md](ISA.md), [DESIGN.md](DESIGN.md) or the RTL. Where the two sources differ, ISA.md is normative.
Nothing here was measured on a PIO device: the PIO side is the datasheets only.

Sources: *RP2040 Datasheet*, chapter 3 (PIO); *RP2350 Datasheet*, chapter 11 (PIO), cited as "RP2040 §" and "RP2350 §".

## 1. Framing

A lane borrows PIO's I/O model: shift registers with autopull and autopush, FIFOs on both sides, a side-set-like clock
control on `OUT`/`IN`, a fractional timer and a `WAIT` that stalls on pins. It adds a 16-bit ALU with eight registers, a
512 x 16 memory per lane, a programmable CRC unit, a run-length counter, NRZI coding, and deadline-tagged `@` instructions with
a sticky `LATE` flag that a static checker also covers. Checking this against the sources gives four corrections.

- **The timer is not a clock divider.** PIO's divider slows the whole state machine: it redefines how many system clocks are one
  execution cycle (RP2040 §3.5.5). A lane always executes at the system clock, one instruction per cycle (ISA §1); its
  `period`/`frac` timer only gates instructions carrying `@` (ISA §3.1). Both have a 16-bit integer and 8-bit fractional part.
- **Side-set is narrower.** It is a 2-bit field on `OUT` and `IN` only, and it acts on one slot, `CK` (ISA §5.3). PIO side-set
  is up to 5 pins on any instruction (RP2040 §3.5.1).
- **Shift registers are 8 bits wide**, shift 1, 2 or 4 bits per instruction, and push or pull at 8 bits (ISA §4, §5.3, §5.4).
  PIO's are 32 bits, shift 1 to 32, with a configurable threshold (RP2040 §3.4.4, §3.4.5, §3.5.4).
- **`LATE == 0` is conditional.** It means "every `@` edge was on the grid" only for an integer period, with a `SYNC` before the
  first `@`, `MODE.TRACK` off, no timer writes after the `SYNC`, no `WAIT.T` timeout, a host that never pauses the lane (`RUN = 0`)
  after the `SYNC`, and no FIFO stall (a non-empty TX FIFO that the firmware pulls from does not run dry, the RX FIFO is not full)
  (ISA §1). The formal proofs cover those cases only ([VERIFICATION.md](VERIFICATION.md) §4 and §4a).

## 2. Feature table

| | PIO (RP2040; RP2350 where it differs) | Metronome lane |
|---|---|---|
| Instruction set | RP2040: 9 instructions, 16 bits: `JMP WAIT IN OUT PUSH PULL MOV IRQ SET` (RP2040 §3.2.1, §3.4.1). RP2350 adds `MOV` to and from the RX FIFO registers and further encodings (RP2350 §11.1.1, §11.4.8-9) | 16 opcodes, 16 bits, several with sub-opcodes; includes ALU, `LD`/`ST`, `CALL`/`RET`/`JR`, `DJNZ`, `DLY`, `SYNC` (ISA §5) |
| Instruction memory | 32 instructions per PIO block, shared by its 4 state machines, write-only from the system (RP2040 §3.2.2, §3.2.7, §3.7 `INSTR_MEM0..31`; RP2350 Fig. 47) | 512 x 16 per lane, private, holds program and data; host writes it only while the lane is idle (ISA §1, §7; `src/lane_mem.sv`) |
| State machines | 4 per block; 2 blocks (RP2040), 3 blocks = 12 (RP2350) (RP2040 §3.1; RP2350 §11.1.1) | 4 lanes, no blocks (ISA §1) |
| Registers | 2 x 32-bit scratch `X`, `Y` (RP2040 §3.2.3.4) | `r0`-`r7`, 16 bits, flags `Z`, `C`, link register (ISA §2) |
| Shift registers | OSR and ISR, 32 bits, direction set separately per register, any count 1-32; autopull/autopush threshold 1-32 (RP2040 §3.2.3, §3.4.4, §3.4.5, §3.5.4) | `osr`, `isr`, 8 bits, 1/2/4 bits per `OUT`/`IN`, one `MSB` mode bit for both directions; threshold fixed at 8, count loadable with `MTS CNT` (ISA §2, §5.2, §5.4) |
| FIFOs | 4 x 32-bit per direction, or 8 in one direction when joined (RP2040 §3.2.3.5, §3.5.3); RP2350 adds `PUT`/`GET` join modes (RP2350 §11.1.1) | 8 x 9 bits per direction, `{tag, byte}`, not joinable; a lane can feed another lane's TX FIFO (`SRC`) (ISA §4) |
| Side-set | Up to 5 pins, on every instruction, levels or directions, shares the 5-bit delay/side-set field (RP2040 §3.4.1, §3.5.1) | `side` field on `OUT`/`IN`: none / `CK=0` / `CK=1` / toggle, level of `CK` only (ISA §5.3) |
| Delay field | 0-31 idle cycles on any instruction, less the side-set bits (RP2040 §3.4.1) | None. `DLY n` is its own instruction, `n` = 1-255 cycles; `DLY.T` and `@` wait on ticks (ISA §5.6) |
| Clock divider / timer | Divides the execution clock, 1 to 65536 in steps of 1/256 (RP2040 §3.5.5) | Full-rate execution; tick timer with 16-bit `period` and 8-bit `frac`, 0 disables; per-lane; `SYNC` restarts the grid; `TRACK` re-centres it on `in0` edges (ISA §3.1) |
| IRQ flags, inter-SM sync | 8 flags visible to all SMs; `IRQ` sets/clears/waits, `WAIT irq`; relative indexing; lower 4 go to system interrupts (RP2040 §3.2.6, §3.4.9); RP2350 routes all 8 out and reaches flags of other PIO blocks (RP2350 §11.1.1, §11.4.11) | Per-lane `evt` flag, set on any lane by `CTL` or the host, consumed by `WAIT evt`, testable with `BR evt`; per-lane `irq` flag to the host IRQ pin (ISA §3, §5.1, §5.8, §7) |
| `mov` sources | `PINS X Y NULL STATUS ISR OSR`, with invert or bit-reverse, 32 bits (RP2040 §3.4.8) | `MOV rd, rs` plus `MFS` of special registers (pins, `now`, CRC halves, counts, `LR`, ...), `NOT`, `SWAP`, `REV` of the low byte (ISA §5.2, §5.7) |
| `jmp` conditions | always, `!X`, `X--`, `!Y`, `Y--`, `X!=Y`, `PIN`, `!OSRE` (RP2040 §3.4.2) | 16 conditions, invertible: `z c bd p0-p3 edge txne rxnf oe stf evt bit tag`; `DJNZ` on any register (ISA §5.1, §5.6) |
| `wait` sources | `GPIO`, `PIN`, `IRQ` with polarity (RP2040 §3.4.3); RP2350 adds a `JMP_PIN`-based source (RP2350 §11.1.1) | Any of the 16 conditions; `WAIT.T` adds a tick timeout (ISA §5.6) |
| Pin mapping | `OUT`, `SET`, `IN`, side-set each get one contiguous range (base, count) of up to 30 GPIOs; overlap allowed; highest-numbered SM wins a shared pin (RP2040 §3.2.5, §3.5.6) | 5 output slots per lane (`D0`-`D3`, `CK`) each with value and enable; a crossbar sends any slot of any lane to any of 14 output pins, with invert and open-drain; 4 inputs per lane, each from 16 sources; one source per output pin (ISA §2.1, §6) |
| Host / DMA | FIFOs raise DREQ; sustained 1 word per clock from system DMA (RP2040 §3.1, §3.2.3.5) | SPI mode 0, at most clk/8, byte per FIFO access, `IRQ` pin; no DMA (ISA §7) |
| Arithmetic | None beyond `X--`, `X!=Y`, invert, bit-reverse (RP2040 §3.4.2, §3.4.8) | 16-bit add, subtract, logic, shifts by 1, compare; no multiply or divide (ISA §5.7; DESIGN §6) |
| CRC | None in the instruction set (RP2040 §3.4) | One unit: up to 32 bits, programmable reflected polynomial, one step per single-bit `OUT`/`IN` with the `c` option; the 2- and 4-bit forms ignore it (ISA §5.3, §5.4) |
| Line coding | None in `IN`/`OUT` | Raw, inverted, NRZI, NRZ-M; differential `pair`; stuff and drop bits; run counter with `stf` condition. Coding, `pair`, CRC and run steps apply to the single-bit forms only (ISA §5.3, §5.4) |
| Timing determinism | Every instruction takes one cycle plus its delay; only explicit stalls (`WAIT`, blocking `PUSH`/`PULL`, `IRQ wait`, autopull/push on a stalled FIFO) change that (RP2040 §3.2.2, §3.2.4, §3.4.1). A fractional divider extends some division periods from n to n+1 cycles, so the jitter exists there too (RP2040 §3.5.5) | One cycle per instruction, taken branches included; exceptions `LD`/`ST` (2), `DLY`, explicit stalls (ISA §1). `@` instructions issue only on a tick of the lane timer, and the assembler's checker bounds the cycles between anchors (DESIGN §3, [ASM.md](ASM.md)) |
| Missed deadline | There is no deadline in the ISA. A FIFO stall sets a sticky `FDEBUG` flag (`TXSTALL`, `RXSTALL`) (RP2040 §3.7); other lateness is not reported | An `@` instruction that issues from a pending tick sets sticky `LATE`; the instruction still executes; `FAULT[3:0]` shows it to the host (ISA §3.1, §7; `src/lane.sv` `late`) |

## 3. Gaps: what PIO does that a lane does not, or does worse

"Brief" means the protocols in the competition brief (UART, SPI, I2C; stretch goals low-speed USB and 10 Mbit Ethernet; JTAG,
SWD, PS/2, CAN as further ideas). "Used" means a firmware file in `fw/` exists and passes its tests (README, Protocols).

| Gap | Matters for the brief? | Workaround in lane firmware |
|---|---|---|
| **Side-set on several pins or on any instruction.** A lane's side-set moves only `CK`, only on `OUT`/`IN`. | Rarely. SPI, JTAG and bridge firmware use `side=` for the clock (`fw/bridge_spi_tx.asm`, `fw/jtag.asm`). | `SETP`/`SETE` change up to five slots in one instruction but cannot also shift data. Wide `OUT` (2 or 4 bits) and `pair` write several slots with the shift (ISA §5.3, §5.5). |
| **Side-set on pin directions.** | I2C and PS/2 need open-drain behaviour. | `SETE` sets output enables; the pin config can make a `uio` pin open-drain; neither runs in the same cycle as a shift (ISA §5.5, §6; `fw/ps2_host.asm` header). |
| **`mov` with invert / bit-reverse on 32 bits.** `REV` handles the low byte only. | Little. CRC results of MSB-first protocols are read bit-reversed, 8 bits per `REV`. | `NOT` and `REV` on the ALU, `OUT`/`IN` inversion code, `MODE.MSB`, per-pin invert in the crossbar (ISA §5.3, §5.7, §6). |
| **IRQ rendezvous between state machines.** No set-and-wait-for-clear, no relative index, no cross-block flags; four flags, one per lane. | Only for multi-lane designs; the repo uses lane-to-lane FIFO links (`eth_rx` feeding `eth_rx_buf`, README) rather than `evt`. | `CTL` sets `evt` on any lane; `WAIT evt` consumes it (ISA §5.6, §5.8). |
| **`exec` from the FIFO or a register (`OUT EXEC`, `MOV EXEC`) and forced instructions.** | Not needed by `fw/`. | `JR rd` jumps through a register and firmware dispatches on FIFO bytes (`fw/can.asm` FIFO protocol). The ISA lets a lane `ST` into its own program memory (DESIGN §9), but no firmware here relies on that, and it is not an equivalent: it costs the `ST` cycles and a jump. |
| **FIFO joining to 8 deep, and 32-bit entries.** Lane FIFOs are 8 deep in each direction but 8 data bits wide: 8 bytes per direction, against 16 (or 32 joined) for PIO. | Yes for CAN frames of 8 data bytes plus header, and for bulk data. | `fw/can.asm` pops frames in pieces between ticks; `SRC` links route a receiver into a second lane that buffers in its 512-word memory (`fw/eth_rx_buf.asm`, DESIGN §5). |
| **FIFO-level status (`mov x, status`).** Lane conditions are only `txne` and `rxnf`. | No firmware uses a level. | Pop and count; the host can read `LEVEL` (ISA §5.1, §7). |
| **Input synchroniser bypass.** Every lane input goes through a two-flop synchroniser (ISA §2.1). | No: it is a fixed latency, and the Ethernet receiver runs at 6 cycles per bit with it. | None needed. |
| **Clock-divider scope.** A lane cannot slow its own instruction rate; only `@` instructions wait for ticks. Fractional periods give intervals of `period` or `period+1` cycles (DESIGN §3), and the `LATE` proof excludes `FRAC != 0`. | Matters for baud rates that need a fractional divisor: the proof does not cover them. | Choose integer periods, or accept that the grid guarantee is empirical there (ISA §1). |
| **Shift counts and thresholds of 1-32 bits.** A lane shifts 1, 2 or 4 bits and pushes at 8. | Not for the byte-oriented protocols in `fw/`; USB's CRC-5 and CRC-16 run in the CRC unit, not the shifters. | `MTS CNT` presets the counts; the CRC unit holds up to 32 bits (ISA §5.2, §5.4). |
| **Independent shift direction for `OSR` and `ISR`.** One `MSB` bit covers both. | Rarely. | `REV`, or bit-wise firmware. |
| **Zero-overhead program wrap.** A lane has no wrap register; a loop back is an instruction (a taken branch still takes one cycle, ISA §1), PIO wraps for free (RP2040 §3.5.2). | A branch takes a slot in the bit loop at the highest bit rates. | Unrolling. `fw/eth_rx.asm` keeps two copies of its hunt loop so that the closing jump does not move the sample point (its header). |
| **Number of state machines.** 4 against 8 (RP2040) or 12 (RP2350). | Yes for concurrency: Ethernet RX uses two lanes, and four unrelated protocols at once are not tested (README.md, the sentence after the Demos table). | None; this is a hard limit. |
| **Pins per machine.** A lane has 4 data slots plus `CK` and 4 inputs; PIO machines map up to 30-32 pins to `OUT` and `IN` (RP2040 §3.5.6). | Not for serial protocols; parallel buses (8080/6800 are PIO examples, RP2040 §3.1) are out of reach. | Quad-SPI uses the 4-bit `OUT`/`IN` (`fw/qspi_read.asm`). |
| **DMA and host bandwidth.** SPI at clk/8, one byte per access (ISA §7). | Yes for sustained high-rate traffic through the host. | Buffering in lane memory; the Ethernet receiver stores frames on-chip before the host reads them. |

Mapping differs in a direction that favours the lane: any slot can reach any pin with no contiguity rule (ISA §6), whereas PIO
needs one base per function (RP2040 §3.5.6). Per-pin output enable and open drain are in the crossbar, not in the instruction.

## 4. Built into a lane, not into PIO's instruction set

PIO has no CRC unit, no run-length counter, no line coding and no data memory beyond `X`, `Y` and the FIFOs (RP2040 §3.2.1,
§3.4; RP2350 adds random access to the RX FIFO storage registers, RP2350 §11.1.1). Counters can be built from `JMP X--`, so some of this can be written in PIO instructions; whether it fits in 32
shared instructions and in the cycle budget is not something this page claims. In a lane these are single-instruction options
or ordinary memory, shown by the firmware here:

- **USB low speed** (`fw/usb_ls_device.asm`). One lane holds the whole device: NRZI decode, destuffing, CRC-5 and CRC-16, address
  match, control endpoint, descriptors and request table in its own 512 words (memory map in the file header). The receive
  sample is one instruction, `@in i0, nrzi, crc, run`, and the transmit side uses `@stuff` and `@out d0, nrzi, pair, crc, run`
  with the differential pair written by `pair`. `MODE.TRACK` re-centres the sample point on every `D+` edge. Descriptors need
  memory that PIO does not have.
- **CAN** (`fw/can.asm`). Destuffing with `MODE.SAME`, `RUNN=5` and `drop`; CRC-15 in the reflected unit; the transmit side reads
  back each bit at about 3/8 of the bit time to detect lost arbitration, and keeps receiving the winning frame. The header
  documents limits: no retry after ACK or bit errors, and no check of the reserved IDs.
- **Ethernet** (`fw/eth_rx.asm`, `fw/eth_tx.asm`). CRC-32 with polynomial `0xEDB88320` is loaded into the unit. The receiver steps it on
  every `IN` with `crc` and compares the residue; the transmitter steps it while collecting the frame and appends the FCS (`fw/eth_tx.asm` header). Receive
  uses two lanes, joined by a FIFO link, because the receiver has no spare cycles to store the frame at 6 cycles per bit.

## 5. Determinism and the checker

**PIO.** Time in a PIO program is a count: one cycle per instruction plus the delay field, scaled by the divider, with stalls
only where the instruction set says (RP2040 §3.2.2, §3.2.4). There is nothing to analyse beyond counting the path between two
pin changes (with a fractional divider, intervals of n or n+1 system-clock cycles, RP2040 §3.5.5), and PIO has no feature to state a target. The programmer chooses delays by hand.

**Lane.** The timing is still one cycle per instruction, but the model has more state: the tick timer and its `pend` bit,
`SYNC`, fractional periods, `TRACK` (an external edge moves the grid), `WAIT.T` timeouts, two-cycle `LD`/`ST`, `DLY`, and
FIFO or shifter stalls that depend on outside data (ISA §3, §3.1). The assembler's checker (`sw/metronome/timing.py`,
[ASM.md](ASM.md)) computes the worst-case cycles between anchors and compares them with a declared `.period`. It assumes FIFOs do not stall (listed as
assumptions in its output), and `.bound` and `.targets` are claims by the author of the firmware ([VERIFICATION.md](VERIFICATION.md)).
Because of that, the guarantee has two layers:

- **Soundness tests of the checker** (`sw/tests/test_timing_soundness.py`): random assembly programs, plus deterministic
  `wait.t` shapes, run on the cycle-accurate golden model. The property is that if the checker reports no error and no
  warning, `LATE` stays 0. 1500 random programs per run by default (`TIMING_PROP_N`). This is a test, not a proof.
- **Formal proofs of the RTL** (`formal/*.sby`): an `@` instruction issues only on a tick and consumes exactly one
  (`lane_grid`); if `LATE` is clear every `@` was on its grid slot, and `LATE` is set for no other reason (`lane_late`), under the
  conditions in section 1 above; `lane_latek` checks the same direction for a closed-form schedule but is bounded to 24 cycles
  ([VERIFICATION.md](VERIFICATION.md) §4). A separate per-firmware proof (`scripts/formal_late.py`, [VERIFICATION.md](VERIFICATION.md) §4a)
  shows for the listed firmware that `LATE` is never set, under three further assumptions: the host never pauses the lane
  (`RUN = 0`) after the `SYNC`, a non-empty TX FIFO that the firmware pulls from does not run dry, and the RX FIFO is never full.

Outside those conditions `LATE` still reports a missed deadline, but `LATE == 0` is not proved to mean "on the grid", and
timeouts and FIFO stalls are outside the static check ([VERIFICATION.md](VERIFICATION.md), "What is NOT verified").
