"""Debug-port firmware tests: fw/jtag.asm (JTAG shift engine) and fw/swd.asm (SWD host).
Devices are the independent models in test/models/misc.py."""

import random

import cocotb

from harness import Chip
from models.misc import ACK_FAULT, ACK_WAIT, JtagTap, SwdTarget

LANE = 0


async def new_chip(dut):
    c = Chip(dut)
    await c.start()
    return c


# =============================================================== JTAG
class JtagHost:
    """Drives fw/jtag.asm: a vector of (tms, tdi) clocks in, the TDO bit of every clock out."""

    MAXCLK = 64  # one command: keeps the RX FIFO (8 bytes) from filling up before the host reads

    def __init__(self, c, lane=LANE):
        self.c, self.lane = c, lane

    async def clocks(self, tms, tdi):
        assert len(tms) == len(tdi)
        out = []
        for i in range(0, len(tms), self.MAXCLK):
            out += await self._cmd(tms[i:i + self.MAXCLK], tdi[i:i + self.MAXCLK])
        return out

    async def _cmd(self, tms, tdi):
        n = len(tms)
        data = []
        for k in range(0, n, 4):
            b = 0
            for j in range(min(4, n - k)):
                b |= (tms[k + j] | tdi[k + j] << 1) << (2 * j)
            data.append(b)
        await self.c.send(self.lane, [n & 0xFF, n >> 8] + data, tag_last=True)
        rx = await self.c.recv(self.lane, (n + 7) // 8)
        return [(rx[k // 8] >> (k % 8)) & 1 for k in range(n)]

    async def reset(self):
        await self.clocks([1] * 5 + [0], [0] * 6)  # Test-Logic-Reset, then Run-Test/Idle

    async def _scan(self, nsel, value, nbits):
        """From Run-Test/Idle through Select-(DR|IR) / Capture / Shift / Exit1 / Update, back to idle.
        Returns the bits shifted out, LSB first, as an integer."""
        bits = [(value >> i) & 1 for i in range(nbits)]
        tms = [1] + ([1] if nsel else []) + [0, 0] + [0] * (nbits - 1) + [1, 1, 0]
        pre = len(tms) - 2 - nbits  # clocks before the first shift clock
        tdi = [0] * pre + bits + [0, 0]
        tdo = await self.clocks(tms, tdi)
        return sum(b << i for i, b in enumerate(tdo[pre:pre + nbits]))

    async def shift_dr(self, value, nbits):
        return await self._scan(False, value, nbits)

    async def shift_ir(self, value, nbits):
        return await self._scan(True, value, nbits)


async def jtag_setup(c, lane=LANE, **tap_kw):
    await c.route_out("uo2", lane, "ck")
    await c.route_out("uo3", lane, "d0")
    await c.route_out("uo4", lane, "d1")
    await c.route_in(lane, i0="ui3")
    tap = JtagTap(c, "uo2", "uo3", "uo4", "ui3", **tap_kw)
    prog = await c.load_asm(lane, "jtag.asm")
    await c.run(lane)
    return tap, prog


@cocotb.test()
async def test_jtag_idcode(dut):
    c = await new_chip(dut)
    tap, _ = await jtag_setup(c)
    h = JtagHost(c)
    await h.reset()
    assert tap.state == "RTI", tap.state
    idc = await h.shift_dr(0, 32)  # IR is IDCODE after reset
    assert idc == 0x1BA00477, f"IDCODE 0x{idc:08X}"
    assert tap.state == "RTI"
    assert tap.min_period_ns is not None and 99 <= tap.min_period_ns <= 101, tap.min_period_ns  # 10 MHz
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_jtag_scan_bypass(dut):
    c = await new_chip(dut)
    rng = random.Random(0x17A6)
    dr = {"v": 0xA5A5A}
    updates = []

    def update(v):
        dr["v"] = v
        updates.append(v)

    regs = {2: (20, lambda: dr["v"], update), 3: (7, 0x55, None)}
    tap, _ = await jtag_setup(c, regs=regs)
    h = JtagHost(c)
    await h.reset()

    # IR scan: the capture value is 0b01, the TAP takes the new instruction at Update-IR
    cap = await h.shift_ir(2, 4)
    assert cap & 3 == 1, f"IR capture 0b{cap:04b}"
    assert tap.core.ir == 2 and tap.state == "RTI"

    # DR scan with a random pattern: the first scan returns the capture value, the second what we wrote
    v1, v2 = rng.getrandbits(20), rng.getrandbits(20)
    assert await h.shift_dr(v1, 20) == 0xA5A5A
    assert await h.shift_dr(v2, 20) == v1
    assert updates == [v1, v2], updates

    # a shorter register with a constant capture
    assert await h.shift_ir(3, 4) & 3 == 1
    assert await h.shift_dr(rng.getrandbits(7), 7) == 0x55

    # IDCODE through the instruction register
    assert await h.shift_ir(1, 4) & 3 == 1
    assert await h.shift_dr(rng.getrandbits(32), 32) == 0x1BA00477

    # BYPASS: one bit delay, captured 0; 150 bits = three commands of the firmware
    assert await h.shift_ir(0xF, 4) & 3 == 1
    for n in (1, 2, 9, 150):
        v = rng.getrandbits(n)
        out = await h.shift_dr(v, n)
        assert out == (v << 1) & ((1 << n) - 1), f"bypass n={n}: 0x{out:X} for 0x{v:X}"

    assert tap.state == "RTI"
    await c.check_no_late()
    await c.check_ran_lanes_known()


# =============================================================== SWD
class SwdHost:
    """Drives fw/swd.asm. Every command returns one reply frame, the last byte of which has the tag set."""

    def __init__(self, c, lane=LANE):
        self.c, self.lane = c, lane

    async def _frame(self):
        out = []
        while True:
            (tag, byte), = await self.c.recv_tagged(self.lane, 1, timeout_us=300)
            out.append(byte)
            if tag:
                return out

    async def line_reset(self):
        await self.c.send(self.lane, [0x00])
        assert await self._frame() == [0]

    async def switch(self):
        await self.c.send(self.lane, [0x01])
        assert await self._frame() == [0]

    async def request(self, apndp, rnw, addr, data=None):
        """Returns (ack, data or None, parity_ok or None)."""
        hdr = 0x80 | ((addr >> 2) & 3) << 2 | rnw << 1 | apndp
        payload = [hdr]
        if not rnw:
            d = data or 0
            payload += [(d >> (8 * i)) & 0xFF for i in range(4)]
        await self.c.send(self.lane, payload)
        fr = await self._frame()
        ack = fr[0]
        if rnw and ack == 1:
            assert len(fr) == 6, fr
            return ack, sum(b << (8 * i) for i, b in enumerate(fr[1:5])), fr[5] == 0
        assert len(fr) == 1, fr
        return ack, None, None

    async def read(self, apndp, addr):
        return await self.request(apndp, 1, addr)

    async def write(self, apndp, addr, data):
        return (await self.request(apndp, 0, addr, data))[0]


async def swd_setup(c, lane=LANE, **tgt_kw):
    await c.route_out("uo2", lane, "ck")
    await c.route_out("uio1", lane, "d0")
    await c.route_in(lane, i0="uio1")
    tgt = SwdTarget(c, "uo2", "uio1", **tgt_kw)
    prog = await c.load_asm(lane, "swd.asm")
    await c.run(lane)
    return tgt, prog


@cocotb.test()
async def test_swd_dpidr_and_registers(dut):
    c = await new_chip(dut)
    rng = random.Random(0x5D0)
    tgt, _ = await swd_setup(c)
    h = SwdHost(c)
    await h.switch()
    assert tgt.core.state == "idle", tgt.core.state

    ack, dpidr, ok = await h.read(0, 0x0)
    assert (ack, dpidr, ok) == (1, 0x2BA01477, True), (ack, hex(dpidr or 0), ok)

    # DP writes with random data (bits 28..31 of CTRL/STAT are status bits: keep them clear)
    cs = rng.getrandbits(32) & 0x0FFFFFFF
    assert await h.write(0, 0x4, cs) == 1
    ack, v, ok = await h.read(0, 0x4)
    assert (ack, v, ok) == (1, cs, True), (ack, v, ok)
    sel = rng.getrandbits(32)
    assert await h.write(0, 0x8, sel) == 1
    assert tgt.core.select == sel

    # AP register: posted read, so the value comes with RDBUFF (DP 0xC) one request later
    await h.write(0, 0x8, 0x01000000)  # AP 1, bank 0
    apv = rng.getrandbits(32)
    assert await h.write(1, 0x0, apv) == 1
    ack, stale, ok = await h.read(1, 0x0)
    assert ack == 1 and ok
    ack, v, ok = await h.read(0, 0xC)
    assert (ack, v, ok) == (1, apv, True), (ack, hex(v or 0), ok)

    # a few more random writes and read backs, all ones and all zeros for the parity extremes
    for v in (0, 0xFFFFFFFF & 0x0FFFFFFF, rng.getrandbits(32) & 0x0FFFFFFF, rng.getrandbits(32) & 0x0FFFFFFF):
        assert await h.write(0, 0x4, v) == 1
        ack, got, ok = await h.read(0, 0x4)
        assert (ack, got, ok) == (1, v, True), (hex(v), ack, got, ok)
    assert tgt.core.state == "idle"
    assert tgt.min_period_ns is not None and tgt.min_period_ns >= 130, tgt.min_period_ns  # HALF = 4: 133 ns
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_swd_wait_fault_and_line_reset(dut):
    c = await new_chip(dut)
    rng = random.Random(0x5D1)
    tgt, _ = await swd_setup(c)
    h = SwdHost(c)
    await h.switch()

    # WAIT / FAULT: no data phase, the host sees the ACK, and the next request works again
    tgt.core.ack_queue = [ACK_WAIT, ACK_FAULT, ACK_WAIT, ACK_FAULT]
    ack, d, ok = await h.read(0, 0x0)
    assert (ack, d) == (ACK_WAIT, None)
    ack, d, ok = await h.read(0, 0x0)
    assert (ack, d) == (ACK_FAULT, None)
    n = len(tgt.core.log)
    assert await h.write(0, 0x4, 0x0ABCDEF0) == ACK_WAIT  # the data is not clocked out, nothing is written
    assert await h.write(0, 0x4, 0x0ABCDEF0) == ACK_FAULT
    assert len(tgt.core.log) == n and tgt.core.ctrlstat == 0
    ack, dpidr, ok = await h.read(0, 0x0)
    assert (ack, dpidr, ok) == (1, 0x2BA01477, True)
    assert await h.write(0, 0x4, 0x05A5A5A5) == 1
    assert tgt.core.ctrlstat == 0x05A5A5A5

    # a line reset in the middle of operation, then a request still works
    await h.line_reset()
    ack, dpidr, ok = await h.read(0, 0x0)
    assert (ack, dpidr, ok) == (1, 0x2BA01477, True)
    assert await h.write(0, 0x8, rng.getrandbits(32)) == 1
    await c.check_no_late()
    await c.check_ran_lanes_known()
