// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * The lane's tick timer: the down-counter with its fractional accumulator, the pending-tick flag, the free-running
 * `now` counter, the SYNC phase computation and the DLY counter. The lane tells it what happened this cycle
 * (an issued SYNC, a consumed tick, a period/frac write, an executing DLY); it returns the tick state. The delay
 * counter lives here because DLY.T counts ticks: its stall condition is a function of tick_av and its own state
 * only, so the interface is `dly_wait` out and `dly_exec` in. See docs/ISA.md.
 */
module lane_timer (
    input  wire         clk,
    input  wire         rst,
    input  wire         go,
    input  wire  [8:0]  ir,         // ir[7:0]: SYNC phase / DLY count, ir[8]: DLY.T; ir[3:0]: special register
    input  wire  [15:0] ra,
    input  wire         sync,       // issue && ms_sync
    input  wire         mts,        // issue && is_mts
    input  wire         consume,
    input  wire         edge0,
    input  wire         m_track,
    input  wire         dly_exec,   // exec && (op == OP_DLY)

    output logic        tick_av,
    output logic        pend,
    output logic [15:0] period,
    output logic [7:0]  frac,
    output logic [15:0] now,
    output logic        dly_wait    // the DLY would not complete this cycle
);

    logic [15:0] tcnt;
    logic [7:0]  acc;
    logic        dact;
    logic [7:0]  dcnt;

    logic        timer_on;
    logic        tick;
    logic [8:0]  acc_sum;
    logic [15:0] half_m1;
    logic [17:0] phase_x4;
    logic [15:0] phase;
    logic [15:0] phase_m1;
    assign timer_on = (period != 16'd0);
    assign tick     = go && timer_on && (tcnt == 16'd0);
    assign tick_av  = tick || pend;
    assign acc_sum  = {1'b0, acc} + {1'b0, frac};
    assign half_m1  = (period[15:1] == 15'd0) ? 16'd0 : {1'b0, period[15:1]} - 16'd1;
    assign phase_x4 = {2'b00, period}
                    + (ir[0] ? {2'b00, period} : 18'd0)
                    + (ir[1] ? {1'b0, period, 1'b0} : 18'd0);
    assign phase    = ir[7] ? phase_x4[17:2] : {9'd0, ir[6:0]};
    assign phase_m1 = (phase == 16'd0) ? 16'd0 : phase - 16'd1;

    logic [7:0] dly_start;
    logic [7:0] dly_left;
    assign dly_start = dact ? dcnt : (ir[7:0] == 8'd0) ? 8'd1 : ir[7:0];
    assign dly_left  = dly_start - {7'd0, !ir[8] || tick_av};
    assign dly_wait  = (dly_left != 8'd0);

    always_ff @(posedge clk) begin
        if (rst) begin
            period <= 16'd0;
            frac   <= 8'd0;
            tcnt   <= 16'd0;
            acc    <= 8'd0;
            pend   <= 1'b0;
            now    <= 16'd0;
        end else if (go) begin
            now <= now + 16'd1;
            if (sync) begin
                tcnt <= phase_m1;
                acc  <= 8'd0;
                pend <= 1'b0;
            end else begin
                pend <= consume ? (pend && tick) : tick_av;
                if (m_track && edge0 && timer_on) begin
                    tcnt <= half_m1;
                    acc  <= 8'd0;
                end else if (tick) begin
                    tcnt <= period - 16'd1 + {15'd0, acc_sum[8]};
                    acc  <= acc_sum[7:0];
                end else if (timer_on) begin
                    tcnt <= tcnt - 16'd1;
                end
            end
            if (mts && (ir[3:0] == isa::SR_PERIOD)) period <= ra;
            if (mts && (ir[3:0] == isa::SR_FRAC))   frac   <= ra[7:0];
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            dact <= 1'b0;
            dcnt <= 8'd0;
        end else if (dly_exec) begin
            dact <= (dly_left != 8'd0);
            dcnt <= dly_left;
        end
    end

endmodule
