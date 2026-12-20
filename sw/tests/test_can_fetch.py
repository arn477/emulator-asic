"""CAN firmware, TX prefetch: byte spacing sweep on the golden model.

The host pushes a frame to the TX FIFO with a gap of `s` cycles between its bytes, while the lane is idle, receiving a frame, or
transmitting one (so the prefetch runs in the intermission tick windows).  Whatever the spacing: LATE stays 0, program memory
(`jmp start` at address 0, the code) is unchanged, the descriptor and data bytes land in TXB, and the lane transmits the frame
that was pushed.  Regression for the resumable fetch (a half-fetched header must not be taken for data bytes).
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(ROOT, "test", "models"))

from metronome.asm import assemble  # noqa: E402
from metronome.model import Cluster  # noqa: E402
import can as canref  # noqa: E402

BAUD = 1000000
P = 60000000 // BAUD
TXB = 0x1F0
V_PFN, V_TXRDY = 12, 10
PROG = assemble(open(os.path.join(ROOT, "fw", "can.asm"), encoding="utf-8").read(), defines={"BAUD": BAUD}, filename="can.asm")


def host_bytes(cid, data):
    return [cid >> 3, ((cid & 7) << 5) | len(data)] + list(data)


def wire(cid, data):
    bits, _ = canref.build_frame_bits(cid, data)
    return [x for x, _ in canref.wire_bits(bits)]


class Bench:
    def __init__(self):
        self.c = Cluster()
        self.c.mem[0][:len(PROG.words)] = PROG.words
        self.ln = self.c.lanes[0]
        self.code = list(PROG.words)
        self.t = 0
        self.ext = 1
        self.tx = []            # lane d0 level per cycle (1 when not driven)
        self.pushes = []        # (cycle, byte)

    def run(self, n, ext_bits=None, ext_start=0, pushes=()):
        pend = dict(pushes)
        for _ in range(n):
            if ext_bits is not None and ext_start <= self.t < ext_start + len(ext_bits) * P:
                self.ext = ext_bits[(self.t - ext_start) // P]
            else:
                self.ext = 1
            own = (self.ln.out & 1) if (self.ln.oe & 1) else 1
            hp = {0: (0, pend[self.t])} if self.t in pend else None
            self.c.step(run=(1, 0, 0, 0), ins=(self.ext & own, 0, 0, 0), host_push=hp, host_pop=(0,))
            self.tx.append((self.ln.out & 1) if (self.ln.oe & 1) else 1)
            self.t += 1
            # the host reads the RX FIFO at once, as a real host would
        return self

    def first_low(self, start=0):
        return next((i for i in range(start, len(self.tx)) if self.tx[i] == 0), None)

    def sampled(self, sof, n):
        return [self.tx[sof + k * P + P // 2] for k in range(n)]

    def check_frame(self, t, sof, cid, data):
        bits, _ = canref.build_frame_bits(cid, data)
        exp = canref.stuff(bits)
        t.assertEqual(self.sampled(sof, len(exp)), exp, "transmitted frame differs (SOF at cycle %d)" % sof)

    def check_state(self, t, cid, data, what):
        mem = self.c.mem[0]
        t.assertEqual(self.ln.late, 0, "LATE set: " + what)
        # addresses 1..15 hold the firmware variables (the loader fills them with nops); everything else is code
        t.assertEqual([mem[0]] + mem[16:len(self.code)], [self.code[0]] + self.code[16:], "program memory changed: " + what)
        hb = host_bytes(cid, data)
        t.assertEqual(mem[TXB + 1], hb[0], what)
        t.assertEqual(mem[TXB + 2], hb[1], what)
        t.assertEqual(mem[V_PFN], 0, "fetch left unfinished: " + what)
        for k, b in enumerate(data):
            t.assertEqual(mem[TXB + 4 + k], b, "%s: data byte %d" % (what, k))


def spaced(start, s, bytes_):
    return [(start + k * s, b) for k, b in enumerate(bytes_)]


class FetchSpacing(unittest.TestCase):
    CID, DATA = 0x2A5, bytes([0xAA, 0xBB])
    HUNT = 11 * P + 20 * P          # the lane is idle after 11 recessive bits

    def test_idle_every_spacing(self):
        hb = host_bytes(self.CID, self.DATA)
        for s in range(1, 151):
            b = Bench().run(self.HUNT)
            b.run(self.HUNT + 4 * s + 80 * P - b.t, pushes=spaced(self.HUNT, s, hb))
            what = "idle, spacing %d" % s
            sof = b.first_low(self.HUNT)
            self.assertIsNotNone(sof, "no frame sent: " + what)
            b.check_state(self, self.CID, self.DATA, what)
            b.check_frame(self, sof, self.CID, self.DATA)

    def test_during_a_received_frame(self):
        hb = host_bytes(self.CID, self.DATA)
        rx = wire(0x123, bytes([1, 2]))
        start = self.HUNT
        end = start + len(rx) * P
        for s in list(range(1, 151, 7)) + [20, 30, 50, 100, 149]:
            for off in (10 * P, 40 * P, len(rx) * P - 12 * P, len(rx) * P - 2 * P):
                b = Bench().run(start)
                what = "RX frame, spacing %d, first byte %d cycles after SOF" % (s, off)
                b.run(end + 4 * s + 130 * P - b.t, ext_bits=rx, ext_start=start, pushes=spaced(start + off, s, hb))
                sof = b.first_low(start + 15 * P)     # after the RX frame's ACK slot is the lane's own SOF
                # the first low of the lane's own output is its ACK slot: look after the received frame ends
                sof = b.first_low(end)
                self.assertIsNotNone(sof, "no frame sent: " + what)
                b.check_state(self, self.CID, self.DATA, what)
                b.check_frame(self, sof, self.CID, self.DATA)

    def test_during_a_transmitted_frame(self):
        f1 = (0x123, bytes([1, 2, 3, 4]))
        w1 = wire(*f1)
        h1 = host_bytes(*f1)
        h2 = host_bytes(self.CID, self.DATA)
        # first byte at many points around the end of the frame: the prefetch starts with EOF bit 7 (about len - 3 bits)
        offs = [10 * P, 40 * P] + list(range(len(w1) * P - 14 * P, len(w1) * P + P, 17))
        for s in (1, 9, 20, 30, 45, 50, 75, 149):
            for off in offs:
                b = Bench().run(self.HUNT)
                what = "TX frame, spacing %d, first byte of frame 2 %d cycles after SOF 1" % (s, off)
                pushes = spaced(self.HUNT, 1, h1)
                sof1 = self.HUNT + len(h1) + 2 * P      # approximate: found below
                pushes += spaced(self.HUNT + off, s, h2)
                b.run(self.HUNT + len(w1) * P + 4 * s + 150 * P - b.t, pushes=pushes)
                sof1 = b.first_low(self.HUNT)
                self.assertIsNotNone(sof1, "no frame sent: " + what)
                b.check_frame(self, sof1, *f1)
                sof2 = b.first_low(sof1 + (len(w1) - 10) * P)
                self.assertIsNotNone(sof2, "second frame not sent: " + what)
                b.check_state(self, self.CID, self.DATA, what)
                b.check_frame(self, sof2, self.CID, self.DATA)


if __name__ == "__main__":
    unittest.main()
