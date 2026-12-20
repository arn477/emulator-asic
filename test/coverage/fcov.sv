// SPDX-License-Identifier: Apache-2.0
`timescale 1ns / 1ps
`default_nettype none

/*
 * Functional-coverage monitor for scripts/coverage.py. It is an extra root module that only READS
 * the design through hierarchical references (it never drives anything), so it works next to any
 * testbench. Compile with -DCORE=<path to metronome_core> (tb.user_project.u_core for the cocotb
 * testbench, tb_lockstep.dut.u_core for the lockstep testbench) and run with +FCOV=<file>.
 *
 * Every bin is a (category, value) pair. Hit counts are written, one "cat val count" line per
 * non-zero bin, when the simulation ends. scripts/coverage.py decodes the numbers.
 * Instruction bins are sampled when an instruction ISSUES (not while it stalls) on any lane.
 */
`ifndef CORE
`define CORE tb.user_project.u_core
`endif

module fcov;
    // Categories (keep in sync with BINS in scripts/coverage.py)
    localparam int C_OP = 0,  C_OUT_CW = 1, C_OUT_SIDE = 2, C_OUT_FLAG = 3, C_OUT_SLOT = 4,
                   C_IN_CW = 5, C_IN_SIDE = 6, C_IN_FLAG = 7, C_IN_SLOT = 8, C_SET = 9,
                   C_WAIT = 10, C_WAITT = 11, C_BR = 12, C_BRTAKEN = 13, C_JMP = 14, C_ALU = 15,
                   C_MEM = 16, C_SREG = 17, C_MISC = 18, C_CTL = 19, C_SYNC = 20, C_DLY = 21,
                   C_MODE = 22, C_STALL = 23, C_COND = 24, C_HWR = 25, C_HRD = 26, C_SRC = 27,
                   C_INSEL = 28, C_PIN = 29, C_EVENT = 30;

    int cnt [0:32767];
    int fd;
    integer fi;
    reg [8*256-1:0] path;

    task automatic hit(input int cat, input int val);
        cnt[(cat << 10) | (val & 1023)] = cnt[(cat << 10) | (val & 1023)] + 1;
    endtask

    initial begin
        for (int i = 0; i < 32768; i++) cnt[i] = 0;
    end

    final begin
        if ($value$plusargs("FCOV=%s", path)) begin
            fd = $fopen(path, "a");
            for (fi = 0; fi < 32768; fi = fi + 1)
                if (cnt[fi] != 0) $fwrite(fd, "%0d %0d %0d\n", fi >> 10, fi & 1023, cnt[fi]);
            $fclose(fd);
        end
    end

    wire clk = `CORE.clk;

    genvar g;
    generate
        for (g = 0; g < 4; g++) begin : ln
            `define L `CORE.lanes[g].u_lane
            wire [15:0] ir = `L.ir;
            wire [3:0]  op = `L.op;
            wire        iss = `L.issue;
            reg         late_q = 1'b0;
            reg         halted_q = 1'b0;

            always @(posedge clk) begin
                // ---- instructions
                if (iss) begin
                    hit(C_OP, {op, `L.s_bit});
                    case (op)
                        isa::OP_OUT: begin
                            hit(C_OUT_CW, {ir[6:5], ir[1:0]});
                            hit(C_OUT_SIDE, ir[10:9]);
                            if (ir[4]) hit(C_OUT_FLAG, 0);   // p: differential pair
                            if (ir[8]) hit(C_OUT_FLAG, 1);   // c: crc
                            if (ir[7]) hit(C_OUT_FLAG, 2);   // r: run
                            hit(C_OUT_SLOT, ir[3:2]);
                        end
                        isa::OP_IN: begin
                            hit(C_IN_CW, {ir[6:5], ir[1:0]});
                            hit(C_IN_SIDE, ir[10:9]);
                            if (ir[8]) hit(C_IN_FLAG, 1);
                            if (ir[7]) hit(C_IN_FLAG, 2);
                            hit(C_IN_SLOT, ir[3:2]);
                        end
                        isa::OP_SET:  hit(C_SET, ir[10]);
                        isa::OP_WAIT: begin
                            hit(C_WAIT, ir[4:0]);
                            if (ir[5] && !ir[11]) hit(C_WAITT, `L.wait_timeout ? 1 : 0);
                        end
                        isa::OP_BR: begin
                            hit(C_BR, ir[4:0]);
                            hit(C_BRTAKEN, {1'b0, `L.cond});
                        end
                        isa::OP_JMP:  hit(C_JMP, ir[10:9]);
                        isa::OP_DJNZ: hit(C_BRTAKEN, {1'b1, `L.ra != 16'd1});
                        isa::OP_ALU:  hit(C_ALU, ir[9:6]);
                        isa::OP_MEM:  begin
                            hit(C_MEM, {ir[10], `L.ea[8]});
                        end
                        isa::OP_SREG: hit(C_SREG, {ir[10], ir[3:0]});
                        isa::OP_MISC: begin
                            hit(C_MISC, ir[10:8]);
                            if (ir[10:8] == isa::MS_CTL)
                                for (int b = 0; b < 8; b++) if (ir[b]) hit(C_CTL, b);
                            if (ir[10:8] == isa::MS_SYNC) hit(C_SYNC, ir[7]);
                        end
                        isa::OP_DLY: hit(C_DLY, {ir[8], ir[7:0] == 8'd0});
                        default: ;
                    endcase
                end
                // ---- stall causes (instruction waiting, not issued)
                if (`L.exec && `L.stall) begin
                    case (op)
                        isa::OP_OUT:  hit(C_STALL, 0);
                        isa::OP_IN:   hit(C_STALL, 1);
                        isa::OP_WAIT: hit(C_STALL, 2);
                        isa::OP_DLY:  hit(C_STALL, 3);
                        isa::OP_MISC: begin
                            if (`L.ms_pull) hit(C_STALL, 4);
                            if (`L.ms_pop)  hit(C_STALL, 5);
                            if (`L.ms_push) hit(C_STALL, 6);
                            if (`L.ms_psh)  hit(C_STALL, 7);
                        end
                        default: ;
                    endcase
                end
                if (`L.exec && `L.s_bit && !`L.tick_av && !`L.stall) hit(C_STALL, 8);  // @ waiting for a tick
                // ---- timer / mode conditions
                if (`L.go && `L.m_track && `L.edge0 && `L.u_timer.timer_on) hit(C_COND, 0);   // TRACK re-centre
                if (`L.u_timer.tick && `L.u_timer.acc_sum[8])                     hit(C_COND, 1);   // fractional carry tick
                if (`L.go && `L.pend && !`L.u_timer.tick)                 hit(C_COND, 2);   // pending tick held
                if (`L.late && !late_q)                           hit(C_COND, 3);   // LATE set
                if (`L.auto_pull)                                 hit(C_COND, 4);   // automatic pull
                if (`L.rx_push && `L.is_in)                       hit(C_COND, 5);   // automatic push (IN, APUSH)
                if (`L.u_timer.dact && `L.op == isa::OP_DLY && `L.ir[8])  hit(C_COND, 7);   // DLY.T counting
                if (`L.halted && !halted_q)                       hit(C_COND, 8);   // halted by CTL
                if (`L.run && !`L.go)                             hit(C_COND, 9);   // run while halted
                if (`L.exec && `L.s_bit && `L.pend && `L.u_timer.tick)    hit(C_COND, 10);  // @ issues with tick+pend (late)
                if (`L.crc != 32'd0)                              hit(C_COND, 11);  // CRC register used
                for (int b = 0; b < 8; b++) if (`L.mode[b])       hit(C_MODE, b);
                if (`L.run_len == 3'd7)                           hit(C_COND, 12);  // run counter saturated
                if (`L.state == isa::ST_MEM2)                     hit(C_COND, 13);
                late_q   <= `L.late;
                halted_q <= `L.halted;
            end
        end
    endgenerate

    // ---- host interface, links, pins, FIFOs (core level)
    always @(posedge clk) begin
        if (`CORE.h_wr) begin
            hit(C_HWR, `CORE.h_addr);
            if (`CORE.h_addr == 7'h0B) hit(C_HWR, 128 + `CORE.mem_lane);   // MEMDATA per lane
        end
        if (`CORE.h_load) begin
            hit(C_HRD, `CORE.h_addr);
            if (`CORE.h_addr == 7'h0B) hit(C_HRD, 128 + `CORE.mem_lane);
        end
        if (`CORE.h_wr && `CORE.h_insel) begin   // input source values written by the host
            hit(C_INSEL, `CORE.h_wdata[3:0]);
            hit(C_INSEL, `CORE.h_wdata[7:4]);
        end
        if (`CORE.irq_pin) hit(C_EVENT, 20);
        if (|(`CORE.irq & `CORE.irq_en[3:0]))       hit(C_EVENT, 21);   // irq pin via lane irq
        if (|(~`CORE.rx_empty & `CORE.irq_en[7:4])) hit(C_EVENT, 22);   // irq pin via RX not empty
        if (|`CORE.lrst) hit(C_EVENT, 23);
        if (|(`CORE.lrst & `CORE.run)) hit(C_EVENT, 24);                // lane reset while running
        if (|`CORE.evt) hit(C_EVENT, 25);
        if (`CORE.h_wr && `CORE.h_addr == 7'h06 && |`CORE.h_wdata[3:0]) hit(C_EVENT, 28);  // host sets event
    end

    generate
        for (g = 0; g < 4; g++) begin : cl
            reg ovf_q = 1'b0;
            always @(posedge clk) begin
                if (`CORE.tx_full[g])  hit(C_EVENT, g);          // TX FIFO full
                if (`CORE.rx_full[g])  hit(C_EVENT, 4 + g);      // RX FIFO full
                if (`CORE.ovf[g] && !ovf_q) hit(C_EVENT, 8 + g); // TX overflow fault set
                if (`CORE.h_commit && `CORE.h_fifo && `CORE.h_addr[1:0] == 2'd0 && `CORE.h_lane == g
                    && `CORE.rx_empty[g]) hit(C_EVENT, 16 + g);  // host read of an empty RX FIFO
                if (|`CORE.evt_out[g]) hit(C_EVENT, 26);         // event set by a lane CTL
                if (`CORE.lanes[g].u_lane.evt_used) hit(C_EVENT, 27);   // WAIT evt consumed an event
                if (`CORE.src[g][2]) hit(C_SRC, {g[1:0], `CORE.src[g][1:0]});   // lane g fed by lane src
                else                 hit(C_SRC, 16 + g);                        // lane g fed by the host
                if (`CORE.src[g][2] && `CORE.l_push[`CORE.src[g][1:0]]) hit(C_SRC, 32 + g);  // linked push
                ovf_q <= `CORE.ovf[g];
            end
        end
        for (g = 0; g < 8; g++) begin : cu
            always @(posedge clk) begin
                if (`CORE.uio_cfg[g][7]) hit(C_PIN, 0);
                if (`CORE.uio_cfg[g][7] && `CORE.uio_cfg[g][6]) hit(C_PIN, 1);   // open drain
                if (`CORE.uio_cfg[g][7] && `CORE.uio_cfg[g][5]) hit(C_PIN, 2);   // invert
                if (`CORE.uio_cfg[g][7] && `CORE.uio_cfg[g][2:0] >= 3'd5) hit(C_PIN, 3);  // constant slot
                if (`CORE.uio_oe[g]) hit(C_PIN, 4);
            end
        end
        for (g = 0; g < 6; g++) begin : cp
            always @(posedge clk) begin
                if (`CORE.uo_cfg[g][7]) hit(C_PIN, 5);
                if (`CORE.uo_cfg[g][7] && `CORE.uo_cfg[g][5]) hit(C_PIN, 6);
            end
        end
    endgenerate
endmodule
