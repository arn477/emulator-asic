"""I2C reference models: I2cChecker (timing/legality), I2cEeprom (24C02-like target),
I2cController. Open drain: chip.drive(pin, 0) or chip.drive(pin, None)."""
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


async def _wait_change(chip, names, timeout_ps):
    t = cocotb.start_soon(chip.pin_change(*names))
    await First(t, Timer(max(1, int(timeout_ps)), "ps"))
    if t.done():
        return True
    t.cancel()
    return False


# ns, UM10204 minimums
I2C_TIMING = {
    "standard": dict(fscl=100e3, thd_sta=4000, tlow=4700, thigh=4000, tsu_sta=4700,
                     thd_dat=0, tsu_dat=250, tsu_sto=4000, tbuf=4700),
    "fast": dict(fscl=400e3, thd_sta=600, tlow=1300, thigh=600, tsu_sta=600,
                 thd_dat=0, tsu_dat=100, tsu_sto=600, tbuf=1300),
}


class I2cChecker:
    """Pure bus checker. update(t_ps, scl, sda) with the resolved wire levels after
    each change; returns events: ('start', repeated) ('stop',) ('bit', b) ('fall',).
    Raises AssertionError on timing or legality violations. mode None: no timing."""

    def __init__(self, mode="standard", strict=True, limits=None, name="i2c"):
        self.tm = dict(I2C_TIMING[mode]) if mode else None
        if self.tm and limits:
            self.tm.update(limits)
        self.strict, self.name = strict, name
        self.scl = self.sda = 1
        self.busy = False
        self.bits = 0
        self.t_rise = self.t_fall = self.t_start = self.t_stop = None
        self.t_prev_rise = None
        self.sda_chg_low = None
        self.stats = {}

    def _chk(self, what, t, t_ref, minimum):
        if self.tm is None or t_ref is None:
            return
        d = (t - t_ref) / 1000.0
        s = self.stats.get(what)
        self.stats[what] = d if s is None else min(s, d)
        if d + 1e-9 < minimum:
            raise AssertionError("%s: %s = %.0f ns, minimum %d ns (t=%.3f us)" % (
                self.name, what, d, minimum, t / 1e6))

    def update(self, t, scl, sda):
        ev = []
        if scl == self.scl and sda == self.sda:
            return ev
        rising = scl == 1 and self.scl == 0
        if rising:
            if sda != self.sda:
                self._sda(t, sda, ev)
            self._scl(t, scl, ev)
        else:
            if scl != self.scl:
                self._scl(t, scl, ev)
            if sda != self.sda:
                self._sda(t, sda, ev)
        return ev

    def _legal(self, what):
        if self.strict and self.busy and self.bits > 1:
            raise AssertionError("%s: %s in the middle of a byte (after %d clocks)" % (
                self.name, what, self.bits))

    def _sda(self, t, new, ev):
        self.sda = new
        if self.scl:
            if new == 0:
                self._legal("START")
                if self.busy:
                    self._chk("tSU;STA", t, self.t_rise, self.tm["tsu_sta"] if self.tm else 0)
                else:
                    self._chk("tBUF", t, self.t_stop, self.tm["tbuf"] if self.tm else 0)
                ev.append(("start", self.busy))
                self.busy, self.t_start, self.bits = True, t, 0
                self.sda_chg_low = None
                self.t_fall = None
            elif self.busy:
                self._legal("STOP")
                self._chk("tSU;STO", t, self.t_rise, self.tm["tsu_sto"] if self.tm else 0)
                ev.append(("stop",))
                self.busy, self.t_stop = False, t
        elif self.busy:
            self._chk("tHD;DAT", t, self.t_fall, self.tm["thd_dat"] if self.tm else 0)
            self.sda_chg_low = t

    def _scl(self, t, new, ev):
        self.scl = new
        if new:
            if self.busy:
                self._chk("tLOW", t, self.t_fall, self.tm["tlow"] if self.tm else 0)
                if self.sda_chg_low is not None:
                    self._chk("tSU;DAT", t, self.sda_chg_low, self.tm["tsu_dat"] if self.tm else 0)
                if self.tm and self.t_prev_rise is not None:
                    self._chk("SCL period", t, self.t_prev_rise, 1e9 / self.tm["fscl"])
                self.bits += 1
                ev.append(("bit", self.sda))
            self.t_rise = t
            self.t_prev_rise = t if self.busy else None
        else:
            if self.busy:
                self._chk("tHIGH", t, self.t_rise, self.tm["thigh"] if self.tm else 0)
                if self.t_start is not None:
                    self._chk("tHD;STA", t, self.t_start, self.tm["thd_sta"] if self.tm else 0)
                    self.t_start = None
                if self.bits >= 9:
                    self.bits = 0
                ev.append(("fall",))
            self.t_fall = t
            self.sda_chg_low = None


class EepromCore:
    """Pure 24C02-like target. start()/stop()/rise(bit)/fall()->0|None(release)."""

    def __init__(self, addr=0x50, size=256, page=8, mem=None):
        self.addr, self.size, self.page = addr, size, page
        self.mem = bytearray(mem if mem is not None else b"\xff" * size)
        self.phase, self.cnt, self.sh, self.ptr = "idle", 0, 0, 0
        self.stage, self.ack_next, self.cur, self.cont = "addr", False, 0, False
        self.busy, self.wrote, self.log = False, False, []

    def start(self):
        self.phase, self.stage, self.cnt, self.sh = "rx", "addr", 0, 0
        self.ack_next = False

    def stop(self):
        if self.phase != "idle":
            self.log.append(("stop",))
        self.phase, self.cnt = "idle", 0

    def rise(self, b):
        if self.phase == "idle":
            return
        if self.cnt < 8:
            self.sh = ((self.sh << 1) | b) & 0xFF
            self.cnt += 1
            if self.cnt == 8 and self.phase == "rx":
                self._byte(self.sh)
        else:  # 9th clock
            if self.phase == "tx":
                self.cont = (b == 0)
                if self.cont:
                    self._load()
                else:
                    self.phase = "idle"
            self.cnt = 0
            self.sh = 0

    def _load(self):
        self.cur = self.mem[self.ptr]
        self.ptr = (self.ptr + 1) % self.size

    def _byte(self, v):
        if self.stage == "addr":
            self.ack_next = (v >> 1) == self.addr and not self.busy
            if not self.ack_next:
                self.phase = "idle_ack"
                return
            if v & 1:
                self.phase = "tx_pending"
                self._load()
                self.log.append(("read", self.ptr - 1 if self.ptr else self.size - 1))
            else:
                self.stage = "word"
        elif self.stage == "word":
            self.ptr, self.ack_next, self.stage = v % self.size, True, "data"
        else:
            p = self.page
            self.mem[self.ptr] = v
            self.log.append(("write", self.ptr, v))
            self.ptr = (self.ptr & ~(p - 1)) | ((self.ptr + 1) & (p - 1))
            self.ack_next, self.wrote = True, True

    def fall(self):
        ph = self.phase
        if ph in ("rx", "idle_ack", "tx_pending") and self.cnt == 8:
            ack = 0 if self.ack_next else None
            if ph == "idle_ack":
                self.phase = "idle"
            return ack
        if ph == "tx_pending" and self.cnt == 0:
            self.phase = "tx"
            ph = "tx"
        if ph == "tx":
            if self.cnt < 8:
                return 0 if not (self.cur >> (7 - self.cnt)) & 1 else None
            return None
        return None


class _Bus:
    """Background watcher feeding an I2cChecker and optional event callback."""

    def __init__(self, chip, scl, sda, checker, on_event=None):
        self.chip, self.scl, self.sda, self.checker, self.on_event = chip, scl, sda, checker, on_event
        self.task = cocotb.start_soon(self._run())

    async def _run(self):
        c = self.chip
        while True:
            await c.pin_change(self.scl, self.sda)
            # A change made by on_event itself (the model driving SDA in reaction to an SCL edge) happens
            # before pin_change is called again and would be missed; so look again until the checker agrees.
            while True:
                t = _now_ps()
                s, d = c.pin(self.scl), c.pin(self.sda)
                if s == self.checker.scl and d == self.checker.sda:
                    break
                for e in self.checker.update(t, s, d):
                    if self.on_event:
                        self.on_event(e)


class I2cEeprom:
    """24C02-like target. mode: 'standard'|'fast'|None (timing checks on the wire).
    stretch_ns: hold SCL low after every byte. tvd_ns: SDA output delay after SCL fall.
    write_cycle_ns: NACK own address that long after a write."""

    def __init__(self, chip, scl, sda, addr=0x50, size=256, page=8, mem=None,
                 mode="standard", strict=True, stretch_ns=0, tvd_ns=0, write_cycle_ns=0):
        self.chip, self.scl, self.sda = chip, scl, sda
        self.core = EepromCore(addr, size, page, mem)
        self.stretch_ps, self.tvd_ps, self.wc_ps = stretch_ns * 1000, tvd_ns * 1000, write_cycle_ns * 1000
        self.checker = I2cChecker(mode, strict, name="i2c-eeprom")
        chip.drive(scl, None)
        chip.drive(sda, None)
        self._bus = _Bus(chip, scl, sda, self.checker, self._event)

    @property
    def mem(self):
        return self.core.mem

    def _event(self, e):
        c = self.core
        if e[0] == "start":
            c.start()
        elif e[0] == "stop":
            c.stop()
            if c.wrote:
                c.wrote = False
                if self.wc_ps:
                    c.busy = True
                    cocotb.start_soon(self._busy())
        elif e[0] == "bit":
            c.rise(e[1])
        elif e[0] == "fall":
            was9 = c.cnt == 0 and c.phase != "idle"
            d = c.fall()
            if self.tvd_ps:
                cocotb.start_soon(self._drv_later(d))
            else:
                self.chip.drive(self.sda, d)
            if self.stretch_ps and was9:
                cocotb.start_soon(self._stretch())

    async def _drv_later(self, d):
        await _sleep_ps(self.tvd_ps)
        self.chip.drive(self.sda, d)

    async def _stretch(self):
        self.chip.drive(self.scl, 0)
        await _sleep_ps(self.stretch_ps)
        self.chip.drive(self.scl, None)

    async def _busy(self):
        await _sleep_ps(self.wc_ps)
        self.core.busy = False


class I2cController:
    """Master with spec-compliant timing; also checks the chip when it is the target."""

    def __init__(self, chip, scl, sda, mode="standard", hz=None, stretch_timeout_us=3000,
                 check=True):
        self.chip, self.scl, self.sda, self.mode = chip, scl, sda, mode
        tm = I2C_TIMING[mode]
        self.tm = tm
        hz = hz or tm["fscl"]
        per = 1e9 / hz
        slack = per - (tm["tlow"] + tm["thigh"]) - 100
        assert slack >= 0, "I2C %s mode: %g Hz too fast" % (mode, hz)
        self.low = (tm["tlow"] + 50 + slack / 2) * 1000
        self.high = (tm["thigh"] + 50 + slack / 2) * 1000
        self.stretch_to = stretch_timeout_us * 1e6
        self.t_stop = None
        chip.drive(scl, None)
        chip.drive(sda, None)
        self.checker = I2cChecker(mode, True, name="i2c-controller") if check else None
        if check:
            self._bus = _Bus(chip, scl, sda, self.checker)

    def _ns(self, key):
        return (self.tm[key] + 60) * 1000

    async def _scl_release(self):
        c = self.chip
        c.drive(self.scl, None)
        end = _now_ps() + self.stretch_to
        while c.pin(self.scl) == 0:
            rem = end - _now_ps()
            assert rem > 0, "I2C: SCL held low too long (clock stretch timeout)"
            await _wait_change(c, [self.scl], rem)

    async def start(self):
        c = self.chip
        if c.pin(self.scl) == 0 or self.t_stop is None and c.pin(self.sda) == 0:
            # repeated start from SCL low
            c.drive(self.sda, None)
            await _sleep_ps(self.low)
            await self._scl_release()
            await _sleep_ps(self._ns("tsu_sta"))
        else:
            if self.t_stop is not None:
                await _sleep_ps(max(0, self.t_stop + self._ns("tbuf") - _now_ps()))
        c.drive(self.sda, 0)
        await _sleep_ps(self._ns("thd_sta"))
        c.drive(self.scl, 0)

    async def stop(self):
        c = self.chip
        c.drive(self.sda, 0)
        await _sleep_ps(self.low)
        await self._scl_release()
        await _sleep_ps(self._ns("tsu_sto"))
        c.drive(self.sda, None)
        self.t_stop = _now_ps()
        await _sleep_ps(self._ns("tbuf"))

    async def _bit(self, b):
        """Clock one bit (b=1 releases SDA). Returns SDA sampled before SCL falls."""
        c = self.chip
        c.drive(self.sda, 0 if b == 0 else None)
        await _sleep_ps(self.low)
        await self._scl_release()
        await _sleep_ps(self.high)
        v = c.pin(self.sda)
        c.drive(self.scl, 0)
        return v

    async def write_byte(self, v):
        for i in range(7, -1, -1):
            await self._bit((v >> i) & 1)
        return (await self._bit(1)) == 0

    async def read_byte(self, ack=True):
        v = 0
        for _ in range(8):
            v = (v << 1) | await self._bit(1)
        await self._bit(0 if ack else 1)
        self.chip.drive(self.sda, None)
        return v

    async def write(self, addr7, data, stop=True):
        """START addr+W data...; returns list of ACKs (address first)."""
        acks = []
        await self.start()
        acks.append(await self.write_byte(addr7 << 1))
        if acks[0]:
            for d in data:
                acks.append(await self.write_byte(d))
        if stop:
            await self.stop()
        return acks

    async def read(self, addr7, n, stop=True):
        """START addr+R n bytes (last NACKed). Returns list or None if address NACKed."""
        await self.start()
        if not await self.write_byte((addr7 << 1) | 1):
            await self.stop()
            return None
        out = [await self.read_byte(ack=(i < n - 1)) for i in range(n)]
        if stop:
            await self.stop()
        return out

    async def write_read(self, addr7, data, n):
        acks = await self.write(addr7, data, stop=False)
        r = await self.read(addr7, n)
        return acks, r
