// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * The lane's bit-serial datapath: the output shifter (OSR, ocnt, otag), the input shifter (ISR, icnt), the CRC, the
 * run-length counter, last_bit and the NRZI level. All of it is one always_ff, because the instructions that
 * change these registers overlap (IN/OUT, PULL, PUSH, CTL clear bits, MTS) and the order of the assignments in
 * that block IS the priority between them: later assignments win. The lane decodes the instruction and passes the
 * qualified strobes; this module owns the registers and the combinational bit logic around them.
 * See docs/ISA.md.
 */
module lane_bitio (
    input  wire         clk,
    input  wire         rst,
    input  wire         issue,
    input  wire         is_out,
    input  wire         is_in,
    input  wire         is_mts,
    input  wire         ms_pull,
    input  wire         ms_push,
    input  wire         ms_ctl,
    input  wire         sh_extra,   // width field is SW_EXTRA (bit stuffing): decoded once in lane.sv
    input  wire         auto_pull,
    input  wire  [3:0]  ir_lo,      // ir[3:0]: width (1:0), slot (3:2), special register (3:0)
    input  wire  [8:5]  ir_hi,      // ir[8:5]: code (6:5), run-length enable (7), CRC enable (8), CTL clear/init (5, 6)
    input  wire  [3:0]  in,
    input  wire         out_cur,    // the output slot's current level, for NRZI on OUT
    input  wire         m_msb,
    input  wire         m_same,
    input  wire  [31:0] poly,
    input  wire  [15:0] ra,
    input  wire  [8:0]  tx_head,

    output logic [7:0]  osr,
    output logic [3:0]  ocnt,
    output logic        otag,
    output logic [7:0]  isr,
    output logic [3:0]  icnt,
    output logic        last_bit,
    output logic [2:0]  run_len,
    output logic [31:0] crc,
    output logic [3:0]  od,         // OUT: the bits sent this cycle
    output logic        olevel,     // OUT: the level to drive for a single-bit shift
    output logic        in_done,    // IN: this shift completes the byte
    output logic [7:0]  isr_next
);

    logic       lvl;        // NRZI input level: the last pin value IN sampled
    logic [1:0] sw;
    logic [1:0] slot;
    logic [1:0] code;
    logic       sh_wide;
    logic [3:0] sh_n;
    assign sw       = ir_lo[1:0];
    assign slot     = ir_lo[3:2];
    assign code     = ir_hi[6:5];
    assign sh_wide  = (sw == isa::SW_2) || (sw == isa::SW_4);
    assign sh_n     = (sw == isa::SW_2) ? 4'd2 : (sw == isa::SW_4) ? 4'd4 : 4'd1;

    // ------------------------------------------------------------------
    // Output shifter
    // ------------------------------------------------------------------
    logic [7:0] osr_next;
    logic       obit;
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
            isa::CODE_NRZI: olevel = obit ? out_cur : !out_cur;
            default:   olevel = obit ? !out_cur : out_cur;
        endcase
    end

    // ------------------------------------------------------------------
    // Input shifter
    // ------------------------------------------------------------------
    logic       ix;
    logic       ibit;
    logic [3:0] id;
    logic [4:0] icnt_sum;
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
                if (!sh_wide && ir_hi[8]) crc     <= crc_next;
                if (!sh_wide && ir_hi[7]) run_len <= run_next;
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
            if (issue && ms_ctl && ir_hi[5]) begin
                isr     <= 8'd0;
                icnt    <= 4'd0;
                run_len <= 3'd0;
            end
            if (issue && ms_ctl && ir_hi[6]) crc <= 32'hFFFF_FFFF;
            if (issue && is_mts) begin
                case (ir_lo)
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

endmodule
