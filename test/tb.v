`default_nettype none
`timescale 1ns / 1ps

/* Testbench wrapper for tt_um_metronome. cocotb (test/harness.py) drives and observes
   everything through these top level signals. The waveform dump is only compiled in
   with +define+DUMP (make WAVES=1, or python run.py --waves). */
module tb ();

`ifdef DUMP
  reg [8*256-1:0] dumpfile;
  initial begin
    if (!$value$plusargs("DUMPFILE=%s", dumpfile)) dumpfile = "tb.fst";
    $dumpfile(dumpfile);
    $dumpvars(0, tb);
    #1;
  end
`endif

  reg clk;
  reg rst_n;
  reg ena;
  reg [7:0] ui_in;
  reg [7:0] uio_in;
  wire [7:0] uo_out;
  wire [7:0] uio_out;
  wire [7:0] uio_oe;

  tt_um_metronome user_project (
      .ui_in  (ui_in),    // Dedicated inputs
      .uo_out (uo_out),   // Dedicated outputs
      .uio_in (uio_in),   // IOs: Input path
      .uio_out(uio_out),  // IOs: Output path
      .uio_oe (uio_oe),   // IOs: Enable path (active high: 0=input, 1=output)
      .ena    (ena),      // enable - goes high when design is selected
      .clk    (clk),      // clock
      .rst_n  (rst_n)     // not reset
  );

endmodule
