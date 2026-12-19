; i2c_target.asm - I2C target acting as a 24C02-like EEPROM (256 bytes, 8-byte write pages).
;
; Pins (slots): out d0 = SDA, open drain (out 0 pulls low, out 1 releases; oe d0 kept on).
;   in0 = SCL pin, in1 = SDA pin (the pad read back). The target never drives SCL: it does not
;   stretch, because every response (ACK, next data bit) is ready within ~10 cycles of the SCL fall.
;
; Defines: ADDR  7-bit address (default 0x50). It ACKs only this address, never the general call.
;          Data memory: one byte per 16-bit word at words 256..511 (DATA_BASE is fixed at 0x100,
;          the program must stay below it). The host can preload or read it through the SPI
;          memory port while the lane is stopped.
;
; Behaviour: write = [ADDR<<1] [word address] [data...]  (data stored at the pointer, which wraps
;   inside its 8-byte page); read = [ADDR<<1|1] then bytes from the pointer, which auto-increments
;   and wraps at 256 (current address read, or after a write with only the word address ->
;   random read). START and STOP are detected at any point (while SCL is high SDA must not
;   change); an unknown address makes the target ignore the bus until the next START.
;   No FIFO protocol; the TX/RX FIFOs are unused.
;
; Registers: r1 scratch, r2 bit counter, r3 received byte, r4 data byte, r5 pointer 0..255,
;            r7 saved link register. No tick timer is needed: all work is edge triggered on the
;            pins. .period is set to the 60 MHz / 1 MHz bit cell for the checker (no @ here).
.equ ADDR 0x50
.period 60

init:
    setp d0=1
    sete d0=1
    ldi  r0, 1              ; MODE.MSB
    mts  mode, r0
    ldi  r5, 0
    jmp  idle_wait

; ---- bus idle: wait for START (SDA falling while SCL high), armed once SCL = SDA = 1
idle_wait:
    br   !p0, idle_wait
    br   !p1, idle_wait
idle:
    br   !p0, idle_wait     ; SCL low: disarm
    br   !p1, idle_chk
    jmp  idle
idle_chk:                   ; SDA low: START only if SCL is still high (SDA may change with the SCL fall)
    br   !p0, idle_wait
    jmp  ev_start

ev_stop:
    jmp  idle

ev_start:
    wait !p0                ; START hold: SCL still high
    call rxbyte             ; address byte
    mov  r1, r3
    shr  r1
    cmpi r1, ADDR
    br   !z, idle           ; not for us: stay silent
    setp d0=0               ; ACK
    ldi  r1, 1
    tst  r3, r1
    br   !z, rd_start
    ; write: ACK clock, then the word address
    wait p0
    wait !p0
    setp d0=1
    call rxbyte
    setp d0=0
    mov  r5, r3
    wait p0
    wait !p0
    setp d0=1
wr_data:
    call rxbyte
    setp d0=0               ; ACK first, then store while the ACK clock runs
    mov  r1, r5
    ldih r1, 1
    st   r3, [r1]
    addi r5, 1
    ldi  r1, 7
    tst  r5, r1
    br   !z, wr_ack
    addi r5, -8             ; wrap inside the page
wr_ack:
    wait p0
    wait !p0
    setp d0=1
    jmp  wr_data

; ---- read: r5 is the address of the byte being sent. The first byte is fetched during the ACK
;      clock and bit 7 is driven right at its falling edge; the next byte is prefetched in the ACK window
;      of each byte and the pointer moves on after every byte sent (also the NACKed last one).
rd_start:
    mov  r1, r5
    call fetch
    wait p0
    wait !p0
tx_byte:
    ldi  r2, 8
tx_bit:
    out  d0                 ; MSB first from osr
    wait p0
    wait !p0
    djnz r2, tx_bit
    setp d0=1               ; release for the master's ACK
    mov  r1, r5
    addi r1, 1
    call fetch              ; next byte ready in osr (the one after the one just sent)
    wait p0
    drop i1                 ; bit = 1: NACK
    addi r5, 1
    ldih r5, 0              ; mod 256
    ldi  r2, 8
    wait !p0
    br   bit, idle_wait
    jmp  tx_bit

; osr = mem[r1 mod 256]  (r1 may be 256 after the increment: bit 8 is forced to 1 anyway)
fetch:
    ldih r1, 1
    ld   r4, [r1]
    mts  osr, r4
    ret

; ---- one bit: waits for SCL high, samples SDA, returns when SCL falls.
;      SDA moving while SCL is high jumps to ev_start / ev_stop.
getbit:
    wait p0
    drop i1
    br   bit, gb_hi1
gb_hi0:
    br   !p0, gb_done
    br   p1, gb_chk0
    jmp  gb_hi0
gb_hi1:
    br   !p0, gb_done
    br   !p1, gb_chk1
    jmp  gb_hi1
gb_chk0:                    ; SDA rose: STOP only if SCL is still high. A master may change SDA at the
    br   !p0, gb_done       ; very cycle SCL falls (hold time 0), which the two separate reads can straddle.
    jmp  ev_stop
gb_chk1:
    br   !p0, gb_done
    jmp  ev_start
gb_done:
    ret

; r3 = next 8 bits, MSB first
rxbyte:
    mfs  r7, lr
    ldi  r2, 8
    ldi  r3, 0
rx_l:
    call getbit
    shlb r3
    djnz r2, rx_l
    mts  lr, r7
    ret
