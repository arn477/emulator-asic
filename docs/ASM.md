# Assembler syntax

`python -m metronome.asm fw/x.asm -o x.hex` (run from `sw/`, or with `PYTHONPATH=sw`). One file is the program for one lane.

- Comments start with `;` or `//`. Labels are `name:`. Case-insensitive mnemonics and registers; labels and constants are case-sensitive.
- Numbers: decimal, `0x`, `0b`. Constant expressions allow `+ - * / % << >> & | ^ ~ ( )` and names; `/` is integer division.
- A leading `@` on an instruction sets its `S` bit, e.g. `@out d0`. Error on `br`, `dly` and `wait.t`.

Directives:

| Directive | Meaning |
|---|---|
| `.equ NAME expr` | constant. Overridable from the command line / API (`defines`) |
| `.org expr` | set the address |
| `.word expr, ...` | 16-bit data words |
| `.byte expr, "text", ...` | bytes packed low byte first, padded with 0 to a word |
| `.period expr` | tells the timing checker the tick period (integer cycles) from here on, until the next `.period`. Emits nothing |
| `.targets l1, l2, ...` | next instruction must be a `jr` or a `ret`: the labels it can reach (see the timing checker) |
| `.bound N` | next instruction must be a `br`, `djnz` or `jmp`: its taken edge is followed at most N times between two anchors (bounds an anchor-free loop) |

Instructions:

```
out  d0 [, opts]          opts: side=0|1|t  crc  run  inv|nrzi|nrzm  pair
out2 | out4 [, opts]      opts: side=..  inv
stuff d0 [, opts]         like out with w=3
in   i0 [, opts]          opts: side=0|1|t  crc  run  inv|nrzi|nrzm
in2  | in4 [, opts]       opts: side=..  inv
drop i0 [, opts]          like in with w=3
setp d0=1, d1=0, ck=1     any subset of d0..d3, ck. Also: setp mask, val (numbers)
sete d0=1, ck=0           same for output enables
tgl  d0, d1               or: tgl mask
wait cond                 wait.t cond = with tick timeout
br   cond, label          conditions from the ISA table; "!" inverts: br !oe, loop
jmp label / call label / ret / jr r3
djnz r0, label
ldi  r0, 0..255           ldih r0, 0..255
li   r0, expr             pseudo: 16-bit load. Emits ldi, plus ldih when the value > 255
addi r0, -128..127        cmpi r0, 0..255
mov add sub and or xor cmp tst shl shr shlb not swap rev    rd, rs    (one-operand form: shl r0 = shl r0, r0)
ld   r0, [r1+3]           st r0, [r1]       (offset 0..15)
mfs  r0, period           mts period, r0    (destination first)
nop / pull / push / push tag / pop r0 / psh r0
sync 40                   phase in cycles 0..127
sync 1/4 | 1/2 | 3/4 | 1/1     phase as a fraction of the period
ctl  evt0, evt3, irq, clr, crcinit, halt      any subset. Aliases: halt = ctl halt ; sev 1 = ctl evt1
dly  n                    n cycles 0..255    dly.t n = n ticks
lea  r0, label            pseudo, same as li with the label address (always ldi + ldih)
```

Branch offsets out of range are an error, and so is a target outside the program space (`br al, 5+512` is rejected, it does not wrap to 5). `br` is +-64 words, `djnz` +-128.

## Command line

```
python -m metronome.asm fw/x.asm [-o x.hex] [-D NAME=VAL] [--list] [--timing] [--strict] [--force]
```

Warnings, notes, assumptions and a one-line summary go to stderr on every run, for example
`fw/can.asm: timing: 17 @ instruction(s) checked, 0 error(s), 0 warning(s); 9 assumption(s) listed above`; with warnings it ends in
`timing not proven for 0x055, 0x061, ...`. `--timing` also prints the per-`@` slack and path report to stdout.

| Exit code | Meaning |
|---|---|
| 0 | assembled, no timing error (warnings may exist). With `--force`: output written although the check failed |
| 1 | timing error (negative slack); with `--strict` also any warning. No output is written unless `--force` |
| 2 | usage, I/O or assembly error (syntax, range, undefined symbol, bad directive) |

`--strict` turns every warning into an error (exit 1). `--force` writes the hex file anyway and prints a warning; it
overrides exit 1 only (a syntax error still exits 2). Use `--strict` in CI; all of `fw/*.asm` is clean under it
(`sw/tests/test_asm.py` checks that).

## Timing checker

Between an anchor (a `sync`, budget = its phase, or any `@` instruction, budget = the current `.period`) and the next `@`
instruction, the worst-case path may contain at most `budget - 1` cycles of other instructions. The checker walks the control
flow graph and reports, per `@` instruction, the worst slack and the path that causes it. Costs: 1 each, `ld`/`st` 2, `dly n` max(n,1).
`dly.t n` is n consecutive `@nop`. `.period 0` (the default) turns checking off. With `mode.TRACK` the real budget can be shorter;
firmware states its own `.period` for that (e.g. 3/4 of nominal).

Results per `@` instruction: `ok`, `violation` (negative slack: error), `unbounded` (a loop without an anchor lies on the path)
and `unanchored` (reachable without a preceding `sync`/`@`: warnings). Beyond that the checker reports:

**Errors** (exit 1): negative slack.

**Warnings** (listed by default, fail under `--strict`): the timing is not proven here.
- `unbounded` and `unanchored` `@` instructions. A `wait.t` directly followed by `br z` / `br !z` anchors the Z = 1
  (timeout, tick consumed) edge with the current `.period`; the other edge and a plain `wait` end anchoring (the next `@` needs a `sync`).
  The wait must be entered before the tick it consumes: entered after it (a tick already pending) the wait ends at once and
  the `@` behind it only has the rest of the period, which the checker subtracts; a `wait.t` with no anchor before it leaves the `@` behind it unanchored.
  A loop without an anchor can be bounded with `.bound N` before its `br`/`djnz`/`jmp`.
- `jr`, and `ret` after an `mts lr` from a register not saved by `mfs rN, lr`, are indirect. Put `.targets l1, l2, ...` directly
  before them: the checker then follows exactly those labels (the handlers of a `jr` table, for example), so the code behind them
  is checked. Without `.targets` the checker follows every address-taken code label (the value of a `lea`/`li`/`.word` that names a
  code label; for `ret` also every call return address) and warns, because a computed address can reach anything.
  `.targets` and `.bound` are claims the assembler cannot prove: a wrong list or a too small bound makes the timing proof
  unsound for that jump or loop. The assembler checks one thing: when a program uses `.targets`, every code label stored with `.word`
  (a jump table) must be in some `.targets` list, otherwise it warns. Keep the lists in step with the table.
- A stall-capable `@out` / `@in`. `OUT` (not `stuff`) stalls with an empty shift register; `IN` (not `drop`) stalls on a full RX FIFO when `mode.APUSH` is on.
  `@out` is accepted silently when the checker can count the bits (`pull` / `mts osr` / `br !oe` before it on every path, fewer
  bits used than loaded); when the OSR is loaded on every path but the bits are used in loops, or the automatic pull is on
  (`mts mode` with APULL on every path), it is an assumption. With no load on some path it is a warning: `pull`/`mts osr` first, branch with
  `br !oe`, or put a `br oe, error` guard in front of it: the guard makes the OSR non-empty on the other edge, so the `@out` is proven.
- `.period` above the value the program has written to PERIOD on every path before this `sync`/`@` (the checker would be
  optimistic). A smaller `.period` is pessimistic and only a note (expected with `mode.TRACK`).

**Assumptions** (listed by default, do not fail `--strict`): `pull`, `pop`, `push`, `psh` do not stall on their FIFO;
`@in` does not find the RX FIFO full when APUSH may be on; the automatic pull finds TX data; OSR bit counts that the checker cannot
follow through loops; loops under `.bound`.

**Not checked**: a stall of a non-`@` `out`/`in` (it lengthens a path the checker costs at 1 cycle); a PERIOD computed at run time or
loaded from a memory word; `FRAC` (a fractional period) and `TRACK` (tick re-centring): the firmware's `.period` has to be
chosen for them; a period written by the host before the lane starts (if the program never writes PERIOD nothing is compared;
if it writes it conditionally the comparison is skipped); the MODE register is assumed 0 until the program writes it.
`sw/tests/test_timing_soundness.py` runs random programs on the golden model and asserts that "no error and no warning" implies `LATE == 0`.

## Python API

```python
from metronome.asm import assemble, AsmError
p = assemble(source_text, defines={"BAUD": 115200}, filename="uart.asm")
p.words      # list[int], length = highest address + 1, gaps are 0xE000 (nop)
p.labels     # dict[str, int]
p.timing     # list of objects: .addr .line .slack .path .kind ("ok","violation","unbounded","unanchored")
p.warnings   # [(addr, text)]: indirect jumps, possible stalls, .period mismatches
p.assumptions, p.notes   # lists of strings
p.timing_diagnostics()   # [("error"|"warning", text)]: everything that --strict would fail on
p.timing_summary()       # the one-line summary the CLI prints
p.listing()  # str
from metronome.disasm import disassemble   # disassemble(word, pc=None) -> str that re-assembles to the same word
```
