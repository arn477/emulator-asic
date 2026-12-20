# Metronome architecture and instruction set

This is the normative specification. The RTL, the golden model, the assembler and
the tests are all written against this file. If they disagree with it, they are wrong.

## 1. Overview

Metronome has four identical **lanes**. A lane is a small 16-bit CPU with its own
512 x 16 memory (program and data), bit shifters, a CRC unit, a run-length counter,
a fractional tick timer and a pair of 8-entry FIFOs. A pin crossbar connects any lane
to any protocol pin. A host loads programs and moves data over SPI.

Two rules define the timing:

1. **Every instruction takes exactly one cycle**, taken branches included. The only
   exceptions are `LD`/`ST` (two cycles), `DLY`, and instructions that explicitly wait.
2. **Deadlines are part of the instruction set.** Any instruction prefixed with `@`
   executes exactly on a tick of the lane's timer. If the program gets there too late,
   the hardware sets the sticky `LATE` flag. So `LATE == 0` means every `@` edge was
   on the grid, under conditions: an integer tick period (`FRAC == 0`), a `SYNC` before the first
   `@`, `MODE.TRACK` off, no write to `PERIOD`/`FRAC`/`MODE` after the `SYNC`, no `WAIT.T`
   timeout (it consumes a tick without setting `LATE`), the host never pauses the lane (`RUN = 0`)
   after the `SYNC`, and no FIFO stall (a non-empty TX FIFO that the firmware pulls from does not
   run dry, the RX FIFO is not full). The formal proofs cover exactly these
   cases (docs/VERIFICATION.md, section 4 and 4a); outside them `LATE` is still set by a missed
   deadline, but `LATE == 0` is not proved to mean "on the grid".

All arithmetic is unsigned and wraps. "mod 512" applies to all memory addresses.

## 2. Lane state

| Name | Bits | Reset | Meaning |
|---|---|---|---|
| `pc` | 9 | 0 | address of current instruction |
| `r0`-`r7` | 16 each | 0 | general registers |
| `Z`, `C` | 1 each | 0 | flags |
| `lr` | 9 | 0 | link register |
| `osr`,`ocnt`,`otag` | 8,4,1 | 0 | output shift register, bits left, tag of the loaded byte |
| `isr`,`icnt` | 8,4 | 0 | input shift register, bits collected |
| `bit` | 1 | 0 | last bit shifted by `IN`/`OUT` (logical value) |
| `lvl` | 1 | 0 | last raw pin level sampled by `IN` (for NRZI) |
| `run` | 3 | 0 | run-length counter, saturates at 7 |
| `crc`,`poly` | 32,32 | 0 | CRC register and reflected polynomial |
| `out`,`oe` | 5,5 | 0 | output slots D0..D3 (bits 0-3) and CK (bit 4): value and enable |
| `period`,`frac` | 16,8 | 0 | tick period in cycles, plus frac/256 cycle |
| `tcnt`,`acc`,`pend` | 16,8,1 | 0 | timer counter, fraction accumulator, tick pending |
| `mode` | 8 | 0 | see 5.2 |
| `dact`,`dcnt` | 1,8 | 0 | `DLY` in progress, remaining |
| `late`,`irq`,`evt`,`halted` | 1 each | 0 | sticky flags |
| `now` | 16 | 0 | free-running cycle counter |

### 2.1 Input view

Each lane has four inputs `in0..in3`. Each selects one of 16 sources. All pins pass
through a two-flop synchroniser. `edge` is true in a cycle where `in0` differs from its
value in the previous cycle (`in0_prev` updates every clock, also when the lane is stopped).

## 3. Execution model

A lane is in one of these states:

- `IDLE`: not running. The host may access its memory.
- `FETCH`: one cycle, reads `mem[pc]`. Next state `EXEC`.
- `EXEC`: the instruction at `pc` is visible and is evaluated every cycle until it
  **issues**. On issue all its effects happen at the end of that cycle.
- `MEM2`: second cycle of `LD`/`ST`. A load writes `rd` at the end of this cycle. Next state `EXEC`
  (the next instruction is fetched during `MEM2`).

`go = run && !halted`. From `IDLE`, go to `FETCH` when `go`. In `EXEC` when `go` is false, nothing issues and
the lane goes to `IDLE`. `FETCH` and `MEM2` always complete.

The timer, the `now` counter and the automatic pull (section 4) operate in every cycle in which
`go` is true, whatever the state.

An instruction issues in an `EXEC` cycle when `go` is true and all of these hold:

- its own stall condition is clear (see each instruction), and
- if its `S` bit is set and it is not `BR` or `DLY`: `tick || pend`.

### 3.1 Timer

Evaluated each cycle while `go`. `tick = (period != 0) && (tcnt == 0)`.

`consume` is true when an instruction with effective `S` issues, when `DLY` in tick mode counts a tick, or
when `WAIT` with `T` ends by timeout.

Next-state, in priority order:

1. `SYNC` issues: `tcnt = max(phase,1) - 1`, `acc = 0`, `pend = 0`.
2. else if `mode.TRACK && edge && period != 0`: `tcnt = max(period>>1,1) - 1`, `acc = 0`.
3. else if `tick`: `{carry,acc} = acc + frac`; `tcnt = period - 1 + carry`.
4. else if `period != 0`: `tcnt = tcnt - 1`.

Whenever case 1 does not apply (also while `period == 0`): `pend = consume ? (pend && tick) : (pend || tick)`.

`late` is set when `consume && pend` (using the old `pend`), except for a `WAIT.T` timeout. This applies even when the
issuing instruction is an `@SYNC`.

So a `SYNC` issued in cycle *n* gives the next tick in cycle *n + phase*.
All rules use the *old* `period`/`frac`/`mode` in the cycle an `MTS` writes them.

## 4. FIFOs

Names are from the pin side, as in the RP2040: the **TX FIFO** carries host-to-lane data and the
**RX FIFO** carries lane-to-host data. Each is 8 deep and 9 bits wide: `{tag, data[7:0]}`. The tag is
free for firmware. By convention it marks the last byte of a frame.

Full/empty use the registered level: a push into a full FIFO stalls even if a pop happens in the same cycle, and an
entry pushed in cycle *n* can be popped from cycle *n+1*.

**Links.** Register `SRC` can feed a lane's TX FIFO from another lane instead of the host. A lane selected
as a source by one or more lanes pushes to all of those TX FIFOs instead of its own RX FIFO. `rxfull` for that lane
is then true when any destination is full.

**Automatic pull.** In any `go` cycle where `mode.APULL && ocnt == 0 && !otag && TX FIFO not empty`, and
the lane is not in `EXEC` with a `PULL`, `POP` or `MTS OSR` instruction, the lane pops an entry: `osr = data`,
`ocnt = 8`, `otag = tag`. A byte with its tag set therefore stops automatic pulling after it. An explicit `PULL` restarts it.
(If that cycle is also issuing `MTS CNT`, the pull wins for `ocnt`; `icnt` and `run` are still written.)

## 5. Instructions

`[15:12]` is the opcode. `[11]` is `S` (the `@` prefix) except where noted. Unused fields must be zero and are ignored.

<!-- BEGIN GENERATED: insns -->
| Op | Mnemonic | [11] | [10:0] |
|---|---|---|---|
| 0 | `OUT` | S | `side[10:9] c[8] r[7] code[6:5] p[4] slot[3:2] w[1:0]` |
| 1 | `IN` | S | `side[10:9] c[8] r[7] code[6:5] 0[4] slot[3:2] w[1:0]` |
| 2 | `SETP`/`SETE` | S | `e[10] mask[9:5] val[4:0]` |
| 3 | `WAIT` | S | `0[10:6] t[5] cond[4:0]` |
| 4 | `BR` | off[6] | `off[5:0] -> [10:5], cond[4:0]` (signed 7-bit offset in [11:5]) |
| 5 | `JMP` group | S | `k[10:9] addr[8:0]` |
| 6 | `DJNZ` | S | `rd[10:8] off[7:0]` (signed) |
| 7 | `LDI` | S | `rd[10:8] imm[7:0]` |
| 8 | `LDIH` | S | `rd[10:8] imm[7:0]` |
| 9 | `ADDI` | S | `rd[10:8] imm[7:0]` (signed) |
| 10 | `CMPI` | S | `rd[10:8] imm[7:0]` (zero-extended) |
| 11 | `ALU` | S | `0[10] fn[9:6] rd[5:3] rs[2:0]` |
| 12 | `LD`/`ST` | S | `st[10] rd[9:7] rs[6:4] imm[3:0]` |
| 13 | `MFS`/`MTS` | S | `to[10] r[9:7] 0[6:4] sreg[3:0]` |
| 14 | misc | S | `sub[10:8] arg[7:0]` |
| 15 | `DLY` | ignored | `0[10:9] t[8] n[7:0]` |
<!-- END GENERATED: insns -->

Unless stated otherwise, the next `pc` is `pc + 1`.

### 5.1 Conditions (`cond[4]` inverts, `cond[3:0]` selects)

| # | Name | True when |
|---|---|---|
| 0 | `al` | always |
| 1 | `z` | `Z` |
| 2 | `c` | `C` |
| 3 | `bd` | byte done: `icnt == 0` |
| 4-7 | `p0`-`p3` | `in0`-`in3` is high |
| 8 | `edge` | `edge` |
| 9 | `txne` | TX FIFO not empty |
| 10 | `rxnf` | `rxfull` is false |
| 11 | `oe` | out of data: `ocnt == 0 && !(mode.APULL && !otag && TX FIFO not empty)` |
| 12 | `stf` | `run == mode.RUNN` |
| 13 | `evt` | `evt` |
| 14 | `bit` | `bit` |
| 15 | `tag` | `otag` |

### 5.2 Special registers

| # | Name | Read | Write |
|---|---|---|---|
| 0 | `PERIOD` | period | period |
| 1 | `FRAC` | frac | frac = r[7:0] |
| 2 | `MODE` | mode | mode = r[7:0] |
| 3 / 4 | `CRCL` / `CRCH` | crc low / high half | that half |
| 5 / 6 | `POLYL` / `POLYH` | poly low / high half | that half |
| 7 | `LR` | lr | lr = r[8:0] |
| 8 | `OSR` | osr | osr = r[7:0], ocnt = 8, otag = r[8] |
| 9 | `ISR` | isr | isr = r[7:0] (icnt unchanged) |
| 10 | `NOW` | now | no effect |
| 11 | `PINS` | `{00, oe[4:0], out[4:0], in3..in0}` | no effect |
| 12 | `CNT` | `{00000, run, icnt, ocnt}` | ocnt = r[3:0], icnt = r[7:4], run = r[10:8] |
| 13 | `STAT` | `{0..., late, lane[1:0]}` | no effect |
| 14, 15 | - | 0 | no effect |

`MODE`: bit 0 `MSB` (both shifters MSB first), 1 `APULL`, 2 `APUSH`, 3 `TRACK` (re-centre the timer on every
`in0` edge, a one-bit clock recovery loop), 4 `SAME` (run counter counts equal bits instead of ones), 7:5 `RUNN`.

### 5.3 OUT

Stalls while `w != 3 && ocnt == 0`.

`w`: 0 = one bit, 1 = two bits, 2 = four bits, 3 = **stuff**: send the single bit `!bit` without touching `osr`/`ocnt`.

Take `n` = 1, 2 or 4 bits from `osr`. LSB first: `d = osr[n-1:0]`, then `osr >>= n`. MSB first:
`d = osr[7:8-n]`, then `osr <<= n` (zero fill). `ocnt = ocnt <= n ? 0 : ocnt - n`.

Single-bit forms (`w` 0 or 3), with `b` the bit and `cur = out[slot]`:

- level `v`: code 0 `b`; 1 `!b`; 2 NRZI `b ? cur : !cur`; 3 NRZ-M `b ? !cur : cur`.
- `out[slot] = v`. If `p`: also `out[slot ^ 1] = !v` (differential pair).
- `bit = b`. If `c`: CRC step with `b`. If `r`: run step with `b`.

Wide forms (`w` 1 or 2): `out[n-1:0] = d` (inverted if code is 1, otherwise as is). `slot`, `p`, `c`, `r` are ignored.
`bit = d[0]` (before inversion).

`side` acts on `CK` at the same time: 0 none, 1 `CK = 0`, 2 `CK = 1`, 3 toggle.

### 5.4 IN

`w`: 0 = one bit, 1 = two, 2 = four, 3 = **drop**: sample one bit and update `bit`, `lvl`, `run`, `crc` but do not shift it in.

Stalls while `w != 3 && mode.APUSH && icnt + n >= 8 && rxfull`.

Single-bit forms, with `x = in[slot]`: code 0 `b = x`; 1 `!x`; 2 NRZI `x == lvl`; 3 `x != lvl`. Then `lvl = x`, `bit = b`, optional CRC and run steps.
Wide forms: `d = in[n-1:0]` (inverted if code is 1), `bit = d[0]`, `lvl` unchanged, `c`/`r` ignored.

Shift: LSB first `isr = {d, isr[7:n]}`; MSB first `isr = {isr[7-n:0], d}`. If `icnt + n >= 8` then `icnt = 0`, and if
`mode.APUSH` the new `isr` value is pushed with tag 0. Otherwise `icnt += n`. `side` works as in `OUT`.

**CRC step**: `fb = crc[0] ^ b; crc = (crc >> 1) ^ (fb ? poly : 0)`. The register is always the reflected form, so
MSB-first protocols use the bit-reversed polynomial and read the result bit-reversed. Any width up to 32 works.

**Run step**: if `mode.SAME`: `run = (b == old bit) ? min(run+1, 7) : 1`; else `run = b ? min(run+1, 7) : 0`.

### 5.5 Pins

`SETP`: for each set bit in `mask`, `out[i] = val[i]`. `SETE` (`e`=1): same for `oe`. `TGL mask` (misc 1): inverts `out[i]`.

### 5.6 Control flow

- `WAIT cond`: issues when the condition holds. If `cond[3:0]` is `evt` and not inverted, issuing clears `evt`.
- `WAIT.T cond` (`t`=1 and `S`=0; `t` is ignored when `S`=1): also issues when `tick || pend`. Condition true: `Z = 0`,
  nothing consumed. Otherwise (timeout): `Z = 1` and the tick is consumed. `Z` is unchanged by plain `WAIT`.
- `BR cond, off`: `pc = cond ? pc + off : pc + 1`. The offset is relative to the `BR` itself.
- `JMP` (k=0): `pc = addr`. `CALL` (k=1): `lr = pc + 1; pc = addr`. `RET` (k=2): `pc = lr`. `JR` (k=3): `pc = r[addr[2:0]]`.
- `DJNZ rd, off`: `rd = rd - 1`; branch if the new value is not zero. Flags unchanged.
- `DLY n`: takes `max(n,1)` cycles. `DLY.T n` (`t`=1): ends on the `max(n,1)`-th consumed tick, the same as that many `@NOP`s.
  First `EXEC` cycle (`dact`=0) uses `left = max(n,1)`, later cycles use `left = dcnt`. If this cycle counts (always, or when
  `tick || pend` in tick mode) then `left -= 1`. If `left == 0` it issues and `dact = 0`. Otherwise `dact = 1, dcnt = left`.

### 5.7 Data

- `LDI rd, imm`: `rd = imm`. `LDIH rd, imm`: `rd[15:8] = imm`. `MFS`, `LD`, `POP`: none of these change flags.
- `ADDI`: `rd += sext(imm)`, sets `Z`, and `C` = carry out of `rd + sext16(imm)`.
- `CMPI`: compares `rd` with `imm`: `Z = (rd == imm)`, `C = (rd >= imm)`.
- `ALU` (all set `Z` from the 16-bit result; `C` only where given):

| fn | Name | Result | C |
|---|---|---|---|
| 0 | `MOV` | `rs` | - |
| 1 | `ADD` | `rd + rs` | carry |
| 2 | `SUB` | `rd - rs` | `rd >= rs` |
| 3 | `AND` | `rd & rs` | - |
| 4 | `OR` | `rd \| rs` | - |
| 5 | `XOR` | `rd ^ rs` | - |
| 6 | `CMP` | `rd - rs`, not written | `rd >= rs` |
| 7 | `TST` | `rd & rs`, not written | - |
| 8 | `SHL` | `rs << 1` | `rs[15]` |
| 9 | `SHR` | `rs >> 1` | `rs[0]` |
| 10 | `SHLB` | `(rs << 1) \| bit` | `rs[15]` |
| 11 | `NOT` | `~rs` | - |
| 12 | `SWAP` | `{rs[7:0], rs[15:8]}` | - |
| 13 | `REV` | `{8'0, bit-reversed rs[7:0]}` | - |
| 14, 15 | reserved | no effect, flags unchanged | - |

- `LD rd, [rs+imm]`, `ST rd, [rs+imm]`: address `(rs + imm) mod 512`, 16-bit words, two cycles.
  The data access is the first cycle: `ST` writes memory at its end, so the fetch in `MEM2` already sees the new word.

### 5.8 Misc (op 14)

| sub | Name | Effect |
|---|---|---|
| 0 | `NOP` | none |
| 1 | `TGL` | `arg[4:0]` mask |
| 2 | `PULL` | stall while TX empty; pop: `osr = data, ocnt = 8, otag = tag` |
| 3 | `PUSH` | stall while `rxfull`; push `{arg[0], isr}`, `icnt = 0` |
| 4 | `POP` | stall while TX empty; `r[arg[2:0]] = {0, tag, data}` |
| 5 | `PSH` | stall while `rxfull`; push `r[arg[2:0]][8:0]` |
| 6 | `SYNC` | `arg[7]`=0: phase = `arg[6:0]`. `arg[7]`=1: phase = `(period * (arg[1:0]+1)) >> 2` |
| 7 | `CTL` | any of: `[3:0]` set `evt` of lanes 0-3, `[4]` set `irq`, `[5]` `isr=0, icnt=0, run=0`, `[6]` `crc = FFFFFFFF`, `[7]` halt |

`evt`: setting (by any lane or the host) wins over clearing in the same cycle. After `CTL` with halt, `pc` points to the next
instruction and the lane stays stopped until the host resets it.

## 6. Pins

| Pin | Use |
|---|---|
| `ui_in[0]` `ui_in[1]` `ui_in[2]` | host SPI `SCK`, `MOSI`, `CS_n` |
| `uo_out[0]` `uo_out[1]` | host SPI `MISO`, `IRQ` (active high) |
| `ui_in[3..7]` | protocol inputs |
| `uo_out[2..7]` | protocol outputs |
| `uio[0..7]` | protocol bidirectional |

Lane input sources: 0-7 = `uio[0..7]`, 8-12 = `ui_in[3..7]`, 13 = constant 0, 14 = constant 1, 15 = constant 0.

Output pin config byte: `[4:0]` source `{lane[1:0], slot[2:0]}` (slot 0-3 = D0-D3, 4 = CK, 5-7 = constant 0 with `oe` on),
`[5]` invert, `[6]` open drain, `[7]` enable. With `v = out[slot] ^ invert`:

- `uo` pin: `enable ? v : 0`.
- `uio` pin, push-pull: value `v`, output enable = `enable && oe[slot]`.
- `uio` pin, open drain: value 0, output enable = `enable && oe[slot] && !v`.

All pin outputs are registered: an `OUT` issued in cycle *n* changes the pad after the clock edge that ends cycle *n+1*.
An input level present at the clock edge that starts cycle *n* is visible to instructions in cycle *n+1*.

## 7. Host interface

SPI mode 0, MSB first, `SCK` at most clk/8. `CS_n` low frames a transaction. First byte: `{write, addr[6:0]}`.

- Write: each following byte is written; the address increments after each byte, except for `0x0B` and `0x10-0x1F`.
- Read: one dummy byte, then data bytes, with the same increment rule.

<!-- BEGIN GENERATED: regs -->
| Addr | Name | Access |
|---|---|---|
| 0x00 | `ID` | R: 0x4D |
| 0x01 | `VERSION` | R: 0x01 |
| 0x02 | `RUN` | RW: `[3:0]` run per lane |
| 0x03 | `LRST` | W: `[3:0]` reset lanes (all lane state, both its FIFOs; not memory). Acts for one cycle, in which the lane executes nothing: no event, push or store reaches memory or another lane |
| 0x04 | `FAULT` | R: `[3:0]` late, `[7:4]` host wrote to a full TX FIFO. Write 1 to clear |
| 0x05 | `IRQ` | R: `[3:0]` irq. Write 1 to clear |
| 0x06 | `EVT` | W: `[3:0]` set `evt`. R: `evt` |
| 0x07 | `IRQEN` | RW: `[3:0]` enable irq, `[7:4]` enable "RX FIFO not empty" |
| 0x08 | `MEMLANE` | RW: `[1:0]` |
| 0x09 / 0x0A | `MEMADRL` / `MEMADRH` | RW: word address `[7:0]` / `[8]`. Writing either restarts at the low byte |
| 0x0B | `MEMDATA` | RW: low byte then high byte, then the address increments. Only valid while that lane is `IDLE` |
| 0x0C / 0x0D | `SRC` | RW: lane 0 `[2:0]`, lane 1 `[6:4]` / lanes 2, 3. 0-3 = host, 4+k = lane k |
| 0x0E | `STATE` | R: `[3:0]` halted, `[7:4]` idle |
| 0x10+4n | `DATA` n | W: push `{0, byte}` to TX FIFO n. R: pop RX FIFO n (0 if empty) |
| 0x11+4n | `DATAT` n | W: push `{1, byte}`. R: tag of the RX head entry in bit 0, without popping |
| 0x12+4n | `LEVEL` n | R: `[3:0]` TX level, `[7:4]` RX level |
| 0x13+4n | `PC` n | R: `pc[7:0]` |
| 0x20-0x27 | `UIOCFG` | RW: output config of `uio[0..7]` |
| 0x2A-0x2F | `UOCFG` | RW: output config of `uo[2..7]` |
| 0x30+2n | `INSEL` n | RW: `in0` `[3:0]`, `in1` `[7:4]` |
| 0x31+2n | `INSEL` n | RW: `in2` `[3:0]`, `in3` `[7:4]` |
<!-- END GENERATED: regs -->

`IRQ` pin = OR of (`irq & IRQEN[3:0]`) and (`RX not empty & IRQEN[7:4]`). A lane linked to another lane's FIFO never
fills its own RX FIFO. After reset all registers are 0, so all protocol pins are undriven.
If a lane sets `late` or `irq` in the cycle the host clears it, setting wins.
