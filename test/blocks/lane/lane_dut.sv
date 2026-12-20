`default_nettype none
`timescale 1ns / 1ps

/*
 * Component testbench wrapper: one `lane` with its `lane_mem` (two IHP SRAM models), wired like
 * metronome_core does it. The host owns the memory port while the lane is idle (host_* inputs); the
 * FIFO, event and pin ports of the lane are exposed unchanged, so cocotb models the FIFOs itself.
 * The dbg_* outputs are hierarchical reads of the lane's architectural state (test-side only, no
 * RTL change); they use the same names as the golden model fields.
 */
module lane_dut (
    input  wire         clk,
    input  wire         chip_rst,
    input  wire         rst,
    input  wire         run,
    input  wire  [1:0]  lane_id,

    // host memory port (used while idle)
    input  wire         host_we,
    input  wire  [8:0]  host_addr,
    input  wire  [15:0] host_wdata,
    output wire  [15:0] mem_rdata,

    input  wire         tx_empty,
    input  wire  [8:0]  tx_head,
    output wire         tx_pop,
    input  wire         rx_full,
    output wire         rx_push,
    output wire  [8:0]  rx_wdata,

    input  wire         evt_set,
    output wire  [3:0]  evt_out,
    input  wire         late_clr,
    input  wire         irq_clr,
    output wire         late,
    output wire         irq,
    output wire         evt,
    output wire         halted,
    output wire         idle,
    output wire  [8:0]  pc,

    input  wire  [3:0]  in,
    output wire  [4:0]  out,
    output wire  [4:0]  oe,

    // debug probes
    output wire         dbg_issue,
    output wire         dbg_mem_we,
    output wire  [1:0]  dbg_state,
    output wire  [127:0] dbg_regs,
    output wire         dbg_z,
    output wire         dbg_c,
    output wire  [8:0]  dbg_lr,
    output wire  [7:0]  dbg_osr,
    output wire  [3:0]  dbg_ocnt,
    output wire         dbg_otag,
    output wire  [7:0]  dbg_isr,
    output wire  [3:0]  dbg_icnt,
    output wire         dbg_bit,
    output wire         dbg_lvl,
    output wire  [2:0]  dbg_run,
    output wire  [31:0] dbg_crc,
    output wire  [31:0] dbg_poly,
    output wire  [15:0] dbg_period,
    output wire  [7:0]  dbg_frac,
    output wire  [15:0] dbg_tcnt,
    output wire  [7:0]  dbg_acc,
    output wire         dbg_pend,
    output wire  [7:0]  dbg_mode,
    output wire         dbg_dact,
    output wire  [7:0]  dbg_dcnt,
    output wire  [15:0] dbg_now
);

    wire        c_we;
    wire [8:0]  c_addr;
    wire [15:0] c_wdata;
    wire        l_idle;

    lane u_lane (
        .clk(clk), .chip_rst(chip_rst), .rst(rst), .run(run), .lane_id(lane_id),
        .mem_we(c_we), .mem_addr(c_addr), .mem_wdata(c_wdata), .mem_rdata(mem_rdata),
        .tx_empty(tx_empty), .tx_head(tx_head), .tx_pop(tx_pop),
        .rx_full(rx_full), .rx_push(rx_push), .rx_wdata(rx_wdata),
        .evt_set(evt_set), .evt_out(evt_out), .late_clr(late_clr), .irq_clr(irq_clr),
        .late(late), .irq(irq), .evt(evt), .halted(halted), .idle(l_idle), .pc(pc),
        .in(in), .out(out), .oe(oe)
    );
    assign idle = l_idle;

    lane_mem u_mem (
        .clk(clk), .en(!rst),
        .we(l_idle ? host_we : c_we),
        .addr(l_idle ? host_addr : c_addr),
        .wdata(l_idle ? host_wdata : c_wdata),
        .rdata(mem_rdata)
    );

    assign dbg_issue  = u_lane.issue;
    assign dbg_mem_we = c_we;
    assign dbg_state  = u_lane.state;
    assign dbg_regs   = {u_lane.r[7], u_lane.r[6], u_lane.r[5], u_lane.r[4],
                         u_lane.r[3], u_lane.r[2], u_lane.r[1], u_lane.r[0]};
    assign dbg_z      = u_lane.flag_z;
    assign dbg_c      = u_lane.flag_c;
    assign dbg_lr     = u_lane.lr;
    assign dbg_osr    = u_lane.osr;
    assign dbg_ocnt   = u_lane.ocnt;
    assign dbg_otag   = u_lane.otag;
    assign dbg_isr    = u_lane.isr;
    assign dbg_icnt   = u_lane.icnt;
    assign dbg_bit    = u_lane.last_bit;
    assign dbg_lvl    = u_lane.u_bitio.lvl;
    assign dbg_run    = u_lane.run_len;
    assign dbg_crc    = u_lane.crc;
    assign dbg_poly   = u_lane.poly;
    assign dbg_period = u_lane.period;
    assign dbg_frac   = u_lane.frac;
    assign dbg_tcnt   = u_lane.u_timer.tcnt;
    assign dbg_acc    = u_lane.u_timer.acc;
    assign dbg_pend   = u_lane.pend;
    assign dbg_mode   = u_lane.mode;
    assign dbg_dact   = u_lane.u_timer.dact;
    assign dbg_dcnt   = u_lane.u_timer.dcnt;
    assign dbg_now    = u_lane.now;

endmodule
