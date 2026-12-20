"""Known-answer vectors taken from PUBLISHED sources, not derived by anything in this repository.

Why: the RTL, golden model, firmware, device models and tests were written with AI assistance (Claude), from one
spec that the authors planned, so a consistent misreading of a standard would pass every internal check. Everything
below was fetched from the cited location and is copied verbatim; if a check built on these values fails, do not "fix"
the value, find out which side is wrong from the standard. Users: sw/tests/test_published.py (golden model), test/blocks/lane/
test_published.py (RTL CRC unit), test/test_published.py (chip level), scripts/sigrok_check.py.
"""

# ---------------------------------------------------------------------------------------------------------------
# 1. RevEng CRC catalogue, https://reveng.sourceforge.io/crc-catalogue/all.htm (fetched 2026-12-19). Check value =
#    CRC of the ASCII string "123456789"; residue = register content after processing a message followed by its own
#    correct CRC (width=... entries copied verbatim):
#   width=5  poly=0x05  init=0x1f  refin=true  refout=true  xorout=0x1f  check=0x19  residue=0x06  name="CRC-5/USB"
#   width=8  poly=0x31  init=0x00  refin=true  refout=true  xorout=0x00  check=0xa1  residue=0x00  name="CRC-8/MAXIM-DOW"
#   width=15 poly=0x4599  init=0x0000  refin=false  refout=false  xorout=0x0000  check=0x059e  residue=0x0000  name="CRC-15/CAN"
#   width=16 poly=0x8005  init=0xffff  refin=true  refout=true  xorout=0xffff  check=0xb4c8  residue=0xb001  name="CRC-16/USB"
#   width=32 poly=0x04c11db7  init=0xffffffff  refin=true  refout=true  xorout=0xffffffff  check=0xcbf43926  residue=0xdebb20e3  name="CRC-32/ISO-HDLC"
CHECK_INPUT = b"123456789"
CATALOGUE = {  # name: (width, poly, init, refin, refout, xorout, check, residue)
    "CRC-5/USB": (5, 0x05, 0x1F, True, True, 0x1F, 0x19, 0x06),
    "CRC-8/MAXIM-DOW": (8, 0x31, 0x00, True, True, 0x00, 0xA1, 0x00),
    "CRC-15/CAN": (15, 0x4599, 0x0000, False, False, 0x0000, 0x059E, 0x0000),
    "CRC-16/USB": (16, 0x8005, 0xFFFF, True, True, 0xFFFF, 0xB4C8, 0xB001),
    "CRC-32/ISO-HDLC": (32, 0x04C11DB7, 0xFFFFFFFF, True, True, 0xFFFFFFFF, 0xCBF43926, 0xDEBB20E3),
}

# ---------------------------------------------------------------------------------------------------------------
# 2. USB-IF "Cyclic Redundancy Checks in USB", https://www.usb.org/sites/default/files/crcdes.pdf (pages 5-6, fetched
#    2026-12-19). "crc5/crc16 <nrz stream>" is the output of the paper's Perl programs; streams are in transmission
#    order (left to right), and the full NRZ packet is SYNC(00000001) PID PID-check payload CRC then the EOP "XX1".
#    (name, crc input bits, crc bits, packet bits without the EOP)
USB_TOKENS = [
    ("sof ts 710h",          "00001000111", "10100", "00000001101001010000100011110100"),
    ("setup addr 15 endp e", "10101000111", "10111", "00000001101101001010100011110111"),
    ("out addr 3a endp a",   "01011100101", "11100", "00000001100001110101110010111100"),
    ("in addr 70 endp 4",    "00001110010", "01110", "00000001100101100000111001001110"),
    ("sof ts 001",           "10000000000", "10111", "00000001101001011000000000010111"),
]
#    The paper's addr/endp/timestamp are hex; (pid, addr or timestamp, endp) for the token model:
USB_TOKEN_FIELDS = [(0x5, 0x710, None), (0xD, 0x15, 0xE), (0x1, 0x3A, 0xA), (0x9, 0x70, 0x4), (0x5, 0x001, None)]
#    DATA0 00 01 02 03 and DATA1 23 45 67 89 (bytes in hex): crc16 input, crc16, packet
USB_DATA = [
    ("data0 00 01 02 03", bytes([0x00, 0x01, 0x02, 0x03]), 0x3,
     "00000000100000000100000011000000", "1111011101011110",
     "0000000111000011000000001000000001000000110000001111011101011110"),
    ("data1 23 45 67 89", bytes([0x23, 0x45, 0x67, 0x89]), 0xB,
     "11000100101000101110011010010001", "0111000000111000",
     "0000000111010010110001001010001011100110100100010111000000111000"),
]

# ---------------------------------------------------------------------------------------------------------------
# 3. A real Ethernet frame captured with its FCS: github.com/jwbensley/Ethernet-CRC32, file P1.txt
#    (https://raw.githubusercontent.com/jwbensley/Ethernet-CRC32/master/P1.txt, fetched 2026-12-19); the README of that
#    repository prints "Calculated CRC: 0x86b44ce6, Frame FCS: 0x86b44ce6". Bytes as on the wire, FCS last:
ETH_FRAME_HEX = (
    "08 00 27 27 1a d5 52 54 00 12 35 02 08 00 45 00 00 54 1e 49 40 00 40 01 04 50 0a 00 02 02 0a 00 02 0f 00 00 59 d6 "
    "0f af 00 01 fd b5 f5 5a 00 00 00 00 e1 95 03 00 00 00 00 00 10 11 12 13 14 15 16 17 18 19 1a 1b 1c 1d 1e 1f 20 21 "
    "22 23 24 25 26 27 28 29 2a 2b 2c 2d 2e 2f 30 31 32 33 34 35 36 37 e6 4c b4 86")
ETH_FRAME_WITH_FCS = bytes.fromhex(ETH_FRAME_HEX.replace(" ", ""))
ETH_FRAME = ETH_FRAME_WITH_FCS[:-4]
ETH_FCS_BYTES = bytes.fromhex("e64cb486")   # the last four bytes of the capture
ETH_FCS_VALUE = 0x86B44CE6                    # "Frame FCS: 0x86b44ce6" (little-endian reading of the bytes above)


def bits(s):
    return [int(c) for c in s]
