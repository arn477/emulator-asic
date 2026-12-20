// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * One lane: a 16-bit CPU that executes directly from the SRAM output, so every
 * instruction, taken branches included, takes one cycle. An instruction with
 * the S bit issues only in a cycle where a timer tick is available. See
 * docs/ISA.md, which is the reference for every rule implemented here.
 *
 * lane.sv keeps decode, conditions, issue/stall, the sequencer, the register file, the special-register read,
 * flags/configuration and the output slots. The rest is split out, all in plain ports:
 *   lane_timer   tick timer, SYNC phase, period/frac accumulator, pend, now, DLY counter
 *   lane_bitio   OSR/ISR shifters, CRC, run length, last_bit and the NRZI level (one always_ff, priority order kept)
 *   lane_alu     the combinational ALU with its single shared adder
 */
module lane (
    input  wire         clk,
    input  wire         chip_rst,
    input  wire         rst,
    input  wire         run,
    input  wire  [1:0]  lane_id,

    // Memory port. The host owns the memory while the lane is idle.
    output logic        mem_we,
    output logic [8:0]  mem_addr,
    output logic [15:0] mem_wdata,
    input  wire  [15:0] mem_rdata,

    // FIFOs
    input  wire         tx_empty,
    input  wire  [8:0]  tx_head,
    output logic        tx_pop,
    input  wire         rx_full,
    output logic        rx_push,
    output logic [8:0]  rx_wdata,

    // Events and sticky flags
    input  wire         evt_set,
    output logic [3:0]  evt_out,
    input  wire         late_clr,
    input  wire         irq_clr,
    output logic        late,
    output logic        irq,
    output logic        evt,
    output logic        halted,
    output logic        idle,
    output logic [8:0]  pc,

    // Pins: synchronised inputs, output slots {CK, D3..D0}
    input  wire  [3:0]  in,
    output logic [4:0]  out,
    output logic [4:0]  oe
);

    // ------------------------------------------------------------------
    // State
    // ------------------------------------------------------------------
    logic [1:0]  state;
    logic [15:0] r [0:7];
    logic        flag_z;
    logic        flag_c;
    logic [8:0]  lr;
    logic [7:0]  osr;      // lane_bitio
    logic [7:0]  isr;      // lane_bitio
    logic [3:0]  ocnt;     // lane_bitio
    logic [3:0]  icnt;     // lane_bitio
    logic        otag;     // lane_bitio
    logic        last_bit; // lane_bitio
    logic [2:0]  run_len;  // lane_bitio
    logic [31:0] crc;      // lane_bitio
    logic [31:0] poly;
    logic [15:0] period;   // lane_timer
    logic [15:0] now;      // lane_timer
    logic [7:0]  frac;     // lane_timer
    logic        pend;     // lane_timer
    logic [7:0]  mode;
    logic        in0_q;
    logic        mem2_load;
    logic [2:0]  mem2_rd;

    logic        m_msb;
    logic        m_apull;
    logic        m_apush;
    logic        m_track;
    logic        m_same;
    logic [2:0]  m_runn;
    assign {m_runn, m_same, m_track, m_apush, m_apull, m_msb} = mode;

    // ------------------------------------------------------------------
    // Decode
    // ------------------------------------------------------------------
    logic [15:0] ir;
    logic [3:0]  op;
    logic        go;
    logic        exec;
    logic        s_bit;
    logic        stall;
    logic        issue;
    assign ir    = mem_rdata;
    assign op    = ir[15:12];
    assign go    = run && !halted;
    assign exec  = (state == isa::ST_EXEC) && go;
    assign idle  = (state == isa::ST_IDLE);
    assign s_bit = ir[11] && (op != isa::OP_BR) && (op != isa::OP_DLY);

    logic is_out;
    logic is_in;
    logic is_mem;
    logic is_mts;
    logic is_misc;
    logic ms_pull;
    logic ms_push;
    logic ms_pop;
    logic ms_psh;
    logic ms_sync;
    logic ms_ctl;
    assign is_out  = (op == isa::OP_OUT);
    assign is_in   = (op == isa::OP_IN);
    assign is_mem  = (op == isa::OP_MEM);
    assign is_mts  = (op == isa::OP_SREG) && ir[10];
    assign is_misc = (op == isa::OP_MISC);
    assign ms_pull = is_misc && (ir[10:8] == isa::MS_PULL);
    assign ms_push = is_misc && (ir[10:8] == isa::MS_PUSH);
    assign ms_pop  = is_misc && (ir[10:8] == isa::MS_POP);
    assign ms_psh  = is_misc && (ir[10:8] == isa::MS_PSH);
    assign ms_sync = is_misc && (ir[10:8] == isa::MS_SYNC);
    assign ms_ctl  = is_misc && (ir[10:8] == isa::MS_CTL);

    // Register read ports. Port A is the destination or the data source.
    logic [2:0]  ra_sel;
    logic [2:0]  rb_sel;
    logic [15:0] ra;
    logic [15:0] rb;
    always_comb begin
        case (op)
            isa::OP_ALU:          ra_sel = ir[5:3];
            isa::OP_MEM, isa::OP_SREG: ra_sel = ir[9:7];
            isa::OP_JMP, isa::OP_MISC: ra_sel = ir[2:0];
            default:         ra_sel = ir[10:8];
        endcase
    end
    assign rb_sel = is_mem ? ir[6:4] : ir[2:0];
    assign ra     = r[ra_sel];
    assign rb     = r[rb_sel];

    // ------------------------------------------------------------------
    // Timer (lane_timer), instantiated after issue, which feeds it
    // ------------------------------------------------------------------
    logic        tick_av;
    logic        edge0;
    logic        consume;
    logic        wait_timeout;
    logic        dly_wait;
    assign edge0 = in[0] ^ in0_q;

    // ------------------------------------------------------------------
    // Conditions
    // ------------------------------------------------------------------
    logic        out_empty;
    logic        cond;
    logic [15:0] cond_vec;
    assign out_empty = (ocnt == 4'd0) && !(m_apull && !otag && !tx_empty);
    assign cond_vec  = {otag, last_bit, evt, (run_len == m_runn),
                        out_empty, !rx_full, !tx_empty, edge0,
                        in,
                        (icnt == 4'd0), flag_c, flag_z, 1'b1};
    assign cond      = cond_vec[ir[3:0]] ^ ir[4];

    // ------------------------------------------------------------------
    // Output and input shifters, CRC, run length (lane_bitio)
    // ------------------------------------------------------------------
    logic [1:0] sw;
    logic [1:0] slot;
    logic [1:0] code;
    logic       sh_extra;
    assign sw       = ir[1:0];
    assign slot     = ir[3:2];
    assign code     = ir[6:5];
    assign sh_extra = (sw == isa::SW_EXTRA);

    logic [3:0] od;
    logic       olevel;
    logic       in_done;
    logic [7:0] isr_next;
    logic       auto_pull;
    lane_bitio u_bitio (
        .clk(clk), .rst(rst), .issue(issue),
        .is_out(is_out), .is_in(is_in), .is_mts(is_mts),
        .ms_pull(ms_pull), .ms_push(ms_push), .ms_ctl(ms_ctl), .sh_extra(sh_extra), .auto_pull(auto_pull),
        .ir_lo(ir[3:0]), .ir_hi(ir[8:5]), .in(in), .out_cur(out[{1'b0, slot}]),
        .m_msb(m_msb), .m_same(m_same), .poly(poly), .ra(ra), .tx_head(tx_head),
        .osr(osr), .ocnt(ocnt), .otag(otag), .isr(isr), .icnt(icnt),
        .last_bit(last_bit), .run_len(run_len), .crc(crc),
        .od(od), .olevel(olevel), .in_done(in_done), .isr_next(isr_next)
    );

    // ------------------------------------------------------------------
    // Issue
    // ------------------------------------------------------------------
    assign wait_timeout = (op == isa::OP_WAIT) && ir[5] && !ir[11] && !cond && tick_av;

    always_comb begin
        case (op)
            isa::OP_OUT:  stall = !sh_extra && (ocnt == 4'd0);
            isa::OP_IN:   stall = !sh_extra && m_apush && in_done && rx_full;
            isa::OP_WAIT: stall = !cond && !wait_timeout;
            isa::OP_DLY:  stall = dly_wait;
            isa::OP_MISC: stall = ((ms_pull || ms_pop) && tx_empty)
                             || ((ms_push || ms_psh) && rx_full);
            default: stall = 1'b0;
        endcase
    end
    assign issue   = exec && !stall && (!s_bit || tick_av);
    assign consume = (issue && (s_bit || wait_timeout))
                     || (exec && (op == isa::OP_DLY) && ir[8] && tick_av);

    // ------------------------------------------------------------------
    // ALU (lane_alu)
    // ------------------------------------------------------------------
    logic [3:0]  fn;
    logic        fn_valid;
    logic        alu_cout;
    logic        alu_c;
    logic        alu_c_en;
    logic [15:0] alu_sum;
    logic [15:0] alu_res;
    assign fn       = ir[9:6];
    assign fn_valid = (fn[3:1] != 3'b111);
    lane_alu u_alu (
        .op(op), .fn(fn), .imm(ir[7:0]), .ra(ra), .rb(rb), .last_bit(last_bit),
        .sum(alu_sum), .cout(alu_cout), .res(alu_res), .c(alu_c), .c_en(alu_c_en)
    );

    // ------------------------------------------------------------------
    // Special register read
    // ------------------------------------------------------------------
    logic [15:0] sreg_rd;
    always_comb begin
        case (ir[3:0])
            isa::SR_PERIOD: sreg_rd = period;
            isa::SR_FRAC:   sreg_rd = {8'd0, frac};
            isa::SR_MODE:   sreg_rd = {8'd0, mode};
            isa::SR_CRCL:   sreg_rd = crc[15:0];
            isa::SR_CRCH:   sreg_rd = crc[31:16];
            isa::SR_POLYL:  sreg_rd = poly[15:0];
            isa::SR_POLYH:  sreg_rd = poly[31:16];
            isa::SR_LR:     sreg_rd = {7'd0, lr};
            isa::SR_OSR:    sreg_rd = {8'd0, osr};
            isa::SR_ISR:    sreg_rd = {8'd0, isr};
            isa::SR_NOW:    sreg_rd = now;
            isa::SR_PINS:   sreg_rd = {2'd0, oe, out, in};
            isa::SR_CNT:    sreg_rd = {5'd0, run_len, icnt, ocnt};
            isa::SR_STAT:   sreg_rd = {13'd0, late, lane_id};
            default:   sreg_rd = 16'd0;
        endcase
    end

    // ------------------------------------------------------------------
    // Next pc and memory port
    // ------------------------------------------------------------------
    logic [8:0] pc_inc;
    logic [8:0] pc_rel;
    logic [8:0] npc;
    logic [8:0] ea;
    assign pc_inc = pc + 9'd1;
    assign pc_rel = pc + ((op == isa::OP_BR) ? {{2{ir[11]}}, ir[11:5]} : {ir[7], ir[7:0]});
    assign ea     = rb[8:0] + {5'd0, ir[3:0]};
    always_comb begin
        case (op)
            isa::OP_BR:   npc = cond ? pc_rel : pc_inc;
            isa::OP_DJNZ: npc = (ra != 16'd1) ? pc_rel : pc_inc;
            isa::OP_JMP: begin
                case (ir[10:9])
                    isa::JK_RET:  npc = lr;
                    isa::JK_JR:   npc = ra[8:0];
                    default: npc = ir[8:0];
                endcase
            end
            default: npc = pc_inc;
        endcase
    end

    assign mem_we    = issue && is_mem && ir[10];
    assign mem_wdata = ra;
    assign mem_addr  = !issue ? pc : is_mem ? ea : npc;

    // ------------------------------------------------------------------
    // FIFO side and events
    // ------------------------------------------------------------------
    logic osr_claimed;
    assign osr_claimed = (state == isa::ST_EXEC)
                         && (ms_pull || ms_pop || (is_mts && (ir[3:0] == isa::SR_OSR)));
    assign auto_pull   = go && m_apull && (ocnt == 4'd0) && !otag && !tx_empty && !osr_claimed;
    assign tx_pop      = auto_pull || (issue && (ms_pull || ms_pop));
    assign rx_push     = issue && (ms_push || ms_psh
                                   || (is_in && !sh_extra && m_apush && in_done));
    assign rx_wdata    = is_in  ? {1'b0, isr_next}
                       : ms_psh ? ra[8:0]
                       :          {ir[0], isr};
    assign evt_out     = (issue && ms_ctl) ? ir[3:0] : 4'd0;

    // ------------------------------------------------------------------
    // Register file write-back
    // ------------------------------------------------------------------
    logic        wb_en;
    logic [2:0]  wb_sel;
    logic [15:0] wb_data;
    always_comb begin
        wb_en   = 1'b0;
        wb_sel  = ra_sel;
        wb_data = alu_sum;
        if (state == isa::ST_MEM2) begin
            wb_en   = mem2_load;
            wb_sel  = mem2_rd;
            wb_data = mem_rdata;
        end else begin
            case (op)
                isa::OP_DJNZ, isa::OP_ADDI: wb_en = issue;
                isa::OP_LDI: begin
                    wb_en   = issue;
                    wb_data = {8'd0, ir[7:0]};
                end
                isa::OP_LDIH: begin
                    wb_en   = issue;
                    wb_data = {ir[7:0], ra[7:0]};
                end
                isa::OP_ALU: begin
                    wb_en   = issue && fn_valid && (fn != isa::FN_CMP) && (fn != isa::FN_TST);
                    wb_data = alu_res;
                end
                isa::OP_SREG: begin
                    wb_en   = issue && !ir[10];
                    wb_data = sreg_rd;
                end
                isa::OP_MISC: begin
                    wb_en   = issue && ms_pop;
                    wb_data = {7'd0, tx_head};
                end
                default: ;
            endcase
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            for (int i = 0; i < 8; i = i + 1) r[i] <= 16'd0;
        end else if (wb_en) begin
            r[wb_sel] <= wb_data;
        end
    end

    // ------------------------------------------------------------------
    // Sequencer
    // ------------------------------------------------------------------
    always_ff @(posedge clk) begin
        if (rst) begin
            state     <= isa::ST_IDLE;
            pc        <= 9'd0;
            lr        <= 9'd0;
            mem2_load <= 1'b0;
            mem2_rd   <= 3'd0;
        end else begin
            case (state)
                isa::ST_IDLE:  if (go) state <= isa::ST_FETCH;
                isa::ST_FETCH: state <= isa::ST_EXEC;
                isa::ST_EXEC: begin
                    if (!go)                  state <= isa::ST_IDLE;
                    else if (issue && is_mem) state <= isa::ST_MEM2;
                end
                default:  state <= isa::ST_EXEC;
            endcase
            if (issue) begin
                pc        <= npc;
                mem2_load <= is_mem && !ir[10];
                mem2_rd   <= ir[9:7];
                if ((op == isa::OP_JMP) && (ir[10:9] == isa::JK_CALL)) lr <= pc_inc;
                if (is_mts && (ir[3:0] == isa::SR_LR))            lr <= ra[8:0];
            end
        end
    end

    lane_timer u_timer (
        .clk(clk), .rst(rst), .go(go), .ir(ir[8:0]), .ra(ra),
        .sync(issue && ms_sync), .mts(issue && is_mts), .consume(consume), .edge0(edge0), .m_track(m_track),
        .dly_exec(exec && (op == isa::OP_DLY)),
        .tick_av(tick_av), .pend(pend), .period(period), .frac(frac), .now(now), .dly_wait(dly_wait)
    );

    // ------------------------------------------------------------------
    // Sticky flags
    // ------------------------------------------------------------------
    logic evt_used;
    assign evt_used = issue && (op == isa::OP_WAIT) && (ir[4:0] == {1'b0, isa::CC_EVT});
    always_ff @(posedge clk) begin
        if (rst) begin
            late   <= 1'b0;
            irq    <= 1'b0;
            evt    <= 1'b0;
            halted <= 1'b0;
        end else begin
            late   <= (consume && pend && !wait_timeout) || (late && !late_clr);
            irq    <= (issue && ms_ctl && ir[4]) || (irq && !irq_clr);
            evt    <= evt_set || (evt && !evt_used);
            halted <= halted || (issue && ms_ctl && ir[7]);
        end
    end

    // Edge detector history keeps running while the lane is stopped or reset.
    always_ff @(posedge clk) begin
        if (chip_rst) in0_q <= 1'b0;
        else          in0_q <= in[0];
    end

    // ------------------------------------------------------------------
    // Flags and configuration
    // ------------------------------------------------------------------
    always_ff @(posedge clk) begin
        if (rst) begin
            flag_z <= 1'b0;
            flag_c <= 1'b0;
            mode   <= 8'd0;
            poly   <= 32'd0;
        end else if (issue) begin
            if ((op == isa::OP_ADDI) || (op == isa::OP_CMPI)) begin
                flag_z <= (alu_sum == 16'd0);
                flag_c <= alu_cout;
            end
            if ((op == isa::OP_ALU) && fn_valid) begin
                flag_z <= (alu_res == 16'd0);
                if (alu_c_en) flag_c <= alu_c;
            end
            if ((op == isa::OP_WAIT) && ir[5] && !ir[11]) flag_z <= !cond;
            if (is_mts && (ir[3:0] == isa::SR_MODE))      mode        <= ra[7:0];
            if (is_mts && (ir[3:0] == isa::SR_POLYL))     poly[15:0]  <= ra;
            if (is_mts && (ir[3:0] == isa::SR_POLYH))     poly[31:16] <= ra;
        end
    end

    // ------------------------------------------------------------------
    // Output slots
    // ------------------------------------------------------------------
    always_ff @(posedge clk) begin
        if (rst) begin
            out <= 5'd0;
            oe  <= 5'd0;
        end else if (issue) begin
            if (is_out || is_in) begin
                case (ir[10:9])
                    2'd1:    out[4] <= 1'b0;
                    2'd2:    out[4] <= 1'b1;
                    2'd3:    out[4] <= !out[4];
                    default: ;
                endcase
            end
            if (is_out) begin
                case (sw)
                    isa::SW_2: out[1:0] <= od[1:0] ^ {2{code == isa::CODE_INV}};
                    isa::SW_4: out[3:0] <= od ^ {4{code == isa::CODE_INV}};
                    default: begin
                        out[{1'b0, slot}] <= olevel;
                        if (ir[4]) out[{1'b0, slot ^ 2'd1}] <= !olevel;
                    end
                endcase
            end
            if (op == isa::OP_SET) begin
                if (ir[10]) oe  <= (oe  & ~ir[9:5]) | (ir[4:0] & ir[9:5]);
                else        out <= (out & ~ir[9:5]) | (ir[4:0] & ir[9:5]);
            end
            if (is_misc && (ir[10:8] == isa::MS_TGL)) out <= out ^ ir[4:0];
        end
    end

endmodule
