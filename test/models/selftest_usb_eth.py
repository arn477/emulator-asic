"""Pure-Python self test for usb_ls.py and eth10.py (no simulator needed).

Run: python selftest_usb_eth.py
Part 1: known vectors and encoder/decoder round trips.
Part 2: a tiny discrete-event fake of cocotb (Timer/First/start_soon) plus a fake chip, used to
run the real host/receiver/transmitter classes against a fake low-speed device and an
Ethernet loopback, including negative (violation) cases.
"""
import heapq
import itertools
import os
import random
import sys
import types
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# ----------------------------------------------------------------------------- fake cocotb
SIM = None


class Sim:
    def __init__(self):
        self.now, self.q, self.seq, self.errors = 0, [], itertools.count(), []

    def at(self, t, fn):
        heapq.heappush(self.q, (t, next(self.seq), fn))


class Trig:
    def __await__(self):
        r = yield self
        return r


class Timer(Trig):
    def __init__(self, t, unit="step"):
        self.t = int(round(t * {"step": 1, "ps": 1, "ns": 1000, "us": 10**6}[unit]))

    def arm(self, wake):
        dead = [False]
        SIM.at(SIM.now + self.t, lambda: None if dead[0] else wake(self))
        return lambda: dead.__setitem__(0, True)


class Task(Trig):
    def __init__(self, coro):
        self.coro, self._done, self.result, self.exc = coro, False, None, None
        self.waiters, self.disarm = [], None

    def start(self):
        SIM.at(SIM.now, lambda: self._step(None))

    def _step(self, val):
        if self._done:
            return
        try:
            trig = self.coro.send(val)
        except StopIteration as e:
            self._finish(e.value)
            return
        except BaseException as e:  # noqa
            self.exc = e
            SIM.errors.append(e)
            self._finish(None)
            return
        self.disarm = trig.arm(self._step)

    def _finish(self, v):
        self._done, self.result = True, v
        for w in self.waiters:
            SIM.at(SIM.now, lambda w=w: w(self))
        self.waiters = []

    def done(self):
        return self._done

    def cancel(self):
        if not self._done:
            self._done = True
            if self.disarm:
                self.disarm()
            self.coro.close()

    def arm(self, wake):
        if self._done:
            SIM.at(SIM.now, lambda: wake(self))
            return lambda: None
        self.waiters.append(wake)
        return lambda: self.waiters.remove(wake) if wake in self.waiters else None


class First(Trig):
    def __init__(self, *ts):
        self.ts = ts

    def arm(self, wake):
        fired, dis = [False], []

        def mk(t):
            def cb(_):
                if fired[0]:
                    return
                fired[0] = True
                for d in dis:
                    d()
                wake(t)
            return cb
        for t in self.ts:
            dis.append(t.arm(mk(t)))
        return lambda: [d() for d in dis]


def start_soon(coro):
    t = Task(coro)
    t.start()
    return t


def get_sim_time(unit="step"):
    return SIM.now


def install_fake_cocotb():
    for m in [m for m in sys.modules if m == "cocotb" or m.startswith("cocotb.")]:
        del sys.modules[m]
    c = types.ModuleType("cocotb")
    c.start_soon = start_soon
    tr = types.ModuleType("cocotb.triggers")
    tr.Timer, tr.First = Timer, First
    st = types.ModuleType("cocotb.simtime")
    st.get_sim_time = get_sim_time
    c.triggers, c.simtime = tr, st
    sys.modules.update({"cocotb": c, "cocotb.triggers": tr, "cocotb.simtime": st})


install_fake_cocotb()
import usb_ls as U      # noqa: E402
import eth10 as E       # noqa: E402


class FakeChip:
    """ext = model-driven pins, own = chip-driven pins, alias maps a chip output to a model-driven input."""

    def __init__(self, alias=None):
        self.ext, self.own, self.pull, self.alias, self.waiters = {}, {}, {}, alias or {}, []

    def pin(self, n):
        n = self.alias.get(n, n)
        if n in self.own:
            return self.own[n]
        if n in self.ext:
            return self.ext[n]
        return self.pull.get(n, 1)

    def _notify(self):
        for w in list(self.waiters):
            names, snap, wake = w
            if [self.pin(n) for n in names] != snap:
                self.waiters.remove(w)
                SIM.at(SIM.now, lambda wake=wake: wake(None))

    def set_pull(self, n, v):
        self.pull[n] = v

    def drive(self, n, v):
        (self.ext.pop(n, None) if v is None else self.ext.__setitem__(n, v))
        self._notify()

    def chip_drive(self, n, v):
        (self.own.pop(n, None) if v is None else self.own.__setitem__(n, v))
        self._notify()

    async def pin_change(self, *names):
        chip = self

        class PC(Trig):
            def arm(self, wake):
                w = (names, [chip.pin(n) for n in names], wake)
                chip.waiters.append(w)
                return lambda: chip.waiters.remove(w) if w in chip.waiters else None
        await PC()


def run(coro):
    global SIM
    SIM = Sim()
    t = Task(coro)
    t.start()
    while SIM.q and not t._done:
        tm, _, fn = heapq.heappop(SIM.q)
        SIM.now = tm
        fn()
    if SIM.errors:
        raise SIM.errors[0]
    assert t._done, "deadlock"
    return t.result


def expect_fail(fn, text):
    try:
        fn()
    except AssertionError as e:
        assert text in str(e), "wrong failure: %s (wanted %s)" % (e, text)
        return
    raise AssertionError("expected failure containing %r" % text)


# ----------------------------------------------------------------------------- fake LS device
DEV_DESC = bytes([18, 1, 0x10, 1, 0, 0, 0, 8, 0xD8, 0x04, 0x01, 0x00, 0x00, 0x01, 1, 2, 0, 1])
CFG_DESC = bytes([9, 2, 25, 0, 1, 1, 0, 0x80, 50, 9, 4, 0, 0, 1, 3, 0, 0, 0, 7, 5, 0x81, 3, 8, 0, 10])


class FakeDevice:
    def __init__(self, chip, turn_bits=3.0, tbit_scale=1.0, se0_bits=2.0, naks=0):
        self.chip, self.turn, self.scale, self.se0, self.naks = chip, turn_bits, tbit_scale, se0_bits, naks
        self.addr, self.pending, self.phase, self.expect = 0, None, None, None
        self.in_data, self.idx, self.tog, self.cfg = b"", 0, 1, 0

    def st(self):
        return U._LINE[(self.chip.pin("dp"), self.chip.pin("dm"))]

    async def recv(self):
        c = self.chip
        while True:
            while self.st() == "J":
                await c.pin_change("dp", "dm")
            t0 = SIM.now
            await Timer(1, "ps")
            s = self.st()
            if s == "SE0":
                await c.pin_change("dp", "dm")
                if SIM.now - t0 > 5_000_000:
                    self.addr = 0
                await Timer(1, "ps")
                continue
            if s == "K":
                break
        edges, prev = [t0], "K"
        while True:
            await c.pin_change("dp", "dm")
            t = SIM.now
            await Timer(1, "ps")
            s = self.st()
            if s == prev:
                continue
            if s == "SE0":
                break
            edges.append(t)
            prev = s
        await c.pin_change("dp", "dm")
        t_end = SIM.now
        await Timer(1, "ps")
        return U.parse_packet(U.decode_edges(edges, t).data), t_end

    async def send(self, payload, t_end):
        T = U.BIT_PS_NOM * self.scale
        bits = U.packet_bits(payload)
        st, ev = "J", []
        for k, b in enumerate(bits):
            if b == 0:
                st = "K" if st == "J" else "J"
                ev.append((k * T, st))
        n = len(bits)
        ev += [(n * T, "SE0"), ((n + self.se0) * T, "J"), ((n + self.se0 + 1) * T, None)]
        start = t_end + int(self.turn * U.BIT_PS_NOM)
        await Timer(start - SIM.now, "ps")
        for off, s in ev:
            d = start + int(round(off)) - SIM.now
            if d > 0:
                await Timer(d, "ps")
            a, b = U._DRIVE[s]
            self.chip.chip_drive("dp", a)
            self.chip.chip_drive("dm", b)

    async def run(self):
        while True:
            pkt, t_end = await self.recv()
            if pkt.kind == "token":
                if pkt.addr != self.addr:
                    continue
                if pkt.pid == U.SETUP:
                    self.expect = "setup"
                elif pkt.pid == U.OUT:
                    self.expect = "out"
                elif pkt.pid == U.IN:
                    await self.do_in(t_end)
            elif pkt.kind == "data" and self.expect:
                await self.send(U.handshake_packet(U.ACK), t_end)
                if self.expect == "setup":
                    bm, br, wv, wi, wl = pkt.data[0], pkt.data[1], pkt.data[2] | pkt.data[3] << 8, 0, pkt.data[6] | pkt.data[7] << 8
                    if br == 6:
                        full = DEV_DESC if wv >> 8 == 1 else CFG_DESC
                        self.in_data, self.idx, self.tog, self.phase = full[:wl], 0, 1, "in"
                    elif br == 5:
                        self.pending, self.phase = wv & 0x7F, "status_in"
                    elif br == 9:
                        self.cfg, self.phase = wv, "status_in"
                else:
                    self.phase = None
                self.expect = None

    async def do_in(self, t_end):
        if self.naks:
            self.naks -= 1
            await self.send(U.handshake_packet(U.NAK), t_end)
            return
        if self.phase == "in":
            chunk = self.in_data[self.idx:self.idx + 8]
            await self.send(U.data_packet(U.DATA1 if self.tog else U.DATA0, chunk), t_end)
        elif self.phase == "status_in":
            chunk = b""
            await self.send(U.data_packet(U.DATA1, b""), t_end)
        else:
            await self.send(U.handshake_packet(U.STALL), t_end)
            return
        pkt, _ = await self.recv()
        if pkt.pid == U.ACK:
            if self.phase == "in":
                self.idx += len(chunk)
                self.tog ^= 1
                if self.idx >= len(self.in_data):
                    self.phase = "status_out"
            else:
                if self.pending is not None:
                    self.addr, self.pending = self.pending, None
                self.phase = None


def usb_enum(**kw):
    dkw = {k: kw.pop(k) for k in list(kw) if k in ("turn_bits", "tbit_scale", "se0_bits", "naks")}

    async def main():
        chip = FakeChip()
        dev = FakeDevice(chip, **dkw)
        start_soon(dev.run())
        host = U.LowSpeedUsbHost(chip, "dp", "dm", reset_us=100, recovery_us=10, nak_delay_us=5, **kw)
        r = await host.enumerate(addr=7)
        assert dev.addr == 7 and dev.cfg == 1
        r2 = await host.in_(7, 0, allow_timeout=True)     # ep0 after config: device STALLs
        assert r2.pid == U.STALL
        await host.keep_alive()
        return r, host

    return run(main())


# ----------------------------------------------------------------------------- tests
def test_vectors():
    assert U.crc5(0x15, 0xE) == 0x17          # spec-published form (MSB first)
    assert U.reverse_bits(U.crc5(0x15, 0xE), 5) == 0x1D
    assert U.token_packet(U.SETUP, 0, 0) == bytes([0x2D, 0x00, 0x10])      # known SETUP addr0 ep0
    tp = U.token_packet(U.IN, 0x15, 0xE)
    assert U.parse_packet(tp).addr == 0x15 and U.parse_packet(tp).ep == 0xE
    assert U.crc16(bytes([0x80, 6, 0, 1, 0, 0, 0x40, 0])) == 0x94DD            # wire: DD 94
    assert U.crc16(bytes([0x80, 6, 0, 1, 0, 0, 0x12, 0])) == 0xF4E0            # wire: E0 F4
    d = U.data_packet(U.DATA0, bytes([0, 1, 2, 3]))
    # residue property: CRC register over data+crc, before final invert, is 0xB001
    c = 0xFFFF
    for x in d[1:]:
        c ^= x
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    assert c == 0xB001
    assert U.stuff_bits([1] * 6) == [1] * 6 + [0]
    assert U.stuff_bits([1] * 13) == [1] * 6 + [0] + [1] * 6 + [0, 1]
    # SYNC as NRZI is KJKJKJKK
    st, out = "J", ""
    for b in U.SYNC_BITS:
        if b == 0:
            st = "K" if st == "J" else "J"
        out += st
    assert out == "KJKJKJKK"
    assert E.eth_fcs(b"123456789") == 0xCBF43926
    fr = E.udp_frame("02:00:00:00:00:01", "02:00:00:00:00:02", "10.0.0.1", "10.0.0.2", 1234, 5678, b"hi")
    assert len(fr) == 60 and E.parse_udp_frame(fr)["payload"] == b"hi"
    assert zlib.crc32(E.append_fcs(fr)) == 0x2144DF1C          # CRC-32 residue
    # known IPv4 header checksum example (Wikipedia)
    hdr = bytes.fromhex("4500003c1c4640004006" + "0000" + "ac100a63ac100a0c")
    assert E.inet_checksum(hdr) == 0xB1E6


def test_usb_roundtrip():
    rng = random.Random(5)
    for n in range(300):
        ln = rng.choice([0, 1, 2, 8, 8, 8])
        body = bytes(rng.choice([0xFF, 0x00, rng.randrange(256)]) for _ in range(ln))
        pk = [U.data_packet(rng.choice([U.DATA0, U.DATA1]), body), U.handshake_packet(U.ACK),
              U.token_packet(U.OUT, rng.randrange(128), rng.randrange(16))][n % 3]
        T = U.BIT_PS_NOM * (1 + rng.uniform(-0.01, 0.01))
        edges, t_end = U.packet_edges(pk, T, 12345.0)
        info = U.decode_edges([round(e) for e in edges], round(t_end))
        assert info.data == pk, (pk.hex(), info.data.hex())
    # violations
    pk = U.data_packet(U.DATA0, b"\x01\x02")
    edges, t_end = U.packet_edges(pk, U.BIT_PS_NOM * 1.03)
    expect_fail(lambda: U.decode_edges(edges, t_end), "bit time")
    edges, t_end = U.packet_edges(pk)
    bits = U.packet_bits(pk)
    bad = bits[:20] + [1] * 7 + bits[20:]
    e2 = [k * U.BIT_PS_NOM for k, b in enumerate(bad) if b == 0]
    expect_fail(lambda: U.decode_edges(e2, len(bad) * U.BIT_PS_NOM), "stuffing")
    pk_bad = pk[:-1] + bytes([pk[-1] ^ 1])
    e3, t3 = U.packet_edges(pk_bad)
    expect_fail(lambda: U.parse_packet(U.decode_edges(e3, t3).data), "CRC16")


def test_eth_roundtrip():
    rng = random.Random(9)
    for n in range(60):
        fr = E.udp_frame("aa:bb:cc:dd:ee:ff", "02:00:00:00:00:02", "1.2.3.4", "5.6.7.8", rng.randrange(65536),
                         rng.randrange(65536), bytes(rng.randrange(256) for _ in range(rng.randrange(0, 60))))
        if n % 5 == 0:
            fr = fr[:-1] + bytes([rng.randrange(256)])        # vary last-bit value (any content)
        full = E.append_fcs(fr)
        ev = E.tx_edges(full, 49998, 300_000)                   # 40 ppm slow-fast clock
        edges = [(t + 1000 + rng.randint(-3000, 3000) * (0 < i < len(ev) - 1), l) for i, (t, l) in enumerate(ev)]
        r = E.decode_edges(edges)
        assert not r.errors, r.errors
        assert r.frame == fr and r.max_dev_ps <= 6000 and abs(r.ppm) < 100
    # violations: wrong FCS, short TP_IDL, slow rate, off grid
    full = E.append_fcs(fr)
    assert any("FCS" in e for e in E.decode_edges(E.tx_edges(full[:-1] + bytes([full[-1] ^ 1]))).errors)
    assert any("TP_IDL" in e for e in E.decode_edges(E.tx_edges(full, 50000, 100_000)).errors)
    assert any("ppm" in e for e in E.decode_edges(E.tx_edges(full, 50000 * 1.0005)).errors)
    ev = E.tx_edges(full)
    ev[500] = (ev[500][0] + 15000, ev[500][1])
    assert any("grid" in e for e in E.decode_edges(ev).errors)


def test_usb_model():
    (dev, cfg), host = usb_enum()
    assert dev == DEV_DESC and cfg == CFG_DESC
    assert all(2 <= t <= 7.5 for t in host.turnarounds), host.turnarounds
    usb_enum(ppm=800, jitter_ns=8)                                  # host 0.08 % off with edge jitter
    usb_enum(naks=3)
    expect_fail(lambda: usb_enum(turn_bits=1.0), "turnaround")
    expect_fail(lambda: usb_enum(turn_bits=9.0), "turnaround")
    expect_fail(lambda: usb_enum(tbit_scale=1.03), "bit time")
    expect_fail(lambda: usb_enum(se0_bits=1.0), "EOP SE0 width")
    expect_fail(lambda: usb_enum(se0_bits=3.0), "EOP SE0 width")


def eth_loop(tx_kw=None, rx_kw=None, bad=None, frames=3):
    async def main():
        chip = FakeChip(alias={"tdp": "rdp", "tdm": "rdm"})
        tx = E.Eth10Transmitter(chip, "rdp", "rdm", **(tx_kw or {}))
        rx = E.Eth10Receiver(chip, "tdp", "tdm", **(rx_kw or {}))
        got = []

        async def rcv():
            for _ in range(frames):
                got.append(await rx.recv_frame())
        t = start_soon(rcv())
        sent = []
        for i in range(frames):
            f = E.udp_frame("aa:bb:cc:dd:ee:ff", "02:00:00:00:00:02", "10.0.0.1", "10.0.0.2", 1000 + i, 2000,
                            bytes(range(i * 7, i * 7 + 20 * (i + 1))))
            sent.append(f)
            await tx.send(f, **(bad or {}))
            await tx.idle_for(9600)
        await Timer(5_000_000, "ps")
        if not t.done():
            raise AssertionError("receiver did not finish")
        return sent, got, rx
    return run(main())


def test_eth_model():
    sent, got, rx = eth_loop(tx_kw=dict(ppm=-40, jitter_ns=3))
    assert sent == got and rx.max_dev_ns < 8 and rx.last_fcs is not None
    sent, got, rx = eth_loop(tx_kw=dict(ppm=60))
    assert sent == got
    expect_fail(lambda: eth_loop(tx_kw=dict(jitter_ns=14)), "grid")
    expect_fail(lambda: eth_loop(tx_kw=dict(tp_idl_ns=100)), "TP_IDL")
    expect_fail(lambda: eth_loop(bad=dict(bad_fcs=True)), "FCS")
    expect_fail(lambda: eth_loop(tx_kw=dict(ppm=400)), "ppm")

    async def lp():
        chip = FakeChip(alias={"tdp": "rdp", "tdm": "rdm"})
        tx = E.Eth10Transmitter(chip, "rdp", "rdm")
        rx = E.Eth10Receiver(chip, "tdp", "tdm")
        t = start_soon(rx.wait_link_pulse())
        await tx.idle_for(1000)
        await tx.link_pulse(100)
        await Timer(1_000_000, "ps")
        assert t.done() and abs(t.result - 100) < 1, t.result
    run(lp())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print("ALL PASS")
