; onewire.asm -- 1-Wire master (reset/presence, bit and byte slots), 1 us tick grid.
;
; Pins (lane slots): DQ = D0 (open drain out) and in0 (same pad)
;   route_out(pad, lane, "d0", od=True), route_in(lane, i0=<pad>); the bus needs its pull-up (uio pins pull high).
;
; Defines (all in microseconds, standard speed values by default):
;   RESET_US   reset pulse low time                (490, spec >= 480)
;   PRES_US    time from release to presence sample (70, device pulls low 15..60 us after the release for 60..240 us)
;   RECOV_US   wait after the presence sample until the end of the reset sequence (410: 480 us after the release in all)
;   A_US       write-1 / read low time               (6 / 3 us: reads use RLOW_US)
;   W0_US      write-0 low time                      (62, spec 60..120)
;   WSLOT_US   write slot length                     (64)
;   RLOW_US    read slot low time                    (3)
;   RSAMP_US   read sample point after the falling edge (12, must be < 15)
;   RSLOT_US   read slot length                      (64, spec >= 60)
;
; FIFO protocol (host -> lane), all numbers are single bytes:
;   0x00             reset + presence detect. Reply: 1 byte, 1 = presence pulse seen, 0 = none (tagged).
;   0x01 n d1..dn    write n bytes (n = 1..255), LSB first. No reply.
;   0x02 n           read n bytes (n = 1..255). Reply: n bytes, the last one tagged.
;   0x03 b           write the single bit b (0 or 1). No reply.
;   0x04             read one bit. Reply: 1 byte, 0 or 1 (tagged).
; Slots start on ticks of a 1 us timer, so every low time above is exact. Byte level commands re-synchronise
; at each byte, so waiting for the host (empty TX FIFO) or a full RX FIFO never causes LATE.

.equ RESET_US  490
.equ PRES_US   70
.equ RECOV_US  410
.equ A_US      6
.equ W0_US     62
.equ WSLOT_US  64
.equ RLOW_US   3
.equ RSAMP_US  12
.equ RSLOT_US  64

.period 60

        li    r1, 60
        mts   period, r1         ; 1 us ticks
        ldi   r1, 0
        mts   mode, r1           ; LSB first
        setp  d0=1
        sete  d0=1

cmd:    pop   r0
        cmpi  r0, 0
        br    z, reset
        cmpi  r0, 1
        br    z, wbytes
        cmpi  r0, 2
        br    z, rbytes
        cmpi  r0, 3
        br    z, wbit
        jmp   rbit

; ---- reset: low RESET_US, release, sample the presence pulse PRES_US later, wait RECOV_US more
reset:  sync  2
        @setp d0=0
        ldi   r1, RESET_US / 5 - 1
rs1:    dly.t 5
        djnz  r1, rs1
        dly.t 4                  ; ends on the tick before RESET_US
        @setp d0=1               ; release
        ldi   r1, PRES_US / 5 - 1
rs2:    dly.t 5
        djnz  r1, rs2
        dly.t 4
        @in   i0                 ; presence: the device holds DQ low
        ldi   r1, RECOV_US / 5
rs3:    dly.t 5
        djnz  r1, rs3
        ldi   r0, 1
        br    !bit, rs4          ; DQ low = presence
        ldi   r0, 0
rs4:    ldih  r0, 1
        psh   r0
        jmp   cmd

; ---- write n bytes
wbytes: pop   r2
wby:    pop   r0
        mts   osr, r0
        ldi   r1, 8
        sync  2
wbl:    @setp d0=0               ; slot start
        dly.t A_US - 1
        @out  d0                 ; the bit: 1 releases the line, 0 keeps it low
        dly.t W0_US - A_US - 1
        @setp d0=1               ; end of the write-0 low time
        dly.t WSLOT_US - W0_US - 1
        djnz  r1, wbl
        djnz  r2, wby
        jmp   cmd

; ---- read n bytes
rbytes: pop   r2
rby:    wait  rxnf
        ctl   clr
        ldi   r1, 8
        sync  2
rbl:    @setp d0=0
        dly.t RLOW_US - 1
        @setp d0=1
        dly.t RSAMP_US - RLOW_US - 1
        @in   i0                 ; sample, LSB first into the isr
        dly.t RSLOT_US - RSAMP_US - 1
        djnz  r1, rbl
        mfs   r0, isr
        cmpi  r2, 1
        br    !z, rb1
        ldih  r0, 1              ; the last byte carries the tag
rb1:    psh   r0
        djnz  r2, rby
        jmp   cmd

; ---- single bits
wbit:   pop   r0
        mts   osr, r0
        sync  2
        @setp d0=0
        dly.t A_US - 1
        @out  d0
        dly.t W0_US - A_US - 1
        @setp d0=1
        dly.t WSLOT_US - W0_US - 1
        jmp   cmd

rbit:   wait  rxnf
        ctl   clr
        sync  2
        @setp d0=0
        dly.t RLOW_US - 1
        @setp d0=1
        dly.t RSAMP_US - RLOW_US - 1
        @in   i0
        dly.t RSLOT_US - RSAMP_US - 1
        ldi   r0, 0
        br    !bit, rb2
        ldi   r0, 1
rb2:    ldih  r0, 1
        psh   r0
        jmp   cmd
