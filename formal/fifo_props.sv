// SPDX-License-Identifier: Apache-2.0
`default_nettype none
/*
 * sync_fifo: data integrity (anyconst tracking of one arbitrary entry through
 * the queue, which proves strict FIFO order and no corruption for all entries),
 * level correctness, flag correctness, ignored push-when-full / pop-when-empty.
 */
module fifo_props (
    input wire       clk,
    input wire       rst,
    input wire       push,
    input wire [8:0] wdata,
    input wire       pop,
    input wire [5:0] idx        // arbitrary but constant index of the tracked entry
);
    wire [8:0] rdata;
    wire [3:0] level;
    wire       full, empty;
    sync_fifo #(.WIDTH(9), .DEPTH_LOG2(3)) dut (
        .clk(clk), .rst(rst), .push(push), .wdata(wdata), .pop(pop),
        .rdata(rdata), .level(level), .full(full), .empty(empty));

    logic f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @* if (!f_past) assume (rst);

    // Reference model: counters of accepted pushes/pops (mod 64) and one tracked entry.
    wire acc_push = push && !(level == 4'd8);
    wire acc_pop  = pop  && !(level == 4'd0);
    logic [5:0] idx_q;
    always @(posedge clk) idx_q <= idx;
    always @* if (f_past) assume (idx == idx_q);
    logic [5:0] pn, qn;
    logic       seen, gone;
    logic [8:0] kept;
    always @(posedge clk) begin
        if (rst) begin pn <= 0; qn <= 0; seen <= 0; gone <= 0; kept <= 0; end
        else begin
            if (acc_push) begin
                pn <= pn + 6'd1;
                if (pn == idx) begin seen <= 1'b1; kept <= wdata; end
            end
            if (acc_pop) begin
                qn <= qn + 6'd1;
                if (qn == idx) gone <= 1'b1;
            end
        end
    end
    wire [5:0] rel = idx - qn;      // position of the tracked entry from the head

    always @* if (f_past) begin
        // level correctness
        assert (level <= 4'd8);
        assert ({2'b00, level} == ((pn - qn) & 6'h3f));
        assert (full  == (level == 4'd8));
        assert (empty == (level == 4'd0));
        // data integrity and order
        if (seen && !gone) begin
            assert (rel < {2'b00, level});
            assert (dut.mem[dut.rptr + rel[2:0]] == kept);
            if (rel == 6'd0) assert (rdata == kept);        // when it reaches the head it is the right data
        end
        if (!seen) begin assert (!gone); assert (rel >= {2'b00, level}); end
        if (gone) assert (seen);
        // the pointers agree with the level
        assert (dut.wptr - dut.rptr == level[2:0]);
    end
`ifdef COVER
    always @* if (f_past) begin
        cover (seen && !gone && rel == 6'd3 && full);
        cover (gone && seen);
        cover (full && push && pop);
        cover (empty && pop);
    end
`endif
endmodule
