// SPDX-License-Identifier: Apache-2.0
// FROZEN REFERENCE for formal/equiv: src/lane.sv exactly as of main c0dba26 (before the split into lane_alu,
// lane_timer, lane_bitio), with only the module renamed lane -> lane_ref. Do not edit, do not simulate or synthesise
// it as part of the chip. See formal/README.md and docs/VERIFICATION.md section 4.1.
`default_nettype none

/*
 * One lane: a 16-bit CPU that executes directly from the SRAM output, so every
 * instruction, taken branches included, takes one cycle. An instruction with
 * the S bit issues only in a cycle where a timer tick is available. See
 * docs/ISA.md, which is the reference for every rule implemented here.
 */
module lane_ref (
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
    logic [7:0]  osr;
    logic [7:0]  isr;
    logic [3:0]  ocnt;
    logic [3:0]  icnt;
    logic        otag;
    logic        last_bit;
    logic        lvl;
    logic [2:0]  run_len;
    logic [31:0] crc;
    logic [31:0] poly;
    logic [15:0] period;
    logic [15:0] tcnt;
    logic [15:0] now;
    logic [7:0]  frac;
    logic [7:0]  acc;
    logic        pend;
    logic [7:0]  mode;
    logic        dact;
    logic [7:0]  dcnt;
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
    // Timer
    // ------------------------------------------------------------------
    logic        timer_on;
    logic        tick;
    logic        tick_av;
    logic        edge0;
    logic        consume;
    logic        wait_timeout;
    logic [8:0]  acc_sum;
    logic [15:0] half_m1;
    logic [17:0] phase_x4;
    logic [15:0] phase;
    logic [15:0] phase_m1;
    assign timer_on = (period != 16'd0);
    assign tick     = go && timer_on && (tcnt == 16'd0);
    assign tick_av  = tick || pend;
    assign edge0    = in[0] ^ in0_q;
    assign acc_sum  = {1'b0, acc} + {1'b0, frac};
    assign half_m1  = (period[15:1] == 15'd0) ? 16'd0 : {1'b0, period[15:1]} - 16'd1;
    assign phase_x4 = {2'b00, period}
                    + (ir[0] ? {2'b00, period} : 18'd0)
                    + (ir[1] ? {1'b0, period, 1'b0} : 18'd0);
    assign phase    = ir[7] ? phase_x4[17:2] : {9'd0, ir[6:0]};
    assign phase_m1 = (phase == 16'd0) ? 16'd0 : phase - 16'd1;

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
    // Output shifter
    // ------------------------------------------------------------------
    logic [1:0] sw;
    logic [1:0] slot;
    logic [1:0] code;
    logic       sh_extra;
    logic       sh_wide;
    logic [3:0] sh_n;
    assign sw       = ir[1:0];
    assign slot     = ir[3:2];
    assign code     = ir[6:5];
    assign sh_extra = (sw == isa::SW_EXTRA);
    assign sh_wide  = (sw == isa::SW_2) || (sw == isa::SW_4);
    assign sh_n     = (sw == isa::SW_2) ? 4'd2 : (sw == isa::SW_4) ? 4'd4 : 4'd1;

    logic [3:0] od;
    logic [7:0] osr_next;
    logic       obit;
    logic       olevel;
    always_comb begin
        case (sw)
            isa::SW_2: begin
                od       = {2'b00, m_msb ? osr[7:6] : osr[1:0]};
                osr_next = m_msb ? {osr[5:0], 2'b00} : {2'b00, osr[7:2]};
            end
            isa::SW_4: begin
                od       = m_msb ? osr[7:4] : osr[3:0];
                osr_next = m_msb ? {osr[3:0], 4'b0000} : {4'b0000, osr[7:4]};
            end
            default: begin
                od       = {3'b000, m_msb ? osr[7] : osr[0]};
                osr_next = m_msb ? {osr[6:0], 1'b0} : {1'b0, osr[7:1]};
            end
        endcase
    end
    assign obit = sh_extra ? !last_bit : od[0];
    always_comb begin
        case (code)
            isa::CODE_RAW:  olevel = obit;
            isa::CODE_INV:  olevel = !obit;
            isa::CODE_NRZI: olevel = obit ? out[{1'b0, slot}] : !out[{1'b0, slot}];
            default:   olevel = obit ? !out[{1'b0, slot}] : out[{1'b0, slot}];
        endcase
    end

    // ------------------------------------------------------------------
    // Input shifter
    // ------------------------------------------------------------------
    logic       ix;
    logic       ibit;
    logic       in_done;
    logic [3:0] id;
    logic [4:0] icnt_sum;
    logic [7:0] isr_next;
    assign ix = in[slot];
    always_comb begin
        case (code)
            isa::CODE_RAW:  ibit = ix;
            isa::CODE_INV:  ibit = !ix;
            isa::CODE_NRZI: ibit = (ix == lvl);
            default:   ibit = (ix != lvl);
        endcase
    end
    assign id       = in ^ {4{code == isa::CODE_INV}};
    assign icnt_sum = {1'b0, icnt} + {1'b0, sh_n};
    assign in_done  = (icnt_sum >= 5'd8);
    always_comb begin
        case (sw)
            isa::SW_2:    isr_next = m_msb ? {isr[5:0], id[1:0]} : {id[1:0], isr[7:2]};
            isa::SW_4:    isr_next = m_msb ? {isr[3:0], id}      : {id, isr[7:4]};
            default: isr_next = m_msb ? {isr[6:0], ibit}    : {ibit, isr[7:1]};
        endcase
    end

    // ------------------------------------------------------------------
    // CRC and run length, fed with the logical bit of IN or OUT
    // ------------------------------------------------------------------
    logic        sbit;
    logic        run_hit;
    logic [31:0] crc_next;
    logic [2:0]  run_next;
    assign sbit     = is_out ? obit : ibit;
    assign crc_next = {1'b0, crc[31:1]} ^ ((crc[0] ^ sbit) ? poly : 32'd0);
    assign run_hit  = m_same ? (sbit == last_bit) : sbit;
    assign run_next = !run_hit          ? {2'b00, m_same}
                    : (run_len == 3'd7) ? 3'd7
                    :                     run_len + 3'd1;

    // ------------------------------------------------------------------
    // Issue
    // ------------------------------------------------------------------
    logic [7:0] dly_start;
    logic [7:0] dly_left;
    assign dly_start    = dact ? dcnt : (ir[7:0] == 8'd0) ? 8'd1 : ir[7:0];
    assign dly_left     = dly_start - {7'd0, !ir[8] || tick_av};
    assign wait_timeout = (op == isa::OP_WAIT) && ir[5] && !ir[11] && !cond && tick_av;

    always_comb begin
        case (op)
            isa::OP_OUT:  stall = !sh_extra && (ocnt == 4'd0);
            isa::OP_IN:   stall = !sh_extra && m_apush && in_done && rx_full;
            isa::OP_WAIT: stall = !cond && !wait_timeout;
            isa::OP_DLY:  stall = (dly_left != 8'd0);
            isa::OP_MISC: stall = ((ms_pull || ms_pop) && tx_empty)
                             || ((ms_push || ms_psh) && rx_full);
            default: stall = 1'b0;
        endcase
    end
    assign issue   = exec && !stall && (!s_bit || tick_av);
    assign consume = (issue && (s_bit || wait_timeout))
                     || (exec && (op == isa::OP_DLY) && ir[8] && tick_av);

    // ------------------------------------------------------------------
    // ALU
    // ------------------------------------------------------------------
    logic [3:0]  fn;
    logic        fn_valid;
    logic        alu_sub;
    logic        alu_cout;
    logic        alu_c;
    logic        alu_c_en;
    logic [15:0] alu_b;
    logic [15:0] alu_sum;
    logic [15:0] alu_res;
    assign fn       = ir[9:6];
    assign fn_valid = (fn[3:1] != 3'b111);
    always_comb begin
        alu_sub = 1'b0;
        case (op)
            isa::OP_DJNZ: alu_b = 16'hFFFF;
            isa::OP_ADDI: alu_b = {{8{ir[7]}}, ir[7:0]};
            isa::OP_CMPI: begin
                alu_b   = {8'd0, ir[7:0]};
                alu_sub = 1'b1;
            end
            default: begin
                alu_b   = rb;
                alu_sub = (fn != isa::FN_ADD);
            end
        endcase
    end
    assign {alu_cout, alu_sum} = {1'b0, ra} + {1'b0, alu_b ^ {16{alu_sub}}} + {16'd0, alu_sub};

    always_comb begin
        alu_c    = alu_cout;
        alu_c_en = 1'b0;
        case (fn)
            isa::FN_ADD, isa::FN_SUB, isa::FN_CMP: begin
                alu_res  = alu_sum;
                alu_c_en = 1'b1;
            end
            isa::FN_AND, isa::FN_TST: alu_res = ra & rb;
            isa::FN_OR:          alu_res = ra | rb;
            isa::FN_XOR:         alu_res = ra ^ rb;
            isa::FN_SHL, isa::FN_SHLB: begin
                alu_res  = {rb[14:0], (fn == isa::FN_SHLB) && last_bit};
                alu_c    = rb[15];
                alu_c_en = 1'b1;
            end
            isa::FN_SHR: begin
                alu_res  = {1'b0, rb[15:1]};
                alu_c    = rb[0];
                alu_c_en = 1'b1;
            end
            isa::FN_NOT:  alu_res = ~rb;
            isa::FN_SWAP: alu_res = {rb[7:0], rb[15:8]};
            isa::FN_REV:  alu_res = {8'd0, rb[0], rb[1], rb[2], rb[3], rb[4], rb[5], rb[6], rb[7]};
            default: alu_res = rb;
        endcase
    end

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
    logic auto_pull;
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

    // ------------------------------------------------------------------
    // Timer registers and delay counter
    // ------------------------------------------------------------------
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
            if (issue && ms_sync) begin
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
            if (issue && is_mts && (ir[3:0] == isa::SR_PERIOD)) period <= ra;
            if (issue && is_mts && (ir[3:0] == isa::SR_FRAC))   frac   <= ra[7:0];
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            dact <= 1'b0;
            dcnt <= 8'd0;
        end else if (exec && (op == isa::OP_DLY)) begin
            dact <= (dly_left != 8'd0);
            dcnt <= dly_left;
        end
    end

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
    // Shift registers, CRC, run length. Later assignments win.
    // ------------------------------------------------------------------
    always_ff @(posedge clk) begin
        if (rst) begin
            osr      <= 8'd0;
            ocnt     <= 4'd0;
            otag     <= 1'b0;
            isr      <= 8'd0;
            icnt     <= 4'd0;
            last_bit <= 1'b0;
            lvl      <= 1'b0;
            run_len  <= 3'd0;
            crc      <= 32'd0;
        end else begin
            if (issue && (is_out || is_in)) begin
                last_bit <= !sh_wide ? sbit : is_out ? od[0] : id[0];
                if (!sh_wide && ir[8]) crc     <= crc_next;
                if (!sh_wide && ir[7]) run_len <= run_next;
            end
            if (issue && is_out && !sh_extra) begin
                osr  <= osr_next;
                ocnt <= (ocnt <= sh_n) ? 4'd0 : ocnt - sh_n;
            end
            if (issue && is_in && !sh_wide) lvl <= ix;
            if (issue && is_in && !sh_extra) begin
                isr  <= isr_next;
                icnt <= in_done ? 4'd0 : icnt_sum[3:0];
            end
            if (issue && ms_push) icnt <= 4'd0;
            if (issue && ms_ctl && ir[5]) begin
                isr     <= 8'd0;
                icnt    <= 4'd0;
                run_len <= 3'd0;
            end
            if (issue && ms_ctl && ir[6]) crc <= 32'hFFFF_FFFF;
            if (issue && is_mts) begin
                case (ir[3:0])
                    isa::SR_CRCL: crc[15:0]  <= ra;
                    isa::SR_CRCH: crc[31:16] <= ra;
                    isa::SR_ISR:  isr        <= ra[7:0];
                    isa::SR_OSR: begin
                        osr  <= ra[7:0];
                        ocnt <= 4'd8;
                        otag <= ra[8];
                    end
                    isa::SR_CNT: begin
                        ocnt    <= ra[3:0];
                        icnt    <= ra[7:4];
                        run_len <= ra[10:8];
                    end
                    default: ;
                endcase
            end
            if (auto_pull || (issue && ms_pull)) begin
                osr  <= tx_head[7:0];
                ocnt <= 4'd8;
                otag <= tx_head[8];
            end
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
