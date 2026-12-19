; swd.asm -- Serial Wire Debug host (ADIv5 DP protocol), generic request engine.
;
; Pins (lane slots):  SWCLK = CK    SWDIO = D0 (bidirectional pad) and in0 (same pad)
;   route_out(pad, lane, "ck"), route_out(swdio_pad, lane, "d0"), route_in(lane, i0=<swdio_pad>)
;   SWDIO pad must be a uio pin (the lane releases it with oe for the turnarounds).
;
; Defines:
;   HALF      cycles per half SWCLK period (default 4 -> 7.5 MHz). Must be >= 4.
;   IDLE      idle clocks (SWDIO low) after every transaction (default 8)
;   RESETCLK  clocks of a line reset (default 56, the target needs >= 50)
;
; FIFO protocol (host -> lane), every command returns exactly one frame whose LAST byte has the tag set:
;   0x00                   line reset (RESETCLK ones, then 2 low) .................. reply: 00
;   0x01                   JTAG-to-SWD switch: line reset, 0xE79E (LSB first), line reset, 2 low ... reply: 00
;   0x80|A<<2|RnW<<1|APnDP request; A = register address bits [3:2] (0..3), RnW 1 = read.
;       write: four data bytes follow, least significant first (all four must be sent).
;       reply: ACK byte (1 OK, 2 WAIT, 4 FAULT); after an OK read also data bytes 0..3 (LSB first) and a
;       parity status byte (0 = data parity good, 1 = bad).
;   After a WAIT or FAULT no data phase is clocked (a turnaround and the idle clocks follow). The firmware
;   never retries; that is the host's business. The RX FIFO must not hold more than 2 bytes when a read
;   request is sent (the reply is 6 bytes).
; SWCLK idles low, SWDIO is driven low when idle. Clock pauses between phases are normal: every phase
; starts with `sync`, so LATE is never set and all edges are on the half-period grid inside a phase.

.equ HALF     4
.equ IDLE     8
.equ RESETCLK 56

.period HALF

        ldi   r1, 0
        mts   cnt, r1
        li    r1, 0x100
        mts   osr, r1            ; tag set: no automatic pull anywhere (APULL is off anyway)
        ldi   r1, 0
        mts   cnt, r1
        mts   mode, r1           ; LSB first, no auto push / pull
        ldi   r1, 1
        mts   polyl, r1          ; CRC with polynomial x+1 is a running parity
        ldi   r1, 0
        mts   polyh, r1
        li    r1, HALF
        mts   period, r1
        setp  d0=0, ck=0
        sete  d0=1, ck=1

cmd:    pop   r0
        cmpi  r0, 0x80
        br    c, req
        cmpi  r0, 1
        br    z, switch

; ---- line reset
        setp  d0=1
        ldi   r1, RESETCLK
        call  pulses
        setp  d0=0
        ldi   r1, 2 + IDLE
        call  pulses
done:   li    r0, 0x100          ; reply: 00, tagged
        psh   r0
        jmp   cmd

; ---- JTAG to SWD switch
switch: setp  d0=1
        ldi   r1, RESETCLK
        call  pulses
        li    r6, 0x19E          ; 0xE79E LSB first: 0x9E, then 0xE7
        mts   osr, r6
        ldi   r1, 8
        call  wbits
        li    r6, 0x1E7
        mts   osr, r6
        ldi   r1, 8
        call  wbits
        setp  d0=1
        ldi   r1, RESETCLK
        call  pulses
        setp  d0=0
        ldi   r1, 2 + IDLE
        call  pulses
        jmp   done

; ---- request
req:    ldi   r6, 15
        and   r6, r0
        lea   r7, reqtab
        add   r7, r6
        ld    r6, [r7]           ; request byte (start, APnDP, RnW, A2, A3, parity, stop, park) + tag
        ldi   r7, 4
        tst   r6, r7             ; RnW?
        br    !z, rd0
        pop   r2                 ; write: fetch the data now, so that nothing can stall later
        pop   r3
        pop   r4
        pop   r5
        ldih  r2, 1              ; tag set: keeps the automatic pull off
        ldih  r3, 1
        ldih  r4, 1
        ldih  r5, 1
rd0:    ctl   clr
        ldi   r7, 0
        mts   crcl, r7
        mts   osr, r6
        ldi   r1, 8
        call  wbits              ; 8 request bits
        call  trn                ; release SWDIO, turnaround clock
        ldi   r1, 3
        call  rbits              ; ACK, LSB first: ends up in isr[7:5]
        mfs   r0, isr
        ldi   r7, 0xE0
        and   r0, r7
        cmpi  r0, 0x20
        br    z, ackok
        jmp   fail
ackok:
        ldi   r7, 4
        tst   r6, r7
        br    z, wr

; ---- read data: 32 bits + parity
        ldi   r7, 0
        mts   crcl, r7
        ctl   clr
        ldi   r1, 8
        call  rbits
        mfs   r2, isr
        ldi   r1, 8
        call  rbits
        mfs   r3, isr
        ldi   r1, 8
        call  rbits
        mfs   r4, isr
        ldi   r1, 8
        call  rbits
        mfs   r5, isr
        call  rpar
        mfs   r6, crcl           ; 0 when the parity is right
        ldi   r1, 1
        call  pulses             ; turnaround (SWDIO released)
        setp  d0=0
        sete  d0=1
        ldi   r1, IDLE
        call  pulses
        shr   r0                 ; ACK << 5 -> ACK
        shr   r0
        shr   r0
        shr   r0
        shr   r0
        psh   r0
        psh   r2
        psh   r3
        psh   r4
        psh   r5
        ldih  r6, 1
        psh   r6
        jmp   cmd

; ---- write data: turnaround, 32 bits + parity
wr:     ldi   r1, 1
        call  pulses             ; turnaround (SWDIO released)
        setp  d0=0
        sete  d0=1
        ldi   r7, 0
        mts   crcl, r7
        mts   osr, r2
        ldi   r1, 8
        call  wbits
        mts   osr, r3
        ldi   r1, 8
        call  wbits
        mts   osr, r4
        ldi   r1, 8
        call  wbits
        mts   osr, r5
        ldi   r1, 8
        call  wbits
        mfs   r6, crcl
        ldih  r6, 1
        mts   osr, r6            ; parity bit
        ldi   r1, 1
        call  wbits
        setp  d0=0
        ldi   r1, IDLE
        call  pulses
        jmp   ack_only

; ---- WAIT or FAULT: no data phase, take SWDIO back, turnaround and idle clocks
fail:   setp  d0=0
        sete  d0=1
        ldi   r1, 1 + IDLE
        call  pulses
ack_only:
        shr   r0
        shr   r0
        shr   r0
        shr   r0
        shr   r0
        ldih  r0, 1
        psh   r0
        jmp   cmd

; ---- phase subroutines: each starts with sync, then every @ is on the half-period grid

; r1 clock pulses (fall, rise), SWDIO as it is; ends with SWCLK low
pulses: sync  HALF
pp:     @setp ck=0
        @setp ck=1
        djnz  r1, pp
        @setp ck=0
        ret

; r1 bits from the osr onto SWDIO (data and falling edge together, rising edge half a period later)
wbits:  sync  HALF
wb:     @out  d0, side=0, crc
        @setp ck=1
        djnz  r1, wb
        ret

; turnaround host -> target: SWDIO released before the rising edge
trn:    sync  HALF
        @setp ck=0
        sete  d0=0
        @setp ck=1
        ret

; r1 bits from SWDIO into isr. The pin is sampled in the last cycle before the rising edge; the target has
; changed it after the previous rising edge, so what is sampled is what the target presents at this edge.
rbits:  sync  HALF
rb:     @setp ck=0
        nop
        nop
        in    i0, crc
        @setp ck=1
        djnz  r1, rb
        ret

; the parity bit of a read: sampled like rbits, but not shifted into isr
rpar:   sync  HALF
        @setp ck=0
        nop
        nop
        drop  i0, crc
        @setp ck=1
        ret

reqtab: .word 0x181, 0x1A3, 0x1A5, 0x187, 0x1A9, 0x18B, 0x18D, 0x1AF
        .word 0x1B1, 0x193, 0x195, 0x1B7, 0x199, 0x1BB, 0x1BD, 0x19F
