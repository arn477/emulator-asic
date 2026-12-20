// SPDX-License-Identifier: Apache-2.0
// Per-firmware LATE proof harness: the real `lane` (src/lane.sv, src/isa.sv) with one assembled firmware image
// loaded as a ROM. scripts/formal_late.py generates rom.svh next to this file for each job and selects the
// assumptions and the check with defines. Everything not listed below is a free input in every cycle.
//
//   RUN1     the host never pauses the lane (run = 1) after the first cycle (the SYNC edge rule: a pause freezes
//            the timer but not the wall clock, so a paused lane can be late on resume)
//   FIFOA    a TX FIFO that is non-empty stays non-empty until the lane pops it (the host does not run it dry)
//   NOFULL   the RX FIFO is never full (the host drains it)
//   REACH_N  non-vacuity check instead of the proof: the assert fails when the N-th deadline event happens, so a
//            FAIL result shows the assumptions leave deadline events reachable. A deadline event is what can set
//            LATE: an issued @ instruction, or a counted DLY.T cycle (both consume a tick; a WAIT.T timeout also
//            consumes one but never sets LATE, so it is not counted). With REACH_N = 1 on a firmware without any
//            such instruction the check must PASS (no deadline event can happen).
//
// Not modelled (listed in docs/VERIFICATION.md): other lanes and the chip, host SPI access to the lane memory,
// the memory behind the image (non-code words are havoc), late_clr (tied 0), WAIT.T timeouts (never set LATE).
`default_nettype none
module late_fw (
    input wire clk, rst, run, tx_empty, rx_full, evt_set, irq_clr,
    input wire [8:0] tx_head, input wire [3:0] in,
    input wire [15:0] dfree);
`include "rom.svh"
    wire mem_we, tx_pop, rx_push, late, irq, evt, halted, idle;
    wire [8:0] mem_addr, rx_wdata, pc; wire [15:0] mem_wdata; wire [3:0] evt_out; wire [4:0] out, oe;
    logic [15:0] mem_rdata;
    // synchronous memory: code words come from the image, every other word is a free value
    always_ff @(posedge clk) if (!rst) mem_rdata <= iscode(mem_addr) ? rom(mem_addr) : dfree;
    lane dut (.clk(clk), .chip_rst(rst), .rst(rst), .run(run), .lane_id(2'd1),
        .mem_we(mem_we), .mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_rdata(mem_rdata),
        .tx_empty(tx_empty), .tx_head(tx_head), .tx_pop(tx_pop),
        .rx_full(rx_full), .rx_push(rx_push), .rx_wdata(rx_wdata),
        .evt_set(evt_set), .evt_out(evt_out), .late_clr(1'b0), .irq_clr(irq_clr),
        .late(late), .irq(irq), .evt(evt), .halted(halted), .idle(idle), .pc(pc),
        .in(in), .out(out), .oe(oe));
    logic f_past = 1'b0;  always @(posedge clk) f_past <= 1'b1;
    always @* if (!f_past) assume (rst);
`ifdef RUN1
    always @* if (f_past) assume (run);
`endif
`ifdef FIFOA
    logic q_ne = 1'b0, q_pop = 1'b0;
    always @(posedge clk) begin q_ne <= !tx_empty; q_pop <= tx_pop; end
    always @* if (f_past && !rst && q_ne && !q_pop) assume (!tx_empty);
`endif
`ifdef NOFULL
    always @* assume (!rx_full);
`endif
`ifdef REACH_N
    // counts deadline events since reset (saturating at REACH_N): the tick consumptions that can set LATE, i.e. the
    // term `consume && !wait_timeout` of the lane's LATE update
    logic [3:0] nat = 4'd0;
    always @(posedge clk) if (rst) nat <= 4'd0;
        else if (dut.consume && !dut.wait_timeout && nat != 4'(`REACH_N)) nat <= nat + 4'd1;
    always @* if (f_past) assert (nat != 4'(`REACH_N));
`else
    always @* if (f_past) begin
        assert (!late);
        assert (!mem_we || !iscode(mem_addr));   // the image is never overwritten
    end
`endif
endmodule
