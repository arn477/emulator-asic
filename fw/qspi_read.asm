; qspi_read.asm - SPI NOR flash quad output read (command 0x6B), chip is the master, SPI mode 0.
;
; Purpose : performs one 0x6B read per request: command 0x6B, 24-bit address and 8 dummy clocks on IO0 (single bit),
;           then COUNT bytes with 4 bits per clock on IO0..IO3 (`in4`), and returns them to the host.
; Pins    : out slots  d0 = IO0 (MOSI, released before the data phase),  d1 = CS_n,  ck = SCK;
;           in slots  i0..i3 = IO0..IO3 (route all four to the flash pins; IO2/IO3 are never driven by the chip, so
;           the board must pull them high for the command phase, as flash WP#/HOLD# need).
; Defines : SCK_HZ SCK frequency in Hz (default 4000000; half period = CLK/(2*SCK_HZ) cycles, fraction carried by the
;           tick timer), CLK chip clock in Hz (default 60000000). The half period must be at least 2 cycles; the
;           flash data is sampled 2 cycles before the SCK falling edge reaches the pad, so SCK up to 15 MHz (half
;           period 2, the minimum) works against the simulation flash model, which has no output delay.
; FIFO    : TX FIFO (host -> lane): one request = 4 bytes A23..16, A15..8, A7..0, COUNT (COUNT 0 means 256 bytes).
;           RX FIFO (lane -> host): COUNT data bytes, the last one with tag 1. The RX FIFO is never overrun: before each byte
;           the lane waits for room (SCK stays low meanwhile), so no `late` is ever produced by a slow host.
; Timing  : every SCK edge is an `@` instruction on the tick timer (2 ticks per SCK period). The command/address bit loop
;           has 1 instruction between ticks, the data loop 0 (4 ticks in a row per byte). The grid is restarted with
;           `sync` before every byte, so FIFO stalls never matter. The flash data is sampled by `@in4` that also
;           produces the falling edge (`side=t`).

.equ SCK_HZ 4000000
.equ CLK    60000000
.equ HQ     ((CLK * 256 + SCK_HZ) / (2 * SCK_HZ))
.equ PER    (HQ >> 8)
.equ FRC    (HQ & 255)
.period PER

        li   r0, PER
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        ldi  r0, 1
        mts  mode, r0               ; MSB first: first nibble is the high one
        setp d0=0, d1=1, ck=0       ; CS_n high, SCK low
        sete d1=1, ck=1

idle:   wait txne                   ; a request arrived
        dly  8                      ; CS_n high time
        setp d1=0                   ; CS_n low
        sete d0=1                   ; drive IO0
        ldi  r1, 0x6B
        mts  osr, r1                ; command byte
        ldi  r3, 4                  ; command + 3 address bytes
nextb:  out  d0                     ; bit 7 on IO0
        sync 4                      ; setup time before the first rising edge
        ldi  r2, 7
bl:     @tgl ck                     ; rising edge: the flash samples IO0
        @out d0, side=t             ; falling edge and the next bit
        djnz r2, bl
        @tgl ck                     ; rising edge of bit 0
        @tgl ck                     ; falling edge
        pull                        ; next address byte, finally the COUNT byte
        djnz r3, nextb

        mfs  r5, osr                ; COUNT
        cmpi r5, 0
        br   !z, hasn
        ldi  r5, 0
        ldih r5, 1                  ; 0 means 256
hasn:   sete d0=0                   ; release IO0: the flash drives it from now on
        sync 3
        ldi  r2, 8
dl:     @tgl ck                     ; 8 dummy clocks
        @tgl ck
        djnz r2, dl

rd:     cmpi r5, 1                  ; Z = this is the last byte (flags survive the `@` instructions below)
        wait rxnf                   ; room in the RX FIFO? (SCK is low, nothing is timed here)
        sync 3
        @tgl ck                     ; rising edge
        @in4 side=t                 ; sample high nibble + falling edge
        @tgl ck
        @in4 side=t                 ; low nibble, byte complete (APUSH is off: push below)
        br   z, last
        push
        addi r5, -1
        jmp  rd
last:   @setp d1=1                  ; CS_n high one tick after the last falling edge
        push tag
        jmp  idle
