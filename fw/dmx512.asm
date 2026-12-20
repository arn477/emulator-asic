; dmx512.asm - DMX512-A (ANSI E1.11) lighting controller: transmits one packet per host frame, 250 kbaud.
;
; Standard: ANSI E1.11-2008 (R2018) DMX512-A, https://tsp.esta.org/tsp/documents/docs/ANSI-ESTA_E1-11_2008R2018.pdf
;           (table 6, transmitter: bit 3.92..4.08 us, BREAK >= 92 us, MAB >= 12 us, mark between slots 0..<1 s,
;           break-to-break >= 1204 us; table 7, receiver: BREAK >= 88 us, MAB >= 8 us, break-to-break >= 1196 us).
; Purpose : the host writes a packet to the lane's TX FIFO: the START CODE first (0x00 for dimmer data, other values for
;           RDM and the like), then the slots (up to 512), the LAST byte with the tag set (send(..., tag_last=True)).
;           The lane sends BREAK, MARK AFTER BREAK, then every byte as one slot: start bit, 8 data bits LSB first,
;           2 stop bits. Packets shorter than 25 slots are padded with idle time to the 1204 us minimum break-to-break.
; Pins    : out slot d0 = DATA (route it to the RS-485 driver input; idle level is high = MARK). No inputs used.
;           An RS-485 transceiver's driver-enable is not generated: for a pure controller, tie it on.
; Defines : BAUD 250000 (the DMX bit time of 4 us is exactly 240 cycles at CLK 60 MHz), CLK 60000000,
;           BREAK_US 100 (transmitters must send >= 92 us), MAB_US 16 (>= 12 us),
;           MINPKT_US 1204 (minimum break to break, table 6).
; FIFO    : TX FIFO (host -> lane): one byte per slot, the tag marks the last slot of the packet. RX FIFO: unused.
;           If the host is slower than one slot per 44 us the line stays high (MARK) between slots, which E1.11 allows.
;           The next packet starts as soon as the host queues its first byte.
; Timing  : one tick = one bit time = PER cycles, one `@` per line edge. The longest path between two `@` is 4
;           instructions (the padding loop: jmp, cmpi, br, addi), so the static check passes for ticks of 5 cycles
;           (12 Mbaud) and up; the stop bit -> next slot path is 3 (br, br, pull).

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
.equ MINSLOTS ((((MINPKT_US * BAUD + 999999) / 1000000) - BREAK - MAB + 10) / 11)   ; slots (11 ticks each) to pad up to
.period PER

        li   r0, PER
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        setp d0=1                   ; MARK
        sete d0=1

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

starve: dly.t 2                     ; stop bit 2 ends; the line stays high (MARK) until the host catches up
        addi r2, 1
        wait txne
        pull
        sync 2                      ; fresh grid, first tick two cycles from now = the `@setp` below
        jmp  slot

done:   addi r2, 1
        @nop                        ; stop bit 2
pad:    cmpi r2, MINSLOTS           ; C = (r2 >= MINSLOTS)
        br   c, fin
        addi r2, 1
        dly.t 11                    ; one more idle slot time
        jmp  pad
fin:    dly.t 1                     ; end of stop bit 2 (or of the padding); then the next packet may begin
        jmp  frame
