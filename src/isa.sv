// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/* Shared encodings of the Metronome instruction set (docs/ISA.md). */
package isa;

    // Opcodes, ir[15:12]
    localparam logic [3:0] OP_OUT  = 4'd0;
    localparam logic [3:0] OP_IN   = 4'd1;
    localparam logic [3:0] OP_SET  = 4'd2;
    localparam logic [3:0] OP_WAIT = 4'd3;
    localparam logic [3:0] OP_BR   = 4'd4;
    localparam logic [3:0] OP_JMP  = 4'd5;
    localparam logic [3:0] OP_DJNZ = 4'd6;
    localparam logic [3:0] OP_LDI  = 4'd7;
    localparam logic [3:0] OP_LDIH = 4'd8;
    localparam logic [3:0] OP_ADDI = 4'd9;
    localparam logic [3:0] OP_CMPI = 4'd10;
    localparam logic [3:0] OP_ALU  = 4'd11;
    localparam logic [3:0] OP_MEM  = 4'd12;
    localparam logic [3:0] OP_SREG = 4'd13;
    localparam logic [3:0] OP_MISC = 4'd14;
    localparam logic [3:0] OP_DLY  = 4'd15;

    // Jump kinds, ir[10:9] (0 is a plain jump)
    localparam logic [1:0] JK_CALL = 2'd1;
    localparam logic [1:0] JK_RET  = 2'd2;
    localparam logic [1:0] JK_JR   = 2'd3;

    // Misc sub-opcodes, ir[10:8] (0 is NOP)
    localparam logic [2:0] MS_TGL  = 3'd1;
    localparam logic [2:0] MS_PULL = 3'd2;
    localparam logic [2:0] MS_PUSH = 3'd3;
    localparam logic [2:0] MS_POP  = 3'd4;
    localparam logic [2:0] MS_PSH  = 3'd5;
    localparam logic [2:0] MS_SYNC = 3'd6;
    localparam logic [2:0] MS_CTL  = 3'd7;

    // ALU functions, ir[9:6] (0 is MOV; 14 and 15 are reserved)
    localparam logic [3:0] FN_ADD  = 4'd1;
    localparam logic [3:0] FN_SUB  = 4'd2;
    localparam logic [3:0] FN_AND  = 4'd3;
    localparam logic [3:0] FN_OR   = 4'd4;
    localparam logic [3:0] FN_XOR  = 4'd5;
    localparam logic [3:0] FN_CMP  = 4'd6;
    localparam logic [3:0] FN_TST  = 4'd7;
    localparam logic [3:0] FN_SHL  = 4'd8;
    localparam logic [3:0] FN_SHR  = 4'd9;
    localparam logic [3:0] FN_SHLB = 4'd10;
    localparam logic [3:0] FN_NOT  = 4'd11;
    localparam logic [3:0] FN_SWAP = 4'd12;
    localparam logic [3:0] FN_REV  = 4'd13;

    // Special registers, ir[3:0]
    localparam logic [3:0] SR_PERIOD = 4'd0;
    localparam logic [3:0] SR_FRAC   = 4'd1;
    localparam logic [3:0] SR_MODE   = 4'd2;
    localparam logic [3:0] SR_CRCL   = 4'd3;
    localparam logic [3:0] SR_CRCH   = 4'd4;
    localparam logic [3:0] SR_POLYL  = 4'd5;
    localparam logic [3:0] SR_POLYH  = 4'd6;
    localparam logic [3:0] SR_LR     = 4'd7;
    localparam logic [3:0] SR_OSR    = 4'd8;
    localparam logic [3:0] SR_ISR    = 4'd9;
    localparam logic [3:0] SR_NOW    = 4'd10;
    localparam logic [3:0] SR_PINS   = 4'd11;
    localparam logic [3:0] SR_CNT    = 4'd12;
    localparam logic [3:0] SR_STAT   = 4'd13;

    // Condition select of the event flag
    localparam logic [3:0] CC_EVT = 4'd13;

    // Shift widths, ir[1:0] of IN/OUT (0 is one bit)
    localparam logic [1:0] SW_2     = 2'd1;
    localparam logic [1:0] SW_4     = 2'd2;
    localparam logic [1:0] SW_EXTRA = 2'd3;   // OUT: stuff bit, IN: drop bit

    // Pin codings, ir[6:5] of IN/OUT
    localparam logic [1:0] CODE_RAW  = 2'd0;
    localparam logic [1:0] CODE_INV  = 2'd1;
    localparam logic [1:0] CODE_NRZI = 2'd2;

    // Lane states
    localparam logic [1:0] ST_IDLE  = 2'd0;
    localparam logic [1:0] ST_FETCH = 2'd1;
    localparam logic [1:0] ST_EXEC  = 2'd2;
    localparam logic [1:0] ST_MEM2  = 2'd3;

endpackage
