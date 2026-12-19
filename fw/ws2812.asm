; ws2812.asm -- WS2812 / SK6812 LED strip driver, 800 kHz, exact bit times.
;
; Pin (lane slot): DIN = D0 (push-pull)   route_out(pin, lane, "d0")
;
; Defines (in ticks of TICK cycles; at 60 MHz the defaults give 50 ns ticks):
;   TICK      cycles per tick (3)
;   BIT       ticks per bit      (25 -> 1.25 us, 800 kHz)
;   T0H       high ticks of a 0  (8  -> 400 ns)
;   T1H       high ticks of a 1  (16 -> 800 ns)
;   RESET_US  low time after a frame, in us (60; the strip latches after >= 50)
;
; FIFO protocol (host -> lane): the pixel bytes in the order the strip wants them (G, R, B for a WS2812),
;   each bit MSB first. The LAST byte of a frame must be sent with the tag set (send(..., tag_last=True)):
;   after it the line goes low for RESET_US and the strip latches. The next frame can follow immediately.
; Every bit is: DIN high for T0H, then `out` puts the bit on DIN (a 0 falls, a 1 stays high) at exactly T0H,
; a 1 falls at exactly T1H, the bit ends at BIT. All three edges are `@` instructions on the tick grid, so
; LATE reports a missed edge (for example when the host cannot keep the FIFO filled).
; If the FIFO runs dry in the middle of a frame the line stays low until data arrives (the strip may latch).

.equ TICK     3
.equ BIT      25
.equ T0H      8
.equ T1H      16
.equ RESET_US 60

.period TICK

        li    r1, TICK
        mts   period, r1
        ldi   r1, 0b11           ; MSB first, automatic pull of the next byte
        mts   mode, r1
        setp  d0=0
        sete  d0=1

frame:  pull                     ; first byte of a frame (the tag of the previous one stopped the automatic pull)
        sync  TICK

bit:    @setp d0=1               ; tick 0: rising edge
        dly.t T0H - 1
        @out  d0                 ; tick T0H: the bit on DIN, a 0 falls here
        dly.t T1H - T0H - 1
        @setp d0=0               ; tick T1H: a 1 falls here
        dly.t BIT - T1H - 3
        br    oe, bend           ; the byte was the last one in the osr and nothing is waiting
        dly.t 2
        jmp   bit

bend:   br    tag, gap           ; tagged: the frame is complete
        wait  txne               ; underrun in the middle of a frame
        sync  TICK
        jmp   bit

gap:    ldi   r1, RESET_US * 60 / 251 + 1
g1:     dly   250
        djnz  r1, g1
        jmp   frame
