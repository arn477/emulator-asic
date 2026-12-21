#!/usr/bin/env python3
"""Independent protocol cross-check with sigrok's decoders.

Every check in this repository was written by the same author from the same spec, so a consistent misreading of a
protocol standard would pass all of them. Here the verdict on what the chip puts on its pins comes from libsigrokdecode,
whose decoders were written (and used on real hardware) by other people:

  1. py test/run.py xcheck_scenarios    runs the firmware against the device models and writes, per scenario,
                                         <out>/<name>.vcd (resolved pin levels, test/harness.py Chip.vcd_start) and
                                         <out>/<name>.json (the payload the test sent / expects: the stimulus);
  2. sigrok-cli decodes every VCD (uart, spi, i2c, usb_signalling/usb_packet/usb_request, can, onewire_link/network,
     ps2, jtag, swd, rgb_led_ws281x, dmx512) and this script compares the decoded transfers with the stimulus.

Usage:  py scripts/sigrok_check.py [--out DIR] [--no-sim] [-k REGEX]
Exit status is non-zero when any scenario disagrees. Needs sigrok-cli (apt: sigrok-cli) and `crccheck` (uv group xcheck).

Notes on sigrok 0.5.3 decoder limitations that shape the scenarios (see docs/VERIFICATION.md):
  * CAN: no CRC check ("is_valid_crc: return True # TODO"), so the CRC-15 of every decoded frame is verified here with the
    third-party `crccheck` library; remote frames with DLC > 0 are mis-decoded (the decoder still expects data), so
    the scenarios use DLC 0 for RTR; identifiers 0x7F0..0x7FF draw the spec's "ID10..4 must not be all recessive" warning.
  * PS/2: the decoder needs a falling clock edge after the stop bit to finish a frame, so each frame is decoded from a
    slice of the capture that ends with the next frame's first falling edge.
  * 1-Wire needs standard 60 us+ time slots (the repo's own test shortens read slots to 40 us; the scenario does not).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANN = re.compile(r"^(\d+)-(\d+) (\S+): ?(.*)$")


def sigrok(vcd, decoders, ann, extra=()):
    """-> [(start_sample, end_sample, text)] of the selected annotation classes, in output order."""
    cmd = ["sigrok-cli", "-I", "vcd", "-i", vcd, "-P", decoders, "-A", ann, "--protocol-decoder-samplenum", *extra]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"{' '.join(cmd)} failed: {r.stderr.strip()[:300]}")
    out = []
    for line in r.stdout.splitlines():
        m = ANN.match(line)
        if m:
            out.append((int(m.group(1)), int(m.group(2)), m.group(4)))
    return sorted(out, key=lambda x: (x[0], x[1]))   # the output interleaves classes; order by start sample


def texts(rows):
    return [t for _, _, t in rows]


def hexs(bs):
    return " ".join(f"{b:02X}" for b in bs)


# ----------------------------------------------------------------------------------------------------------- UART
def check_uart(vcd, exp, pin):
    errs = []
    rows = sigrok(vcd, f"uart:rx={pin}:baudrate={exp['baud']}", "uart=rx-data")
    got = [int(t, 16) for t in texts(rows)]
    if got != exp["data"]:
        errs.append(f"UART data {hexs(got)} != sent {hexs(exp['data'])}")
    bad = sigrok(vcd, f"uart:rx={pin}:baudrate={exp['baud']}", "uart=rx-warnings:rx-break:rx-parity-err")
    if bad:
        errs.append(f"UART decoder warnings: {texts(bad)[:3]}")
    return errs


# ------------------------------------------------------------------------------------------------------------ SPI
def check_spi(vcd, exp, mode):
    errs = []
    dec = f"spi:clk=sck:cs=cs:mosi=mosi:miso=miso:cpol={mode >> 1}:cpha={mode & 1}"
    for cls, key in (("mosi-transfer", "mosi"), ("miso-transfer", "miso")):
        got = [t for t in texts(sigrok(vcd, dec, "spi=" + cls)) if t.strip()]
        want = [hexs(f[key]) for f in exp["frames"]]
        if got != want:
            errs.append(f"SPI mode {mode} {key}: decoded {got}, expected {want}")
    w = sigrok(vcd, dec, "spi=warnings")
    if w:
        errs.append(f"SPI warnings {texts(w)[:3]}")
    return errs


# ------------------------------------------------------------------------------------------------------------ I2C
def i2c_expected(items):
    out, state = [], None
    for it in items:
        if it[0] in ("S", "Sr"):
            out.append("Start" if it[0] == "S" else "Start repeat")
            state = "addr"
        elif it[0] == "P":
            out.append("Stop")
            state = None
        else:
            _, v, acked = it
            if state == "addr":
                out.append(f"Address {'read' if v & 1 else 'write'}: {v >> 1:02X}")
                rw = "read" if v & 1 else "write"
                state = "data"
            else:
                out.append(f"Data {rw}: {v:02X}")
            out.append("ACK" if acked else "NACK")
    return out


def check_i2c(vcd, exp):
    rows = sigrok(vcd, "i2c:sda=sda:scl=scl",
                  "i2c=start:repeat-start:stop:ack:nack:address-read:address-write:data-read:data-write:warnings")
    got = [t for t in texts(rows) if t not in ("Write", "Read")]
    want = i2c_expected(exp["items"])
    if got != want:
        n = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
        return [f"I2C: first difference at item {n}: sigrok {got[n:n + 4]} vs bus {want[n:n + 4]} ({len(got)} vs {len(want)} items)"]
    return []


# ------------------------------------------------------------------------------------------------------------ USB
PID = {0x1: "OUT", 0x9: "IN", 0x5: "SOF", 0xD: "SETUP", 0x3: "DATA0", 0xB: "DATA1", 0x2: "ACK", 0xA: "NAK", 0xE: "STALL"}


def check_usb(vcd, exp):
    errs = []
    dec = "usb_signalling:dp=dp:dm=dm:signalling=low-speed,usb_packet"
    rows = sigrok(vcd, dec, "usb_packet=packet-out:packet-in:packet-sof:packet-setup:packet-data0:packet-data1:"
                  "packet-ack:packet-nak:packet-stall:packet-nyet:packet-pre:packet-err:packet-invalid:packet-reserved")
    want, ntok, ndat = [], 0, 0
    for p in exp["packets"]:
        if p["dir"] == "note":
            continue
        name = PID[p["pid"]]
        if p["kind"] == "token":
            want.append(f"{name} ADDR {p['addr']} EP {p['ep']}")
            ntok += 1
        elif p["kind"] == "data":
            want.append(f"{name} [ {hexs(bytes.fromhex(p['data']))} ]".replace("[  ]", "[ ]"))
            ndat += 1
        else:
            want.append(name)
    got = [re.sub(r"\s+", " ", t).strip() for t in texts(rows)]
    want = [re.sub(r"\s+", " ", t).strip() for t in want]
    if got != want:
        n = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
        errs.append(f"USB packets differ at #{n}: sigrok {got[n:n + 3]} vs expected {want[n:n + 3]} ({len(got)} vs {len(want)})")
    bad = sigrok(vcd, dec, "usb_packet=sync-err:crc5-err:crc16-err:packet-err:packet-invalid")
    if bad:
        errs.append(f"USB: sigrok reports errors {texts(bad)[:3]}")
    ok5 = len(sigrok(vcd, dec, "usb_packet=crc5-ok"))
    ok16 = len(sigrok(vcd, dec, "usb_packet=crc16-ok"))
    if (ok5, ok16) != (ntok, ndat):
        errs.append(f"USB: sigrok verified {ok5} CRC5 / {ok16} CRC16, expected {ntok} / {ndat}")
    sig = sigrok(vcd, dec + ",usb_request", "usb_request=errors")
    if sig:
        errs.append(f"USB request layer errors: {texts(sig)[:3]}")
    return errs


# ------------------------------------------------------------------------------------------------------------ CAN
def check_can(vcd, exp):
    from crccheck.crc import Crc15   # third-party CRC-15/CAN (check 0x059E, matches the RevEng catalogue)
    errs = []
    dec = f"can:can_rx=can:nominal_bitrate={exp['baud']}"
    rows = sigrok(vcd, dec, "can=sof:eof:id:full-id:ide:rtr:dlc:data:crc-sequence:ack-slot")
    frames, cur = [], None
    for _, _, t in rows:
        if t == "Start of frame":
            cur = dict(data=[], base=None, full=None, ext=False, rtr=False, dlc=None, crc=None, ack=None)
        elif cur is None:
            continue
        elif t.startswith("Identifier:"):
            cur["base"] = int(t.split("(")[0].split(":")[1])
        elif t.startswith("Full Identifier:"):
            cur["full"] = int(t.split("(")[0].split(":")[1])
        elif t.startswith("Identifier extension bit"):
            cur["ext"] = "extended" in t
        elif t.startswith("Remote transmission request"):
            cur["rtr"] = "remote frame" in t
        elif t.startswith("Data length code"):
            cur["dlc"] = int(t.split(":")[1])
        elif t.startswith("Data byte"):
            cur["data"].append(int(t.split("0x")[1], 16))
        elif t.startswith("CRC-15 sequence"):
            cur["crc"] = int(t.split("0x")[1], 16)
        elif t.startswith("ACK slot"):
            cur["ack"] = t.split(":")[1].strip()
        elif t == "End of frame":
            frames.append(cur)
            cur = None
    want = exp["frames"]
    if len(frames) != len(want):
        errs.append(f"CAN: sigrok decoded {len(frames)} frames, {len(want)} were sent")
    for i, (f, w) in enumerate(zip(frames, want)):
        cid = f["full"] if f["ext"] else f["base"]
        mine = (cid, f["ext"], f["rtr"], f["dlc"], bytes(f["data"]).hex())
        if mine != (w["id"], w["ext"], w["rtr"], w["dlc"], w["data"]):
            errs.append(f"CAN frame {i}: sigrok {mine} vs sent {(w['id'], w['ext'], w['rtr'], w['dlc'], w['data'])}")
        if (f["ack"] or "").upper() != ("ACK" if w["acked"] else "NACK"):
            errs.append(f"CAN frame {i}: ACK slot {f['ack']!r}, expected acked={w['acked']}")
        # CRC-15 over SOF..data, rebuilt from the decoded fields; zero left padding does not change a CRC with init 0
        b = lambda v, n: [int(x) for x in f"{v:0{n}b}"]  # noqa: E731
        if f["ext"]:   # SOF, base id, SRR=1, IDE=1, extended id, RTR, r1=0, r0=0
            bits = [0] + b(f["base"], 11) + [1, 1] + b(f["full"] & 0x3FFFF, 18) + [int(f["rtr"]), 0, 0]
        else:          # SOF, id, RTR, IDE=0, r0=0
            bits = [0] + b(f["base"], 11) + [int(f["rtr"]), 0, 0]
        bits += b(f["dlc"], 4) + [x for byte in f["data"] for x in b(byte, 8)]
        bits = [0] * (-len(bits) % 8) + bits
        crc = Crc15.calc(bytes(int("".join(map(str, bits[k:k + 8])), 2) for k in range(0, len(bits), 8)))
        if crc != f["crc"]:
            errs.append(f"CAN frame {i} (id {cid:#x}): CRC on the wire {f['crc']:#06x}, third-party CRC-15 {crc:#06x}")
    warn = texts(sigrok(vcd, dec, "can=warnings"))
    if warn:
        errs.append(f"CAN decoder warnings: {warn[:4]}")
    return errs


# --------------------------------------------------------------------------------------------------------- 1-Wire
def check_onewire(vcd, exp):
    errs = []
    dec = "onewire_link:owr=owr:overdrive=no,onewire_network"
    link = texts(sigrok(vcd, dec, "onewire_link=bit:reset:presence:warnings"))
    if "Presence: true" not in link:
        errs.append("1-Wire: no presence pulse decoded")
    if any("Time slot" in t or "arning" in t for t in link):
        errs.append(f"1-Wire link warnings: {[t for t in link if 'Time slot' in t][:2]}")
    bits = [int(t.split(":")[1]) for t in link if t.startswith("Bit:")]
    data = bytes(sum(b << i for i, b in enumerate(bits[k:k + 8])) for k in range(0, len(bits) - 7, 8))
    want = bytes([exp["command"]]) + bytes.fromhex(exp["rom"])
    if data != want:
        errs.append(f"1-Wire bytes {data.hex()} != command+ROM {want.hex()}")
    net = texts(sigrok(vcd, dec, "onewire_network=text"))
    if not any("Read ROM" in t and f"0x{exp['command']:02x}" in t for t in net):
        errs.append(f"1-Wire network layer did not report READ ROM: {net[:4]}")
    return errs


# ------------------------------------------------------------------------------------------------------------ PS/2
def vcd_events(path):
    hdr, ev, t = [], [], 0
    started = False
    for line in open(path, encoding="ascii"):
        s = line.strip()
        if not started:
            hdr.append(line)
            started = s.startswith("$enddefinitions")
        elif s.startswith("#"):
            t = int(s[1:])
        elif s:
            ev.append((t, s))
    return hdr, ev


def check_ps2(vcd, exp, tmp):
    """Slice the capture into frames (idle gaps with both lines high), each slice ending with the first falling clock
    edge of the next one; decode every slice and take its first frame."""
    hdr, ev = vcd_events(vcd)
    st, starts, last_t = {"!": "1", '"': "1"}, [0], None
    for i, (t, s) in enumerate(ev):
        if last_t is not None and t - last_t > 30_000 and st["!"] == "1" and st['"'] == "1":
            if any(ev[x][0] != ev[starts[-1]][0] for x in range(starts[-1], i)):   # not just the initial levels
                starts.append(i)                  # first event after an idle gap = start of a new frame
        st[s[1]] = s[0]
        last_t = t
    words, errs = [], []
    for k, a in enumerate(starts):
        b = len(ev)
        if k + 1 < len(starts):                   # include the next frame's first falling clock edge
            b = next(j for j in range(starts[k + 1], len(ev)) if ev[j][1] == "0!") + 1
        init = {"!": "1", '"': "1"}
        for _, s in ev[:a]:
            init[s[1]] = s[0]
        p = os.path.join(tmp, f"ps2_{k}.vcd")
        with open(p, "w", encoding="ascii") as f:
            f.writelines(hdr)
            f.write(f"#{max(ev[a][0] - 100, 0)}\n" + "".join(f"{v}{n}\n" for n, v in init.items()))
            t0 = None
            for t, s in ev[a:b]:
                if t != t0:
                    f.write(f"#{t}\n")
                    t0 = t
                f.write(s + "\n")
            if k + 1 == len(starts):   # last frame: the decoder only finishes it on one more falling clock edge
                f.write(f"#{t0 + 20000}\n1!\n#{t0 + 25000}\n0!\n")
            f.write(f"#{t0 + 40000}\n")          # the last edge needs a sample after it
        rows = texts(sigrok(p, "ps2:clk=clk:data=data", "ps2=word:parity-ok:parity-err:start-bit:stop-bit"))
        m = re.match(r"Data: ([0-9a-f]{2})", rows[1]) if len(rows) >= 4 and rows[0] == "Start bit" else None
        words.append((int(m.group(1), 16), rows[2], rows[3]) if m else None)
    exp_seq = exp["device_to_host"] + exp["host_to_device"] + exp["device_reply"]
    got = [w[0] if w else None for w in words]
    if got != exp_seq:
        errs.append(f"PS/2 words {[f'{g:02X}' if g is not None else None for g in got]} != {hexs(exp_seq)}")
    if any(w and (w[1] != "Parity OK" or w[2] != "Stop bit") for w in words):
        errs.append(f"PS/2 parity/stop problems: {words}")
    return errs


# ------------------------------------------------------------------------------------------------------ JTAG / SWD
def check_jtag(vcd, exp):
    rows = texts(sigrok(vcd, "jtag:tdi=tdi:tdo=tdo:tck=tck:tms=tms", "jtag=bitstring-tdi:bitstring-tdo"))
    # annotations come as TDI,TDO pairs per scan
    scans = []
    for i in range(0, len(rows), 2):
        a = re.match(r"(IR|DR) TDI: [01]+ \(0x([0-9a-f]+)\), (\d+) bits", rows[i])
        b = re.match(r"(IR|DR) TDO: [01]+ \(0x([0-9a-f]+)\), (\d+) bits", rows[i + 1]) if i + 1 < len(rows) else None
        if not (a and b):
            return [f"JTAG: annotation pairing broken at {rows[i:i + 2]}"]
        scans.append((a.group(1), int(a.group(3)), int(a.group(2), 16), int(b.group(2), 16)))
    want = [(s["reg"], s["bits"], s["tdi"], s["tdo"]) for s in exp["scans"]]
    if scans != want:
        return [f"JTAG scans {[(r, n, hex(a), hex(b)) for r, n, a, b in scans]} != {[(r, n, hex(a), hex(b)) for r, n, a, b in want]}"]
    return []


def check_swd(vcd, exp):
    errs = []
    dec = "swd:swclk=swclk:swdio=swdio"
    rows = texts(sigrok(vcd, dec, "swd=reset:enable:read:write:ack:data"))
    want = ["LINERESET", "JTAG->SWD", "LINERESET"]
    names = {(0, 1, 0): "IDCODE", (0, 0, 4): "W CTRL/STAT", (0, 1, 4): "R CTRL/STAT"}
    for r in exp["requests"]:
        want += [names[(r["apndp"], r["rnw"], r["addr"])], "OK" if r["ack"] == 1 else f"ack {r['ack']}", f"0x{r['data']:08x}"]
    if rows != want:
        errs.append(f"SWD decoded {rows} != expected {want}")
    if sigrok(vcd, dec, "swd=parity"):
        errs.append("SWD: sigrok reports a parity error")
    return errs


def check_ws2812(vcd, exp):
    rows = texts(sigrok(vcd, "rgb_led_ws281x:din=din", "rgb_led_ws281x=rgb:reset"))
    want = []
    for s in exp["strings"]:
        # the repo sends G,R,B bytes; sigrok shows #RRGGBB (it assumes the WS2812 GRB order itself)
        want += [f"#{r:02x}{g:02x}{b:02x}" for g, r, b in s] + ["RESET"]
    # the first RESET (before the first string) comes from the idle line: drop leading RESETs
    while rows and rows[0] == "RESET":
        rows = rows[1:]
    return [] if rows == want else [f"WS2812 decoded {rows} != expected {want}"]


def check_dmx512(vcd, exp):
    """sigrok's dmx512 decoder: every break and MAB seen, the start code and slot values equal to what was sent, no
    error annotation. The decoder (0.5.3) only ends a packet after 512 slots, so the short packet's slots are decoded
    as the continuation of a new break/MAB and its last slot is the last annotation."""
    errs = []
    rows = sigrok(vcd, "dmx512:dmx=dmx", "dmx512=break:mab:start-code:channel:data")
    kinds = {}
    for _, _, t in rows:
        kinds.setdefault(t.split(" ")[0], []).append(t)
    if kinds.get("Break", []) != ["Break"] * len(exp["packets"]):
        errs.append(f"DMX: {len(kinds.get('Break', []))} breaks decoded, {len(exp['packets'])} sent")
    if kinds.get("MAB", []) != ["MAB"] * len(exp["packets"]):
        errs.append(f"DMX: {len(kinds.get('MAB', []))} MABs decoded")
    bad = sigrok(vcd, "dmx512:dmx=dmx", "dmx512=error")        # the decoder's own error annotation class
    if bad:
        errs.append(f"DMX decoder errors: {texts(bad)[:3]}")
    got = [int(t.split(" / ")[0]) for _, _, t in rows if re.fullmatch(r"\d+ / 0x[0-9a-f]+", t)]
    want = [b for p in exp["packets"] for b in p]
    if got != want:
        n = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
        errs.append(f"DMX: decoded {len(got)} bytes, sent {len(want)}; first difference at {n}")
    return errs


# ------------------------------------------------------------------------------------------------------------ main
def scenarios(tmp):
    s = {"uart_tx": lambda v, e: check_uart(v, e, "txd"), "uart_rx": lambda v, e: check_uart(v, e, "rxd")}
    for m in range(4):
        s[f"spi_ctrl_mode{m}"] = lambda v, e, m=m: check_spi(v, e, m)
    s["spi_target"] = lambda v, e: check_spi(v, e, 0)
    for n in ("i2c_ctrl_100k", "i2c_ctrl_400k", "i2c_ctrl_1M", "i2c_target_100k", "i2c_target_400k"):
        s[n] = check_i2c
    s["usb_enumeration"] = check_usb
    # four protocols on four lanes at once, one capture, four decoders (UART, SPI, I2C, CAN)
    s["concurrent_nominal"] = lambda v, e: (check_uart(v, e["uart"], "txd") + check_spi(v, e["spi"], 0)
                                            + check_i2c(v, e["i2c"]) + check_can(v, e["can"]))
    s["can_rx"] = check_can
    s["can_tx"] = check_can
    s["onewire"] = check_onewire
    s["ps2"] = lambda v, e: check_ps2(v, e, tmp)
    s["jtag"] = check_jtag
    s["swd"] = check_swd
    s["ws2812"] = check_ws2812
    s["dmx512"] = check_dmx512
    return s


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "xcheck"), help="directory for the VCD/JSON files")
    ap.add_argument("--no-sim", action="store_true", help="decode the files already in --out")
    ap.add_argument("-k", dest="filt", help="regex selecting scenarios")
    a = ap.parse_args()
    if not shutil.which("sigrok-cli"):
        print("sigrok-cli not found (apt install sigrok-cli)")
        return 2
    if not a.no_sim:
        if not a.filt:
            shutil.rmtree(a.out, ignore_errors=True)
        env = dict(os.environ, XCHECK_OUT=os.path.abspath(a.out))
        r = subprocess.run([sys.executable, os.path.join(ROOT, "test", "run.py"), "xcheck_scenarios"] +
                           (["-k", a.filt] if a.filt else []), env=env)
        if r.returncode:
            print("scenario simulation failed")
            return r.returncode
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for name, fn in scenarios(tmp).items():
            if a.filt and not re.search(a.filt, name):
                continue
            vcd, js = os.path.join(a.out, name + ".vcd"), os.path.join(a.out, name + ".json")
            if not (os.path.exists(vcd) and os.path.exists(js)):
                print(f"FAIL {name}: no capture in {a.out}")
                failed += 1
                continue
            with open(js, encoding="utf-8") as f:
                exp = json.load(f)
            try:
                errs = fn(vcd, exp)
            except Exception as e:  # noqa: BLE001
                errs = [f"{type(e).__name__}: {e}"]
            print(("PASS " if not errs else "FAIL ") + name)
            for e in errs:
                print("     " + e)
            failed += bool(errs)
    print(f"{failed} scenario(s) disagree with sigrok" if failed else "all scenarios agree with sigrok's decoders")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
