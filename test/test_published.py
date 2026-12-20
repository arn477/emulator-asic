"""Chip-level checks with PUBLISHED known answers (sources and verbatim values: test/published_vectors.py):
 - a real Ethernet frame captured with its FCS goes through the 10BASE-T receive and transmit firmware;
 - the USB-IF paper's DATA0/DATA1 packets (bit-exact, with their published CRC16) are accepted by the USB device
   firmware, and a copy with one flipped bit is not.
The bytes and CRCs here were not produced by anything in this repository."""

import cocotb
from cocotb.triggers import Timer

import published_vectors as pv
import test_ethernet as te
import test_usb as tu
from harness import Chip
from models.eth10 import Eth10Receiver, Eth10Transmitter
from models.usb_ls import OUT, STALL, token_packet


@cocotb.test()
async def test_eth_rx_captured_frame(dut):
    """Feed the captured frame byte for byte, FCS included, as a 10BASE-T transmitter: accepted, FCS good, payload equal."""
    c = await te.new_chip(dut)
    await te.setup_rx(c)
    tx = Eth10Transmitter(c, "ui3", "ui4")
    await tx.send(pv.ETH_FRAME_WITH_FCS, fcs=False)
    status, got = await te.rx_frame(c)
    assert status & 0xF == 1, f"status {status:#x} (bit 0 = CRC residue good)"
    assert got == pv.ETH_FRAME, "received bytes differ from the capture"
    # the same frame with one flipped bit in the FCS must be flagged
    bad = bytearray(pv.ETH_FRAME_WITH_FCS)
    bad[-1] ^= 0x01
    await tx.send(bytes(bad), fcs=False)
    status, got = await te.rx_frame(c)
    assert status & 1 == 0, f"corrupted FCS accepted (status {status:#x})"
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_eth_tx_captured_frame(dut):
    """Transmit the capture without its FCS: the wire must carry the published FCS bytes after the data."""
    c = await te.new_chip(dut)
    await te.setup_tx(c)
    rx = Eth10Receiver(c, "uo2", "uo3")
    got = await te.tx_frame(c, rx, pv.ETH_FRAME)
    assert got == pv.ETH_FRAME
    assert rx.last_frame_with_fcs == pv.ETH_FRAME_WITH_FCS, "bytes on the wire differ from the capture"
    assert rx.last_frame_with_fcs[-4:] == pv.ETH_FCS_BYTES
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_usb_published_data_packets(dut):
    """USB-IF paper, examples DATA0 00 01 02 03 and DATA1 23 45 67 89."""
    c, h = await tu.new_chip(dut)
    await tu.attach(c, h, 3)
    a = 3
    r = await h.setup(a, 0, bytes([0x40, 0x77, 0, 0, 0, 0, 0, 0]))    # unsupported request: ACK, then STALL for the data stage
    assert r.pid == tu.ACK
    for name, _data, _pid, _inp, _crc, pkt in pv.USB_DATA:
        payload_bits = pv.bits(pkt)[8:]                               # without SYNC
        await h._tx(token_packet(OUT, a, 0))
        await tu.tx_payload_bits(h, payload_bits)
        p = await h._rx()
        assert p.pid == STALL, f"{name}: published packet not answered (got {p.name})"
        # one flipped data bit (a CRC16 error): the device must stay silent
        bad = list(payload_bits)
        bad[10] ^= 1
        await h._tx(token_packet(OUT, a, 0))
        await tu.tx_payload_bits(h, bad)
        await tu.silent(h, f"{name} with a bit error")
    await c.check_no_late()
    await c.check_ran_lanes_known()
