; uart_tx.asm - UART transmitter, 8N1, any baud rate.
;
; Purpose : sends every byte the host writes to the lane's TX FIFO as one 8N1 frame (start, 8 data bits LSB first,
;           stop). Back-to-back frames are gapless (stop bit is exactly one bit time) when the FIFO has the next byte.
; Pins    : out slot d0 = TXD (route it to any pin, idle level is high). No inputs used.
; Defines : BAUD  baud rate in Hz (default 115200), CLK  chip clock in Hz (default 60000000).
;           The bit time is PERIOD + FRAC/256 cycles with the fraction carried by the tick timer, so the long-term
;           bit time is exact (each edge is within one cycle of ideal, 16.7 ns).
; FIFO    : TX FIFO (host -> lane): one byte per frame; the tag is ignored.  RX FIFO: unused.
; Timing  : one `@` per bit edge, the timer ticks once per bit. The longest path between two `@` is 3 instructions
;           (stop bit -> next start bit), so bit times down to 4 cycles (15 Mbaud) are statically fine and were proven in simulation.

.equ BAUD 115200
.equ CLK  60000000
.equ Q    ((CLK * 256 + BAUD / 2) / BAUD)     ; bit time in 1/256 cycle
.equ PER  (Q >> 8)
.equ FRC  (Q & 255)
.period PER

        li   r0, PER
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        setp d0=1                   ; line idles high
        sete d0=1

idle:   pull                        ; wait for a byte (osr = byte, ocnt = 8)
        sync 1                      ; line was idle: start a fresh tick grid, first tick next cycle
start:  @setp d0=0                  ; start bit
data:   @out d0                     ; 8 data bits, one per tick
        br   !oe, data              ; oe: no bits left in osr
        @setp d0=1                  ; stop bit
        br   !txne, rest            ; next byte already queued?
        pull                        ;   yes: start bit on the very next tick
        jmp  start
rest:   @nop                        ; hold the stop bit for a full bit time, then go idle
        jmp  idle
