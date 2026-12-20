"""Drives a CRC-unit implementation (golden model or RTL, through `run(chunks, poly, init) -> register`) with the
published CRC vectors of test/published_vectors.py and compares with the published answers. The unit is the lane's
reflected bit-serial register: reg = (reg >> 1) ^ (poly if (reg ^ bit) & 1 else 0), fed one logical bit per `out ..., crc`
(OSR bits LSB first), configured the way the firmware does (reflected polynomial, init loaded with MTS CRCL/CRCH).

The only code here is bit plumbing (reflection, byte order); every expected value comes from published_vectors.
"""

from published_vectors import CATALOGUE, CHECK_INPUT, USB_DATA, USB_TOKENS, bits


def rev(v, n):
    return int(f"{v:0{n}b}"[::-1], 2)


def chunks_of_bits(bs):
    return [(b, 1) for b in bs]


def msg_chunks(name, data):
    """Bytes as the unit has to see them: refin=true protocols send LSB first (the OSR order); CAN sends MSB first."""
    refin = CATALOGUE[name][3]
    return [(b if refin else rev(b, 8), 8) for b in data]


async def check_catalogue(run, name):
    """check value, then residue, for catalogue entry `name`. run is an async callable."""
    w, poly, init, refin, refout, xorout, check, residue = CATALOGUE[name]
    mask = (1 << w) - 1
    assert init in (0, mask) and xorout in (0, mask)   # so reflecting them changes nothing
    rpoly = rev(poly, w)
    msg = msg_chunks(name, CHECK_INPUT)
    reg = await run(msg, rpoly, init)
    out = (reg if refout else rev(reg, w)) ^ xorout
    assert out == check, f"{name}: check value {out:#x}, catalogue says {check:#x}"
    # residue: message followed by its own CRC, the CRC bits in the order the protocol sends them (register LSB first)
    crc_bits = [((reg ^ xorout) >> i) & 1 for i in range(w)]
    reg2 = await run(msg + chunks_of_bits(crc_bits), rpoly, init)
    # catalogue: register after the codeword, reflected if refout, before the final XOR. The unit's register is the
    # reflected form of the canonical shift register, so refout=true entries compare as they are.
    res = reg2 if refout else rev(reg2, w)
    assert res == residue, f"{name}: residue {res:#x}, catalogue says {residue:#x}"


async def check_usb_if(run):
    """USB-IF paper examples: CRC5 over the 11 token bits, CRC16 over the data bytes; the CRC is sent inverted, LSB of
    the register first."""
    rp5, rp16 = rev(CATALOGUE["CRC-5/USB"][1], 5), rev(CATALOGUE["CRC-16/USB"][1], 16)
    for name, inp, crc, _pkt in USB_TOKENS:
        reg = await run(chunks_of_bits(bits(inp)), rp5, 0x1F)
        got = "".join(str(((reg ^ 0x1F) >> i) & 1) for i in range(5))
        assert got == crc, f"USB-IF {name}: crc5 {got}, paper says {crc}"
    for name, data, _pid, inp, crc, _pkt in USB_DATA:
        reg = await run([(b, 8) for b in data], rp16, 0xFFFF)
        got = "".join(str(((reg ^ 0xFFFF) >> i) & 1) for i in range(16))
        assert "".join(f"{b:08b}"[::-1] for b in data) == inp, "paper's crc input is the LSB-first bit stream"
        assert got == crc, f"USB-IF {name}: crc16 {got}, paper says {crc}"


def bytes_program(data, poly, init):
    """Assembly: the unit configured as the Ethernet firmware does, fed `data` (bytes, LSB first) from lane memory."""
    s = [f"li r6, {poly & 0xFFFF}", "mts polyl, r6", f"li r6, {poly >> 16}", "mts polyh, r6",
         f"li r6, {init & 0xFFFF}", "mts crcl, r6", f"li r6, {init >> 16}", "mts crch, r6",
         "li r5, tab", f"li r3, {len(data)}",
         "nxt:", "  ld r0, [r5]", "  mts osr, r0", "  ldi r4, 8", "bit:", "  out d0, crc", "  djnz r4, bit",
         "  addi r5, 1", "  djnz r3, nxt",
         "mfs r1, crcl", "mfs r2, crch", "halt", "tab:"]
    s += [f"  .word {b}" for b in data]
    return "\n".join(s)


def crc_program(chunks, poly, init):
    """Assembly: configure the unit, send chunks [(value, nbits<=8)] LSB first through `out d0, crc`."""
    s = [f"li r6, {poly & 0xFFFF}", "mts polyl, r6", f"li r6, {poly >> 16}", "mts polyh, r6",
         f"li r6, {init & 0xFFFF}", "mts crcl, r6", f"li r6, {init >> 16}", "mts crch, r6"]
    for i, (v, n) in enumerate(chunks):
        s += [f"ldi r0, {v}", "mts osr, r0", f"ldi r4, {n}", f"b{i}:", "  out d0, crc", f"  djnz r4, b{i}"]
    s += ["mfs r1, crcl", "mfs r2, crch", "halt"]
    return "\n".join(s)
