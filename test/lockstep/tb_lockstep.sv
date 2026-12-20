// SPDX-License-Identifier: Apache-2.0
`timescale 1ns / 1ps
`default_nettype none

/*
 * Random stimulus for the lockstep check. Runs random programs on all four
 * lanes with random pins and random host traffic, and writes one trace line per
 * clock: the inputs of that cycle and the whole state of every lane.
 * scripts/lockstep.py replays the trace on the golden model and compares.
 *
 * Host register strobes are forced at the output of the SPI block, so they can
 * hit any cycle. The SPI block itself is covered by test_host.py.
 */
module tb_lockstep;

    logic       clk   = 1'b0;
    logic       rst_n = 1'b0;
    logic [7:0] ui    = 8'h04;
    logic [7:0] uio   = 8'h00;

    tt_um_metronome dut (
        .ui_in   (ui   ),
        .uo_out  (     ),
        .uio_in  (uio  ),
        .uio_out (     ),
        .uio_oe  (     ),
        .ena     (1'b1 ),
        .clk     (clk  ),
        .rst_n   (rst_n)
    );

    always #5 clk = !clk;

    // ------------------------------------------------------------------
    // Host strobes
    // ------------------------------------------------------------------
    logic       h_wr     = 1'b0;
    logic       h_load   = 1'b0;
    logic       h_commit = 1'b0;
    logic [6:0] h_addr   = 7'd0;
    logic [7:0] h_wdata  = 8'd0;
    initial begin
        force dut.u_core.h_wr     = h_wr;
        force dut.u_core.h_load   = h_load;
        force dut.u_core.h_commit = h_commit;
        force dut.u_core.h_addr   = h_addr;
        force dut.u_core.h_wdata  = h_wdata;
    end

    int          fd = 0;
    int          cycles;
    int          seed;
    int          pin_rate;
    int          links;
    int          rst_rate;
    int          pick;
    logic [1:0]  ln;
    string       fname;
    string       mem_dir;

    function automatic int rnd(input int n);
        rnd = $unsigned($random(seed)) % n;
    endfunction

    task automatic host_write(input logic [6:0] a, input logic [7:0] d);
        h_wr    = 1'b1;
        h_addr  = a;
        h_wdata = d;
    endtask

    // Lanes that store, push or signal an event in this cycle: the interesting moment to reset one.
    wire [3:0] acting = dut.u_core.l_push
        | {dut.u_core.lanes[3].c_we, dut.u_core.lanes[2].c_we, dut.u_core.lanes[1].c_we, dut.u_core.lanes[0].c_we}
        | {|dut.u_core.evt_out[3], |dut.u_core.evt_out[2], |dut.u_core.evt_out[1], |dut.u_core.evt_out[0]};

    // One random host action per cycle at most
    task automatic host_random;
        ln   = 2'(rnd(4));
        pick = rnd(1000);
        if (h_load) begin
            // finish a read: the commit follows the load of the same address
            h_load   = 1'b0;
            h_commit = 1'b1;
        end else begin
            h_commit = 1'b0;
            h_wr     = 1'b0;
            if      (acting != 4'd0 && rnd(rst_rate) == 0) host_write(7'h03, {4'd0, acting});
            else if (pick < 250) host_write({3'd1, ln, 1'b0, (rnd(4) == 0)}, 8'(rnd(256)));
            else if (pick < 420) begin
                h_load = 1'b1;
                h_addr = {3'd1, ln, 2'b00};
            end
            else if (pick < 470) host_write(7'h06, 8'(rnd(16)));
            else if (pick < 480) host_write(7'h04, 8'(rnd(256)));
            else if (pick < 485) host_write(7'h05, 8'(rnd(16)));
            else if (pick < 488) host_write(7'h02, 8'(rnd(16) | rnd(16) | rnd(16)));
            else if (pick < 496) host_write(7'h02, 8'h0F);
            else if (pick < 504) host_write(7'h03, 8'(1 << ln));
            else if (pick < 507) host_write({4'b0110, 3'(rnd(8))}, 8'(rnd(256)));
            else if (pick < 512 && links != 0) host_write(7'h0C + 7'(rnd(2)), 8'(rnd(256) | (rnd(2) * 8'h44)));
            else if (pick < 518) host_write(7'h08 + 7'(rnd(3)), 8'(rnd(256)));
            else if (pick < 530) host_write(7'h0B, 8'(rnd(256)));
        end
    endtask

    // Programs: 256 words per macro. The macro model keeps them in "memory".
    genvar g;
    string f;
    initial begin
        #1;
        $sformat(f, "%s/lane0_0.hex", mem_dir);
        $readmemh(f, dut.u_core.u_mem0.bank0.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/lane0_1.hex", mem_dir);
        $readmemh(f, dut.u_core.u_mem0.bank1.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/lane1_0.hex", mem_dir);
        $readmemh(f, dut.u_core.u_mem1.bank0.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/lane1_1.hex", mem_dir);
        $readmemh(f, dut.u_core.u_mem1.bank1.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/lane2_0.hex", mem_dir);
        $readmemh(f, dut.u_core.u_mem2.bank0.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/lane2_1.hex", mem_dir);
        $readmemh(f, dut.u_core.u_mem2.bank1.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/lane3_0.hex", mem_dir);
        $readmemh(f, dut.u_core.u_mem3.bank0.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/lane3_1.hex", mem_dir);
        $readmemh(f, dut.u_core.u_mem3.bank1.i_SRAM_1P_behavioral_bm_bist.memory);
    end

    initial begin
        if (!$value$plusargs("SEED=%d", seed))     seed = 1;
        if (!$value$plusargs("CYCLES=%d", cycles)) cycles = 1000;
        if (!$value$plusargs("DIR=%s", mem_dir))   mem_dir = ".";
        $sformat(fname, "%s/trace.txt", mem_dir);
        fd       = $fopen(fname, "w");
        pin_rate = 2 + rnd(60);
        links    = rnd(3);
        rst_rate = (rnd(4) == 0) ? 4 : 60;
        repeat (6) @(negedge clk);
        rst_n = 1'b1;
        repeat (4) @(negedge clk);
        for (int i = 0; i < 8; i = i + 1) begin
            host_write({4'b0110, 3'(i)}, 8'(rnd(256)));
            @(negedge clk);
        end
        if (links != 0) begin
            host_write(7'h0C, 8'(rnd(256) | 8'h04));
            @(negedge clk);
            host_write(7'h0D, 8'(rnd(256) | 8'h40));
            @(negedge clk);
        end
        host_write(7'h02, 8'h0F);
        @(negedge clk);
        for (int c = 0; c < cycles; c = c + 1) begin
            if (rnd(pin_rate) == 0) uio     = uio ^ 8'(rnd(256) & rnd(256));
            if (rnd(pin_rate) == 0) ui[7:3] = ui[7:3] ^ 5'(rnd(32) & rnd(32));
            host_random;
            @(negedge clk);
        end
        $fclose(fd);
        fd = 0;
        $sformat(f, "%s/end0_0.hex", mem_dir);
        $writememh(f, dut.u_core.u_mem0.bank0.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/end0_1.hex", mem_dir);
        $writememh(f, dut.u_core.u_mem0.bank1.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/end1_0.hex", mem_dir);
        $writememh(f, dut.u_core.u_mem1.bank0.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/end1_1.hex", mem_dir);
        $writememh(f, dut.u_core.u_mem1.bank1.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/end2_0.hex", mem_dir);
        $writememh(f, dut.u_core.u_mem2.bank0.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/end2_1.hex", mem_dir);
        $writememh(f, dut.u_core.u_mem2.bank1.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/end3_0.hex", mem_dir);
        $writememh(f, dut.u_core.u_mem3.bank0.i_SRAM_1P_behavioral_bm_bist.memory);
        $sformat(f, "%s/end3_1.hex", mem_dir);
        $writememh(f, dut.u_core.u_mem3.bank1.i_SRAM_1P_behavioral_bm_bist.memory);
        $display("TRACE_DONE");
        $finish;
    end

    // ------------------------------------------------------------------
    // Trace, sampled at the clock edge before anything updates. The field
    // order is repeated in scripts/lockstep.py.
    // ------------------------------------------------------------------
    localparam int SW = 366;
    logic [SW-1:0] st [0:3];
    `define C dut.u_core
    `define L dut.u_core.lanes[g].u_lane
    generate
        for (g = 0; g < 4; g = g + 1) begin : probe
            assign st[g] = {
                `L.state, `L.pc, `L.r[7], `L.r[6], `L.r[5], `L.r[4], `L.r[3], `L.r[2], `L.r[1],
                `L.r[0], `L.flag_z, `L.flag_c, `L.lr, `L.osr, `L.ocnt, `L.otag, `L.isr, `L.icnt,
                `L.last_bit, `L.u_bitio.lvl, `L.run_len, `L.crc, `L.poly, `L.out, `L.oe, `L.period,
                `L.frac, `L.u_timer.tcnt, `L.u_timer.acc, `L.pend, `L.mode, `L.u_timer.dact, `L.u_timer.dcnt, `L.late, `L.irq,
                `L.evt, `L.halted, `L.now,
                `C.tx_level[g], (`C.tx_empty[g] ? 9'd0 : `C.tx_head[g]),
                `C.rx_level[g], (`C.rx_empty[g] ? 9'd0 : `C.rx_head[g])};
        end
    endgenerate

    always @(posedge clk) begin
        if (fd != 0) begin
            $fwrite(fd, "%h %h %h %h%h%h%h %h %h %h %h ",
                    `C.rst, `C.run, `C.lrst,
                    `C.lanes[3].in, `C.lanes[2].in, `C.lanes[1].in, `C.lanes[0].in,
                    (h_wr && h_addr == 7'h06) ? h_wdata[3:0] : 4'd0,
                    `C.h_push, {h_addr[0], h_wdata}, `C.h_pop);
            $fwrite(fd, "%h %h %h%h%h%h %h %h %h ",
                    (h_wr && h_addr == 7'h04) ? h_wdata[3:0] : 4'd0,
                    (h_wr && h_addr == 7'h05) ? h_wdata[3:0] : 4'd0,
                    {1'b0, `C.src[3]}, {1'b0, `C.src[2]}, {1'b0, `C.src[1]}, {1'b0, `C.src[0]},
                    {`C.lanes[3].host_we, `C.lanes[2].host_we, `C.lanes[1].host_we, `C.lanes[0].host_we},
                    `C.mem_ptr, {h_wdata, `C.mem_lo});
            $fwrite(fd, "%h %h %h %h\n", st[0], st[1], st[2], st[3]);
        end
    end

endmodule
