; i2c_ctrl.asm - I2C controller (master), open drain, clock stretching aware.
;
; Pins (slots, routed by the host with route_out(..., od=True)):
;   out d0 = SDA   (open drain: out 0 pulls low, out 1 releases; oe d0 is kept on)
;   out ck = SCL   (open drain, same)
;   in0 = SDA pin, in1 = SCL pin (the same pads, read back to see the wired-AND level)
;
; Defines (override with the assembler's defines / Chip.load_asm kwargs):
;   TICK  tick period in cycles (integer part)   default 125 -> ~95 kHz
;   FRAC  tick period fraction, 1/256 cycle      default 0
;   One SCL cycle is 5 ticks plus about 5 cycles of input-synchroniser delay:
;     100 kHz: TICK=125   400 kHz: TICK=31   ~1 MHz: TICK=12, FRAC=102 (62 cycles)
;   SCL low is 3 ticks, SCL high 2 ticks. START/STOP set-up, hold and bus-free times are 3 ticks.
;
; Bit cell (ticks 0..4, SCL low at the start):  0 SDA out | 1 - | 2 SCL release | 3 sample SDA | 4 SCL low
;   After the release the lane waits for SCL to really go high (clock stretching), then
;   re-syncs the timer so the high time counts from the true rising edge.
;
; FIFO protocol. TX FIFO: a byte with tag=1 is a command, bytes with tag=0 are write data.
;   0x01       START (or repeated START if a transfer is open)         -> no result
;   0x02       STOP (ignored if no transfer is open)                    -> no result
;   0x80 | n   WRITE n bytes (n = 1..63), n data bytes (tag 0) follow
;              the bytes are clocked out one by one, the first NACK stops the output
;              (the rest of the data is dropped)                        -> 1 result byte, tag 1:
;              number of bytes that were ACKed (n = all ACKed, 0 = e.g. address NACK)
;   0x40 | n   READ n bytes (n = 1..63), all ACKed except the last, which is NACKed
;                                                                       -> n result bytes, tag 0
; The address byte is just the first byte of a WRITE: START, WRITE 1 [addr<<1|rw], ...
; Unknown commands are ignored. Data bytes with no command in front of them are skipped.
; Registers: r0 count, r1 scratch, r2 bit counter, r3 byte read, r4 ACK count, r5 nack seen,
;            r6 9th bit pattern, r7 transfer open.
; Assumptions for the static timing checker: FIFO stalls (pull/psh) only happen with SCL low,
; where a tick grid does not matter (every byte starts with a fresh sync).

.equ TICK 125
.equ FRAC 0
.period TICK

init:
    setp d0=1, ck=1
    sete d0=1, ck=1
    li   r0, TICK
    mts  period, r0
    ldi  r0, FRAC
    mts  frac, r0
    ldi  r0, 1              ; MODE.MSB: both shifters MSB first
    mts  mode, r0
    ldi  r7, 0

main:
    pull
    br   !tag, main         ; only commands (tag 1) are accepted here
    mfs  r0, osr
    cmpi r0, 1
    br   z, do_start
    cmpi r0, 2
    br   z, do_stop
    cmpi r0, 0x80
    br   c, do_write
    cmpi r0, 0x40
    br   c, do_read
    jmp  main

do_start:
    call i2c_start
    ldi  r7, 1
    jmp  main

do_stop:
    cmpi r7, 0
    br   z, main
    call i2c_stop
    ldi  r7, 0
    jmp  main

do_write:
    ldi  r1, 0x3F
    and  r0, r1             ; n
    ldi  r4, 0
    ldi  r5, 0
    ldi  r6, 0x80           ; 9th bit: release SDA, the target ACKs
w_next:
    cmpi r0, 0
    br   z, w_done
    pull
    cmpi r5, 0
    br   !z, w_skip
    call xbyte
    br   bit, w_nack        ; bit = 1: NACK
    addi r4, 1
    jmp  w_skip
w_nack:
    ldi  r5, 1
w_skip:
    addi r0, -1
    jmp  w_next
w_done:
    mov  r1, r4
    ldih r1, 1              ; tag 1
    psh  r1
    jmp  main

do_read:
    ldi  r1, 0x3F
    and  r0, r1
    br   z, main
r_next:
    ldi  r1, 0xFF           ; all ones: SDA stays released
    mts  osr, r1
    ldi  r6, 0x00           ; ACK (SDA low) ...
    cmpi r0, 1
    br   !z, r_go
    ldi  r6, 0x80           ; ... except for the last byte
r_go:
    call xbyte
    mfs  r3, isr
    psh  r3
    djnz r0, r_next
    jmp  main

; Clocks osr out on SDA while sampling SDA into isr (8 bits), then the 9th bit from r6.
; Returns isr = byte seen on the wire, bit = 9th bit seen (0 = ACK).
xbyte:
    sync 1/1
    ldi  r2, 8
xb8:
    @out d0                 ; tick 0
    dly.t 1                 ; tick 1
    @setp ck=1              ; tick 2: release SCL
    wait p1                 ; target may stretch
    sync 1/1
    @in  i0                 ; tick 3
    @setp ck=0              ; tick 4
    djnz r2, xb8
    mts  osr, r6
    @out d0
    dly.t 1
    @setp ck=1
    wait p1
    sync 1/1
    @drop i0
    @setp ck=0
    ret

; Entry: SCL low (open transfer) or bus idle (SCL = SDA = 1). Exit: SCL low, SDA low.
i2c_start:
    sync 1/1
    @setp d0=1
    dly.t 1
    @setp ck=1
    wait p1
    sync 1/1
    dly.t 2
    @setp d0=0              ; START: 3 ticks after SCL high
    dly.t 2
    @setp ck=0              ; 3 ticks hold
    ret

; Entry: SCL low. Exit: bus idle, 3 ticks of bus free time.
i2c_stop:
    sync 1/1
    @setp d0=0
    dly.t 1
    @setp ck=1
    wait p1
    sync 1/1
    dly.t 2
    @setp d0=1              ; STOP
    dly.t 3
    ret
