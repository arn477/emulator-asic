; ps2_host.asm -- PS/2 host (keyboard / mouse port): receives device frames, sends host-to-device commands.
;
; Pins (lane slots): CLK = D1 (open drain out, in0)   DATA = D0 (open drain out, in1)
;   route_out(clk_pad, lane, "d1", od=True), route_out(data_pad, lane, "d0", od=True),
;   route_in(lane, i0=<clk pad>, i1=<data pad>); the bus needs its pull-ups (the harness pulls uio high).
;   Open drain: out = 1 releases the line, out = 0 pulls it low (the lane keeps oe = 1).
;
; Defines:
;   INHIBIT_US  clock inhibit before a command, in us (default 112; the PS/2 spec asks for >= 100)
;   TIMEOUT_US  longest wait for the next clock edge, in us (default 300)
;
; FIFO protocol
;   host -> lane  (TX FIFO): every byte is one command byte for the device, sent as one frame:
;                 clock inhibit, request-to-send, 8 data bits LSB first, odd parity, stop, device ACK bit.
;   lane -> host  (RX FIFO): untagged entry = a frame received from the device (data byte, parity and
;                 framing already checked). Tagged entries are events, the data byte says which:
;                   0x00  command sent and acknowledged by the device
;                   0x01  command sent, the device did not pull DATA low in the ACK bit
;                   0x10  received frame with a parity error (the data byte follows, untagged)
;                   0x11  received frame with a framing error (start bit 1 or stop bit 0)
;                   0x12  timeout: the clock edge did not come (receive or send aborted)
;   A command is only started while the bus is idle; a device frame that is already under way
;   is received first. The device's reply frames (e.g. 0xFA) arrive as normal received frames after the 0x00.
; Everything here is driven by the device's clock edges, so there is no `@`; the tick timer (1 us, from
; `.period 60`) provides the inhibit time and the edge time-outs.

.equ INHIBIT_US 112
.equ TIMEOUT_US 300

.period 60

        li    r1, 60
        mts   period, r1         ; 1 us ticks
        ldi   r1, 0
        mts   mode, r1           ; LSB first
        ldi   r1, 1
        mts   polyl, r1          ; CRC with polynomial x+1 = running parity
        ldi   r1, 0
        mts   polyh, r1
        setp  d0=1, d1=1
        sete  d0=1, d1=1

main:   br    !p0, rx            ; CLK low: a device frame starts
        br    txne, tx
        jmp   main

; ---- receive a frame; CLK is low and the start bit is on DATA
rx:     ldi   r1, 0
        mts   crcl, r1
        ctl   clr
        drop  i1                 ; start bit, must be 0
        br    bit, rxframe
        ldi   r1, 8
rxl:    call  nxt
        br    z, timeout
        in    i1, crc            ; data bit, LSB first, into the isr
        djnz  r1, rxl
        call  nxt
        br    z, timeout
        drop  i1, crc            ; parity: data xor parity = 1 for odd parity
        call  nxt
        br    z, timeout
        drop  i1                 ; stop bit, must be 1
        br    !bit, rxframe
        call  hi                 ; the device releases the clock after the stop bit
        br    z, timeout
        mfs   r1, crcl
        mfs   r0, isr
        cmpi  r1, 1
        br    z, rxok
        li    r2, 0x110          ; parity error, then the data
        psh   r2
rxok:   psh   r0
        jmp   main
rxframe: li   r2, 0x111          ; framing error: wait until the device has finished and the bus is idle
        psh   r2
        jmp   resync

timeout: setp d0=1, d1=1         ; release the bus, wait until it has been idle for 100 us
        li    r2, 0x112
        psh   r2
resync: wait  p0
        wait  p1
        sync  1
        dly.t 100
        br    !p0, resync
        br    !p1, resync
        jmp   main

; ---- send the command byte popped from the TX FIFO
tx:     pop   r0
        mts   osr, r0
        ldi   r1, 0
        mts   crcl, r1
        setp  d1=0               ; inhibit the clock
        sync  1
        dly.t INHIBIT_US
        setp  d0=0               ; request to send
        dly   20
        setp  d1=1               ; release the clock: the device now clocks the frame
        ldi   r1, 8
txl:    call  nxt                ; falling clock edge: put the next bit on DATA
        br    z, timeout
        out   d0, crc
        djnz  r1, txl
        mfs   r2, crcl
        ldi   r3, 1
        xor   r2, r3             ; odd parity
        mts   osr, r2
        call  nxt
        br    z, timeout
        out   d0                 ; parity
        call  nxt
        br    z, timeout
        setp  d0=1               ; stop bit (DATA released)
        call  nxt                ; the ACK clock: the device pulls DATA low
        br    z, timeout
        call  hi
        br    z, timeout
        in    i1                 ; sampled when the clock goes high again, the device still holds DATA
        ldi   r2, 0
        br    !bit, txack
        ldi   r2, 1
txack:  wait  p1                 ; the device releases DATA
        ldih  r2, 1
        psh   r2
        jmp   main

; ---- helpers (return with Z = 1 on a time-out)
; wait for the clock to go high, then low again
nxt:    li    r7, TIMEOUT_US
n1:     wait.t p0
        br    !z, n2
        djnz  r7, n1
        ret
n2:     li    r7, TIMEOUT_US
n3:     wait.t !p0
        br    !z, n4
        djnz  r7, n3
n4:     ret

; wait for the clock to be high
hi:     li    r7, TIMEOUT_US
h1:     wait.t p0
        br    !z, h2
        djnz  r7, h1
h2:     ret

