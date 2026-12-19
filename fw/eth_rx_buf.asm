; eth_rx_buf.asm - 10BASE-T receiver, buffer lane (lane B).  Companion of fw/eth_rx.asm (lane A).
;
; PURPOSE
;   Lane A decodes the wire at 6 cycles per bit and has no spare cycles; this lane stores the frame it pushes into
;   lane memory and then hands it to the host at SPI speed (the host cannot keep up with 48 cycles per byte).
;   Set the SRC register so that this lane is fed by lane A (value 4+lane_A for this lane).
;
; PINS
;   none.  The host reads this lane's RX FIFO (DATA / DATAT / LEVEL registers).
;
; DEFINES
;   BUF  first word of the frame buffer (default 112).  Code must end below BUF.
;
; FIFO PROTOCOL
;   In  (from lane A, TX FIFO): data bytes, {1,0x00} start of frame, {1,0x80|s} end of frame (see eth_rx.asm).
;   Out (RX FIFO to the host), per frame, nothing else:
;     byte 0  status: bit 0 = FCS good, bit 1 = not a whole number of bytes, bit 2 = a frame was lost since the last
;             report (it arrived while this lane was still delivering), bit 3 = frame longer than the buffer
;             (payload truncated), bit 4 = shorter than the 4 byte FCS
;     byte 1  length of the payload in bytes (without FCS), low byte
;     byte 2  length, high byte (tag set when the length is 0)
;     then `length` payload bytes, destination MAC first; the last one has the tag set.
;   While delivering, the lane keeps draining its TX FIFO so that lane A never stalls; whatever arrives is dropped.
;
; CYCLE BUDGET
;   Collecting: pop, mts osr, br tag, mfs, call store (about 14 cycles) per byte against 48 cycles per byte on the wire.
;   Delivering is limited by the host, nothing is time critical here.
;
; LIMITS
;   Buffer: words BUF..511, two bytes each, so 2*(512-112) = 800 bytes including the 4 byte FCS.  A frame that
;   arrives while the previous one is still being read out by the host is lost (status bit 2 of the next one); with
;   SPI at 7.5 Mbit/s the host should read the previous frame within about 10 us of the next preamble, or accept
;   losses.  There is no flow control on the wire, as with any 10BASE-T receiver.
;   Register use: r0 value to push, r1 status / temp, r2 remaining length, r3 word / temp, r4 word pointer, r5 count / length,
;   r6 overflow flag / temp, r7 "frame lost" flag.

.equ BUF     112
.equ BUFEND  512

start:
    ldi  r7, 0

wait_sof:                        ; ignore everything up to a start marker
    pop  r0
    mts  osr, r0
    br   !tag, wait_sof
    mfs  r1, osr
    cmpi r1, 0
    br   !z, wait_sof
frame:
    li   r4, BUF
    ldi  r5, 0
    ldi  r6, 0
bl:
    pop  r0
    mts  osr, r0
    br   tag, special
    mfs  r1, osr                 ; byte
    call store
    jmp  bl
special:
    mfs  r1, osr
    cmpi r1, 0
    br   z, frame                ; a new start marker: begin again
                                 ; else the end marker, r1 = 0x80 | s

; ------------------------------------------------------------------ deliver
    cmpi r5, 4
    br   c, lenok
    ldi  r5, 4                   ; shorter than the FCS: length 0
    ldi  r3, 0x10
    or   r1, r3
lenok:
    addi r5, -4                  ; payload length
    ldi  r3, 0x7F
    and  r1, r3                  ; drop the marker bit 7
    cmpi r6, 0
    br   z, nov
    ldi  r3, 8
    or   r1, r3
nov:
    cmpi r7, 0
    br   z, nolost
    ldi  r3, 4
    or   r1, r3
    ldi  r7, 0
nolost:
    mov  r0, r1                  ; status
    call send
    mts  osr, r5                 ; length low byte
    mfs  r0, osr
    call send
    swap r0, r5                  ; length high byte
    mts  osr, r0
    mfs  r0, osr
    cmpi r5, 0
    br   !z, hi_ok
    li   r1, 0x100               ; length 0: tag the last header byte
    or   r0, r1
    call send
    jmp  wait_sof
hi_ok:
    call send
    li   r4, BUF
    mov  r2, r5                  ; bytes left
dl:
    ld   r3, [r4]
    mts  osr, r3
    mfs  r0, osr                 ; low byte
    addi r2, -1
    br   !z, d1
    li   r1, 0x100               ; last byte: tag
    or   r0, r1
    call send
    jmp  wait_sof
d1:
    call send
    swap r0, r3                  ; high byte
    mts  osr, r0
    mfs  r0, osr
    addi r2, -1
    br   !z, d2
    li   r1, 0x100
    or   r0, r1
    call send
    jmp  wait_sof
d2:
    call send
    addi r4, 1
    jmp  dl

; ------------------------------------------------------------------ store byte r1 (count r5, pointer r4)
store:
    shr  r3, r5                  ; C = low bit of the count: 1 = high byte of the current word
    br   c, shi
    li   r3, BUFEND
    cmp  r4, r3
    br   c, sovf
    st   r1, [r4]
    addi r5, 1
    ret
shi:
    ld   r3, [r4]
    swap r1, r1
    or   r3, r1
    st   r3, [r4]
    addi r4, 1
    addi r5, 1
    ret
sovf:
    ldi  r6, 1
    ret

; ------------------------------------------------------------------ push r0 to the host, drain lane A meanwhile
send:
s1:
    br   txne, drain
    br   rxnf, s2
    jmp  s1
s2:
    psh  r0
    ret
drain:
    pop  r6                      ; r6 is free while delivering
    mts  osr, r6
    br   !tag, s1
    mfs  r6, osr
    cmpi r6, 0
    br   !z, s1                  ; end marker
    ldi  r7, 1                   ; a start marker: a frame is being lost
    jmp  s1
