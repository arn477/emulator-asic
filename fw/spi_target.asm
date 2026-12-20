; spi_target.asm - SPI device (the chip is the slave), mode 0, MSB first, full duplex.
;
; Purpose : answers an external SPI master: bytes shifted in on MOSI are pushed to the RX FIFO, bytes for MISO come from
;           the TX FIFO. If the TX FIFO is empty when a reply byte is needed, 0xFF is sent.
; Pins    : in slots  i0 = SCK,  i1 = MOSI,  i2 = CS_n;   out slot  d0 = MISO (driven all the time).
; Defines : none. The firmware follows the master edge by edge with `wait`/`br`, nothing is timed: no `@` and no
;           `.period`. MISO changes about 4 cycles after the falling SCK edge and MOSI is sampled about 4 cycles
;           after the rising one, so the master's SCK half period should be at least 6 cycles (5 MHz tested; 6 MHz fails, pinned by
;           test_spi.py test_target_6mhz_fails).
; CS setup: bit 7 of the first reply byte is on MISO 10 cycles after CS_n reaches the pad: 2 (input synchroniser) + 1
;           (`wait`) + 1 (`call`) + 1 (`br txne`) + 1 (`pull`) + 1 (`ret`) + 1 (`out`) + 2 (output register, pad). Before
;           that MISO idles high. The master must not sample MISO earlier, i.e. CS_n must fall at least 10 cycles (167 ns
;           at 60 MHz) before its first sample (spi_ctrl.asm: CS_SETUP, 12 cycles by default). The reply byte is not
;           preloaded while idle because the host may queue it after the lane has started.
; FIFO    : TX FIFO (host -> lane): reply bytes in order, one per clocked byte (queue them before the master starts).
;           The reply for byte n+1 is taken as soon as byte n has been received, so one reply byte more than the frame
;           length is consumed if it is queued. RX FIFO (lane -> host): each received byte; the last byte of a frame
;           (CS_n rises right after it) has tag 1. A frame cut off by CS_n in the middle of a byte is dropped.

.period 0                         ; no `@` instructions: nothing for the timing checker

        ldi  r0, 1
        mts  mode, r0               ; MSB first
        setp d0=1
        sete d0=1

idle:   wait !p2                    ; CS_n falls: a frame starts
        call reload                 ; reply byte 0 -> osr
        out  d0                     ; its bit 7 is on MISO before the first rising edge
rise:   br   p2, abort              ; CS_n went high without a full byte
        br   !p0, rise              ; wait for SCK high
sample: in   i1                     ; sample MOSI
        br   bd, got                ; 8 bits in?
fall:   wait !p0                    ; SCK falls
        out  d0                     ; next MISO bit
        jmp  rise
got:    call reload                 ; osr is empty now: queue the next reply byte
        wait !p0                    ; SCK falls: its bit 7 goes out
        out  d0
poll:   br   p2, last               ; CS_n high: that was the last byte
        br   !p0, poll              ; SCK high again: another byte follows
        push                        ; the finished byte (not the last one)
        jmp  sample                 ; first bit of the new byte
last:   push tag
        jmp  idle
abort:  ctl  clr                    ; partial byte: forget it
        jmp  idle

reload: br   txne, take
        ldi  r0, 255
        mts  osr, r0                ; filler 0xFF (osr = 0xFF, ocnt = 8)
        ret
take:   pull
        ret
