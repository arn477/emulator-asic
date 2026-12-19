// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * Metronome on a Digilent Basys 3 (Artix-7 XC7A35T). The chip runs at its real
 * 60 MHz clock and is controlled from the PC over the board's USB serial port
 * (fpga/basys3/basys3.py).
 *
 *   JA      uio[7:0]   bidirectional, weak pull-ups
 *   JB 1-6  uo[7:2]    chip outputs
 *   JC 1-5  ui[7:3]    chip inputs, weak pull-downs
 *   btnC    reset
 *   LEDs    0-7 uio, 8-13 uo, 14 IRQ, 15 clock running
 *
 * Loopback (set over USB) wires the chip to itself inside the FPGA, so the
 * self-test needs no cables: uio inputs see the chip's own uio outputs, uio6 and
 * uio7 share one open-drain wire, and ui[7:3] see uo[6:2]. The pads keep showing
 * the chip's outputs.
 */
module basys3_top #(
    parameter int UART_DIV     = 60,   // 1 Mbaud at 60 MHz
    parameter int SPI_HALF     = 8,
    parameter int TIMEOUT_LOG2 = 22
) (
    input  wire        clk,
    input  wire        btnC,

    input  wire        RsRx,
    output wire        RsTx,

    inout  wire  [7:0] JA,
    output wire  [5:0] JB,
    input  wire  [4:0] JC,

    output logic [15:0] led,
    output wire  [3:0]  an
);

    // ------------------------------------------------------------------
    // 100 MHz -> 60 MHz. In simulation the testbench supplies 60 MHz.
    // ------------------------------------------------------------------
    wire clk60;
    wire locked;
`ifdef SIM
    assign clk60  = clk;
    assign locked = 1'b1;
`else
    wire clk_fb;
    wire clk60_raw;
    MMCME2_BASE #(
        .CLKIN1_PERIOD    (10.0),
        .DIVCLK_DIVIDE    (1   ),
        .CLKFBOUT_MULT_F  (9.0 ),
        .CLKOUT0_DIVIDE_F (15.0)
    ) u_mmcm (
        .CLKIN1   (clk      ),
        .CLKFBIN  (clk_fb   ),
        .CLKFBOUT (clk_fb   ),
        .CLKOUT0  (clk60_raw),
        .LOCKED   (locked   ),
        .RST      (1'b0     ),
        .PWRDWN   (1'b0     )
    );
    BUFG u_bufg (.I(clk60_raw), .O(clk60));
`endif

    (* ASYNC_REG = "TRUE" *) logic [1:0] rst_meta = 2'b11;
    logic [3:0] rst_cnt = 4'd0;
    logic       rst     = 1'b1;
    always_ff @(posedge clk60) begin
        rst_meta <= {rst_meta[0], btnC || !locked};
        rst_cnt  <= rst_meta[1] ? 4'd0 : (rst_cnt == 4'hF) ? 4'hF : rst_cnt + 4'd1;
        rst      <= (rst_cnt != 4'hF);
    end

    // ------------------------------------------------------------------
    // Chip and USB bridge
    // ------------------------------------------------------------------
    logic       sck;
    logic       mosi;
    logic       cs_n;
    logic       loopback;
    logic [4:0] ui_hi;
    logic [7:0] uio_in;
    logic [7:0] uo_out;
    logic [7:0] uio_out;
    logic [7:0] uio_oe;

    usb_bridge #(
        .UART_DIV     (UART_DIV    ),
        .SPI_HALF     (SPI_HALF    ),
        .TIMEOUT_LOG2 (TIMEOUT_LOG2)
    ) u_bridge (
        .clk      (clk60    ),
        .rst      (rst      ),
        .rxd      (RsRx     ),
        .txd      (RsTx     ),
        .sck      (sck      ),
        .mosi     (mosi     ),
        .cs_n     (cs_n     ),
        .miso     (uo_out[0]),
        .loopback (loopback )
    );

    tt_um_metronome u_chip (
        .ui_in   ({ui_hi, cs_n, mosi, sck}),
        .uo_out  (uo_out                  ),
        .uio_in  (uio_in                  ),
        .uio_out (uio_out                 ),
        .uio_oe  (uio_oe                  ),
        .ena     (1'b1                    ),
        .clk     (clk60                   ),
        .rst_n   (!rst                    )
    );

    // ------------------------------------------------------------------
    // Pins and loopback
    // ------------------------------------------------------------------
    logic [7:0] uio_self;
    assign uio_self = uio_out | ~uio_oe;    // an undriven wire is pulled up
    assign uio_in   = loopback ? {{2{uio_self[7] && uio_self[6]}}, uio_self[5:0]} : JA;
    assign ui_hi    = loopback ? uo_out[6:2] : JC;
    assign JB       = uo_out[7:2];
    genvar i;
    generate
        for (i = 0; i < 8; i = i + 1) begin : pads
            assign JA[i] = uio_oe[i] ? uio_out[i] : 1'bz;
        end
    endgenerate

    logic [25:0] beat;
    always_ff @(posedge clk60) begin
        if (rst) beat <= 26'd0;
        else     beat <= beat + 26'd1;
        led <= {beat[25], uo_out[1], uo_out[7:2], uio_in};
    end

    assign an = 4'b1111;    // 7-segment display off

endmodule
