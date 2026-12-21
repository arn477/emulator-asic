; spi_ctrl.asm - SPI controller (chip is the bus master), full duplex, modes 0-3, MSB first.
;
; Purpose : clocks every byte from the host's TX FIFO out on MOSI while sampling MISO, and returns the received bytes.
;           CS_n is asserted before the first byte of a frame and released after the byte whose tag is set.
; Pins    : out slots  d0 = MOSI,  d1 = CS_n (active low),  ck = SCK;  in slot  i0 = MISO.
; Defines : MODE   SPI mode 0..3 (CPOL = MODE>>1, CPHA = MODE&1), default 0,
;           SCK_HZ SCK frequency in Hz (default 1000000, at least CLK / 131072 = 458 Hz at 60 MHz; half period = CLK/(2*SCK_HZ) cycles, fraction carried by the
;                  tick timer), CLK chip clock in Hz (default 60000000).
;           The half period must be at least 2 cycles for the code; MISO is sampled 2 cycles before the edge reaches
;           the pad, so against a slave that changes MISO at the SCK edge the fastest that works is a half period of
;           4 cycles (7.5 MHz, tested in all modes; 10 MHz was observed to fail in mode 0, not tested).
;           CS_SETUP cycles from CS_n low to the start of the tick grid of the first byte of a frame (default 12 = 200 ns
;                  at 60 MHz, 0..255). MISO is sampled 3 cycles after the grid starts, so a slave sees CS_n 12 + 3 cycles
;                  (250 ns) before its first sample. spi_target.asm needs 10 (see its header), which is why lane to lane
;                  (basys3 self-test) fails with 5 cycles: it read the idle level (1) instead of bit 7. The minimum is
;                  10 - 3 = 7: test_spi.py test_ctrl_cs_setup_lower_bound runs 7 (works) and 6 and 5 (fail). Most SPI devices
;                  need tCSS of 5 to 100 ns, so 200 ns is safe; a longer CS_SETUP only delays the frame start.
; FIFO    : TX FIFO (host -> lane): bytes to send; tag = last byte of the frame (CS_n goes high after it).
;           RX FIFO (lane -> host): one byte per TX byte, tag copied from the TX byte, so the last byte of a
;           frame comes back with tag 1.
; Timing  : two ticks per bit, a tick is half an SCK period. CPHA=0: tick 1 = `in` + leading edge, tick 2 = `out` of the
;           next bit + trailing edge (bit 7 is put on MOSI before the first edge). CPHA=1: the same two ticks, entered in
;           the other order. Edges use `side=t` (toggle) so one loop serves all four modes.
;           Longest path between two `@` is 1 instruction, between bytes the grid is restarted with `sync`, placed so that
;           the first edge of the next byte comes one half period after the last edge of the previous one (see BE below).

.equ MODE   0
.equ SCK_HZ 1000000
.equ CLK    60000000
.equ CS_SETUP 12
.equ CPOL   (MODE >> 1)
.equ CPHA   (MODE & 1)
.equ HQ     ((CLK * 256 + SCK_HZ) / (2 * SCK_HZ))     ; half period in 1/256 cycle
.equ PER    (HQ >> 8)
.equ FRC    (HQ & 255)
.period PER
; Byte boundary inside a frame: the next byte starts a half period after the last edge, as at any other edge. The grid is
; restarted with SYNC (the FIFO may have stalled), whose phase takes 5..127 cycles, so a long half period is made up with
; delays before it. BE is the number of cycles from the last edge to the first of them (measured: test_spi.py checks every
; half period against the configured one). At rates where the half period is shorter than BE + 7 the boundary is longer
; than a half period (the fastest path through the code): the idle phase at the boundary is max(half period, BE + 7 cycles), i.e. 11
; cycles (12 with CPHA=1, where the branch on the bit counter is not folded into the edge instruction). The tick of hold
; before CS_n rises is only run after the last byte of a frame (`done1`), never between two bytes.
; Up to BR = 510 cycles of delay (SCK from about 47 kHz up) two DLYs (BA + BB, 1..255 each) do it. Below that a loop does:
; LDI + LDIH (2 cycles), NL rounds of DLY 254 + DJNZ (255 cycles each) and a last DLY of SR cycles; the assembler picks the
; block, the other one is not reached (no run-time test, so the fast path costs nothing extra).
.equ HC     (PER + ((FRC + 255) >> 8))               ; half period in whole cycles, rounded up
.equ BE     (4 + CPHA)                               ; CPHA=1 has the branch on BD in front of the one on TAG
.equ BW     (HC - BE)                                ; cycles to fill from the first DLY to the next tick
.equ BM     (5 + ((BW - 2 - 5) & ~((BW - 2 - 5) >> 16)))            ; max(BW - 2, 5)
.equ BP     (127 + ((BM - 127) & ((BM - 127) >> 16)))               ; min(BM, 127): the SYNC phase
.equ BR     (2 + ((BW - BP - 2) & ~((BW - BP - 2) >> 16)))          ; max(BW - BP, 2): cycles of delay before the SYNC
.equ SLOW   (((510 - BR) >> 16) & 1)                 ; 1: BR does not fit in two DLYs, use the loop
.equ BRF    (510 + ((BR - 510) & ((BR - 510) >> 16)))               ; min(BR, 510)
.equ BA     (BRF / 2)
.equ BB     (BRF - BA)
.equ BRS    (258 + ((BR - 258) & ~((BR - 258) >> 16)))              ; max(BR, 258), see below
; The loop block costs 2 (LDI, LDIH) + 255 * NL + SR cycles with NL >= 1 and SR in 1..255, i.e. exactly every BRS from 258 up
; (BRS 258..512: NL = 1, SR = BRS - 257; 513: NL = 2, SR = 1). 258 is therefore the smallest clamp the formula supports; it only
; keeps the constants of the block that is not used valid (SLOW = 0 for BR <= 510). A bigger clamp (513 was used) would pad
; BR = 511 and 512, which do use the loop, by up to 2 cycles.
.equ NL     ((BRS - 3) / 255)                        ; rounds of 255 cycles
.equ SR     (BRS - 2 - 255 * NL)                     ; 1..255 cycles
; PER must fit the 16-bit PERIOD register (`li r0, PER`): SCK_HZ >= CLK / 131072 (458 Hz at 60 MHz). Below it this constant
; divides by zero, so the assembler stops on the next line with the name of the limit.
.equ SCK_HZ_BELOW_MINIMUM_CLK_DIV_131072 (1 / (1 + ((65535 - PER) >> 40)))

        li   r0, PER
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        ldi  r0, 1
        mts  mode, r0               ; MSB first
        setp d0=0, d1=1, ck=CPOL    ; CS_n high, SCK at its idle level
        sete d0=1, d1=1, ck=1

idle:   pull                        ; first byte of a frame (stalls until the host sends it)
        setp d1=0                   ; CS_n low
        dly  CS_SETUP
byte:   sync 5                      ; start a tick grid; 5 cycles of CS / MOSI setup before the first edge
go:     jmp  (PRE0 + CPHA * (LB - PRE0))
PRE0:   out  d0                     ; CPHA=0 only: bit 7 on MOSI before the first edge
LA:     @in  i0, side=t             ; CPHA=0: sample + leading edge.  CPHA=1: sample + trailing edge
        br   bd, (done + CPHA * (done1 - done))   ; 8 bits in
LB:     @out d0, side=t             ; CPHA=0: next bit + trailing edge.  CPHA=1: bit + leading edge
        jmp  LA
done:   @tgl 16                     ; CPHA=0 only: the last trailing edge
        br   !tag, (more + SLOW * (smore - more))
        jmp  last
done1:  br   !tag, (more + SLOW * (smore - more))   ; CPHA=1 only: SCK is idle already after the 8th sample edge, no tick
        @tgl 0                      ; last byte of the frame: one tick of hold before CS_n rises
last:   @setp d1=1                  ; CS_n high one tick after the last edge (two ticks with CPHA=1)
        push tag
        dly  8                      ; CS_n high time
        jmp  idle
more:   push
        pull                        ; next byte of the frame
        dly  BA
        dly  BB
        sync BP
        jmp  go
smore:  push
        pull
        ldi  r1, (NL & 255)
        ldih r1, (NL >> 8)
slp:    dly  254
        djnz r1, slp
        dly  SR
        sync BP
        jmp  go
