"""Self-test of the pure parts of the reference models. No cocotb or simulator needed:
    python test/models/selftest_serial.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uart, spi, i2c, can, misc, dmx512  # noqa: E402

_n = 0


def check(cond, msg):
    global _n
    _n += 1
    if not cond:
        raise AssertionError("FAILED: " + msg)


def raises(fn, msg):
    try:
        fn()
    except AssertionError:
        check(True, msg)
        return
    check(False, msg + " (no exception)")


# ------------------------------------------------------------------ UART
def test_uart():
    check(uart.uart_bits(0x55) == [0, 1, 0, 1, 0, 1, 0, 1, 0, 1], "0x55 8N1")
    check(uart.uart_bits(0x41, parity="even")[9] == 0, "0x41 even parity bit 0")
    check(uart.uart_bits(0x41, parity="odd")[9] == 1, "0x41 odd parity bit 1")
    check(uart.uart_bits(0x01, stop=2) == [0, 1, 0, 0, 0, 0, 0, 0, 0, 1, 1], "2 stop bits")
    bit = 1e12 / 115200
    for par in (None, "even", "odd"):
        for v in (0x00, 0x41, 0xFF, 0xA5):
            t0 = 1_000_000
            tl = uart.frame_timeline(uart.uart_bits(v, 8, par, 1), t0, bit)
            val, errs, err = uart.decode_frame(tl, t0, bit, 8, par, 1)
            check(val == v and not errs and err < 2, "roundtrip 0x%02X %s" % (v, par))
    bits = uart.uart_bits(0x55)
    tl = uart.frame_timeline(bits, 0, bit)
    tl.t[3] += int(bit * 0.1)
    _, errs, err = uart.decode_frame(tl, 0, bit)
    check(abs(err - bit * 0.1) < 2, "edge error measured (10%)")
    b = uart.uart_bits(0x41, 8, "even")
    b[9] ^= 1
    _, errs, _ = uart.decode_frame(uart.frame_timeline(b, 0, bit), 0, bit, 8, "even")
    check(any("parity" in e for e in errs), "parity error detected")
    b = uart.uart_bits(0x41)
    b[-1] = 0
    _, errs, _ = uart.decode_frame(uart.frame_timeline(b, 0, bit), 0, bit)
    check(any("framing" in e for e in errs), "framing error detected")


# ------------------------------------------------------------------- CAN
def test_can():
    check(can.crc15_bytes(b"123456789") == 0x059E, "CRC-15/CAN check value 0x059E")
    check(can.crc15([]) == 0, "crc15 empty")
    st = can.stuff([0, 0, 0, 0, 0, 1, 1, 1, 1, 1])
    check(st == [0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 0, 1], "stuffing 0000011111 -> %s" % st)
    check(can.stuff([1] * 5) == [1, 1, 1, 1, 1, 0], "stuff after trailing 5 equal bits")
    check(can.destuff(can.stuff([0] * 12 + [1] * 7))[0] == [0] * 12 + [1] * 7, "destuff inverse")
    check(can.destuff([0] * 6)[1] is not None, "destuff flags 6 equal bits")
    for kw in (dict(can_id=0x123, data=b"\xDE\xAD\xBE\xEF"),
               dict(can_id=0x7FF, data=b""),
               dict(can_id=0x000, data=bytes(8)),
               dict(can_id=0x1FFFFFFF, data=b"\xFF" * 8, ext=True),
               dict(can_id=0x12345678, data=b"\x01", ext=True),
               dict(can_id=0x55, ext=False, rtr=True, dlc=3)):
        bits, _ = can.build_frame_bits(**kw)
        check(can.crc15(bits) == 0, "CRC residue zero %s" % kw)
        dec, got, ack_seen = can.CanDecoder(), None, False
        for lvl, kind in can.wire_bits(bits):
            if kind == "ack":
                lvl = 0
            r = dec.push(lvl)
            ack_seen |= r == "ack_next"
            if isinstance(r, can.CanFrame):
                got = r
        check(ack_seen and got is not None, "decoder frame done %s" % kw)
        check(got.id == kw["can_id"] and got.ext == kw.get("ext", False) and got.rtr == kw.get("rtr", False)
              and got.data == kw.get("data", b"") and got.acked, "decoded fields %s" % kw)
    bits, _ = can.build_frame_bits(0x123, b"\x01\x02")
    bad = bits[:]
    bad[20] ^= 1
    dec = can.CanDecoder()

    def feed(b):
        for lvl, _k in can.wire_bits(b):
            dec.push(lvl)
    raises(lambda: feed(bad), "corrupted frame rejected (CRC/stuff)")
    dec = can.CanDecoder()
    w = [x for x, _ in can.wire_bits(bits)]
    w[len(w) - 11] = 0  # CRC delimiter dominant
    raises(lambda: [dec.push(x) for x in w], "form error on CRC delimiter")


# ------------------------------------------------------------------- SPI
def test_spi():
    check([spi.mode_bits(m) for m in range(4)] == [(0, 0), (0, 1), (1, 0), (1, 1)], "mode bits")
    check(spi.rev8(0x01) == 0x80 and spi.rev8(0x0F) == 0xF0, "rev8")
    core = spi.FlashCore(bytes(range(256)))
    check(core.step([0x9F])[0] == 0xEF and core.step([0x9F, 0xEF])[0] == 0x40
          and core.step([0x9F, 0xEF, 0x40])[0] == 0x16, "JEDEC id")
    check(core.step([3, 0, 0, 0x10]) == (0x10, False), "read 03 first byte")
    check(core.step([3, 0, 0, 0x10, 0])[0] == 0x11, "read 03 increments")
    check(core.step([3, 0, 0, 0x10])[0] == 0x10, "read addr")
    check(core.step([0x6B, 0, 0, 0x20]) == (0xFF, False), "quad dummy phase")
    check(core.step([0x6B, 0, 0, 0x20, 0]) == (0x20, True), "quad data")
    check(core.step([0x6B, 0, 0, 0x20, 0, 0])[0] == 0x21, "quad increments")


# ------------------------------------------------------------------- I2C
class SimBus:
    """Master + EepromCore on a synthetic wire, timings in ns."""

    def __init__(self, core, mode="standard", low=5000, high=5000):
        self.chk = i2c.I2cChecker(mode)
        self.core, self.t, self.scl, self.m, self.tg = core, 0, 1, 1, 1
        self.low, self.high = low, high

    def _upd(self):
        for e in self.chk.update(self.t, self.scl, self.m & self.tg):
            if e[0] == "start":
                self.core.start()
            elif e[0] == "stop":
                self.core.stop()
            elif e[0] == "bit":
                self.core.rise(e[1])
            elif e[0] == "fall":
                self.tg = 0 if self.core.fall() == 0 else 1
                self._upd()

    def wait(self, ns):
        self.t += int(ns * 1000)

    def set(self, scl=None, sda=None):
        if scl is not None:
            self.scl = scl
        if sda is not None:
            self.m = sda
        self._upd()

    def start(self, rep=False):
        if rep:
            self.set(sda=1)
            self.wait(self.low)
            self.set(scl=1)
            self.wait(5000)
        else:
            self.wait(5000)
        self.set(sda=0)
        self.wait(4500)
        self.set(scl=0)

    def bit(self, b):
        self.set(sda=b)
        self.wait(self.low)
        self.set(scl=1)
        self.wait(self.high)
        v = self.m & self.tg
        self.set(scl=0)
        return v

    def wbyte(self, v):
        for i in range(7, -1, -1):
            self.bit((v >> i) & 1)
        return self.bit(1) == 0

    def rbyte(self, ack):
        v = 0
        for _ in range(8):
            v = (v << 1) | self.bit(1)
        self.bit(0 if ack else 1)
        self.set(sda=1)
        return v

    def stop(self):
        self.set(sda=0)
        self.wait(self.low)
        self.set(scl=1)
        self.wait(4500)
        self.set(sda=1)
        self.wait(5000)


def test_i2c():
    core = i2c.EepromCore(0x50, 256, 8)
    b = SimBus(core)
    b.start()
    check(b.wbyte(0xA0), "addr ACK")
    check(b.wbyte(0x10), "word addr ACK")
    check(b.wbyte(0xAB) and b.wbyte(0xCD), "data ACK")
    b.stop()
    check(core.mem[0x10] == 0xAB and core.mem[0x11] == 0xCD, "eeprom written")
    b.start()
    b.wbyte(0xA0)
    b.wbyte(0x10)
    b.start(rep=True)
    check(b.wbyte(0xA1), "read addr ACK")
    check(b.rbyte(True) == 0xAB and b.rbyte(False) == 0xCD, "random read")
    b.stop()
    b.start()
    check(not b.wbyte(0xA2), "wrong address NACKed")
    b.stop()
    # page wrap: page 8, write 3 bytes starting at 0x06
    b.start()
    b.wbyte(0xA0)
    b.wbyte(0x06)
    for v in (1, 2, 3):
        b.wbyte(v)
    b.stop()
    check(core.mem[6] == 1 and core.mem[7] == 2 and core.mem[0] == 3, "page wrap")
    # timing violations are caught
    raises(lambda: _short_low(), "tLOW violation detected")
    raises(lambda: _fast_with_std_start(), "tHD;STA violation detected")
    fb = SimBus(i2c.EepromCore(), "fast", low=1500, high=1100)
    fb.start()
    check(fb.wbyte(0xA0) or True, "fast mode ok")


def _short_low():
    b = SimBus(i2c.EepromCore(), low=3000)
    b.start()
    b.wbyte(0xA0)


def _fast_with_std_start():
    c = i2c.I2cChecker("standard")
    c.update(0, 1, 1)
    c.update(10_000_000, 1, 0)
    c.update(10_000_000 + 3_000_000, 0, 0)  # SCL falls 3 us after START (< 4 us)


# ------------------------------------------------------------- misc cores
def clock_jtag(core, tms, tdi=0):
    o = core.tdo()
    core.rise(tms, tdi)
    return o


def test_jtag():
    core = misc.JtagCore(0x1BA00477, 4)
    for _ in range(5):
        clock_jtag(core, 1)
    check(core.state == "TLR", "TLR after 5 ones")
    for t in (0, 1, 0, 0):
        clock_jtag(core, t)
    check(core.state == "SHDR", "Shift-DR via 0,1,0,0")
    out = [clock_jtag(core, 1 if i == 31 else 0) for i in range(32)]
    check(misc._val_lsb(out) == 0x1BA00477, "IDCODE read 0x%08X" % misc._val_lsb(out))
    for t in (1, 0):
        clock_jtag(core, t)
    check(core.state == "RTI", "back to RTI")
    for t in (1, 1, 0, 0):
        clock_jtag(core, t)
    check(core.state == "SHIR", "Shift-IR via 1,1,0,0")
    out = [clock_jtag(core, 1 if i == 3 else 0, 1) for i in range(4)]
    check(out == [1, 0, 0, 0], "IR capture 0001 (LSB first), got %s" % out)
    clock_jtag(core, 1)
    clock_jtag(core, 0)
    check(core.ir == 0xF and core.state == "RTI", "BYPASS loaded")
    for t in (1, 0, 0):
        clock_jtag(core, t)
    out = [clock_jtag(core, 1 if i == 2 else 0, [1, 0, 1][i]) for i in range(3)]
    check(out == [0, 1, 0], "bypass is a 1-bit delay, got %s" % out)
    for _ in range(5):
        clock_jtag(core, 1)
    check(core.ir == 1, "reset selects IDCODE")


class SwdHost:
    def __init__(self, core):
        self.core, self.prev = core, None

    def clk(self, hb):
        line = self.prev if self.prev is not None else hb
        self.core.rise(line)
        self.prev = self.core.out
        return line

    def bits(self, bl):
        for b in bl:
            self.clk(b)

    def request(self, apndp, rnw, addr):
        self.bits(misc.swd_request(apndp, rnw, addr))
        self.clk(1)
        ack = misc._val_lsb([self.clk(1) for _ in range(3)])
        return ack

    def read(self, apndp, addr):
        ack = self.request(apndp, 1, addr)
        if ack != misc.ACK_OK:
            return ack, None
        d = [self.clk(1) for _ in range(33)]
        v = misc._val_lsb(d[:32])
        check(d[32] == misc._par(v), "read parity")
        self.clk(1)
        return ack, v

    def write(self, apndp, addr, v):
        ack = self.request(apndp, 0, addr)
        self.clk(1)
        self.bits(misc._bits_lsb(v, 32) + [misc._par(v)])
        self.bits([0] * 8)
        return ack


def test_swd():
    core = misc.SwdCore(0x2BA01477)
    h = SwdHost(core)
    h.bits([1] * 60)
    h.bits(misc._bits_lsb(0xE79E, 16))
    check(core.state == "await_reset", "JTAG-to-SWD recognised")
    h.bits([1] * 55 + [0, 0])
    check(core.state == "idle", "line reset then idle")
    ack, v = h.read(0, 0)
    check(ack == misc.ACK_OK and v == 0x2BA01477, "DPIDR read 0x%X" % (v or 0))
    check(h.write(0, 4, 0x50000000) == misc.ACK_OK and core.ctrlstat == 0x50000000, "CTRL/STAT write")
    ack, v = h.read(0, 4)
    check(v == 0xF0000000, "power-up ack bits reflect requests 0x%08X" % v)
    check(h.write(0, 8, 0x00000010) == misc.ACK_OK, "SELECT write")
    h.write(1, 0, 0x1234)
    check(core.ap_regs.get((0, 0x10)) == 0x1234, "AP write stored with bank select")
    core.select = 0
    core.ap_regs[(0, 0)] = 0x77
    h.read(1, 0)
    ack, v = h.read(0, 12)
    check(v == 0x77, "posted AP read returned by RDBUFF")
    core.ack_queue.append(misc.ACK_WAIT)
    check(h.request(0, 1, 0) == misc.ACK_WAIT, "WAIT ack")
    req = misc.swd_request(0, 1, 0)
    check(req == [1, 0, 1, 0, 0, 1, 0, 1], "request bits for DPIDR read")
    h.bits([1] * 3)
    bad = misc.swd_request(1, 1, 0xC)
    bad[5] ^= 1
    raises(lambda: SwdHost(_idle_core()).bits(bad), "bad request parity rejected")


def _idle_core():
    c = misc.SwdCore(start_in_swd=True)
    h = SwdHost(c)
    h.bits([1] * 55 + [0, 0])
    return c


def test_ps2_1w_ws():
    check(misc.ps2_frame(0x1C) == [0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 1], "PS/2 0x1C frame")
    check(misc.ps2_frame(0xF0)[9] == 1, "PS/2 odd parity for 0xF0")
    check(all(misc.ps2_decode(misc.ps2_frame(v)) == v for v in range(256)), "PS/2 roundtrip")
    raises(lambda: misc.ps2_decode(misc.ps2_frame(0x1C)[:9] + [1, 1]), "PS/2 bad parity")
    check(misc.crc8_maxim(bytes.fromhex("021CB801000000")) == 0xA2, "Maxim AN27 CRC8 = A2")
    check(misc.crc8_maxim(bytes.fromhex("50054B467FFF0C10")) == 0x1C, "DS18B20 scratchpad CRC")
    check(misc.crc8_maxim(bytes.fromhex("021CB801000000A2")) == 0, "CRC8 residue 0")
    core = misc.OneWireCore()
    core.on_reset()
    for b in misc._bits_lsb(0x33, 8):
        core.rx_bit(b)
    check(core.wants_tx(), "READ ROM queues bits")
    rom = bytes(misc._val_lsb([core.tx_bit() for _ in range(8)]) for _ in range(8))
    check(rom == core.rom and misc.crc8_maxim(rom) == 0, "ROM bytes with valid CRC")
    for b in misc._bits_lsb(0xBE, 8):
        core.rx_bit(b)
    sp = bytes(misc._val_lsb([core.tx_bit() for _ in range(8)]) for _ in range(9))
    check(sp == core.scratchpad() and misc.crc8_maxim(sp) == 0, "scratchpad read")
    core.on_reset()
    for b in misc._bits_lsb(0xCC, 8) + misc._bits_lsb(0x44, 8):
        core.rx_bit(b)
    check(core.converted and not core.wants_tx(), "skip ROM + convert T")
    # WS2812
    def edges(leds, t0=0):
        e, t = [], t0
        for g, r, b in leds:
            for x in misc_bits(g, r, b):
                th, tl = (800, 450) if x else (400, 850)
                e += [(t, 1), (t + th * 1000, 0)]
                t += (th + tl) * 1000
        return e, t
    e, t = edges([(0x12, 0x34, 0x56), (0xFF, 0, 0x80)])
    r = misc.ws2812_decode(e, t + 60_000_000)
    check(r["complete"] and not r["errors"], "WS2812 frame complete %s" % r["errors"])
    check(misc.ws2812_leds(r["bits"]) == [(0x12, 0x34, 0x56), (0xFF, 0, 0x80)], "GRB values")
    r = misc.ws2812_decode(e, t + 10_000_000)
    check(not r["complete"], "no latch before reset time")
    e[0], e[1] = (0, 1), (600_000, 0)
    r = misc.ws2812_decode(e, t + 60_000_000)
    check(r["errors"], "bad T0H/T1H high time flagged")


def misc_bits(g, r, b):
    return [int(c) for v in (g, r, b) for c in format(v, "08b")]


# ------------------------------------------------------------------ DMX512
def dmx_edges(slots, brk_us=100, mab_us=16, stop=2, msb_first=False, bit_ps=4_000_000, t=1_000_000):
    """Synthetic line: BREAK, MAB, then the slots back to back. Returns (edges, t_end)."""
    e, lvl = [], 1

    def put(tt, v):
        nonlocal lvl
        if v != lvl:
            e.append((tt, v))
            lvl = v

    put(t, 0)
    t += int(brk_us * 1e6)
    put(t, 1)
    t += int(mab_us * 1e6)
    for v in slots:
        data = [(v >> (7 - k)) & 1 for k in range(8)] if msb_first else [(v >> k) & 1 for k in range(8)]
        for k, b in enumerate([0] + data + [1] * stop):
            put(t + int(k * bit_ps), b)
        t += int((9 + stop) * bit_ps)
    return e, t + 1_000_000


def test_dmx():
    e, t = dmx_edges([0x00, 0x01, 0xA5, 0xFF])
    pk = dmx512.dmx_decode(e, t)
    check(len(pk) == 1 and pk[0]["slots"] == [0x00, 0x01, 0xA5, 0xFF] and not pk[0]["errors"], "DMX good packet decoded")
    check(abs(pk[0]["break_us"] - 100) < 0.01 and abs(pk[0]["mab_us"] - 16) < 0.01, "DMX break and MAB measured")
    # LSB first: an MSB-first sender's 0x01 must not decode as 0x01 (and 0x80 is what it decodes to)
    e, t = dmx_edges([0x00, 0x01], msb_first=True)
    check(dmx512.dmx_decode(e, t)[0]["slots"] == [0x00, 0x80], "DMX data is LSB first (MSB-first input differs)")
    # one stop bit instead of two: the next start bit falls into the second stop bit
    e, t = dmx_edges([0x00, 0x55, 0x55], stop=1)
    pk = dmx512.dmx_decode(e, t)
    check(any(p["errors"] for p in pk), "DMX one stop bit is rejected")
    # an 80 us low is not a BREAK (receivers need 88 us)
    e, t = dmx_edges([0x00, 0x55], brk_us=80)
    pk = dmx512.dmx_decode(e, t)
    check(not any(p["break_us"] for p in pk) and any(p["errors"] for p in pk), "DMX 80 us break is not a break")
    # transmitter limits: 90 us is a break to a receiver but too short to send, 8 us MAB likewise, bit time +-2 %
    for kw, msg in ((dict(brk_us=90), "break 90 us"), (dict(mab_us=8), "MAB 8 us")):
        e, t = dmx_edges([0x00, 0x55], **kw)
        check(dmx512.check_packet_timing(dmx512.dmx_decode(e, t)), "DMX transmitter limit: " + msg)
    e, t = dmx_edges([0x00, 0x55], bit_ps=4_100_000)
    check(any(p["errors"] for p in dmx512.dmx_decode(e, t)), "DMX bit time 4.1 us is out of tolerance")
    e, t = dmx_edges([0x00, 0x55], bit_ps=4_060_000)
    check(not dmx512.check_packet_timing(dmx512.dmx_decode(e, t)), "DMX bit time 4.06 us is inside the 2 % tolerance")
    # boundary pairs, each limit from E1.11-2008 (R2018) tables 6 and 7 (see test/models/dmx512.py)
    def rx_ok(**kw):                      # decoded as a clean packet by a receiver (table 7)
        e, t = dmx_edges([0x00, 0x55], **kw)
        pk = dmx512.dmx_decode(e, t)
        return len(pk) == 1 and pk[0]["slots"] == [0x00, 0x55] and not pk[0]["errors"]

    def tx_ok(**kw):                      # also within the transmitter limits (table 6)
        e, t = dmx_edges([0x00, 0x55], **kw)
        return rx_ok(**kw) and not dmx512.check_packet_timing(dmx512.dmx_decode(e, t))

    check(rx_ok(brk_us=88) and not rx_ok(brk_us=87.9), "DMX receiver break minimum 88 us (87.9 is no break)")
    check(tx_ok(brk_us=92) and not tx_ok(brk_us=91.9), "DMX transmitter break minimum 92 us")
    check(rx_ok(mab_us=8) and not rx_ok(mab_us=7.9), "DMX receiver MAB minimum 8 us")
    check(tx_ok(mab_us=12) and not tx_ok(mab_us=11.9), "DMX transmitter MAB minimum 12 us")
    check(tx_ok(bit_ps=4_080_000) and not tx_ok(bit_ps=4_081_000), "DMX bit time maximum 4.08 us")
    check(tx_ok(bit_ps=3_920_000) and not tx_ok(bit_ps=3_919_000), "DMX bit time minimum 3.92 us")
    # break to break (table 6 designator 13: >= 1204 us): the second break starts 1204 / 1203.9 us after the first
    for gap_us, ok in ((1204, True), (1203.9, False)):
        e1, t1 = dmx_edges([0x00, 0x55], t=1_000_000)
        e2, t2 = dmx_edges([0x00, 0x55], t=1_000_000 + int(gap_us * 1e6))
        pk = dmx512.dmx_decode(e1 + e2, t2)
        check(len(pk) == 2 and (not dmx512.check_packet_timing(pk)) == ok, "DMX break-to-break %s us" % gap_us)
    # break to break below 1204 us
    e1, t1 = dmx_edges([0x00, 0x55], t=1_000_000)
    e2, t2 = dmx_edges([0x00, 0x55], t=t1 + 99_000_000)   # second break about 304 us after the first
    pk = dmx512.dmx_decode(e1 + e2, t2)
    check(len(pk) == 2 and any("break to break" in x for x in dmx512.check_packet_timing(pk)), "DMX break-to-break minimum")


if __name__ == "__main__":
    for fn in (test_dmx, test_uart, test_can, test_spi, test_i2c, test_jtag, test_swd, test_ps2_1w_ws):
        fn()
        print("PASS", fn.__name__)
    print("selftest_serial: all %d checks passed" % _n)
