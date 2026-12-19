"""Reference models: JtagTap, SwdTarget, Ps2Device, OneWireDevice, Ws2812Strip.
Pure cores (JtagCore, SwdCore, OneWireCore, crc8_maxim, ps2_frame, ws2812_decode) need no cocotb."""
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


async def _wait_change(chip, names, timeout_ps):
    t = cocotb.start_soon(chip.pin_change(*names))
    await First(t, Timer(max(1, int(timeout_ps)), "ps"))
    if t.done():
        return True
    t.cancel()
    return False


async def _wait_level(chip, name, level, timeout_ps, what=""):
    end = _now_ps() + int(timeout_ps)
    while chip.pin(name) != level:
        rem = end - _now_ps()
        assert rem > 0, "timeout waiting for %s to be %d %s" % (name, level, what)
        await _wait_change(chip, [name], rem)


class _Watcher:
    def __init__(self, chip, names):
        self.chip, self.names = chip, list(dict.fromkeys(names))
        self.prev = {n: chip.pin(n) for n in self.names}

    async def next(self):
        await self.chip.pin_change(*self.names)
        t = _now_ps()
        cur = {n: self.chip.pin(n) for n in self.names}
        ch = {n: (self.prev[n], cur[n]) for n in self.names if cur[n] != self.prev[n]}
        self.prev = cur
        return t, ch


def _bits_lsb(value, n):
    return [(value >> i) & 1 for i in range(n)]


def _val_lsb(bits):
    return sum(b << i for i, b in enumerate(bits))


# =================================================================== JTAG
TAP_NEXT = {
    "TLR": ("RTI", "TLR"), "RTI": ("RTI", "SELDR"),
    "SELDR": ("CAPDR", "SELIR"), "CAPDR": ("SHDR", "EX1DR"), "SHDR": ("SHDR", "EX1DR"),
    "EX1DR": ("PADR", "UPDR"), "PADR": ("PADR", "EX2DR"), "EX2DR": ("SHDR", "UPDR"),
    "UPDR": ("RTI", "SELDR"),
    "SELIR": ("CAPIR", "TLR"), "CAPIR": ("SHIR", "EX1IR"), "SHIR": ("SHIR", "EX1IR"),
    "EX1IR": ("PAIR", "UPIR"), "PAIR": ("PAIR", "EX2IR"), "EX2IR": ("SHIR", "UPIR"),
    "UPIR": ("RTI", "SELDR"),
}


class JtagCore:
    """IEEE 1149.1 TAP. rise(tms, tdi) on TCK rising; tdo() is the value to present
    after the falling edge (None = high-Z). regs: {ir_code: (length, capture_int, update_cb)}."""

    def __init__(self, idcode=0x1BA00477, ir_len=4, regs=None):
        assert idcode & 1, "IDCODE bit 0 must be 1"
        self.idcode, self.ir_len = idcode, ir_len
        self.IDCODE, self.BYPASS = 1, (1 << ir_len) - 1
        self.regs = regs or {}
        self.state, self.ir = "TLR", self.IDCODE
        self.ir_sh = self.dr_sh = 0
        self.dr_len = 32
        self.dr_updates, self.ir_updates, self.visited = [], [], ["TLR"]

    def reset(self):
        self.state, self.ir = "TLR", self.IDCODE

    def _dr_info(self):
        if self.ir in self.regs:
            ln, cap, _ = self.regs[self.ir]
            return ln, (cap() if callable(cap) else cap)
        if self.ir == self.IDCODE:
            return 32, self.idcode
        return 1, 0  # BYPASS and undefined codes

    def rise(self, tms, tdi):
        st = self.state
        if st == "SHDR":
            self.dr_sh = (self.dr_sh >> 1) | (tdi << (self.dr_len - 1))
        elif st == "SHIR":
            self.ir_sh = (self.ir_sh >> 1) | (tdi << (self.ir_len - 1))
        nxt = TAP_NEXT[st][1 if tms else 0]
        if nxt == "TLR":
            self.ir = self.IDCODE
        elif nxt == "CAPDR":
            self.dr_len, self.dr_sh = self._dr_info()
        elif nxt == "CAPIR":
            self.ir_sh = 0b01
        elif nxt == "UPIR":
            self.ir = self.ir_sh
            self.ir_updates.append(self.ir)
        elif nxt == "UPDR":
            self.dr_updates.append((self.ir, self.dr_sh, self.dr_len))
            if self.ir in self.regs and self.regs[self.ir][2]:
                self.regs[self.ir][2](self.dr_sh)
        self.state = nxt
        self.visited.append(nxt)

    def tdo(self):
        if self.state == "SHDR":
            return self.dr_sh & 1
        if self.state == "SHIR":
            return self.ir_sh & 1
        return None


class JtagTap:
    def __init__(self, chip, tck, tms, tdi, tdo, idcode=0x1BA00477, ir_len=4, regs=None,
                 trst=None, setup_ns=3, hold_ns=3):
        self.chip, self.tck, self.tms, self.tdi, self.tdo, self.trst = chip, tck, tms, tdi, tdo, trst
        self.core = JtagCore(idcode, ir_len, regs)
        self.setup_ps, self.hold_ps = setup_ns * 1000, hold_ns * 1000
        self.min_period_ns = None
        chip.drive(tdo, None)
        self._task = cocotb.start_soon(self._run())

    @property
    def state(self):
        return self.core.state

    async def _run(self):
        c = self.chip
        w = _Watcher(c, [self.tck, self.tms, self.tdi] + ([self.trst] if self.trst else []))
        last_in = last_rise = None
        while True:
            t, ch = await w.next()
            for n in (self.tms, self.tdi):
                if n in ch:
                    if last_rise is not None and t - last_rise < self.hold_ps:
                        raise AssertionError("JTAG %s hold violation %.1f ns (min %.1f)" % (
                            n, (t - last_rise) / 1000, self.hold_ps / 1000))
                    last_in = t
            if self.trst and self.trst in ch and ch[self.trst][1] == 0:
                self.core.reset()
            if self.tck in ch:
                if ch[self.tck][1] == 1:
                    if last_in is not None and t - last_in < self.setup_ps:
                        raise AssertionError("JTAG TMS/TDI setup violation %.1f ns (min %.1f)" % (
                            (t - last_in) / 1000, self.setup_ps / 1000))
                    if last_rise is not None:
                        p = (t - last_rise) / 1000.0
                        self.min_period_ns = p if self.min_period_ns is None else min(self.min_period_ns, p)
                    last_rise = t
                    self.core.rise(c.pin(self.tms), c.pin(self.tdi))
                else:
                    c.drive(self.tdo, self.core.tdo())


# =================================================================== SWD
ACK_OK, ACK_WAIT, ACK_FAULT = 0b001, 0b010, 0b100
SWD_JTAG_TO_SWD = 0xE79E  # sent LSB first


class SwdError(AssertionError):
    pass


def swd_request(apndp, rnw, addr):
    """8 request bits (host order): start, APnDP, RnW, A2, A3, parity, stop, park."""
    a2, a3 = (addr >> 2) & 1, (addr >> 3) & 1
    return [1, apndp, rnw, a2, a3, apndp ^ rnw ^ a2 ^ a3, 0, 1]


def _par(v):
    return bin(v & 0xFFFFFFFF).count("1") & 1


class SwdCore:
    """Bit-level SWD target. rise(bit): bit sampled on SWCLK rising. After the call `out`
    is what the target drives during the next slot (0/1) or None (released)."""
    HOST = ("jtag", "await_reset", "post_reset", "idle", "req", "wdata")

    def __init__(self, dpidr=0x2BA01477, start_in_swd=False):
        self.dpidr = dpidr
        self.state = "await_reset" if start_in_swd else "jtag"
        self.ones, self.win, self.seen_reset, self.out = 0, 0, False, None
        self.ctrlstat = self.select = self.rdbuff = self.posted = self.last = 0
        self.ap_regs, self.log, self.ack_queue = {}, [], []
        self.req, self.idx = [], 0

    def _ap_key(self, addr):
        return (self.select >> 24, ((self.select >> 4) & 0xF) << 4 | addr)

    def _read(self, apndp, addr):
        if apndp:
            v, self.posted = self.posted, self.ap_regs.get(self._ap_key(addr), 0)
            self.rdbuff = self.posted
        elif addr == 0:
            v = self.dpidr
        elif addr == 4:
            v = self.ctrlstat
            v |= ((v >> 28) & 1) << 29 | ((v >> 30) & 1) << 31
        elif addr == 8:
            v = self.last
        else:
            v = self.rdbuff
        self.last = v
        self.log.append((apndp, 1, addr, v))
        return v

    def _write(self, apndp, addr, v):
        if apndp:
            self.ap_regs[self._ap_key(addr)] = v
        elif addr == 4:
            self.ctrlstat = v
        elif addr == 8:
            self.select = v
        self.log.append((apndp, 0, addr, v))

    def rise(self, bit):
        st = self.state
        if st in self.HOST:
            self.ones = self.ones + 1 if bit else 0
        self.out = None
        if st == "jtag":
            self.win = ((self.win >> 1) | (bit << 15)) & 0xFFFF
            if self.ones >= 50:
                self.seen_reset = True
            if self.seen_reset and self.win == SWD_JTAG_TO_SWD:
                self.state, self.ones = "await_reset", 0
        elif st == "await_reset":
            if self.ones >= 50:
                self.state = "post_reset"
        elif st == "post_reset":
            if bit == 0:
                self.state = "idle"
        elif st == "idle":
            if bit:
                self.state, self.req = "req", []
        elif st == "req":
            self.req.append(bit)
            if len(self.req) == 7:
                self._req_done()
        elif st == "turn1":
            code = self.ack_queue.pop(0) if self.ack_queue else ACK_OK
            self.ackcode, self.idx = code, 0
            self.ackbits = _bits_lsb(code, 3)
            self.out, self.state = self.ackbits[0], "ack"
        elif st == "ack":
            self.idx += 1
            if self.idx < 3:
                self.out = self.ackbits[self.idx]
            elif self.ackcode != ACK_OK:
                self.state = "idle"
            elif self.cur[1]:
                v = self._read(self.cur[0], self.cur[2])
                self.dbits = _bits_lsb(v, 32) + [_par(v)]
                self.idx, self.out, self.state = 0, self.dbits[0], "rdata"
            else:
                self.state = "wturn"
        elif st == "rdata":
            self.idx += 1
            if self.idx < 33:
                self.out = self.dbits[self.idx]
            else:
                self.state = "rturn"
        elif st == "rturn":
            self.state, self.ones = "idle", 0
        elif st == "wturn":
            self.state, self.wbits = "wdata", []
        elif st == "wdata":
            self.wbits.append(bit)
            if len(self.wbits) == 33:
                v = _val_lsb(self.wbits[:32])
                if self.wbits[32] != _par(v):
                    raise SwdError("write data parity error (data 0x%08X)" % v)
                self._write(self.cur[0], self.cur[2], v)
                self.state, self.ones = "idle", 0

    def _req_done(self):
        apndp, rnw, a2, a3, par, stop, park = self.req
        if stop == 1 and all(self.req):
            self.state = "await_reset"  # start of a line reset
            return
        if par != apndp ^ rnw ^ a2 ^ a3:
            raise SwdError("request parity error")
        if stop != 0 or park != 1:
            raise SwdError("bad stop/park bits in request")
        self.cur = (apndp, rnw, (a2 << 2) | (a3 << 3))
        self.state, self.ones = "turn1", 0


class SwdTarget:
    """SWD target on swclk/swdio. Samples SWDIO on SWCLK rising; drives its bits right
    after the rising edge (drive_on='rise', per ADIv5) or after falling ('fall')."""

    def __init__(self, chip, swclk, swdio, dpidr=0x2BA01477, start_in_swd=False,
                 drive_on="rise", setup_ns=3, hold_ns=3):
        self.chip, self.swclk, self.swdio = chip, swclk, swdio
        self.core = SwdCore(dpidr, start_in_swd)
        self.drive_on = drive_on
        self.setup_ps, self.hold_ps = setup_ns * 1000, hold_ns * 1000
        self.min_period_ns = None
        chip.drive(swdio, None)
        self._task = cocotb.start_soon(self._run())

    async def _run(self):
        c = self.chip
        w = _Watcher(c, [self.swclk, self.swdio])
        last_io = last_rise = own_t = pending = None
        while True:
            t, ch = await w.next()
            host = self.core.state in SwdCore.HOST
            if self.swdio in ch and t != own_t:
                if host and last_rise is not None and t - last_rise < self.hold_ps:
                    raise AssertionError("SWDIO hold violation %.1f ns" % ((t - last_rise) / 1000))
                last_io = t
            if self.swclk in ch:
                if ch[self.swclk][1] == 1:
                    if host and last_io is not None and t - last_io < self.setup_ps:
                        raise AssertionError("SWDIO setup violation %.1f ns (min %.1f)" % (
                            (t - last_io) / 1000, self.setup_ps / 1000))
                    if last_rise is not None:
                        p = (t - last_rise) / 1000.0
                        self.min_period_ns = p if self.min_period_ns is None else min(self.min_period_ns, p)
                    last_rise = t
                    self.core.rise(c.pin(self.swdio))
                    if self.drive_on == "rise":
                        c.drive(self.swdio, self.core.out)
                        own_t = t
                    else:
                        pending = self.core.out
                elif self.drive_on == "fall":
                    c.drive(self.swdio, pending)
                    own_t = t


# =================================================================== PS/2
def ps2_frame(byte):
    """start, 8 data LSB first, odd parity, stop."""
    ones = bin(byte & 0xFF).count("1")
    return [0] + _bits_lsb(byte, 8) + [0 if ones & 1 else 1, 1]


def ps2_decode(bits):
    assert len(bits) == 11 and bits[0] == 0 and bits[10] == 1, "bad PS/2 framing"
    v = _val_lsb(bits[1:9])
    assert bits[9] == (0 if bin(v).count("1") & 1 else 1), "PS/2 parity error"
    return v


class Ps2Device:
    """Keyboard. send(): device->host frames at freq_hz. receive_command(): host->device
    (clock inhibit >=100 us, data low, release; device clocks 11 pulses incl. ACK)."""

    def __init__(self, chip, clk, data, freq_hz=12000, gap_us=300):
        self.chip, self.clk, self.data = chip, clk, data
        self.p = 1e12 / freq_hz
        self.gap_ps = gap_us * 1e6
        self.commands = []
        chip.drive(clk, None)
        chip.drive(data, None)

    async def _wait_idle(self):
        c = self.chip
        while True:
            await _wait_level(c, self.clk, 1, 1e12)
            await _wait_level(c, self.data, 1, 1e12)
            await _sleep_ps(50e6)
            if c.pin(self.clk) == 1 and c.pin(self.data) == 1:
                return

    async def _try_send(self, byte):
        c, q = self.chip, self.p / 4
        for b in ps2_frame(byte):
            c.drive(self.data, 0 if b == 0 else None)
            await _sleep_ps(q)
            c.drive(self.clk, 0)
            await _sleep_ps(2 * q)
            c.drive(self.clk, None)
            await _sleep_ps(1000)
            if c.pin(self.clk) == 0:   # host inhibit
                c.drive(self.data, None)
                return False
            await _sleep_ps(q - 1000)
        c.drive(self.data, None)
        return True

    async def send(self, *data):
        for b in data:
            while True:
                await self._wait_idle()
                if await self._try_send(b):
                    break
            await _sleep_ps(self.gap_ps)

    async def receive_command(self, timeout_us=1_000_000):
        c, P = self.chip, self.p
        await _wait_level(c, self.clk, 0, timeout_us * 1e6, "(host clock inhibit)")
        t_c = _now_ps()
        await _wait_level(c, self.data, 0, 5e9, "(request to send)")
        assert c.pin(self.clk) == 0, "PS/2: host released CLK before pulling DATA low"
        assert (_now_ps() - t_c) >= 100e6, "PS/2: CLK inhibit %.1f us < 100 us" % ((_now_ps() - t_c) / 1e6)
        await _wait_level(c, self.clk, 1, 5e9, "(host release)")
        assert c.pin(self.data) == 0, "PS/2: start bit (DATA) not low at release"
        await _sleep_ps(P / 4)
        bits = []
        for i in range(11):
            c.drive(self.clk, 0)
            if i == 10:
                c.drive(self.data, 0)
            await _sleep_ps(P / 2)
            if i < 10:
                bits.append(c.pin(self.data))
            c.drive(self.clk, None)
            await _sleep_ps(P / 2)
            if i < 9:
                assert c.pin(self.data) == bits[-1], "PS/2: host changed DATA while CLK high"
        c.drive(self.data, None)
        v = _val_lsb(bits[:8])
        assert bits[8] == (0 if bin(v).count("1") & 1 else 1), "PS/2: host parity error"
        assert bits[9] == 1, "PS/2: host stop bit not 1"
        self.commands.append(v)
        return v

    async def handle_command(self):
        """Receive one command and answer like a keyboard. Returns the command."""
        cmd = await self.receive_command()
        if cmd == 0xFF:
            await self.send(0xFA, 0xAA)
        elif cmd == 0xF2:
            await self.send(0xFA, 0xAB, 0x83)
        elif cmd in (0xED, 0xF3):
            await self.send(0xFA)
            await self.receive_command()
            await self.send(0xFA)
        else:
            await self.send(0xFA)
        return cmd


# =================================================================== 1-Wire
def crc8_maxim(data, crc=0):
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8C if crc & 1 else crc >> 1
    return crc


def make_rom(family=0x28, serial=b"\x01\x02\x03\x04\x05\x06"):
    r = bytes([family]) + bytes(serial)
    return r + bytes([crc8_maxim(r)])


class OneWireCore:
    def __init__(self, rom=None, temp_raw=0x0550, th=0x4B, tl=0x46, cfg=0x7F):
        self.rom = bytes(rom or make_rom())
        self.romb = [b for x in self.rom for b in _bits_lsb(x, 8)]
        self.temp_raw, self.th, self.tl, self.cfg = temp_raw, th, tl, cfg
        self.converted, self.log = False, []
        self.on_reset()

    def scratchpad(self):
        sp = bytes([self.temp_raw & 0xFF, self.temp_raw >> 8, self.th, self.tl, self.cfg,
                    0xFF, 0x0C, 0x10])
        return sp + bytes([crc8_maxim(sp)])

    def on_reset(self):
        self.state, self.acc, self.txbits, self.si = "rom", [], [], 0

    def wants_tx(self):
        return bool(self.txbits)

    def tx_bit(self):
        return self.txbits.pop(0)

    def rx_bit(self, b):
        st = self.state
        if st in ("rom", "func"):
            self.acc.append(b)
            if len(self.acc) == 8:
                cmd, self.acc = _val_lsb(self.acc), []
                self.log.append((st, cmd))
                (self._rom_cmd if st == "rom" else self._func_cmd)(cmd)
        elif st == "match":
            self.acc.append(b)
            if len(self.acc) == 64:
                self.state = "func" if self.acc == self.romb else "idle"
                self.acc = []
        elif st == "wsp":
            self.acc.append(b)
            if len(self.acc) == 24:
                v = _val_lsb(self.acc)
                self.th, self.tl, self.cfg = v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF
                self.acc, self.state = [], "func"
        elif st == "search":
            if b != self.romb[self.si]:
                self.state, self.txbits = "idle", []
            else:
                self.si += 1
                if self.si == 64:
                    self.state = "func"
                else:
                    self._search_q()

    def _search_q(self):
        x = self.romb[self.si]
        self.txbits = [x, 1 - x]

    def _rom_cmd(self, cmd):
        if cmd == 0x33:
            self.txbits, self.state = list(self.romb), "func"
        elif cmd == 0xCC:
            self.state = "func"
        elif cmd == 0x55:
            self.state = "match"
        elif cmd == 0xF0:
            self.state, self.si = "search", 0
            self._search_q()
        else:
            self.state = "idle"

    def _func_cmd(self, cmd):
        if cmd == 0x44:
            self.converted = True
        elif cmd == 0xBE:
            self.txbits = [b for x in self.scratchpad() for b in _bits_lsb(x, 8)]
        elif cmd == 0x4E:
            self.state = "wsp"
        elif cmd == 0xB4:
            self.txbits = [1]


class OneWireDevice:
    """DS18B20-like slave. Checks master reset >=480 us, write-1 low <=15 us, write-0 low
    60..120 us. Presence pulse after 30 us for 120 us."""

    def __init__(self, chip, pin, rom=None, temp_raw=0x0550, presence_delay_us=30,
                 presence_us=120, sample_us=30, tx_hold_us=30):
        self.chip, self.pin = chip, pin
        self.core = OneWireCore(rom, temp_raw)
        self.pd, self.pw = presence_delay_us * 1e6, presence_us * 1e6
        self.sample, self.hold = sample_us * 1e6, tx_hold_us * 1e6
        self.resets = 0
        chip.drive(pin, None)
        self._task = cocotb.start_soon(self._run())

    async def _high(self):
        end = _now_ps() + 5e9
        while self.chip.pin(self.pin) == 0:
            rem = end - _now_ps()
            assert rem > 0, "1-Wire: line held low for >5 ms"
            await _wait_change(self.chip, [self.pin], rem)

    async def _presence(self):
        self.resets += 1
        self.core.on_reset()
        await _sleep_ps(self.pd)
        self.chip.drive(self.pin, 0)
        await _sleep_ps(self.pw)
        self.chip.drive(self.pin, None)

    async def _run(self):
        c, core = self.chip, self.core
        while True:
            while c.pin(self.pin) == 1:
                await c.pin_change(self.pin)
            tf = _now_ps()
            if core.wants_tx():
                if core.tx_bit() == 0:
                    c.drive(self.pin, 0)
                    await _sleep_ps(self.hold)
                    c.drive(self.pin, None)
                await self._high()
                if _now_ps() - tf >= 480e6:
                    await self._presence()
                continue
            if await _wait_change(c, [self.pin], self.sample) and c.pin(self.pin) == 1:
                low = (_now_ps() - tf) / 1e6
                assert 1 <= low <= 15, "1-Wire: write-1 slot low time %.1f us (need 1..15)" % low
                core.rx_bit(1)
                continue
            await self._high()
            low = (_now_ps() - tf) / 1e6
            if low >= 480:
                await self._presence()
            else:
                assert 60 <= low <= 120, "1-Wire: write-0 / reset low time %.1f us illegal" % low
                core.rx_bit(0)


# =================================================================== WS2812
def ws2812_decode(edges, t_end, start=0, max_bits=None, t0h=(250, 550), t1h=(650, 950),
                  tl=(300, 1000), period=(950, 1850), reset_ns=50000):
    """edges: [(t_ps, level)] alternating. Returns dict(bits, errors, complete, next)."""
    i = start
    while i < len(edges) and edges[i][1] != 1:
        i += 1
    bits, errors, complete = [], [], False
    while i + 1 < len(edges):
        tr, tf = edges[i][0], edges[i + 1][0]
        th = (tf - tr) / 1000.0
        if t1h[0] <= th <= t1h[1]:
            b = 1
        elif t0h[0] <= th <= t0h[1]:
            b = 0
        else:
            errors.append("bit %d: high time %.0f ns outside T0H %s / T1H %s" % (len(bits), th, t0h, t1h))
            b = 0
        nxt = edges[i + 2][0] if i + 2 < len(edges) else None
        low = ((nxt if nxt is not None else t_end) - tf) / 1000.0
        bits.append(b)
        i += 2
        if low >= reset_ns:
            complete = True
            break
        if nxt is not None:
            if not tl[0] <= low <= tl[1]:
                errors.append("bit %d: low time %.0f ns outside TL %s" % (len(bits) - 1, low, tl))
            if not period[0] <= th + low <= period[1]:
                errors.append("bit %d: period %.0f ns outside %s" % (len(bits) - 1, th + low, period))
        if max_bits and len(bits) >= max_bits:
            break
    return dict(bits=bits, errors=errors, complete=complete, next=i)


def ws2812_leds(bits):
    """24 bits per LED, G then R then B, MSB first -> [(g, r, b)]."""
    assert len(bits) % 24 == 0, "bit count %d is not a multiple of 24" % len(bits)
    out = []
    for i in range(0, len(bits), 24):
        v = [int("".join(map(str, bits[i + 8 * j:i + 8 * j + 8])), 2) for j in range(3)]
        out.append(tuple(v))
    return out


class Ws2812Strip:
    def __init__(self, chip, pin, t0h=(250, 550), t1h=(650, 950), tl=(300, 1000),
                 period=(950, 1850), reset_us=50):
        self.chip, self.pin = chip, pin
        self.kw = dict(t0h=t0h, t1h=t1h, tl=tl, period=period, reset_ns=reset_us * 1000)
        self.edges = []
        self._start = 0
        self._ev = Event()
        self.frames = []
        self._task = cocotb.start_soon(self._mon(chip.pin(pin)))

    async def _mon(self, init):
        if init:
            self.edges.append((_now_ps(), 1))
        while True:
            await self.chip.pin_change(self.pin)
            self.edges.append((_now_ps(), self.chip.pin(self.pin)))
            self._ev.set()

    async def read(self, n_leds=None, timeout_us=5000):
        """Return [(g, r, b)]. n_leds: return after that many LEDs; None: until the
        reset latch (line low > reset_us)."""
        deadline = _now_ps() + int(timeout_us * 1e6)
        while True:
            self._ev.clear()
            now = _now_ps()
            r = ws2812_decode(self.edges, now, self._start,
                              24 * n_leds if n_leds else None, **self.kw)
            assert not r["errors"], "WS2812 %s: %s" % (self.pin, "; ".join(r["errors"][:3]))
            if (n_leds and len(r["bits"]) >= 24 * n_leds) or (not n_leds and r["complete"]):
                leds = ws2812_leds(r["bits"])
                self._start = r["next"]
                self.frames.append(leds)
                return leds
            wait = deadline - now
            assert wait > 0, "WS2812: timeout (%d bits seen)" % len(r["bits"])
            if self.edges and self.edges[-1][1] == 0 and not n_leds:
                wait = min(wait, self.edges[-1][0] + self.kw["reset_ns"] * 1000 + 1000 - now)
            await _wait_event(self._ev, max(1, wait))
