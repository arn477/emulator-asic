"""Parity checks between the places that define the same thing.

    src/isa.sv          <->  sw/metronome/isa.py        (instruction encodings)
    docs/ISA.md tables  <->  sw/metronome/isa.py        (conditions, special registers, ALU, misc)
    src/metronome_core.sv <-> sw/metronome/regs.py      (host register decode)
    docs/ISA.md         <->  generated sections         (gen_docs.py)

Limitations: the SystemVerilog parsers are regexes, not a SV parser.  They understand exactly the
styles used today (`localparam logic [h:l] NAME = N'dV;`, `A_NAME:` case items, `h_addr == A_NAME`,
`h_addr[a:b] == N'bV` decode terms joined by `&&` or `!=`) and fail loudly ("parser found nothing")
instead of passing silently when the RTL is rewritten in another style; then extend the parser.  They do
not see data-path behaviour (which bits a register holds), only which addresses exist and whether they
are read and/or written.  Doc table parsers look only at the first two columns.
"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "sw"))

from metronome import gen_docs, isa, regs  # noqa: E402

# Overridable so the mutation check can point the test at a modified copy of an RTL file.
ISA_SV = os.environ.get("PARITY_ISA_SV", os.path.join(ROOT, "src", "isa.sv"))
CORE_SV = os.environ.get("PARITY_CORE_SV", os.path.join(ROOT, "src", "metronome_core.sv"))
ISA_MD = os.path.join(ROOT, "docs", "ISA.md")


def read(p):
    with open(p) as f:
        return f.read()


def strip_sv_comments(t):
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", t, flags=re.S)


# ---------------------------------------------------------------- isa.sv <-> isa.py
# SV prefix -> (python table {lower-case name: value}, field width in bits)
SV_TABLES = {
    "OP_": (isa.OPCODE, 4),
    "JK_": (isa.JUMP_KIND, 2),
    "MS_": ({v: k for k, v in isa.MISC_KIND.items()}, 3),
    "FN_": ({n: i for i, n in enumerate(isa.ALU_FN)}, 4),
    "SR_": (isa.SREG, 4),
    "CC_": (isa.COND, 4),
    "SW_": (isa.SHIFT_W, 2),
    "CODE_": (isa.CODE, 2),
    "ST_": (isa.LANE_STATE, 2),
}
# Entries of isa.py that isa.sv deliberately does not name: the value-0 defaults that the RTL
# reaches through `default:` / absence of a bit, and conditions the RTL selects numerically.
SV_OMITTED = {
    "JK_": {"jmp"},                      # 0 is a plain jump
    "MS_": {"nop"},                      # 0 is NOP
    "FN_": {"mov"},                      # 0 is MOV
    "CC_": set(isa.COND) - {"evt"},      # only the event flag is named in the RTL
    "SW_": {"1"},                        # 0 is one bit
    "CODE_": {"nrzm"},                   # lane_bitio.sv reaches NRZ-M through `default:`
}


def parse_isa_sv(text):
    pat = re.compile(r"localparam\s+logic\s*\[(\d+):0\]\s+(\w+)\s*=\s*(\d+)'d(\d+)\s*;")
    return [(m.group(2), int(m.group(1)) + 1, int(m.group(3)), int(m.group(4)))
            for m in pat.finditer(strip_sv_comments(text))]


class IsaSvParity(unittest.TestCase):
    def test_every_sv_constant_matches_python(self):
        consts = parse_isa_sv(read(ISA_SV))
        self.assertGreater(len(consts), 50, "parser found too few localparams in isa.sv")
        seen = {p: set() for p in SV_TABLES}
        for name, decl_w, lit_w, val in consts:
            prefix = next((p for p in SV_TABLES if name.startswith(p)), None)
            self.assertIsNotNone(prefix, "%s in isa.sv has no entry in SV_TABLES (add a table to isa.py)" % name)
            table, width = SV_TABLES[prefix]
            key = name[len(prefix):].lower()
            self.assertIn(key, table, "%s exists in isa.sv but not in isa.py" % name)
            self.assertEqual(val, table[key], "%s: isa.sv=%d isa.py=%d" % (name, val, table[key]))
            self.assertEqual(decl_w, width, "%s declared %d bits wide, expected %d" % (name, decl_w, width))
            self.assertEqual(lit_w, decl_w, "%s literal width differs from declaration" % name)
            seen[prefix].add(key)
        for prefix, (table, _) in SV_TABLES.items():
            missing = set(table) - seen[prefix] - SV_OMITTED.get(prefix, set())
            self.assertFalse(missing, "isa.py has %s%s not in isa.sv (add it, or list it in SV_OMITTED)"
                             % (prefix, sorted(missing)))

    def test_python_tables_are_consistent(self):
        # reverse maps and tuples inside isa.py itself
        self.assertEqual(set(isa.OPCODE.values()), set(range(16)))
        self.assertEqual(isa.COND_NAME[isa.COND["evt"]], "evt")
        self.assertEqual(set(isa.MISC_KIND), set(range(8)))
        self.assertEqual(sorted(op for op, *_ in isa.INSN_FORMATS), list(range(16)))


# ---------------------------------------------------------------- docs/ISA.md hand-written tables
def doc_table(text, heading):
    """Rows (cells) of the first table after the line starting with `heading`."""
    i = text.index(heading)
    rows = []
    for line in text[i:].split("\n")[1:]:
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if not set(cells[0]) <= set("-"):
                rows.append(cells)
        elif rows:
            break
    return rows[1:]  # drop header


def numbers(spec):
    """'7' -> [7]; '4-7' -> [4..7]; '3 / 4' -> [3, 4]; '14, 15' -> [14, 15]."""
    out = []
    for part in re.split(r"\s*[/,]\s*", spec):
        m = re.fullmatch(r"(\d+)-(\d+)", part)
        out += list(range(int(m.group(1)), int(m.group(2)) + 1)) if m else [int(part)]
    return out


def names(cell):
    """'`al`' -> ['al']; '`p0`-`p3`' -> ['p0'..'p3']; '`CRCL` / `CRCH`' -> both."""
    m = re.fullmatch(r"`(\w*?)(\d+)`-`\w*?(\d+)`", cell)
    if m:
        return [m.group(1) + str(i) for i in range(int(m.group(2)), int(m.group(3)) + 1)]
    return [n.lower() for n in re.findall(r"`(\w+)`", cell)]


def doc_map(rows):
    m = {}
    for r in rows:
        n = names(r[1])
        if not n:
            continue  # reserved rows
        nums = numbers(r[0])
        assert len(n) == len(nums), r
        m.update(zip(n, nums))
    return m


class DocTableParity(unittest.TestCase):
    def setUp(self):
        self.doc = read(ISA_MD)

    def test_conditions(self):
        got = doc_map(doc_table(self.doc, "### 5.1 Conditions"))
        self.assertEqual(got, isa.COND)

    def test_special_registers(self):
        got = doc_map(doc_table(self.doc, "### 5.2 Special registers"))
        self.assertEqual(got, isa.SREG)

    def test_alu_functions(self):
        i = self.doc.index("- `ALU` (all set")
        got = doc_map(doc_table(self.doc[i:], "- `ALU`"))
        self.assertEqual(got, {n: k for k, n in enumerate(isa.ALU_FN)})

    def test_misc_subopcodes(self):
        got = doc_map(doc_table(self.doc, "### 5.8 Misc"))
        self.assertEqual(got, {v: k for k, v in isa.MISC_KIND.items()})


# ---------------------------------------------------------------- metronome_core.sv <-> regs.py
SV_REG_NAME = {"SRC01": "SRC0", "SRC23": "SRC1"}  # RTL name -> regs.py name (all others identical)
# Decode signals of the register families: RTL signal -> regs.py family names it must cover
SV_FAMILIES = {"h_fifo": ("DATA", "DATAT", "LEVEL", "PC"), "h_uio_cfg": ("UIOCFG",),
               "h_uo_cfg": ("UOCFG",), "h_insel": ("INSEL01", "INSEL23")}


def sv_name(n):
    return SV_REG_NAME.get(n, n)


def parse_core(text):
    t = strip_sv_comments(text)
    addr = {sv_name(m.group(1)): int(m.group(2), 16)
            for m in re.finditer(r"localparam\s+logic\s*\[6:0\]\s+A_(\w+)\s*=\s*7'h([0-9A-Fa-f]+)\s*;", t)}
    # read: the `case (h_addr)` that drives h_rdata
    rd = re.search(r"case\s*\(h_addr\)(?:(?!endcase).)*?h_rdata(?:(?!endcase).)*?endcase", t, re.S)
    rd_text = rd.group(0) if rd else ""
    reads = {sv_name(n) for n in re.findall(r"\bA_(\w+)\s*:\s*h_rdata", rd_text)}
    # write: any use of A_x in a write context (the write case block or `h_wr && h_addr == A_x`)
    wr = re.search(r"if\s*\(h_wr\)\s*begin\s*case\s*\(h_addr\)(.*?)endcase", t, re.S)
    writes = {sv_name(n) for n in re.findall(r"\bA_(\w+)\s*:", wr.group(1))} if wr else set()
    writes |= {sv_name(n) for n in re.findall(r"\bh_wr\s*&&\s*\(?\s*h_addr\s*==\s*A_(\w+)", t)}
    # families: decode terms `h_addr[a:b] ==/!= N'bV` / `N'dV`
    fam = {}
    for sig in SV_FAMILIES:
        m = re.search(r"assign\s+%s\s*=\s*([^;]*);" % sig, t)
        if not m:
            continue
        terms = re.findall(r"h_addr\[(\d+):(\d+)\]\s*(==|!=)\s*\d+'([bd])(\w+)", m.group(1))
        sel = set(range(128))
        for hi, lo, op, base, val in terms:
            v = int(val, 2 if base == "b" else 10)
            ok = {a for a in range(128) if ((a >> int(lo)) & ((1 << (int(hi) - int(lo) + 1)) - 1) == v) == (op == "==")}
            sel &= ok
        fam[sig] = sel if terms else set()
    fifo_w = re.search(r"h_strobe_fifo\s*=\s*h_wr\s*&&\s*h_fifo\s*&&\s*!h_addr\[1\]\s*;", t) is not None
    ids = {n: int(v, 16) for n, v in re.findall(r"A_(ID|VERSION):\s*h_rdata\s*=\s*8'h([0-9A-Fa-f]+)", t)}
    return addr, reads, writes, fam, fifo_w, ids


class CoreRegParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addr, cls.reads, cls.writes, cls.fam, cls.fifo_w, cls.ids = parse_core(read(CORE_SV))

    def test_parser_found_things(self):
        self.assertGreaterEqual(len(self.addr), 15)
        self.assertGreaterEqual(len(self.reads), 12)
        self.assertGreaterEqual(len(self.writes), 8)
        self.assertEqual(set(self.fam), set(SV_FAMILIES))

    def test_single_register_addresses(self):
        for n, a in self.addr.items():
            self.assertIn(n, regs.BY_NAME, "RTL register %s is not in regs.py" % n)
            r = regs.BY_NAME[n]
            self.assertEqual(r.count, 1, n)
            self.assertEqual(a, r.addr, "%s: RTL 0x%02X regs.py 0x%02X" % (n, a, r.addr))
        for r in regs.REGS:
            if r.count == 1:
                self.assertIn(r.name, self.addr, "regs.py register %s has no A_ localparam in the RTL" % r.name)

    def test_read_write_existence(self):
        for r in regs.REGS:
            if r.count != 1:
                continue
            self.assertEqual(r.name in self.reads, "R" in r.access, "%s: readable mismatch" % r.name)
            self.assertEqual(r.name in self.writes, "W" in r.access, "%s: writable mismatch" % r.name)

    def test_family_ranges(self):
        for sig, fams in SV_FAMILIES.items():
            want = set()
            for f in fams:
                want |= set(regs.addrs(f))
            if sig == "h_fifo":
                # the RTL decodes the whole 0x10-0x1F window; regs.py lists each of its 4 x 4 registers
                self.assertEqual(self.fam[sig], set(range(0x10, 0x20)))
                self.assertEqual(want, self.fam[sig], "regs.py does not tile the FIFO window")
            else:
                self.assertEqual(self.fam[sig], want, "%s decodes %s, regs.py has %s" % (
                    sig, sorted(map(hex, self.fam[sig])), sorted(map(hex, want))))

    def test_fifo_write_offsets(self):
        # RTL: strobe when !h_addr[1] (offsets 0 and 1 = DATA, DATAT)
        self.assertTrue(self.fifo_w, "h_strobe_fifo decode not found / changed")
        self.assertEqual({r.name for r in regs.REGS if r.addr in range(0x10, 0x14) and "W" in r.access},
                         {"DATA", "DATAT"})

    def test_constant_registers(self):
        self.assertEqual(self.ids, {"ID": regs.ID_VALUE, "VERSION": regs.VERSION_VALUE})
        self.assertEqual(regs.BY_NAME["ID"].reset, regs.ID_VALUE)

    def test_no_overlap(self):
        regs.all_addrs()


# ---------------------------------------------------------------- generated docs
class GeneratedDocs(unittest.TestCase):
    def test_generated_sections_up_to_date(self):
        text = read(ISA_MD)
        for name in gen_docs.SECTIONS:
            self.assertIn("<!-- BEGIN GENERATED: %s -->" % name, text)
            self.assertEqual(gen_docs.section(text, name), gen_docs.SECTIONS[name](),
                             "docs/ISA.md section '%s' is stale: run python3 sw/metronome/gen_docs.py" % name)


if __name__ == "__main__":
    unittest.main()
