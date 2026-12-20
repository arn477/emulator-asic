"""RTL CRC unit (src/lane.sv, lockstep with the golden model as in every block test) against PUBLISHED known answers:
RevEng CRC catalogue, USB-IF CRC paper and a captured Ethernet frame (sources: test/published_vectors.py).
The unit is configured the way the firmware does (reflected polynomial, init through MTS CRCL/CRCH)."""

import os
import sys

import cocotb

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))

import published_vectors as pv  # noqa: E402
from crc_unit_cases import bytes_program, check_catalogue, check_usb_if, crc_program  # noqa: E402
from lane_env import LaneEnv  # noqa: E402


def runner(e):
    async def run(chunks, poly, init):
        await e.load(crc_program(chunks, poly, init))
        await e.run_to_halt(max_cycles=20000)
        return e.reg(1) | e.reg(2) << 16
    return run


@cocotb.test()
async def test_catalogue_check_and_residue(dut):
    """CRC-5/USB, CRC-8/MAXIM-DOW, CRC-15/CAN, CRC-16/USB, CRC-32/ISO-HDLC: published check value and residue."""
    e = LaneEnv(dut)
    await e.start()
    for name in pv.CATALOGUE:
        await check_catalogue(runner(e), name)
        dut._log.info("%s: check and residue match the catalogue", name)


@cocotb.test()
async def test_usb_if_examples(dut):
    e = LaneEnv(dut)
    await e.start()
    await check_usb_if(runner(e))


@cocotb.test()
async def test_ethernet_captured_frame(dut):
    """A captured frame: FCS over the 98 bytes, and the residue over frame + FCS (what fw/eth_rx.asm tests)."""
    e = LaneEnv(dut)
    await e.start()
    await e.load(bytes_program(pv.ETH_FRAME, 0xEDB88320, 0xFFFFFFFF))
    await e.run_to_halt(max_cycles=60000)
    assert (e.reg(1) | e.reg(2) << 16) ^ 0xFFFFFFFF == pv.ETH_FCS_VALUE
    await e.load(bytes_program(pv.ETH_FRAME_WITH_FCS, 0xEDB88320, 0xFFFFFFFF))
    await e.run_to_halt(max_cycles=60000)
    assert e.reg(1) | e.reg(2) << 16 == pv.CATALOGUE["CRC-32/ISO-HDLC"][7]
