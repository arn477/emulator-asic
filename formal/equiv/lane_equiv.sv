// SPDX-License-Identifier: Apache-2.0
`default_nettype none
/*
 * Equivalence miter: the frozen pre-split `lane_ref` (formal/equiv/lane_ref.sv) against the current `lane`
 * (lane.sv + lane_alu + lane_timer + lane_bitio), same free inputs. Proves, for every input sequence from reset,
 * that every output of the two is equal in every cycle. Proof method (formal/equiv/equiv.sby, task `corr`):
 * k-induction with the register correspondence as the strengthening invariant: every state word of lane_ref
 * equals the word of lane that took it over (by name; the moved ones live in u_timer and u_bitio). The invariant is
 * itself inductive, so the base case (12 cycles from reset) plus one induction step prove outputs equal for ever.
 * An invariant-free run (abc pdr) was tried and did not converge, so the correspondence is what carries the proof.
 * Cycle 0 is a reset cycle (the same device as formal/lane_props.sv): both lanes start in an arbitrary state, and
 * the first clock edge resets both.
 */
module lane_equiv (
    input wire        clk,
    input wire        rst,
    input wire        chip_rst,
    input wire        run,
    input wire [1:0]  lane_id,
    input wire [15:0] mem_rdata,
    input wire        tx_empty,
    input wire [8:0]  tx_head,
    input wire        rx_full,
    input wire        evt_set,
    input wire        late_clr,
    input wire        irq_clr,
    input wire [3:0]  in
);
    wire        a_mem_we, b_mem_we, a_tx_pop, b_tx_pop, a_rx_push, b_rx_push;
    wire [8:0]  a_mem_addr, b_mem_addr, a_rx_wdata, b_rx_wdata, a_pc, b_pc;
    wire [15:0] a_mem_wdata, b_mem_wdata;
    wire [3:0]  a_evt_out, b_evt_out;
    wire        a_late, b_late, a_irq, b_irq, a_evt, b_evt, a_halted, b_halted, a_idle, b_idle;
    wire [4:0]  a_out, b_out, a_oe, b_oe;

    lane_ref u_ref (
        .clk(clk), .chip_rst(chip_rst), .rst(rst), .run(run), .lane_id(lane_id),
        .mem_we(a_mem_we), .mem_addr(a_mem_addr), .mem_wdata(a_mem_wdata), .mem_rdata(mem_rdata),
        .tx_empty(tx_empty), .tx_head(tx_head), .tx_pop(a_tx_pop),
        .rx_full(rx_full), .rx_push(a_rx_push), .rx_wdata(a_rx_wdata),
        .evt_set(evt_set), .evt_out(a_evt_out), .late_clr(late_clr), .irq_clr(irq_clr),
        .late(a_late), .irq(a_irq), .evt(a_evt), .halted(a_halted), .idle(a_idle), .pc(a_pc),
        .in(in), .out(a_out), .oe(a_oe)
    );
    lane dut (
        .clk(clk), .chip_rst(chip_rst), .rst(rst), .run(run), .lane_id(lane_id),
        .mem_we(b_mem_we), .mem_addr(b_mem_addr), .mem_wdata(b_mem_wdata), .mem_rdata(mem_rdata),
        .tx_empty(tx_empty), .tx_head(tx_head), .tx_pop(b_tx_pop),
        .rx_full(rx_full), .rx_push(b_rx_push), .rx_wdata(b_rx_wdata),
        .evt_set(evt_set), .evt_out(b_evt_out), .late_clr(late_clr), .irq_clr(irq_clr),
        .late(b_late), .irq(b_irq), .evt(b_evt), .halted(b_halted), .idle(b_idle), .pc(b_pc),
        .in(in), .out(b_out), .oe(b_oe)
    );

    logic f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @(*) if (!f_past) assume (rst && chip_rst);

    wire outs_eq =
           a_mem_we == b_mem_we && a_mem_addr == b_mem_addr && a_mem_wdata == b_mem_wdata
        && a_tx_pop == b_tx_pop && a_rx_push == b_rx_push && a_rx_wdata == b_rx_wdata
        && a_evt_out == b_evt_out && a_late == b_late && a_irq == b_irq && a_evt == b_evt
        && a_halted == b_halted && a_idle == b_idle && a_pc == b_pc && a_out == b_out && a_oe == b_oe;

    always @(posedge clk) if (f_past) assert (outs_eq);

    // Register correspondence: lane_ref's flops against the flops that took them over in the split.
    wire regs_eq =
           u_ref.state == dut.state && u_ref.pc == dut.pc && u_ref.lr == dut.lr
        && u_ref.r[0] == dut.r[0] && u_ref.r[1] == dut.r[1] && u_ref.r[2] == dut.r[2] && u_ref.r[3] == dut.r[3]
        && u_ref.r[4] == dut.r[4] && u_ref.r[5] == dut.r[5] && u_ref.r[6] == dut.r[6] && u_ref.r[7] == dut.r[7]
        && u_ref.flag_z == dut.flag_z && u_ref.flag_c == dut.flag_c && u_ref.mode == dut.mode && u_ref.poly == dut.poly
        && u_ref.mem2_load == dut.mem2_load && u_ref.mem2_rd == dut.mem2_rd && u_ref.in0_q == dut.in0_q
        && u_ref.late == dut.late && u_ref.irq == dut.irq && u_ref.evt == dut.evt && u_ref.halted == dut.halted
        && u_ref.out == dut.out && u_ref.oe == dut.oe
        // moved to lane_timer
        && u_ref.period == dut.u_timer.period && u_ref.frac == dut.u_timer.frac && u_ref.now == dut.u_timer.now
        && u_ref.tcnt == dut.u_timer.tcnt && u_ref.acc == dut.u_timer.acc && u_ref.pend == dut.u_timer.pend
        && u_ref.dact == dut.u_timer.dact && u_ref.dcnt == dut.u_timer.dcnt
        // moved to lane_bitio
        && u_ref.osr == dut.u_bitio.osr && u_ref.ocnt == dut.u_bitio.ocnt && u_ref.otag == dut.u_bitio.otag
        && u_ref.isr == dut.u_bitio.isr && u_ref.icnt == dut.u_bitio.icnt && u_ref.last_bit == dut.u_bitio.last_bit
        && u_ref.lvl == dut.u_bitio.lvl && u_ref.run_len == dut.u_bitio.run_len && u_ref.crc == dut.u_bitio.crc;
    always @(posedge clk) if (f_past) assert (regs_eq);
endmodule
