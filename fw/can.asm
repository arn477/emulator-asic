; can.asm - CAN 2.0A node (2.0B frames are received; transmit is 11-bit only), one lane.
;
; Pins (lane slots):  in0 = CAN RX (bus level from the transceiver), d0 = CAN TX (1 = recessive, 0 = dominant).
;   Route d0 to a push-pull output pin and in0 to the transceiver's RX pin.  The TX pin loops back through the
;   transceiver, so in0 also sees the node's own bits (used for read-back / arbitration).
; Defines: BAUD (bit rate, 125000..1000000, default 500000), CLK (60000000).
; Receive: hard sync on SOF, then mode.TRACK re-centres the tick on every bus edge (sample ~50 % after an edge);
;   destuffing with mode.SAME + RUNN=5 + `drop`; CRC-15 with the reflected CRC unit (poly 0x4599 -> 0x4CD1);
;   ACK slot driven for good frames; form / CRC / stuff errors reported (no error flag is driven: listen-only
;   on errors, then 11 recessive bits are awaited).
; Transmit: bus-idle detect, joins an SOF already on the bus (hard sync), bit-wise arbitration (every bit is read
;   back at ~3/8 of the bit; a recessive bit read back dominant while in the arbitration field = lost: the lane
;   keeps receiving the same frame and retries afterwards), ACK check. No retry after ack/bit errors.
; Identifiers: CAN 2.0 forbids IDs whose 7 most significant bits are all recessive (0x7F0..0x7FF; for 2.0B the base ID).
;   This firmware does not check it: it transmits any host-supplied ID and accepts such IDs when received (controllers
;   differ; the standard puts the rule on the sender). Hosts must not queue them; sigrok's decoder warns about them.
; Intermission: the next queued frame is prefetched during the 3 intermission bits, in pieces that fit between two ticks
;   (also at 1 Mbit/s); a pop in a tick window never waits for the host.  With up to 4 data bytes the SOF follows right
;   after the 3-bit intermission; with 5 or 6 data bytes two more pops run after the last tick and the SOF can start up to
;   about 0.5 bit later; with 7 or 8 data bytes (the TX FIFO holds 8) it waits for the host to push the last bytes.  The
;   intermission is a minimum in CAN, so a later SOF is legal.
; FIFO protocol:
;   TX FIFO (host -> lane), one frame: id_hi = ID[10:3], b1 = ID[2:0]<<5 | RTR<<4 | DLC, then min(DLC,8) data bytes
;     (none if RTR). Push the whole frame in one burst (the lane pops it at once, header + data).
;   RX FIFO (lane -> host), records, tag = 1 on the last byte of each record:
;     0x00 id_hi b1 data...        standard frame received (b1 as above)
;     0x01 ida_hi ida_lo idb idc_hi idc_lo {RTR<<4|DLC} data...  extended frame received, ID = ida<<18|idb<<16|idc
;     0x10  own frame sent and ACKed        0x11  own frame sent, no ACK
;     0x20  arbitration lost (the winner's frame follows as a normal record)
;     0x30  CRC error   0x31 form error   0x32 stuff error   0x33 bit error while transmitting
.equ BAUD 500000
.equ CLK 60000000
.equ P (CLK/BAUD)
.equ S (P*3/8)
.equ D1 ((S-2)/2)
.equ D2 ((S-2)-D1)
.equ HALFP (P/2)
; SOF: `out d0, run` issues two cycles after the tick that ends the idle wait (WAIT.T consumes the tick, then BR, then OUT), so
; the SOF edge itself is 2 cycles after the grid. The grid is re-anchored on the SOF edge: DLY, then SYNC 3/4 (a phase of
; P*3/4), so that the first bit is exactly P cycles long: 1 + SOFD + (P*3 >> 2) = P.
.equ SOFD (P-1-((P*3)>>2))
.equ MODE_TX 0xB1           ; MSB | SAME | RUNN=5
.equ MODE_RX 0xB9           ; + TRACK
.equ V_TXP 1
.equ V_ID 2
.equ V_RTR 3
.equ V_DLC 4
.equ V_IDX 5
.equ V_IDB 6
.equ V_IDC 7
.equ V_NB 8
.equ V_LOST 9
.equ V_TXRDY 10
.equ V_CNT 11
.equ V_PFN 12            ; data bytes of the fetched frame still to pop, + 1 (0 = none pending)
.equ V_PFP 13            ; where they go
.equ TXB 0x1F0
.equ RXB 0x1E0
.equ RXD (RXB+7)
        jmp start
.org 14                   ; (variables V_* at 1..13)
start:
        li r0, P
        mts period, r0
        ldi r0, 0
        mts frac, r0
        ldi r0, MODE_RX
        mts mode, r0
        li r0, 0x4CD1
        mts polyl, r0
        mts polyh, r7
        setp d0=1
        sete d0=1
        st r7, [r7+V_TXRDY]
        st r7, [r7+V_LOST]
        st r7, [r7+V_PFN]
        call hunt
idle:
        mov r4, r7
        ldi r0, MODE_RX
        mts mode, r0
        ld r0, [r7+V_TXRDY]
        cmpi r0, 0
        br !z, i_tx2
i_l:
        br !p0, rx_start
        br txne, i_fetch
        jmp i_l
i_fetch:
        call txhdr
        call txdat
        call txdat
        br !p0, rx_start
        jmp idle                 ; (the fetch may be unfinished: the host has not pushed everything yet)
i_tx2:
        ldi r0, MODE_TX
        mts mode, r0
        ctl clr
        mts crcl, r7
        mts crch, r7
        ldi r4, 3
        li r0, TXB+1
        st r0, [r7+V_TXP]
        mts osr, r7
        sync 1/1
        wait.t !p0
        br !z, join
        out d0, run              ; SOF two cycles after the tick: re-anchor the grid on this edge, the first bit is P cycles
        dly SOFD
        sync 3/4
        jmp frame
join:
        sync 1/1                 ; (the TX state set up above is still in place)
        in i0, run, crc
        jmp frame
rx_start:
        ctl clr
        mts crcl, r7
        mts crch, r7
        sync 1/2
.period (P*7/8)
        @in i0, run, crc
        br bit, idle             ; glitch, not a SOF
        jmp frame
; ---- wait for 11 recessive bits ----
hunt:
        setp d0=1
        ldi r2, 11
        sync 1/1
h_l:
        wait.t !p0
        br !z, hunt
        djnz r2, h_l
        ret
; ---- one bus bit; returns with `bit` = bus level ----
getbit:
        tst r4, r4
        br !z, g_tx
        br stf, g_rxs
g_rxb:
.period (P*7/8)
        @in i0, crc, run
        ret
g_rxs:
        br bit, g_s1
        @drop i0, run
        br !bit, j1_stuff
        jmp g_rxb
g_s1:
        @drop i0, run
        br bit, j1_stuff
        jmp g_rxb
g_tx:
        br stf, g_txs
g_txn:
        mfs r0, cnt              ; run before this bit (needed to repair run after an arbitration loss)
        st r0, [r7+V_CNT]
.period P
        br oe, j1_bit            ; never taken while transmitting (txld refills the OSR every 8 bits); makes the
                                 ; @out below provably stall-free instead of a bit error turning into a late tick
        @out d0, run             ; run step on the intended bit (an `in` run step would see bit == b)
        br bit, g_t1
        dly D1
        dly D2
        in i0, crc
        br bit, j1_bit
        ret
g_t1:
        dly D1
        dly D2
        in i0, crc
        br !bit, mis1
        ret
g_txs:
.period P
        @stuff d0, run
        br bit, g_ts1
        dly D1
        dly D2
        in i0
        br bit, j1_bit
        jmp g_txn
g_ts1:
        dly D1
        dly D2
        in i0
        br !bit, j1_bit
        jmp g_txn
mis1:
        cmpi r4, 3
        br !z, j1_bit
        mfs r0, cnt
        swap r0, r0
        ldi r3, 7
        and r0, r3               ; run after the (intended 1) step
        cmpi r0, 1
        ldi r0, 1                ; previous bit was 1: the dominant bus bit starts a new run
        br !z, m_set
        ld r0, [r7+V_CNT]
        swap r0, r0
        and r0, r3
        addi r0, 1               ; previous bit was 0: the run continues
m_set:  swap r0, r0
        mts cnt, r0
        mov r4, r7
        ldi r0, MODE_RX
        mts mode, r0
        sync 1/1
        ldi r0, 1
        st r0, [r7+V_LOST]
        ret
j1_stuff: jmp err_stuff
j1_bit: jmp err_bit
; load the next TX chunk into the OSR (TX only)
txld:
        tst r4, r4
        br z, txld_r
        ld r0, [r7+V_TXP]
        ld r6, [r0+0]
        mts osr, r6
        addi r0, 1
        st r0, [r7+V_TXP]
txld_r:
        ret
; ---- frame body (SOF done) ----
frame:
        li r5, RXD
        call txld
        ldi r2, 8
        ldi r1, 0
f_id1:  call getbit
        shlb r1, r1
        djnz r2, f_id1
        call txld
        ldi r2, 3
f_id2:  call getbit
        shlb r1, r1
        djnz r2, f_id2
        st r1, [r7+V_ID]
        call txld
        call getbit              ; RTR / SRR
        ldi r6, 0
        shlb r6, r6
        st r6, [r7+V_RTR]
        shr r4, r4               ; end of the arbitration field
        call getbit              ; IDE
        br bit, f_ext
        st r7, [r7+V_IDX]
        call getbit              ; r0
        jmp f_dlc
f_ext:
        ldi r0, 1
        st r0, [r7+V_IDX]
        ldi r3, 0
        ldi r2, 2
f_e1:   call getbit
        shlb r3, r3
        djnz r2, f_e1
        ldi r1, 0
        ldi r2, 16
f_e2:   call getbit
        shlb r1, r1
        djnz r2, f_e2
        st r3, [r7+V_IDB]
        st r1, [r7+V_IDC]
        call getbit              ; RTR
        ldi r6, 0
        shlb r6, r6
        st r6, [r7+V_RTR]
        call getbit              ; r1
        call getbit              ; r0
f_dlc:
        ldi r2, 4
        ldi r3, 0
f_d:    call getbit
        shlb r3, r3
        djnz r2, f_d
        mov r2, r7
        cmpi r6, 0
        br !z, f_nd
        mov r2, r3
        cmpi r2, 9
        br !c, f_nd
        ldi r2, 8
f_nd:   cmpi r2, 0
        br z, f_crc
f_dl:   call txld
        ldi r6, 8
        ldi r1, 0
f_db:   call getbit
        shlb r1, r1
        djnz r6, f_db
        st r1, [r5+0]
        addi r5, 1
        djnz r2, f_dl
f_crc:
        st r3, [r7+V_DLC]
        st r5, [r7+V_NB]         ; end of the data bytes
        tst r4, r4
        br z, f_c0
        mfs r0, crcl
        mov r1, r0
        rev r1, r1
        swap r0, r0
        rev r0, r0
        mov r3, r0
        mts osr, r1
f_c0:   ldi r2, 8
f_c1:   call getbit
        djnz r2, f_c1
        tst r4, r4
        br z, f_c2
        mts osr, r3
f_c2:   ldi r2, 7
f_c3:   call getbit
        djnz r2, f_c3
        ; stuff bit after the last CRC bit
        tst r4, r4
        br !z, f_st_tx
        br !stf, f_chk
        br bit, f_sr1
        @drop i0, run
        br !bit, f_es
        jmp f_chk
f_sr1:  @drop i0, run
        br bit, f_es
        jmp f_chk
f_es:   jmp err_stuff
f_st_tx:
        br !stf, f_txend
.period P
        @stuff d0
        br bit, f_ts1
        dly D1
        dly D2
        in i0
        br bit, j2_bit
        jmp f_txend
f_ts1:  dly D1
        dly D2
        in i0
        br !bit, j2_bit
f_txend:
.period P
        @setp d0=1               ; TX: release the bus on the bit boundary (CRC delimiter)
        sync 1/2                 ; and sample the trailer at mid-bit
f_chk:
        mfs r0, crcl
        cmpi r0, 0
        ldi r2, 1
        br z, t_del
        ldi r2, 0
        tst r4, r4
        br z, j2_crc
t_del:
.period P
        @in i0                   ; CRC delimiter
        br !bit, j2_form
        tst r4, r4
        br !z, t_txa
        cmpi r2, 1
        br !z, j2_crc
        dly (HALFP-8)
        setp d0=0                ; ACK slot dominant
        @in i0
        dly (HALFP-4)
        setp d0=1
        @in i0                   ; ACK delimiter
        br !bit, j2_form
        jmp t_eof
t_txa:
        @in i0                   ; ACK slot
        ldi r2, 1
        br !bit, t_got
        ldi r2, 0
t_got:  @in i0                   ; ACK delimiter
        br !bit, j2_form
t_eof:
        ldi r3, 7
t_e:    @in i0
        br !bit, j2_form
        djnz r3, t_e
        tst r4, r4
        br z, t_f0
        st r7, [r7+V_TXRDY]      ; own frame finished (acked or not)
t_f0:   ld r0, [r7+V_TXRDY]      ; prefetch the next TX frame in the first two intermission bits so that the lane
        cmpi r0, 0               ; can join an SOF at the end of IFS3.  The work is split so that each part fits
        br !z, t_h1              ; between two ticks even at 1 Mbit/s: header now, data bytes after the next tick
        call txhdr
t_h1:   dly.t 1
        call txdat
t_nf:   dly.t 1
        call txdat               ; bytes 7 and 8 of a long frame (they were not in the FIFO yet): may wait for the host
        dly (HALFP-14)           ; (a stall for the host in the pops above after the last tick wait cannot set LATE: LATE is set only
                                 ; when an `@` instruction consumes a pending tick, and the next one is behind idle's `sync 1/1`, which
                                 ; is not an `@` instruction: it just restarts the tick grid.  The stall only delays the SOF.)
                                 ; (-14, not -12: the SOF of a frame sits on the bit grid now, so the frame ends 2 cycles later
                                 ; than it used to and the next SOF stays where it was: test_can.py back-to-back gaps.)
        call report
        jmp idle
j2_form: jmp err_form
j2_crc: jmp err_crc
j2_stuff: jmp err_stuff
j2_bit: jmp err_bit
; ---- reports ----
report:
        ld r0, [r7+V_LOST]
        cmpi r0, 0
        br z, rp1
        li r0, 0x120
        psh r0
        st r7, [r7+V_LOST]
rp1:    tst r4, r4
        br z, rp_rx              ; (V_TXRDY is not touched: it may hold the prefetched next frame)
        li r0, 0x110
        cmpi r2, 1
        br z, rp_t
        addi r0, 1
rp_t:   psh r0
        ret
rp_rx:
        ld r1, [r7+V_IDX]
        ld r0, [r7+V_RTR]
        shl r0, r0
        shl r0, r0
        shl r0, r0
        shl r0, r0               ; rtr << 4
        ld r6, [r7+V_DLC]
        ld r2, [r7+V_NB]
        li r4, RXD
        sub r2, r4               ; number of data bytes
        ld r3, [r7+V_ID]
        cmpi r1, 0
        br !z, rp_ext
        ; standard record at RXB+3
        li r5, RXB+4
        st r7, [r5+0]            ; status 0
        mov r4, r3
        shr r4, r4
        shr r4, r4
        shr r4, r4
        st r4, [r5+1]
        ldi r4, 7
        and r3, r4
        shl r3, r3
        shl r3, r3
        shl r3, r3
        shl r3, r3
        shl r3, r3
        or r3, r0
        or r3, r6
        st r3, [r5+2]
        jmp rp_push
rp_ext:
        li r5, RXB
        st r1, [r5+0]
        ldi r1, 255
        mov r4, r3
        swap r4, r4
        and r4, r1
        st r4, [r5+1]            ; IDA[10:8]
        and r3, r1
        st r3, [r5+2]            ; IDA[7:0]
        ld r4, [r7+V_IDB]
        st r4, [r5+3]            ; ID[17:16]
        ld r4, [r7+V_IDC]
        mov r3, r4
        swap r3, r3
        and r3, r1
        st r3, [r5+4]            ; ID[15:8]
        and r4, r1
        st r4, [r5+5]            ; ID[7:0]
        or r0, r6
        st r0, [r5+6]            ; RTR<<4 | DLC
rp_push:
        ; r5 = record start, end = RXD + NB
        li r4, RXD
        add r4, r2
        mov r1, r5
rp_l:   ld r0, [r1+0]
        mov r3, r1
        addi r3, 1
        cmp r3, r4
        br !z, rp_p
        li r6, 0x100
        or r0, r6
rp_p:   psh r0
        addi r1, 1
        cmp r1, r4
        br !z, rp_l
        ret
; ---- TX descriptor fetch ----
; Two call-only routines (one link register): txhdr pops the two header bytes and builds the descriptor in TXB; txdat pops
; up to 4 of the data bytes still pending (TXRDY is set when none are left).  The TX FIFO holds 8 entries: header + 6 data
; bytes can be queued while the previous frame is on the wire, bytes 7 and 8 only after the header has been popped.  The
; intermission calls txhdr, then txdat after each of the next two ticks (each part fits one tick interval, also at 1 Mbit/s),
; and txdat once more after the last tick, where it may wait for the host.  In the tick windows every pop is preceded by
; `br txne` (only this lane pops, so the pop cannot wait): a host that has not pushed its bytes yet leaves the fetch unfinished
; (V_PFN = 15 after the first header byte, else the number of data bytes still to pop + 1) and idle resumes it, instead of
; a stalled pop making the next tick late.  r2 and r4 are left alone (the TX report needs them).
txhdr:                           ; V_PFN: 0 = nothing fetched, 15 = first header byte stored, else data pending
        li r5, TXB
        ld r3, [r7+V_PFN]
        tst r3, r3
        br z, th_0
        cmpi r3, 15
        br z, th_2               ; resume: the first header byte is stored
th_r:   ret
th_0:   br !txne, th_r
        pop r1                   ; ID[10:3]  (a pop right after txne cannot wait: only this lane pops)
        st r1, [r5+1]
        ldi r3, 15
        st r3, [r7+V_PFN]
th_2:   br !txne, th_r           ; never wait for the host here: a tick may be pending (also when resuming)
        pop r6                   ; ID[2:0] << 5 | RTR << 4 | DLC
        st r6, [r5+2]            ; the OSR takes ID[2:0] from its top bits, the rest is ignored
        ldi r3, 15
        and r3, r6               ; dlc
        shl r0, r3
        ldi r1, 0x10
        and r1, r6
        shl r1, r1
        shl r1, r1
        shl r1, r1
        or r0, r1
        st r0, [r5+3]
        cmpi r1, 0
        br z, th_d
        ldi r3, 0                ; RTR: no data bytes
        jmp th_s
th_d:   cmpi r3, 9
        br !c, th_s
        ldi r3, 8
th_s:   addi r5, 4
        st r5, [r7+V_PFP]
        addi r3, 1
        st r3, [r7+V_PFN]
        ret
txdat:                           ; pops up to 4 of the pending data bytes while the FIFO has them; TXRDY when none are left
        ld r3, [r7+V_PFN]
        tst r3, r3
        br z, td_ret
        cmpi r3, 15
        br z, td_ret             ; the header is not complete yet: no data bytes to pop
        ld r5, [r7+V_PFP]
        addi r3, -1              ; n = data bytes pending
        ldi r1, 4
td_l:   tst r3, r3
        br z, td_end
        br !txne, td_end         ; (a pop right after txne cannot wait: only this lane pops)
        pop r0
        st r0, [r5+0]
        addi r5, 1
        addi r3, -1
        .bound 3
        djnz r1, td_l
td_end: st r5, [r7+V_PFP]
        tst r3, r3
        br z, td_ok
        addi r3, 1
        st r3, [r7+V_PFN]
        ret
td_ok:  st r7, [r7+V_PFN]
        ldi r0, 1
        st r0, [r7+V_TXRDY]
td_ret: ret
; ---- error exits ----
err_crc:
        ldi r0, 0x30
        jmp err_tag
err_form:
        ldi r0, 0x31
        jmp err_tag
err_stuff:
        ldi r0, 0x32
        jmp err_tag
err_bit:
        ldi r0, 0x33
err_tag:
        ldih r0, 1               ; tag: last byte of the record
err_rep:
        psh r0
        tst r4, r4
        br z, err_n
        st r7, [r7+V_TXRDY]      ; no retry after an error
err_n:
        ldi r1, MODE_RX
        mts mode, r1
        st r7, [r7+V_LOST]
        call hunt
        jmp idle
