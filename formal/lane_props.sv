// SPDX-License-Identifier: Apache-2.0
`default_nettype none
/*
 * Formal properties for `lane`, written against docs/ISA.md and wrapped around
 * the unmodified RTL. The memory is abstracted: mem_rdata is a free input
 * (constrained only to be stable while the address is stable), so every property
 * holds for EVERY program. Sections are selected with a define, one per task:
 *   T_GRID   theorem 1  S-bit issue only on tick||pend, one tick consumed
 *   T_LATE   theorem 2  LATE soundness / completeness against a shadow timer
 *   T_SINGLE theorem 3  single-cycle issue, next pc, stall conditions
 *   T_OUT    theorem 4  output slots only change through issued instructions
 *   T_FIFO   theorem 5  no push while full / pop while empty, counter ranges
 *   T_TIMER  exact next-state of tcnt/acc/pend/late
 *   T_COVER  reachability (non-vacuity) of the interesting events
 */
module lane_props (
    input wire        clk,
    input wire        rst,
    input wire        run,
    input wire [15:0] mem_rdata,
    input wire        tx_empty,
    input wire [8:0]  tx_head,
    input wire        rx_full,
    input wire        evt_set,
    input wire        late_clr_i,
    input wire        irq_clr,
    input wire [3:0]  in
);
`ifdef LATE_NOCLR
    wire late_clr = 1'b0;     // the host never clears LATE inside this proof
`else
    wire late_clr = late_clr_i;
`endif

    wire        mem_we;
    wire [8:0]  mem_addr;
    wire [15:0] mem_wdata;
    wire        tx_pop, rx_push;
    wire [8:0]  rx_wdata;
    wire [3:0]  evt_out;
    wire        late, irq, evt, halted, idle;
    wire [8:0]  pc;
    wire [4:0]  out, oe;

    lane dut (
        .clk(clk), .chip_rst(rst), .rst(rst), .run(run), .lane_id(2'd1),
        .mem_we(mem_we), .mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_rdata(mem_rdata),
        .tx_empty(tx_empty), .tx_head(tx_head), .tx_pop(tx_pop),
        .rx_full(rx_full), .rx_push(rx_push), .rx_wdata(rx_wdata),
        .evt_set(evt_set), .evt_out(evt_out), .late_clr(late_clr), .irq_clr(irq_clr),
        .late(late), .irq(irq), .evt(evt), .halted(halted), .idle(idle), .pc(pc),
        .in(in), .out(out), .oe(oe)
    );

    // ------------------------------------------------------------------
    // Bookkeeping: cycle 0 is a reset cycle, asserts start at cycle 1.
    // ------------------------------------------------------------------
    logic f_past  = 1'b0;
    logic f_past2 = 1'b0;
    always @(posedge clk) begin
        f_past  <= 1'b1;
        f_past2 <= f_past;
    end
    always @* if (!f_past) assume (rst);

    // Memory model: synchronous read. While the address is stable (and nothing
    // was written) the data is stable, so an instruction cannot change under a stall.
    logic [8:0]  a1, a2;
    logic        w1, w2;
    logic [15:0] rd1;
    always @(posedge clk) begin
        a1 <= mem_addr; a2 <= a1;
        w1 <= mem_we;   w2 <= w1;
        rd1 <= mem_rdata;
    end
    always @* if (f_past2 && (a1 == a2) && !w1 && !w2) assume (mem_rdata == rd1);

    // ------------------------------------------------------------------
    // Specification-level decode (independent of the RTL's own decode)
    // ------------------------------------------------------------------
    wire [15:0] ir      = mem_rdata;
    wire [3:0]  op      = ir[15:12];
    wire        go      = run && !dut.halted;
    wire        in_exec = go && (dut.state == 2'd2);
    wire        s_eff   = ir[11] && (op != 4'd4) && (op != 4'd15);
    wire        sp_tick = go && (dut.period != 16'd0) && (dut.u_timer.tcnt == 16'd0);
    wire        tav     = sp_tick || dut.pend;
    wire        edge_i  = in[0] != dut.in0_q;
    wire [15:0] ra_s    = dut.r[ir[10:8]];            // data/destination register
    wire [15:0] ra_x    = dut.r[ir[9:7]];             // MTS/MFS/LD/ST register
    wire [15:0] ra_j    = dut.r[ir[2:0]];             // misc/JR register

    wire m_apull = dut.mode[1];
    wire m_apush = dut.mode[2];
    wire oe_c    = (dut.ocnt == 4'd0) && !(m_apull && !dut.otag && !tx_empty);
    reg  cond_s;
    always @* begin
        case (ir[3:0])
            4'd0:  cond_s = 1'b1;
            4'd1:  cond_s = dut.flag_z;
            4'd2:  cond_s = dut.flag_c;
            4'd3:  cond_s = (dut.icnt == 4'd0);
            4'd4, 4'd5, 4'd6, 4'd7: cond_s = in[ir[1:0]];
            4'd8:  cond_s = edge_i;
            4'd9:  cond_s = !tx_empty;
            4'd10: cond_s = !rx_full;
            4'd11: cond_s = oe_c;
            4'd12: cond_s = (dut.run_len == dut.mode[7:5]);
            4'd13: cond_s = dut.evt;
            4'd14: cond_s = dut.last_bit;
            default: cond_s = dut.otag;
        endcase
        cond_s = cond_s ^ ir[4];
    end

    wire [3:0] n_s      = (ir[1:0] == 2'd1) ? 4'd2 : (ir[1:0] == 2'd2) ? 4'd4 : 4'd1;
    wire       in_done  = ({1'b0, dut.icnt} + {1'b0, n_s}) >= 5'd8;
    wire       wto_s    = (op == 4'd3) && ir[5] && !ir[11] && !cond_s && tav;  // WAIT.T timeout
    wire [2:0] sub      = ir[10:8];

    reg stall_s;
    always @* begin
        case (op)
            4'd0:  stall_s = (ir[1:0] != 2'd3) && (dut.ocnt == 4'd0);
            4'd1:  stall_s = (ir[1:0] != 2'd3) && m_apush && in_done && rx_full;
            4'd3:  stall_s = !cond_s && !wto_s;
            4'd14: stall_s = ((sub == 3'd2 || sub == 3'd4) && tx_empty)
                          || ((sub == 3'd3 || sub == 3'd5) && rx_full);
            default: stall_s = 1'b0;
        endcase
    end
    // DLY (op 15)
    wire [7:0] dly_start = dut.u_timer.dact ? dut.u_timer.dcnt : (ir[7:0] == 8'd0) ? 8'd1 : ir[7:0];
    wire [7:0] dly_left  = dly_start - {7'd0, (!ir[8] || tav)};
    wire       issue_s   = in_exec && ((op == 4'd15) ? (dly_left == 8'd0)
                                                     : (!stall_s && (!s_eff || tav)));
    wire       dly_cnt   = in_exec && (op == 4'd15) && ir[8] && tav;
    wire       consume_s = (issue_s && s_eff) || (issue_s && wto_s) || dly_cnt;
    wire       sync_s    = issue_s && (op == 4'd14) && (sub == 3'd6);
    wire       mts_s     = issue_s && (op == 4'd13) && ir[10];

    // SYNC phase: max(phase,1)
    wire [17:0] ph_x4  = {2'b00, dut.period} * ({16'd0, ir[1:0]} + 18'd1);
    wire [15:0] ph_raw = ir[7] ? ph_x4[17:2] : {9'd0, ir[6:0]};
    wire [15:0] ph_s   = (ph_raw == 16'd0) ? 16'd1 : ph_raw;

    // ------------------------------------------------------------------
    // Registered snapshots of the previous cycle
    // ------------------------------------------------------------------
    logic        q_rst;
    always @(posedge clk) q_rst <= rst;
    wire chk = f_past && !q_rst;      // previous cycle was not a reset cycle

    // ==================================================================
    // Theorem 1: the grid
    // ==================================================================
`ifdef T_GRID
    always @* if (f_past) begin
        // an effective-S instruction issues only with a tick available
        assert (!(dut.issue && s_eff) || tav);
        // equivalently, whenever tick||pend is clear no @-instruction issues
        assert (tav || !(dut.issue && s_eff));
    end
    logic q_go, q_pend, q_tick, q_cons, q_sync;
    always @(posedge clk) begin
        q_go <= go; q_pend <= dut.pend; q_tick <= sp_tick;
        q_cons <= (dut.issue && s_eff) || (dut.issue && wto_s) || dly_cnt;
        q_sync <= dut.issue && (op == 4'd14) && (sub == 3'd6);
    end
    always @* if (chk) begin
        // exactly one tick is consumed per consumer; none otherwise
        if (!q_go)        assert (dut.pend == q_pend);
        else if (q_sync)  assert (!dut.pend);
        else if (q_cons)  assert (dut.pend == (q_pend && q_tick));
        else              assert (dut.pend == (q_pend || q_tick));
    end
`endif

    // ==================================================================
    // Exact timer next-state (cross-check of ISA 3.1)
    // ==================================================================
`ifdef T_TIMER
    logic [15:0] e_tcnt; logic [7:0] e_acc; logic e_late; logic [15:0] e_now; logic q_go2;
    wire [8:0]  accs  = {1'b0, dut.u_timer.acc} + {1'b0, dut.frac};
    wire [15:0] half  = (dut.period >> 1 == 16'd0) ? 16'd1 : (dut.period >> 1);
    always @(posedge clk) begin
        q_go2 <= go;
        e_now <= dut.now + 16'd1;
        e_late <= (consume_s && dut.pend && !(issue_s && wto_s)) || (late && !late_clr);
        e_tcnt <= dut.u_timer.tcnt; e_acc <= dut.u_timer.acc;
        if (go) begin
            if (sync_s) begin e_tcnt <= ph_s - 16'd1; e_acc <= 8'd0; end
            else if (dut.mode[3] && edge_i && dut.period != 16'd0) begin
                e_tcnt <= half - 16'd1; e_acc <= 8'd0;
            end else if (sp_tick) begin
                e_tcnt <= dut.period - 16'd1 + {15'd0, accs[8]}; e_acc <= accs[7:0];
            end else if (dut.period != 16'd0) e_tcnt <= dut.u_timer.tcnt - 16'd1;
        end
    end
    always @* if (chk) begin
        assert (dut.u_timer.tcnt == e_tcnt);
        assert (dut.u_timer.acc == e_acc);
        assert (late == e_late);
        assert (dut.now == (q_go2 ? e_now : dut.now));
    end
`endif

    // ==================================================================
    // Theorem 2: LATE soundness against an independent shadow timer
    // ==================================================================
`ifdef T_LATE
    // The shadow counts go-cycles since the last SYNC (since) and keeps the
    // absolute time of the next tick (tickt = phase, phase+PERIOD, ...), built
    // by repeated addition. It never looks at tcnt/pend/late. `owed` says an
    // earlier tick has not been consumed yet.
    logic        armed, bad, unk, owed;
    logic [31:0] since, tickt;
    wire tk      = go && armed && (since == tickt);
    wire ongrid  = tk && !owed;
    wire dlyT    = dly_cnt;
    wire ev      = (dut.issue && s_eff) || dlyT;          // every @-event
    wire wto     = dut.issue && wto_s;                    // WAIT.T timeout, never sets LATE
    wire tmr_mts = mts_s && (ir[3:0] <= 4'd2);            // PERIOD, FRAC, MODE
    wire arm_ok  = (dut.period != 16'd0) && (dut.frac == 8'd0) && !dut.mode[3];
    always @(posedge clk) begin
        if (rst) begin
            armed <= 1'b0; bad <= 1'b0; unk <= 1'b0; owed <= 1'b0;
            since <= 32'd0; tickt <= 32'd0;
        end else if (go) begin
            since <= since + 32'd1;
            if (armed) begin
                if (ev && !ongrid) bad <= 1'b1;
                if (tk) tickt <= tickt + {16'd0, dut.period};
                if (ev) owed <= ongrid ? 1'b0 : owed;
                else    owed <= owed || tk;
                if (wto || tmr_mts) begin armed <= 1'b0; unk <= 1'b1; end
            end else if (ev) unk <= 1'b1;
            if (sync_s) begin
                if (arm_ok) begin
                    armed <= 1'b1; since <= 32'd1; tickt <= {16'd0, ph_s}; owed <= 1'b0;
                end else begin
                    armed <= 1'b0; unk <= 1'b1;
                end
            end
        end
    end
    always @* if (f_past) begin
        // headline: an off-grid @ makes LATE set, and LATE is set for no other reason
        assert (!bad || late);                 // if LATE is clear every @ was on its grid slot, in order
        assert (!late || bad || unk);          // no false alarms
        // invariants tying the shadow to the RTL while armed
        if (armed) begin
            assert (dut.period != 16'd0);
            assert (dut.frac == 8'd0);
            assert (!dut.mode[3]);
            assert (dut.u_timer.acc == 8'd0);
            assert ({16'd0, dut.u_timer.tcnt} == tickt - since);
            if (!bad) assert (dut.pend == owed);
        end
    end
`endif
`ifdef T_LATEK
    // Same shadow as above, plus the explicit closed form: the k-th @ since the
    // SYNC happens at cycle phase + k*PERIOD (k = 0,1,2,...).
    logic        armed, bad, ok_k;
    logic [31:0] since, nev, ph0, per0;
    wire dlyT    = dly_cnt;
    wire ev      = (dut.issue && s_eff) || dlyT;
    wire wto     = dut.issue && wto_s;
    wire tmr_mts = mts_s && (ir[3:0] <= 4'd2);
    wire arm_ok  = (dut.period != 16'd0) && (dut.frac == 8'd0) && !dut.mode[3];
    always @(posedge clk) begin
        if (rst) begin armed <= 1'b0; bad <= 1'b0; since <= 0; nev <= 0; ph0 <= 0; per0 <= 0; end
        else if (go) begin
            since <= since + 32'd1;
            if (armed && ev) begin
                nev <= nev + 32'd1;
                if (since != ph0 + nev * per0) bad <= 1'b1;
            end
            if (armed && (wto || tmr_mts)) armed <= 1'b0;
            if (sync_s) begin
                armed <= arm_ok; since <= 32'd1; nev <= 32'd0;
                ph0 <= {16'd0, ph_s}; per0 <= {16'd0, dut.period};
            end
        end
    end
    always @* if (f_past) assert (!bad || late);
`endif

    // ==================================================================
    // Theorem 3: single cycle
    // ==================================================================
`ifdef T_SINGLE
    logic q_issue, q_ex;
    logic [1:0] q_state;
    always @(posedge clk) begin q_issue <= dut.issue; q_state <= dut.state; end
    wire first_exec = (dut.state == 2'd2) && (q_state != 2'd2 || q_issue || !f_past);
    wire [8:0] pc_inc = pc + 9'd1;
    reg [8:0] npc_s;
    always @* begin
        case (op)
            4'd4:  npc_s = cond_s ? pc + {{2{ir[11]}}, ir[11:5]} : pc_inc;
            4'd6:  npc_s = (ra_s != 16'd1) ? pc + {ir[7], ir[7:0]} : pc_inc;
            4'd5:  npc_s = (ir[10:9] == 2'd2) ? dut.lr : (ir[10:9] == 2'd3) ? ra_j[8:0] : ir[8:0];
            default: npc_s = pc_inc;
        endcase
    end
    // expected next state / pc, computed in the cycle and compared in the next
    logic [1:0] e_state; logic [8:0] e_pc; logic [8:0] e_lr;
    always @(posedge clk) begin
        e_pc <= pc; e_lr <= dut.lr;
        case (dut.state)
            2'd0: e_state <= go ? 2'd1 : 2'd0;
            2'd1: e_state <= 2'd2;
            2'd2: begin
                if (!go) e_state <= 2'd0;
                else if (issue_s && op == 4'd12) e_state <= 2'd3;
                else e_state <= 2'd2;
                if (issue_s) begin
                    e_pc <= npc_s;
                    if (op == 4'd5 && ir[10:9] == 2'd1) e_lr <= pc_inc;
                    if (mts_s && ir[3:0] == 4'd7) e_lr <= ra_x[8:0];
                end
            end
            default: e_state <= 2'd2;
        endcase
    end
    always @* if (f_past) begin
        // issue exactly when the ISA says so (all ops incl. DLY, LD/ST)
        assert (dut.issue == issue_s);
        // first EXEC cycle: an instruction with no stall and no S wait issues right there
        if (first_exec && go && op != 4'd15 && !stall_s && !s_eff) assert (dut.issue);
        // nothing issues when stopped; FETCH and MEM2 never issue
        if (!go) assert (!dut.issue);
        if (dut.state != 2'd2) assert (!dut.issue);
        // memory address: the next instruction is fetched in the issue cycle
        if (dut.issue && op != 4'd12) assert (mem_addr == npc_s);
        if (!dut.issue) assert (mem_addr == pc);
    end
    always @* if (chk) begin
        assert (dut.state == e_state);
        assert (pc == e_pc);
        assert (dut.lr == e_lr);
    end
`endif

    // ==================================================================
    // Theorem 4: outputs
    // ==================================================================
`ifdef T_OUT
    logic [4:0] e_out, e_oe, q_out, q_oe;
    logic       q_issue, q_go3;
    wire [3:0] od_n = (ir[1:0] == 2'd1) ? (dut.mode[0] ? {2'b0, dut.osr[7:6]} : {2'b0, dut.osr[1:0]})
                    : (ir[1:0] == 2'd2) ? (dut.mode[0] ? dut.osr[7:4] : dut.osr[3:0])
                    :                     {3'b0, dut.mode[0] ? dut.osr[7] : dut.osr[0]};
    wire       b_o   = (ir[1:0] == 2'd3) ? !dut.last_bit : od_n[0];
    wire       cur   = dut.out[ir[3:2]];
    wire       lv_o  = (ir[6:5] == 2'd0) ? b_o : (ir[6:5] == 2'd1) ? !b_o
                     : (ir[6:5] == 2'd2) ? (b_o ? cur : !cur) : (b_o ? !cur : cur);
    wire [4:0] mask  = ir[9:5];
    always @(posedge clk) begin
        q_out <= out; q_oe <= oe; q_issue <= dut.issue; q_go3 <= go;
        e_out <= out; e_oe <= oe;
        if (issue_s) begin
            if (op == 4'd0 || op == 4'd1)
                case (ir[10:9])
                    2'd1: e_out[4] <= 1'b0;
                    2'd2: e_out[4] <= 1'b1;
                    2'd3: e_out[4] <= !out[4];
                    default: ;
                endcase
            if (op == 4'd0) begin
                if (ir[1:0] == 2'd1)      e_out[1:0] <= od_n[1:0] ^ {2{ir[6:5] == 2'd1}};
                else if (ir[1:0] == 2'd2) e_out[3:0] <= od_n ^ {4{ir[6:5] == 2'd1}};
                else begin
                    e_out[ir[3:2]] <= lv_o;
                    if (ir[4]) e_out[ir[3:2] ^ 2'd1] <= !lv_o;
                end
            end
            if (op == 4'd2) begin
                if (ir[10]) e_oe  <= (oe  & ~mask) | (ir[4:0] & mask);
                else        e_out <= (out & ~mask) | (ir[4:0] & mask);
            end
            if (op == 4'd14 && sub == 3'd1) e_out <= out ^ ir[4:0];
        end
    end
    always @* if (chk) begin
        assert (out == e_out);          // exact slot update, from the ISA
        assert (oe  == e_oe);
        if (!q_issue) begin             // paused, halted, stalled, waiting: no change
            assert (out == q_out);
            assert (oe  == q_oe);
        end
        if (!q_go3) begin
            assert (out == q_out);
            assert (oe  == q_oe);
        end
    end
`endif

    // ==================================================================
    // Theorem 5: FIFO discipline and counter ranges
    // ==================================================================
`ifdef T_FIFO
    // Environment: MTS CNT writes legal values (ocnt <= 8, icnt <= 7).
    always @* if (mts_s && ir[3:0] == 4'd12) assume (ra_x[3:0] <= 4'd8 && ra_x[7:4] <= 4'd7);
    wire auto_s = go && m_apull && dut.ocnt == 4'd0 && !dut.otag && !tx_empty
                  && !((dut.state == 2'd2) && ((op == 4'd14 && (sub == 3'd2 || sub == 3'd4))
                                             || (op == 4'd13 && ir[10] && ir[3:0] == 4'd8)));
    wire pop_s  = auto_s || (issue_s && op == 4'd14 && (sub == 3'd2 || sub == 3'd4));
    wire push_s = issue_s && ((op == 4'd14 && (sub == 3'd3 || sub == 3'd5))
                           || (op == 4'd1 && ir[1:0] != 2'd3 && m_apush && in_done));
    always @* if (f_past) begin
        assert (!(rx_push && rx_full));
        assert (!(tx_pop && tx_empty));
        assert (rx_push == push_s);
        assert (tx_pop  == pop_s);
        assert (dut.ocnt <= 4'd8);
        assert (dut.icnt <= 4'd7);
        if (!go) assert (!rx_push && !tx_pop);
    end
`endif

    // ==================================================================
    // Cover
    // ==================================================================
`ifdef T_COVER
    logic        armed2; logic [31:0] since2, tickt2; logic [3:0] nev2; logic bad2;
    wire         tk2 = go && armed2 && since2 == tickt2;
    wire         ev2 = (dut.issue && s_eff) || dly_cnt;
    always @(posedge clk) begin
        if (rst) begin armed2 <= 0; nev2 <= 0; bad2 <= 0; since2 <= 0; tickt2 <= 0; end
        else if (go) begin
            since2 <= since2 + 1;
            if (armed2 && tk2) tickt2 <= tickt2 + dut.period;
            if (armed2 && ev2) begin nev2 <= nev2 + 1; if (!tk2) bad2 <= 1; end
            if (sync_s) begin armed2 <= dut.period != 0 && dut.frac == 0 && !dut.mode[3]; since2 <= 1;
                tickt2 <= {16'd0, ph_s}; nev2 <= 0; end
        end
    end
    always @* if (f_past) begin
        cover (dut.issue && s_eff);
        cover (sync_s);
        cover (armed2 && nev2 == 4'd3 && !late && !bad2);        // three on-grid @ events, LATE clear
        cover (armed2 && bad2 && late);                          // off-grid @ sets LATE
        cover (dut.issue && s_eff && dut.pend && sp_tick);       // two ticks available
        cover (dut.issue && op == 4'd4 && cond_s);               // taken BR
        cover (dut.issue && op == 4'd6 && ra_s != 16'd1);        // taken DJNZ
        cover (dut.issue && op == 4'd12);                        // LD/ST
        cover (dut.issue && op == 4'd15);                        // DLY
        cover (dut.issue && op == 4'd2 && ir[10]);               // SETE
        cover (dut.issue && op == 4'd0 && ir[1:0] == 2'd2);      // OUT 4 bits
        cover (rx_push);
        cover (tx_pop);
        cover (dut.issue && op == 4'd3 && ir[5] && !ir[11] && !cond_s && tav);  // WAIT.T timeout
        cover (late && !dut.halted && run);
    end
`endif
endmodule
