// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * USB serial port (8N1) to the chip's SPI host port.
 *
 *   PC sends   {write, addr[6:0]}  count (0 = 256)  data bytes (writes only)
 *   PC gets    the data bytes of a read, or 0x06 after a write
 *
 * Every command is one SPI transaction. Address 0x7F is not passed on: bit 0 of
 * it is the board's loopback switch. A command that stalls for 2**TIMEOUT_LOG2
 * cycles is dropped, so the PC can always resynchronise by waiting.
 * The SPI byte time (16 * SPI_HALF) must be shorter than the serial byte time.
 */
module usb_bridge #(
    parameter int UART_DIV     = 60,   // clock cycles per serial bit
    parameter int SPI_HALF     = 8,    // clock cycles per half SCK period
    parameter int TIMEOUT_LOG2 = 22
) (
    input  wire  clk,
    input  wire  rst,

    input  wire  rxd,
    output logic txd,

    output logic sck,
    output logic mosi,
    output logic cs_n,
    input  wire  miso,

    output logic loopback
);

    localparam int UW = $clog2(UART_DIV + UART_DIV / 2 + 1);
    localparam int SW = $clog2(SPI_HALF + 1);

    typedef enum logic [2:0] {
        S_CMD,      // wait for the command byte
        S_COUNT,    // wait for the count byte
        S_ADDR,     // SPI: address byte
        S_DUMMY,    // SPI: dummy byte of a read
        S_DATA,     // write: wait for a byte. read: start the next byte
        S_XFER,     // SPI: data byte
        S_REPLY,    // send a read byte or the acknowledge
        S_GAP       // CS_n high between transactions
    } state_t;

    // ------------------------------------------------------------------
    // Serial receiver
    // ------------------------------------------------------------------
    logic [2:0]    rx_q;
    logic          rx_busy;
    logic [UW-1:0] rx_cnt;
    logic [3:0]    rx_bit;
    logic [7:0]    rx_sh;
    logic          rx_valid;
    always_ff @(posedge clk) begin
        rx_q     <= {rx_q[1:0], rxd};
        rx_valid <= 1'b0;
        if (rst) begin
            rx_q    <= 3'b111;
            rx_busy <= 1'b0;
            rx_cnt  <= '0;
            rx_bit  <= 4'd0;
            rx_sh   <= 8'd0;
        end else if (!rx_busy) begin
            if (rx_q[2] && !rx_q[1]) begin
                rx_busy <= 1'b1;
                rx_bit  <= 4'd0;
                rx_cnt  <= UW'(UART_DIV + UART_DIV / 2 - 1);    // centre of data bit 0
            end
        end else if (rx_cnt != '0) begin
            rx_cnt <= rx_cnt - 1'b1;
        end else begin
            rx_cnt <= UW'(UART_DIV - 1);
            rx_bit <= rx_bit + 4'd1;
            if (rx_bit == 4'd8) begin
                rx_busy  <= 1'b0;
                rx_valid <= rx_q[1];                            // needs a good stop bit
            end else begin
                rx_sh <= {rx_q[1], rx_sh[7:1]};
            end
        end
    end

    // ------------------------------------------------------------------
    // Serial transmitter
    // ------------------------------------------------------------------
    logic          tx_start;
    logic [7:0]    tx_byte;
    logic          tx_busy;
    logic [UW-1:0] tx_cnt;
    logic [3:0]    tx_bit;
    logic [8:0]    tx_sh;
    always_ff @(posedge clk) begin
        if (rst) begin
            txd     <= 1'b1;
            tx_busy <= 1'b0;
            tx_cnt  <= '0;
            tx_bit  <= 4'd0;
            tx_sh   <= 9'h1FF;
        end else if (!tx_busy) begin
            if (tx_start) begin
                tx_busy <= 1'b1;
                txd     <= 1'b0;
                tx_sh   <= {1'b1, tx_byte};
                tx_bit  <= 4'd0;
                tx_cnt  <= UW'(UART_DIV - 1);
            end
        end else if (tx_cnt != '0) begin
            tx_cnt <= tx_cnt - 1'b1;
        end else begin
            tx_cnt <= UW'(UART_DIV - 1);
            if (tx_bit == 4'd9) begin
                tx_busy <= 1'b0;
            end else begin
                tx_bit <= tx_bit + 4'd1;
                txd    <= tx_sh[0];
                tx_sh  <= {1'b1, tx_sh[8:1]};
            end
        end
    end

    // ------------------------------------------------------------------
    // SPI byte engine, mode 0, MSB first
    // ------------------------------------------------------------------
    logic          sp_start;
    logic [7:0]    sp_out;
    logic          sp_busy;
    logic          sp_done;
    logic [SW-1:0] sp_cnt;
    logic [2:0]    sp_bit;
    logic [7:0]    sp_sh;
    logic [1:0]    miso_q;
    logic          miso_hold;   // MISO as it was when SCK rose
    assign mosi = sp_sh[7];
    always_ff @(posedge clk) begin
        miso_q  <= {miso_q[0], miso};
        sp_done <= 1'b0;
        if (rst) begin
            sck     <= 1'b0;
            sp_busy <= 1'b0;
            sp_cnt  <= '0;
            sp_bit  <= 3'd0;
            sp_sh   <= 8'd0;
        end else if (!sp_busy) begin
            if (sp_start) begin
                sp_busy <= 1'b1;
                sp_sh   <= sp_out;
                sp_bit  <= 3'd0;
                sp_cnt  <= SW'(SPI_HALF - 1);
            end
        end else if (sp_cnt != '0) begin
            sp_cnt <= sp_cnt - 1'b1;
        end else begin
            sp_cnt <= SW'(SPI_HALF - 1);
            sck    <= !sck;
            if (sck) begin
                sp_bit <= sp_bit + 3'd1;
                sp_sh  <= {sp_sh[6:0], miso_hold};
                if (sp_bit == 3'd7) begin
                    sp_busy <= 1'b0;
                    sp_done <= 1'b1;
                end
            end
        end
    end
    always_ff @(posedge clk) begin
        if (rst) miso_hold <= 1'b0;
        else if (sp_busy && !sck && (sp_cnt == '0)) miso_hold <= miso_q[0];
    end

    // ------------------------------------------------------------------
    // Command sequencer
    // ------------------------------------------------------------------
    state_t                  state;
    logic                    started;    // the byte of this state is on its way
    logic [7:0]              cmd;
    logic [7:0]              left;       // bytes left - 1
    logic [TIMEOUT_LOG2-1:0] idle_cnt;
    wire                     is_write = cmd[7];
    wire                     is_board = (cmd[6:0] == 7'h7F);
    wire                     waiting  = (state == S_COUNT) || ((state == S_DATA) && is_write);

    always_ff @(posedge clk) begin
        sp_start <= 1'b0;
        tx_start <= 1'b0;
        idle_cnt <= (waiting && !rx_valid) ? idle_cnt + 1'b1 : '0;
        if (rst) begin
            state    <= S_CMD;
            started  <= 1'b0;
            cmd      <= 8'd0;
            left     <= 8'd0;
            cs_n     <= 1'b1;
            sp_out   <= 8'd0;
            tx_byte  <= 8'd0;
            idle_cnt <= '0;
            loopback <= 1'b0;
        end else if (waiting && (&idle_cnt)) begin
            state   <= S_GAP;
            cs_n    <= 1'b1;
            started <= 1'b0;
        end else begin
            case (state)
                S_CMD: if (rx_valid) begin
                    cmd   <= rx_sh;
                    state <= S_COUNT;
                end
                S_COUNT: if (rx_valid) begin
                    left <= rx_sh - 8'd1;
                    cs_n <= is_board;
                    state <= state_t'(is_board ? S_DATA : S_ADDR);
                end
                S_ADDR: begin
                    started <= 1'b1;
                    if (!started) begin
                        sp_out   <= cmd;
                        sp_start <= 1'b1;
                    end else if (sp_done) begin
                        started <= 1'b0;
                        state   <= state_t'(is_write ? S_DATA : S_DUMMY);
                    end
                end
                S_DUMMY: begin
                    started <= 1'b1;
                    if (!started) begin
                        sp_out   <= 8'd0;
                        sp_start <= 1'b1;
                    end else if (sp_done) begin
                        started <= 1'b0;
                        state   <= S_DATA;
                    end
                end
                S_DATA: if (is_board) begin
                    if (!is_write) begin
                        tx_byte <= {7'd0, loopback};
                        state   <= S_REPLY;
                    end else if (rx_valid) begin
                        loopback <= rx_sh[0];
                        tx_byte  <= 8'h06;
                        left     <= left - 8'd1;
                        if (left == 8'd0) state <= S_REPLY;
                    end
                end else if (!is_write || rx_valid) begin
                    sp_out   <= is_write ? rx_sh : 8'd0;
                    sp_start <= 1'b1;
                    state    <= S_XFER;
                end
                S_XFER: if (sp_done) begin
                    if (is_write) begin
                        tx_byte <= 8'h06;
                        left    <= left - 8'd1;
                        state   <= state_t'((left == 8'd0) ? S_REPLY : S_DATA);
                    end else begin
                        tx_byte <= sp_sh;
                        state   <= S_REPLY;
                    end
                end
                S_REPLY: begin
                    started <= 1'b1;
                    if (!started) begin
                        tx_start <= 1'b1;
                    end else if (!tx_busy && !tx_start) begin
                        started <= 1'b0;
                        left    <= left - 8'd1;
                        state   <= state_t'((is_write || (left == 8'd0)) ? S_GAP : S_DATA);
                    end
                end
                default: begin    // S_GAP
                    cs_n    <= 1'b1;
                    started <= 1'b1;
                    if (started && cs_n) begin
                        started <= 1'b0;
                        state   <= S_CMD;
                    end
                end
            endcase
        end
    end

endmodule
