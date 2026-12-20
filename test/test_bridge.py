"""Lane-to-lane demos with no host involvement per byte: UART -> SPI bridge (lane link, SRC register) and the
UART-match -> `ctl evt3` -> timed pulse trigger generator."""
import random

import cocotb
from cocotb.triggers import Timer

from harness import Chip, R_SRC0, CLK_PS, CLK_PER_US
from models.spi import SpiTarget
from models.uart import UartTx, _now_ps

CYC_NS = CLK_PS / 1000.0


async def watch(c, pin, log):
    while True:
        await c.pin_change(pin)
        log.append((_now_ps(), c.pin(pin)))


async def bridge(dut, baud, sck_hz, n, seed):
    c = Chip(dut)
    await c.start()
    uart = UartTx(c, "ui3", baud)  # idle high before the lanes start (ui pins are pulled low otherwise)
    await c.route_in(0, i0="ui3")
    await c.route_out("uio0", 1, "d0")   # MOSI
    await c.route_out("uio1", 1, "d1")   # CS_n
    await c.route_out("uio2", 1, "ck")   # SCK
    await c.write(R_SRC0, 0x40)          # lane 1's TX FIFO is fed by lane 0 (4 + lane number)
    spi = SpiTarget(c, "uio2", "uio0", "uio3", "uio1", mode=0, max_hz=sck_hz * 1.05)
    await c.load_asm(0, "bridge_uart_rx.asm", BAUD=baud)
    await c.load_asm(1, "bridge_spi_tx.asm", SCK_HZ=sck_hz)
    await c.run(0, 1)
    await c.cycles(100)
    cs_log = []
    cocotb.start_soon(watch(c, "uio1", cs_log))
    rng = random.Random(seed)
    data = [rng.randrange(256) for _ in range(n)]
    starts = []
    for b in data:
        starts.append(_now_ps())
        await uart.send(b)  # frames back to back (no gap)
    await Timer(30, "us")
    assert spi.rx_bytes == data, f"SPI got {spi.rx_bytes} expected {data}"
    assert [len(t) for t in spi.transactions] == [1] * n, "one CS_n pulse per byte"
    assert not spi.errors, spi.errors
    falls = [t for t, v in cs_log if v == 0]
    assert len(falls) == n
    # latency: centre of the last data bit (the earliest the byte is known) -> CS_n falling
    lat = [(f - (s + 8.5 * uart.bit_ps)) / 1000.0 for f, s in zip(falls, starts)]
    dut._log.info("BRIDGE %d baud, SCK %d Hz: %d bytes ok, last-data-bit -> CS_n fall: min %.0f ns max %.0f ns (%.1f..%.1f cycles)"
                  % (baud, sck_hz, n, min(lat), max(lat), min(lat) / CYC_NS, max(lat) / CYC_NS))
    assert max(lat) < 12 * CYC_NS, "bridge latency should be a handful of cycles"
    await c.check_no_late()
    await c.check_ran_lanes_known()
    return lat


@cocotb.test()
async def test_bridge_115200_1mhz(dut):
    await bridge(dut, 115200, 1_000_000, 24, 11)


@cocotb.test()
async def test_bridge_921600_4mhz(dut):
    await bridge(dut, 921600, 4_000_000, 24, 12)


async def trigger(dut, delay, width, baud, n, seed):
    c = Chip(dut)
    await c.start()
    uart = UartTx(c, "ui4", baud)
    await c.route_in(2, i0="ui4")
    await c.route_out("uo2", 3, "d0")
    await c.load_asm(2, "trigger_match.asm", BAUD=baud, MATCH=0x5A)
    await c.load_asm(3, "trigger_pulse.asm", DELAY=delay, WIDTH=width)
    await c.run(2, 3)
    await c.cycles(100)
    log = []
    cocotb.start_soon(watch(c, "uo2", log))
    rng = random.Random(seed)
    starts, expect = [], []
    for i in range(n):
        b = 0x5A if rng.random() < 0.4 else rng.choice([x for x in range(256) if x != 0x5A])
        await Timer(rng.randrange(0, 4 * CLK_PS), "ps")  # random phase against the chip clock
        t0 = _now_ps()
        await uart.send(b)
        if b == 0x5A:
            starts.append(t0)
        await Timer(20, "us")
    rises = [t for t, v in log if v == 1]
    falls = [t for t, v in log if v == 0]
    assert len(rises) == len(starts), f"{len(rises)} pulses for {len(starts)} matching bytes"
    assert len(falls) == len(rises)
    lat = [(r - s) / 1000.0 for r, s in zip(rises, starts)]
    wid = [(f - r) / 1000.0 for r, f in zip(rises, falls)]
    bit_ns = uart.bit_ps / 1000.0
    jitter = max(lat) - min(lat)
    dut._log.info("TRIGGER delay %d width %d: %d pulses, start edge -> pulse %.1f..%.1f ns (%.2f bit), jitter %.1f ns = %.2f cycles, width %.2f..%.2f ns"
                  % (delay, width, len(rises), min(lat), max(lat), min(lat) / bit_ns, jitter, jitter / CYC_NS, min(wid), max(wid)))
    assert all(abs(w - width * CYC_NS) < 0.05 for w in wid), f"pulse width must be exactly {width} cycles: {wid}"
    assert jitter <= 2 * CYC_NS, f"trigger-to-pulse jitter {jitter} ns"
    await c.check_no_late()
    await c.check_ran_lanes_known()
    return sum(lat) / len(lat)


MEANS = {}


@cocotb.test()
async def test_trigger_pulse(dut):
    MEANS[100] = await trigger(dut, 100, 12, 460800, 14, 21)


@cocotb.test()
async def test_trigger_long_delay(dut):
    """DELAY > 256 uses the djnz loop: the pulse moves by exactly the extra cycles (same byte stream as above)."""
    MEANS[700] = await trigger(dut, 700, 12, 460800, 14, 21)
    if 100 in MEANS:
        diff = (MEANS[700] - MEANS[100]) / CYC_NS
        dut._log.info("TRIGGER delay 100 -> 700: mean latency moved by %.2f cycles (expected 600)" % diff)
        assert abs(diff - 600) < 1.5
