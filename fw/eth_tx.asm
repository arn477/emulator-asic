; eth_tx.asm - 10BASE-T transmitter, one lane.  Manchester at 10 Mbit/s = 6 cycles per bit at 60 MHz.
;
; PURPOSE
;   Takes Ethernet frames (destination MAC .. payload, no preamble, no FCS) from the host through the lane's TX
;   FIFO, and puts them on a differential pair as 10BASE-T: preamble + SFD, data, FCS, TP_IDL, inter-frame gap.
;   When idle it sends a normal link pulse every LP_PERIOD*LP_COUNT cycles (16 ms by default).
;
; WHY STORE-AND-FORWARD
;   The wire needs a byte every 48 cycles.  The host SPI cannot deliver that: at most clk/8 means 64 cycles per
;   byte, and in practice 100+ with command and level polling.  So the lane first collects the whole frame into
;   its own memory (two bytes per word, as the host pushes them), computes the FCS with the CRC unit while
;   collecting, and only then sends.  The lane memory also holds the program, so the largest frame is
;   about 2*(512-BUF-4) bytes minus the 8 byte preamble image, see "Limits".  No second lane is needed.
;
; PINS (lane output slots; route them with the pin crossbar)
;   d0 = TD+, d1 = TD-  (a differential pair: d1 is always !d0 while sending; idle is d0 = d1 = 0)
;   d3 is used as a dummy sink for the CRC steps of the collect phase, do not route it.
;   uio pins also need the output enables, which the program sets (SETE d0, d1).
;
; DEFINES (assembler -D name=value)
;   BUF        first word of the frame buffer (default 128).  Words BUF..BUF+3 hold the constant preamble + SFD image
;              (written once at start), the frame follows.  Code must end below BUF.
;   LP_PERIOD  timer period in cycles used while idle (default 4000)
;   LP_COUNT   number of periods between link pulses (default 240): 4000*240 cycles = 960000 cycles = 16.0 ms.
;              LP_PERIOD must be <= 65535 and LP_COUNT <= 65535.  Tests shorten them.
;   MINLEN     frames are padded with zero bytes to this many bytes before the FCS (default 60 = 64 with FCS).
;
; HOST INTERFACE: LOAD
;   Besides the program, the host loads zeros into the frame buffer, words BUF+4 .. 511, before starting the lane (the SRAM
;   powers up with random contents and the host cannot write a running lane's memory).  The send loop prefetches the
;   next word of the image (ld r3, [r4+1], see TIMING), so at the last word of a frame it reads the word after the image;
;   with the buffer zeroed that word is a known 0 for every frame length (it lies in BUF+4 .. 511, or wraps to word 0, which is
;   code, when the image fills the buffer) and neither r3 nor the OSR ever holds RAM that nothing wrote.  Words BUF..BUF+3
;   (the preamble image) are written by the program itself.
;
; FIFO PROTOCOL
;   Host -> lane (TX FIFO): the bytes of one frame, the last one pushed with the tag set (DATAT register / send(...,
;   tag_last=True)).  A frame without a tagged last byte is never sent; link pulses stop while a frame is being
;   collected.  Frames longer than the buffer are dropped (the whole frame is consumed, nothing is sent).
;   The lane never writes to its RX FIFO.  Several frames may be queued: the FIFO takes the next frame's first
;   bytes while the current one is on the wire; the rest waits in the host.
;
; TIMING (all @ instructions use period 3 = one half bit; Manchester: bit b is sent as !b then b)
;   cycles per bit : 6 = 2 half bits, each half bit starts with an @ instruction (A: @out, S: @stuff).
;   The OUT sends the first half (inverted data bit, pair = d0 and d1) and shifts OSR; the STUFF sends !bit with
;   the inverted polarity, i.e. the data bit again, without touching OSR.  The CRC is not stepped on the wire.
;
;   slot  instr                     cycles   notes
;   t+0   @out d0,inv,pair           1       first half bit (period 3, tick)
;   t+1   E: swap r2,r3 | O: ld r3   1 | 2   byte prefetch, idempotent, repeated every bit of the byte
;   t+2   E: nop       | O: (ld)     1 |     free
;   t+3   @stuff d0,inv,pair         1       second half bit
;   t+4   nop                        1       free
;   t+5   djnz r1,loop               1       bit counter, taken for bits 0..6; the 8th bit is peeled:
;   peeled last bit of a byte (same A/S, tail work in the gaps):
;   t+1   mts osr,rX                 1       next byte (E: high byte in r2, O: low byte of the next word in r3)
;   t+2   ldi r1,7                   1       bit counter reload
;   t+4   O: addi r4,1 | E: nop      1       word pointer
;   t+5   djnz r0,other              1       byte counter; falls through to the end of frame code
;   Every @ is followed by at most 2 cycles before the next @ (budget 3), the checker proves slack >= 0 and the hardware
;   LATE flag stays 0.  E and O are the two variants for the low and high byte of a memory word.
;
;   End of frame: after the last data bit the line is driven positive at the next bit boundary (needed when the last
;   bit was 0), held for 19 cycles = 317 ns (TP_IDL >= 250 ns), then idle.  The inter-frame gap is 600+ cycles (10 us,
;   802.3 asks 9.6 us).  The link pulse is 6 cycles = 100 ns positive.
;
; LIMITS
;   Frame buffer: words BUF+4 .. 511 with the 2 words of the FCS and any pad included, i.e. with BUF=128 about
;   2*(512-132) = 760 bytes including FCS (about 756 bytes from the host).  Code size is 124 words; lower BUF if
;   you need larger frames, but BUF must stay above the code.
;   Register use: r0 byte / byte counter, r1 bit counter, r2 high byte prefetch, r3 word / loop temp, r4 word pointer,
;   r5 byte count, r6 overflow flag, r7 buffer limit.

.equ BUF        128
.equ BUFEND     512
.equ LP_PERIOD  4000
.equ LP_COUNT   240
.equ MINLEN     60
.equ LIMIT      (BUFEND - 2)

start:
    sete d0=1, d1=1
    setp d0=0, d1=0
    li   r0, 0x8320              ; reflected CRC-32 polynomial 0xEDB88320
    mts  polyl, r0
    li   r0, 0xEDB8
    mts  polyh, r0
    li   r4, BUF                 ; preamble (7 x 0x55) and SFD (0xD5) as the first 4 words of the image
    li   r0, 0x5555
    st   r0, [r4]
    st   r0, [r4+1]
    st   r0, [r4+2]
    li   r0, 0xD555
    st   r0, [r4+3]

; ------------------------------------------------------------------ idle: link pulses, wait for a frame
idle:
    li   r0, LP_PERIOD
    mts  period, r0
    li   r2, LP_COUNT
wt:
    wait.t txne                  ; Z=0: the TX FIFO has data, Z=1: a period elapsed
    br   !z, collect
    djnz r2, wt
    setp d0=1, d1=0              ; link pulse: positive for 6 cycles
    dly  5
    setp d0=0, d1=0
    li   r2, LP_COUNT
    jmp  wt

; ------------------------------------------------------------------ collect the frame, CRC on the fly
collect:
    ctl  crcinit
    li   r4, BUF+4
    ldi  r5, 0
    ldi  r6, 0
    li   r7, LIMIT
cb:
    pop  r0                      ; {0, tag, data}
    mts  osr, r0                 ; otag = tag
    br   tag, last
    call append
    jmp  cb
last:
    call append
    cmpi r6, 0
    br   !z, idle                ; overflow: frame dropped
pad:
    cmpi r5, MINLEN
    br   c, padok
    ldi  r0, 0
    call append
    jmp  pad
padok:
    li   r7, BUFEND              ; the FCS may use the last words
    mfs  r0, crcl
    mfs  r2, crch
    not  r0, r0
    not  r2, r2
    call append                  ; FCS, low byte first
    swap r0, r0
    call append
    mov  r0, r2
    call append
    swap r0, r0
    call append

; ------------------------------------------------------------------ send
    li   r4, BUF
    mov  r0, r5
    addi r0, 8                   ; + preamble and SFD
    ld   r3, [r4]
    ldi  r1, 3
    mts  period, r1
.period 3
    sync 3
    mts  osr, r3                 ; 0x55
    ldi  r1, 7
E_top:                           ; low byte of the word at r4 is in OSR
    @out   d0, inv, pair
    swap r2, r3                  ; r2 = high byte in bits 7:0
    nop
    @stuff d0, inv, pair
    nop
    djnz r1, E_top
    @out   d0, inv, pair         ; last bit of the byte
    mts  osr, r2
    ldi  r1, 7
    @stuff d0, inv, pair
    nop
    djnz r0, O_top
    @setp  d0=1, d1=0            ; bit boundary after the last bit
    jmp  txend

O_top:                           ; high byte in OSR, next word is r4+1
    @out   d0, inv, pair
    ld   r3, [r4+1]
    @stuff d0, inv, pair
    nop
    djnz r1, O_top
    @out   d0, inv, pair
    mts  osr, r3
    ldi  r1, 7
    @stuff d0, inv, pair
    addi r4, 1
    djnz r0, E_top
    @setp  d0=1, d1=0
    jmp  txend
.period 0

txend:
    dly  17                      ; TP_IDL: positive for 19 cycles in total, then idle
    setp d0=0, d1=0
    dly  200                     ; inter-frame gap
    dly  200
    dly  200
    jmp  idle

; ------------------------------------------------------------------ append byte r0 to the image
; in: r0 (bits 7:0), r4 word pointer, r5 count, r7 limit.  Steps the CRC.  Clobbers r1, r3.
append:
    mts  osr, r0
    mfs  r1, osr                 ; r1 = r0 & 0xFF
    ldi  r3, 8
ac:
    out  d3, crc
    djnz r3, ac
    shr  r3, r5                  ; C = low bit of the count: 1 = high byte of the current word
    br   c, ahi
    cmp  r4, r7
    br   c, aovf
    st   r1, [r4]
    addi r5, 1
    ret
ahi:
    ld   r3, [r4]
    swap r1, r1
    or   r3, r1
    st   r3, [r4]
    addi r4, 1
    addi r5, 1
    ret
aovf:
    ldi  r6, 1
    ret
