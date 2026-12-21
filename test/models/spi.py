"""SPI reference models: SpiTarget (device), SpiFlash (03/9F/6B), SpiController."""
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
def mode_bits(mode):
    """SPI mode 0-3 -> (cpol, cpha)."""
    assert mode in (0, 1, 2, 3), "bad SPI mode"
    return mode >> 1, mode & 1


def rev8(b):
    return int("{:08b}".format(b & 0xFF)[::-1], 2)


class FlashCore:
    """Byte-level SPI NOR model. step(rx_bytes_so_far) -> (next_byte, quad_out)."""

    def __init__(self, mem, jedec=(0xEF, 0x40, 0x16)):
        self.mem = bytes(mem)
        self.jedec = tuple(jedec)
        self.log = []

    def _addr(self, rx):
        return (rx[1] << 16 | rx[2] << 8 | rx[3]) % max(1, len(self.mem))

    def step(self, rx):
        n = len(rx)
        if n == 0:
            return 0xFF, False
        cmd = rx[0]
        if cmd == 0x9F:
            i = n - 1
            return (self.jedec[i] if i < len(self.jedec) else 0x00), False
        if cmd == 0x05:
            return 0x00, False
        if cmd == 0x03 and n >= 4:
            a = self._addr(rx)
            if n == 4:
                self.log.append((cmd, a))
            return self.mem[(a + n - 4) % len(self.mem)], False
        if cmd == 0x0B and n >= 5:
            a = self._addr(rx)
            return self.mem[(a + n - 5) % len(self.mem)], False
        if cmd == 0x6B and n >= 5:
            a = self._addr(rx)
            if n == 5:
                self.log.append((cmd, a))
            return self.mem[(a + n - 5) % len(self.mem)], True
        return 0xFF, False


# ---------------------------------------------------------------- engine
class SpiTarget:
    """Full-duplex SPI device. tx_data: list of bytes (same each transaction) or
    callable(txn_index, byte_index, rx_so_far)->byte; 0xFF fill after the end.
    Checks MOSI setup/hold to the sample edge, SCK idle level at CS fall,
    optionally max_hz. Records transactions, min SCK period and pulse widths."""

    def __init__(self, chip, sck, mosi, miso, cs, mode=0, tx_data=(), setup_ns=5,
                 hold_ns=5, tco_ns=0, max_hz=None, lsb_first=False, fill=0xFF):
        self._init(chip, sck, cs, [mosi], [miso], mode, setup_ns, hold_ns, tco_ns,
                   max_hz, lsb_first)
        self.tx_data, self.fill = tx_data, fill
        self._start()

    def _init(self, chip, sck, cs, din, dout, mode, setup_ns, hold_ns, tco_ns, max_hz,
              lsb_first):
        self.chip, self.sck, self.cs = chip, sck, cs
        self.cpol, self.cpha = mode_bits(mode)
        self.mode = mode
        self._din, self._dout = list(din), list(dout)
        self._all_out = list(dout)
        self.setup_ps, self.hold_ps, self.tco_ps = setup_ns * 1000, hold_ns * 1000, tco_ns * 1000
        self.max_hz, self.lsb_first = max_hz, lsb_first
        self.width, self._sampling = 1, True
        self.transactions, self.partial = [], []
        self.min_period_ns = self.min_high_ns = self.min_low_ns = None
        self.phases = []        # (index in the frame, width in ns) of every SCK phase between two edges
        self._edges = 0
        self.cs_hold_ns = []     # last SCK edge of a frame to CS_n high
        self._cs_low = False
        self._last_din_t = None
        self._last_sample_t = None
        self._edge_t = self._rise_t = self._fall_t = None
        self._ev = Event()
        self.errors = []

    def _start(self):
        for p in self._all_out:
            self.chip.drive(p, None)
        self._task = cocotb.start_soon(self._run())

    @property
    def rx_bytes(self):
        return [b for t in self.transactions for b in t]

    def respond(self, rx):
        td, n = self.tx_data, len(rx)
        if callable(td):
            return td(len(self.transactions), n, list(rx)) & 0xFF
        return td[n] if n < len(td) else self.fill

    def _txn_begin(self):
        pass

    def _txn_end(self):
        pass

    async def wait_transactions(self, count, timeout_us=2000):
        deadline = _now_ps() + int(timeout_us * 1e6)
        while len(self.transactions) < count:
            self._ev.clear()
            rem = deadline - _now_ps()
            assert rem > 0, "SPI target: timeout waiting for %d transaction(s)" % count
            await _wait_event(self._ev, rem)
        return self.transactions

    def _fail(self, msg):
        self.errors.append(msg)
        raise AssertionError("SPI(mode %d) %s: %s" % (self.mode, self.sck, msg))

    def _drv(self, pin, val):
        if self.tco_ps:
            cocotb.start_soon(self._drv_later(pin, val))
        else:
            self.chip.drive(pin, val)

    async def _drv_later(self, pin, val):
        await _sleep_ps(self.tco_ps)
        self.chip.drive(pin, val)

    async def _run(self):
        c = self.chip
        watch = list(dict.fromkeys(self._din + [self.cs, self.sck]))
        prev = {n: c.pin(n) for n in watch}
        while True:
            await c.pin_change(*watch)
            t = _now_ps()
            cur = {n: c.pin(n) for n in watch}
            ch = [n for n in watch if cur[n] != prev[n]]
            prev = cur
            if any(n in self._din for n in ch if n not in (self.cs, self.sck)):
                self._on_data(t)
            if self.cs in ch:
                self._on_cs(t, cur[self.cs])
            if self.sck in ch:
                self._on_sck(t, cur[self.sck])

    def _on_data(self, t):
        self._last_din_t = t
        if self._cs_low and self._sampling and self._last_sample_t is not None \
                and t - self._last_sample_t < self.hold_ps:
            self._fail("MOSI hold violation: changed %.1f ns after sample edge (min %.1f)"
                       % ((t - self._last_sample_t) / 1000, self.hold_ps / 1000))

    def _on_cs(self, t, lvl):
        if lvl == 0:
            if self.chip.pin(self.sck) != self.cpol:
                self._fail("SCK not at idle level (%d) when CS asserted" % self.cpol)
            self._cs_low = True
            self._txn, self._acc, self._chunks, self._out_chunks = [], 0, 0, 0
            self._edge_t = self._rise_t = self._fall_t = None
            self._edges = 0
            self._last_sample_t = None
            self._txn_begin()
            self._tx_byte = self.respond([])
            if self.cpha == 0:
                self._drive_chunk()
        else:
            if self._cs_low:
                if self._edge_t is not None:
                    self.cs_hold_ns.append((t - self._edge_t) / 1000.0)
                self.partial.append(self._chunks)
                self.transactions.append(self._txn)
                for p in self._all_out:
                    self.chip.drive(p, None)
                self._txn_end()
                self._ev.set()
            self._cs_low = False

    def _on_sck(self, t, lvl):
        if not self._cs_low:
            return
        if self._edge_t is not None:
            w = (t - self._edge_t) / 1000.0
            self.phases.append((self._edges, w))
            if lvl == 0:   # high phase just ended
                self.min_high_ns = w if self.min_high_ns is None else min(self.min_high_ns, w)
            else:
                self.min_low_ns = w if self.min_low_ns is None else min(self.min_low_ns, w)
        last = self._rise_t if lvl else self._fall_t
        if last is not None:
            per = (t - last) / 1000.0
            self.min_period_ns = per if self.min_period_ns is None else min(self.min_period_ns, per)
            if self.max_hz and per < 1e9 / self.max_hz * 0.999:
                self._fail("SCK period %.1f ns below limit %.1f ns" % (per, 1e9 / self.max_hz))
        if lvl:
            self._rise_t = t
        else:
            self._fall_t = t
        self._edge_t = t
        self._edges += 1
        leading = lvl != self.cpol
        if leading == (self.cpha == 0):
            self._sample(t)
        else:
            self._drive_chunk()

    def _sample(self, t):
        if self._sampling:
            if self._last_din_t is not None and t - self._last_din_t < self.setup_ps:
                self._fail("MOSI setup violation: %.1f ns before sample edge (min %.1f)"
                           % ((t - self._last_din_t) / 1000, self.setup_ps / 1000))
            chunk = sum(self.chip.pin(p) << i for i, p in enumerate(self._din[:self.width]))
        else:
            chunk = 0
        self._last_sample_t = t
        self._acc = (self._acc << self.width) | chunk
        self._chunks += 1
        if self._chunks == 8 // self.width:
            b = rev8(self._acc) if self.lsb_first else self._acc
            self._txn.append(b & 0xFF)
            self._acc, self._chunks = 0, 0
            self._tx_byte = self.respond(self._txn)

    def _drive_chunk(self):
        w = self.width
        cpb = 8 // w
        k = self._out_chunks
        b = rev8(self._tx_byte) if self.lsb_first else self._tx_byte
        chunk = (b >> (8 - w * (k + 1))) & ((1 << w) - 1)
        for i in range(w):
            self._drv(self._dout[i], (chunk >> i) & 1)
        self._out_chunks = (k + 1) % cpb


class SpiFlash(SpiTarget):
    """SPI NOR: 0x9F JEDEC id, 0x03 read, 0x0B fast read, 0x05 status, 0x6B quad read
    (3 address bytes, 8 dummy clocks, data on io0..io3, high nibble first)."""

    def __init__(self, chip, sck, cs, io0, io1, io2=None, io3=None, mem=b"\xff" * 256,
                 mode=0, jedec=(0xEF, 0x40, 0x16), **kw):
        self.core = FlashCore(mem, jedec)
        self._io = [io0, io1, io2, io3]
        self._init(chip, sck, cs, [io0], [io1], mode, kw.get("setup_ns", 5),
                   kw.get("hold_ns", 5), kw.get("tco_ns", 0), kw.get("max_hz"), False)
        self._all_out = [p for p in self._io if p]
        self._start()

    def respond(self, rx):
        b, quad = self.core.step(rx)
        if quad and self.width != 4:
            assert self._io[2] and self._io[3], "SpiFlash: quad read needs io2/io3"
            self.width, self._sampling = 4, False
            self._dout, self._din = list(self._io), list(self._io)
        return b

    def _txn_begin(self):
        self._reset_lanes()

    def _txn_end(self):
        self._reset_lanes()

    def _reset_lanes(self):
        self.width, self._sampling = 1, True
        self._dout, self._din = [self._io[1]], [self._io[0]]


class SpiController:
    """Master for testing the chip as an SPI target."""

    def __init__(self, chip, sck, mosi, miso, cs, mode=0, hz=1_000_000, lsb_first=False,
                 cs_setup_ns=None, cs_gap_ns=None):
        self.chip, self.sck, self.mosi, self.miso, self.cs = chip, sck, mosi, miso, cs
        self.cpol, self.cpha = mode_bits(mode)
        self.half = 0.5e12 / hz
        self.lsb_first = lsb_first
        self.cs_setup_ps = (cs_setup_ns * 1000) if cs_setup_ns is not None else self.half
        self.cs_gap_ps = (cs_gap_ns * 1000) if cs_gap_ns is not None else 2 * self.half
        chip.drive(sck, self.cpol)
        chip.drive(cs, 1)
        chip.drive(mosi, 0)

    async def begin(self):
        self.chip.drive(self.cs, 0)
        await _sleep_ps(self.cs_setup_ps)

    async def end(self):
        await _sleep_ps(self.half)
        self.chip.drive(self.cs, 1)
        self.chip.drive(self.mosi, 0)
        await _sleep_ps(self.cs_gap_ps)

    async def shift(self, data):
        c, lead, trail = self.chip, 1 - self.cpol, self.cpol
        out = []
        for byte in data:
            tx = rev8(byte) if self.lsb_first else byte
            rx = 0
            for i in range(7, -1, -1):
                bit = (tx >> i) & 1
                if self.cpha == 0:
                    c.drive(self.mosi, bit)
                    await _sleep_ps(self.half)
                    c.drive(self.sck, lead)
                    rx = (rx << 1) | c.pin(self.miso)
                    await _sleep_ps(self.half)
                    c.drive(self.sck, trail)
                else:
                    c.drive(self.sck, lead)
                    c.drive(self.mosi, bit)
                    await _sleep_ps(self.half)
                    rx = (rx << 1) | c.pin(self.miso)
                    c.drive(self.sck, trail)
                    await _sleep_ps(self.half)
            out.append((rev8(rx) if self.lsb_first else rx) & 0xFF)
        return out

    async def xfer(self, data, keep_cs=False):
        if isinstance(data, int):
            data = [data]
        await self.begin()
        out = await self.shift(data)
        if not keep_cs:
            await self.end()
        return out
