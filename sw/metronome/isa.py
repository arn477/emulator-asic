"""Shared encoding tables and the instruction decoder (normative: docs/ISA.md)."""

NOP_WORD = 0xE000
NWORDS = 512

# Opcodes, ir[15:12].  Names match the OP_* constants of src/isa.sv (lower case).
OPCODE = {
    "out": 0, "in": 1, "set": 2, "wait": 3, "br": 4, "jmp": 5, "djnz": 6, "ldi": 7,
    "ldih": 8, "addi": 9, "cmpi": 10, "alu": 11, "mem": 12, "sreg": 13, "misc": 14, "dly": 15,
}
# Jump kinds, ir[10:9] (JK_*).
JUMP_KIND = {"jmp": 0, "call": 1, "ret": 2, "jr": 3}
# Shift widths, ir[1:0] of IN/OUT (SW_*); "extra" is the stuff bit (OUT) / drop bit (IN).
SHIFT_W = {"1": 0, "2": 1, "4": 2, "extra": 3}
# Pin codings, ir[6:5] of IN/OUT (CODE_*).
CODE = {"raw": 0, "inv": 1, "nrzi": 2, "nrzm": 3}
# Lane states (ST_*), RTL only; docs/ISA.md section 3.
LANE_STATE = {"idle": 0, "fetch": 1, "exec": 2, "mem2": 3}

# Instruction formats, docs/ISA.md section 5: (opcode, mnemonic, bit [11], bits [10:0]).
INSN_FORMATS = (
    (0, "`OUT`", "S", "`side[10:9] c[8] r[7] code[6:5] p[4] slot[3:2] w[1:0]`"),
    (1, "`IN`", "S", "`side[10:9] c[8] r[7] code[6:5] 0[4] slot[3:2] w[1:0]`"),
    (2, "`SETP`/`SETE`", "S", "`e[10] mask[9:5] val[4:0]`"),
    (3, "`WAIT`", "S", "`0[10:6] t[5] cond[4:0]`"),
    (4, "`BR`", "off[6]", "`off[5:0] -> [10:5], cond[4:0]` (signed 7-bit offset in [11:5])"),
    (5, "`JMP` group", "S", "`k[10:9] addr[8:0]`"),
    (6, "`DJNZ`", "S", "`rd[10:8] off[7:0]` (signed)"),
    (7, "`LDI`", "S", "`rd[10:8] imm[7:0]`"),
    (8, "`LDIH`", "S", "`rd[10:8] imm[7:0]`"),
    (9, "`ADDI`", "S", "`rd[10:8] imm[7:0]` (signed)"),
    (10, "`CMPI`", "S", "`rd[10:8] imm[7:0]` (zero-extended)"),
    (11, "`ALU`", "S", "`0[10] fn[9:6] rd[5:3] rs[2:0]`"),
    (12, "`LD`/`ST`", "S", "`st[10] rd[9:7] rs[6:4] imm[3:0]`"),
    (13, "`MFS`/`MTS`", "S", "`to[10] r[9:7] 0[6:4] sreg[3:0]`"),
    (14, "misc", "S", "`sub[10:8] arg[7:0]`"),
    (15, "`DLY`", "ignored", "`0[10:9] t[8] n[7:0]`"),
)

COND = {
    "al": 0, "z": 1, "c": 2, "bd": 3, "p0": 4, "p1": 5, "p2": 6, "p3": 7,
    "edge": 8, "txne": 9, "rxnf": 10, "oe": 11, "stf": 12, "evt": 13,
    "bit": 14, "tag": 15,
}
# Convenience aliases (value includes the invert bit).
COND_ALIASES = {"nz": 17, "nc": 18}
COND_NAME = {v: k for k, v in COND.items()}

SREG = {
    "period": 0, "frac": 1, "mode": 2, "crcl": 3, "crch": 4, "polyl": 5,
    "polyh": 6, "lr": 7, "osr": 8, "isr": 9, "now": 10, "pins": 11,
    "cnt": 12, "stat": 13,
}
SREG_NAME = {v: k for k, v in SREG.items()}

ALU_FN = ("mov", "add", "sub", "and", "or", "xor", "cmp", "tst", "shl", "shr",
          "shlb", "not", "swap", "rev")

PINS = ("d0", "d1", "d2", "d3", "ck")
CTL_NAMES = ("evt0", "evt1", "evt2", "evt3", "irq", "clr", "crcinit", "halt")
SYNC_FRACS = {(1, 4): 0, (1, 2): 1, (3, 4): 2, (1, 1): 3}
SYNC_FRAC_TEXT = {0: "1/4", 1: "1/2", 2: "3/4", 3: "1/1"}
SIDE_FROM_TEXT = {"0": 1, "1": 2, "t": 3}
SIDE_TEXT = {1: "0", 2: "1", 3: "t"}

MISC_KIND = {0: "nop", 1: "tgl", 2: "pull", 3: "push", 4: "pop", 5: "psh",
             6: "sync", 7: "ctl"}


def sext(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


class Insn:
    """Decoded instruction. `at` is true when the instruction waits for / consumes a tick
    (S bit set, or DLY.T)."""

    __slots__ = ("kind", "word", "at", "f")

    def __init__(self, kind, word, at, f):
        self.kind = kind
        self.word = word
        self.at = at
        self.f = f

    def __repr__(self):
        return "Insn(%s, 0x%04X, at=%s, %r)" % (self.kind, self.word, self.at, self.f)


def decode(w):
    w &= 0xFFFF
    op = w >> 12
    s = (w >> 11) & 1
    if op <= 1:
        f = dict(side=(w >> 9) & 3, c=(w >> 8) & 1, r=(w >> 7) & 1, code=(w >> 5) & 3,
                 p=(w >> 4) & 1, slot=(w >> 2) & 3, w=w & 3)
        return Insn("out" if op == 0 else "in", w, bool(s), f)
    if op == 2:
        return Insn("sete" if (w >> 10) & 1 else "setp", w, bool(s),
                    dict(mask=(w >> 5) & 31, val=w & 31))
    if op == 3:
        return Insn("wait", w, bool(s), dict(t=(w >> 5) & 1, cond=w & 31, hi=(w >> 6) & 31))
    if op == 4:
        return Insn("br", w, False, dict(off=sext(w >> 5, 7), cond=w & 31))
    if op == 5:
        k = (w >> 9) & 3
        return Insn(("jmp", "call", "ret", "jr")[k], w, bool(s), dict(addr=w & 511))
    if op == 6:
        return Insn("djnz", w, bool(s), dict(rd=(w >> 8) & 7, off=sext(w, 8)))
    if op in (7, 8, 10):
        return Insn(("ldi", "ldih", None, "cmpi")[op - 7] if op != 10 else "cmpi", w, bool(s),
                    dict(rd=(w >> 8) & 7, imm=w & 255))
    if op == 9:
        return Insn("addi", w, bool(s), dict(rd=(w >> 8) & 7, imm=sext(w, 8)))
    if op == 11:
        return Insn("alu", w, bool(s), dict(fn=(w >> 6) & 15, rd=(w >> 3) & 7, rs=w & 7,
                                            z=(w >> 10) & 1))
    if op == 12:
        return Insn("st" if (w >> 10) & 1 else "ld", w, bool(s),
                    dict(rd=(w >> 7) & 7, rs=(w >> 4) & 7, imm=w & 15))
    if op == 13:
        return Insn("mts" if (w >> 10) & 1 else "mfs", w, bool(s),
                    dict(r=(w >> 7) & 7, sreg=w & 15, z=(w >> 4) & 7))
    if op == 14:
        return Insn(MISC_KIND[(w >> 8) & 7], w, bool(s), dict(arg=w & 255))
    t = (w >> 8) & 1
    return Insn("dly", w, bool(t), dict(t=t, n=w & 255, z=(w >> 9) & 3, s=s))


def is_canonical(w):
    """True when the word has all 'unused' fields zero and no reserved code, i.e. when the
    assembler can produce it from text.  Derived directly from the tables in ISA.md."""
    i = decode(w)
    k, f = i.kind, i.f
    if k == "out":
        if f["w"] in (1, 2):
            return f["slot"] == 0 and f["p"] == 0 and f["c"] == 0 and f["r"] == 0 and f["code"] in (0, 1)
        return True
    if k == "in":
        if f["p"]:
            return False
        if f["w"] in (1, 2):
            return f["slot"] == 0 and f["c"] == 0 and f["r"] == 0 and f["code"] in (0, 1)
        return True
    if k == "wait":
        return f["hi"] == 0 and not (i.at and f["t"])
    if k == "ret":
        return f["addr"] == 0
    if k == "jr":
        return f["addr"] >> 3 == 0
    if k == "alu":
        return f["z"] == 0 and f["fn"] <= 13
    if k in ("mfs", "mts"):
        return f["z"] == 0
    a = f.get("arg")
    if k in ("nop", "pull"):
        return a == 0
    if k == "tgl":
        return a >> 5 == 0
    if k == "push":
        return a in (0, 1)
    if k in ("pop", "psh"):
        return a < 8
    if k == "sync":
        return (a & 0x7C) == 0 if a & 0x80 else True
    if k == "dly":
        return f["s"] == 0 and f["z"] == 0
    return True
