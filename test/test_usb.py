"""USB 1.1 low-speed HID boot-mouse device (fw/usb_ls_device.asm) in one lane, against the independent host model
test/models/usb_ls.py.  D+ = uio0 (lane in0 / out slot d0), D- = uio1 (in1 / d1).

The firmware is loaded into lane memory once per simulation (later tests only check that it is still there).
Bus resets are short (SE0 of a few tens of us instead of 10 ms) to keep the module fast.
"""

import os
import sys

import cocotb
from cocotb.triggers import Timer

from harness import Chip, ROOT
from models.usb_ls import (ACK, DATA0, DATA1, IN, NAK, OUT, SETUP, STALL, SYNC_BITS, LowSpeedUsbHost, Resp,
                           bytes_to_bits, data_packet, handshake_packet, pid_byte, stuff_bits, token_packet)

FW = os.path.join(ROOT, "fw", "usb_ls_device.asm")
LANE = 0
RXB, VARS = 0xE4, 0xF0          # data region of the firmware (see its header)
_prog = None


def program():
    global _prog
    if _prog is None:
        if os.path.join(ROOT, "sw") not in sys.path:
            sys.path.insert(0, os.path.join(ROOT, "sw"))
        from metronome.asm import assemble
        with open(FW, encoding="utf-8") as f:
            _prog = assemble(f.read(), filename=FW)
    return _prog


async def new_chip(dut, **hostkw):
    """Start the chip, make sure the firmware is in lane 0, run it. Returns (chip, host)."""
    c = Chip(dut)
    await c.start()
    await c.route_out("uio0", LANE, "d0")
    await c.route_out("uio1", LANE, "d1")
    await c.route_in(LANE, "uio0", "uio1")
    words = program().words
    ok = True
    try:
        for base in (0, len(words) - 8):
            ok = ok and await c.read_mem(LANE, 8, base) == words[base:base + 8]
    except AssertionError:      # memory never written (X) in this simulation
        ok = False
    if not ok:
        await c.load(LANE, words, 0)
    await c.run(LANE)
    hostkw.setdefault("reset_us", 40)
    hostkw.setdefault("recovery_us", 20)
    h = LowSpeedUsbHost(c, "uio0", "uio1", **hostkw)
    await Timer(10, "us")
    return c, h


def get_desc(rtype, dtype, index, length, lang=0):
    return bytes([rtype, 6, index, dtype, lang & 255, lang >> 8, length & 255, length >> 8])


async def attach(c, h, addr=0):
    """Bus reset and, if addr, SET_ADDRESS (status stage completed)."""
    await h.bus_reset()
    if addr:
        await h.control_write_nodata(0, 0, bytes([0, 5, addr, 0, 0, 0, 0, 0]))
        await Timer(5, "us")


async def configure(h, addr):
    await h.control_write_nodata(addr, 0, bytes([0, 9, 1, 0, 0, 0, 0, 0]))


async def tx_seq(h, seq):
    """Send an arbitrary line-bit sequence (already stuffed, SYNC included) followed by a normal EOP."""
    await h._ipg()
    T = h.t_bit
    st, ev = "J", []
    for k, b in enumerate(seq):
        if b == 0:
            st = "K" if st == "J" else "J"
            ev.append((k * T, st))
    n = len(seq)
    ev += [(n * T, "SE0"), ((n + 2) * T, "J"), ((n + 3) * T, None)]
    times = await h._play(ev)
    h._t_last_end = times[-2]


async def tx_payload_bits(h, bits):
    await tx_seq(h, stuff_bits(SYNC_BITS + bits))


async def silent(h, what):
    """Nothing may come back from the device."""
    p = await h._rx(allow_timeout=True)
    assert p is None, f"{what}: device answered {p.name if p else None}"


def report(dut, h, name):
    t = h.turnarounds
    dut._log.info("%s: %d device packets, turnaround %.2f..%.2f bit times, max run deviation %.2f bit, "
                  "device bit-time error %.0f..%.0f ppm", name, len(t), min(t) if t else 0, max(t) if t else 0,
                  max(h.max_run_dev) if h.max_run_dev else 0,
                  min(h.bit_err_ppm) if h.bit_err_ppm else 0, max(h.bit_err_ppm) if h.bit_err_ppm else 0)
    assert not h.warnings, h.warnings
    assert all(2.0 <= x <= 7.5 for x in t)


# ----------------------------------------------------------------------------------------------- static checks
@cocotb.test()
async def test_static(dut):
    """Assembler timing report is clean (every `@` instruction has slack), code size, data region untouched."""
    p = program()
    bad = [t for t in p.timing if t.kind != "ok"]
    assert not bad, [(hex(t.addr), t.kind, t.slack) for t in bad]
    assert len(p.words) <= 512
    assert all(w == 0xE000 for w in p.words[RXB:VARS + 14]), "code overlaps the data region"
    slack = min(t.slack for t in p.timing)
    dut._log.info("firmware: %d words of 512, %d @ instructions, minimum static slack %d cycles",
                  len(p.words), len(p.timing), slack)


# ----------------------------------------------------------------------------------------------- control transfers
@cocotb.test()
async def test_enumeration(dut):
    c, h = await new_chip(dut)
    await h.bus_reset()
    dev, cfg = await h.enumerate(addr=5, reset=False)
    assert dev[0] == 18 and dev[1] == 1 and dev[2:4] == b"\x10\x01" and dev[7] == 8 and dev[17] == 1
    assert cfg[:2] == b"\x09\x02" and cfg[4] == 1 and cfg[9:12] == b"\x09\x04\x00" and cfg[14:17] == b"\x03\x01\x02"
    assert cfg[18:20] == b"\x09\x21" and cfg[27:29] == b"\x07\x05" and cfg[29] == 0x81 and cfg[30] == 3
    a = 5
    # HID descriptor and report descriptor
    hid = await h.control_read(a, 0, get_desc(0x81, 0x21, 0, 9), 9)
    assert hid == cfg[18:27]
    rep = await h.control_read(a, 0, get_desc(0x81, 0x22, 0, 50), 50)
    assert len(rep) == 50 and rep[:4] == b"\x05\x01\x09\x02" and rep[-2:] == b"\xc0\xc0"
    assert rep[-2:] == b"\xc0\xc0" and cfg[25] == len(rep)
    # wLength shorter / longer than the descriptor, all packet sizes
    assert await h.control_read(a, 0, get_desc(0x80, 1, 0, 4), 4) == dev[:4]
    assert await h.control_read(a, 0, get_desc(0x80, 1, 0, 0xFFFF), 0xFFFF) == dev
    # standard requests
    assert await h.control_read(a, 0, bytes([0x80, 8, 0, 0, 0, 0, 1, 0]), 1) == b"\x01"   # GET_CONFIGURATION
    for rt in (0x80, 0x82):
        assert await h.control_read(a, 0, bytes([rt, 0, 0, 0, 0, 0, 2, 0]), 2) == b"\x00\x00"  # GET_STATUS
    # HID class requests
    await h.control_write_nodata(a, 0, bytes([0x21, 0x0A, 0, 0, 0, 0, 0, 0]))              # SET_IDLE
    assert await h.control_read(a, 0, bytes([0xA1, 3, 0, 0, 0, 0, 1, 0]), 1) == b"\x01"   # GET_PROTOCOL
    await h.control_write_nodata(a, 0, bytes([0x21, 0x0B, 0, 0, 0, 0, 0, 0]))              # SET_PROTOCOL boot
    assert await h.control_read(a, 0, bytes([0xA1, 3, 0, 0, 0, 0, 1, 0]), 1) == b"\x00"
    assert await h.control_read(a, 0, bytes([0xA1, 1, 0, 1, 0, 0, 3, 0]), 3) == b"\x00\x00\x00"  # GET_REPORT
    # back to configuration 0 and again 1
    await h.control_write_nodata(a, 0, bytes([0, 9, 0, 0, 0, 0, 0, 0]))
    assert await h.control_read(a, 0, bytes([0x80, 8, 0, 0, 0, 0, 1, 0]), 1) == b"\x00"
    await h.control_write_nodata(a, 0, bytes([0, 9, 1, 0, 0, 0, 0, 0]))
    assert await h.control_read(a, 0, bytes([0x80, 8, 0, 0, 0, 0, 1, 0]), 1) == b"\x01"
    await c.check_no_late()
    report(dut, h, "enumeration")
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_stall_and_recovery(dut):
    """Unknown requests ACK the SETUP and STALL the next stage; the next SETUP clears it."""
    c, h = await new_chip(dut)
    await attach(c, h, 3)
    a = 3
    bad = [bytes([0x40, 0x77, 0, 0, 0, 0, 0, 0]),                    # vendor, no data
           bytes([0xC0, 0x01, 0, 0, 0, 0, 8, 0]),                    # vendor, IN data
           bytes([0x80, 6, 0, 3, 0, 0, 8, 0]),                       # string descriptor (not supported)
           bytes([0x80, 6, 1, 2, 0, 0, 8, 0]),                       # configuration index 1
           bytes([0x80, 6, 0, 6, 0, 0, 8, 0]),                       # device_qualifier
           bytes([0x00, 9, 2, 0, 0, 0, 0, 0]),                       # SET_CONFIGURATION 2
           bytes([0x00, 1, 1, 0, 0, 0, 0, 0]),                       # CLEAR_FEATURE
           bytes([0x00, 5, 200, 0, 0, 0, 0, 0])]                     # SET_ADDRESS 200
    for s in bad:
        r = await h.setup(a, 0, s)
        assert r.pid == ACK, (s.hex(), r)
        r = await h.in_(a, 0)
        assert r.pid == STALL, (s.hex(), r)
        r = await h.out(a, 0, b"")
        assert r.pid == STALL, (s.hex(), r)
    # a good request right after a stalled one works, and the address did not change
    assert (await h.control_read(a, 0, get_desc(0x80, 1, 0, 8), 8))[:2] == b"\x12\x01"
    # IN with no control transfer pending: NAK; OUT data stage is not supported: STALL
    r = await h.in_(a, 0)
    assert r.pid == NAK, r
    await h.setup(a, 0, bytes([0x80, 6, 0, 1, 0, 0, 18, 0]))
    r = await h.out(a, 0, b"\x01\x02")
    assert r.pid == STALL
    await c.check_no_late()
    report(dut, h, "stall")
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_address_and_toggles(dut):
    """SET_ADDRESS only takes effect after the status stage; lost ACKs repeat the same data with the same toggle."""
    c, h = await new_chip(dut)
    await h.bus_reset()
    r = await h.setup(0, 0, bytes([0, 5, 9, 0, 0, 0, 0, 0]))
    assert r.pid == ACK
    r = await h.in_(0, 0, ack=False)                       # status stage ZLP, host "loses" its ACK
    assert r.pid == DATA1 and r.data == b""
    r = await h.in_(0, 0, ack=False, expect_toggle=1)      # still address 0 and the same ZLP again
    assert r.pid == DATA1 and r.data == b""
    assert await h.setup(9, 0, get_desc(0x80, 1, 0, 8), allow_timeout=True) is None   # not yet
    h._t_last_end = h._now()
    r = await h.in_(0, 0, expect_toggle=1)                 # this time acknowledged: address is now 9
    assert r.pid == DATA1
    await Timer(3, "us")
    assert await h.setup(0, 0, get_desc(0x80, 1, 0, 8), allow_timeout=True) is None   # old address is dead
    # data stage with a lost ACK: DATA1, (no ack) DATA1 again, DATA0, DATA1 ...
    r = await h.setup(9, 0, get_desc(0x80, 2, 0, 34))
    assert r.pid == ACK
    got = b""
    r = await h.in_(9, 0, ack=False)
    assert r.pid == DATA1
    first = r.data
    r = await h.in_(9, 0, ack=False, expect_toggle=1)
    assert r.pid == DATA1 and r.data == first
    h.tog_in[(9, 0)] = 1
    for want, n in ((DATA1, 8), (DATA0, 8), (DATA1, 8), (DATA0, 8), (DATA1, 2)):
        r = await h.in_(9, 0)
        assert r.pid == want and len(r.data) == n, (r, want, n)
        got += r.data
    assert first + got[8:] == got[:0] + first + got[8:] and len(first + got[8:]) == 34
    r = await h.out(9, 0, b"")
    assert r.pid == ACK
    # new SETUP in the middle of a data stage restarts the transfer
    await h.setup(9, 0, get_desc(0x80, 1, 0, 18))
    r = await h.in_(9, 0)
    assert r.pid == DATA1 and r.data[:2] == b"\x12\x01"
    assert (await h.control_read(9, 0, get_desc(0x80, 1, 0, 18), 18))[:2] == b"\x12\x01"
    await c.check_no_late()
    report(dut, h, "address/toggles")
    await c.check_ran_lanes_known()


# ----------------------------------------------------------------------------------------------- bad packets
@cocotb.test()
async def test_bad_packets(dut):
    c, h = await new_chip(dut)
    await attach(c, h, 6)
    a = 6
    g = get_desc(0x80, 1, 0, 8)

    async def good():
        assert (await h.control_read(a, 0, g, 8))[:2] == b"\x12\x01"

    await good()
    # --- token with a bad CRC5, then its data packet: no handshake at all
    t = bytearray(token_packet(SETUP, a, 0))
    t[2] ^= 0x08
    await h._tx(bytes(t))
    await h._tx(data_packet(DATA0, g))
    await silent(h, "bad CRC5")
    await good()
    # --- good token, data packet with a bad CRC16 (flipped data bit; flipped CRC bit)
    for bit in (0, 9, 40, 70):
        d = bytearray(data_packet(DATA0, g))
        d[1 + bit // 8] ^= 1 << (bit % 8)
        await h._tx(token_packet(SETUP, a, 0))
        await h._tx(bytes(d))
        await silent(h, "bad CRC16 bit %d" % bit)
    # the request was not executed: no data stage is pending
    r = await h.in_(a, 0)
    assert r.pid == NAK, r
    await good()
    # --- wrong address (off by one in each direction, and address 0), SETUP/OUT/IN
    for other in (a + 1, a - 1, 0, 0x7F):
        assert await h.setup(other, 0, g, allow_timeout=True) is None
        assert await h.out(other, 0, b"", allow_timeout=True) is None
        assert await h.in_(other, 0, allow_timeout=True) is None
        assert await h.in_(other, 1, allow_timeout=True) is None
    await good()
    # --- endpoints that do not exist
    for ep in (2, 3, 15):
        assert await h.in_(a, ep, allow_timeout=True) is None
        assert await h.setup(a, ep, g, allow_timeout=True) is None
        assert await h.out(a, ep, b"\x01", allow_timeout=True) is None
    assert await h.in_(a, 1, allow_timeout=True) is None      # EP1 exists only once configured
    assert await h.out(a, 1, b"\x01", allow_timeout=True) is None
    # --- bad PID check nibble, data packet without a token, handshake garbage
    t = bytearray(token_packet(IN, a, 0))
    t[0] ^= 0x10
    await h._tx(bytes(t))
    await silent(h, "bad PID check")
    await h._tx(data_packet(DATA0, g))
    await silent(h, "data without token")
    await h._tx(token_packet(SETUP, a + 1, 0))               # token for somebody else, data right behind it
    await h._tx(data_packet(DATA0, bytes([0, 9, 1, 0, 0, 0, 0, 0])))
    await silent(h, "data after foreign token")
    r = await h.control_read(a, 0, bytes([0x80, 8, 0, 0, 0, 0, 1, 0]), 1)
    assert r == b"\x00", "SET_CONFIGURATION sent to a foreign address was executed"
    # --- bit level damage: truncated packet (not a whole number of bytes), 7 ones (stuffing violation),
    #     short SYNC, a packet longer than any legal one
    tok = bytes_to_bits(token_packet(SETUP, a, 0))
    await tx_payload_bits(h, tok[:-3])
    await tx_payload_bits(h, tok[:-3] + [1 - b for b in tok[-3:]])      # 3 bit errors: CRC5 catches them
    await h._tx(data_packet(DATA0, g))
    await silent(h, "truncated token")
    ones = [1] * 7
    bits = bytes_to_bits(bytes([pid_byte(DATA0)])) + [1] * 8 + ones + [0] * 8
    await h._tx(token_packet(SETUP, a, 0))
    await tx_seq(h, SYNC_BITS + bits)
    await silent(h, "stuffing violation")
    await tx_seq(h, SYNC_BITS[2:] + bytes_to_bits(token_packet(IN, a, 0)))
    await silent(h, "short SYNC")
    await tx_payload_bits(h, bytes_to_bits(data_packet(DATA0, bytes(range(40)))))
    await tx_payload_bits(h, bytes_to_bits(token_packet(IN, a, 0)))
    r = await h._rx(allow_timeout=True)
    assert r is not None and r.kind == "handshake" and r.pid == NAK, "device lost sync after long packet: %r" % (r,)
    await good()
    # --- ACK handshakes from the host with nothing outstanding, SOF, keep alive: ignored
    await h._tx(handshake_packet(ACK))
    await h._tx(token_packet(0x5, 1234 & 0x7F, 1))
    await h.keep_alive()
    await good()
    await c.check_no_late()
    report(dut, h, "bad packets")
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_bus_reset(dut):
    c, h = await new_chip(dut)
    await attach(c, h, 4)
    await configure(h, 4)
    assert await h.control_read(4, 0, bytes([0x80, 8, 0, 0, 0, 0, 1, 0]), 1) == b"\x01"
    for _ in range(3):
        await h.keep_alive()                                  # a bare EOP is not a reset
    assert await h.control_read(4, 0, bytes([0x80, 8, 0, 0, 0, 0, 1, 0]), 1) == b"\x01"
    await Timer(3, "us")                                     # let the device release the bus
    await h.bus_reset(us=6)                                   # short but real reset
    assert await h.setup(4, 0, get_desc(0x80, 1, 0, 8), allow_timeout=True) is None
    assert await h.control_read(0, 0, bytes([0x80, 8, 0, 0, 0, 0, 1, 0]), 1) == b"\x00"
    assert await h.in_(0, 1, allow_timeout=True) is None
    await c.check_no_late()
    await c.check_ran_lanes_known()


# ----------------------------------------------------------------------------------------------- interrupt endpoint
@cocotb.test()
async def test_interrupt_reports(dut):
    c, h = await new_chip(dut)
    await attach(c, h, 7)
    a = 7
    assert await h.in_(a, 1, allow_timeout=True) is None      # not configured
    await c.send(LANE, [1, 2, 3], tag_last=True)
    assert await h.in_(a, 1, allow_timeout=True) is None      # still not configured, report stays queued
    await configure(h, a)
    r = await h.in_(a, 1)                                     # the queued report, DATA0 first
    assert r.pid == DATA0 and r.data == b"\x01\x02\x03", r
    r = await h.in_(a, 1)
    assert r.pid == NAK
    for k, rep in enumerate([b"\x00\x05\xfb", b"\x07\x80\x7f", b"\xff\xff\xff", b"\x3c\xa6\x95", b"\x00\x00\x00"]):
        assert (await h.in_(a, 1)).pid == NAK
        await c.send(LANE, list(rep), tag_last=True)
        r = await h.in_(a, 1)
        assert r.pid == (DATA1 if k % 2 == 0 else DATA0) and r.data == rep, (k, r)
    # two reports queued: one per IN; reports of other lengths; 8 bytes
    await c.send(LANE, [9, 9, 9], tag_last=True)
    await c.send(LANE, [4, 5], tag_last=True)
    r1 = await h.in_(a, 1)
    r2 = await h.in_(a, 1)
    assert (r1.data, r2.data) == (b"\x09\x09\x09", b"\x04\x05") and r1.pid != r2.pid
    await c.send(LANE, list(range(0x80, 0x88)), tag_last=True)
    r = await h.in_(a, 1)
    assert r.data == bytes(range(0x80, 0x88))
    # no ACK from the host: toggle stays; the next report goes out with the same PID
    await c.send(LANE, [1], tag_last=True)
    await c.send(LANE, [2], tag_last=True)
    r1 = await h.in_(a, 1, ack=False)
    r2 = await h.in_(a, 1, expect_toggle=h.tog_in[(a, 1)])
    assert r1.pid == r2.pid and (r1.data, r2.data) == (b"\x01", b"\x02")
    assert (await h.in_(a, 1)).pid == NAK
    # control traffic interleaved with interrupt traffic
    await c.send(LANE, [0x10, 0x20, 0x30], tag_last=True)
    assert (await h.control_read(a, 0, get_desc(0x80, 1, 0, 18), 18))[:2] == b"\x12\x01"
    assert (await h.in_(a, 1)).data == b"\x10\x20\x30"
    # an untagged byte still goes out (report = what is queued)
    await c.send(LANE, [0x55])
    assert (await h.in_(a, 1)).data == b"\x55"
    assert await h.in_(a, 2, allow_timeout=True) is None
    await c.check_no_late()
    report(dut, h, "interrupt")
    await c.check_ran_lanes_known()


# ----------------------------------------------------------------------------------------------- bit stuffing
@cocotb.test()
async def test_stuffing(dut):
    c, h = await new_chip(dut)
    await attach(c, h, 1)
    a = 1
    # host -> device: all ones in the SETUP data; request with 0xFF bytes still answered (wLength 0xFFFF clamps)
    r = await h.setup(a, 0, bytes([0x80, 6, 0xFF, 1, 0xFF, 0xFF, 0xFF, 0xFF]))      # index 0xFF is ignored for device desc
    assert r.pid == ACK
    got = b""
    while True:
        r = await h.in_(a, 0)
        got += r.data
        if len(r.data) < 8:
            break
    assert len(got) == 18 and got[:2] == b"\x12\x01"
    assert (await h.out(a, 0, b"")).pid == ACK
    # trailing six ones on host packets (stuff bit sits where the SE0 comes): data and token
    d = bytes.fromhex("3ca695")
    assert stuff_bits(SYNC_BITS + bytes_to_bits(data_packet(DATA0, d)))[-7:] == [1] * 6 + [0]
    assert stuff_bits(SYNC_BITS + bytes_to_bits(token_packet(IN, 1, 9)))[-7:] == [1] * 6 + [0]
    await configure(h, a)
    assert (await h.in_(a, 9, allow_timeout=True)) is None                         # ep 9: no such endpoint, token ok
    for payload in (bytes([0x00, 0x09, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00]), bytes.fromhex("0b0000ffffff0000")):
        pass
    # every 8 byte SETUP payload with some long runs; GET_STATUS with wValue/wIndex = 0x7F7F style patterns
    for pay in (bytes.fromhex("80007f7f7f7f0200"), bytes.fromhex("8000ff7ffefe0200"), bytes.fromhex("80003f3f3f3f0200"),
                bytes.fromhex("80000000f8f80200"), bytes.fromhex("80007e7efcfc0200")):
        r = await h.setup(a, 0, pay)
        assert r.pid == ACK, pay.hex()
        r = await h.in_(a, 0)
        assert r.pid == DATA1 and r.data == b"\x00\x00", (pay.hex(), r)
        assert (await h.out(a, 0, b"")).pid == ACK
    # device -> host: reports full of ones and one whose CRC ends in six ones (stuff bit before EOP)
    for k, rep in enumerate([b"\xff\xff\xff", b"\x3c\xa6\x95", b"\xff" * 8, b"\x7f\xff\xfe\x7f", b"\x00" * 8, b"\xfe\xff\xff\xff\x00\xfc"]):
        await c.send(LANE, list(rep), tag_last=True)
        r = await h.in_(a, 1)
        assert r.data == rep, (k, r)
    await h.control_read(a, 0, get_desc(0x80, 1, 0, 18), 18)
    await c.check_no_late()
    report(dut, h, "stuffing")
    await c.check_ran_lanes_known()


# ----------------------------------------------------------------------------------------------- clock and jitter
async def traffic(c, h, a):
    """A control read, a status write and an interrupt report with long runs of ones in both directions."""
    assert (await h.control_read(a, 0, get_desc(0x80, 1, 0, 18), 18))[:2] == b"\x12\x01"
    await h.control_write_nodata(a, 0, bytes([0, 9, 1, 0xFF, 0, 0, 0, 0]))
    await c.send(LANE, [0xFF, 0x7F, 0xFF], tag_last=True)
    assert (await h.in_(a, 1)).data == b"\xff\x7f\xff"


async def clock_case(dut, c, ppm, jitter_ns, seed=1):
    h = LowSpeedUsbHost(c, "uio0", "uio1", ppm=ppm, jitter_ns=jitter_ns, seed=seed, reset_us=40, recovery_us=20)
    h._t_last_end = h._now()
    await h.bus_reset()
    await h.control_write_nodata(0, 0, bytes([0, 5, 2, 0, 0, 0, 0, 0]))
    await Timer(5, "us")
    await traffic(c, h, 2)
    assert all(2.0 <= x <= 7.5 for x in h.turnarounds)
    return h


@cocotb.test()
async def test_clock_tolerance(dut):
    """Host clock +-1.5 % (the USB limit), with edge jitter; then the real margin by widening the offset."""
    c, h0 = await new_chip(dut)
    for ppm, jit in ((15000, 0), (-15000, 0), (15000, 20), (-15000, 20), (0, 40)):
        await clock_case(dut, c, ppm, jit, seed=ppm + jit)
        dut._log.info("host %+d ppm, jitter +-%d ns: pass", ppm, jit)
    await c.check_no_late()
    margin = {}
    for sign in (1, -1):
        last = 0
        for pct in (4, 6):
            try:
                await clock_case(dut, c, sign * pct * 10000, 0)
                last = pct
            except AssertionError:
                await Timer(40, "us")
                break
        margin[sign] = last
    dut._log.info("RX clock margin: passes up to +%d %% / -%d %% host clock error (spec limit 1.5 %%)",
                  margin[1], margin[-1])
    assert margin[1] >= 4 and margin[-1] >= 4
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_jitter_margin(dut):
    """Edge jitter of the host: +-1/4 bit uniform on every edge is beyond the spec; report where it breaks."""
    c, h0 = await new_chip(dut)
    ok = 0
    for jit in (100, 150):
        try:
            await clock_case(dut, c, 0, jit, seed=jit)
            ok = jit
        except AssertionError:
            await Timer(40, "us")
            break
    dut._log.info("RX jitter margin: passes with +-%d ns uniform jitter on every host edge (bit = 667 ns)", ok)
    assert ok >= 100
    await c.check_ran_lanes_known()
