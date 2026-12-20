"""UART firmware tests: fw/uart_tx.asm, fw/uart_rx.asm, fw/uart_autobaud.asm against the independent UART models."""

import random

import cocotb
from cocotb.triggers import Timer

from harness import Chip, CLK_PS
from models.uart import UartRx, UartTx, uart_bits

CLK_HZ = 60_000_000
TX_PIN = "uo2"   # chip TXD
RX_PIN = "ui3"   # chip RXD


async def new_chip(dut):
    c = Chip(dut)
    await c.start()
    return c


async def fresh_lane(c):
    """Stops lane 0 and clears its state so several cases can share one simulation (and one clock)."""
    await c.stop(0)
    await c.reset_lanes(0)


def payload(seed, n):
    rng = random.Random(seed)
    return [rng.randrange(256) for _ in range(n)]


async def tx_case(c, baud, n, seed, tol_pct=4.0):
    await fresh_lane(c)
    await c.load_asm(0, "uart_tx.asm", BAUD=baud)
    await c.route_out(TX_PIN, 0, "d0")
    rx = UartRx(c, TX_PIN, baud, tol_pct=tol_pct)
    await c.run(0)
    data = payload(seed, n)
    await c.send(0, data)
    got = await rx.read(n, timeout_us=n * 12 * 1e6 / baud + 500)
    rx._task.cancel()
    c.dut._log.info(rx.report())
    assert got == data, f"TX {baud}: sent {data} got {got}"
    await c.check_no_late()
    await c.check_ran_lanes_known()


async def rx_start(c, fw, baud, ppm=0, jitter_ns=0, seed=1, **defines):
    await fresh_lane(c)
    await c.load_asm(0, fw, **defines)
    await c.route_in(0, i0=RX_PIN)
    tx = UartTx(c, RX_PIN, baud, ppm=ppm, jitter_ns=jitter_ns, seed=seed)
    await c.run(0)
    await c.cycles(100)
    return tx


async def rx_case(c, baud, n, seed, ppm=0, jitter_ns=0, gap_bits=0, track=0):
    tx = await rx_start(c, "uart_rx.asm", baud, ppm, jitter_ns, seed, BAUD=baud, TRACK=track)
    data = payload(seed, n)
    reader = cocotb.start_soon(c.recv_tagged(0, n, timeout_us=n * (10 + gap_bits) * 1e6 / baud + 500))
    await tx.send(data, gap_bits=gap_bits)
    got = await reader
    assert [b for _, b in got] == data, f"RX {baud} ppm {ppm} track {track}: sent {data} got {[b for _, b in got]}"
    assert all(t == 0 for t, _ in got), f"unexpected framing error tags {got}"
    await c.check_no_late()
    await c.check_ran_lanes_known()


# ------------------------------------------------------------------ TX

@cocotb.test()
async def test_tx_9600(dut):
    await tx_case(await new_chip(dut), 9600, 2, 1)


@cocotb.test()
async def test_tx_115200(dut):
    await tx_case(await new_chip(dut), 115200, 8, 2)


@cocotb.test()
async def test_tx_1M_3M(dut):
    c = await new_chip(dut)
    await tx_case(c, 1_000_000, 32, 3)
    await tx_case(c, 3_000_000, 32, 4)
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_tx_fast(dut):
    """Integer bit times of 4..6 cycles: 15, 12 and 10 Mbaud (statically proven path: stop bit -> start bit)."""
    c = await new_chip(dut)
    for baud, seed in ((10_000_000, 5), (12_000_000, 6), (15_000_000, 7)):
        await tx_case(c, baud, 16, seed)
    await c.check_ran_lanes_known()


# ------------------------------------------------------------------ RX

@cocotb.test()
async def test_rx_9600(dut):
    await rx_case(await new_chip(dut), 9600, 2, 11)


@cocotb.test()
async def test_rx_115200(dut):
    await rx_case(await new_chip(dut), 115200, 8, 12)


@cocotb.test()
async def test_rx_115200_ppm(dut):
    """+-2 % sender clock error and 400 ns of edge jitter, without and with edge tracking."""
    c = await new_chip(dut)
    for ppm, track in ((20000, 0), (-20000, 1)):
        await rx_case(c, 115200, 5, 13, ppm=ppm, jitter_ns=400, track=track)
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_rx_1M_3M(dut):
    c = await new_chip(dut)
    await rx_case(c, 1_000_000, 12, 14, gap_bits=2)
    for ppm, track in ((20000, 0), (-20000, 0), (20000, 1), (-20000, 1)):
        await rx_case(c, 1_000_000, 10, 16, ppm=ppm, jitter_ns=30, track=track, gap_bits=2)
    await rx_case(c, 3_000_000, 8, 15)
    await rx_case(c, 6_000_000, 6, 18)                 # fastest without edge tracking
    await rx_case(c, 7_500_000, 6, 19, track=1)        # fastest with it
    for ppm, track in ((20000, 1), (-20000, 1)):
        await rx_case(c, 3_000_000, 8, 17, ppm=ppm, jitter_ns=8, track=track)
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_rx_framing(dut):
    """Break and bad stop bits come out with tag 1, a glitch is ignored, the receiver resyncs on the next frame."""
    c = await new_chip(dut)
    baud = 115200
    tx = await rx_start(c, "uart_rx.asm", baud, BAUD=baud)
    bit_ps = int(1e12 / baud)
    await tx.send([0x3C])
    tx.chip.drive(RX_PIN, 0)             # 0.25 bit glitch on the idle line
    await Timer(bit_ps // 4, "ps")
    tx.chip.drive(RX_PIN, 1)
    await Timer(3 * bit_ps, "ps")
    await tx.send([0x96])
    await tx.send_break(12)              # 0x00 with the stop bit low
    await tx._bits(uart_bits(0xA5)[:-1] + [0, 1, 1])   # stop bit low for one bit, then idle
    await tx.send([0xC3, 0x01])
    got = await c.recv_tagged(0, 6)
    assert got == [(0, 0x3C), (0, 0x96), (1, 0x00), (1, 0xA5), (0, 0xC3), (0, 0x01)], got
    await c.check_no_late()
    await c.check_ran_lanes_known()


# ------------------------------------------------------------------ auto baud

async def autobaud_case(c, baud, n, seed, ppm=0, jitter_ns=0, pmin=20, track=0, gap_bits=0):
    tx = await rx_start(c, "uart_autobaud.asm", baud, ppm, jitter_ns, seed, PMIN=pmin, TRACK=track)
    data = payload(seed, n)
    reader = cocotb.start_soon(c.recv_tagged(0, 3 + n, timeout_us=(n + 4) * (12 + gap_bits) * 1e6 / baud + 500))
    await tx.send([0x55])
    await tx.send(data, gap_bits=gap_bits)
    got = await reader
    rep = [b for _, b in got[:3]]
    q = ((rep[1] << 8 | rep[0]) << 8) | rep[2]
    exp = 256 * 1e12 / baud / CLK_PS * (1 + ppm * 1e-6)
    tol = 40 + 1e-4 * exp
    c.dut._log.info(f"autobaud {baud}: measured {q / 256:.3f} cycles/bit, expected {exp / 256:.3f}")
    assert abs(q - exp) <= tol, f"autobaud {baud}: measured {q} expected {exp:.0f} (1/256 cycle units)"
    assert [t for t, _ in got] == [0] * (3 + n)
    assert [b for _, b in got[3:]] == data, f"autobaud {baud}: sent {data} got {got[3:]}"
    await c.check_no_late()
    await c.check_ran_lanes_known()


@cocotb.test()
async def test_autobaud(dut):
    c = await new_chip(dut)
    await autobaud_case(c, 50000, 2, 21)
    await autobaud_case(c, 115200, 5, 22)
    await autobaud_case(c, 1_000_000, 8, 23, ppm=15000, gap_bits=30)
    await autobaud_case(c, 3_000_000, 8, 24, ppm=15000, track=1, gap_bits=60)
    await c.check_ran_lanes_known()
