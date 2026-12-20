#!/usr/bin/env python3
"""Gate-level support shared by test/run.py and test/Makefile (GATES=yes).

    gl_support.py modules            comma-separated test modules of the gate-level list (gl_tests.txt)
    gl_support.py filter             regex selecting the listed test cases, matched against module.test (cocotb filter)
    gl_support.py check              fail if a listed test does not exist as `async def` in its module (stale list)
    gl_support.py shim SRC DST       write a copy of the IHP cell model that Icarus < 13 can simulate (see shim_cells)
    gl_support.py iverilog-major     major version of the iverilog on PATH

gl_tests.txt is the single list of tests that run on gate-level netlists: `py test/run.py --smoke` (pre-layout,
.github/workflows/gl_smoke.yaml) and `make GATES=yes` (post-layout, the Tiny Tapeout gl_test job).
"""

import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIST = os.path.join(HERE, "gl_tests.txt")


def gl_tests(path=LIST):
    """Returns {module: [test case, ...]} in file order. Lines are `module test test ...`; `#` starts a comment."""
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            words = line.split("#", 1)[0].split()
            if words:
                out.setdefault(words[0], []).extend(words[1:])
    return out


def module_filter(module, tests):
    """Regex for cocotb's test filter (matched against `module.test`) selecting exactly the listed tests of one module."""
    return "^" + re.escape(module) + r"\.(" + "|".join(re.escape(t) for t in tests) + ")$"


def test_filter(tests):
    """One filter for a single simulation over all listed modules; a name only matches in its own module."""
    return "^(" + "|".join(module_filter(m, ts)[1:-1] for m, ts in tests.items()) + ")$"


def check(tests=None):
    """Returns the list of `module.test` names of the list that have no `async def` in test/<module>.py."""
    missing = []
    for module, names in (tests or gl_tests()).items():
        path = os.path.join(HERE, module + ".py")
        text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        missing += [f"{module}.{t}" for t in names if not re.search(rf"^async def {re.escape(t)}\(", text, re.M)]
    return missing


def shim_cells(src, dst):
    """Icarus < 13 does not drive the `delayed_<pin>` nets that $setuphold creates in the IHP cell models, so every
    flip-flop reads X. Writes (once) a copy of the model where those nets are plain wires from the pin (zero-delay,
    which is what a functional simulation wants) and returns its path. Icarus >= 13 drives them itself; the shim
    must not be used there (two drivers on one net)."""
    if os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
        return dst

    def add_assigns(m):
        names = [n.strip() for n in m.group(1).split(",")]
        return m.group(0) + " " + " ".join(f"assign {n} = {n[len('delayed_'):]};" for n in names)

    with open(src, encoding="utf-8") as f:
        text = f.read()
    text = re.sub(r"wire\s+((?:delayed_\w+\s*,\s*)*delayed_\w+)\s*;", add_assigns, text)
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    tmp = f"{dst}.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, dst)
    return dst


def iverilog_major():
    out = subprocess.run(["iverilog", "-V"], capture_output=True, text=True).stdout
    m = re.search(r"Icarus Verilog version (\d+)", out)
    return int(m.group(1)) if m else 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "modules":
        print(",".join(gl_tests()))
    elif cmd == "filter":
        print(test_filter(gl_tests()))
    elif cmd == "check":
        bad = check()
        if bad:
            sys.exit("gl_tests.txt lists tests that do not exist: " + ", ".join(bad))
        print(f"gl_tests.txt: {sum(map(len, gl_tests().values()))} tests found")
    elif cmd == "shim" and len(sys.argv) == 4:
        print(shim_cells(sys.argv[2], sys.argv[3]))
    elif cmd == "iverilog-major":
        print(iverilog_major())
    else:
        sys.exit(__doc__)
