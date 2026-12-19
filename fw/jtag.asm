; jtag.asm -- JTAG (IEEE 1149.1) shift engine, up to 10 MHz TCK.
;
; Pins (lane slots):  TCK = CK    TMS = D0    TDI = D1    TDO = in0
;   route_out(tck, lane, "ck"), (tms, lane, "d0"), (tdi, lane, "d1");  route_in(lane, i0=<tdo pin>)
;
; Defines:
;   HALF   cycles per half TCK period (default 3 -> TCK = 60/(2*3) = 10 MHz). Any value >= 3 works.
;
; FIFO protocol (host -> lane, one command after the other, each command is self contained):
;   byte 0      N low byte      N = number of TCK clocks (1..65535). N = 0 does nothing.
;   byte 1      N high byte
;   bytes 2..   ceil(N/4) vector bytes, the LAST ONE SENT WITH THE TAG BIT SET (send(..., tag_last=True)).
;               Clock k (k = 0 first) uses bits [2*(k%4)+1 : 2*(k%4)] of byte k//4:
;               the low bit is TMS, the high bit is TDI.
; Lane -> host: ceil(N/8) TDO bytes, TDO of clock k in bit k%8 of byte k//8 (LSB first). TDO is the level
;   at the rising edge of clock k (what a 1149.1 controller samples). A final partial byte is right
;   aligned (unused high bits are 0).
; TCK idles low. If the TX FIFO runs dry or the RX FIFO is full the clock pauses (TCK low, or high for
; RX), the stream stays correct; LATE is never set (resynchronised with `sync`).
; Timing assumption: no FIFO stalls inside the loop (they are handled by the slow paths below).

.equ HALF 3

.period HALF

        ldi   r1, 0
        mts   cnt, r1            ; ocnt = icnt = 0
        li    r1, 0x100
        mts   osr, r1            ; osr = 0, tag = 1: keeps APULL from eating the command header
        ldi   r1, 0
        mts   cnt, r1
        li    r1, HALF
        mts   period, r1
        ldi   r1, 0b0110         ; APULL | APUSH, LSB first
        mts   mode, r1
        setp  d0=0, d1=0, ck=0
        sete  d0=1, d1=1, ck=1

cmd:    pop   r0                 ; N low
        pop   r1                 ; N high
        swap  r1
        or    r0, r1
        br    z, cmd             ; N = 0: nothing to do
        mov   r5, r0
        ldi   r2, 7
        and   r5, r2             ; r5 = N % 8
        addi  r0, -1             ; r0 = clocks in the loop, the last clock is unrolled
        pull                     ; first vector byte (restarts the automatic pull)
        sync  HALF
        br    z, fin             ; N = 1
        jmp   first

; ---- one TCK clock per iteration: 6 cycles at HALF = 3
loop:   in    i0                 ; TDO of the previous clock (settled >= 5 cycles after its falling edge)
first:  @out2 side=0             ; TMS, TDI for this clock; TCK falls
        br    oe, nodata         ; TX FIFO dry and no byte pending
back1:  br    !rxnf, rxfull      ; RX FIFO full: the next `in` could stall
back2:  @setp ck=1               ; TCK rises
        djnz  r0, loop
        in    i0                 ; TDO of the clock before the last
fin:    @out2 side=0             ; last clock (its data byte is already in the osr)
        br    !rxnf, rxfull2
back3:  @setp ck=1
        nop                      ; keep the sample >= 5 cycles after the falling edge
        in    i0                 ; TDO of the last clock
        @setp ck=0

; ---- end of command: right align a partial TDO byte, discard unused vector bits
        cmpi  r5, 0
        br    z, done
        mfs   r1, isr
        ldi   r2, 8
        sub   r2, r5             ; r2 = 8 - n
sh:     shr   r1
        djnz  r2, sh
        psh   r1
done:   ldi   r1, 0
        mts   cnt, r1
        jmp   cmd

; ---- slow paths (TCK is held until data is available, then the grid is re-anchored)
nodata: wait  txne
        sync  HALF
        jmp   back1
rxfull: wait  rxnf
        sync  HALF
        jmp   back2
rxfull2: wait rxnf
        sync  HALF
        jmp   back3
