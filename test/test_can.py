"""CAN node firmware (fw/can.asm) on the RTL against the independent CAN model (test/models/can.py)."""
import random

import cocotb
from cocotb.triggers import Timer

from harness import Chip, CLK_PER_US, CLK_PS
from models.can import CanNode, build_frame_bits, wire_bits

TX, RX = "uio0", "uio1"


def edge_limit_ns(baud, ppm):
    """Limit on how far the chip's edges may be from the model's bit grid (anchored on the SOF edge and re-anchored on
    every later falling edge): one clock cycle of jitter (the tick grid is the clock, edges move by whole cycles), plus the
    drift of the model's grid against the chip's bit time between two falling edges: with a clock error of `ppm` the
    two differ by ppm * (the longest recessive run the frame has, 11 bit times with the ACK delimiter and EOF)."""
    return CLK_PS / 1000.0 + abs(ppm) * 1e-6 * 11 * 1e9 / baud


async def setup(dut, baud=500000, ppm=0, ack=True):
    c = Chip(dut)
    await c.start()
    await c.route_out(TX, 0, "d0")
    await c.route_in(0, i0=RX)
    node = CanNode(c, TX, RX, baud * (1 + ppm * 1e-6), ack=ack, tol_ns=edge_limit_ns(baud, ppm))
    await c.load_asm(0, "can.asm", reset=True, BAUD=baud)
    await c.run(0)
    await c.cycles(60_000_000 // baud * 14)  # bus hunt: 11 bits + margin
    return c, node


async def record(c, timeout_us=3000, lane=0, poll=20):
    out = []
    while True:
        (t, b), = await c.recv_tagged(lane, 1, timeout_us, poll)
        out.append(b)
        if t:
            return out


def std_rec(cid, data, rtr=False, dlc=None):
    dlc = len(data) if dlc is None else dlc
    return [0x00, cid >> 3, ((cid & 7) << 5) | (int(rtr) << 4) | dlc] + ([] if rtr else list(data))


def ext_rec(cid, data, rtr=False, dlc=None):
    dlc = len(data) if dlc is None else dlc
    ida, idb, idc = cid >> 18, (cid >> 16) & 3, cid & 0xFFFF
    return [1, ida >> 8, ida & 255, idb, idc >> 8, idc & 255, (int(rtr) << 4) | dlc] + ([] if rtr else list(data))


def host_frame(cid, data, rtr=False, dlc=None):
    dlc = len(data) if dlc is None else dlc
    return [cid >> 3, ((cid & 7) << 5) | (int(rtr) << 4) | dlc] + ([] if rtr else list(data))


def rnd_frame(rng, kind=None):
    n = rng.randrange(0, 9)
    kind = kind or rng.choice(["rand", "zero", "ones", "alt"])
    data = bytes({"rand": rng.randrange(256), "zero": 0, "ones": 255, "alt": 0x55}[kind] for _ in range(n))
    # CAN 2.0 forbids identifiers whose 7 most significant bits are all recessive (0x7F0..0x7FF), so random IDs stay below
    # 0x7F0 and the "ones" case is 0x7EF = 111 1110 1111: SOF + six 1s forces a stuff bit after the fifth, and the
    # last four 1s plus the 0xFF data bytes keep the long recessive runs.
    cid = {"rand": rng.randrange(0x7F0), "zero": 0, "ones": 0x7EF, "alt": 0x555}[kind]
    return cid, data


async def rx_frames(dut, baud, ppm, n, seed):
    c, node = await setup(dut, baud, ppm)
    rng = random.Random(seed)
    stuffed = 0
    for i in range(n):
        if i % 5 == 4:
            cid, data = rng.randrange(0x7F0) << 18 | rng.randrange(1 << 18), bytes(rng.randrange(256) for _ in range(rng.randrange(9)))
            ack = await node.send(cid, data, ext=True)
            exp = ext_rec(cid, data)
        else:
            cid, data = rnd_frame(rng, ["rand", "zero", "ones", "alt", "rand"][i % 5])
            rtr = i % 7 == 6
            ack = await node.send(cid, b"" if rtr else data, rtr=rtr, dlc=len(data) if rtr else None)
            exp = std_rec(cid, data, rtr)
        assert ack is True, f"frame {i}: not ACKed"
        got = await record(c)
        assert got == exp, f"frame {i}: got {got} expected {exp}"
        bits, _ = build_frame_bits(cid, data, ext=(i % 5 == 4))
        stuffed += len(wire_bits(bits)) - len(bits) - 10
    dut._log.info("rx %d frames at %d baud ppm %d, %d stuff bits" % (n, baud, ppm, stuffed))
    await c.check_no_late()


@cocotb.test()
async def test_rx_500k(dut):
    await rx_frames(dut, 500000, 0, 10, 1)


@cocotb.test()
async def test_rx_1m_plus(dut):
    await rx_frames(dut, 1000000, 5000, 8, 2)


@cocotb.test()
async def test_rx_125k_minus(dut):
    await rx_frames(dut, 125000, -5000, 5, 3)


async def tx_frames(dut, baud, ppm, n, seed):
    c, node = await setup(dut, baud, ppm)
    rng = random.Random(seed)
    for i in range(n):
        cid, data = rnd_frame(rng, ["rand", "zero", "ones", "alt", "rand"][i % 5])
        rtr = i % 7 == 6
        dlc = len(data)
        if rtr:
            data = b""
        task = cocotb.start_soon(node.recv(timeout_us=20000))
        await c.send(0, host_frame(cid, data, rtr, dlc))
        f = await task
        assert (f.id, f.ext, f.rtr, f.dlc, f.data) == (cid, False, rtr, dlc, data), f"frame {i}: {f}"
        assert f.acked
        assert await record(c) == [0x10]
    dut._log.info("tx %d frames at %d baud ppm %d: max edge error %.1f ns (limit %.1f ns)"
                  % (n, baud, ppm, node.max_edge_err_ns, node.tol_ns))
    await c.check_no_late()


@cocotb.test()
async def test_tx_500k(dut):
    await tx_frames(dut, 500000, 0, 8, 4)


@cocotb.test()
async def test_tx_1m(dut):
    """1 Mbit/s with no clock error: every edge within one clock cycle of the SOF-anchored bit grid."""
    await tx_frames(dut, 1000000, 0, 8, 7)


@cocotb.test()
async def test_tx_1m_minus(dut):
    await tx_frames(dut, 1000000, -5000, 6, 5)


@cocotb.test()
async def test_tx_125k_plus(dut):
    await tx_frames(dut, 125000, 5000, 4, 6)


async def back_to_back(dut, baud, ppm=0, ndata=6, gap_bits=(-0.1, 0.55), gap_us=None, push2=None):
    """Two frames with ndata data bytes; the second is queued while the first is on the wire, so the lane
    prefetches it in the intermission.  Always checked: data, reports, LATE == 0.  Gap (second SOF minus the end of
    the 3-bit intermission of frame 1):
    The windows below are regression envelopes, fitted to measured values with a stated margin, not derived limits:
    - gap_bits (up to 6 data bytes; header + data fit the 8 FIFO entries, all queued before the intermission): the lone lane
      starts its SOF one bit time after its `sync 1/1` in idle.  The prefetch pops at most 4 data bytes per tick window, so
      with 5 or 6 data bytes two pops run after the last tick (about 33 cycles = 0.55 bit at 1 Mbit/s, partly absorbed by
      the fixed delay, which is tuned for 0 pops).  Measured: up to 4 data bytes 0.04 bit at 1M, 0.23 at 500k (the SOF lands on
      the tick grid, up to 0.25 bit); 5-6 data bytes 0.54 at 1M, 0.52 at 500k, 0.13 at 125k.  Envelope [-0.1, 0.55]: the measured
      maximum 0.54 (the figure of 0.50 that stood here was stale); the 4-byte envelope [-0.1, 0.3] is 0.25 grid + 0.05;
    - gap_us (7 or 8 data bytes): bytes 7 and 8 reach the FIFO only after the header was popped, so the SOF waits for the host
      port to push them.  Measured 6.6 us at 1M, 4.8 us at 500k (host port latency, not firmware); envelope 4..10 us;
    - neither (push2 given): the host timing is the test's, only LATE and the data are checked.
    push2(c, frame, frame1_us) replaces the push of frame 2."""
    c, node = await setup(dut, baud, ppm)
    frames = [(0x123, bytes(range(1, ndata + 1))), (0x2A5, bytes([0xFF, 0x00, 0x55, 0xAA, 0xFF, 0xFF, 0x0F, 0xF0][:ndata]))]
    bits, _ = build_frame_bits(frames[0][0], frames[0][1])
    expect = len(wire_bits(bits))       # SOF..IFS3 of frame 1, in bit times
    async def both():           # the receiver is armed for frame 2 as soon as frame 1 is done, whatever the host does
        a = await node.recv(timeout_us=20000)
        return a, await node.recv(timeout_us=20000)
    t1 = cocotb.start_soon(both())
    await c.send(0, host_frame(*frames[0]))
    if push2:
        await push2(c, host_frame(*frames[1]), expect * 1e6 / baud)
    else:
        await c.send(0, host_frame(*frames[1]))   # queued before the first frame ends
    f1, f2 = await t1
    for f, (cid, data) in zip((f1, f2), frames):
        assert (f.id, f.rtr, f.dlc, f.data) == (cid, False, ndata, data), f
        assert f.acked
    assert await record(c) == [0x10] and await record(c) == [0x10]
    # the chip drives nothing dominant after its last CRC bit; search from the end of the ACK delimiter (expect - 10
    # bits: EOF 7 + IFS 3 follow), so the edge found is the SOF of frame 2 by construction
    first = next(t for t, v in zip(node._t, node._v) if v == 0)
    second = next(t for t, v in zip(node._t, node._v) if v == 0 and t > first + (expect - 10) * node.bit_ps)
    extra = (second - first) / node.bit_ps - expect
    dut._log.info("back-to-back at %d baud, %d data bytes: SOF to SOF %.2f bits, frame 1 incl. 3-bit intermission %d, extra %.2f bits = %.1f us"
                  % (baud, ndata, (second - first) / node.bit_ps, expect, extra, extra * 1e6 / baud))
    if gap_bits and gap_us is None and push2 is None:
        assert gap_bits[0] <= extra <= gap_bits[1], f"extra {extra:.2f} bit(s) between the frames"
    if gap_us:
        us = extra * 1e6 / baud
        assert gap_us[0] <= us <= gap_us[1], f"gap {us:.1f} us outside {gap_us}"
    await c.check_no_late()


@cocotb.test()
async def test_back_to_back_1m(dut):
    await back_to_back(dut, 1000000, -5000)


@cocotb.test()
async def test_back_to_back_4_data_bytes_1m(dut):
    """No data pop is left for after the last tick: the SOF is within 0.25 bit of the 3-bit boundary."""
    await back_to_back(dut, 1000000, -5000, ndata=4, gap_bits=(-0.1, 0.3))


@cocotb.test()
async def test_back_to_back_4_data_bytes_500k(dut):
    await back_to_back(dut, 500000, ndata=4, gap_bits=(-0.1, 0.3))


@cocotb.test()
async def test_back_to_back_500k(dut):
    await back_to_back(dut, 500000)


@cocotb.test()
async def test_back_to_back_125k(dut):
    await back_to_back(dut, 125000)


@cocotb.test()
async def test_back_to_back_8_data_bytes_1m(dut):
    """Bytes 7 and 8 are pushed by the host after the header pop."""
    await back_to_back(dut, 1000000, -5000, ndata=8, gap_us=(4, 10))


@cocotb.test()
async def test_back_to_back_8_data_bytes_500k(dut):
    await back_to_back(dut, 500000, 0, ndata=8, gap_us=(4, 10))


async def late_bytes(c, frame, frame1_us):
    """Header + 6 data bytes now, bytes 7 and 8 only after frame 1 and its intermission are over: the final pops wait
    for the host where no tick is pending."""
    await c.send(0, frame[:8])
    await Timer(frame1_us + 15, "us")
    await c.send(0, frame[8:])


@cocotb.test()
async def test_back_to_back_late_bytes_1m(dut):
    await back_to_back(dut, 1000000, -5000, ndata=8, push2=late_bytes)


@cocotb.test()
async def test_back_to_back_late_bytes_125k(dut):
    await back_to_back(dut, 125000, 0, ndata=8, push2=late_bytes)


async def drip(c, frame, frame1_us):
    """The frame arrives one byte at a time over the whole of frame 1, so its burst straddles the intermission."""
    gap = frame1_us / len(frame)
    for b in frame:
        await c.send(0, [b])
        await Timer(gap, "us")


@cocotb.test()
async def test_back_to_back_drip_fed_1m(dut):
    await back_to_back(dut, 1000000, -5000, ndata=8, push2=drip)


@cocotb.test()
async def test_back_to_back_drip_fed_125k(dut):
    await back_to_back(dut, 125000, 0, ndata=8, push2=drip)


@cocotb.test()
async def test_tx_no_ack(dut):
    c, node = await setup(dut, 500000, 0, ack=False)
    task = cocotb.start_soon(node.recv(timeout_us=5000))
    await c.send(0, host_frame(0x123, b"\xA5\x5A"))
    f = await task
    assert f.id == 0x123 and not f.acked
    assert await record(c) == [0x11]


def decode_chip_frame(node):
    """Decodes the frame the chip put on the wire from the recorded TX-pin edges (after node.snap)."""
    from models.can import CanDecoder
    t, v = node._t[node.snap:], node._v[node.snap:]
    i = next(k for k in range(len(t)) if v[k] == 0)
    t0 = t[i] - node.bit_ps  # joined: the SOF was driven by the other node, our first dominant bit is ID10 = 0
    dec = CanDecoder()
    for k in range(200):
        ts = t0 + (k + 0.5) * node.bit_ps
        lv = 0 if k == 0 else 1
        for tt, vv in zip(t, v):
            if tt <= ts:
                lv = vv
        r = dec.push(lv)
        if r is not None and r != "ack_next":
            return r
    raise AssertionError("no frame")


async def arb(dut, model_id, chip_id, seed, baud=500000):
    """The chip's frame is queued while the model sends frame A; the model then sends frame B back to back,
    so both nodes start an SOF at the end of the intermission."""
    c, node = await setup(dut, baud)
    rng = random.Random(seed)
    md = bytes(rng.randrange(256) for _ in range(3))
    cd = bytes(rng.randrange(256) for _ in range(4))
    res = []
    snap = []

    async def model_send():
        res.append(await node.send(0x300, b"\x01"))
        snap.append(len(node._t))
        res.append(await node.send(model_id, md))
        node._ptr = len(node._t)  # the chip's own edges so far belong to frames already handled
        if res[1] is not None:  # the winner of the contest is the model: the chip retransmits afterwards
            node.rtask = cocotb.start_soon(node.recv(timeout_us=5000))

    t = cocotb.start_soon(model_send())
    await Timer(20, "us")
    await c.send(0, host_frame(chip_id, cd))
    await t
    assert res[0] is True
    assert await record(c) == std_rec(0x300, b"\x01")
    node.snap = snap[0]
    return c, node, res[1], md, cd


@cocotb.test()
async def test_arbitration_loss(dut):
    """Model has the lower ID: chip loses, reports 0x20, receives the frame, ACKs it and retransmits after."""
    c, node, res, md, cd = await arb(dut, 0x100, 0x180, 7)
    assert res is True, "model frame was not ACKed"
    assert await record(c) == [0x20]
    assert await record(c) == std_rec(0x100, md)
    f = await node.rtask
    assert f.id == 0x180 and f.data == cd and f.acked
    assert await record(c) == [0x10]
    await c.check_no_late()


@cocotb.test()
async def test_arbitration_win(dut):
    c, node, res, md, cd = await arb(dut, 0x180, 0x100, 8)
    assert res is None and node.lost_arbitration
    assert await record(c) == [0x11], "nobody ACKs: the losing model node is not a receiver"
    f = decode_chip_frame(node)
    assert (f.id, f.data) == (0x100, cd), f
    await c.check_no_late()


@cocotb.test()
async def test_arbitration_late_bit(dut):
    """IDs equal in the first 9 bits (stuffing active), differ in the last two; the chip loses on a late bit."""
    c, node, res, md, cd = await arb(dut, 0x0F8, 0x0FB, 9)
    assert res is True
    assert await record(c) == [0x20]
    assert await record(c) == std_rec(0x0F8, md)


async def raw_frame(c, node, bits_wire, ack_expected):
    """Drives the chip's RX pin with raw wire bits (list of levels); returns the ACK-slot level seen."""
    from models.can import _sleep_ps, _now_ps
    t0 = _now_ps()
    seen = []
    for k, b in enumerate(bits_wire):
        node._set(b)
        await _sleep_ps(node.bit_ps * 0.75)
        seen.append(node._bus())
        await _sleep_ps(node.bit_ps * 0.25)
    node._set(1)
    return seen


@cocotb.test()
async def test_crc_error(dut):
    c, node = await setup(dut, 500000)
    bits, _ = build_frame_bits(0x2A5, b"\x11\x22\x33")
    bad = list(bits)
    bad[25] ^= 1  # flip one data bit; the CRC no longer matches
    from models.can import stuff
    w = stuff(bad) + [1, 1, 1] + [1] * 10
    seen = await raw_frame(c, node, w, False)
    ack_idx = len(stuff(bad)) + 1
    assert seen[ack_idx] == 1, "chip must not ACK a CRC error"
    assert await record(c) == [0x30]
    # the node recovers and receives a good frame afterwards
    assert await node.send(0x2A5, b"\x01") is True
    assert await record(c) == std_rec(0x2A5, b"\x01")


@cocotb.test()
async def test_form_and_stuff_error(dut):
    c, node = await setup(dut, 500000)
    bits, _ = build_frame_bits(0x0F0, b"\x00")
    from models.can import stuff
    w = stuff(bits)
    w2 = w + [0] + [1] * 3 + [1] * 12  # CRC delimiter dominant: form error
    await raw_frame(c, node, w2, False)
    assert await record(c) == [0x31]
    w3 = [0] + [1] * 6 + [1] * 14  # SOF then six recessive bits: stuff error
    await raw_frame(c, node, w3 + [1] * 12, False)
    rec = await record(c)
    assert rec == [0x32], rec
    assert await node.send(0x10, b"\x77") is True
    assert await record(c) == std_rec(0x10, b"\x77")
