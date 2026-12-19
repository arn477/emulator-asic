"""Independent USB 1.1 low-speed (1.5 Mbit/s) host model, written from the USB 2.0 spec.

Pins (names are passed to the constructor, the chip is the *device*):
    low-speed idle J = D- high, D+ low.  K = D+ high, D- low.  SE0 = both low.
    When nobody drives, the device's pull-up makes D- high and D+ low (set_pull).

Everything time related is kept in integer picoseconds and computed as
`start + round(k * bit_ps)`, so non-integer bit periods (666666.67 ps) do not drift.
Only chip.pin / chip.drive / chip.pin_change / chip.set_pull and cocotb Timer/First are used.

Main API:
    host = LowSpeedUsbHost(chip, "uio0", "uio1", ppm=0, jitter_ns=0)
    await host.bus_reset()
    r = await host.setup(addr, ep, data8)          -> Resp(pid, data)   (handshake)
    r = await host.out(addr, ep, data)             -> Resp
    r = await host.in_(addr, ep)                   -> Resp (DATAx with .data, or NAK/STALL)
    data = await host.control_read(addr, ep, setup8, length)
    await host.control_write_nodata(addr, ep, setup8)
    dev_desc, cfg_desc = await host.enumerate(addr=1)
    r = await host.interrupt_in(addr, ep)
    await host.keep_alive()
Violations raise AssertionError.  Attributes of interest afterwards: turnarounds (bit times),
bit_err_ppm (list), max_run_dev (list), warnings.

The line coding / CRC / decode functions at the top are pure Python (no cocotb) so they can be
self-tested; see selftest_usb_eth.py.
"""
import random
from collections import namedtuple

try:  # guarded so the pure functions can be imported without a simulator
    import cocotb
    from cocotb.triggers import Timer, First
    try:
        from cocotb.simtime import get_sim_time
    except ImportError:  # older cocotb
        from cocotb.utils import get_sim_time
except ImportError:  # pragma: no cover
    cocotb = None
    Timer = First = get_sim_time = None

BIT_PS_NOM = 1e12 / 1.5e6          # 666666.667 ps
EOP_SE0_MIN_PS = 1_250_000
EOP_SE0_MAX_PS = 1_500_000
TURN_MIN_BITS = 2.0
TURN_MAX_BITS = 7.5
BIT_TOL = 0.015                    # 1.5 %

OUT, IN, SOF, SETUP = 0x1, 0x9, 0x5, 0xD
DATA0, DATA1, DATA2, MDATA = 0x3, 0xB, 0x7, 0xF
ACK, NAK, STALL, NYET = 0x2, 0xA, 0xE, 0x6
PRE = 0xC
PID_NAMES = {OUT: "OUT", IN: "IN", SOF: "SOF", SETUP: "SETUP", DATA0: "DATA0", DATA1: "DATA1",
             DATA2: "DATA2", MDATA: "MDATA", ACK: "ACK", NAK: "NAK", STALL: "STALL",
             NYET: "NYET", PRE: "PRE"}


# ----------------------------------------------------------------------------- pure functions
def reverse_bits(v, n):
    return int(format(v, "0%db" % n)[::-1], 2)


def crc5(addr, ep):
    """CRC5 of an 11-bit addr/endpoint field, in the spec's usual published form
    (register value, MSB is transmitted first): addr 0x15 ep 0xE -> 0x17."""
    v = (addr & 0x7F) | ((ep & 0xF) << 7)
    crc = 0x1F
    for i in range(11):
        bit = (v >> i) & 1
        if (crc ^ bit) & 1:
            crc = (crc >> 1) ^ 0x14
        else:
            crc >>= 1
    return reverse_bits(crc ^ 0x1F, 5)


def crc16(data):
    """USB CRC16 (poly 0x8005 reflected, init 0xFFFF, inverted). Sent low byte first."""
    crc = 0xFFFF
    for x in data:
        crc ^= x
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def pid_byte(pid):
    return (pid & 0xF) | ((~pid & 0xF) << 4)


def token_packet(pid, addr, ep):
    v = (addr & 0x7F) | ((ep & 0xF) << 7) | (reverse_bits(crc5(addr, ep), 5) << 11)
    return bytes([pid_byte(pid), v & 0xFF, v >> 8])


def data_packet(pid, data):
    c = crc16(data)
    return bytes([pid_byte(pid)]) + bytes(data) + bytes([c & 0xFF, c >> 8])


def handshake_packet(pid):
    return bytes([pid_byte(pid)])


def bytes_to_bits(b):
    return [(x >> i) & 1 for x in b for i in range(8)]


def bits_to_bytes(bits):
    assert len(bits) % 8 == 0
    return bytes(sum(bits[i + j] << j for j in range(8)) for i in range(0, len(bits), 8))


SYNC_BITS = [0] * 7 + [1]


def stuff_bits(bits):
    """Insert a 0 after every six consecutive 1s (also after the last bit)."""
    out, ones = [], 0
    for b in bits:
        out.append(b)
        if b:
            ones += 1
            if ones == 6:
                out.append(0)
                ones = 0
        else:
            ones = 0
    return out


def packet_bits(payload):
    """SYNC + bit-stuffed payload, in transmission order (before NRZI)."""
    return stuff_bits(SYNC_BITS + bytes_to_bits(payload))


def packet_edges(payload, bit_ps=BIT_PS_NOM, t0=0.0):
    """Edge times (J<->K transitions) of a packet starting from idle J, plus the SE0 start time."""
    bits = packet_bits(payload)
    edges = [t0 + k * bit_ps for k, b in enumerate(bits) if b == 0]
    return edges, t0 + len(bits) * bit_ps


RxInfo = namedtuple("RxInfo", "data t_bit avg_bit bit_err_ppm max_run_dev warnings")


def decode_edges(edges, t_end, nominal=BIT_PS_NOM, bit_tol=BIT_TOL, run_tol=0.3):
    """Edge-based decoder.  edges: times of every J/K transition of the packet (the first one is
    the idle->K start of SYNC), t_end: time the line went to SE0.  Returns RxInfo or raises.

    The bit time is measured on the SYNC (edge 0 to edge 6 = 6 bit times) and must be within
    bit_tol of nominal; afterwards every run between edges must be an integer number of bit
    times (within run_tol of a bit) and the whole-packet average bit time must also be within
    bit_tol.  Bit stuffing and SYNC pattern are verified."""
    if len(edges) < 7:
        raise AssertionError("USB RX: SYNC too short (%d edges)" % len(edges))
    for i in range(6):
        g = edges[i + 1] - edges[i]
        if not 0.5 * nominal <= g <= 1.5 * nominal:
            raise AssertionError("USB RX: SYNC edge %d spacing %.1f ns is not one bit time" % (i, g / 1e3))
    tb = (edges[6] - edges[0]) / 6.0
    if abs(tb / nominal - 1) > bit_tol:
        raise AssertionError("USB RX: bit time %.3f ns off nominal by %.2f %% (limit %.1f %%)"
                             % (tb / 1e3, (tb / nominal - 1) * 100, bit_tol * 100))
    raw, total, maxdev = [], 0, 0.0
    for i, e in enumerate(edges):
        nxt = edges[i + 1] if i + 1 < len(edges) else t_end
        dt = nxt - e
        n = int(round(dt / tb))
        if n < 1:
            raise AssertionError("USB RX: run of %.1f ns shorter than a bit" % (dt / 1e3))
        dev = abs(dt - n * tb) / tb
        maxdev = max(maxdev, dev)
        if dev > run_tol:
            raise AssertionError("USB RX: run %d of %.1f ns is %.2f bit times (not an integer)" % (i, dt / 1e3, dt / tb))
        raw.append(0)
        raw.extend([1] * (n - 1))
        total += n
    avg = (t_end - edges[0]) / total
    if abs(avg / nominal - 1) > bit_tol:
        raise AssertionError("USB RX: average bit time %.3f ns off nominal by %.2f %%"
                             % (avg / 1e3, (avg / nominal - 1) * 100))
    if raw[:8] != SYNC_BITS:
        raise AssertionError("USB RX: bad SYNC pattern %s" % raw[:8])
    bits, ones, warnings = [], 1, []        # the final 1 of SYNC counts for stuffing
    for idx, b in enumerate(raw[8:]):
        if ones == 6:
            if b:
                raise AssertionError("USB RX: bit stuffing violation (7 ones) at bit %d" % idx)
            ones = 0
            continue
        bits.append(b)
        ones = ones + 1 if b else 0
    if ones == 6:
        warnings.append("no stuff bit after trailing six ones")
    if len(bits) % 8:
        raise AssertionError("USB RX: %d bits is not a whole number of bytes" % len(bits))
    return RxInfo(bits_to_bytes(bits), tb, avg, (avg / nominal - 1) * 1e6, maxdev, warnings)


class Packet(namedtuple("Packet", "pid kind data addr ep")):
    @property
    def name(self):
        return PID_NAMES.get(self.pid, "PID%X" % self.pid)


def parse_packet(raw):
    """Check PID complement, CRC5/CRC16 and length.  kind: token / data / handshake."""
    if len(raw) < 1:
        raise AssertionError("USB RX: empty packet")
    pid, chk = raw[0] & 0xF, raw[0] >> 4
    if chk != (~pid & 0xF):
        raise AssertionError("USB RX: PID check field bad (0x%02X)" % raw[0])
    grp = pid & 3
    if grp == 2:
        if len(raw) != 1:
            raise AssertionError("USB RX: handshake %s with %d bytes" % (PID_NAMES.get(pid), len(raw)))
        return Packet(pid, "handshake", b"", None, None)
    if grp == 1:
        if len(raw) != 3:
            raise AssertionError("USB RX: token with %d bytes" % len(raw))
        v = raw[1] | raw[2] << 8
        addr, ep, c = v & 0x7F, (v >> 7) & 0xF, v >> 11
        if c != reverse_bits(crc5(addr, ep), 5):
            raise AssertionError("USB RX: CRC5 error in token")
        return Packet(pid, "token", b"", addr, ep)
    if grp == 3:
        if len(raw) < 3:
            raise AssertionError("USB RX: data packet too short")
        body = bytes(raw[1:-2])
        if crc16(body) != raw[-2] | raw[-1] << 8:
            raise AssertionError("USB RX: CRC16 error (data %s)" % body.hex())
        return Packet(pid, "data", body, None, None)
    raise AssertionError("USB RX: special PID 0x%X" % pid)


class Resp(namedtuple("Resp", "pid data")):
    @property
    def name(self):
        return PID_NAMES.get(self.pid, "PID%X" % self.pid)

    def __repr__(self):
        return "Resp(%s, %s)" % (self.name, self.data.hex())


_LINE = {(0, 1): "J", (1, 0): "K", (0, 0): "SE0", (1, 1): "SE1"}
_DRIVE = {"J": (0, 1), "K": (1, 0), "SE0": (0, 0), None: (None, None)}


# ----------------------------------------------------------------------------- host model
class LowSpeedUsbHost:
    def __init__(self, chip, dp, dm, ppm=0.0, jitter_ns=0.0, seed=1, ipg_bits=4,
                 reset_us=10000, recovery_us=100, nak_delay_us=50, max_naks=2000):
        self.chip, self.dp, self.dm = chip, dp, dm
        self.ppm = ppm
        self.t_bit = BIT_PS_NOM * (1 + ppm * 1e-6)       # host transmit bit time
        self.jitter_ps = jitter_ns * 1e3                  # uniform +-jitter on every edge
        self.rng = random.Random(seed)
        self.ipg_bits, self.reset_us, self.recovery_us = ipg_bits, reset_us, recovery_us
        self.nak_delay_us, self.max_naks = nak_delay_us, max_naks
        self.mps = 8
        self.tog_in, self.tog_out = {}, {}
        self.turnarounds, self.bit_err_ppm, self.max_run_dev, self.warnings = [], [], [], []
        self._t_last_end = 0
        if hasattr(chip, "set_pull"):
            chip.set_pull(dm, 1)
            chip.set_pull(dp, 0)

    # ---- low level
    def _now(self):
        return int(round(get_sim_time("ps")))

    def _state(self):
        return _LINE[(int(self.chip.pin(self.dp)), int(self.chip.pin(self.dm)))]

    def _drive(self, st):
        a, b = _DRIVE[st]
        self.chip.drive(self.dp, a)
        self.chip.drive(self.dm, b)

    async def _wait_change(self, timeout_ps):
        """True if D+/D- changed within timeout_ps, False on timeout."""
        t = cocotb.start_soon(self.chip.pin_change(self.dp, self.dm))
        await First(t, Timer(max(int(timeout_ps), 1), "ps"))
        if t.done():
            return True
        t.cancel()
        return False

    async def _play(self, events):
        """events: [(offset_ps, state)] relative to now. Returns the actual times."""
        t0 = self._now()
        last, times = t0, []
        for off, st in events:
            tgt = t0 + off
            if self.jitter_ps:
                tgt += self.rng.uniform(-self.jitter_ps, self.jitter_ps)
            tgt = max(int(round(tgt)), last)
            d = tgt - self._now()
            if d > 0:
                await Timer(d, "ps")
            self._drive(st)
            last = self._now()
            times.append(last)
        return times

    async def _ipg(self):
        d = self._t_last_end + int(round(self.ipg_bits * self.t_bit)) - self._now()
        if d > 0:
            await Timer(d, "ps")

    async def _tx(self, payload):
        await self._ipg()
        bits = packet_bits(payload)
        T = self.t_bit
        st, ev = "J", []
        for k, b in enumerate(bits):
            if b == 0:
                st = "K" if st == "J" else "J"
                ev.append((k * T, st))
        n = len(bits)
        ev += [(n * T, "SE0"), ((n + 2) * T, "J"), ((n + 3) * T, None)]
        times = await self._play(ev)
        self._t_last_end = times[-2]            # SE0 -> J transition: end of EOP
        return times[-2]

    # ---- receive
    async def _rx(self, allow_timeout=False):
        """Receive one device packet after our last EOP; checks all timing. Returns Packet."""
        T = BIT_PS_NOM
        t_eop = self._t_last_end
        first_to = t_eop + int(round((TURN_MAX_BITS + 12) * T))
        t_first = None
        while True:
            if self._state() != "J":
                t_first = self._now()
                break
            rem = first_to - self._now()
            if rem <= 0 or not await self._wait_change(rem):
                break
            t_edge = self._now()
            await Timer(1, "ps")
            if self._state() != "J":
                t_first = t_edge
                break
        if t_first is None:
            if allow_timeout:
                return None
            raise AssertionError("USB: no device response within %.1f bit times" % (TURN_MAX_BITS + 12))
        if self._state() != "K":
            raise AssertionError("USB: response starts with %s instead of K" % self._state())
        turn = (t_first - t_eop) / T
        self.turnarounds.append(turn)
        if turn < TURN_MIN_BITS:
            raise AssertionError("USB: device turnaround %.2f bit times < %.1f" % (turn, TURN_MIN_BITS))
        if turn > TURN_MAX_BITS:
            raise AssertionError("USB: device turnaround %.2f bit times > %.1f" % (turn, TURN_MAX_BITS))
        edges, prev, t_se0 = [t_first], "K", None
        while True:
            if not await self._wait_change(int(8.5 * T)):
                raise AssertionError("USB RX: no edge/EOP for 8.5 bit times (missing EOP or stuffing)")
            t = self._now()
            await Timer(1, "ps")
            st = self._state()
            if st == prev:
                continue
            if st in ("J", "K"):
                edges.append(t)
                prev = st
            elif st == "SE0":
                t_se0 = t
                break
            else:
                raise AssertionError("USB RX: illegal line state SE1")
        if not await self._wait_change(4_000_000):
            raise AssertionError("USB RX: EOP SE0 longer than 4 us")
        t_j = self._now()
        await Timer(1, "ps")
        if self._state() != "J":
            raise AssertionError("USB RX: EOP not followed by J (got %s)" % self._state())
        w = t_j - t_se0
        if not EOP_SE0_MIN_PS <= w <= EOP_SE0_MAX_PS:
            raise AssertionError("USB RX: EOP SE0 width %.1f ns outside 1250..1500 ns" % (w / 1e3))
        info = decode_edges(edges, t_se0)
        self.bit_err_ppm.append(info.bit_err_ppm)
        self.max_run_dev.append(info.max_run_dev)
        self.warnings.extend(info.warnings)
        self._t_last_end = t_j
        return parse_packet(info.data)

    # ---- bus level
    async def bus_reset(self, us=None):
        us = self.reset_us if us is None else us
        await self._play([(0, "SE0"), (us * 1e6, "J"), (us * 1e6 + self.t_bit, None)])
        self.tog_in.clear()
        self.tog_out.clear()
        self._t_last_end = self._now()
        await Timer(int(self.recovery_us * 1e6), "ps")

    async def keep_alive(self):
        """Low-speed keep-alive: a bare EOP (SE0 SE0 J)."""
        await self._ipg()
        T = self.t_bit
        times = await self._play([(0, "SE0"), (2 * T, "J"), (3 * T, None)])
        self._t_last_end = times[1]

    # ---- transactions
    @staticmethod
    def _need(pkt, kinds):
        assert pkt is not None
        assert pkt.kind in kinds, "USB: expected %s, got %s %s" % (kinds, pkt.kind, pkt.name)

    async def setup(self, addr, ep, data8, allow_timeout=False):
        assert len(data8) == 8
        await self._tx(token_packet(SETUP, addr, ep))
        await self._tx(data_packet(DATA0, bytes(data8)))
        p = await self._rx(allow_timeout)
        if p is None:
            return None
        self._need(p, ("handshake",))
        self.tog_in[(addr, ep)] = 1
        self.tog_out[(addr, ep)] = 1
        return Resp(p.pid, b"")

    async def out(self, addr, ep, data, toggle=None, allow_timeout=False):
        key = (addr, ep)
        tg = self.tog_out.get(key, 0) if toggle is None else toggle
        await self._tx(token_packet(OUT, addr, ep))
        await self._tx(data_packet(DATA1 if tg else DATA0, bytes(data)))
        p = await self._rx(allow_timeout)
        if p is None:
            return None
        self._need(p, ("handshake",))
        if p.pid == ACK:
            self.tog_out[key] = tg ^ 1
        return Resp(p.pid, b"")

    async def in_(self, addr, ep, ack=True, expect_toggle=None, allow_timeout=False):
        key = (addr, ep)
        await self._tx(token_packet(IN, addr, ep))
        p = await self._rx(allow_timeout)
        if p is None:
            return None
        self._need(p, ("data", "handshake"))
        if p.kind == "handshake":
            assert p.pid in (NAK, STALL, NYET), "USB: unexpected handshake %s to IN" % p.name
            return Resp(p.pid, b"")
        exp = self.tog_in.get(key, 0) if expect_toggle is None else expect_toggle
        assert p.pid == (DATA1 if exp else DATA0), \
            "USB: data toggle error, got %s expected DATA%d" % (p.name, exp)
        assert len(p.data) <= 8, "USB: low-speed data packet of %d bytes" % len(p.data)
        if ack:
            await self._tx(handshake_packet(ACK))
            self.tog_in[key] = exp ^ 1
        return Resp(p.pid, p.data)

    async def interrupt_in(self, addr, ep):
        return await self.in_(addr, ep)

    async def _retry(self, fn):
        for _ in range(self.max_naks):
            r = await fn()
            if r.pid != NAK:
                return r
            await Timer(int(self.nak_delay_us * 1e6), "ps")
        raise AssertionError("USB: device NAKs forever")

    async def control_read(self, addr, ep, setup8, length, mps=None):
        mps = mps or self.mps
        r = await self.setup(addr, ep, setup8)
        assert r.pid == ACK, "USB: SETUP answered with %s" % r.name
        data = b""
        while len(data) < length:
            r = await self._retry(lambda: self.in_(addr, ep))
            assert r.pid in (DATA0, DATA1), "USB: data stage answered with %s" % r.name
            data += r.data
            if len(r.data) < mps:
                break
        assert len(data) <= length, "USB: device sent %d > wLength %d" % (len(data), length)
        r = await self._retry(lambda: self.out(addr, ep, b""))
        assert r.pid == ACK, "USB: status stage answered with %s" % r.name
        return data

    async def control_write_nodata(self, addr, ep, setup8):
        r = await self.setup(addr, ep, setup8)
        assert r.pid == ACK, "USB: SETUP answered with %s" % r.name
        r = await self._retry(lambda: self.in_(addr, ep))
        assert r.pid == DATA1 and r.data == b"", "USB: status stage should be zero-length DATA1, got %r" % (r,)

    async def enumerate(self, addr=1, reset=True):
        if reset:
            await self.bus_reset()
        d8 = await self.control_read(0, 0, bytes([0x80, 6, 0, 1, 0, 0, 8, 0]), 8, 8)
        assert len(d8) == 8 and d8[0] == 18 and d8[1] == 1, "USB: bad first 8 bytes of device descriptor %s" % d8.hex()
        self.mps = d8[7]
        assert self.mps == 8, "USB: low-speed bMaxPacketSize0 must be 8"
        await self.control_write_nodata(0, 0, bytes([0x00, 5, addr, 0, 0, 0, 0, 0]))
        await Timer(int(self.recovery_us * 1e6), "ps")
        dev = await self.control_read(addr, 0, bytes([0x80, 6, 0, 1, 0, 0, 18, 0]), 18)
        assert len(dev) == 18 and dev[0] == 18 and dev[1] == 1 and dev[:8] == d8, "USB: bad device descriptor"
        cfg9 = await self.control_read(addr, 0, bytes([0x80, 6, 0, 2, 0, 0, 9, 0]), 9)
        assert cfg9[0] == 9 and cfg9[1] == 2, "USB: bad configuration descriptor header"
        total = cfg9[2] | cfg9[3] << 8
        cfg = await self.control_read(addr, 0, bytes([0x80, 6, 0, 2, 0, 0, total & 255, total >> 8]), total)
        assert len(cfg) == total and cfg[:9] == cfg9, "USB: configuration descriptor length mismatch"
        await self.control_write_nodata(addr, 0, bytes([0x00, 9, cfg[5], 0, 0, 0, 0, 0]))
        return bytes(dev), bytes(cfg)
