#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Control Metronome on a Basys 3 over the board's USB cable, and test it.

    python fpga/basys3/basys3.py                     find the port, run the self-test (no wires needed)
    python fpga/basys3/basys3.py --port COM5 -k can  one test on a given port

Needs pyserial (pip install pyserial). The self-test switches on the loopback inside the FPGA, so nothing has to be
connected to the Pmod headers. Exit code 0 only if every test passed.

As a library, with the pins on the Pmod headers:

    from basys3 import Board, SerialLink
    b = Board(SerialLink("COM5"))
    b.loopback(False)
    b.load_asm(0, "uart_tx.asm", BAUD=115200)
    b.route_out("uio0", 0, "d0")                      # Pmod JA pin 1
    b.run(0)
    b.send(0, b"hello")
"""
import argparse
import os
import random
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "sw"))
from metronome.asm import assemble  # noqa: E402

# Host registers (docs/ISA.md section 7). BOARD is answered by the FPGA, not by the chip.
ID, VERSION, RUN, LRST, FAULT, MEMLANE, MEMADRL, MEMDATA, SRC, STATE = 0, 1, 2, 3, 4, 8, 9, 0x0B, 0x0C, 0x0E
DATA, UIOCFG, UOCFG, INSEL, BOARD = 0x10, 0x20, 0x2A, 0x30, 0x7F
SLOTS = {"d0": 0, "d1": 1, "d2": 2, "d3": 3, "ck": 4}
BAUD = 1_000_000


class SerialLink:
    """The board's USB serial port."""

    def __init__(self, port=None):
        import serial
        from serial.tools import list_ports
        if port is None:
            found = [p.device for p in list_ports.comports() if p.vid == 0x0403]  # FTDI, as on the Basys 3
            if len(found) != 1:
                raise SystemExit(f"Board port not found automatically (candidates: {found}). Use --port.")
            port = found[0]
        self.ser = serial.Serial(port, BAUD, timeout=1)
        time.sleep(0.15)  # longer than the bridge's timeout, so it is waiting for a new command
        self.ser.reset_input_buffer()

    def transfer(self, tx, n_rx):
        self.ser.write(tx)
        rx = self.ser.read(n_rx)
        if len(rx) != n_rx:
            raise IOError(f"board sent {len(rx)} of {n_rx} bytes. Is the bitstream loaded?")
        return rx

    def sleep_us(self, us):
        time.sleep(us * 1e-6)


class Board:
    def __init__(self, link):
        self.link = link

    # registers
    def write(self, addr, *data):
        for i in range(0, len(data), 256):
            part = data[i:i + 256]
            if i and addr not in (MEMDATA,) and not DATA <= addr < UIOCFG:
                raise ValueError("more than 256 bytes only to MEMDATA or a FIFO")
            ack = self.link.transfer(bytes([0x80 | addr, len(part) & 0xFF, *part]), 1)
            if ack != b"\x06":
                raise IOError(f"bad acknowledge {ack.hex()}")

    def read(self, addr, n=1):
        out = b""
        while len(out) < n:
            k = min(256, n - len(out))
            out += self.link.transfer(bytes([addr, k & 0xFF]), k)
        return out

    def loopback(self, on):
        self.write(BOARD, int(on))

    # lanes
    def reset(self):
        """Stops and resets all lanes and disconnects all pins."""
        self.write(RUN, 0)
        self.write(LRST, 0xF)
        self.write(SRC, 0, 0)
        self.write(UIOCFG, *[0] * 8)
        self.write(UOCFG, *[0] * 6)
        self.write(INSEL, *[0] * 8)
        self.write(FAULT, 0xFF)
        self._insel = [0] * 16

    def run(self, *lanes):
        self.write(RUN, self.read(RUN)[0] | sum(1 << k for k in lanes))

    def stop(self, *lanes):
        mask = sum(1 << k for k in lanes)
        self.write(RUN, self.read(RUN)[0] & ~mask & 0xF)
        for _ in range(100):
            if (self.read(STATE)[0] >> 4) & mask == mask:
                return
        raise IOError("lane did not stop")

    def write_mem(self, lane, words, base=0):
        """The lane must be stopped."""
        self.write(MEMLANE, lane)
        self.write(MEMADRL, base & 0xFF, base >> 8)
        self.write(MEMDATA, *[b for w in words for b in (w & 0xFF, w >> 8)])

    def read_mem(self, lane, n, base=0):
        self.write(MEMLANE, lane)
        self.write(MEMADRL, base & 0xFF, base >> 8)
        raw = self.read(MEMDATA, 2 * n)
        return [raw[i] | raw[i + 1] << 8 for i in range(0, 2 * n, 2)]

    def load_asm(self, lane, name, **defines):
        path = name if os.path.exists(name) else os.path.join(ROOT, "fw", name)
        with open(path, encoding="utf-8") as f:
            prog = assemble(f.read(), defines=defines, filename=path)
        if any(t.kind == "violation" for t in prog.timing):
            raise ValueError(f"{name}: timing violation, see python -m metronome.asm --timing")
        self.stop(lane)
        self.write(LRST, 1 << lane)
        self.write_mem(lane, prog.words)

    # pins
    def route_out(self, pin, lane, slot, od=False):
        kind, i = pin[:-1], int(pin[-1])
        self.write(UIOCFG + i if kind == "uio" else UOCFG + i - 2, 0x80 | od << 6 | lane << 3 | SLOTS[slot])

    def route_in(self, lane, *pins):
        for k, pin in enumerate(pins):
            self._insel[4 * lane + k] = int(pin[-1]) if pin[:-1] == "uio" else 8 + int(pin[-1]) - 3
        s = self._insel[4 * lane:4 * lane + 4]
        self.write(INSEL + 2 * lane, s[0] | s[1] << 4, s[2] | s[3] << 4)

    # FIFOs
    def levels(self, lane):
        v = self.read(DATA + 4 * lane + 2)[0]
        return v & 15, v >> 4

    def send(self, lane, data, tag_last=False):
        data = list(data)
        plain = data[:-1] if tag_last else data
        tries = 0
        while plain:
            room = 8 - self.levels(lane)[0]
            if room:
                self.write(DATA + 4 * lane, *plain[:room])
                plain = plain[room:]
                tries = 0
            elif (tries := tries + 1) > 2000:
                raise IOError("the lane does not take its data")
        if tag_last:
            self.send_tagged(lane, data[-1])

    def send_tagged(self, lane, byte):
        while self.levels(lane)[0] == 8:
            pass
        self.write(DATA + 4 * lane + 1, byte)

    def recv(self, lane, n, timeout_us=200_000):
        out, waited = b"", 0
        while len(out) < n:
            have = min(self.levels(lane)[1], n - len(out))
            if have:
                out += self.read(DATA + 4 * lane, have)
            else:
                if waited >= timeout_us:
                    raise IOError(f"lane {lane}: {len(out)} of {n} bytes arrived: {out.hex()}")
                self.link.sleep_us(50)
                waited += 50
        return out

    def late(self):
        return self.read(FAULT)[0] & 0xF


# ---------------------------------------------------------------------------------------------------------------------
# Self-test. Every test starts from a reset chip with the loopback on. `b.quick` shortens the data for simulation.
# ---------------------------------------------------------------------------------------------------------------------

def check(got, want, what):
    if got != want:
        raise AssertionError(f"{what}: got {got!r}, expected {want!r}")


def rnd(seed, n):
    rng = random.Random(seed)
    return bytes(rng.randrange(256) for _ in range(n))


def test_registers(b):
    """Chip ID and register read-back"""
    check(b.read(ID, 2), b"\x4D\x01", "ID and version")
    for seed in range(2 if b.quick else 20):
        pat = rnd(seed, 8)
        b.write(INSEL, *pat)
        check(b.read(INSEL, 8), pat, "INSEL registers")


def test_memory(b):
    """All four lane memories, every bit"""
    n = 16 if b.quick else 512
    for lane in range(4):
        words = [random.Random(lane * 1000 + i).randrange(65536) for i in range(n)]
        for w in (words, [x ^ 0xFFFF for x in words]):
            b.write_mem(lane, w, 512 - n)
            check(b.read_mem(lane, n, 512 - n), w, f"lane {lane} memory")


def uart(b, tx, rx, pin, baud, data):
    b.load_asm(tx, "uart_tx.asm", BAUD=baud)
    b.load_asm(rx, "uart_rx.asm", BAUD=baud)
    b.route_out(pin, tx, "d0")
    b.route_in(rx, pin)
    b.run(tx)
    b.run(rx)
    for i in range(0, len(data), 8):
        b.send(tx, data[i:i + 8])
        check(b.recv(rx, len(data[i:i + 8])), data[i:i + 8], f"UART at {baud} baud")


def test_uart(b):
    """UART lane to UART lane, 115200 and 3 Mbaud"""
    for baud in (3_000_000,) if b.quick else (115_200, 3_000_000):
        uart(b, 0, 1, "uio0", baud, rnd(baud, 8 if b.quick else 64))


def test_spi(b):
    """SPI controller lane and SPI target lane, 1 and 2.5 MHz, both directions"""
    # Each lane alone is faster; lane to lane, both sets of input and output delays fall into half a clock.
    for hz in (2_500_000,) if b.quick else (1_000_000, 2_500_000):
        b.load_asm(0, "spi_ctrl.asm", SCK_HZ=hz)
        b.load_asm(1, "spi_target.asm")
        b.route_out("uio0", 0, "d0")
        b.route_out("uio1", 0, "d1")
        b.route_out("uio2", 0, "ck")
        b.route_out("uio3", 1, "d0")
        b.route_in(0, "uio3")
        b.route_in(1, "uio2", "uio0", "uio1")
        mosi, miso = rnd(1, 6), rnd(2, 6)
        # Lane to lane, the controller gives CS_n only 5 cycles before it samples MISO for the first time, and the
        # target needs longer than that to put bit 7 of its first reply byte on MISO (a real master gives it a CS_n
        # setup time; test/test_spi.py uses 200 ns). Until then MISO idles high, so a leading 0xFF/0x00 byte pair is
        # exchanged first: the target's 0xFF is read correctly whatever the race, and the data starts at byte 1.
        b.send(1, b"\xFF" + miso)
        b.run(1)
        b.run(0)
        b.send(0, b"\x00" + mosi, tag_last=True)
        got = b.recv(0, 7)
        check(got[:1], b"\xFF", f"SPI controller lead-in byte at {hz} Hz")
        check(got[1:], miso, f"SPI controller data at {hz} Hz")
        got = b.recv(1, 7)
        check(got[:1], b"\x00", f"SPI target lead-in byte at {hz} Hz")
        check(got[1:], mosi, f"SPI target data at {hz} Hz")


def i2c(b, *steps):
    for cmd, payload in steps:
        b.send_tagged(0, cmd)
        b.send(0, payload)


def test_i2c(b):
    """I2C controller lane writes and reads back an EEPROM lane"""
    tick = dict(TICK=31) if b.quick else dict(TICK=125)
    b.load_asm(0, "i2c_ctrl.asm", **tick)
    b.load_asm(1, "i2c_target.asm", ADDR=0x50)
    b.route_out("uio6", 0, "d0", od=True)
    b.route_out("uio7", 1, "d0", od=True)  # uio6 and uio7 are one open-drain wire in loopback
    b.route_out("uio5", 0, "ck", od=True)
    b.route_in(0, "uio6", "uio5")
    b.route_in(1, "uio5", "uio7")
    b.run(1)
    b.run(0)
    data = rnd(3, 4)
    start, stop, wr, rd = 1, 2, 0x80, 0x40
    i2c(b, (start, b""), (wr | 6, bytes([0xA0, 0x20]) + data), (stop, b""))
    check(b.recv(0, 1), b"\x06", "I2C write acknowledges")
    i2c(b, (start, b""), (wr | 2, b"\xA0\x20"), (start, b""), (wr | 1, b"\xA1"), (rd | 4, b""), (stop, b""))
    check(b.recv(0, 6), b"\x02\x01" + data, "I2C read")
    i2c(b, (start, b""), (wr | 1, b"\xA4"), (stop, b""))
    check(b.recv(0, 1), b"\x00", "I2C address with no device")


def test_ethernet(b):
    """10 Mbit Ethernet: one lane sends, two lanes receive"""
    b.load_asm(1, "eth_rx_buf.asm")
    b.load_asm(0, "eth_rx.asm")
    b.load_asm(2, "eth_tx.asm")
    b.route_out("uio0", 2, "d0")
    b.route_in(0, "uio0")
    b.write(SRC, 0x40)  # lane 1 is fed by lane 0
    b.run(1)
    b.run(0)
    b.run(2)
    for n in (60,) if b.quick else (60, 33, 400, 700):
        frame = rnd(n, n)
        want = frame + bytes(max(0, 60 - n))
        b.send(2, frame, tag_last=True)
        head = b.recv(1, 3)
        check(head, bytes([1, len(want) & 255, len(want) >> 8]), "Ethernet status and length")
        check(zlib.crc32(b.recv(1, len(want))), zlib.crc32(want), f"Ethernet frame of {n} bytes")


def can_setup(b, lanes, baud):
    for lane, pin in zip(lanes, ("uio6", "uio7")):  # one wire in loopback, 0 wins: a CAN bus
        b.load_asm(lane, "can.asm", BAUD=baud)
        b.route_out(pin, lane, "d0")
        b.route_in(lane, pin)
    b.run(*lanes)
    b.link.sleep_us(14 * 1_000_000 // baud + 10)


def can_frame(b, src, dst, ident, data):
    msg = bytes([ident >> 3, (ident & 7) << 5 | len(data)]) + data
    b.send(src, msg)
    check(b.recv(dst, len(msg) + 1), b"\x00" + msg, "CAN frame")
    check(b.recv(src, 1), b"\x10", "CAN frame acknowledged")


def test_can(b):
    """Two CAN nodes on one bus, frames both ways"""
    for baud in (1_000_000,) if b.quick else (125_000, 500_000, 1_000_000):
        can_setup(b, (0, 1), baud)
        can_frame(b, 0, 1, 0x123, rnd(4, 5))
        can_frame(b, 1, 0, 0x7FF, bytes(2) if b.quick else bytes(5))
        b.stop(0, 1)


def test_together(b):
    """UART and CAN at the same time on four lanes"""
    can_setup(b, (2, 3), 500_000)
    b.load_asm(0, "uart_tx.asm", BAUD=1_000_000)
    b.load_asm(1, "uart_rx.asm", BAUD=1_000_000)
    b.route_out("uio0", 0, "d0")
    b.route_in(1, "uio0")
    b.run(0)
    b.run(1)
    for i in range(1 if b.quick else 10):
        text, data = rnd(i, 8), rnd(50 + i, 3)
        msg = bytes([0x55, 0x40 | len(data)]) + data
        b.send(2, msg)
        b.send(0, text)
        check(b.recv(3, len(msg) + 1), b"\x00" + msg, "CAN frame next to a UART")
        check(b.recv(1, 8), text, "UART next to CAN")
        check(b.recv(2, 1), b"\x10", "CAN frame acknowledged")


TESTS = [test_registers, test_memory, test_uart, test_spi, test_i2c, test_ethernet, test_can, test_together]


def selftest(b, only="", quick=False, log=print):
    """Runs the tests. Returns the number of failures."""
    b.quick = quick
    failed = ran = 0
    for t in TESTS:
        if only not in t.__name__:
            continue
        ran += 1
        try:
            b.loopback(True)
            b.reset()
            t(b)
            check(b.late(), 0, "missed deadlines (LATE flags)")
            log(f"PASS {t.__name__[5:]:10} {t.__doc__}")
        except (AssertionError, IOError) as e:
            failed += 1
            log(f"FAIL {t.__name__[5:]:10} {e}")
    log(f"{ran} tests, {failed} failed")
    log("TESTBENCH_RESULT: " + ("PASS" if ran and not failed else "FAIL"))
    return failed if ran else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="serial port, for example COM5 or /dev/ttyUSB1")
    ap.add_argument("-k", default="", help="only tests whose name contains this")
    a = ap.parse_args()
    b = Board(SerialLink(a.port))
    failed = selftest(b, a.k)
    b.reset()
    b.loopback(False)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
