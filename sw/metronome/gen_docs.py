"""Render the generated tables of docs/ISA.md from regs.py and isa.py.

    python3 sw/metronome/gen_docs.py           # rewrite the generated sections in place
    python3 sw/metronome/gen_docs.py --check   # exit 1 if docs/ISA.md is out of date

Generated sections sit between `<!-- BEGIN GENERATED: name -->` and `<!-- END GENERATED: name -->`.
"""

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from metronome import isa, regs  # noqa: E402

DOC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "ISA.md")


def render_regs():
    out = ["| Addr | Name | Access |", "|---|---|---|"]
    for r in regs.REGS:
        if r.merge:
            continue
        a = r.doc_addr or "0x%02X" % r.addr
        n = r.doc_name or "`%s`" % r.name
        out.append("| %s | %s | %s |" % (a, n, r.desc))
    return "\n".join(out)


def render_insns():
    out = ["| Op | Mnemonic | [11] | [10:0] |", "|---|---|---|---|"]
    for op, mn, b11, rest in isa.INSN_FORMATS:
        out.append("| %d | %s | %s | %s |" % (op, mn, b11, rest))
    return "\n".join(out)


SECTIONS = {"regs": render_regs, "insns": render_insns}


def _pat(name):
    return re.compile(r"(<!-- BEGIN GENERATED: %s -->\n)(.*?)(\n<!-- END GENERATED: %s -->)" % (name, name), re.S)


def section(text, name):
    """Current content of a generated section of `text`."""
    return _pat(name).search(text).group(2)


def render_all(text):
    for name, fn in SECTIONS.items():
        text = _pat(name).sub(lambda m: m.group(1) + fn() + m.group(3), text)
    return text


def main(argv):
    with open(DOC) as f:
        old = f.read()
    new = render_all(old)
    if "--check" in argv:
        if new != old:
            print("docs/ISA.md generated sections are out of date; run sw/metronome/gen_docs.py")
            return 1
        return 0
    if new != old:
        with open(DOC, "w") as f:
            f.write(new)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
