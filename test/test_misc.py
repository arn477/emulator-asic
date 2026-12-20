"""Miscellaneous protocol firmware: fw/ps2_host.asm, fw/onewire.asm, fw/ws2812.asm against the
independent models in test/models/misc.py."""

import random

import cocotb

from harness import Chip
from models.misc import OneWireDevice, Ps2Device, Ws2812Strip, crc8_maxim, make_rom

LANE = 0


async def new_chip(dut):
    c = Chip(dut)
    await c.start()
    return c


# =============================================================== PS/2
PS2_HZ = 50000  # faster than a real keyboard (10..16.7 kHz) to keep the simulation short


async def ps2_setup(c, lane=LANE):
    await c.route_out("uio2", lane, "d1", od=True)  # CLK
    await c.route_out("uio3", lane, "d0", od=True)  # DATA
    await c.route_in(lane, i0="uio2", i1="uio3")
    dev = Ps2Device(c, "uio2", "uio3", freq_hz=PS2_HZ, gap_us=40)
    await c.load_asm(lane, "ps2_host.asm")
    await c.run(lane)
    return dev


@cocotb.test()
async def test_ps2_receive(dut):
    c = await new_chip(dut)
    dev = await ps2_setup(c)
    rng = random.Random(0x9522)
    data = [0x1C, 0xF0, rng.randrange(256)]
    task = cocotb.start_soon(dev.send(*data))
    got = await c.recv_tagged(LANE, len(data), timeout_us=3000)
    await task
    assert got == [(0, b) for b in data], got
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_ps2_send_command(dut):
    c = await new_chip(dut)
    dev = await ps2_setup(c)
    # host-to-device: Reset (0xFF); the keyboard answers ACK (0xFA) and self-test passed (0xAA)
    task = cocotb.start_soon(dev.handle_command())
    await c.send(LANE, [0xFF])
    got = await c.recv_tagged(LANE, 3, timeout_us=4000)
    assert await task == 0xFF
    assert got == [(1, 0x00), (0, 0xFA), (0, 0xAA)], got  # 0x00 tagged = sent and acknowledged
    assert dev.commands == [0xFF]
    await c.check_no_late()
    await c.check_ran_lanes_known()


# =============================================================== 1-Wire
async def ow_setup(c, lane=LANE, **defines):
    await c.route_out("uio4", lane, "d0", od=True)
    await c.route_in(lane, i0="uio4")
    rom = make_rom(0x28, bytes([0x5A, 0x11, 0xC3, 0x7E, 0x90, 0x02]))
    dev = OneWireDevice(c, "uio4", rom=rom)
    await c.load_asm(lane, "onewire.asm", **defines)
    await c.run(lane)
    return dev, rom


@cocotb.test()
async def test_onewire_rom_read(dut):
    c = await new_chip(dut)
    # read slots are shortened from 64 to 40 us (the model needs 30 us); write slots keep the standard timing
    dev, rom = await ow_setup(c, RSLOT_US=40)
    await c.send(LANE, [0x00])  # reset, presence
    assert await c.recv_tagged(LANE, 1, timeout_us=2000) == [(1, 1)]
    assert dev.resets == 1
    await c.send(LANE, [0x01, 1, 0x33])  # write 1 byte: READ ROM
    await c.send(LANE, [0x02, 8])  # read 8 bytes
    got = await c.recv_tagged(LANE, 8, timeout_us=6000)
    data = bytes(b for _, b in got)
    assert [t for t, _ in got] == [0] * 7 + [1], got
    assert data == rom, f"ROM {data.hex()} expected {rom.hex()}"
    assert crc8_maxim(data) == 0, "CRC8 of the 64 bit ROM code must be 0"
    assert crc8_maxim(data[:7]) == data[7]
    assert dev.core.log[0] == ("rom", 0x33), dev.core.log
    await c.check_no_late()
    await c.check_ran_lanes_known()


# =============================================================== WS2812
@cocotb.test()
async def test_ws2812(dut):
    c = await new_chip(dut)
    rng = random.Random(0x2812)
    await c.route_out("uo2", LANE, "d0")
    strip = Ws2812Strip(c, "uo2")
    await c.load_asm(LANE, "ws2812.asm")
    await c.run(LANE)
    for n in (1, 5, 3):
        leds = [tuple(rng.randrange(256) for _ in range(3)) for _ in range(n)]
        await c.send(LANE, [b for led in leds for b in led], tag_last=True)
        got = await strip.read(timeout_us=400)  # until the reset latch
        assert got == leds, f"{n} LEDs: {got} != {leds}"
    # exact bit times: T0H 400 ns, T1H 800 ns, period 1.25 us
    hi = [(strip.edges[i + 1][0] - strip.edges[i][0]) / 1000 for i in range(0, len(strip.edges) - 1, 2)
          if strip.edges[i][1] == 1]
    assert hi and all(abs(h - 400) < 1.5 or abs(h - 800) < 1.5 for h in hi), sorted(set(round(h) for h in hi))
    rises = [t for t, v in strip.edges if v == 1]
    per = [(b - a) / 1000 for a, b in zip(rises, rises[1:]) if (b - a) < 3000e3]
    assert all(abs(p - 1250) < 1.5 for p in per if p < 2000), sorted(set(round(p) for p in per))[:5]
    await c.check_no_late()
    await c.check_ran_lanes_known()
