// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * The lane's ALU, purely combinational. One adder is shared by ADD/SUB/CMP, DJNZ (ra + -1), ADDI and CMPI: the
 * operand mux and the invert-for-subtract choose B, so no instruction has an adder of its own. `sum` and `cout`
 * are the raw adder result (DJNZ and ADDI write `sum`; ADDI and CMPI take Z and C from it); `res`, `c` and `c_en`
 * are the ALU-opcode result and its carry (c_en says whether the instruction updates C). See docs/ISA.md.
 */
module lane_alu (
    input  wire  [3:0]  op,
    input  wire  [3:0]  fn,
    input  wire  [7:0]  imm,        // ir[7:0]
    input  wire  [15:0] ra,
    input  wire  [15:0] rb,
    input  wire         last_bit,   // the bit SHLB shifts in

    output logic [15:0] sum,
    output logic        cout,
    output logic [15:0] res,
    output logic        c,
    output logic        c_en
);

    logic        alu_sub;
    logic [15:0] alu_b;
    always_comb begin
        alu_sub = 1'b0;
        case (op)
            isa::OP_DJNZ: alu_b = 16'hFFFF;
            isa::OP_ADDI: alu_b = {{8{imm[7]}}, imm};
            isa::OP_CMPI: begin
                alu_b   = {8'd0, imm};
                alu_sub = 1'b1;
            end
            default: begin
                alu_b   = rb;
                alu_sub = (fn != isa::FN_ADD);
            end
        endcase
    end
    assign {cout, sum} = {1'b0, ra} + {1'b0, alu_b ^ {16{alu_sub}}} + {16'd0, alu_sub};

    always_comb begin
        c    = cout;
        c_en = 1'b0;
        case (fn)
            isa::FN_ADD, isa::FN_SUB, isa::FN_CMP: begin
                res  = sum;
                c_en = 1'b1;
            end
            isa::FN_AND, isa::FN_TST: res = ra & rb;
            isa::FN_OR:          res = ra | rb;
            isa::FN_XOR:         res = ra ^ rb;
            isa::FN_SHL, isa::FN_SHLB: begin
                res  = {rb[14:0], (fn == isa::FN_SHLB) && last_bit};
                c    = rb[15];
                c_en = 1'b1;
            end
            isa::FN_SHR: begin
                res  = {1'b0, rb[15:1]};
                c    = rb[0];
                c_en = 1'b1;
            end
            isa::FN_NOT:  res = ~rb;
            isa::FN_SWAP: res = {rb[7:0], rb[15:8]};
            isa::FN_REV:  res = {8'd0, rb[0], rb[1], rb[2], rb[3], rb[4], rb[5], rb[6], rb[7]};
            default: res = rb;
        endcase
    end

endmodule
