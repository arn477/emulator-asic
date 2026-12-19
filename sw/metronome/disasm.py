"""Metronome disassembler.  disassemble(word, pc=None) returns text that re-assembles to the same
word; words with ignored bits set or reserved codes come out as `.word 0x....`.
Branch targets are `$+n` when pc is None, absolute addresses otherwise."""

import argparse
import sys

from . import isa
from .isa import decode


def _cond(c):
    return ("!" if c & 16 else "") + isa.COND_NAME[c & 15]


def _opts(f, isout, wide):
    o = []
    if f["side"]:
        o.append("side=" + isa.SIDE_TEXT[f["side"]])
    if wide:
        if f["code"] == 1:
            o.append("inv")
        return o
    if f["c"]:
        o.append("crc")
    if f["r"]:
        o.append("run")
    o.extend({1: ["inv"], 2: ["nrzi"], 3: ["nrzm"]}.get(f["code"], []))
    if isout and f["p"]:
        o.append("pair")
    return o


def _target(pc, off):
    if pc is None:
        return "$" if off == 0 else "$%+d" % off
    return "0x%03X" % ((pc + off) & 511)


def _render(i, pc):
    k, f = i.kind, i.f
    at = "@" if i.at else ""
    if k in ("out", "in"):
        isout = k == "out"
        w = f["w"]
        if w in (1, 2):
            name = ("out" if isout else "in") + str(2 * w)
            o = _opts(f, isout, True)
            return at + name + (" " + ", ".join(o) if o else "")
        name = (("out", "", "", "stuff") if isout else ("in", "", "", "drop"))[w]
        pin = ("d" if isout else "i") + str(f["slot"])
        return at + name + " " + ", ".join([pin] + _opts(f, isout, False))
    if k in ("setp", "sete"):
        m, v = f["mask"], f["val"]
        if m and not v & ~m:
            parts = ["%s=%d" % (isa.PINS[b], (v >> b) & 1) for b in range(5) if m >> b & 1]
            return "%s%s %s" % (at, k, ", ".join(parts))
        return "%s%s %d, %d" % (at, k, m, v)
    if k == "wait":
        t = f["t"] and not i.at
        return "%swait%s %s" % (at, ".t" if t else "", _cond(f["cond"]))
    if k == "br":
        return "br %s, %s" % (_cond(f["cond"]), _target(pc, f["off"]))
    if k in ("jmp", "call"):
        return "%s%s 0x%03X" % (at, k, f["addr"])
    if k == "ret":
        return at + "ret"
    if k == "jr":
        return "%sjr r%d" % (at, f["addr"] & 7)
    if k == "djnz":
        return "%sdjnz r%d, %s" % (at, f["rd"], _target(pc, f["off"]))
    if k in ("ldi", "ldih", "cmpi", "addi"):
        return "%s%s r%d, %d" % (at, k, f["rd"], f["imm"])
    if k == "alu":
        if f["fn"] > 13:
            return None
        return "%s%s r%d, r%d" % (at, isa.ALU_FN[f["fn"]], f["rd"], f["rs"])
    if k in ("ld", "st"):
        return "%s%s r%d, [r%d%s]" % (at, k, f["rd"], f["rs"], "+%d" % f["imm"] if f["imm"] else "")
    if k in ("mfs", "mts"):
        sr = isa.SREG_NAME.get(f["sreg"], str(f["sreg"]))
        return "%s%s r%d, %s" % (at, k, f["r"], sr) if k == "mfs" else "%smts %s, r%d" % (at, sr, f["r"])
    a = f.get("arg")
    if k in ("nop", "pull"):
        return at + k
    if k == "tgl":
        m = a & 31
        return "%stgl %s" % (at, ", ".join(isa.PINS[b] for b in range(5) if m >> b & 1) if m else "0")
    if k == "push":
        return at + "push" + (" tag" if a & 1 else "")
    if k in ("pop", "psh"):
        return "%s%s r%d" % (at, k, a & 7)
    if k == "sync":
        return "%ssync %s" % (at, isa.SYNC_FRAC_TEXT[a & 3] if a & 0x80 else a)
    if k == "ctl":
        if a == 0x80:
            return at + "halt"
        return (at + "ctl " + ", ".join(n for b, n in enumerate(isa.CTL_NAMES) if a >> b & 1)).rstrip()
    if k == "dly":
        return "dly%s %d" % (".t" if f["t"] else "", f["n"])
    return None


def disassemble(word, pc=None):
    from .asm import assemble_line, AsmError
    word &= 0xFFFF
    text = _render(decode(word), pc)
    if text is not None:
        try:
            if assemble_line(text, 0 if pc is None else pc) == [word]:
                return text
        except AsmError:
            pass
    return ".word 0x%04X" % word


def _read_hex(path):
    words = []
    with open(path) as f:
        for ln in f:
            ln = ln.split("//")[0].split(";")[0].split("#")[0].strip()
            if ln:
                words.append(int(ln, 16) & 0xFFFF)
    return words


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m metronome.disasm")
    ap.add_argument("input", help="hex file, one word per line")
    ap.add_argument("-o", "--output")
    ap.add_argument("--asm", action="store_true", help="plain re-assemblable source (no addresses)")
    args = ap.parse_args(argv)
    words = _read_hex(args.input)
    out = []
    for a, w in enumerate(words):
        t = disassemble(w, a)
        out.append(t if args.asm else "%03X: %04X  %s" % (a, w, t))
    text = "\n".join(out) + "\n"
    if args.asm:
        text = ".org 0\n" + text
    if args.output:
        with open(args.output, "w") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
