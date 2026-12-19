"""Host register map of the Metronome chip: the single source of truth (normative text: docs/ISA.md
section 7).  Used by test/harness.py and rendered into docs/ISA.md by gen_docs.py.  The RTL decode in
src/metronome_core.sv is checked against this file by sw/tests/test_parity.py.

A register (or family of `count` registers) lives at `addr + i * stride`.  `access` is "R", "W" or "RW".
`reset` is the value after reset.  `desc` is the text of the "Access" column of the documentation table;
`doc_name` / `doc_addr` override how the row is labelled, and `merge` folds the register into the row of
the previous one (two registers described together).
"""

from collections import namedtuple

Reg = namedtuple("Reg", "name addr access reset desc count stride doc_name doc_addr merge")


def _r(name, addr, access, reset, desc, count=1, stride=1, doc_name=None, doc_addr=None, merge=False):
    return Reg(name, addr, access, reset, desc, count, stride, doc_name, doc_addr, merge)


ID_VALUE = 0x4D
VERSION_VALUE = 0x01

REGS = (
    _r("ID", 0x00, "R", ID_VALUE, "R: 0x4D"),
    _r("VERSION", 0x01, "R", VERSION_VALUE, "R: 0x01"),
    _r("RUN", 0x02, "RW", 0, "RW: `[3:0]` run per lane"),
    _r("LRST", 0x03, "W", 0, "W: `[3:0]` reset lanes (all lane state, both its FIFOs; not memory). Acts for one cycle, in "
       "which the lane executes nothing: no event, push or store reaches memory or another lane"),
    _r("FAULT", 0x04, "RW", 0, "R: `[3:0]` late, `[7:4]` host wrote to a full TX FIFO. Write 1 to clear"),
    _r("IRQ", 0x05, "RW", 0, "R: `[3:0]` irq. Write 1 to clear"),
    _r("EVT", 0x06, "RW", 0, "W: `[3:0]` set `evt`. R: `evt`"),
    _r("IRQEN", 0x07, "RW", 0, "RW: `[3:0]` enable irq, `[7:4]` enable \"RX FIFO not empty\""),
    _r("MEMLANE", 0x08, "RW", 0, "RW: `[1:0]`"),
    _r("MEMADRL", 0x09, "RW", 0, "RW: word address `[7:0]` / `[8]`. Writing either restarts at the low byte",
       doc_name="`MEMADRL` / `MEMADRH`", doc_addr="0x09 / 0x0A"),
    _r("MEMADRH", 0x0A, "RW", 0, "", merge=True),
    _r("MEMDATA", 0x0B, "RW", 0, "RW: low byte then high byte, then the address increments. Only valid while that "
       "lane is `IDLE`"),
    _r("SRC0", 0x0C, "RW", 0, "RW: lane 0 `[2:0]`, lane 1 `[6:4]` / lanes 2, 3. 0-3 = host, 4+k = lane k",
       doc_name="`SRC`", doc_addr="0x0C / 0x0D"),
    _r("SRC1", 0x0D, "RW", 0, "", merge=True),
    _r("STATE", 0x0E, "R", 0, "R: `[3:0]` halted, `[7:4]` idle"),
    _r("DATA", 0x10, "RW", 0, "W: push `{0, byte}` to TX FIFO n. R: pop RX FIFO n (0 if empty)",
       count=4, stride=4, doc_name="`DATA` n", doc_addr="0x10+4n"),
    _r("DATAT", 0x11, "RW", 0, "W: push `{1, byte}`. R: tag of the RX head entry in bit 0, without popping",
       count=4, stride=4, doc_name="`DATAT` n", doc_addr="0x11+4n"),
    _r("LEVEL", 0x12, "R", 0, "R: `[3:0]` TX level, `[7:4]` RX level",
       count=4, stride=4, doc_name="`LEVEL` n", doc_addr="0x12+4n"),
    _r("PC", 0x13, "R", 0, "R: `pc[7:0]`", count=4, stride=4, doc_name="`PC` n", doc_addr="0x13+4n"),
    _r("UIOCFG", 0x20, "RW", 0, "RW: output config of `uio[0..7]`", count=8, doc_addr="0x20-0x27"),
    _r("UOCFG", 0x2A, "RW", 0, "RW: output config of `uo[2..7]`", count=6, doc_addr="0x2A-0x2F"),
    _r("INSEL01", 0x30, "RW", 0, "RW: `in0` `[3:0]`, `in1` `[7:4]`", count=4, stride=2,
       doc_name="`INSEL` n", doc_addr="0x30+2n"),
    _r("INSEL23", 0x31, "RW", 0, "RW: `in2` `[3:0]`, `in3` `[7:4]`", count=4, stride=2,
       doc_name="`INSEL` n", doc_addr="0x31+2n"),
)

BY_NAME = {r.name: r for r in REGS}


def addrs(name):
    """All addresses of a register or family, in index order."""
    r = BY_NAME[name]
    return [r.addr + i * r.stride for i in range(r.count)]


def addr(name, n=0):
    """Address of register `name` (instance `n` of a family)."""
    r = BY_NAME[name]
    if not 0 <= n < r.count:
        raise IndexError("%s has %d instances" % (name, r.count))
    return r.addr + n * r.stride


def all_addrs():
    """{address: (register name, instance)} over the whole map; raises on overlap."""
    m = {}
    for r in REGS:
        for i, a in enumerate(addrs(r.name)):
            if a in m:
                raise ValueError("address 0x%02X used twice" % a)
            m[a] = (r.name, i)
    return m
