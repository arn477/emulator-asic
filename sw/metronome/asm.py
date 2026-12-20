"""Metronome assembler (syntax: docs/ASM.md, encodings: docs/ISA.md)."""

import argparse
import re
import sys

from . import isa
from .isa import NOP_WORD
from . import timing as _timing

MAXW = 512


class AsmError(Exception):
    def __init__(self, msg, filename="<asm>", line=0):
        super().__init__(msg)
        self.msg = msg
        self.filename = filename
        self.line = line

    def __str__(self):
        return "%s:%s: error: %s" % (self.filename, self.line, self.msg)


class _ExprError(Exception):
    pass


class _Undef(_ExprError):
    def __init__(self, name):
        super().__init__("undefined symbol '%s'" % name)
        self.name = name


# ---------------------------------------------------------------- expressions
_TOK = re.compile(r"\s*(?:(0[xX][0-9a-fA-F_]+|0[bB][01_]+|[0-9][0-9_]*)|([A-Za-z_][A-Za-z_0-9]*)"
                  r"|('(?:\\.|[^'\\])')|(<<|>>|[-+*/%&|^~()$]))")
_LEVELS = (("|",), ("^",), ("&",), ("<<", ">>"), ("+", "-"), ("*", "/", "%"))


def _tokenize(s):
    toks = []
    pos = 0
    s = s.rstrip()
    while pos < len(s):
        m = _TOK.match(s, pos)
        if not m:
            raise _ExprError("bad character '%s' in expression '%s'" % (s[pos:].strip()[:1], s))
        pos = m.end()
        if m.group(1):
            t = m.group(1).replace("_", "")
            try:
                toks.append(("n", int(t, 0) if not re.fullmatch(r"0[0-9]+", t) else int(t, 10)))
            except ValueError:
                raise _ExprError("bad number '%s'" % m.group(1))
        elif m.group(2):
            toks.append(("s", m.group(2)))
        elif m.group(3):
            c = m.group(3)[1:-1]
            if c.startswith("\\"):
                c = _unescape(c)
            toks.append(("n", ord(c[0])))
        else:
            toks.append(("o", m.group(4)))
    return toks


class _Parser:
    def __init__(self, toks, env, pc):
        self.t = toks
        self.i = 0
        self.env = env
        self.pc = pc

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def parse(self):
        if not self.t:
            raise _ExprError("empty expression")
        v = self.binary(0)
        if self.i != len(self.t):
            raise _ExprError("unexpected '%s' in expression" % (self.t[self.i][1],))
        return v

    def binary(self, lvl):
        if lvl == len(_LEVELS):
            return self.unary()
        v = self.binary(lvl + 1)
        while True:
            k, x = self.peek()
            if k != "o" or x not in _LEVELS[lvl]:
                return v
            self.i += 1
            r = self.binary(lvl + 1)
            if x == "|":
                v |= r
            elif x == "^":
                v ^= r
            elif x == "&":
                v &= r
            elif x in ("<<", ">>"):
                if r < 0 or r > 64:
                    raise _ExprError("shift count %d out of range" % r)
                v = v << r if x == "<<" else v >> r
            elif x == "+":
                v += r
            elif x == "-":
                v -= r
            elif x == "*":
                v *= r
            else:
                if r == 0:
                    raise _ExprError("division by zero")
                q = abs(v) // abs(r)
                if (v < 0) != (r < 0):
                    q = -q
                v = q if x == "/" else v - r * q

    def unary(self):
        k, x = self.peek()
        if k is None:
            raise _ExprError("unexpected end of expression")
        self.i += 1
        if k == "n":
            return x
        if k == "s":
            if x not in self.env:
                raise _Undef(x)
            return self.env[x]
        if x == "$":
            return self.pc
        if x == "-":
            return -self.unary()
        if x == "+":
            return self.unary()
        if x == "~":
            return ~self.unary()
        if x == "(":
            v = self.binary(0)
            if self.peek() != ("o", ")"):
                raise _ExprError("missing ')'")
            self.i += 1
            return v
        raise _ExprError("unexpected '%s' in expression" % x)


def evaluate(text, env=None, pc=0):
    """Evaluate a constant expression (no Python eval)."""
    return _Parser(_tokenize(text), env or {}, pc).parse()


_ESC = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "\\": "\\", '"': '"', "'": "'"}


def _unescape(s):
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            d = s[i + 1]
            if d == "x" and i + 3 < len(s) + 0 and re.fullmatch(r"[0-9a-fA-F]{2}", s[i + 2:i + 4]):
                out.append(chr(int(s[i + 2:i + 4], 16)))
                i += 4
                continue
            if d in _ESC:
                out.append(_ESC[d])
                i += 2
                continue
            raise _ExprError("bad escape '\\%s'" % d)
        out.append(c)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------- lexing
def _strip_comment(s):
    q = None
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if q:
            if ch == "\\":
                i += 2
                continue
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == ";" or s.startswith("//", i):
            return s[:i]
        i += 1
    return s


def _split_ops(s):
    s = s.strip()
    if not s:
        return []
    out, cur, depth, q, i = [], [], 0, None, 0
    while i < len(s):
        ch = s[i]
        if q:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(s):
                cur.append(s[i + 1])
                i += 2
                continue
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
            cur.append(ch)
        elif ch in "([":
            depth += 1
            cur.append(ch)
        elif ch in ")]":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur).strip())
    return out


_LABEL = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*:")
_MNEM = re.compile(r"(\.?[A-Za-z_][A-Za-z_0-9]*(?:\.[tT])?)(?=\s|,|$)")
_REG = re.compile(r"[rR]([0-7])$")


class _Stmt:
    __slots__ = ("line", "text", "labels", "at", "mnem", "rest", "addr", "size")

    def __init__(self, line, text):
        self.line = line
        self.text = text
        self.labels = []
        self.at = False
        self.mnem = None
        self.rest = ""
        self.addr = 0
        self.size = 0


_WIDE = ("out2", "out4", "in2", "in4")
_DIRECTIVES = (".equ", ".org", ".word", ".byte", ".period", ".slack_ok", ".targets", ".bound", ".no_stall")
_ALU_SET = set(isa.ALU_FN)
_SIMPLE = {"nop", "pull", "push", "pop", "psh", "sync", "ctl", "halt", "sev", "tgl", "ret", "jr",
           "jmp", "call", "djnz", "ldi", "ldih", "addi", "cmpi", "ld", "st", "mfs", "mts", "li", "lea",
           "dly", "dly.t", "wait", "wait.t", "br", "setp", "sete", "out", "in", "out2", "out4",
           "in2", "in4", "stuff", "drop"}


class Program:
    def __init__(self):
        self.words = []
        self.labels = {}
        self.symbols = {}
        self.timing = []
        self.assumptions = []
        self.notes = []
        self.warnings = []     # [(addr, text)] from the checker beyond per-@ results
        self.filename = "<asm>"
        self.src = {}
        self.label_at = {}

    def hex(self):
        return "".join("%04x\n" % w for w in self.words)

    def listing(self):
        out = []
        for a, w in enumerate(self.words):
            for lb in self.label_at.get(a, ()):
                out.append("        %s:" % lb)
            ln, text = self.src.get(a, (None, "(nop fill)"))
            out.append("%03X  %04X  %s" % (a, w, text))
        return "\n".join(out) + ("\n" if out else "")

    def timing_report(self):
        out = []
        for e in self.timing:
            sl = "-" if e.slack is None else str(e.slack)
            sup = " (suppressed)" if e.suppressed else ""
            out.append("%s:%s: addr 0x%03X  %-10s slack %s%s" % (self.filename, e.line, e.addr, e.kind, sl, sup))
            out.append("    path: " + e.path_text())
        for a in self.assumptions:
            out.append("assumption: " + a)
        for a in self.notes:
            out.append("note: " + a)
        return "\n".join(out) + ("\n" if out else "")

    def timing_diagnostics(self):
        """[(severity, text)] with severity 'error' (negative slack) or 'warning'."""
        res = []
        for e in self.timing:
            if e.suppressed or e.kind == "ok":
                continue
            loc = "%s:%s" % (self.filename, e.line)
            if e.kind == "violation":
                res.append(("error", "%s: timing: @ instruction at 0x%03X misses its deadline by %d cycle(s) "
                            "(slack %d); path %s" % (loc, e.addr, -e.slack, e.slack, e.path_text())))
            elif e.kind == "unbounded":
                res.append(("warning", "%s: timing: path to @ instruction at 0x%03X contains a loop with no "
                            "anchor (unbounded); path %s" % (loc, e.addr, e.path_text())))
            else:
                res.append(("warning", "%s: timing: @ instruction at 0x%03X is unanchored (reachable without a "
                            "preceding sync or @ instruction); path %s" % (loc, e.addr, e.path_text())))
        for a, text in self.warnings:
            res.append(("warning", "%s:%s: timing: %s" % (self.filename, self.src.get(a, (0,))[0], text)))
        return res

    def timing_summary(self):
        """One line: how many @ instructions were checked and which are not proven."""
        diags = self.timing_diagnostics()
        errs = sum(1 for s, _ in diags if s == "error")
        warns = sum(1 for s, _ in diags if s == "warning")
        n = len(self.timing)
        bad = sorted({e.addr for e in self.timing if not e.suppressed and e.kind != "ok"}
                     | {a for a, _ in self.warnings})
        line = "%s: timing: %d @ instruction(s) checked, %d error(s), %d warning(s)" % (self.filename, n, errs, warns)
        if bad:
            line += ": timing not proven for " + ", ".join("0x%03X" % a for a in bad)
        if self.assumptions:
            line += "; %d assumption(s) listed above" % len(self.assumptions)
        return line


class _Asm:
    def __init__(self, text, defines, filename):
        self.fn = filename
        self.text = text
        self.defines = dict(defines or {})
        self.syms = {}
        self.symline = {}
        self.stmts = []
        self.used = {}
        self.mem = {}
        self.src = {}
        self.period_at = {}
        self.slack_ok = set()
        self.no_stall = set()
        self.bounds = {}       # addr of br/djnz/jmp -> N (.bound)
        self.targets = {}      # addr of jr/ret -> [addresses] (.targets)
        self.code_ptrs = set() # code addresses materialised by lea / li / .word of a label
        self.data_addrs = set()
        self.label_names = {}

    def err(self, st, msg):
        return AsmError(msg, self.fn, st.line if hasattr(st, "line") else st)

    # ---- parsing
    def lex(self):
        for lineno, raw in enumerate(self.text.splitlines(), 1):
            t = _strip_comment(raw).strip()
            labels = []
            while True:
                m = _LABEL.match(t)
                if not m:
                    break
                labels.append(m.group(1))
                t = t[m.end():].strip()
            if not t and not labels:
                continue
            st = _Stmt(lineno, t)
            st.labels = labels
            if t:
                if t.startswith("@"):
                    st.at = True
                    t = t[1:].lstrip()
                m = _MNEM.match(t)
                if not m:
                    raise self.err(st, "cannot parse '%s'" % t)
                st.mnem = m.group(1).lower()
                st.rest = t[m.end():].strip()
                if st.at and st.mnem[0] == ".":
                    raise self.err(st, "'@' is not allowed on directive %s" % st.mnem)
            self.stmts.append(st)

    def ev(self, st, text, pc=None, strict=True):
        try:
            return evaluate(text, self.syms, st.addr if pc is None else pc)
        except _Undef as e:
            raise self.err(st, str(e))
        except _ExprError as e:
            raise self.err(st, str(e))

    def define(self, st, name, value):
        if name in self.symline and name not in self.defines:
            raise self.err(st, "duplicate symbol '%s' (first defined at %s:%d)" % (name, self.fn, self.symline[name]))
        self.syms[name] = value
        self.symline[name] = st.line

    def ops_of(self, st):
        rest = st.rest
        if st.mnem in _WIDE and rest.startswith(","):
            rest = rest[1:]
        ops = _split_ops(rest)
        if any(o == "" for o in ops):
            raise self.err(st, "empty operand")
        return ops

    def place(self, st, size):
        for a in range(st.addr, st.addr + size):
            if a >= MAXW:
                raise self.err(st, "program exceeds %d words (address 0x%03X)" % (MAXW, a))
            if a in self.used:
                raise self.err(st, "address 0x%03X already used by line %d" % (a, self.used[a]))
            self.used[a] = st.line
        st.size = size

    def pass1(self):
        for k, v in self.defines.items():
            self.syms[k] = int(v)
            self.symline[k] = 0
        addr = 0
        for st in self.stmts:
            st.addr = addr
            for lb in st.labels:
                if _REG.match(lb):
                    raise self.err(st, "label '%s' is a register name" % lb)
                self.define(st, lb, addr)
                self.label_names.setdefault(addr, []).append(lb)
            if st.mnem is None:
                continue
            m = st.mnem
            if m[0] == ".":
                if m not in _DIRECTIVES:
                    raise self.err(st, "unknown directive '%s'" % m)
                if m == ".equ":
                    mm = re.fullmatch(r"([A-Za-z_][A-Za-z_0-9]*)\s*,?\s*(.+)", st.rest)
                    if not mm:
                        raise self.err(st, ".equ needs: .equ NAME expr")
                    name = mm.group(1)
                    if name in self.defines:
                        continue
                    self.define(st, name, self.ev(st, mm.group(2)))
                elif m == ".org":
                    v = self.ev(st, st.rest)
                    if not 0 <= v < MAXW:
                        raise self.err(st, ".org address %d out of range 0..%d" % (v, MAXW - 1))
                    addr = v
                elif m == ".word":
                    ops = self.ops_of(st)
                    if not ops:
                        raise self.err(st, ".word needs at least one value")
                    st.addr = addr
                    self.place(st, len(ops))
                    addr += len(ops)
                elif m == ".byte":
                    ops = self.ops_of(st)
                    if not ops:
                        raise self.err(st, ".byte needs at least one value")
                    nb = sum(len(self.bytes_of_str(st, o)) if o[0] == '"' else 1 for o in ops)
                    size = (nb + 1) // 2
                    self.place(st, size)
                    addr += size
                continue
            if m in _SIMPLE or m in _ALU_SET:
                size = 1
                if m == "lea":
                    size = 2
                elif m == "li":
                    ops = self.ops_of(st)
                    size = 2
                    if len(ops) == 2:
                        try:
                            v = evaluate(ops[1], self.syms, addr)
                            if 0 <= v <= 255:
                                size = 1
                        except _ExprError:
                            pass
                self.place(st, size)
                addr += size
            else:
                raise self.err(st, "unknown mnemonic '%s'" % m)

    def bytes_of_str(self, st, o):
        if len(o) < 2 or o[-1] != '"':
            raise self.err(st, "unterminated string")
        try:
            return _unescape(o[1:-1]).encode("utf-8")
        except _ExprError as e:
            raise self.err(st, str(e))

    # ---- helpers for operands
    def reg(self, st, s):
        m = _REG.match(s.strip())
        if not m:
            raise self.err(st, "expected register r0..r7, got '%s'" % s)
        return int(m.group(1))

    def imm(self, st, s, lo, hi, what="immediate"):
        v = self.ev(st, s)
        if not lo <= v <= hi:
            raise self.err(st, "%s %d out of range %d..%d" % (what, v, lo, hi))
        return v

    def need(self, st, ops, n, usage):
        if len(ops) != n:
            raise self.err(st, "%s takes %d operand(s): %s" % (st.mnem, n, usage))

    def noat(self, st):
        if st.at:
            raise self.err(st, "'@' is not allowed on %s" % st.mnem)

    def rel(self, st, target, lo, hi):
        # `$-n` before address n wraps (the pc is 9 bits), but an address past the end must not
        if not -128 <= target < MAXW:
            raise self.err(st, "%s target %d is not a program address (0..%d)" % (st.mnem, target, MAXW - 1))
        off = ((target - st.addr + 256) & 511) - 256
        if not lo <= off <= hi:
            raise self.err(st, "%s target 0x%X out of range (offset %d, allowed %d..%d)"
                           % (st.mnem, target, off, lo, hi))
        return off

    def cond(self, st, s):
        s = s.strip()
        inv = 0
        if s.startswith("!"):
            inv = 16
            s = s[1:].strip()
        k = s.lower()
        if k in isa.COND:
            v = isa.COND[k]
        elif k in isa.COND_ALIASES:
            v = isa.COND_ALIASES[k]
        else:
            raise self.err(st, "unknown condition '%s' (one of %s)" % (s, ", ".join(isa.COND)))
        return v ^ inv

    def slot(self, st, s, letter):
        m = re.fullmatch(letter + r"([0-3])", s.strip(), re.I)
        if not m:
            raise self.err(st, "expected pin %s0..%s3, got '%s'" % (letter, letter, s))
        return int(m.group(1))

    def opts(self, st, ops, isout, wide):
        allowed = {"side", "inv"} if wide else {"side", "crc", "run", "inv", "nrzi", "nrzm"} | ({"pair"} if isout else set())
        r = dict(side=0, c=0, r=0, code=0, p=0)
        seen = set()
        for o in ops:
            lo = o.strip().lower()
            m = re.fullmatch(r"side\s*=\s*(\S+)", lo)
            if m:
                key = "side"
                if m.group(1) not in isa.SIDE_FROM_TEXT:
                    raise self.err(st, "bad side value '%s' (use side=0, side=1 or side=t)" % m.group(1))
            else:
                key = lo
            if key not in allowed:
                raise self.err(st, "unknown or invalid option '%s' for %s (allowed: %s)"
                               % (o, st.mnem, ", ".join(sorted(allowed))))
            grp = "code" if key in ("inv", "nrzi", "nrzm") else key
            if grp in seen:
                raise self.err(st, "duplicate or conflicting option '%s'" % o)
            seen.add(grp)
            if key == "side":
                r["side"] = isa.SIDE_FROM_TEXT[m.group(1)]
            elif key == "crc":
                r["c"] = 1
            elif key == "run":
                r["r"] = 1
            elif key == "pair":
                r["p"] = 1
            else:
                r["code"] = {"inv": 1, "nrzi": 2, "nrzm": 3}[key]
        return r

    def io(self, st, ops, isout, w):
        if w in (1, 2):
            slot, rest = 0, ops
        else:
            if not ops:
                raise self.err(st, "%s needs a pin operand (%s0..%s3)" % (st.mnem, "d" if isout else "i", "d" if isout else "i"))
            slot, rest = self.slot(st, ops[0], "d" if isout else "i"), ops[1:]
        o = self.opts(st, rest, isout, w in (1, 2))
        return [((0 if isout else 1) << 12) | (int(st.at) << 11) | (o["side"] << 9) | (o["c"] << 8) | (o["r"] << 7)
                | (o["code"] << 5) | (o["p"] << 4) | (slot << 2) | w]

    def pinmask(self, st, ops, kind):
        pin = re.compile(r"(d[0-3]|ck)\s*=\s*(.+)$" if kind == "eq" else r"(d[0-3]|ck)$", re.I)
        mask = val = 0
        for o in ops:
            m = pin.match(o.strip())
            if not m:
                raise self.err(st, "bad pin operand '%s'" % o)
            b = 1 << isa.PINS.index(m.group(1).lower())
            if mask & b:
                raise self.err(st, "pin %s given twice" % m.group(1))
            mask |= b
            if kind == "eq":
                v = self.imm(st, m.group(2), 0, 1, "pin value")
                val |= b if v else 0
        return mask, val

    def setp(self, st, ops, e):
        if not ops:
            raise self.err(st, "%s needs operands" % st.mnem)
        if re.match(r"(d[0-3]|ck)\s*=", ops[0].strip(), re.I):
            mask, val = self.pinmask(st, ops, "eq")
        else:
            self.need(st, ops, 2, "%s mask, val" % st.mnem)
            mask = self.imm(st, ops[0], 0, 31, "mask")
            val = self.imm(st, ops[1], 0, 31, "value")
        return [(2 << 12) | (int(st.at) << 11) | (e << 10) | (mask << 5) | val]

    # ---- encoding
    def encode(self, st):
        m = st.mnem
        ops = self.ops_of(st)
        S = int(st.at)
        base = lambda op: (op << 12) | (S << 11)
        if m == "out":
            return self.io(st, ops, True, 0)
        if m == "stuff":
            return self.io(st, ops, True, 3)
        if m == "out2":
            return self.io(st, ops, True, 1)
        if m == "out4":
            return self.io(st, ops, True, 2)
        if m == "in":
            return self.io(st, ops, False, 0)
        if m == "drop":
            return self.io(st, ops, False, 3)
        if m == "in2":
            return self.io(st, ops, False, 1)
        if m == "in4":
            return self.io(st, ops, False, 2)
        if m == "setp":
            return self.setp(st, ops, 0)
        if m == "sete":
            return self.setp(st, ops, 1)
        if m == "tgl":
            if not ops:
                raise self.err(st, "tgl needs a pin list or mask")
            if re.match(r"(d[0-3]|ck)$", ops[0].strip(), re.I):
                mask, _ = self.pinmask(st, ops, "bare")
            else:
                self.need(st, ops, 1, "tgl mask")
                mask = self.imm(st, ops[0], 0, 31, "mask")
            return [base(14) | (1 << 8) | mask]
        if m in ("wait", "wait.t"):
            self.need(st, ops, 1, "%s cond" % m)
            if m == "wait.t":
                self.noat(st)
            return [base(3) | ((m == "wait.t") << 5) | self.cond(st, ops[0])]
        if m == "br":
            self.noat(st)
            self.need(st, ops, 2, "br cond, label")
            c = self.cond(st, ops[0])
            off = self.rel(st, self.ev(st, ops[1]), -64, 63)
            return [(4 << 12) | ((off & 0x7F) << 5) | c]
        if m in ("jmp", "call"):
            self.need(st, ops, 1, "%s label" % m)
            a = self.ev(st, ops[0])
            if not 0 <= a < MAXW:
                raise self.err(st, "address %d out of range 0..%d" % (a, MAXW - 1))
            return [base(5) | ((m == "call") << 9) | a]
        if m == "ret":
            self.need(st, ops, 0, "no operands")
            return [base(5) | (2 << 9)]
        if m == "jr":
            self.need(st, ops, 1, "jr rN")
            return [base(5) | (3 << 9) | self.reg(st, ops[0])]
        if m == "djnz":
            self.need(st, ops, 2, "djnz rN, label")
            rd = self.reg(st, ops[0])
            off = self.rel(st, self.ev(st, ops[1]), -128, 127)
            return [base(6) | (rd << 8) | (off & 0xFF)]
        if m in ("ldi", "ldih", "addi", "cmpi"):
            self.need(st, ops, 2, "%s rN, imm" % m)
            rd = self.reg(st, ops[0])
            if m == "addi":
                v = self.imm(st, ops[1], -128, 127)
            else:
                v = self.imm(st, ops[1], 0, 255)
            op = {"ldi": 7, "ldih": 8, "addi": 9, "cmpi": 10}[m]
            return [base(op) | (rd << 8) | (v & 0xFF)]
        if m in ("li", "lea"):
            self.noat(st)
            self.need(st, ops, 2, "%s rN, value" % m)
            rd = self.reg(st, ops[0])
            v = self.ev(st, ops[1])
            if m == "lea":
                if not 0 <= v < MAXW:
                    raise self.err(st, "address %d out of range" % v)
            elif not -32768 <= v <= 65535:
                raise self.err(st, "value %d does not fit in 16 bits" % v)
            v &= 0xFFFF
            w = [(7 << 12) | (rd << 8) | (v & 0xFF)]
            if st.size == 2:
                w.append((8 << 12) | (rd << 8) | (v >> 8))
            elif v > 255:
                raise self.err(st, "internal: li value changed between passes")
            return w
        if m in _ALU_SET:
            if len(ops) == 1:
                ops = [ops[0], ops[0]]
            self.need(st, ops, 2, "%s rd, rs" % m)
            return [base(11) | (isa.ALU_FN.index(m) << 6) | (self.reg(st, ops[0]) << 3) | self.reg(st, ops[1])]
        if m in ("ld", "st"):
            self.need(st, ops, 2, "%s rd, [rs+imm]" % m)
            rd = self.reg(st, ops[0])
            mm = re.fullmatch(r"\[\s*([rR][0-7])\s*(?:\+\s*(.+?))?\s*\]", ops[1].strip())
            if not mm:
                raise self.err(st, "bad memory operand '%s' (expected [rN] or [rN+imm])" % ops[1])
            rs = self.reg(st, mm.group(1))
            off = self.imm(st, mm.group(2), 0, 15, "offset") if mm.group(2) else 0
            return [base(12) | ((m == "st") << 10) | (rd << 7) | (rs << 4) | off]
        if m in ("mfs", "mts"):
            self.need(st, ops, 2, "mfs rN, sreg / mts sreg, rN")
            rops, sops = (ops[0], ops[1]) if m == "mfs" else (ops[1], ops[0])
            r = self.reg(st, rops)
            k = sops.strip().lower()
            sr = isa.SREG[k] if k in isa.SREG else self.imm(st, sops, 0, 15, "special register")
            return [base(13) | ((m == "mts") << 10) | (r << 7) | sr]
        if m in ("nop", "pull"):
            self.need(st, ops, 0, "no operands")
            return [base(14) | ((0 if m == "nop" else 2) << 8)]
        if m == "push":
            arg = 0
            if ops:
                if len(ops) == 1 and ops[0].lower() == "tag":
                    arg = 1
                else:
                    raise self.err(st, "push takes no operand or 'tag'")
            return [base(14) | (3 << 8) | arg]
        if m in ("pop", "psh"):
            self.need(st, ops, 1, "%s rN" % m)
            return [base(14) | ((4 if m == "pop" else 5) << 8) | self.reg(st, ops[0])]
        if m == "sync":
            self.need(st, ops, 1, "sync cycles | 1/4 | 1/2 | 3/4 | 1/1")
            fm = re.fullmatch(r"([0-9]+)\s*/\s*([0-9]+)", ops[0].strip())
            if fm:
                key = (int(fm.group(1)), int(fm.group(2)))
                if key not in isa.SYNC_FRACS:
                    raise self.err(st, "unsupported sync fraction %d/%d (use 1/4, 1/2, 3/4 or 1/1)" % key)
                arg = 0x80 | isa.SYNC_FRACS[key]
            else:
                arg = self.imm(st, ops[0], 0, 127, "sync phase")
            return [base(14) | (6 << 8) | arg]
        if m == "ctl":
            arg = 0
            for o in ops:
                k = o.strip().lower()
                if k not in isa.CTL_NAMES:
                    raise self.err(st, "unknown ctl flag '%s' (one of %s)" % (o, ", ".join(isa.CTL_NAMES)))
                arg |= 1 << isa.CTL_NAMES.index(k)
            return [base(14) | (7 << 8) | arg]
        if m == "halt":
            self.need(st, ops, 0, "no operands")
            return [base(14) | (7 << 8) | 0x80]
        if m == "sev":
            self.need(st, ops, 1, "sev 0..3")
            return [base(14) | (7 << 8) | (1 << self.imm(st, ops[0], 0, 3, "lane"))]
        if m in ("dly", "dly.t"):
            self.noat(st)
            self.need(st, ops, 1, "%s n" % m)
            n = self.imm(st, ops[0], 0, 255, "delay")
            return [(15 << 12) | ((m == "dly.t") << 8) | n]
        raise self.err(st, "unknown mnemonic '%s'" % m)

    def emit(self, st, words, pending, period):
        for k, w in enumerate(words):
            a = st.addr + k
            self.mem[a] = w & 0xFFFF
            self.src[a] = (st.line, st.text if k == 0 else "")
            self.period_at[a] = period
        if pending:
            self.slack_ok.add(st.addr)

    def pass2(self):
        period = 0
        pending = False
        pend_targets = None
        pend_bound = None
        pend_nostall = False
        names = {n for ns in self.label_names.values() for n in ns}
        self.label_set = names
        for st in self.stmts:
            m = st.mnem
            if m is None:
                continue
            if pend_targets is not None and (m[0] == "." or m not in ("jr", "ret")):
                if m != ".slack_ok":
                    raise self.err(st, ".targets must be followed directly by a jr or ret")
            if pend_bound is not None and (m[0] == "." or m not in ("br", "djnz", "jmp")):
                if m != ".slack_ok":
                    raise self.err(st, ".bound must be followed directly by a br, djnz or jmp")
            if m == ".period":
                period = self.ev(st, st.rest)
                if period < 0:
                    raise self.err(st, ".period must be >= 0")
            elif m == ".slack_ok":
                pending = True
            elif m == ".no_stall":
                pend_nostall = True
            elif m == ".bound":
                pend_bound = self.ev(st, st.rest)
                if pend_bound < 0:
                    raise self.err(st, ".bound must be >= 0")
            elif m == ".targets":
                ops = self.ops_of(st)
                if not ops:
                    raise self.err(st, ".targets needs at least one label")
                pend_targets = [self.ev(st, o) & (MAXW - 1) for o in ops]
            elif m in (".equ", ".org"):
                pass
            elif m == ".word":
                ws = []
                for o in self.ops_of(st):
                    ws.append(self.imm(st, o, -32768, 65535, "word") & 0xFFFF)
                self.emit(st, ws, False, period)
                for o, w in zip(self.ops_of(st), ws):
                    if self.refs_label(o):
                        self.code_ptrs.add(w)
                self.data_addrs.update(range(st.addr, st.addr + len(ws)))
            elif m == ".byte":
                bs = []
                for o in self.ops_of(st):
                    if o[0] == '"':
                        bs.extend(self.bytes_of_str(st, o))
                    else:
                        bs.append(self.imm(st, o, -128, 255, "byte") & 0xFF)
                if len(bs) % 2:
                    bs.append(0)
                self.emit(st, [bs[i] | (bs[i + 1] << 8) for i in range(0, len(bs), 2)], False, period)
                self.data_addrs.update(range(st.addr, st.addr + (len(bs) + 1) // 2))
            else:
                words = self.encode(st)
                self.emit(st, words, pending, period)
                pending = False
                if pend_targets is not None:
                    self.targets[st.addr] = pend_targets
                    pend_targets = None
                if pend_bound is not None:
                    self.bounds[st.addr] = pend_bound
                    pend_bound = None
                if pend_nostall:
                    if m not in ("out", "in", "out2", "out4", "in2", "in4", "stuff", "drop"):
                        raise self.err(st, ".no_stall must be followed by an out/in instruction")
                    self.no_stall.add(st.addr)
                    pend_nostall = False
                if m in ("li", "lea"):
                    ops = self.ops_of(st)
                    if len(ops) == 2 and self.refs_label(ops[1]):
                        self.code_ptrs.add(self.ev(st, ops[1]) & 0xFFFF)
        if pend_targets is not None or pend_bound is not None or pend_nostall:
            raise AsmError(".targets/.bound is not followed by an instruction", self.fn, 0)

    def refs_label(self, text):
        try:
            return any(k == "s" and v in self.label_set for k, v in _tokenize(text))
        except _ExprError:
            return False


def assemble(source, defines=None, filename="<asm>", timing=True):
    a = _Asm(source, defines, filename)
    a.lex()
    a.pass1()
    a.pass2()
    p = Program()
    p.filename = filename
    top = max(a.mem) + 1 if a.mem else 0
    p.words = [a.mem.get(i, NOP_WORD) for i in range(top)]
    p.symbols = dict(a.syms)
    p.labels = {k: v for k, v in a.syms.items() if k in {n for ns in a.label_names.values() for n in ns}}
    p.label_at = a.label_names
    p.src = a.src
    if timing and p.words:
        line_of = {k: v[0] for k, v in a.src.items()}
        ptrs = [x for x in a.code_ptrs if x < len(p.words) and x not in a.data_addrs]
        p.timing, p.assumptions, p.notes, p.warnings = _timing.analyze(
            p.words, a.period_at, a.slack_ok, line_of, a.targets, ptrs, a.bounds, a.no_stall)
    return p


def assemble_line(text, pc=0):
    """Assemble one statement placed at address pc; returns its words (used by the disassembler)."""
    p = assemble(".org %d\n%s\n" % (pc, text), timing=False)
    return p.words[pc:]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m metronome.asm", description="Metronome assembler")
    ap.add_argument("input")
    ap.add_argument("-o", "--output", help="hex output (one 4-digit word per line)")
    ap.add_argument("-D", action="append", default=[], metavar="NAME=VAL", help="override a .equ constant")
    ap.add_argument("--list", action="store_true", help="print a listing")
    ap.add_argument("--timing", action="store_true", help="also print the per-@ slack report")
    ap.add_argument("--strict", action="store_true", help="timing warnings are errors (exit 1)")
    ap.add_argument("--force", action="store_true", help="write the output even when the timing check fails")
    args = ap.parse_args(argv)
    defines = {}
    for d in args.D:
        name, sep, val = d.partition("=")
        if not sep:
            print("error: -D expects NAME=VAL, got '%s'" % d, file=sys.stderr)
            return 2
        try:
            defines[name.strip()] = evaluate(val)
        except _ExprError as e:
            print("error: -D %s: %s" % (d, e), file=sys.stderr)
            return 2
    try:
        with open(args.input, encoding="utf-8") as f:
            src = f.read()
        p = assemble(src, defines, args.input)
    except AsmError as e:
        print(e, file=sys.stderr)
        return 2
    except OSError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    rc = 0
    for sev, text in p.timing_diagnostics():
        print("%s: %s" % (sev, text), file=sys.stderr)
        if sev == "error" or args.strict:
            rc = 1
    for a in p.assumptions:
        print("assumption: %s" % a, file=sys.stderr)
    for a in p.notes:
        print("note: %s" % a, file=sys.stderr)
    print(p.timing_summary(), file=sys.stderr)
    if args.list:
        sys.stdout.write(p.listing())
    if args.timing:
        sys.stdout.write(p.timing_report())
    if rc and args.force:
        print("warning: --force: writing the output although the timing check failed", file=sys.stderr)
        rc = 0
    if rc:
        return rc
    if args.output:
        with open(args.output, "w", newline="\n") as f:
            f.write(p.hex())
    elif not (args.list or args.timing):
        sys.stdout.write(p.hex())
    return 0


if __name__ == "__main__":
    sys.exit(main())
