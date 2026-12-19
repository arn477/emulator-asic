; trigger_match.asm - byte matcher for the trigger / glitch demo (lane A). Pairs with trigger_pulse.asm on lane 3.
;
; Purpose : watches an 8N1 UART line (for example the target's console or a bus snooped by the lane). When the received
;           byte equals MATCH it fires `ctl evt3`, which releases lane 3 (trigger_pulse.asm) that emits a precisely timed
;           pulse. Hardware reverse engineering use: glitch the target N cycles after it prints a known byte.
; Pins    : in slot i0 = RXD (idle high). No outputs.
; Defines : BAUD (default 115200), CLK (60000000), MATCH (byte to look for, default 0x41).
; FIFO    : none. Lane 3 must run trigger_pulse.asm (the event number is fixed in this file: `ctl evt3`).
; Timing  : the event is raised on the tick that samples the last data bit (the 8th `@in`), 1 + 3 instructions later:
;           trigger point = centre of data bit 7 of the matching byte. Longest path between two `@`: 3 instructions.

.equ BAUD  115200
.equ CLK   60000000
.equ MATCH 0x41
.equ Q     ((CLK * 256 + BAUD / 2) / BAUD)
.equ PER   (Q >> 8)
.equ FRC   (Q & 255)
.period PER

        li   r0, PER
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        ldi  r0, 0
        mts  mode, r0               ; LSB first
idle:   wait !p0
        sync 1/2
        @drop i0
        br   bit, idle
        ldi  r1, 7
d7:     @in  i0                     ; data bits 0..6
        djnz r1, d7
        @in  i0                     ; data bit 7: isr now holds the byte
        mfs  r2, isr
        cmpi r2, MATCH
        br   !z, nomatch
        ctl  evt3                   ; fire lane 3
nomatch:
        @drop i0                    ; stop bit
        jmp  idle
