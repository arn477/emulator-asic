# Adding a protocol the chip was not designed for: DMX512, start to finish

The chip has no protocol logic. A protocol is a program for a lane, a model of the device at the other end, and a test.
This page does that for one protocol that was not in `fw/`, in the order a third party would: read the spec, make a timing
table, write the firmware, let the toolchain check the timing, test against an independent model, and have sigrok check
the pins. Everything below was run; the output blocks are pasted from those runs (commands in each section). Nothing in the
RTL, assembler or ISA was changed for this.

## 1. The choice: DMX512-A

DMX512-A (ANSI E1.11, stage lighting) is a good test because it looks like a UART but is not one: a 100 us BREAK
(line low) and a MARK AFTER BREAK that no UART frame contains, two stop bits, packets of up to 513 bytes that need an end
marker, and a minimum packet time. It was not in `fw/`, and sigrok has a decoder for it (`dmx512`, libsigrokdecode 0.5.3),
so the pins can be checked by code that is not part of this repository. The other candidates in the container's decoder list were IR NEC and RC-5
(both need a 36/38 kHz carrier burst, which would have been a fine second example) and DShot, which has no decoder there.

Source (fetched and read for this page): ANSI E1.11-2008 (R2018), "USITT DMX512-A", ESTA, free download at
<https://tsp.esta.org/tsp/documents/docs/ANSI-ESTA_E1-11_2008R2018.pdf> (the 2004 edition, `.../E1-11.pdf`, has the same values; both PDFs are
watermarked "superseded" by ESTA). Clause 8.2 and table 5: slot = start bit low, 8 data bits LSB first, 2 stop bits high.
Tables 6 (transmitter) and 7 (receiver), quoted:

| | Transmitter (table 6) | Receiver (table 7) |
|---|---|---|
| Bit rate, bit time | 245 to 255 kbit/s, 3.92 to 4.08 us (typical 250, 4) | same |
| 1 "SPACE" for BREAK | min 92 us (typical 176) | min 88 us |
| 2 "MARK" after BREAK | min 12 us | min 8 us |
| 9 "MARK" time between slots | 0 to < 1.00 s | 0 to < 1.00 s |
| 10 "MARK" before BREAK | 0 to < 1.00 s | 0 to < 1.00 s |
| 11, 13 break-to-break, packet | min 1204 us, max 1.00 s | min 1196 us, max 1.25 s |

The firmware's 240-cycle bit is exactly 4 us. The model (`test/models/dmx512.py`) enforces the standard's tolerance, not the firmware's period:
an edge k bit times after the start edge may be off by k x 2 % of a bit. The exact grid is pinned separately in `test_dmx_packets`.

## 2. From the spec to a timing table

One bit is 4 us (250 kbaud), which at 60 MHz is exactly 240 cycles, so `FRAC` is 0. A slot is 11 bits (start, 8 data bits LSB first,
2 stop bits) = 44 us. Choosing the break and MAB as whole bit times: BREAK 25 bits = 100 us, MAB 4 bits = 16 us (margin over the
transmit minimums 92 and 12 us). The minimum break-to-break time of 1204 us is 301 ticks, so a packet with fewer than 25 slots
needs idle padding: (301 - 25 - 4) / 11 rounded up = 25 slots.

| Part | Line | Ticks | Time |
|---|---|---|---|
| BREAK | low | 25 | 100 us |
| MARK AFTER BREAK | high | 4 | 16 us |
| slot: start bit | low | 1 | 4 us |
| slot: 8 data bits | data, LSB first | 8 | 32 us |
| slot: stop bits | high | 2 | 8 us |
| mark between slots | high | 0 or more | allowed up to 1 s |

`.period 240`: the timer ticks once per bit, and every `@` is a line edge on a tick. Where the deadlines go: on every instruction
that changes the pin or defines how long a level lasts (`@setp` for the break, the MAB, the start bit and the first stop bit, `@out`
for each data bit, `@nop` for the second stop bit). Everything else (counting slots, deciding the end of the packet) sits in between,
unanchored, and the static checker proves it fits. ISA features used: the tick timer with `.period`, `sync` to start a grid after
the line has been idle, `dly.t n` (n ticks in one instruction; used for the 25-bit break), `out d0` with LSB-first shifting from
the OSR, `pull` and the `tag` condition (the host marks the last slot of a packet), `br !oe` as the bit loop, and `br !txne`.
The pin is `d0`; the pad routing (`route_out`) decides which chip pin it is.

## 3. The firmware

`fw/dmx512.asm`, 38 words (with the header comment, which gives pins, defines and the FIFO protocol; the body below is abridged where marked with `...`).

```
.equ BAUD     250000
.equ CLK      60000000
.equ BREAK_US 100
.equ MAB_US   16
.equ MINPKT_US 1204
.equ Q        ((CLK * 256 + BAUD / 2) / BAUD)     ; bit time in 1/256 cycle
.equ PER      (Q >> 8)
.equ FRC      (Q & 255)
.equ BREAK    ((BREAK_US * BAUD + 999999) / 1000000)       ; ticks, rounded up
.equ MAB      ((MAB_US * BAUD + 999999) / 1000000)
.equ MINSLOTS ((((MINPKT_US * BAUD + 999999) / 1000000) - BREAK - MAB + 10) / 11)
.period PER
        ... (set PERIOD/FRAC, line high, as in uart_tx.asm)
frame:  ldi  r2, 0                  ; slots sent in this packet
        pull                        ; start code (stalls until the host has queued something)
        sync 1                      ; line was idle: start a fresh tick grid
        @setp d0=0                  ; BREAK
        dly.t BREAK - 1
        @setp d0=1                  ; MARK AFTER BREAK
        dly.t MAB - 1
slot:   @setp d0=0                  ; start bit
data:   @out d0                     ; 8 data bits, one per tick
        br   !oe, data
        @setp d0=1                  ; stop bit 1
        br   tag, done              ; that was the last slot of the packet
        br   !txne, starve          ; next slot not queued yet?
        pull                        ;   yes: it is, take it (cannot stall)
        @nop                        ; stop bit 2
        addi r2, 1
        jmp  slot                   ; next start bit on the very next tick
starve: dly.t 2 ... wait txne ... pull ... sync 2 ... jmp slot   ; host is slow: stay in MARK, restart the grid
done:   addi r2, 1 ... @nop ... pad loop up to MINSLOTS ... dly.t 1 ... jmp frame
```

Design decisions worth copying. The `pull` that could stall is never between two `@` of the same chain: after the first stop bit the
code branches on `txne` first, so the only `pull` on the gapless path cannot stall, and the slow path waits with `wait txne`, which
ends the anchored path, and starts a new grid with `sync`. `sync 2` before `jmp slot` is deliberate: a `sync n` makes the next tick
n cycles later, and the `jmp` takes one, so the `@setp` lands exactly on the tick (a `sync 1` here would be one cycle late and set `LATE`).
The host sends the start code as the first byte (so 0xCC for RDM and other start codes work) and tags the last byte.
The tag stays valid for the whole slot because automatic pull is off.

## 4. Static and dynamic timing

Command (from the repo root, `. scripts/env.sh` first): `cd sw && py -m metronome.asm --timing --strict ../fw/dmx512.asm -o /tmp/d.hex 2>&1`.
Exit code 0, 38 words (the assembler wrote the hex to `/tmp/d.hex`; 12 deadline instructions (`@` or `dly.t`), and the smallest slack, 0, is at the two `sync` -> `@setp` pairs, which is exact by construction):

```
assumption: 0x007 (line 43): pull assumed not to stall on its FIFO
assumption: 0x013 (line 55): pull assumed not to stall on its FIFO
assumption: 0x01A (line 63): pull assumed not to stall on its FIFO
../fw/dmx512.asm: timing: 12 @ instruction(s) checked, 0 error(s), 0 warning(s); 3 assumption(s) listed above
../fw/dmx512.asm:45: addr 0x009  ok         slack 0
    path: 0x008(l44) -> 0x009(l45)
../fw/dmx512.asm:46: addr 0x00A  ok         slack 239
    path: 0x009(l45) -> 0x00A(l46)
../fw/dmx512.asm:47: addr 0x00B  ok         slack 239
    path: 0x00A(l46) -> 0x00B(l47)
../fw/dmx512.asm:48: addr 0x00C  ok         slack 239
    path: 0x00B(l47) -> 0x00C(l48)
../fw/dmx512.asm:49: addr 0x00D  ok         slack 0
    path: 0x01B(l64) -> 0x01C(l65) -> 0x00D(l49)
../fw/dmx512.asm:50: addr 0x00E  ok         slack 238
    path: 0x00E(l50) -> 0x00F(l51) -> 0x00E(l50)
../fw/dmx512.asm:52: addr 0x010  ok         slack 238
    path: 0x00E(l50) -> 0x00F(l51) -> 0x010(l52)
../fw/dmx512.asm:56: addr 0x014  ok         slack 236
    path: 0x010(l52) -> 0x011(l53) -> 0x012(l54) -> 0x013(l55) -> 0x014(l56)
../fw/dmx512.asm:60: addr 0x017  ok         slack 237
    path: 0x010(l52) -> 0x011(l53) -> 0x012(l54) -> 0x017(l60)
../fw/dmx512.asm:68: addr 0x01E  ok         slack 237
    path: 0x010(l52) -> 0x011(l53) -> 0x01D(l67) -> 0x01E(l68)
../fw/dmx512.asm:72: addr 0x022  ok         slack 235
    path: 0x022(l72) -> 0x023(l73) -> 0x01F(l69) -> 0x020(l70) -> 0x021(l71) -> 0x022(l72)
../fw/dmx512.asm:74: addr 0x024  ok         slack 236
    path: 0x022(l72) -> 0x023(l73) -> 0x01F(l69) -> 0x020(l70) -> 0x024(l74)
assumption: 0x007 (line 43): pull assumed not to stall on its FIFO
assumption: 0x013 (line 55): pull assumed not to stall on its FIFO
assumption: 0x01A (line 63): pull assumed not to stall on its FIFO
```

Slack is the number of spare cycles before the tick: 238 on the data bit loop (`@out`, `br`: 2 cycles of 240). The three
assumptions are the three `pull`s: the first one is allowed to stall (before the `sync`, nothing is anchored), the other two
are guarded by `br !txne` / `wait txne`. The checker (ASM.md, "Assumptions") does not recognise those guards, so it still lists all three; the
list does not fail `--strict`. The summary line says `0 error(s), 0 warning(s)`, which is what `Chip.load_asm` requires of every firmware file.

**A deliberately too-tight variant.** A bit rate of 20 Mbaud is a 3-cycle tick. The break, MAB and minimum packet are given in us
and become tick counts, so those are shortened to keep the counts within `dly`'s 255 and `cmpi`'s range (and `MINPKT_US` is long enough that
the padding loop is entered when the build is run below):
`py -m metronome.asm --timing -D BAUD=20000000 -D BREAK_US=10 -D MAB_US=1 -D MINPKT_US=20 ../fw/dmx512.asm -o /tmp/t.hex 2>&1`. Exit code 1, and the output is the error lines followed by the same per-`@` table as above (with `violation` on the failing rows). In full:

```
error: ../fw/dmx512.asm:56: timing: @ instruction at 0x014 misses its deadline by 1 cycle(s) (slack -1); path 0x010(l52) -> 0x011(l53) -> 0x012(l54) -> 0x013(l55) -> 0x014(l56)
error: ../fw/dmx512.asm:72: timing: @ instruction at 0x022 misses its deadline by 2 cycle(s) (slack -2); path 0x022(l72) -> 0x023(l73) -> 0x01F(l69) -> 0x020(l70) -> 0x021(l71) -> 0x022(l72)
error: ../fw/dmx512.asm:74: timing: @ instruction at 0x024 misses its deadline by 1 cycle(s) (slack -1); path 0x022(l72) -> 0x023(l73) -> 0x01F(l69) -> 0x020(l70) -> 0x024(l74)
assumption: 0x007 (line 43): pull assumed not to stall on its FIFO
assumption: 0x013 (line 55): pull assumed not to stall on its FIFO
assumption: 0x01A (line 63): pull assumed not to stall on its FIFO
../fw/dmx512.asm: timing: 12 @ instruction(s) checked, 3 error(s), 0 warning(s): timing not proven for 0x014, 0x022, 0x024; 3 assumption(s) listed above
../fw/dmx512.asm:45: addr 0x009  ok         slack 0
    path: 0x008(l44) -> 0x009(l45)
../fw/dmx512.asm:46: addr 0x00A  ok         slack 2
    path: 0x009(l45) -> 0x00A(l46)
../fw/dmx512.asm:47: addr 0x00B  ok         slack 2
    path: 0x00A(l46) -> 0x00B(l47)
../fw/dmx512.asm:48: addr 0x00C  ok         slack 2
    path: 0x00B(l47) -> 0x00C(l48)
../fw/dmx512.asm:49: addr 0x00D  ok         slack 0
    path: 0x014(l56) -> 0x015(l57) -> 0x016(l58) -> 0x00D(l49)
../fw/dmx512.asm:50: addr 0x00E  ok         slack 1
    path: 0x00E(l50) -> 0x00F(l51) -> 0x00E(l50)
../fw/dmx512.asm:52: addr 0x010  ok         slack 1
    path: 0x00E(l50) -> 0x00F(l51) -> 0x010(l52)
../fw/dmx512.asm:56: addr 0x014  violation  slack -1
    path: 0x010(l52) -> 0x011(l53) -> 0x012(l54) -> 0x013(l55) -> 0x014(l56)
../fw/dmx512.asm:60: addr 0x017  ok         slack 0
    path: 0x010(l52) -> 0x011(l53) -> 0x012(l54) -> 0x017(l60)
../fw/dmx512.asm:68: addr 0x01E  ok         slack 0
    path: 0x010(l52) -> 0x011(l53) -> 0x01D(l67) -> 0x01E(l68)
../fw/dmx512.asm:72: addr 0x022  violation  slack -2
    path: 0x022(l72) -> 0x023(l73) -> 0x01F(l69) -> 0x020(l70) -> 0x021(l71) -> 0x022(l72)
../fw/dmx512.asm:74: addr 0x024  violation  slack -1
    path: 0x022(l72) -> 0x023(l73) -> 0x01F(l69) -> 0x020(l70) -> 0x024(l74)
assumption: 0x007 (line 43): pull assumed not to stall on its FIFO
assumption: 0x013 (line 55): pull assumed not to stall on its FIFO
assumption: 0x01A (line 63): pull assumed not to stall on its FIFO
```

Reading it: the first error is the gapless path from the first stop bit (`@setp` at 0x010) to the second one (`@nop` at 0x014): `br`, `br`,
`pull` are 3 instructions, and a 3-cycle tick leaves room for 2 (`budget - 1`). The second is the padding loop (`jmp`, `cmpi`, `br`,
`addi` between two `dly.t`), 4 instructions: this is the real limit of the firmware. A tick of 5 cycles (12 Mbaud) passes the checker
and a tick of 4 cycles (15 Mbaud) does not (same loop, slack -1); the dynamic test below checks both. An earlier version of the file header
stated 3 instructions as the longest path; the 15 Mbaud run showed the padding loop's 4, and the header now says 4.

**Dynamic side.** The static check is a proof about paths; `LATE` is the hardware's own record. `test_dmx_late_threshold` in
`test/test_dmx512.py` builds the firmware at five configurations (250 kbaud nominal; 12, 15 and 20 Mbaud with the shortened
break/MAB/minimum packet above; and 15 Mbaud with `MINPKT_US=10`) and, for each: asserts that the static checker accepts or rejects it as expected, resets the lane,
loads the words with `Chip.load` (`Chip.load_asm` would refuse a rejected build), asserts `FAULT == 0` before the run, queues a 4-byte
packet, runs, and reads `FAULT` (0x04) over SPI. Bit 0 is lane 0's `LATE`. The two builds the checker accepts must leave it clear; of the three it
rejects, two must set it and the last must not (below). Command: `py test/run.py test_dmx512 -k late_threshold`; the log lines of the run:

```
250 kbaud (nominal): static 0 violation(s), worst slack n/a
250 kbaud (nominal): FAULT 0x00
12 Mbaud, 5-cycle tick: static 0 violation(s), worst slack n/a
12 Mbaud, 5-cycle tick: FAULT 0x00
15 Mbaud, 4-cycle tick: static 1 violation(s), worst slack -1
15 Mbaud, 4-cycle tick: FAULT 0x01
20 Mbaud, 3-cycle tick: static 3 violation(s), worst slack -2
20 Mbaud, 3-cycle tick: FAULT 0x01
15 Mbaud, 4-cycle tick, no padding: static 1 violation(s), worst slack -1
15 Mbaud, 4-cycle tick, no padding: FAULT 0x00
```

So the static slack and the hardware flag agree at the threshold when the violating path runs: the 5-cycle tick is clean, the 4-cycle tick sets `LATE`.
The checker is path-based and pessimistic, though: it reports a violation if a path *can* be too long, not if it is taken. The last build, 15 Mbaud
with `MINPKT_US=10`, is rejected for the padding loop (slack -1), but its minimum packet time is already met by the break and MAB, so the loop is
never entered and `LATE` stays clear. Static rejection does not imply a run-time fault. The static check also cannot see FIFO stalls;
`LATE` covers the case where that assumption is wrong at run time. The same holds for the host: the static check and the
per-firmware formal proof (VERIFICATION.md section 4a) assume that the host never pauses the lane (`RUN = 0`) after the `SYNC`,
that a non-empty TX FIFO the firmware pulls from does not run dry, and that the RX FIFO is never full.

## 5. Model, tests, sigrok

`test/models/dmx512.py` is the receiver, written from the spec and importing nothing from `sw/` or `fw/`. `dmx_decode` is pure Python: it
reduces the recorded edges to runs, takes a low run of >= 88 us as a BREAK, measures the MAB, samples every slot at the middle of each bit on a
4 us grid from its start edge, requires start 0 and both stop bits 1, requires every edge inside a slot consistent with a bit time of 3.92 to 4.08 us (2 % per bit time elapsed), and
`check_packet_timing` applies the transmitter limits: break >= 92 us, MAB >= 12 us, break-to-break >= 1204 us. `DmxReceiver` records a chip pin.

`test/test_dmx512.py`, 4 tests (`py test/run.py test_dmx512`: 4 tests, 0 failed, 40 s). The model itself has simulator-free self-tests with synthetic edges
(`test/models/selftest_serial.py`, `test_dmx`) that are run in CI with the other models' self-tests, so the model does not depend on firmware
mutations to be shown to catch errors: a 1-stop-bit slot, an 80 us break, MSB-first data, a 90 us break and an 8 us MAB against the transmitter
limits, 4.1 and 4.06 us bit times, a break-to-break of about 304 us, and boundary pairs for each limit of tables 6 and 7 (accepted / rejected):
receiver break 88 / 87.9 us, transmitter break 92 / 91.9 us, receiver MAB 8 / 7.9 us, transmitter MAB 12 / 11.9 us, bit time 3.92 and 4.08 us /
3.919 and 4.081 us, break-to-break 1204 / 1203.9 us. The receiver's own break-to-break minimum (1196 us) and maximum rates are not modelled.

| Test | What it checks |
|---|---|
| `test_dmx_packets` | four back-to-back packets (3 slots, 30, a start code 0xCC alone, 6): the data, break 100.0 us, MAB 16.0 us, the padding, and that every edge up to the end of the start code is within 50 ns of the exact 240-cycle grid (the model itself only enforces the standard's 2 %). Log: `break-to-break [1216.0, 1436.0, 1216.0] us` (the short packets are padded to 1216 us, 12 us above the minimum, because the padding is a whole number of 44 us slots) |
| `test_dmx_long_packet` | start code + 100 slots with the host keeping the FIFO filled (gapless slots), every edge of the packet within 50 ns of the 240-cycle grid, then a second break |
| `test_dmx_slow_host` | the host is slower than a slot: the line stays high between slots, restarts on a new grid, the model sees no error or timing violation, `LATE` is 0. This is the "FIFO runs dry" error case |
| `test_dmx_late_threshold` | the negative test of section 4: 12 Mbaud clean, 15 and 20 Mbaud set `LATE`, `FAULT` checked to be 0 before each run |

**sigrok.** `test/xcheck_scenarios.py` has a `dmx512` scenario (a 513-byte packet and a 6-byte packet), and `scripts/sigrok_check.py` checks
that sigrok's `dmx512` decoder sees 2 breaks, 2 MABs, no error annotation and exactly the 519 bytes that were sent. Command: `py scripts/sigrok_check.py -k dmx512`, last
lines of its output: `PASS dmx512` and `all scenarios agree with sigrok's decoders`. Two things about the decoder (0.5.3) that shaped it, observed when this scenario was written: it only ends a packet after 512 slots, so the scenario has to send a full one; and it loses sync when slots follow each other
without a mark between them (an ideal synthetic waveform with 0 gap is decoded wrongly, and with 4 us gaps it is decoded right).
Gapless DMX is legal, so the scenario has the host feed one slot per 50 us, which makes the firmware take its slow-host path. The gapless path is
therefore checked by the model (`test_dmx_long_packet`) and not by sigrok.

## 6. What the chip had to provide

- The fractional tick timer and `@` deadlines: the bit time is exact here (240 cycles), and any other rate is a define (`-D BAUD=...`).
  `LATE` and the static check made the timing claims testable instead of asserted.
- `dly.t n`, which turns a 100 us break into one instruction instead of a counting loop.
- Hardware bit shifting with `out d0` and the OSR/`oe` condition: the whole 8-bit data loop is two instructions.
- FIFOs with a tag bit: the packet boundary is data, so the lane needs no length register; and `pull`/`txne` let the firmware keep the
  line gapless or fall back to MARK.
- `sync n`: a fresh grid after any wait, with the phase chosen so the next `@` lands on the tick.

Size: 38 of 512 words. Limits: the static check passes down to a 5-cycle tick (12 Mbaud; 15 Mbaud fails, see above), far above DMX's
250 kbaud. The firmware is a transmitter on one lane and one pin (`d0`), so up to four universes can be sent at once, one lane each (not tested
together, like the other protocols). It does not generate the RS-485 driver enable and has no receiver; a receiver would need break detection
(a low run longer than a slot, for example with `wait.t`); there is no receiver here. Nothing here is tested against a real fixture or transceiver.

What this shows about reprogrammability: no RTL, assembler or ISA change was needed; the work was a spec reading, 38 instructions, a Python
model and a test file. Two things the toolchain caught while writing the firmware: a `sync 1` before the `jmp` in the slow-host path
would be one cycle late (the checker reports `@ instruction at 0x00D misses its deadline by 1 cycle(s) (slack -1)`; with `sync 2` the slack is 0),
and the longest path between deadlines is the padding loop's 4 instructions, not the 3 first assumed.
