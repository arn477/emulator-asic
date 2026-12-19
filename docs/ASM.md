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
| `.slack_ok` | suppress timing warnings for the next instruction |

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

Branch offsets out of range are an error. `br` is +-64 words, `djnz` +-128.

## Timing checker

Between an anchor (a `sync`, budget = its phase, or any `@` instruction, budget = the current `.period`) and the next `@`
instruction, the worst-case path may contain at most `budget - 1` cycles of other instructions. The checker walks the control
flow graph and reports, per `@` instruction, the worst slack and the path that causes it. Costs: 1 each, `ld`/`st` 2, `dly n` max(n,1).
`wait`, `wait.t`, `pull`, `pop`, `push`, `psh` may stall for an unbounded time. `wait` ends the path (the `@` after it needs a new
`sync`; if none is on the path report it as "unanchored"). FIFO stalls are assumed not to happen; list them as assumptions.
`dly.t n` is n consecutive `@nop`. A loop without an anchor is "unbounded". `.period 0` (the default) turns checking off.
Negative slack is an error (exit code 1), unbounded and unanchored are warnings.
With `mode.TRACK` the real budget can be shorter; firmware states its own `.period` for that (e.g. 3/4 of nominal).

## Python API

```python
from metronome.asm import assemble, AsmError
p = assemble(source_text, defines={"BAUD": 115200}, filename="uart.asm")
p.words      # list[int], length = highest address + 1, gaps are 0xE000 (nop)
p.labels     # dict[str, int]
p.timing     # list of objects: .addr .line .slack .path .kind ("ok","violation","unbounded","unanchored")
p.listing()  # str
from metronome.disasm import disassemble   # disassemble(word, pc=None) -> str that re-assembles to the same word
```
