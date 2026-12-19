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

- **Lane** (`src/lane.sv`, about 660 non-blank lines): a 16-bit CPU with 8 registers, a 9-bit program counter and a 512 x 16 memory shared
  between program and data. Around the CPU: an 8-bit output shift register (`osr`) and input shift register (`isr`), a CRC
  unit with a 32-bit register and a programmable 32-bit reflected polynomial, a 3-bit run-length counter, a tick timer, a
  free-running cycle counter (`now`), and 5 output slots (D0..D3 and CK) each with a value and an output enable.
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

**Every instruction takes one cycle.** `lane.sv` executes from the memory output directly. In the cycle an instruction
issues, the address of the next instruction (`pc + 1` or the branch target) is already presented to the memory, so the
next word is available in the following cycle. A taken branch therefore costs nothing. The exceptions are the ones in
[ISA.md](ISA.md) section 1: `LD`/`ST` use the memory port for their data access and take a second cycle (`MEM2`), `DLY` waits by
definition, and an instruction that depends on a FIFO or shifter state stalls until that state allows it. Starting a
lane costs one `FETCH` cycle.

This costs something: there is no instruction register pipeline to hide memory latency, so the memory read path and the
decode share one clock period. At 60 MHz (16.6 ns) the synthesis estimate says the logic fits with margin
(see section 8), but that is a pre-layout number.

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

These are from `scripts/synth.sh` (yosys + ABC on the IHP SG13CMOS5L library; output in `build/syn/`), not from place
and route:

- Slow corner (1.08 V, 125 C), ABC target 9000 ps: ABC reports a critical path of 7497.68 ps in its log. This has no
  wire load, ignores SRAM timing and is not an STA result.
- Standard-cell area 287919.95 um2, about 40 % of it sequential. 2383 flip-flops (`dfrbpq_1`), 19302 cells in total
  including the 8 SRAM instances (which the tool reports as unknown area).
- SRAM macros: 8 x 236.8 x 118.78 um = 0.225 mm2. Die: 1724.16 x 710.64 um = 1.225 mm2. Cells plus macros are therefore
  about 0.51 mm2 before routing space and utilisation margins.

Place and route has not been run, so there is no post-layout area or timing yet.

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

TODO (repository owner): describe your own contribution to the design decisions in this document, if any.
