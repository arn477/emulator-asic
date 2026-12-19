// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * SPI mode 0 target for the host port, oversampled in the system clock domain
 * (SCK at most clk/8). Turns transactions into single-cycle register strobes.
 *
 * Read data is sampled when the previous byte ends, but the side effect of a
 * read (FIFO pop, address increment) is committed only when the host starts to
 * clock that byte, so ending a burst never loses data. MISO changes right after
 * the SCK rising edge on which the host sampled the previous bit.
 */
module host_spi (
    input  wire        clk,
    input  wire        rst,

    input  wire        sck,
    input  wire        mosi,
    input  wire        cs_n,
    output logic       miso,

    output logic [6:0] addr,
    output logic       wr,
    output logic [7:0] wdata,
    output logic       rd_load,
    output logic       rd_commit,
    input  wire  [7:0] rdata,
    input  wire        no_inc
);

    logic [2:0] sck_q;
    logic [1:0] mosi_q;
    logic [1:0] cs_q;
    logic       rise;
    logic       active;

    always_ff @(posedge clk) begin
        if (rst) begin
            sck_q  <= 3'b000;
            mosi_q <= 2'b00;
            cs_q   <= 2'b11;
        end else begin
            sck_q  <= {sck_q[1:0], sck};
            mosi_q <= {mosi_q[0], mosi};
            cs_q   <= {cs_q[0], cs_n};
        end
    end
    assign active = !cs_q[1];
    assign rise   = active && sck_q[1] && !sck_q[2];

    logic [2:0] bit_cnt;
    logic [6:0] sh_in;
    logic [7:0] sh_out;
    logic       got_cmd;
    logic       is_write;
    logic       is_data;
    logic       byte_end;
    logic [7:0] byte_in;
    logic       bump;

    assign byte_in   = {sh_in, mosi_q[1]};
    assign byte_end  = rise && (bit_cnt == 3'd7);
    assign wr        = byte_end && got_cmd && is_write;
    assign wdata     = byte_in;
    assign rd_load   = byte_end && got_cmd && !is_write;
    assign rd_commit = rise && (bit_cnt == 3'd0) && is_data;
    assign bump      = (wr || rd_commit) && !no_inc;
    assign miso      = sh_out[7];

    always_ff @(posedge clk) begin
        if (rst || !active) begin
            bit_cnt  <= 3'd0;
            sh_in    <= 7'd0;
            sh_out   <= 8'd0;
            got_cmd  <= 1'b0;
            is_write <= 1'b0;
            is_data  <= 1'b0;
        end else if (rise) begin
            bit_cnt <= bit_cnt + 3'd1;
            sh_in   <= byte_in[6:0];
            sh_out  <= rd_load ? rdata : {sh_out[6:0], 1'b0};
            if (byte_end && !got_cmd) begin
                got_cmd  <= 1'b1;
                is_write <= byte_in[7];
            end
            if (rd_load) is_data <= 1'b1;
        end
    end

    always_ff @(posedge clk) begin
        if (rst)                        addr <= 7'd0;
        else if (byte_end && !got_cmd) addr <= byte_in[6:0];
        else if (bump)                  addr <= addr + 7'd1;
    end

endmodule
