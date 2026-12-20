#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Teeth check of the formal properties: plants one bug at a time in a COPY of the RTL
(under build/formal_teeth, never in src/) and requires the named task to FAIL.
    python formal/teeth.py [-j 4]
Run from the repository root with the oss-cad-suite on PATH (. scripts/env.sh)."""
import argparse, concurrent.futures as cf, os, shutil, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
L, T, B, A = "lane.sv", "lane_timer.sv", "lane_bitio.sv", "lane_alu.sv"
F, S = "sync_fifo.sv", "host_spi.sv"
# (name, sby file, task, rtl file, old, new)
M = [
 ("T1 S-bit issues without tick", "lane.sby", "grid", L, "issue   = exec && !stall && (!s_bit || tick_av);", "issue   = exec && !stall;"),
 ("T1 tick not consumed", "lane.sby", "grid", T, "pend <= consume ? (pend && tick) : tick_av;", "pend <= tick_av;"),
 ("T2 DLY.T never sets late", "lane.sby", "late", L, "|| (exec && (op == isa::OP_DLY) && ir[8] && tick_av);", ";"),
 ("T2 late ignores pend", "lane.sby", "late", L, "late   <= (consume && pend && !wait_timeout)", "late   <= (consume && !u_timer.tick && !wait_timeout)"),
 ("T2 tick one cycle late", "lane.sby", "late", T, "(tcnt == 16'd0);\n    assign tick_av", "(tcnt == 16'd1);\n    assign tick_av"),
 ("T2 SYNC phase off by one", "lane.sby", "late", T, "tcnt <= phase_m1;", "tcnt <= phase;"),
 ("T2 period reload off by one", "lane.sby", "late", T, "tcnt <= period - 16'd1 + {15'd0, acc_sum[8]};", "tcnt <= period + {15'd0, acc_sum[8]};"),
 ("T2 late sticky lost", "lane.sby", "late", L, "|| (late && !late_clr);", ";"),
 ("T2k late never set (closed-form k-th grid)", "lane.sby", "latek", L, "late   <= (consume && pend && !wait_timeout)", "late   <= 1'b0"),
 ("T3 taken BR stalls a cycle", "lane.sby", "single", L, "isa::OP_WAIT: stall = !cond && !wait_timeout;", "isa::OP_WAIT: stall = !cond && !wait_timeout;\n            isa::OP_BR:   stall = cond && !u_timer.dact;"),
 ("T3 BR target off by one", "lane.sby", "single", L, "isa::OP_BR:   npc = cond ? pc_rel : pc_inc;", "isa::OP_BR:   npc = cond ? pc_rel + 9'd1 : pc_inc;"),
 ("T3 OUT stalls on stuff bit", "lane.sby", "single", L, "isa::OP_OUT:  stall = !sh_extra && (ocnt == 4'd0);", "isa::OP_OUT:  stall = (ocnt == 4'd0);"),
 ("T3 CALL link wrong", "lane.sby", "single", L, "lr <= pc_inc;", "lr <= pc;"),
 ("T4 paused lane still drives outputs", "lane.sby", "out", L, "end else if (issue) begin\n            if (is_out || is_in) begin", "end else if (issue || (state == isa::ST_EXEC && !go)) begin\n            if (is_out || is_in) begin"),
 ("T4 SETP also writes oe", "lane.sby", "out", L, "else        out <= (out & ~ir[9:5]) | (ir[4:0] & ir[9:5]);", "else begin out <= (out & ~ir[9:5]) | (ir[4:0] & ir[9:5]); oe[0] <= ir[0]; end"),
 ("T4 IN touches D0", "lane.sby", "out", L, "if (is_out || is_in) begin\n                case (ir[10:9])", "if (is_in) out[0] <= !out[0];\n            if (is_out || is_in) begin\n                case (ir[10:9])"),
 ("T5 IN pushes into full FIFO", "lane.sby", "fifo", L, "isa::OP_IN:   stall = !sh_extra && m_apush && in_done && rx_full;", "isa::OP_IN:   stall = 1'b0;"),
 ("T5 autopull pops empty FIFO", "lane.sby", "fifo", L, "(ocnt == 4'd0) && !otag && !tx_empty && !osr_claimed;", "(ocnt == 4'd0) && !otag && !osr_claimed;"),
 ("T5 PSH ignores full", "lane.sby", "fifo", L, "|| ((ms_push || ms_psh) && rx_full);", "|| ((ms_push) && rx_full);"),
 ("T5 MTS OSR loads 9 bits", "lane.sby", "fifo", B, "ocnt <= 4'd8;\n                        otag <= ra[8];", "ocnt <= 4'd9;\n                        otag <= ra[8];"),
 ("TM TRACK reload off by one", "lane.sby", "timer", T, "tcnt <= half_m1;", "tcnt <= half_m1 + 16'd1;"),
 ("EQ ALU ADDI sign extension from bit 6", "equiv/equiv.sby", "corr", A, "{{8{imm[7]}}, imm}", "{{8{imm[6]}}, imm}"),
 ("EQ timer TRACK reload off by one", "equiv/equiv.sby", "corr", T, "tcnt <= half_m1;", "tcnt <= half_m1 + 16'd1;"),
 ("EQ bitio CRC tap on bit 1", "equiv/equiv.sby", "corr", B, "(crc[0] ^ sbit)", "(crc[1] ^ sbit)"),
 ("F1 FIFO overwrites when full", "fifo.sby", "prove", F, "assign do_push = push && !full;", "assign do_push = push;"),
 ("F2 FIFO read pointer skips", "fifo.sby", "prove", F, "if (do_pop)  rptr <= rptr + 1'b1;", "if (do_pop)  rptr <= rptr + 1'b1 + (level == 4'd5);"),
 ("F3 FIFO level wrong on push+pop", "fifo.sby", "prove", F, "if (do_push && !do_pop)      level <= level + 1'b1;", "if (do_push)      level <= level + 1'b1;"),
 ("S1 commit not gated by load", "spi.sby", "prove", S, "assign rd_commit = rise && (bit_cnt == 3'd0) && is_data;", "assign rd_commit = rise && (bit_cnt == 3'd0) && got_cmd;"),
 ("S2 is_data survives CS_n high", "spi.sby", "prove", S, "if (rst || !active) begin\n            bit_cnt  <= 3'd0;\n            sh_in    <= 7'd0;\n            sh_out   <= 8'd0;\n            got_cmd  <= 1'b0;\n            is_write <= 1'b0;\n            is_data  <= 1'b0;", "if (rst || !active) begin\n            bit_cnt  <= 3'd0;\n            sh_in    <= 7'd0;\n            sh_out   <= 8'd0;\n            got_cmd  <= 1'b0;\n            is_write <= 1'b0;"),
 ("S3 commit twice per byte", "spi.sby", "prove", S, "assign rd_commit = rise && (bit_cnt == 3'd0) && is_data;", "assign rd_commit = rise && (bit_cnt[1:0] == 2'd0) && is_data;"),
]
def run(i, m):
    name, sby, task, rtl, old, new = m
    d = os.path.join(ROOT, "build", "formal_teeth", f"m{i:02d}")
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(os.path.join(ROOT, "formal"), os.path.join(d, "formal"), ignore=shutil.ignore_patterns("*.py"))
    os.makedirs(os.path.join(d, "src"))
    for f in os.listdir(os.path.join(ROOT, "src")):
        shutil.copy(os.path.join(ROOT, "src", f), os.path.join(d, "src", f))
    p = os.path.join(d, "src", rtl); s = open(p, newline="").read().replace("\r\n", "\n")
    if old not in s: return name, task, "BADPATCH"
    open(p, "w", newline="").write(s.replace(old, new, 1))
    r = subprocess.run(["sby", "-f", "-d", os.path.join(d, "w"), os.path.basename(sby), task],
                       cwd=os.path.join(d, "formal", os.path.dirname(sby)),
                       capture_output=True, text=True)
    out = r.stdout
    if "DONE (FAIL" in out: res = "CAUGHT"
    elif "DONE (PASS" in out: res = "SURVIVED"
    else: res = "UNKNOWN"
    return name, task, res
if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("-j", type=int, default=4); ap.add_argument("-k", default=""); a = ap.parse_args()
    M[:] = [m for m in M if a.k in m[0]]
    bad = 0
    with cf.ThreadPoolExecutor(a.j) as ex:
        for name, task, res in ex.map(lambda t: run(*t), enumerate(M)):
            print(f"{res:9s} {task:7s} {name}", flush=True)
            bad += res != "CAUGHT"
    print(f"TEETH: {len(M)-bad}/{len(M)} mutants caught")
    sys.exit(1 if bad else 0)
