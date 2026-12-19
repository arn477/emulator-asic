// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * FPGA stand-in for the IHP 256 x 16 SRAM macro: same name, ports and timing, so
 * src/lane_mem.sv is used unchanged. Infers one block RAM. A write also puts the
 * written word on the output, like the IHP model.
 */
module RM_IHPSG13_1P_256x16_c2_bm_bist (
    input  wire         A_CLK,
    input  wire         A_MEN,
    input  wire         A_WEN,
    input  wire         A_REN,
    input  wire  [7:0]  A_ADDR,
    input  wire  [15:0] A_DIN,
    input  wire         A_DLY,
    output logic [15:0] A_DOUT,
    input  wire  [15:0] A_BM,
    input  wire         A_BIST_CLK,
    input  wire         A_BIST_EN,
    input  wire         A_BIST_MEN,
    input  wire         A_BIST_WEN,
    input  wire         A_BIST_REN,
    input  wire  [7:0]  A_BIST_ADDR,
    input  wire  [15:0] A_BIST_DIN,
    input  wire  [15:0] A_BIST_BM
);

    (* ram_style = "block" *) logic [15:0] mem [0:255];

    always_ff @(posedge A_CLK) begin
        if (A_MEN) begin
            if (A_WEN) begin
                mem[A_ADDR] <= A_DIN;
                A_DOUT      <= A_DIN;
            end else if (A_REN) begin
                A_DOUT <= mem[A_ADDR];
            end
        end
    end

    // The design never uses the bit mask, the delay setting or the BIST port.
    wire _unused = &{A_DLY, A_BM, A_BIST_CLK, A_BIST_EN, A_BIST_MEN, A_BIST_WEN, A_BIST_REN,
                     A_BIST_ADDR, A_BIST_DIN, A_BIST_BM, 1'b0};

endmodule
