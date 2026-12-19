"""Host interface tests (docs/ISA.md section 7): SPI registers, lane memory, FIFOs, lane reset, pin routing."""

import random

import cocotb

from harness import (Chip, R_EVT, R_FAULT, R_ID, R_IRQ, R_IRQEN, R_MEMADRH, R_MEMADRL, R_MEMDATA,
                     R_MEMLANE, R_RUN, R_SRC0, R_SRC1, R_STATE, R_UIOCFG, R_UOCFG, R_INSEL, R_VERSION,
                     r_data, r_datat, r_level, r_pc)

NOP = 0xE000
HALT = 0xE780  # CTL halt
POP_R0 = 0xE400
PSH_R0 = 0xE500
JMP0 = 0x5000
ECHO = [POP_R0, PSH_R0, JMP0]
SETE_ALL = 0x27FF  # SETE mask=1F val=1F


def setp(mask, val):
    return 0x2000 | (mask << 5) | val


async def new_chip(dut):
    c = Chip(dut)
    await c.start()
    return c


async def halt_prog_all(c):
    for lane in range(4):
        await c.load(lane, [HALT])


@cocotb.test()
async def test_id_version(dut):
    c = await new_chip(dut)
    assert await c.read(R_ID) == [0x4D]
    assert await c.read(R_VERSION) == [0x01]
    assert await c.read(R_ID, 3) == [0x4D, 0x01, 0x00], "auto-increment from ID, RUN resets to 0"
    await c.write(R_ID, 0x00, 0x00)  # read-only registers ignore writes
    assert await c.read(R_ID, 2) == [0x4D, 0x01]


@cocotb.test()
async def test_rw_registers(dut):
    c = await new_chip(dut)
    rng = random.Random(1234)
    # (addr, width mask)
    regs = [(R_IRQEN, 0xFF), (R_MEMLANE, 0x03), (R_MEMADRL, 0xFF), (R_MEMADRH, 0x01),
            (R_SRC0, 0x77), (R_SRC1, 0x77)]
    for addr, mask in regs:
        for v in (0xFF, 0xA5 ^ 0xFF, rng.randrange(256)):
            await c.write(addr, v)
            got = await c.read1(addr)
            assert got & mask == v & mask, f"reg 0x{addr:02X}: wrote 0x{v:02X} read 0x{got:02X}"
    await c.write(R_IRQEN, 0)
    await c.write(R_SRC0, 0)
    await c.write(R_SRC1, 0)

    # blocks of config registers, written and read with one auto-incrementing burst
    for base, n in ((R_UIOCFG, 8), (R_UOCFG, 6), (R_INSEL, 8)):
        vals = [rng.randrange(256) for _ in range(n)]
        await c.write(base, *vals)
        assert await c.read(base, n) == vals, f"config block 0x{base:02X}"
        await c.write(base, *([0] * n))

    # EVT: host sets, read returns evt (no lane consumes it)
    await c.write(R_EVT, 0x5)
    assert (await c.read1(R_EVT)) & 0xF == 0x5

    # RUN / STATE with halting lanes
    await halt_prog_all(c)
    await c.write(R_RUN, 0xFF)
    assert (await c.read1(R_RUN)) & 0xF == 0xF
    await c.cycles(100)
    st = await c.read1(R_STATE)
    assert st & 0xF == 0xF, f"all lanes halted, STATE=0x{st:02X}"
    assert st >> 4 == 0xF, f"halted lanes are idle, STATE=0x{st:02X}"
    await c.write(R_RUN, 0)
    assert (await c.read1(R_RUN)) & 0xF == 0


@cocotb.test()
async def test_memory(dut):
    c = await new_chip(dut)
    rng = random.Random(99)
    # lane 0: all 512 words; others: windows around the bank boundary (256) and the wrap points
    full = [rng.randrange(65536) for _ in range(512)]
    await c.load(0, full)
    windows = {1: [(0, 24), (240, 32), (488, 24)], 2: [(0, 40), (250, 12), (500, 12)],
               3: [(8, 16), (256, 16), (503, 9)]}
    expect = {}
    for lane, ws in windows.items():
        for base, n in ws:
            words = [rng.randrange(65536) for _ in range(n)]
            await c.load(lane, words, base)
            expect[(lane, base)] = words
    assert await c.read_mem(0, 512) == full, "lane 0 memory"
    for lane, ws in windows.items():
        for base, n in ws:
            assert await c.read_mem(lane, n, base) == expect[(lane, base)], f"lane {lane} @ {base}"
    # the lanes are independent: lane 0 was not touched by the writes to the others
    assert await c.read_mem(0, 16) == full[:16]


@cocotb.test()
async def test_memory_restart_rule(dut):
    c = await new_chip(dut)
    await c.load(0, [0x1111, 0xBEEF, 0x3333], base=4)
    await c.write(R_MEMLANE, 0)

    # write: one byte of a word, then rewriting the address (either half) restarts at the low byte,
    # so the stray byte is dropped and the next two bytes form word 5
    for restart in (lambda: c.write(R_MEMADRL, 5), lambda: c.write(R_MEMADRH, 0)):
        await c.write(R_MEMADRL, 5, 0)
        await c.write(R_MEMDATA, 0xAA)  # half a word
        await restart()
        await c.write(R_MEMDATA, 0x11, 0x22)
        assert (await c.read_mem(0, 3, 4)) == [0x1111, 0x2211, 0x3333]
        await c.load(0, [0xBEEF], base=5)

    # read: after one byte of a word the address write restarts at the low byte
    await c.write(R_MEMLANE, 0)
    await c.write(R_MEMADRL, 4, 0)
    assert await c.read(R_MEMDATA, 2) == [0x11, 0x11]
    assert await c.read(R_MEMDATA, 1) == [0xEF]  # low byte of word 5
    await c.write(R_MEMADRH, 0)  # restart at the low byte of word 5
    assert await c.read(R_MEMDATA, 2) == [0xEF, 0xBE]
    assert await c.read(R_MEMDATA, 2) == [0x33, 0x33], "address incremented after two bytes"

    # word address wraps modulo 512
    await c.load(0, [0xCAFE, 0xF00D], base=511)
    await c.write(R_MEMADRL, 0xFF, 1)
    await c.write(R_MEMDATA, 0xCD, 0xAB, 0x34, 0x12)
    assert await c.read_mem(0, 1, 511) == [0xABCD]
    assert await c.read_mem(0, 1, 0) == [0x1234]


@cocotb.test()
async def test_auto_increment(dut):
    c = await new_chip(dut)
    # registers increment ...
    await c.write(R_IRQEN, 0x35, 0x02)  # IRQEN then MEMLANE
    assert await c.read(R_IRQEN, 2) == [0x35, 0x02]
    await c.write(R_IRQEN, 0)
    await c.write(R_MEMLANE, 0)
    await c.write(R_MEMADRL, 0x12, 0x01)
    assert await c.read(R_MEMADRL, 2) == [0x12, 0x01]
    # ... except MEMDATA and the FIFO windows 0x10-0x1F
    await c.write(R_MEMADRL, 0, 0)
    await c.write(R_MEMDATA, 1, 0, 2, 0, 3, 0)
    assert await c.read_mem(0, 3) == [1, 2, 3]
    await c.write(r_data(1), 0x10, 0x11, 0x12)  # three pushes to TX FIFO 1, none to FIFO 1's DATAT/LEVEL
    assert await c.read(r_level(1), 3) == [3, 3, 3], "LEVEL does not increment (and reads the same each time)"
    assert await c.read(r_level(0), 1) == [0]
    assert await c.read(r_level(2), 1) == [0]
    await c.reset_lanes(1)
    assert await c.read1(r_level(1)) == 0


@cocotb.test()
async def test_fifo_and_overflow(dut):
    c = await new_chip(dut)
    await c.load(1, ECHO)
    await c.reset_lanes(1)
    assert await c.read1(R_FAULT) == 0
    # push 8: level follows, nothing leaves because the lane is stopped
    for k in range(1, 9):
        await c.write(r_data(1), 0x40 + k)
        assert await c.tx_level(1) == k
    assert await c.read1(R_FAULT) == 0
    # the ninth push is lost and flagged (FAULT[7:4] bit for lane 1)
    await c.write(r_data(1), 0xEE)
    assert await c.tx_level(1) == 8
    assert await c.read1(R_FAULT) == 0x20, "host write to full TX FIFO of lane 1"
    await c.write(R_FAULT, 0x20)  # write 1 to clear
    assert await c.read1(R_FAULT) == 0
    # echo back through the lane: the first 8 pushes, in order
    await c.run(1)
    assert await c.recv(1, 8) == [0x41 + i for i in range(8)]
    assert await c.tx_level(1) == 0 and await c.rx_level(1) == 0
    await c.check_no_late()

    # RX FIFO is 8 deep too: the lane stalls on PSH when it is full
    await c.send(1, [1, 2, 3, 4, 5, 6, 7, 8])
    await c.cycles(300)
    assert await c.rx_level(1) == 8
    await c.send(1, [9, 10, 11, 12])
    await c.cycles(300)
    assert await c.rx_level(1) == 8, "RX FIFO stays full"
    assert await c.tx_level(1) == 3, "one extra byte popped into r0, lane stalled on PSH"
    got = await c.recv(1, 12)
    assert got == list(range(1, 13)), got

    # tags travel through
    await c.send(1, [0x10, 0x20, 0x30], tag_last=True)
    assert await c.recv_tagged(1, 3) == [(0, 0x10), (0, 0x20), (1, 0x30)]
    await c.check_no_late()


@cocotb.test()
async def test_lane_reset(dut):
    c = await new_chip(dut)
    await c.load(2, [NOP, NOP, NOP, HALT, 0x1234])
    await c.load(3, [HALT])
    await c.write(r_data(2), 1, 2, 3)
    await c.write(r_data(3), 7, 8)
    await c.run(2)
    await c.cycles(100)
    assert await c.read1(r_pc(2)) == 4, "pc points after the halt"
    assert (await c.read1(R_STATE)) & 0x4, "lane 2 halted"
    await c.stop(2)
    await c.reset_lanes(2)
    assert await c.read1(r_pc(2)) == 0
    assert (await c.read1(R_STATE)) & 0x4 == 0, "halted flag cleared by lane reset"
    assert await c.read1(r_level(2)) == 0, "FIFOs of lane 2 cleared"
    assert await c.read1(r_level(3)) == 2, "other lanes keep their FIFOs"
    assert await c.read_mem(2, 5) == [NOP, NOP, NOP, HALT, 0x1234], "memory survives lane reset"
    # a reset lane runs again from address 0
    await c.run(2)
    await c.cycles(100)
    assert await c.read1(r_pc(2)) == 4


@cocotb.test()
async def test_irq_pin(dut):
    c = await new_chip(dut)
    await c.load(0, [0xE790])  # CTL irq + halt
    assert c.pin("uo1") == 0
    await c.run(0)
    await c.cycles(100)
    assert (await c.read1(R_IRQ)) & 1 == 1
    assert c.pin("uo1") == 0, "masked"
    await c.write(R_IRQEN, 0x01)
    await c.cycles(10)
    assert c.pin("uo1") == 1
    await c.write(R_IRQ, 0x01)
    await c.cycles(10)
    assert c.pin("uo1") == 0 and (await c.read1(R_IRQ)) & 1 == 0
    # RX not empty source
    await c.write(R_IRQEN, 0x20)  # RX not empty, lane 1
    await c.load(1, [POP_R0, PSH_R0, HALT])
    await c.write(r_data(1), 0x55)
    await c.run(1)
    await c.cycles(100)
    assert c.pin("uo1") == 1, "lane 1 RX FIFO not empty"
    await c.recv(1, 1)
    await c.cycles(10)
    assert c.pin("uo1") == 0


@cocotb.test()
async def test_pin_routing_outputs(dut):
    c = await new_chip(dut)
    # lane 0: d0=1 d1=0 d2=1 d3=1 ck=0, all oe on except d3
    await c.load(0, [SETE_ALL, setp(0x1F, 0b01101), 0x2400 | (0x08 << 5) | 0x00, HALT])
    # lane 1: d0=0 d1=1 ck=1, oe all
    await c.load(1, [SETE_ALL, setp(0x1F, 0b10010), HALT])
    await c.route_out("uio3", 0, "d0")
    await c.route_out("uo4", 0, "d1")
    await c.route_out("uo5", 0, "d2")
    await c.route_out("uo6", 0, "d0", invert=True)
    await c.route_out("uio7", 0, "d2", invert=True)
    await c.route_out("uio1", 0, "d1", od=True)  # v = 0: pulls low
    await c.route_out("uio2", 0, "d0", od=True)  # v = 1: released
    await c.route_out("uio4", 0, 5)  # constant 0 with oe on
    await c.route_out("uio5", 0, "d3")  # oe[d3] = 0: not driven
    await c.route_out("uo3", 0, "d3")  # uo ignores oe
    await c.route_out("uo7", 0, "ck")
    await c.route_out("uio6", 1, "d1")
    await c.route_out("uio0", 1, "ck")
    await c.route_out("uo2", 1, "d0")
    c.set_pull("uio5", 0)
    c.set_pull("uio2", 0)
    await c.run(0, 1)
    await c.cycles(100)
    exp = {"uio3": 1, "uo4": 0, "uo5": 1, "uo6": 0, "uio7": 0, "uio1": 0, "uio2": 0, "uio4": 0,
           "uio5": 0, "uo3": 1, "uo7": 0, "uio6": 1, "uio0": 1, "uo2": 0}
    for pin, v in exp.items():
        assert c.pin(pin) == v, f"{pin}: expected {v}"
    # prove the open drain release and the unforced oe are real: flip the pulls
    c.set_pull("uio5", 1)
    c.set_pull("uio2", 1)
    assert c.pin("uio5") == 1 and c.pin("uio2") == 1
    c.set_pull("uio4", 1)
    assert c.pin("uio4") == 0, "constant 0 slot drives"
    # an unconfigured pin is released and uo pins are 0
    await c.write(R_UIOCFG + 3, 0)
    await c.write(R_UOCFG + 2, 0)  # uo4
    await c.cycles(10)
    assert c.pin("uio3") == 1 and c.pin("uo4") == 0
    c.set_pull("uio3", 0)
    assert c.pin("uio3") == 0


@cocotb.test()
async def test_pin_routing_inputs(dut):
    c = await new_chip(dut)
    # sample PINS into r0 and push it to the RX FIFO, then halt
    from metronome.asm import assemble  # lazily, only this test needs the assembler
    prog = assemble("mfs r0, pins\npsh r0\nhalt\n").words

    async def sample(lane, sources, levels):
        for pin, v in levels.items():
            c.drive(pin, v)
        await c.route_in(lane, *sources)
        await c.load(lane, prog)
        await c.reset_lanes(lane)
        await c.cycles(10)  # the pins pass a two-flop synchroniser
        await c.run(lane)
        got = (await c.recv(lane, 1))[0]
        await c.stop(lane)
        return got & 0xF

    assert await sample(0, ("ui3", "ui4", "1", "0"), {"ui3": 1, "ui4": 0}) == 0b0101
    assert await sample(0, ("uio2", "ui7", "0", "1"), {"uio2": 1, "ui7": 1}) == 0b1011
    assert await sample(2, ("ui5", "ui6", "uio7", "uio0"), {"ui5": 1, "ui6": 0, "uio7": 1, "uio0": 0}) == 0b0101
    # None keeps the previous routing of that input
    assert await sample(0, (None, None, None, None), {}) == 0b1011
