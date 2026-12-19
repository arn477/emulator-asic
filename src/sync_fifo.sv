// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * Small synchronous FIFO with a combinational head. Pushes while full and pops
 * while empty are ignored. Full and empty come from the registered level.
 */
module sync_fifo #(
    parameter int WIDTH      = 9,
    parameter int DEPTH_LOG2 = 3
) (
    input  wire                 clk,
    input  wire                 rst,

    input  wire                 push,
    input  wire  [WIDTH-1:0]    wdata,
    input  wire                 pop,

    output logic [WIDTH-1:0]    rdata,
    output logic [DEPTH_LOG2:0] level,
    output logic                full,
    output logic                empty
);

    logic [WIDTH-1:0]      mem [0:(1 << DEPTH_LOG2)-1];
    logic [DEPTH_LOG2-1:0] wptr;
    logic [DEPTH_LOG2-1:0] rptr;
    logic                  do_push;
    logic                  do_pop;

    assign full    = level[DEPTH_LOG2];
    assign empty   = (level == '0);
    assign do_push = push && !full;
    assign do_pop  = pop && !empty;
    assign rdata   = mem[rptr];

    // Storage needs no reset: an entry is only used after it was written.
    always_ff @(posedge clk) begin
        if (do_push) mem[wptr] <= wdata;
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            wptr  <= '0;
            rptr  <= '0;
            level <= '0;
        end else begin
            if (do_push) wptr <= wptr + 1'b1;
            if (do_pop)  rptr <= rptr + 1'b1;
            if (do_push && !do_pop)      level <= level + 1'b1;
            else if (!do_push && do_pop) level <= level - 1'b1;
        end
    end

endmodule
