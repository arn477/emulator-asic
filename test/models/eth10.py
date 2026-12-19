"""Independent 10BASE-T model (Manchester on a twisted pair), written from IEEE 802.3 clause 14.

Chip pins: TD+/TD- (tdp, tdm) are chip outputs captured by Eth10Receiver; RD+/RD- (rdp, rdm)
are chip inputs driven by Eth10Transmitter.  Differential value d = p - m: +1 positive,
-1 negative, 0 idle (both pins equal).  Single-ended transmit (rdm=None): rdp high = positive,
low = negative or idle.

Conventions: bit 1 = low->high at mid-bit (first half is the complement of the bit value),
bit 0 = high->low.  Frame = 7 x 0x55, SFD 0xD5, data, FCS (zlib.crc32, little endian), all
LSB first, then TP_IDL (last transition positive, held >= 250 ns, then idle).  Link pulse =
single positive pulse ~100 ns, every 16 ms (8..24 ms).

Times are integer ps, grid positions are computed as `start + k * half_bit` so a 100 ns bit
never drifts.  The receiver tracks the grid with a first-order loop (so a constant clock
error of tens of ppm is not reported as grid error) and reports the max deviation in ps/ns.

Eth10Receiver.recv_frame() returns the frame WITHOUT preamble/SFD and WITHOUT FCS (FCS is
checked and kept in .last_fcs / .last_frame_with_fcs).
"""
import random
import struct
import types
import zlib

try:
    import cocotb
    from cocotb.triggers import Timer, First
    try:
        from cocotb.simtime import get_sim_time
    except ImportError:
        from cocotb.utils import get_sim_time
except ImportError:  # pragma: no cover
    cocotb = None
    Timer = First = get_sim_time = None

HALF_PS = 50_000
BIT_PS = 100_000
TP_IDL_MIN_PS = 250_000
LP_MIN_PS, LP_MAX_PS = 60_000, 160_000
LP_INT_MIN_PS, LP_INT_MAX_PS = 8_000_000_000, 24_000_000_000


# ----------------------------------------------------------------------------- pure functions
def eth_fcs(data):
    return zlib.crc32(bytes(data)) & 0xFFFFFFFF


def append_fcs(frame):
    return bytes(frame) + eth_fcs(frame).to_bytes(4, "little")


def frame_bits(frame_with_fcs, preamble_bytes=7):
    data = bytes([0x55] * preamble_bytes + [0xD5]) + bytes(frame_with_fcs)
    return [(x >> i) & 1 for x in data for i in range(8)]


def manchester_levels(bits):
    out = []
    for b in bits:
        out += [-1, +1] if b else [+1, -1]
    return out


def tx_edges(frame_with_fcs, half_ps=HALF_PS, tp_idl_ps=300_000, preamble_bytes=7):
    """[(offset_ps, level)] with level in -1/+1/0, starting from idle; last entry returns to 0."""
    levels = manchester_levels(frame_bits(frame_with_fcs, preamble_bytes))
    ev, prev = [], 0
    for s, l in enumerate(levels):
        if l != prev:
            ev.append((s * half_ps, l))
            prev = l
    S = len(levels)
    if prev < 0:                      # last bit was 0: extra rising edge at the bit boundary
        ev.append((S * half_ps, +1))
        t_hi = S * half_ps
    else:
        t_hi = (S - 1) * half_ps      # rose at mid-bit of the last bit
    ev.append((t_hi + tp_idl_ps, 0))
    return ev


def decode_edges(edges, half=HALF_PS, tol_ps=8000, track_gain=0.25, min_tp_idl_ps=TP_IDL_MIN_PS,
                 max_ppm=100.0, preamble_bits=56, min_frame=64, max_frame=1522):
    """edges: [(t_ps, d)] with d the new differential level, first = idle->negative start of
    frame, last = return to 0.  Returns a namespace with .errors (list of str), .frame_with_fcs,
    .max_dev_ps, .tp_idl_ps, .ppm, .nbits."""
    r = types.SimpleNamespace(errors=[], frame_with_fcs=b"", frame=b"", fcs=None, max_dev_ps=0.0,
                              tp_idl_ps=0, ppm=0.0, nbits=0)
    err = r.errors
    if len(edges) < 3 or edges[-1][1] != 0:
        err.append("capture does not end with return to idle")
        return r
    nz, tz = edges[:-1], edges[-1][0]
    if nz[0][1] > 0:
        err.append("frame starts with a positive half-bit")
        return r
    g, prevk, ks, lv = float(nz[0][0]), -1, [], []
    for t, d in nz:
        off = t - g
        k = int(round(off / half))
        dev = off - k * half
        r.max_dev_ps = max(r.max_dev_ps, abs(dev))
        if abs(dev) > tol_ps and len(err) < 20:
            err.append("edge %d at %d ps is %.1f ns off the half-bit grid (limit %.1f ns)"
                       % (len(ks), t, dev / 1e3, tol_ps / 1e3))
        if k <= prevk and len(err) < 20:
            err.append("edge %d closer than one half-bit to its predecessor" % len(ks))
        g += track_gain * dev
        ks.append(k)
        lv.append(d)
        prevk = k
    # Manchester decode
    bits, i, p, L0, n = [], 0, 1, -1, len(ks)
    while p < n:
        if ks[p] != 2 * i + 1:
            err.append("missing mid-bit transition at bit %d (next edge in slot %d)" % (i, ks[p]))
            break
        lvl = lv[p]
        if L0 < 0 and lvl > 0:
            bits.append(1)
        elif L0 > 0 and lvl < 0:
            bits.append(0)
        else:
            err.append("bad mid-bit transition at bit %d" % i)
            break
        p += 1
        i += 1
        if p < n and ks[p] == 2 * i:
            L0 = lv[p]
            p += 1
        else:
            L0 = lvl
    r.nbits = len(bits)
    # TP_IDL
    r.tp_idl_ps = tz - nz[-1][0]
    if lv[-1] <= 0:
        err.append("TP_IDL: last transition before idle is not positive")
    elif r.tp_idl_ps < min_tp_idl_ps:
        err.append("TP_IDL positive pulse only %.0f ns (min %.0f ns)" % (r.tp_idl_ps / 1e3, min_tp_idl_ps / 1e3))
    # rate (least squares over all edges)
    if len(nz) >= 256:
        mk = sum(ks) / len(ks)
        mt = sum(t for t, _ in nz) / len(nz)
        den = sum((k - mk) ** 2 for k in ks)
        slope = sum((k - mk) * (t - mt) for k, (t, _) in zip(ks, nz)) / den
        r.ppm = (slope / half - 1) * 1e6
        if abs(r.ppm) > max_ppm:
            err.append("bit rate off by %.0f ppm (limit %.0f)" % (r.ppm, max_ppm))
    # preamble / SFD
    j = next((x for x in range(len(bits) - 1) if bits[x] == bits[x + 1]), None)
    if j is None:
        err.append("no SFD found")
        return r
    if bits[:j] != [1, 0] * (j // 2) or bits[j] != 1 or j != preamble_bits + 6:
        err.append("bad preamble/SFD (first repeated bit at %d, expected %d)" % (j, preamble_bits + 6))
        return r
    data = bits[j + 2:]
    if len(data) % 8:
        err.append("%d data bits is not a whole number of bytes" % len(data))
        return r
    fr = bytes(sum(data[a + b] << b for b in range(8)) for a in range(0, len(data), 8))
    r.frame_with_fcs = fr
    if len(fr) < 4:
        err.append("frame shorter than FCS")
        return r
    r.frame, r.fcs = fr[:-4], int.from_bytes(fr[-4:], "little")
    if r.fcs != eth_fcs(r.frame):
        err.append("FCS error: got %08X expected %08X" % (r.fcs, eth_fcs(r.frame)))
    if len(fr) < min_frame:
        err.append("runt frame of %d bytes (min %d incl. FCS)" % (len(fr), min_frame))
    if len(fr) > max_frame:
        err.append("oversize frame of %d bytes" % len(fr))
    return r


# ----------------------------------------------------------------------------- UDP helper
def _mac(m):
    if isinstance(m, str):
        return bytes.fromhex(m.replace(":", "").replace("-", ""))
    return bytes(m)


def _ip(a):
    if isinstance(a, str):
        return bytes(int(x) for x in a.split("."))
    if isinstance(a, int):
        return a.to_bytes(4, "big")
    return bytes(a)


def inet_checksum(data):
    data = bytes(data) + (b"\0" if len(data) % 2 else b"")
    s = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def udp_frame(dst_mac, src_mac, src_ip, dst_ip, sport, dport, payload=b"", ttl=64, ident=0,
              udp_checksum=True, pad=True, tos=0):
    """Ethernet II + IPv4 + UDP frame without FCS (padded to 60 bytes if pad)."""
    payload, sip, dip = bytes(payload), _ip(src_ip), _ip(dst_ip)
    ulen = 8 + len(payload)
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, tos, 20 + ulen, ident, 0x4000, ttl, 17, 0, sip, dip)
    ip = ip[:10] + struct.pack("!H", inet_checksum(ip)) + ip[12:]
    udp = struct.pack("!HHHH", sport, dport, ulen, 0) + payload
    if udp_checksum:
        c = inet_checksum(sip + dip + bytes([0, 17]) + struct.pack("!H", ulen) + udp) or 0xFFFF
        udp = udp[:6] + struct.pack("!H", c) + udp[8:]
    f = _mac(dst_mac) + _mac(src_mac) + b"\x08\x00" + ip + udp
    if pad and len(f) < 60:
        f += bytes(60 - len(f))
    return f


def parse_udp_frame(frame):
    """Validate Ethernet/IPv4/UDP frame (no FCS); returns dict. Raises AssertionError."""
    f = bytes(frame)
    assert f[12:14] == b"\x08\x00", "not IPv4"
    ip = f[14:34]
    assert ip[0] == 0x45 and ip[9] == 17, "not plain IPv4/UDP"
    assert inet_checksum(ip) == 0, "bad IPv4 header checksum"
    tl = struct.unpack("!H", ip[2:4])[0]
    u = f[34:14 + tl]
    sport, dport, ulen, c = struct.unpack("!HHHH", u[:8])
    assert ulen == len(u), "bad UDP length"
    if c:
        assert inet_checksum(ip[12:20] + bytes([0, 17]) + struct.pack("!H", ulen) + u) == 0, "bad UDP checksum"
    return dict(dst_mac=f[:6], src_mac=f[6:12], src_ip=ip[12:16], dst_ip=ip[16:20],
                sport=sport, dport=dport, payload=u[8:], ttl=ip[8], ident=struct.unpack("!H", ip[4:6])[0])


# ----------------------------------------------------------------------------- receiver
class Eth10Receiver:
    def __init__(self, chip, tdp, tdm, tol_ns=8.0, track_gain=0.25, max_ppm=100.0, min_frame=64,
                 idle_timeout_ns=1000):
        self.chip, self.tdp, self.tdm = chip, tdp, tdm
        self.tol_ps = tol_ns * 1e3
        self.track_gain, self.max_ppm, self.min_frame = track_gain, max_ppm, min_frame
        self.idle_timeout_ps = int(idle_timeout_ns * 1e3)
        self.max_dev_ps = 0.0            # over all frames
        self.last_max_dev_ps = 0.0
        self.last_frame_with_fcs = b""
        self.last_fcs = None
        self.last_ppm = 0.0
        self.last_tp_idl_ps = 0
        self.link_pulses = []            # (time_ps, width_ps)
        self.frames = 0

    @property
    def max_dev_ns(self):
        return self.max_dev_ps / 1e3

    def _now(self):
        return int(round(get_sim_time("ps")))

    def _d(self):
        p, m = int(self.chip.pin(self.tdp)), int(self.chip.pin(self.tdm))
        return (p > m) - (p < m)

    async def _wait_change(self, timeout_ps=None):
        if timeout_ps is None:
            await self.chip.pin_change(self.tdp, self.tdm)
            return True
        t = cocotb.start_soon(self.chip.pin_change(self.tdp, self.tdm))
        await First(t, Timer(max(int(timeout_ps), 1), "ps"))
        if t.done():
            return True
        t.cancel()
        return False

    async def _next_event(self, timeout_us=None):
        """Wait for activity; return ('frame', result) or ('nlp', width_ps) or None on timeout."""
        deadline = None if timeout_us is None else self._now() + int(timeout_us * 1e6)
        while True:
            if self._d() != 0:
                t0 = self._now()
                break
            rem = None if deadline is None else deadline - self._now()
            if rem is not None and rem <= 0:
                return None
            if not await self._wait_change(rem):
                return None
            t0 = self._now()
            await Timer(1, "ps")
            if self._d() != 0:
                break
        edges, prev = [(t0, self._d())], self._d()
        while True:
            if not await self._wait_change(self.idle_timeout_ps):
                raise AssertionError("10BASE-T: TD stuck non-idle, no TP_IDL / transition for %d ns"
                                     % (self.idle_timeout_ps // 1000))
            t = self._now()
            await Timer(1, "ps")
            d = self._d()
            if d == prev:
                continue
            edges.append((t, d))
            prev = d
            if d == 0:
                break
            if len(edges) > 40000:
                raise AssertionError("10BASE-T: frame longer than 1522 bytes")
        if edges[0][1] > 0 and len(edges) == 2:
            w = edges[1][0] - edges[0][0]
            self.link_pulses.append((edges[0][0], w))
            if not LP_MIN_PS <= w <= LP_MAX_PS:
                raise AssertionError("10BASE-T: link pulse width %.0f ns outside 60..160 ns" % (w / 1e3))
            if len(self.link_pulses) > 1:
                iv = self.link_pulses[-1][0] - self.link_pulses[-2][0]
                if not LP_INT_MIN_PS <= iv <= LP_INT_MAX_PS:
                    raise AssertionError("10BASE-T: link pulse interval %.2f ms outside 8..24 ms" % (iv / 1e9))
            return ("nlp", w)
        res = decode_edges(edges, tol_ps=self.tol_ps, track_gain=self.track_gain,
                           max_ppm=self.max_ppm, min_frame=self.min_frame)
        self.last_max_dev_ps = res.max_dev_ps
        self.max_dev_ps = max(self.max_dev_ps, res.max_dev_ps)
        self.last_ppm, self.last_tp_idl_ps = res.ppm, res.tp_idl_ps
        if res.errors:
            raise AssertionError("10BASE-T RX: " + "; ".join(res.errors[:6]))
        self.frames += 1
        self.last_frame_with_fcs, self.last_fcs = res.frame_with_fcs, res.fcs
        return ("frame", res)

    async def recv_frame(self, timeout_us=2000, allow_timeout=False):
        """Next frame (link pulses are recorded and skipped); bytes without preamble/FCS."""
        deadline = self._now() + int(timeout_us * 1e6)
        while True:
            ev = await self._next_event(max((deadline - self._now()) / 1e6, 0.001))
            if ev is None:
                if allow_timeout:
                    return None
                raise AssertionError("10BASE-T: no frame within %g us" % timeout_us)
            if ev[0] == "frame":
                return ev[1].frame

    async def wait_link_pulse(self, timeout_us=30000):
        """Wait for a link pulse; returns its width in ns. A frame arriving first is an error."""
        ev = await self._next_event(timeout_us)
        assert ev is not None, "10BASE-T: no link pulse within %g us" % timeout_us
        assert ev[0] == "nlp", "10BASE-T: expected link pulse, got a frame"
        return ev[1] / 1e3

    async def expect_no_activity(self, us):
        ev = await self._next_event(us)
        assert ev is None, "10BASE-T: unexpected activity on TD"


# ----------------------------------------------------------------------------- transmitter
class Eth10Transmitter:
    def __init__(self, chip, rdp, rdm=None, ppm=0, jitter_ns=0, tp_idl_ns=300, idle=0, seed=1):
        self.chip, self.rdp, self.rdm = chip, rdp, rdm
        self.scale = 1 + ppm * 1e-6
        self.jitter_ps = jitter_ns * 1e3     # uniform +-jitter on every edge
        self.tp_idl_ps = int(tp_idl_ns * 1e3)
        self.idle = idle
        self.rng = random.Random(seed)
        self._level(0)

    def _now(self):
        return int(round(get_sim_time("ps")))

    def _level(self, l):
        if self.rdm is None:
            self.chip.drive(self.rdp, 1 if l > 0 else 0)
        elif l > 0:
            self.chip.drive(self.rdp, 1)
            self.chip.drive(self.rdm, 0)
        elif l < 0:
            self.chip.drive(self.rdp, 0)
            self.chip.drive(self.rdm, 1)
        else:
            self.chip.drive(self.rdp, self.idle)
            self.chip.drive(self.rdm, self.idle)

    async def _play(self, events):
        t0 = self._now()
        last = t0
        for off, l in events:
            tgt = t0 + off * self.scale
            if self.jitter_ps:
                tgt += self.rng.uniform(-self.jitter_ps, self.jitter_ps)
            tgt = max(int(round(tgt)), last)
            d = tgt - self._now()
            if d > 0:
                await Timer(d, "ps")
            self._level(l)
            last = self._now()

    async def send(self, frame, fcs=True, bad_fcs=False, tp_idl_ns=None, preamble_bytes=7):
        """Send frame (without FCS unless fcs=False): preamble, SFD, data, FCS, TP_IDL."""
        f = append_fcs(frame) if fcs else bytes(frame)
        if bad_fcs:
            f = f[:-1] + bytes([f[-1] ^ 0x01])
        tp = self.tp_idl_ps if tp_idl_ns is None else int(tp_idl_ns * 1e3)
        await self._play(tx_edges(f, HALF_PS, tp, preamble_bytes))

    async def link_pulse(self, width_ns=100):
        await self._play([(0, +1), (width_ns * 1e3, 0)])

    async def idle_for(self, ns):
        await Timer(max(int(ns * 1e3), 1), "ps")

    async def link_pulses(self, count, interval_ms=16):
        for _ in range(count):
            await self.link_pulse()
            await Timer(int(interval_ms * 1e9), "ps")
