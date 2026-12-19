; bridge_uart_rx.asm - UART receiver for the host-free UART -> SPI bridge (lane 0 of the bridge demo).
;
; Purpose : receives 8N1 bytes and pushes each one with tag 1 to its RX FIFO. Set SRC (host register 0x0C, lane 1 field =
;           4 + 0) and the push goes to lane 1's TX FIFO instead (ISA.md section 4): no host involvement per byte.
; Pins    : in slot i0 = RXD (idle high).
; Defines : BAUD (default 115200), CLK (60000000).
; FIFO    : RX FIFO (lane -> link): one entry per byte, tag 1 = "end of frame" so the SPI writer makes one CS_n pulse
;           per byte. TX FIFO unused. The byte is pushed right after the 8th data bit (before the stop bit is looked at),
;           so a framing error is not reported; the stop bit sample only re-arms the receiver.
; Timing  : `wait` for the start edge, `sync 1/2` for a mid-bit first sample, all samples on `@in`/`@drop`.
;           The longest path between two `@` is two instructions.

.equ BAUD 115200
.equ CLK  60000000
.equ Q    ((CLK * 256 + BAUD / 2) / BAUD)
.equ PER  (Q >> 8)
.equ FRC  (Q & 255)
.period PER

        li   r0, PER
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        ldi  r0, 0
        mts  mode, r0               ; LSB first, no auto push
idle:   wait !p0                    ; start bit edge
        sync 1/2
        @drop i0                    ; start bit, centre
        br   bit, idle              ; glitch
data:   @in  i0
        br   !bd, data
        push tag                    ; byte + tag -> lane 1 (via SRC)
        @drop i0                    ; stop bit: line is high again, re-arm
        jmp  idle
