; =====================================================================================================
; usb_ls_device.asm : USB 1.1 low-speed (1.5 Mbit/s) HID boot-mouse device in ONE Metronome lane.
; Whole device (RX, NRZI, destuff, CRC5/CRC16, address filter, EP0 control, EP1 interrupt IN, TX) in one
; lane's 512 words.  Written against docs/ISA.md.
;
; PINS (see test/test_usb.py)
;   D+ = lane out slot d0 -> uio0, lane in0      D- = lane out slot d1 -> uio1, lane in1
;   (in0 = D+ is the TRACK reference.)  Idle (J) = D+ low, D- high, from the board pull resistors.
;   D+/D- are only driven (sete d0,d1) while a response is transmitted; `pair` makes D- = !D+.
;   EP1 report bytes come from the lane's TX FIFO (host SPI writes to FIFO 0): one IN packet carries the FIFO
;   contents up to and including the byte written with the tag (DATAT), at most 8 bytes.  Empty FIFO -> NAK.
;
; MEMORY MAP (words)
;   0x000        jmp init
;   0x001-0x0E3  code, part A          0x100-0x1FF  code, part B, request table, descriptors
;   0x0E4-0x0EF  RXB   receive buffer, one received byte per word: [0] = PID, [1..] payload, then CRC bytes
;   0x0F0-0x0FD  VARS  state variables (r6 = VARS permanently):
;        0 V_ADDR device address        1 V_NEWADDR address to take after the status stage (copy of V_ADDR otherwise)
;        2 V_CFG  configuration (also the data source of GET_CONFIGURATION)
;        3 V_PHASE EP0 control phase    4 V_PTR word address of the next descriptor data   5 V_REM bytes left
;        6 V_TOG0 PID (DATA0/DATA1) of the next EP0 data packet   7 V_EXPECT PID of the last token for us if data follows (SETUP/OUT), else 0
;        8 V_PADV what an ACK from the host completes: 1 EP0 data, 2 EP1 report, 3 status stage
;        9 V_LAST bytes in the last EP0 data packet   10 V_TOG1 PID of the next EP1 report   11 V_PROTO HID protocol
;       12,13 always zero (data source for GET_STATUS, GET_REPORT)
;
; REGISTERS  r6 = VARS, r4 = NOW at the first SE0 sample of the last received packet (turnaround reference).
;   RX loop: r5 write pointer in RXB, r3 CRC snapshot after the last complete byte, r2 counter.
;   After EOP: r0 PID byte, r1 RXB, r2 byte count, r3 CRC snapshot, r5 V_PADV before this packet.
;   TX: r0 PID byte (with check nibble), r1 word pointer, r2 byte count, r3 0 handshake / 1 memory data / 2 FIFO data.
;
; TIMER / MODES  period = 40 cycles = one bit (60 MHz / 1.5 Mbit/s), frac = 0.
;   MODE_RX = 0xC8 : TRACK (every D+ edge re-centres the timer: tick = 20 cycles after the edge) + RUNN = 6 (stf = six ones)
;   MODE_TX = 0xC0 : no TRACK (our own edges, read back on in0, must not move the timer); +2 = APULL for FIFO reports
;   Bits are LSB first, so MSB/APUSH/SAME are off.
;
; TIMING BUDGET (cycles between `@` instructions; the static checker covers it through `.period`)
;   RX bit loop : .period 36 (a bit can be up to ~3 cycles short with +-1.5 % clock error and jitter).  Worst path is the
;                 PID byte (store + CRC5/CRC16 setup).  `sync 16` after the first K edge puts the first sample about 20 cycles
;                 after the edge (mid bit); every later edge re-centres it.  The sample is `@in i0, nrzi, crc, run` on the tick;
;                 SE0 is looked for after every sample.  The SE0 sample is shifted through the CRC unit too, which is why r3
;                 snapshots the CRC after each complete byte.
;   TX bit loop : .period 40, bit-exact.  Longest gap between two bits is the byte fetch (about 22 cycles).
;   Turnaround  : TX starts TURN_W cycles after the first SE0 sample = about TURN_W - 46 cycles after the end of the host EOP
;                 (4.6 bit times for 230; the limits are 2 .. 7.5).  All processing must finish before that (about 200 cycles).
;   Bus reset   : SE0 for SE0_RESET cycles (3.3 us) seen by the idle loop.
; =====================================================================================================

.equ MODE_RX 0xC8
.equ MODE_TX 0xC0
.equ RXB 0xE4
.equ RXEND 0xF0
.equ VARS 0xF0
.equ SE0_RESET 200
.equ TURN_W 230
.equ NREQ 12
.equ CFGLEN 34
.equ REPLEN 50

.equ V_ADDR 0
.equ V_NEWADDR 1
.equ V_CFG 2
.equ V_PHASE 3
.equ V_PTR 4
.equ V_REM 5
.equ V_TOG0 6
.equ V_EXPECT 7
.equ V_PADV 8
.equ V_LAST 9
.equ V_TOG1 10
.equ V_PROTO 11
.equ V_ZERO 12

.equ PH_NONE 0
.equ PH_DATAIN 1
.equ PH_STATUSOUT 2
.equ PH_STATUSIN 3
.equ PH_STALL 4

.equ PID_ACK 0xD2
.equ PID_NAK 0x5A
.equ PID_STALL 0x1E
.equ PID_DATA0 0xC3
.equ PID_DATA1 0x4B
.equ PID_SETUP 0x2D
.equ PID_OUT 0xE1
.equ PID_IN 0x69

.org 0
    jmp init

; ----------------------------------------------------------------------------- init / bus reset / idle
init:
    ldi r6, VARS
    ldi r1, 14
    mov r2, r6
    ldi r0, 0
iz:
    st r0, [r2+0]
    addi r2, 1
    djnz r1, iz
    ldi r0, 1
    st r0, [r6+V_PROTO]
    ldi r0, PID_DATA0
    st r0, [r6+V_TOG1]
    ldi r0, 40
    mts period, r0
    ldi r0, MODE_RX
    mts mode, r0
    ldi r0, 0
    mts polyh, r0
    mts crch, r0
    setp d0=0, d1=1
    sete d0=0, d1=0
idle:
    br p0, rx_start
    br p1, idle
    mfs r0, now                  ; SE0 in the idle loop: measure its length
se0_l:
    br p0, idle
    br p1, idle
    mfs r1, now
    sub r1, r0
    cmpi r1, SE0_RESET
    br !c, se0_l
    jmp init                     ; bus reset

; ----------------------------------------------------------------------------- receive
.period 36
rx_start:
    sync 16
    ctl clr
    ldi r5, RXB
    @in i0, run                  ; first K, raw
    ldi r2, 7
rx_sync:
    @in i0, nrzi, run
    djnz r2, rx_sync
    mfs r0, isr
    cmpi r0, 0x81                ; SYNC = KJKJKJKK = 0x81 with a raw first bit
    br !z, rx_abort
rxb:
    br stf, rxs
    @in i0, nrzi, crc, run
    br p0, rxb_k
    br !p1, rx_eop
rxb_k:
    br !bd, rxb
    mfs r0, isr
    mfs r3, crcl
    cmpi r5, RXEND
    br c, rxb                    ; buffer full: drop the byte
    st r0, [r5+0]
    addi r5, 1
    cmpi r5, RXB+1
    br z, pid_done
    jmp rxb
rxs:
    @drop i0, nrzi, run
    br p0, rxs_k
    br !p1, rx_eop
rxs_k:
    br bit, rx_abort             ; stuff bit must be 0
    jmp rxb

pid_done:                        ; r0 = PID byte: token -> CRC5, everything else CRC16
    ldi r1, 3
    and r1, r0
    cmpi r1, 1
    br !z, pid_data
    ldi r1, 0x14
    mts polyl, r1
    ldi r1, 0x1F
    mts crcl, r1
    jmp rxb
pid_data:
    call crc16_init
    jmp rxb

rx_abort:                        ; bad SYNC or stuffing: wait for the EOP (SE0)
    br p0, rx_abort
    br p1, rx_abort
    jmp idle

; ----------------------------------------------------------------------------- end of packet and dispatch
rx_eop:                          ; SE0 seen.  The sample went through isr, so icnt is 1 (0 after a stuff-bit slot)
    mfs r4, now
    mfs r0, cnt
    ldi r1, 0xF0
    and r0, r1
    cmpi r0, 0x20
    br c, rx_ign                 ; not byte aligned
    ldi r1, RXB
    mov r2, r5
    sub r2, r1                   ; r2 = bytes received (PID + payload + CRC)
    br z, rx_ign
    ld r0, [r1+0]                ; PID byte
    ld r5, [r6+V_PADV]
    ldi r7, 0
    st r7, [r6+V_PADV]
    cmpi r0, PID_SETUP
    br z, tok_chk
    cmpi r0, PID_OUT
    br z, tok_chk
    cmpi r0, PID_IN
    br z, tok_chk
    cmpi r0, PID_DATA0
    br z, dat_chk
    cmpi r0, PID_DATA1
    br z, dat_chk
    cmpi r0, PID_ACK
    br z, h_ack
rx_ign:
    jmp idle

tok_chk:                         ; token: 3 bytes, CRC5 residual 6, address and endpoint 0/1
    cmpi r2, 3
    br !z, rx_ign
    cmpi r3, 6
    br !z, rx_ign
    ld r2, [r1+1]
    ld r3, [r1+2]
    swap r3
    or r2, r3                    ; r2 = crc5 << 11 | ep << 7 | addr
    li r7, 0x077F                ; address and ep >> 1 (ep0 bit 7 is kept out)
    mov r3, r2
    and r3, r7
    ld r1, [r6+V_ADDR]
    cmp r3, r1
    br !z, tok_other             ; not our address, or endpoint >= 2
    ldi r7, 0x80
    and r2, r7                   ; r2 = 0 (EP0) or 0x80 (EP1)
    cmpi r0, PID_IN
    br z, t_in
    cmpi r2, 0
    br z, tok_set                ; SETUP or OUT on EP0: remember the PID, data follows
tok_other:
    ldi r0, 0
tok_set:
    st r0, [r6+V_EXPECT]
    jmp idle
t_in:
    cmpi r2, 0
    br !z, t_in1
    jmp in_ep0
t_in1:
    jmp in_ep1

dat_chk:                         ; data packet: 3..11 bytes, CRC16 residual 0xB001
    cmpi r2, 3
    br !c, rx_ign
    cmpi r2, 12
    br c, rx_ign
    li r7, 0xB001
    cmp r3, r7
    br !z, rx_ign
    ld r5, [r6+V_EXPECT]
    ldi r7, 0
    st r7, [r6+V_EXPECT]
    cmpi r5, PID_OUT
    br z, d_out
    cmpi r5, PID_SETUP
    br !z, rx_ign
    jmp d_setup

h_ack:                           ; r5 = what the ACK completes
    cmpi r2, 1
    br !z, rx_ign
    cmpi r5, 1
    br z, ack_ep0
    cmpi r5, 2
    br z, ack_ep1
    cmpi r5, 3
    br !z, rx_ign
    ld r0, [r6+V_NEWADDR]        ; status stage done: the new address takes effect now
    st r0, [r6+V_ADDR]
    ldi r0, PH_NONE
    st r0, [r6+V_PHASE]
    jmp idle
ack_ep1:
    ld r0, [r6+V_TOG1]
    ldi r1, 0x88
    xor r0, r1
    st r0, [r6+V_TOG1]
    jmp idle
ack_ep0:
    ld r0, [r6+V_LAST]
    ld r1, [r6+V_PTR]
    ld r2, [r6+V_REM]
    mov r7, r0
    addi r7, 1
    shr r7
    add r1, r7
    sub r2, r0
    st r1, [r6+V_PTR]
    st r2, [r6+V_REM]
    ld r7, [r6+V_TOG0]
    ldi r3, 0x88
    xor r7, r3
    st r7, [r6+V_TOG0]
    cmpi r0, 8
    br c, ack0_e                 ; full packet: more data (or a zero length packet) may follow
    ldi r0, PH_STATUSOUT
    st r0, [r6+V_PHASE]
ack0_e:
    jmp idle

; ----------------------------------------------------------------------------- OUT data stage / status stage on EP0
d_out:
    ld r7, [r6+V_PHASE]
    cmpi r7, PH_STALL
    br z, send_stall
    cmpi r2, 3
    br !z, send_stall            ; only a zero length OUT (status stage) is supported
    ldi r7, PH_NONE
    st r7, [r6+V_PHASE]
    jmp setup_ack
send_stall:
    ldi r0, PID_STALL
    jmp tx_hs
send_nak:
    ldi r0, PID_NAK
    jmp tx_hs

; ----------------------------------------------------------------------------- IN on EP0
in_ep0:
    ld r0, [r6+V_PHASE]
    cmpi r0, PH_DATAIN
    br z, in0_data
    cmpi r0, PH_STATUSIN
    br z, in0_stat
    cmpi r0, PH_STALL
    br z, send_stall
    jmp send_nak
in0_stat:                        ; zero length DATA1
    ldi r7, 3
    st r7, [r6+V_PADV]
    ldi r0, PID_DATA1
    ldi r2, 0
    jmp tx_data
in0_data:
    ld r2, [r6+V_REM]
    cmpi r2, 8
    br !c, in0_n
    ldi r2, 8
in0_n:
    st r2, [r6+V_LAST]
    ldi r7, 1
    st r7, [r6+V_PADV]
    ld r1, [r6+V_PTR]
    ld r0, [r6+V_TOG0]
    jmp tx_data

h_getcfg:
    ldi r0, VARS+V_CFG
    ldi r2, 1
    jmp send_desc
h_getstat:
    ldi r0, VARS+V_ZERO
    ldi r2, 2
    jmp send_desc
h_getproto:
    ldi r0, VARS+V_PROTO
    ldi r2, 1
    jmp send_desc

.org 0x100
; ----------------------------------------------------------------------------- IN on EP1 (interrupt, reports from the host FIFO)
in_ep1:
    ld r0, [r6+V_CFG]
    cmpi r0, 0
    br z, d_ign                  ; not configured: endpoint does not exist
    br txne, in1_go
    jmp send_nak
in1_go:
    ldi r7, 2
    st r7, [r6+V_PADV]
    ld r0, [r6+V_TOG1]
    jmp tx_fifo

d_ign:
    jmp idle

; ----------------------------------------------------------------------------- SETUP data stage and requests
d_setup:                         ; DATA0 with 8 bytes
    cmpi r0, PID_DATA0
    br !z, d_ign
    cmpi r2, 11
    br !z, d_ign
    ldi r7, PID_DATA1
    st r7, [r6+V_TOG0]
    ldi r7, PH_STALL
    st r7, [r6+V_PHASE]
    ld r7, [r6+V_ADDR]
    st r7, [r6+V_NEWADDR]
    ld r0, [r1+1]                ; bmRequestType
    swap r0
    ld r7, [r1+2]                ; bRequest
    or r0, r7
    lea r2, reqtab
    ldi r3, NREQ
rs_l:
    ld r7, [r2+0]
    cmp r7, r0
    br z, rs_found
    addi r2, 2
    djnz r3, rs_l
    jmp setup_ack                ; unknown request: ACK now, STALL in the following stage
rs_found:
    ld r7, [r2+1]
    .targets h_getdesc, h_setaddr, h_setcfg, h_getcfg, h_getstat, setup_status, h_setproto, h_getproto, h_getrep
    jr r7

setup_status:
    ldi r0, PH_STATUSIN
    st r0, [r6+V_PHASE]
setup_ack:
    ldi r0, PID_ACK
    jmp tx_hs

h_setaddr:
    ld r0, [r1+3]
    cmpi r0, 128
    br c, setup_ack
    st r0, [r6+V_NEWADDR]
    jmp setup_status
h_setcfg:
    ld r0, [r1+3]
    cmpi r0, 2
    br c, setup_ack
    st r0, [r6+V_CFG]
    ldi r0, PID_DATA0
    st r0, [r6+V_TOG1]
    jmp setup_status
h_setproto:
    ld r0, [r1+3]
    st r0, [r6+V_PROTO]
    jmp setup_status
h_getrep:
    ldi r0, VARS+V_ZERO
    ldi r2, 3
    jmp send_desc
h_getdesc:
    ld r2, [r1+4]                ; wValue high = descriptor type
    ld r3, [r1+3]                ; wValue low  = index
    cmpi r2, 1
    br z, gd_dev
    cmpi r2, 2
    br z, gd_cfg
    cmpi r2, 0x21
    br z, gd_hid
    cmpi r2, 0x22
    br z, gd_rep
    jmp setup_ack
gd_dev:
    lea r0, devdesc
    ldi r2, 18
    jmp send_desc
gd_cfg:
    cmpi r3, 0
    br !z, setup_ack
    lea r0, cfgdesc
    ldi r2, CFGLEN
    jmp send_desc
gd_hid:
    lea r0, cfgdesc+9
    ldi r2, 9
    jmp send_desc
gd_rep:
    lea r0, repdesc
    ldi r2, REPLEN
send_desc:                       ; r0 = word address, r2 = length; clamp to wLength, start the IN data stage
    ldi r1, RXB
    ld r3, [r1+8]
    cmpi r3, 0
    br !z, sd_go
    ld r3, [r1+7]
    cmp r3, r2
    br c, sd_go
    mov r2, r3
sd_go:
    st r0, [r6+V_PTR]
    st r2, [r6+V_REM]
    ldi r0, PH_DATAIN
    st r0, [r6+V_PHASE]
    jmp setup_ack

; ----------------------------------------------------------------------------- transmit
.period 40
tx_fifo:
    ldi r3, 2
    jmp tx_go
tx_data:
    ldi r3, 1
    jmp tx_go
tx_hs:
    ldi r3, 0
tx_go:
tw:
    mfs r7, now
    sub r7, r4
    cmpi r7, TURN_W
    br !c, tw
    ldi r7, MODE_TX
    mts mode, r7
    ctl clr
    setp d0=0, d1=1
    sete d0=1, d1=1
    sync 8
    ldi r7, 0x80
    mts osr, r7
    call tx_bits                 ; SYNC
    mts osr, r0
    call tx_bits                 ; PID
    cmpi r3, 0
    br z, tx_eop
    call crc16_init
    cmpi r3, 1
    br z, tx_dl
    ldi r7, MODE_TX+2            ; APULL: the FIFO supplies the report bytes up to the tagged one
    mts mode, r7
    call tx_bits
    jmp tx_crc
tx_dl:
    cmpi r2, 0
    br z, tx_crc
    ld r5, [r1+0]
    mts osr, r5
    call tx_bits
    addi r2, -1
    br z, tx_crc
    swap r5
    mts osr, r5
    call tx_bits
    addi r1, 1
    addi r2, -1
    br !z, tx_dl
tx_crc:
    ldi r7, MODE_TX
    mts mode, r7
    mfs r7, crcl
    not r7
    mts osr, r7
    call tx_bits
    swap r7
    mts osr, r7
    call tx_bits
tx_eop:
    br !stf, tx_e2
    @stuff d0, nrzi, pair, run
tx_e2:
    @setp d0=0, d1=0             ; SE0 for two bit times
    @nop
    @setp d0=0, d1=1             ; J for one bit time, then release
    @nop
    @sete d0=0, d1=0
    ldi r7, MODE_RX
    mts mode, r7
    jmp idle

tx_bits:                         ; send the byte in osr (and whatever APULL brings); CRC on, run counter on
    br stf, txs
    @out d0, nrzi, pair, crc, run
    br !oe, tx_bits
    ret
txs:
    @stuff d0, nrzi, pair, run
    jmp tx_bits

crc16_init:
    li r7, 0xA001
    mts polyl, r7
    li r7, 0xFFFF
    mts crcl, r7
    ret

; ----------------------------------------------------------------------------- tables and descriptors
reqtab:                          ; key = bmRequestType << 8 | bRequest, handler
    .word 0x8006, h_getdesc
    .word 0x8106, h_getdesc
    .word 0x0005, h_setaddr
    .word 0x0009, h_setcfg
    .word 0x8008, h_getcfg
    .word 0x8000, h_getstat
    .word 0x8100, h_getstat
    .word 0x8200, h_getstat
    .word 0x210A, setup_status
    .word 0x210B, h_setproto
    .word 0xA103, h_getproto
    .word 0xA101, h_getrep

devdesc:
    .byte 18, 1, 0x10, 0x01, 0, 0, 0, 8
    .byte 0x09, 0x12, 0x01, 0x00, 0x00, 0x01, 0, 0, 0, 1
cfgdesc:
    .byte 9, 2, CFGLEN, 0, 1, 1, 0, 0xA0
    .byte 50, 9, 4, 0, 0, 1, 3, 1
    .byte 2, 0, 9, 0x21, 0x11, 0x01, 0, 1
    .byte 0x22, REPLEN, 0, 7, 5, 0x81, 3, 4
    .byte 0, 10
repdesc:
    .byte 0x05, 0x01, 0x09, 0x02, 0xA1, 0x01, 0x09, 0x01, 0xA1, 0x00, 0x05, 0x09, 0x19, 0x01, 0x29, 0x03
    .byte 0x15, 0x00, 0x25, 0x01, 0x95, 0x03, 0x75, 0x01, 0x81, 0x02, 0x95, 0x01, 0x75, 0x05, 0x81, 0x03
    .byte 0x05, 0x01, 0x09, 0x30, 0x09, 0x31, 0x15, 0x81, 0x25, 0x7F, 0x75, 0x08, 0x95, 0x02, 0x81, 0x06
    .byte 0xC0, 0xC0
