; uart_autobaud.asm - UART receiver that measures the baud rate from a leading 0x55 (reverse-engineering showcase).
;
; Purpose : the first frame after start must be 0x55 (8N1). A 0x55 frame has five falling edges exactly 2 bit times
;           apart, so start edge -> 4th falling edge after it is 8 bit times. Both edges are found with `wait`, each stamped with
;           `mfs now` (same instruction sequence, so the detection latency cancels) and the difference is the time of
;           8 bits in cycles T8. The bit time in 1/256 cycle is T8 * 32, so
;           PERIOD = T8 >> 3, FRAC = (T8 << 5) & 255. They go straight into the tick timer. The 0x55 itself is
;           consumed; from then on the lane receives like uart_rx.asm.
; Pins    : in slot i0 = RXD (idle level high).
; Defines : CLK  chip clock in Hz (default 60000000, only documentation here: nothing is baked in),
;           PMIN fastest bit time in cycles the timing checker assumes (default 20 = 3 Mbaud),
;           TRACK 1 = MODE.TRACK edge re-centring while receiving (default 0).
;           Slowest measurable baud: 8 bit times must fit in 16 bits, T8 < 65536 cycles = about 7.4 kBaud at 60 MHz.
; FIFO    : RX FIFO (lane -> host): first the report, 3 bytes (tag 0): PERIOD low, PERIOD high, FRAC. Then one entry per
;           frame {tag = framing error, data = byte}, exactly as uart_rx.asm. TX FIFO: unused.
;           Baud = CLK * 256 / (PERIOD * 256 + FRAC).
; Timing  : the measurement uses no `@`. The receiving part has the same structure as uart_rx.asm.

.equ PMIN  20
.equ TRACK 0
.period (PMIN * (4 - TRACK) / 4)

        li   r0, (TRACK << 3)
        mts  mode, r0               ; period is still 0: the timer is off during the measurement
        li   r6, (8 * PMIN)         ; sanity limit: 8 bits cannot be shorter than this

measure:
        wait !p0                    ; falling edge of the start bit
        mfs  r1, now
        ldi  r2, 3
more:   wait p0
        wait !p0                    ; falling edges 1, 2, 3 after the start edge
        djnz r2, more
        wait p0
        wait !p0                    ; 4th falling edge = start of bit 8
        mfs  r3, now
        sub  r3, r1                 ; r3 = T8 = 8 bit times in cycles
        cmp  r3, r6
        br   !c, measure            ; implausibly fast: not a 0x55, try again
        mov  r4, r3
        shr  r4
        shr  r4
        shr  r4                     ; PERIOD = T8 >> 3
        mov  r5, r3
        shl  r5
        shl  r5
        shl  r5
        shl  r5
        shl  r5                     ; FRAC = low byte of T8 << 5
        mts  period, r4
        mts  frac, r5
        wait p0                     ; the stop bit of the 0x55
        mts  isr, r4                ; report through isr: {tag 0, byte}
        push
        swap r4
        mts  isr, r4
        push
        mts  isr, r5
        push
        jmp  idle

ferr:   push tag                    ; stop bit low: report with tag 1
        wait p0
idle:   wait !p0                    ; start bit edge
        sync 1/2                    ; next tick = middle of the start bit
        @drop i0
        br   bit, idle              ; glitch
data:   @in  i0                     ; 8 data bits, LSB first
        br   !bd, data
        @drop i0                    ; stop bit
        br   !bit, ferr
        push
        jmp  idle
