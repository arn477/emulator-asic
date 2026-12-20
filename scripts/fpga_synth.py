#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Basys 3 (xc7a35t) synthesis check without Vivado: Yosys synth_xilinx on basys3_top.

    py scripts/fpga_synth.py [--log FILE]

Reads the RTL list from info.yaml (sram_bb.v replaced by fpga/basys3/sram_fpga.sv), runs `synth_xilinx -family xc7`,
prints the resource use against the xc7a35t capacity and fails if
  - synthesis fails,
  - any resource exceeds the device,
  - the SRAM did not map to block RAM (one RAMB18 per macro instance, 8 in total),
  - the top-level ports and the PACKAGE_PINs of fpga/basys3/basys3.xdc do not match one to one.
This is a fit and pin-map check, not a timing check (Vivado does the real P&R, timing and DRC: fpga/basys3/build.tcl), but it catches RTL that no longer
synthesises for the FPGA and pin-map drift. Stdlib only; needs yosys on PATH.
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from filelist import rtl_sources  # noqa: E402

FPGA = os.path.join(ROOT, "fpga", "basys3")
OUT = os.path.join(ROOT, "build", "fpga_synth")
TOP = "basys3_top"
# xc7a35t-1 on cpg236: 20800 LUT, 41600 FF, 50 RAMB36 (= 100 RAMB18), 90 DSP48E1, 106 user IO.
# One 256 x 16 SRAM macro per bank, two banks in each of the four lanes (src/lane_mem.sv): one RAMB18 each.
EXPECT_RAMB18 = 8
CAPACITY = {"LUT": 20800, "FF": 41600, "RAMB36-equivalent": 50, "DSP": 90, "IO": 106}


def synth(log_file):
    os.makedirs(OUT, exist_ok=True)
    src = rtl_sources(os.path.join(ROOT, "src"), exclude=("sram_bb.v",))
    src += [os.path.join(FPGA, f) for f in ("sram_fpga.sv", "usb_bridge.sv", "basys3_top.sv")]
    stat = os.path.join(OUT, "stat.json")
    # SIM is not defined: the real MMCM/BUFG path is synthesised (Yosys treats them as primitives of the xc7 library).
    script = (f"read_verilog -sv {' '.join(src)}\n"
              f"synth_xilinx -family xc7 -top {TOP} -flatten -abc9\n"
              f"tee -q -o {stat} stat -json\n"
              f"write_json {os.path.join(OUT, 'netlist.json')}\n")
    with open(os.path.join(OUT, "run.ys"), "w") as f:
        f.write(script)
    with open(log_file, "w") as f:
        r = subprocess.run(["yosys", "-l", log_file + ".y", os.path.join(OUT, "run.ys")], stdout=f, stderr=subprocess.STDOUT)
    if r.returncode:
        print(open(log_file).read()[-3000:])
        sys.exit("FAIL: yosys synthesis failed")
    with open(stat) as f:
        data = json.load(f)
    return data["design"]["num_cells_by_type"]


def resources(cells):
    n = lambda *pat: sum(v for k, v in cells.items() if any(re.fullmatch(p, k) for p in pat))  # noqa: E731
    lut = n(r"LUT[1-6]") + 4 * n(r"RAM32M.*", r"RAM64M.*")   # a RAM32M / RAM64M occupies four LUTs
    muxf = n(r"MUXF[789]")
    ff = n(r"FD[CPRSE]+", r"FDRE", r"FDSE", r"FDCE", r"FDPE", r"LD.*")
    ramb18 = n(r"RAMB18E1", r"RAMB18E1_VPR")
    ramb36 = n(r"RAMB36E1", r"RAMB36E1_VPR")
    lutram = n(r"RAM(32|64|128|256)[A-Z0-9]*", r"RAM32M.*", r"RAM64M.*", r"SRL.*")
    dsp = n(r"DSP48E1")
    carry = n(r"CARRY4")
    ibuf, obuf, iobuf = n(r"IBUF.*"), n(r"OBUF.*"), n(r"IOBUF.*")
    return dict(LUT=lut, MUXF=muxf, FF=ff, RAMB18=ramb18, RAMB36=ramb36, LUTRAM=lutram, DSP=dsp, CARRY4=carry,
                IBUF=ibuf, OBUF=obuf, IOBUF=iobuf)


def top_ports():
    text = open(os.path.join(FPGA, "basys3_top.sv"), encoding="utf-8").read()
    text = re.sub(r"//.*", "", text)
    m = re.search(r"module\s+basys3_top\b.*?\)\s*\(\s*(.*?)\);", text, re.S)
    ports = {}
    for d in re.finditer(r"\b(input|output|inout)\b\s+(?:wire|logic)?\s*(?:\[(\d+):(\d+)\])?\s*([A-Za-z_]\w*)", m.group(1)):
        ports[d.group(4)] = abs(int(d.group(2)) - int(d.group(3))) + 1 if d.group(2) else None
    return ports


def xdc_pins():
    pins = {}
    for line in open(os.path.join(FPGA, "basys3.xdc"), encoding="utf-8"):
        line = line.split("#", 1)[0]
        m = re.search(r"PACKAGE_PIN\s+(\w+).*?get_ports\s+\{?\s*(\w+)(?:\[(\d+)\])?", line)
        if m:
            pins.setdefault(m.group(2), []).append((m.group(1), None if m.group(3) is None else int(m.group(3))))
    return pins


def check_pins():
    errs = []
    ports, pins = top_ports(), xdc_pins()
    names = {}
    for name, (width) in ports.items():
        for i in ([None] if width is None else range(width)):
            names[(name, i)] = None
    used = {}
    for port, lst in pins.items():
        for pin, idx in lst:
            key = (port, idx)
            if key not in names:
                errs.append(f"XDC constrains {port}{'' if idx is None else f'[{idx}]'} (pin {pin}), not a port of {TOP}")
            elif names[key] is not None:
                errs.append(f"{port}{'' if idx is None else f'[{idx}]'} is constrained twice")
            names[key] = pin
            if pin in used and used[pin] != key:
                errs.append(f"pin {pin} is used by both {used[pin]} and {key}")
            used[pin] = key
    for (port, idx), pin in names.items():
        if pin is None:
            errs.append(f"port {port}{'' if idx is None else f'[{idx}]'} has no PACKAGE_PIN in basys3.xdc")
    return len(names), errs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", default=os.path.join(OUT, "yosys.log"))
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    r = resources(synth(a.log))
    ramb18_eq = r["RAMB18"] + 2 * r["RAMB36"]
    io = r["IBUF"] + r["OBUF"] + r["IOBUF"]
    rows = [("LUT (LUT1-6)", r["LUT"], CAPACITY["LUT"]), ("FF", r["FF"], CAPACITY["FF"]),
            ("RAMB18 + 2*RAMB36 (of 100 RAMB18)", ramb18_eq, 2 * CAPACITY["RAMB36-equivalent"]),
            ("DSP48E1", r["DSP"], CAPACITY["DSP"]), ("IO buffers", io, CAPACITY["IO"])]
    print(f"{'resource':36} {'used':>7} {'device':>7} {'util':>7}")
    bad = []
    for name, used, cap in rows:
        print(f"{name:36} {used:7d} {cap:7d} {100 * used / cap:6.2f}%")
        if used > cap:
            bad.append(f"{name}: {used} > {cap}")
    print(f"extra: CARRY4 {r['CARRY4']}, MUXF7-9 {r['MUXF']}, distributed RAM/SRL cells {r['LUTRAM']}, "
          f"RAMB18 {r['RAMB18']}, RAMB36 {r['RAMB36']}")
    if r["RAMB18"] + 2 * r["RAMB36"] < EXPECT_RAMB18:
        bad.append(f"sram_fpga.sv did not map to block RAM: {r['RAMB18']} RAMB18 + {r['RAMB36']} RAMB36 in the netlist, "
                   f"expected {EXPECT_RAMB18} (the arrays went to LUTs?)")
    nports, errs = check_pins()
    print(f"XDC cross-check: {nports} port bits, {len(errs)} problem(s)")
    bad += errs
    if bad:
        print("FPGA_SYNTH_RESULT: FAIL\n  " + "\n  ".join(bad))
        return 1
    print("FPGA_SYNTH_RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
