"""CAN 2.0A/B reference node. Dominant = 0. Wire = AND(chip TX, node); the node drives
the chip's RX pin with the bus level. Pure helpers: crc15, stuff, CanDecoder."""
import bisect
from dataclasses import dataclass

try:
    import cocotb
    from cocotb.triggers import Timer, First, Event
    from cocotb.utils import get_sim_time
except Exception:
    cocotb = Timer = First = Event = get_sim_time = None


def _now_ps():
    return int(get_sim_time("ps"))


async def _sleep_ps(ps):
    ps = int(round(ps))
    if ps > 0:
        try:
            await Timer(ps, "ps", round_mode="round")
        except TypeError:
            await Timer(ps, "ps")


async def _sleep_until(t):
    await _sleep_ps(t - _now_ps())


async def _ev_wait(ev):
    await ev.wait()


async def _wait_event(ev, timeout_ps):
    t = cocotb.start_soon(_ev_wait(ev))
    await First(t, Timer(max(1, int(timeout_ps)), "ps"))
    if t.done():
        return True
    t.cancel()
    return False


# ----------------------------------------------------------------- pure part
class CanError(AssertionError):
    pass


CAN_POLY = 0x4599


def crc15(bits):
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= CAN_POLY
    return crc


def bits_of(value, n):
    return [(value >> i) & 1 for i in range(n - 1, -1, -1)]


def crc15_bytes(data):
    return crc15([b for x in data for b in bits_of(x, 8)])


@dataclass
class CanFrame:
    id: int
    ext: bool = False
    rtr: bool = False
    dlc: int = 0
    data: bytes = b""
    crc: int = 0
    acked: bool = False
    stuff_bits: int = 0


def build_frame_bits(can_id, data=b"", ext=False, rtr=False, dlc=None):
    """Unstuffed SOF..CRC. Returns (bits, arb_len)."""
    data = bytes(data)
    if dlc is None:
        dlc = len(data)
    nbytes = 0 if rtr else min(dlc, 8)
    if not rtr:
        assert len(data) == nbytes, "data length does not match dlc"
    b = [0]
    if ext:
        b += bits_of(can_id >> 18, 11) + [1, 1] + bits_of(can_id & 0x3FFFF, 18) + [int(rtr), 0, 0]
        arb = 1 + 11 + 1 + 1 + 18 + 1
    else:
        b += bits_of(can_id, 11) + [int(rtr), 0, 0]
        arb = 1 + 11 + 1
    b += bits_of(dlc, 4)
    if not rtr:
        for x in data:
            b += bits_of(x, 8)
    b += bits_of(crc15(b), 15)
    return b, arb


def stuff_flags(bits):
    """-> list of (bit, is_stuff, original_index or None). A stuff bit follows any 5 equal
    bits, including after the last CRC bit."""
    out, run, last = [], 0, None
    for i, x in enumerate(bits):
        out.append((x, False, i))
        run = run + 1 if x == last else 1
        last = x
        if run == 5:
            out.append((1 - x, True, None))
            last, run = 1 - x, 1
    return out


def stuff(bits):
    return [x for x, _, _ in stuff_flags(bits)]


def destuff(bits):
    """-> (bits, error_or_None)"""
    out, run, last, i = [], 0, None, 0
    while i < len(bits):
        x = bits[i]
        out.append(x)
        run = run + 1 if x == last else 1
        last = x
        if run == 5 and i + 1 < len(bits):
            i += 1
            if bits[i] == last:
                return out, "stuff error at wire bit %d" % i
            last, run = bits[i], 1
        i += 1
    return out, None


def wire_bits(bits):
    """-> list of (level, kind) for the whole frame as a transmitter drives it."""
    w = [(x, "stuff" if s else "body") for x, s, _ in stuff_flags(bits)]
    return w + [(1, "crcdel"), (1, "ack"), (1, "ackdel")] + [(1, "eof")] * 7 + [(1, "ifs")] * 3


class CanDecoder:
    """Feed sampled bus bits one at a time. push() returns None, 'ack_next' (the next bit
    is the ACK slot: a receiver drives dominant) or a CanFrame (after EOF). Raises CanError."""

    def __init__(self):
        self.state, self.bits = "idle", []
        self.run, self.last, self.nstuff, self.cnt = 0, None, 0, 0
        self.total, self.acked = None, False

    def _total(self):
        b, n = self.bits, len(self.bits)
        if n < 14:
            return None
        hdr = 19 if b[13] == 0 else 39
        if n < hdr:
            return None
        rtr = b[12] if b[13] == 0 else b[32]
        dlc = int("".join(map(str, b[hdr - 4:hdr])), 2)
        return hdr + (0 if rtr else 8 * min(dlc, 8)) + 15

    def push(self, bit):
        st = self.state
        if st == "idle":
            if bit == 0:
                self.state, self.bits, self.run, self.last = "body", [0], 1, 0
                self.nstuff, self.total = 0, None
            return None
        if st == "body":
            if self.run == 5:
                if bit == self.last:
                    raise CanError("stuff error (6 equal bits) after %d bits" % len(self.bits))
                self.last, self.run = bit, 1
                self.nstuff += 1
                return None
            self.run = self.run + 1 if bit == self.last else 1
            self.last = bit
            self.bits.append(bit)
            if self.total is None:
                self.total = self._total()
            if self.total is not None and len(self.bits) == self.total:
                body = self.bits[:-15]
                rx = int("".join(map(str, self.bits[-15:])), 2)
                if crc15(body) != rx:
                    raise CanError("CRC error: got 0x%04X expected 0x%04X" % (rx, crc15(body)))
                self.state = "stuff_tail" if self.run == 5 else "crcdel"
            return None
        if st == "stuff_tail":
            if bit == self.last:
                raise CanError("stuff error after CRC")
            self.state = "crcdel"
            self.nstuff += 1
            return None
        if st == "crcdel":
            if bit != 1:
                raise CanError("form error: CRC delimiter dominant")
            self.state = "ack"
            return "ack_next"
        if st == "ack":
            self.acked = bit == 0
            self.state = "ackdel"
            return None
        if st == "ackdel":
            if bit != 1:
                raise CanError("form error: ACK delimiter dominant")
            self.state, self.cnt = "eof", 0
            return None
        if st == "eof":
            if bit != 1:
                raise CanError("form error: dominant bit in EOF (bit %d)" % (self.cnt + 1))
            self.cnt += 1
            if self.cnt == 7:
                self.state = "idle"
                return self._frame()
            return None

    def _frame(self):
        b = self.bits
        if b[13] == 0:
            ext, cid, rtr, hdr = False, int("".join(map(str, b[1:12])), 2), bool(b[12]), 19
        else:
            ext, hdr, rtr = True, 39, bool(b[32])
            cid = (int("".join(map(str, b[1:12])), 2) << 18) | int("".join(map(str, b[14:32])), 2)
        dlc = int("".join(map(str, b[hdr - 4:hdr])), 2)
        n = 0 if rtr else min(dlc, 8)
        data = bytes(int("".join(map(str, b[hdr + 8 * i:hdr + 8 * i + 8])), 2) for i in range(n))
        return CanFrame(cid, ext, rtr, dlc, data, int("".join(map(str, b[-15:])), 2),
                        self.acked, self.nstuff)


# ------------------------------------------------------------- cocotb model
class CanNode:
    def __init__(self, chip, tx_pin_of_chip, rx_pin_of_chip, bitrate, sample_point=0.75,
                 tol_pct=3.0, ack=True, tol_ns=None):
        self.chip, self.tx, self.rx = chip, tx_pin_of_chip, rx_pin_of_chip
        self.bit_ps = 1e12 / bitrate
        self.sp, self.tol_pct, self.ack = sample_point, tol_pct, ack
        self.tol_ns = tol_ns   # when given, the limit on the edge error in ns instead of tol_pct (a fraction of the bit)
        self._lvl = 1
        self._t, self._v = [], []
        self._ptr = 0
        self._ev = Event()
        self.frames = []
        self.max_edge_err_ns = 0.0
        self.max_edge_err_pct = 0.0
        self.lost_arbitration = False
        self._upd()
        self._task = cocotb.start_soon(self._mon())

    def _bus(self):
        return self.chip.pin(self.tx) & self._lvl

    def _upd(self):
        self.chip.drive(self.rx, self._bus())

    def _set(self, lvl):
        self._lvl = lvl
        self._upd()

    async def _mon(self):
        while True:
            await self.chip.pin_change(self.tx)
            self._t.append(_now_ps())
            self._v.append(self.chip.pin(self.tx))
            self._upd()
            self._ev.set()

    def _bnd(self, anchor_t, anchor_k, k):
        return anchor_t + (k - anchor_k) * self.bit_ps

    async def recv(self, timeout_us=10000):
        """Wait for a frame sent by the chip, ACK it (if ack=True) and return CanFrame."""
        deadline = _now_ps() + int(timeout_us * 1e6)
        while True:
            self._ev.clear()
            i = next((j for j in range(self._ptr, len(self._t)) if self._v[j] == 0), None)
            if i is not None:
                break
            rem = deadline - _now_ps()
            assert rem > 0, "CAN: timeout waiting for SOF"
            await _wait_event(self._ev, rem)
        anchor_t, anchor_k, k, j = self._t[i], 0, 0, i + 1
        dec, ack_k, max_err = CanDecoder(), None, 0.0
        try:
            while True:
                ts = self._bnd(anchor_t, anchor_k, k) + self.sp * self.bit_ps
                await _sleep_until(ts)
                while j < len(self._t) and self._t[j] <= ts:
                    e = self._t[j]
                    m = round((e - anchor_t) / self.bit_ps) + anchor_k
                    max_err = max(max_err, abs(e - self._bnd(anchor_t, anchor_k, m)))
                    if self._v[j] == 0:
                        anchor_t, anchor_k = e, m
                    j += 1
                r = dec.push(self._bus())
                if k == ack_k:
                    await _sleep_until(self._bnd(anchor_t, anchor_k, k + 1))
                    self._set(1)
                if r == "ack_next" and self.ack:
                    await _sleep_until(self._bnd(anchor_t, anchor_k, k + 1))
                    self._set(0)
                    ack_k = k + 1
                k += 1
                if isinstance(r, CanFrame):
                    break
        finally:
            self._set(1)
        self._ptr = bisect.bisect_right(self._t, ts)
        self.max_edge_err_ns = max(self.max_edge_err_ns, max_err / 1000.0)
        self.max_edge_err_pct = max(self.max_edge_err_pct, 100.0 * max_err / self.bit_ps)
        if self.tol_ns is not None:
            assert self.max_edge_err_ns <= self.tol_ns, \
                "CAN: edge error %.1f ns = %.2f%% of bit (limit %.1f ns)" % (
                    self.max_edge_err_ns, self.max_edge_err_pct, self.tol_ns)
        else:
            assert self.max_edge_err_pct <= self.tol_pct, \
                "CAN: edge error %.1f ns = %.2f%% of bit (limit %.1f%%)" % (
                    self.max_edge_err_ns, self.max_edge_err_pct, self.tol_pct)
        self.frames.append(r)
        return r

    async def _wait_idle(self, nbits=11):
        while True:
            if self.chip.pin(self.tx) == 0:
                await self.chip.pin_change(self.tx)
                continue
            last = self._t[-1] if self._t else -10 ** 18
            need = last + nbits * self.bit_ps - _now_ps()
            if need <= 0:
                return
            await _sleep_ps(need)

    async def send(self, can_id, data=b"", ext=False, rtr=False, dlc=None):
        """Transmit a frame. True if the chip ACKed, False if not, None if arbitration lost."""
        bits, arb = build_frame_bits(can_id, data, ext, rtr, dlc)
        flags = stuff_flags(bits)
        arb_last = max(i for i, (_, s, o) in enumerate(flags) if o == arb - 1)
        wire = wire_bits(bits)
        await self._wait_idle()
        t0, acked = _now_ps(), None
        self.lost_arbitration = False
        try:
            for k, (b, kind) in enumerate(wire):
                await _sleep_until(t0 + k * self.bit_ps)
                self._set(b)
                await _sleep_until(t0 + (k + self.sp) * self.bit_ps)
                bus = self._bus()
                if kind == "ack":
                    acked = bus == 0
                elif bus != b:
                    if b == 1 and k <= arb_last:
                        self.lost_arbitration = True
                        return None
                    raise AssertionError("CAN: bit error at wire bit %d (%s)" % (k, kind))
            await _sleep_until(t0 + len(wire) * self.bit_ps)
        finally:
            self._set(1)
        return acked
