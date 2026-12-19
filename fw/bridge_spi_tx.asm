; bridge_spi_tx.asm - SPI write-only master fed from its TX FIFO (lane 1 of the bridge demo).
;
; Purpose : every byte popped from the TX FIFO is sent MSB first in SPI mode 0 as its own CS_n pulse. Fed by another
;           lane through SRC (ISA.md section 4) it turns a byte stream into SPI writes with no host involvement.
; Pins    : out slots d0 = MOSI, d1 = CS_n (active low), ck = SCK.
; Defines : SCK_HZ SCK frequency (default 1000000), CLK (60000000).
; FIFO    : TX FIFO (link -> lane): one byte per transaction (the tag is ignored). RX FIFO unused.
; Timing  : two ticks per bit (half an SCK period). Data changes with the falling edge, the rising edge follows one tick
;           later. CS_n falls HALF cycles before the first data bit and rises one tick after the last SCK fall.
;           The longest path between two `@` is two instructions.

.equ SCK_HZ 1000000
.equ CLK    60000000
.equ HQ     ((CLK * 256 + SCK_HZ) / (2 * SCK_HZ))
.equ HALF   (HQ >> 8)
.equ FRC    (HQ & 255)
.period HALF

        li   r0, HALF
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        ldi  r0, 1
        mts  mode, r0               ; MSB first
        setp d0=0, d1=1, ck=0
        sete d0=1, d1=1, ck=1
idle:   pull                        ; stalls until the link delivers a byte
        setp d1=0                   ; CS_n low
        sync 1/1                    ; one half period of CS_n set-up
        ldi  r0, 8
bit:    @out d0, side=0             ; data + SCK low
        @setp ck=1                  ; SCK high: the slave samples
        djnz r0, bit
        @setp ck=0
        @setp d1=1                  ; CS_n high
        jmp  idle
