// SPDX-License-Identifier: Apache-2.0
`default_nettype none
/*
 * host_spi: the read side effect (rd_commit) happens at most once per loaded
 * byte, never without a load, and never after CS_n rose before the next byte
 * starts. sck/mosi/cs_n/rdata/no_inc are free inputs (no SCK rate assumed).
 */
module spi_props (
    input wire       clk,
    input wire       rst,
    input wire       sck,
    input wire       mosi,
    input wire       cs_n,
    input wire [7:0] rdata,
    input wire       no_inc
);
    wire       miso, wr, rd_load, rd_commit;
    wire [6:0] addr;
    wire [7:0] wdata;
    host_spi dut (.clk(clk), .rst(rst), .sck(sck), .mosi(mosi), .cs_n(cs_n), .miso(miso),
                  .addr(addr), .wr(wr), .wdata(wdata), .rd_load(rd_load), .rd_commit(rd_commit),
                  .rdata(rdata), .no_inc(no_inc));

    logic f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @* if (!f_past) assume (rst);

    // Ghost: a byte has been loaded and its commit is still outstanding.
    logic loaded;
    logic [1:0] ncommit;           // commits since the load, saturating
    always @(posedge clk) begin
        if (rst || dut.cs_q[1])    loaded <= 1'b0;       // CS_n high (as seen by the design) forgets the byte
        else if (rd_load)          loaded <= 1'b1;
        else if (rd_commit)        loaded <= 1'b0;
        if (rst || rd_load)        ncommit <= 2'd0;
        else if (rd_commit && ncommit != 2'd3) ncommit <= ncommit + 2'd1;
    end

    always @* if (f_past) begin
        assert (!rd_commit || loaded);                      // never without a load, at most once per load
        assert (ncommit <= 2'd1);                            // explicit: <= 1 commit per load
        if (ncommit != 2'd0) assert (!loaded);
        assert (!rd_commit || !dut.cs_q[1]);                 // none while CS_n is high
        assert (!(rd_load && rd_commit));
        // helper invariants of the design
        if (loaded) begin assert (dut.is_data); assert (dut.bit_cnt == 3'd0); end
        if (dut.is_data && dut.bit_cnt == 3'd0) assert (loaded);
        if (dut.is_data) assert (dut.got_cmd && !dut.is_write);
    end
`ifdef COVER
    always @* if (f_past) begin
        cover (rd_commit);
        cover (rd_commit && ncommit == 2'd0 && dut.addr == 7'd5);
        cover (loaded && dut.cs_q[1]);       // CS rises with a load outstanding
    end
`endif
endmodule
