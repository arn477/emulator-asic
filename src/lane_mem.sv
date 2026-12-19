// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * 512 x 16 single-port memory of one lane, built from two IHP 256 x 16 SRAM
 * macros. Read data is valid one cycle after the address.
 */
module lane_mem (
    input  wire         clk,

    input  wire         en,
    input  wire         we,
    input  wire  [8:0]  addr,
    input  wire  [15:0] wdata,

    output logic [15:0] rdata
);

    logic        bank_q;
    logic [15:0] dout0;
    logic [15:0] dout1;

    always_ff @(posedge clk) begin
        if (en) bank_q <= addr[8];
    end

    assign rdata = bank_q ? dout1 : dout0;

    RM_IHPSG13_1P_256x16_c2_bm_bist bank0 (
        .A_CLK       (clk           ),
        .A_MEN       (en && !addr[8]),
        .A_WEN       (we            ),
        .A_REN       (!we           ),
        .A_ADDR      (addr[7:0]     ),
        .A_DIN       (wdata         ),
        .A_DLY       (1'b1          ),
        .A_DOUT      (dout0         ),
        .A_BM        (16'hFFFF      ),
        .A_BIST_CLK  (1'b0          ),
        .A_BIST_EN   (1'b0          ),
        .A_BIST_MEN  (1'b0          ),
        .A_BIST_WEN  (1'b0          ),
        .A_BIST_REN  (1'b0          ),
        .A_BIST_ADDR (8'd0          ),
        .A_BIST_DIN  (16'd0         ),
        .A_BIST_BM   (16'd0         )
    );

    RM_IHPSG13_1P_256x16_c2_bm_bist bank1 (
        .A_CLK       (clk           ),
        .A_MEN       (en && addr[8] ),
        .A_WEN       (we            ),
        .A_REN       (!we           ),
        .A_ADDR      (addr[7:0]     ),
        .A_DIN       (wdata         ),
        .A_DLY       (1'b1          ),
        .A_DOUT      (dout1         ),
        .A_BM        (16'hFFFF      ),
        .A_BIST_CLK  (1'b0          ),
        .A_BIST_EN   (1'b0          ),
        .A_BIST_MEN  (1'b0          ),
        .A_BIST_WEN  (1'b0          ),
        .A_BIST_REN  (1'b0          ),
        .A_BIST_ADDR (8'd0          ),
        .A_BIST_DIN  (16'd0         ),
        .A_BIST_BM   (16'd0         )
    );

endmodule
