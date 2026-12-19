; uart_rx.asm - UART receiver, 8N1, any baud rate, mid-bit sampling.
;
; Purpose : receives 8N1 frames and pushes each byte to the RX FIFO. A frame whose stop bit is low (framing error,
;           break) is pushed with tag 1 and the receiver waits for the line to return high before re-arming.
; Pins    : in slot i0 = RXD (idle level high).
; Defines : BAUD  baud rate in Hz (default 115200), CLK  chip clock in Hz (default 60000000),
;           TRACK 1 = also re-centre the sample point on every edge inside a frame (MODE.TRACK), default 0.
; FIFO    : RX FIFO (lane -> host): one entry per frame, {tag = framing error, data = byte}. TX FIFO: unused.
; Timing  : every frame starts with `wait` for the falling edge, then `sync 1/2` puts the first tick half a bit after
;           the edge (resync per byte, so sender clock error only accumulates over 9.5 bits). Samples use `@`.
;           The longest path between two `@` is one instruction. The checker budget is the bit time (3/4 of it
;           with TRACK, as an edge can shorten a tick interval).
; Limits  : proven in simulation up to 6 Mbaud (10 cycles/bit); 7.5 Mbaud (8 cycles) needs TRACK=1.
; Resync  : sampling happens about one cycle after the exact mid-bit point (edge detection latency).

.equ BAUD  115200
.equ CLK   60000000
.equ TRACK 0
.equ Q     ((CLK * 256 + BAUD / 2) / BAUD)
.equ PER   (Q >> 8)
.equ FRC   (Q & 255)
.period (PER * (4 - TRACK) / 4)

        li   r0, PER
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        li   r0, (TRACK << 3)
        mts  mode, r0               ; LSB first, no auto push, optional edge tracking
        jmp  idle

ferr:   push tag                    ; stop bit low: report with tag 1
        wait p0                     ; break: wait for the line to be high again
idle:   wait !p0                    ; start bit edge
        sync 1/2                    ; next tick = middle of the start bit
        @drop i0                    ; sample the start bit
        br   bit, idle              ; high at its centre: glitch, not a start bit
data:   @in  i0                     ; 8 data bits, LSB first
        br   !bd, data
        @drop i0                    ; stop bit
        br   !bit, ferr
        push                        ; good frame
        jmp  idle
