#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Mutation test of the lockstep check: plants one bug at a time in a copy of the
RTL and requires the check to fail. A surviving mutant is a hole in the verification.
A mutant with a fifth field "blocks" is one the random lockstep cannot see (it needs a directed situation, e.g. a
full RX FIFO with a mode bit off); there the block tests (test/run.py --blocks) must fail instead.

    python scripts/mutate.py [-j 6] [--seeds 10] [--cycles 4000]
"""
import argparse
import concurrent.futures as cf
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
L, T, B, A = "lane.sv", "lane_timer.sv", "lane_bitio.sv", "lane_alu.sv"
C, F = "metronome_core.sv", "sync_fifo.sv"
MUTANTS = [
    ("tick one cycle late", T, "(tcnt == 16'd0);", "(tcnt == 16'd1);"),
    ("pend survives consume", T, "pend <= consume ? (pend && tick) : tick_av;", "pend <= tick_av;"),
    ("late also on wait timeout", L, "(consume && pend && !wait_timeout)", "(consume && pend)"),
    ("late never set by DLY.T", L, "|| (exec && (op == isa::OP_DLY) && ir[8] && tick_av);", ";"),
    ("fraction carry dropped", T, "+ {15'd0, acc_sum[8]}", ""),
    ("SYNC keeps fraction", T, "tcnt <= phase_m1;\n                acc  <= 8'd0;", "tcnt <= phase_m1;"),
    ("TRACK reload off by one", T, "tcnt <= half_m1;", "tcnt <= half_m1 + 16'd1;"),
    ("TRACK edge loses to tick", T, "if (m_track && edge0 && timer_on)", "if (m_track && edge0 && timer_on && !tick)"),
    ("SYNC 3/4 wrong", T, "(ir[1] ? {1'b0, period, 1'b0} : 18'd0)", "(ir[1] ? {2'b00, period} : 18'd0)"),
    ("S bit honoured on BR", L, "(op != isa::OP_BR) && ", ""),
    ("autopull ignores tag", L, "(ocnt == 4'd0) && !otag && !tx_empty && !osr_claimed", "(ocnt == 4'd0) && !tx_empty && !osr_claimed"),
    ("autopull races PULL", L, "&& !tx_empty && !osr_claimed;", "&& !tx_empty;"),
    ("oe ignores autopull", L, "(ocnt == 4'd0) && !(m_apull && !otag && !tx_empty);", "(ocnt == 4'd0);"),
    ("NRZI decode uses wrong level", B, "isa::CODE_NRZI: ibit = (ix == lvl);", "isa::CODE_NRZI: ibit = (ix != lvl);"),
    ("drop does not update level", B, "if (issue && is_in && !sh_wide) lvl <= ix;", "if (issue && is_in && !sh_wide && !sh_extra) lvl <= ix;"),
    ("stuff sends same bit", B, "sh_extra ? !last_bit : od[0]", "sh_extra ? last_bit : od[0]"),
    ("run does not saturate", B, "(run_len == 3'd7) ? 3'd7", "(run_len == 3'd7) ? 3'd0"),
    ("run restart value", B, "{2'b00, m_same}", "3'd0"),
    ("CRC taps wrong bit", B, "(crc[0] ^ sbit)", "(crc[1] ^ sbit)"),
    ("pair drives same level", L, "<= !olevel;", "<= olevel;"),
    ("MSB nibble order", B, "{isr[3:0], id}", "{isr[3:0], id[0], id[3:1]}"),
    ("DJNZ stops at zero late", L, "(ra != 16'd1)", "(ra != 16'd0)"),
    ("CMPI carry from sum", L, "flag_c <= alu_cout;", "flag_c <= alu_sum[15];"),
    ("SHLB ignores bit", A, "(fn == isa::FN_SHLB) && last_bit", "1'b0"),
    ("reserved ALU fn writes", L, "issue && fn_valid && (fn", "issue && (fn"),
    ("LD offset dropped", L, "rb[8:0] + {5'd0, ir[3:0]}", "rb[8:0] + {6'd0, ir[2:0]}"),
    ("call links to itself", L, "lr <= pc_inc;", "lr <= pc;"),
    ("evt clear beats set", L, "evt_set || (evt && !evt_used)", "(evt_set || evt) && !evt_used"),
    ("MTS CNT beats autopull", B, "(auto_pull || (issue && ms_pull))", "((auto_pull && !(issue && is_mts && ir_lo == isa::SR_CNT)) || (issue && ms_pull))"),
    ("DLY restarts when paused", T, "dact <= (dly_left != 8'd0);", "dact <= (dly_left != 8'd0) && (dcnt != 8'd2);"),
    ("push keeps icnt", B, "if (issue && ms_push) icnt <= 4'd0;", ""),
    ("FIFO accepts push when full", F, "push && !full", "push"),
    ("linked lane ignores full", C, "((dest & tx_full) != 4'd0)", "1'b0"),
    ("linked data also in RX", C, "l_push[n] && !linked[n]", "l_push[n]"),
    ("event goes to wrong lane", C, "evt_lane[0][n] ||", "evt_lane[0][3-n] ||"),
    ("reset lane still signals events", C, "evt_out[n] & {4{!lrst[n]}}", "evt_out[n]"),
    ("reset lane still stores", C, "(c_we && !lrst[n])", "c_we"),
    ("reset lane still pushes to its link", C, "&& !lrst[src[n][1:0]]", ""),
    ("lane id wrong", C, ".lane_id   (ID ", ".lane_id   (~ID"),
    # block-test mutants: the lockstep never has IN with APUSH off, 8 bits in the ISR and RX full together
    ("IN stalls on full RX with APUSH off", L, "!sh_extra && m_apush && in_done && rx_full",
     "!sh_extra && in_done && rx_full", "blocks"),
]


def run(job):
    """Try the normal seed count first; a mutant that survives gets one longer try with more seeds."""
    i, m, seeds, cycles, more = job
    res = run_once((i, m, seeds, cycles))
    return run_once((i, m, more, cycles)) if res[1] == "SURVIVED" and more > seeds else res


def run_once(job):
    i, (name, fn, old, new, *how), seeds, cycles = job
    base = os.path.join(ROOT, "build", "mutants", f"m{i}")
    shutil.rmtree(base, ignore_errors=True)
    src = os.path.join(base, "src")
    shutil.copytree(os.path.join(ROOT, "src"), src)
    p = os.path.join(src, fn)
    text = open(p, encoding="utf8").read()
    if text.count(old) < 1:
        return name, "STALE", "pattern not found"
    open(p, "w", encoding="utf8", newline="\n").write(text.replace(old, new))
    if how == ["blocks"]:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "test", "run.py"), "--blocks", "-j", "1"],
                           capture_output=True, text=True, env=dict(os.environ, BLOCKS_SRC=src))
        if "TESTBENCH_RESULT" not in r.stdout:
            return name, "BROKEN", (r.stdout + r.stderr)[-300:]
        shutil.rmtree(base, ignore_errors=True)
        failed = r.stdout.count("\nFAIL ")
        return name, ("caught" if failed else "SURVIVED"), f"{failed} block tests failed"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "lockstep.py"), "--seeds", str(seeds), "--cycles",
                        str(cycles), "-j", "1", "--src", src, "--work", os.path.join(base, "w")],
                       capture_output=True, text=True)
    if "cycles x 4 lanes compared" not in r.stdout or "simulation failed" in r.stdout:
        return name, "BROKEN", (r.stdout + r.stderr)[-300:]
    shutil.rmtree(base, ignore_errors=True)
    fails = r.stdout.count("FAIL seed")
    return name, ("caught" if fails else "SURVIVED"), f"{fails}/{seeds} seeds"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-j", type=int, default=6)
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--more", type=int, default=40, help="seeds for the second try of a mutant that survived")
    ap.add_argument("--cycles", type=int, default=4000)
    ap.add_argument("-k", default="", help="only mutants whose name contains this")
    a = ap.parse_args()
    jobs = [(i, m, a.seeds, a.cycles, a.more) for i, m in enumerate(MUTANTS) if a.k in m[0]]
    bad = 0
    with cf.ThreadPoolExecutor(a.j) as ex:
        for name, res, info in ex.map(run, jobs):
            bad += res != "caught"
            print(f"{res:8} {name}  ({info})", flush=True)
    print(f"{len(jobs) - bad}/{len(jobs)} mutants caught")
    print("TESTBENCH_RESULT: " + ("PASS" if bad == 0 else "FAIL"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
