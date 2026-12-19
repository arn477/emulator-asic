; trigger_pulse.asm - precisely timed pulse generator (lane B), released by another lane's `ctl evt3`.
;
; Purpose : `wait evt` until a partner lane (trigger_match.asm) fires `ctl evt3`; then, DELAY cycles later, drives d0 high for
;           WIDTH cycles. Both are exact cycle counts, so the glitch lands on the same clock edge every time, independent
;           of the host. With `ctl evt3` issued in cycle n the pulse rises on the pad at cycle n + DELAYC (see below).
; Pins    : out slot d0 = pulse (idle low). No inputs.
; Defines : DELAY (extra delay in cycles, default 100, 0..65000), WIDTH (pulse width in cycles, 2..255, default 12). A DELAY that is a multiple of 256 takes one extra cycle.
; FIFO    : none. The lane runs forever; re-arms itself after every pulse.
; Timing  : `.period 0`: no `@` instruction, so the timing checker has nothing to check. The delay is built from `dly 255` + `djnz` blocks of exactly 256 cycles plus a remainder `dly`, so it is
;           cycle exact and needs no tick timer.
;           Latency from `ctl evt3` to `setp d0=1` issuing: 1 (wait) + 7 + DELAY cycles; the pad follows one cycle later.

.equ DELAY 100
.equ WIDTH 12
.equ NB    (DELAY / 256)
.equ REM   (DELAY % 256)
.period 0

        setp d0=0
        sete d0=1
arm:    wait evt                    ; issuing clears evt
        ldi  r1, NB
        cmpi r1, 0
        br   z, rest
big:    dly  255
        djnz r1, big                ; 255 + 1 cycles per round
rest:   dly  REM
        setp d0=1
        dly  (WIDTH - 1)
        setp d0=0
        jmp  arm
