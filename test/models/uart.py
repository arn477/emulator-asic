"""UART reference models (independent of the design).

UartRx  - passive receiver on a chip output pin; every edge is measured against
          the ideal bit grid anchored on the start edge.
UartTx  - drives a chip input pin, optional baud error (ppm) and edge jitter.
Pure helpers (uart_bits, decode_frame, Timeline) need no cocotb.
"""
import bisect
import random

try:
    import cocotb
    from cocotb.triggers import Timer, First, Event
    from cocotb.utils import get_sim_time
except Exception:  # pure self-test without cocotb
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


async def _sleep_until(t_ps):
    await _sleep_ps(t_ps - _now_ps())


async def _ev_wait(ev):
    await ev.wait()


async def _wait_event(ev, timeout_ps):
    """Wait for cocotb Event or timeout. True if event fired."""
    t = cocotb.start_soon(_ev_wait(ev))
    await First(t, Timer(max(1, int(timeout_ps)), "ps"))
    if t.done():
        return True
    t.cancel()
    return False


# ----------------------------------------------------------------- pure part
def norm_parity(p):
    if p in (None, "N", "n", "none", False):
        return None
    p = str(p).lower()
    if p in ("e", "even"):
        return "even"
    if p in ("o", "odd"):
        return "odd"
    if p in ("mark", "m"):
        return "mark"
    if p in ("space", "s"):
        return "space"
    raise ValueError("bad parity %r" % (p,))


def parity_bit(value, nbits, mode):
    ones = bin(value & ((1 << nbits) - 1)).count("1") & 1
    mode = norm_parity(mode)
    if mode == "even":
        return ones
    if mode == "odd":
        return ones ^ 1
    return 1 if mode == "mark" else 0


def uart_bits(value, databits=8, parity=None, stop=1):
    """Line levels of one frame: start, data LSB first, [parity], stop bits."""
    bits = [0] + [(value >> i) & 1 for i in range(databits)]
    if norm_parity(parity):
        bits.append(parity_bit(value, databits, parity))
    return bits + [1] * stop


class Timeline:
    """Edge list (time ps, new level)."""

    def __init__(self, init=1):
        self.t, self.v, self.init = [], [], init

    def add(self, t, v):
        self.t.append(t)
        self.v.append(v)

    def level_at(self, t):
        i = bisect.bisect_right(self.t, t)
        return self.v[i - 1] if i else self.init


def frame_timeline(bits, t0, bit_ps, init=1):
    tl = Timeline(init)
    cur = init
    for k, b in enumerate(bits):
        if b != cur:
            tl.add(int(round(t0 + k * bit_ps)), b)
            cur = b
    if cur != 1:
        tl.add(int(round(t0 + len(bits) * bit_ps)), 1)
    return tl


def decode_frame(tl, t0, bit_ps, databits=8, parity=None, stop=1):
    """Decode one frame whose start edge is at t0.
    Returns (value, errors, max_edge_error_ps)."""
    par = norm_parity(parity)
    n = 1 + databits + (1 if par else 0) + stop
    errors = []

    def samp(k):
        return tl.level_at(int(t0 + (k + 0.5) * bit_ps))

    if samp(0) != 0:
        errors.append("start bit not low at its centre")
    value = 0
    for i in range(databits):
        value |= samp(1 + i) << i
    k = 1 + databits
    if par:
        if samp(k) != parity_bit(value, databits, par):
            errors.append("parity error (0x%02X)" % value)
        k += 1
    for s in range(stop):
        if samp(k + s) != 1:
            errors.append("framing error: stop bit %d low" % (s + 1))
    max_err = 0.0
    lim = t0 + (n - 0.5) * bit_ps
    for t in tl.t[bisect.bisect_left(tl.t, t0):]:
        if t >= lim:
            break
        m = round((t - t0) / bit_ps)
        max_err = max(max_err, abs(t - (t0 + m * bit_ps)))
    return value, errors, max_err


# ------------------------------------------------------------- cocotb models
class UartRx:
    def __init__(self, chip, pin, baud, parity=None, stop=1, databits=8, tol_pct=4.0):
        self.chip, self.pin, self.baud = chip, pin, baud
        self.parity, self.stop, self.databits = norm_parity(parity), stop, databits
        self.tol_pct = tol_pct
        self.bit_ps = 1e12 / baud
        self.tl = Timeline(chip.pin(pin))
        self.data = []
        self.max_err_ns = 0.0
        self.max_err_pct = 0.0
        self._ptr = 0
        self._ev = Event()
        self._task = cocotb.start_soon(self._mon())

    async def _mon(self):
        while True:
            await self.chip.pin_change(self.pin)
            self.tl.add(_now_ps(), self.chip.pin(self.pin))
            self._ev.set()

    async def _next_start(self, deadline):
        while True:
            self._ev.clear()
            for i in range(self._ptr, len(self.tl.t)):
                if self.tl.v[i] == 0:
                    self._ptr = i
                    return self.tl.t[i]
            rem = deadline - _now_ps()
            assert rem > 0, "UART %s: timeout waiting for start bit" % self.pin
            await _wait_event(self._ev, rem)

    async def read(self, n=1, timeout_us=2000):
        out = []
        for _ in range(n):
            t0 = await self._next_start(_now_ps() + int(timeout_us * 1e6))
            nb = 1 + self.databits + (1 if self.parity else 0) + self.stop
            await _sleep_until(t0 + (nb - 0.25) * self.bit_ps)
            val, errs, err_ps = decode_frame(self.tl, t0, self.bit_ps, self.databits,
                                             self.parity, self.stop)
            assert not errs, "UART %s: %s" % (self.pin, "; ".join(errs))
            self.max_err_ns = max(self.max_err_ns, err_ps / 1000.0)
            self.max_err_pct = max(self.max_err_pct, 100.0 * err_ps / self.bit_ps)
            if self.tol_pct is not None:
                assert self.max_err_pct <= self.tol_pct, \
                    "UART %s: edge error %.1f ns = %.2f%% of bit (limit %.1f%%)" % (
                        self.pin, self.max_err_ns, self.max_err_pct, self.tol_pct)
            lim = int(t0 + (nb - 0.5) * self.bit_ps)
            self._ptr = bisect.bisect_right(self.tl.t, lim)
            out.append(val)
        self.data.extend(out)
        return out

    def report(self):
        return "UART %s @%d baud: max edge error %.1f ns (%.2f%% of bit), %d bytes" % (
            self.pin, self.baud, self.max_err_ns, self.max_err_pct, len(self.data))


class UartTx:
    def __init__(self, chip, pin, baud, ppm=0, jitter_ns=0, parity=None, stop=1,
                 databits=8, seed=1):
        self.chip, self.pin = chip, pin
        self.bit_ps = 1e12 / baud * (1 + ppm / 1e6)
        self.jitter_ps = jitter_ns * 1000.0
        self.parity, self.stop, self.databits = norm_parity(parity), stop, databits
        self.rng = random.Random(seed)
        chip.drive(pin, 1)

    async def _bits(self, bits):
        t0 = _now_ps()
        for k, b in enumerate(bits):
            j = 0.0
            if k and self.jitter_ps:
                j = self.rng.uniform(-1, 1) * min(self.jitter_ps, 0.45 * self.bit_ps)
            await _sleep_until(t0 + k * self.bit_ps + j)
            self.chip.drive(self.pin, b)
        await _sleep_until(t0 + len(bits) * self.bit_ps)

    async def send(self, data, gap_bits=0):
        if isinstance(data, int):
            data = [data]
        for b in data:
            await self._bits(uart_bits(b, self.databits, self.parity, self.stop))
            await _sleep_ps(gap_bits * self.bit_ps)

    async def send_bad_parity(self, value):
        bits = uart_bits(value, self.databits, self.parity, self.stop)
        bits[1 + self.databits] ^= 1
        await self._bits(bits)

    async def send_break(self, nbits=12):
        await self._bits([0] * nbits + [1])
