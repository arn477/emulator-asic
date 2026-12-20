"""Golden model (sw/metronome/model.py) and the host-side protocol helpers against PUBLISHED known answers
(test/published_vectors.py: RevEng CRC catalogue, USB-IF CRC paper, a captured Ethernet frame with its FCS).
Nothing expected here was computed by this repository; see test/published_vectors.py for the sources."""
import asyncio
import os
import sys
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "test"))

from metronome.asm import assemble  # noqa: E402
from metronome.model import Cluster  # noqa: E402

import published_vectors as pv  # noqa: E402
from crc_unit_cases import bytes_program, check_catalogue, check_usb_if, crc_program  # noqa: E402
from models import usb_ls  # noqa: E402
from models.eth10 import append_fcs, eth_fcs  # noqa: E402


async def run_model(chunks, poly, init, src=None):
    words = assemble(src or crc_program(chunks, poly, init), timing=False).words
    c = Cluster()
    c.mem[0][:len(words)] = words
    L = c.lanes[0]
    for _ in range(200000):
        c.step(run=(1, 0, 0, 0), ins=(0, 0, 0, 0))
        if L.halted:
            break
    assert L.halted
    return L.r[1] | L.r[2] << 16


def run(coro):
    return asyncio.run(coro)


class Catalogue(unittest.TestCase):
    def test_catalogue(self):
        for name in pv.CATALOGUE:
            with self.subTest(name):
                run(check_catalogue(run_model, name))

    def test_usb_if_examples_through_the_model_crc_unit(self):
        run(check_usb_if(run_model))


class UsbHelpers(unittest.TestCase):
    """The USB host model (test/models/usb_ls.py) builds the packets the firmware is tested with."""

    def test_tokens(self):
        for (name, _inp, crc, pkt), (pid, v, ep) in zip(pv.USB_TOKENS, pv.USB_TOKEN_FIELDS):
            with self.subTest(name):
                if ep is None:                       # SOF: the 11 bits are the frame number
                    addr, ep = v & 0x7F, v >> 7
                else:
                    addr = v
                wire = "".join(map(str, usb_ls.packet_bits(usb_ls.token_packet(pid, addr, ep))))
                self.assertEqual(wire, pkt)
                self.assertEqual(f"{usb_ls.reverse_bits(usb_ls.crc5(addr, ep), 5):05b}"[::-1], crc)

    def test_data(self):
        for name, data, pid, _inp, crc, pkt in pv.USB_DATA:
            with self.subTest(name):
                wire = "".join(map(str, usb_ls.packet_bits(usb_ls.data_packet(pid, data))))
                self.assertEqual(wire, pkt)
                c = usb_ls.crc16(data)
                self.assertEqual("".join(f"{c >> i & 1}" for i in range(16)), crc)


class Ethernet(unittest.TestCase):
    def test_fcs_of_captured_frame(self):
        self.assertEqual(eth_fcs(pv.ETH_FRAME), pv.ETH_FCS_VALUE)
        self.assertEqual(append_fcs(pv.ETH_FRAME), pv.ETH_FRAME_WITH_FCS)
        self.assertEqual(zlib.crc32(pv.ETH_FRAME_WITH_FCS) ^ 0xFFFFFFFF, pv.CATALOGUE["CRC-32/ISO-HDLC"][7])

    def test_model_crc_unit_over_captured_frame(self):
        """Through the lane CRC unit exactly like fw/eth_rx.asm / eth_tx.asm: poly 0xEDB88320, init all ones."""
        reg = run(run_model(None, 0, 0, bytes_program(pv.ETH_FRAME, 0xEDB88320, 0xFFFFFFFF)))
        self.assertEqual(reg ^ 0xFFFFFFFF, pv.ETH_FCS_VALUE)
        reg = run(run_model(None, 0, 0, bytes_program(pv.ETH_FRAME_WITH_FCS, 0xEDB88320, 0xFFFFFFFF)))
        self.assertEqual(reg, pv.CATALOGUE["CRC-32/ISO-HDLC"][7])   # the catalogue's residue


if __name__ == "__main__":
    unittest.main()
