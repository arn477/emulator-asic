; eth_rx.asm - 10BASE-T receiver, bit lane (lane A).  Feeds fw/eth_rx_buf.asm (lane B) through the FIFO link.
;
; PURPOSE
;   Recovers the Manchester stream (6 cycles per bit at 60 MHz), finds the SFD, shifts the data bits into bytes with
;   the IN instruction (APUSH pushes every byte into lane B's TX FIFO), steps the CRC unit over data and FCS, detects the
;   end of the frame by a timeout and sends lane B a tagged end marker with the CRC verdict.
;   Lane B (eth_rx_buf.asm) stores the frame and hands it to the host.  The host must set the SRC register so that
;   lane B is fed by this lane (SRC value 4+lane_A for lane B).
;
; PINS
;   in0 = RD+ (single ended is enough: idle and negative are both low, positive is high).  Nothing else is used.
;
; DEFINES
;   none.
;
; FIFO PROTOCOL (this lane -> lane B TX FIFO, 9 bit entries {tag, data})
;   tag 0            one received byte (preamble and SFD are not sent)
;   {1, 0x00}        start of frame marker, pushed right after the SFD
;   {1, 0x80|s}      end of frame marker; s bit 0 = CRC residue good (data + FCS), s bit 1 = bit alignment error
;                    (the frame did not end on a byte boundary).  The last 4 bytes before it are the FCS.
;
; METHOD (no sampling clock; the edges themselves are the clock)
;   Manchester always has an edge in the middle of a bit (rising = 1) and an extra edge at the bit boundary when two
;   equal bits follow.  Let e be the cycle in which the lane sees a mid-bit edge.  The preamble has mid-bit edges only,
;   6 cycles apart, rising and falling alternately.  The first boundary edge is inside the SFD (last two bits 1,1).
;   Hunt (no timer): per edge, `drop i0,nrzi` at e+4 samples the level and compares it with the level sampled at e-2+4
;   of the previous iteration.  In the preamble the levels alternate (bit = 0).  At the SFD the boundary edge (e+3)
;   has already flipped the level at e+4, so the level equals the previous one: bit = 1.  The next wait takes the
;   mid-bit edge of the last SFD bit, `br bit,found` follows.  The loop is two copies of 5 instructions so that the
;   closing jump does not move the sample (the second copy jumps at e+3 to the DROP that precedes the first copy).
;   Data (per bit, e = mid-bit edge cycle):
;     e    wait.t edge     issues at the edge, or at the timeout tick (see sync)
;     e+1  in i0,crc       the level after the edge is the bit (rising = 1); boundary edges are >= e+2 away
;     e+2  sync 8          next timeout tick at e+10, clears pend
;     e+3  br z,eof        Z=1 means the wait timed out: frame over
;     e+4  jmp dloop       back, so that the next wait.t starts at e+5
;   The next mid-bit edge is at e+6 +-1 and the boundary edge (if any) at e+3 +-1 as seen by the lane, so a wait starting
;   at e+5 never takes a boundary edge and never misses a mid-bit edge, as long as two edges that are 3 cycles apart are
;   seen at most 2 cycles apart in the worst case (jitter below +-8 ns, one 60 MHz cycle is 16.7 ns).  100 ppm is
;   0.0006 cycles per bit and is removed again by each edge.
;   Frame end: the line stays positive for TP_IDL (>= 250 ns = 15 cycles) after the last edge.  The wait.t times out at
;   e+10; the IN that follows the timeout still executes (before br z) and samples that positive level, so exactly one
;   extra bit with value 1 is shifted into ISR/CRC.  The CRC residue of a good frame is 0xDEBB20E3, after the extra step
;   it is 0x6F5D9071 (extra bit 1) or 0x82E51351 (extra bit 0), and ICNT is 1.  The code checks that.

; CYCLE BUDGET (per data bit, 6 cycles between two mid-bit edges, 5 used by the loop)
;   e    wait.t edge        1   issues in the cycle the edge is seen
;   e+1  in i0,crc          1   sample + CRC + shift (+ push every 8th bit)
;   e+2  sync 8             1
;   e+3  br z,eof           1
;   e+4  jmp dloop          1   -> wait.t at e+5, listens for the mid-bit edge in e+5 .. e+7 and times out at e+10
;   Tolerance: edges 5..7 cycles apart (nominal 6) and jitter of the boundary edge up to +-1 cycle.
;
; LIMITS
;   Frames arriving while lane B is still handing the previous one to the host are lost, see eth_rx_buf.asm.  The lane
;   itself needs about 20 cycles after the end of a frame (before the idle TP_IDL fall) and then waits for the next edge.
;   A link pulse looks like two preamble edges and is ignored (no SFD, no data).
;   Register use: r0,r1 CRC halves, r2 status, r3,r4 constants, r5 start marker, r6 data mode.

.equ MODE_DATA 0x04              ; APUSH

start:
    ldi  r0, 8
    mts  period, r0
    li   r0, 0x8320              ; reflected CRC-32 polynomial 0xEDB88320
    mts  polyl, r0
    li   r0, 0xEDB8
    mts  polyh, r0
    ldi  r6, MODE_DATA
    li   r5, 0x100               ; {tag, 0}: start of frame marker

idle:
    ctl  clr, crcinit
    mts  mode, r6
    drop i0                      ; lvl = idle level
    ldi  r0, 0
    mts  osr, r0
    out  d3                      ; bit = 0
    jmp  w1
t:  drop i0, nrzi                ; (from the second copy) level at e+4 equals the previous one: bit = 1
w1:
    wait edge
    br   bit, found
    nop
    nop
    drop i0, nrzi
w2:
    wait edge
    br   bit, found
    nop
    jmp  t
found:                           ; e+2: the next mid-bit edge is the first data bit, at about e+6
    psh  r5                      ; start of frame marker
    sync 8
    nop
dloop:
    wait.t edge
    in   i0, crc
    sync 8
    br   z, eof
    jmp  dloop
; ------------------------------------------------------------------ end of frame
eof:
    mfs  r0, crcl
    mfs  r1, crch
    br   bit, ext1
    li   r3, 0x1351              ; residue after an extra 0 bit
    li   r4, 0x82E5
    jmp  chk
ext1:
    li   r3, 0x9071              ; residue after an extra 1 bit
    li   r4, 0x6F5D
chk:
    ldi  r2, 0x80
    cmp  r0, r3
    br   !z, nocrc
    cmp  r1, r4
    br   !z, nocrc
    addi r2, 1                   ; CRC good
nocrc:
    mfs  r0, cnt                 ; icnt in bits 7:4: one extra bit shifted in -> 1
    ldi  r3, 0xF0
    and  r0, r3
    cmpi r0, 0x10
    br   z, aligned
    addi r2, 2                   ; alignment error
aligned:
    ldih r2, 1                   ; tag
    psh  r2
    jmp  idle
