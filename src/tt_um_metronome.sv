// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/* Tiny Tapeout wrapper: pin assignment and reset synchroniser. */
module tt_um_metronome (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);

    logic [1:0] rst_q;
    always_ff @(posedge clk) rst_q <= {rst_q[0], !rst_n};

    metronome_core u_core (
        .clk     (clk        ),
        .rst     (rst_q[1]   ),
        .sck     (ui_in[0]   ),
        .mosi    (ui_in[1]   ),
        .cs_n    (ui_in[2]   ),
        .miso    (uo_out[0]  ),
        .irq_pin (uo_out[1]  ),
        .ui      (ui_in[7:3] ),
        .uio_in  (uio_in     ),
        .uo      (uo_out[7:2]),
        .uio_out (uio_out    ),
        .uio_oe  (uio_oe     )
    );

    // ena is always 1 while the design is powered
    wire _unused = &{ena, 1'b0};

endmodule
