#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Structural checks on the Yosys netlists written by scripts/structural_check.sh (stdlib only).

    python3 scripts/structural_check.py <dir with hier.json and flat.json> [--allowlist FILE] [--print-allowlist]

  1. no latches (any $dlatch/$adlatch/$dlatchsr cell after `proc`)
  2. one clock domain: every flip-flop, memory port and macro clock pin is the top-level `clk`, rising edge,
     and there are no asynchronous set/reset flops (the design resets synchronously from rst_n)
  3. flip-flops and memories without a reset (per module, before flattening) are exactly the ones in the allowlist
     (scripts/noreset_allowlist.txt: `module.signal  # why it needs no reset`). A new one fails; a stale entry fails.
  4. every asynchronous input reaches state only through its own named synchroniser: the forward combinational
     cone of each input bit is traced through the flattened netlist and may end only in that flop (SYNC below):
     ui_in[0] SCK -> host_spi sck_q, ui_in[1] MOSI -> mosi_q, ui_in[2] CS_n -> cs_q, rst_n -> top-level rst_q,
     ui_in[7:3] and uio_in -> metronome_core pin_q1. Reaching any other flip-flop (a direct, unsynchronised use),
     memory, macro pin or output port fails.

(Multiple drivers, combinational loops and undriven wires are `check -assert` in the .ys script.)
"""
import argparse
import collections
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FF_PLAIN = {"$dff", "$dffe"}                         # no reset of any kind
FF_SYNC = {"$sdff", "$sdffe", "$sdffce"}
FF_ASYNC = {"$adff", "$adffe", "$dffsr", "$dffsre", "$aldff", "$aldffe"}
LATCH = {"$dlatch", "$adlatch", "$dlatchsr", "$sr"}
SEQ_PREFIX = ("$dff", "$sdff", "$adff", "$aldff", "$mem", "$dlatch", "$adlatch", "$sr")
# input bit -> the only flop (full hierarchical path in the flattened netlist) its cone may end in: the first
# synchroniser stage. A flop of the same name elsewhere does not qualify.
SYNC = {("ui_in", 0): "u_core.u_spi.sck_q", ("ui_in", 1): "u_core.u_spi.mosi_q", ("ui_in", 2): "u_core.u_spi.cs_q",
        ("rst_n", 0): "rst_q"}
SYNC.update({("ui_in", i): "u_core.pin_q1" for i in range(3, 8)})
SYNC.update({("uio_in", i): "u_core.pin_q1" for i in range(8)})
GUARDED = list(SYNC)


def mod_name(n):
    n = n.lstrip("\\")
    m = re.match(r"\$paramod(?:\$[0-9a-f]+)?\\(\w+)", n)
    return m.group(1) if m else n


def load(path):
    with open(path) as f:
        return json.load(f)["modules"]


def names_of(mod):
    """bit -> best public net name 'sig' or 'sig[i]'."""
    best = {}
    for name, nn in mod["netnames"].items():
        if name.startswith("$"):
            continue
        for i, b in enumerate(nn["bits"]):
            if isinstance(b, int):
                cand = name.lstrip("\\") + (f"[{i}]" if len(nn["bits"]) > 1 else "")
                if b not in best or len(cand) < len(best[b]):
                    best[b] = cand
    return best


def base(sig):
    return re.sub(r"(\[\d+\])+$", "", sig)


def unreset(hier):
    """{(module, signal): kind} for flip-flops without reset and memories (whole signal, all bits)."""
    out = {}
    for mname, mod in hier.items():
        if mod.get("attributes", {}).get("blackbox") or "cells" not in mod:
            continue
        nm = names_of(mod)
        for c in mod["cells"].values():
            t = c["type"]
            if t in FF_PLAIN:
                bits = [b for b in c["connections"]["Q"] if isinstance(b, int)]
                sigs = {base(nm.get(b, f"<unnamed q bit {b}>")) for b in bits}
                for s in sigs:
                    out[(mod_name(mname), s)] = "flop"
            elif t.startswith("$mem"):
                mid = c["parameters"]["MEMID"]
                out[(mod_name(mname), mid.lstrip("\\"))] = "memory"
    return out


def read_allowlist(path):
    allow = {}
    for ln, line in enumerate(open(path), 1):
        code, _, why = line.partition("#")
        code = code.strip()
        if not code:
            continue
        if not why.strip():
            sys.exit(f"{path}:{ln}: entry '{code}' needs a '# justification' comment")
        mod, _, sig = code.partition(".")
        allow[(mod, sig)] = why.strip()
    return allow


def check_latches(hier, fails):
    for mname, mod in hier.items():
        for cn, c in mod.get("cells", {}).items():
            if c["type"] in LATCH:
                fails.append(f"latch inferred in {mod_name(mname)}: {c['type']} {cn} "
                             f"({c.get('attributes', {}).get('src', '?')})")


def check_clocks(flat, fails):
    top = flat["tt_um_metronome"]
    clk = top["ports"]["clk"]["bits"][0]
    nflops = nmem = 0
    for cn, c in top["cells"].items():
        t = c["type"]
        src = c.get("attributes", {}).get("src", "")
        if t.startswith(("$dff", "$sdff", "$adff", "$aldff")) or t == "$dffsr":
            nflops += 1
            if t in FF_ASYNC:
                fails.append(f"asynchronous set/reset flop {t} {cn} {src}")
            if c["connections"]["CLK"] != [clk] or str(c["parameters"].get("CLK_POLARITY", "1")).strip("0") != "1":
                fails.append(f"flop not clocked by rising clk: {cn} clk={c['connections']['CLK']} {src}")
        elif t.startswith("$mem"):
            nmem += 1
            for p in ("RD_CLK", "WR_CLK"):
                if any(isinstance(b, int) and b != clk for b in c["connections"].get(p, [])):
                    fails.append(f"memory port clock is not clk: {cn} {p} {src}")
        elif not t.startswith("$"):   # macro / blackbox instance
            for p, bits in c["connections"].items():
                if "CLK" in p and any(b != clk and b not in ("0", "1") for b in bits):
                    fails.append(f"macro {cn} ({t}) pin {p} is not driven by clk (nor tied off)")
    return nflops, nmem


def check_input_sync(flat, fails):
    top = flat["tt_um_metronome"]
    nm = names_of(top)
    mods = flat
    readers = collections.defaultdict(list)    # bit -> [(cell name, port)]
    for cn, c in top["cells"].items():
        t = c["type"]
        dirs = c.get("port_directions", {})
        if not dirs:
            dirs = {p: d["direction"] for p, d in mods.get(t, {}).get("ports", {}).items()}
        c["_dirs"] = dirs
        for p, bits in c["connections"].items():
            if dirs.get(p) == "input":
                for b in bits:
                    if isinstance(b, int):
                        readers[b].append((cn, p))
    out_bits = {b: n for n, p in top["ports"].items() if p["direction"] == "output" for b in p["bits"]
                if isinstance(b, int)}
    report = collections.OrderedDict()
    for port, i in GUARDED:
        start = top["ports"][port]["bits"][i]
        seen, work, ends = {start}, [start], set()
        while work:
            b = work.pop()
            if b in out_bits:
                ends.add(f"OUTPUT {out_bits[b]}")
            for cn, p in readers.get(b, []):
                c = top["cells"][cn]
                t = c["type"]
                if t.startswith(SEQ_PREFIX) or not t.startswith("$"):
                    q = [x for x in c["connections"].get("Q", []) if isinstance(x, int)]
                    ends.add(f"{t} {p} -> " + (base(nm.get(q[0], cn)) if q else cn))
                    continue
                for op, ob in c["connections"].items():
                    if c["_dirs"].get(op) == "output":
                        for x in ob:
                            if isinstance(x, int) and x not in seen:
                                seen.add(x)
                                work.append(x)
        report[f"{port}[{i}]"] = ends
        for e in ends:
            if not (e.startswith(("$dff", "$sdff")) and " D -> " in e
                    and e.rsplit("-> ", 1)[1] == SYNC[(port, i)]):
                fails.append(f"{port}[{i}] reaches {e} (not only its synchroniser {SYNC[(port, i)]})")
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir")
    ap.add_argument("--allowlist", default=os.path.join(ROOT, "scripts", "noreset_allowlist.txt"))
    ap.add_argument("--print-allowlist", action="store_true", help="print the current no-reset set and exit")
    a = ap.parse_args()
    hier = load(os.path.join(a.dir, "hier.json"))
    flat = load(os.path.join(a.dir, "flat.json"))
    found = unreset(hier)
    if a.print_allowlist:
        for (m, s), k in sorted(found.items()):
            print(f"{m}.{s}   # {k}: TODO justify")
        return 0
    fails = []
    check_latches(load(os.path.join(a.dir, "proc.json")), fails)
    nflops, nmem = check_clocks(flat, fails)
    print(f"clock domains: {nflops} flip-flops and {nmem} memories, all on clk (rising edge, synchronous reset only)"
          if not any("clock" in f or "asynchronous" in f for f in fails) else "clock domains: FAILED")

    allow = read_allowlist(a.allowlist)
    print(f"flip-flops/memories without reset: {len(found)} (allowlist: {len(allow)})")
    for (m, s), k in sorted(found.items()):
        ok = (m, s) in allow
        print(f"  {'ok ' if ok else 'NEW'} {m}.{s} ({k})" + (f"  # {allow[(m, s)]}" if ok else ""))
        if not ok:
            fails.append(f"new {k} without reset: {m}.{s} (add reset, or allowlist it with a justification in "
                         f"scripts/noreset_allowlist.txt)")
    for (m, s) in sorted(set(allow) - set(found)):
        fails.append(f"stale allowlist entry {m}.{s}: no such unreset flop/memory any more")

    rep = check_input_sync(flat, fails)
    print("input pins -> state (ui_in, uio_in, rst_n):")
    for k, ends in rep.items():
        print(f"  {k}: " + ", ".join(sorted(ends)))

    for f in fails:
        print("FAIL " + f)
    print("STRUCTURAL: " + ("FAIL" if fails else "PASS"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
