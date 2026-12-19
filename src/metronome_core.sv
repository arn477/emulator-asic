// SPDX-License-Identifier: Apache-2.0
`default_nettype none

/*
 * Four lanes with their memories and FIFOs, the lane-to-lane links, the pin
 * crossbar and the host register file. Address map and pin rules: docs/ISA.md
 * sections 4, 6 and 7.
 */
module metronome_core (
    input  wire        clk,
    input  wire        rst,

    // host SPI
    input  wire        sck,
    input  wire        mosi,
    input  wire        cs_n,
    output logic       miso,
    output logic       irq_pin,

    // protocol pins
    input  wire  [4:0] ui,        // ui_in[7:3]
    input  wire  [7:0] uio_in,
    output logic [5:0] uo,        // uo_out[7:2]
    output logic [7:0] uio_out,
    output logic [7:0] uio_oe
);

    // ------------------------------------------------------------------
    // Host registers
    // ------------------------------------------------------------------
    localparam logic [6:0] A_ID      = 7'h00;
    localparam logic [6:0] A_VERSION = 7'h01;
    localparam logic [6:0] A_RUN     = 7'h02;
    localparam logic [6:0] A_LRST    = 7'h03;
    localparam logic [6:0] A_FAULT   = 7'h04;
    localparam logic [6:0] A_IRQ     = 7'h05;
    localparam logic [6:0] A_EVT     = 7'h06;
    localparam logic [6:0] A_IRQEN   = 7'h07;
    localparam logic [6:0] A_MEMLANE = 7'h08;
    localparam logic [6:0] A_MEMADRL = 7'h09;
    localparam logic [6:0] A_MEMADRH = 7'h0A;
    localparam logic [6:0] A_MEMDATA = 7'h0B;
    localparam logic [6:0] A_SRC01   = 7'h0C;
    localparam logic [6:0] A_SRC23   = 7'h0D;
    localparam logic [6:0] A_STATE   = 7'h0E;

    logic [6:0] h_addr;
    logic       h_wr;
    logic [7:0] h_wdata;
    logic       h_load;
    logic       h_commit;
    logic [7:0] h_rdata;
    logic       h_fifo;       // 0x10-0x1F
    logic       h_uio_cfg;    // 0x20-0x27
    logic       h_uo_cfg;     // 0x2A-0x2F
    logic       h_insel;      // 0x30-0x37
    logic [1:0] h_lane;

    assign h_fifo    = (h_addr[6:4] == 3'd1);
    assign h_uio_cfg = (h_addr[6:3] == 4'b0100);
    assign h_uo_cfg  = (h_addr[6:3] == 4'b0101) && (h_addr[2:1] != 2'd0);
    assign h_insel   = (h_addr[6:3] == 4'b0110);
    assign h_lane    = h_addr[3:2];

    host_spi u_spi (
        .clk       (clk                           ),
        .rst       (rst                           ),
        .sck       (sck                           ),
        .mosi      (mosi                          ),
        .cs_n      (cs_n                          ),
        .miso      (miso                          ),
        .addr      (h_addr                        ),
        .wr        (h_wr                          ),
        .wdata     (h_wdata                       ),
        .rd_load   (h_load                        ),
        .rd_commit (h_commit                      ),
        .rdata     (h_rdata                       ),
        .no_inc    (h_fifo || (h_addr == A_MEMDATA))
    );

    logic [3:0]       run;
    logic [7:0]       irq_en;
    logic [1:0]       mem_lane;
    logic [8:0]       mem_ptr;
    logic             mem_hi;
    logic [7:0]       mem_lo;
    logic [3:0][2:0]  src;
    logic [7:0][7:0]  uio_cfg;
    logic [5:0][7:0]  uo_cfg;
    logic [7:0][7:0]  insel;      // {in3,in2} and {in1,in0} per lane
    logic [3:0]       ovf;
    logic             h_load_valid;   // the RX head loaded into the SPI shifter was real

    // ------------------------------------------------------------------
    // Lane interconnect
    // ------------------------------------------------------------------
    logic [3:0]       lrst;
    logic [3:0]       late;
    logic [3:0]       irq;
    logic [3:0]       evt;
    logic [3:0]       halted;
    logic [3:0]       idle;
    logic [3:0][8:0]  pc;
    logic [3:0][3:0]  evt_out;
    logic [3:0][3:0]  evt_lane;     // evt_out of lanes that are not being reset
    logic [3:0][4:0]  l_out;
    logic [3:0][4:0]  l_oe;
    logic [3:0]       m_we;
    logic [3:0][8:0]  m_addr;
    logic [3:0][15:0] m_wdata;
    logic [3:0][15:0] m_rdata;

    logic [3:0]       tx_pop;
    logic [3:0]       tx_full;
    logic [3:0]       tx_empty;
    logic [3:0][8:0]  tx_head;
    logic [3:0][3:0]  tx_level;
    logic [3:0]       rx_empty;
    logic [3:0]       rx_full;
    logic [3:0][8:0]  rx_head;
    logic [3:0][3:0]  rx_level;

    logic [3:0]       l_push;
    logic [3:0][8:0]  l_wdata;
    logic [3:0]       l_full;
    logic [3:0]       linked;

    logic [3:0]       h_push;
    logic [3:0]       h_pop;
    logic             h_strobe_fifo;
    assign h_strobe_fifo = h_wr && h_fifo && !h_addr[1];
    assign lrst          = (h_wr && (h_addr == A_LRST)) ? h_wdata[3:0] : 4'd0;

    // ------------------------------------------------------------------
    // Input synchroniser. Sources: uio[7:0], ui[7:3], 0, 1, 0
    // ------------------------------------------------------------------
    logic [12:0] pin_q1;
    logic [12:0] pin_q2;
    logic [15:0] in_src;
    always_ff @(posedge clk) begin
        if (rst) begin
            pin_q1 <= '0;
            pin_q2 <= '0;
        end else begin
            pin_q1 <= {ui, uio_in};
            pin_q2 <= pin_q1;
        end
    end
    assign in_src = {3'b010, pin_q2};

    // ------------------------------------------------------------------
    // Lanes
    // ------------------------------------------------------------------
    genvar n;
    generate
        for (n = 0; n < 4; n = n + 1) begin : lanes
            localparam logic [1:0] ID = 2'(n);

            logic        rst_l;
            logic        c_we;
            logic [8:0]  c_addr;
            logic [15:0] c_wdata;
            logic        host_we;
            logic        tx_push;
            logic [8:0]  tx_wdata;
            logic        evt_set;
            logic [3:0]  in;

            assign rst_l   = rst || lrst[n];
            assign in      = {in_src[insel[2*n+1][7:4]], in_src[insel[2*n+1][3:0]],
                              in_src[insel[2*n][7:4]],   in_src[insel[2*n][3:0]]};
            // A lane that is being reset has no effect outside itself: no event, push or store.
            assign evt_lane[n] = evt_out[n] & {4{!lrst[n]}};
            assign evt_set = evt_lane[0][n] || evt_lane[1][n] || evt_lane[2][n] || evt_lane[3][n]
                             || (h_wr && (h_addr == A_EVT) && h_wdata[n]);
            assign host_we = h_wr && (h_addr == A_MEMDATA) && mem_hi && (mem_lane == ID) && idle[n];

            lane u_lane (
                .clk       (clk                                      ),
                .chip_rst  (rst                                      ),
                .rst       (rst_l                                    ),
                .run       (run[n]                                   ),
                .lane_id   (ID                                       ),
                .mem_we    (c_we                                     ),
                .mem_addr  (c_addr                                   ),
                .mem_wdata (c_wdata                                  ),
                .mem_rdata (m_rdata[n]                               ),
                .tx_empty  (tx_empty[n]                              ),
                .tx_head   (tx_head[n]                               ),
                .tx_pop    (tx_pop[n]                                ),
                .rx_full   (l_full[n]                                ),
                .rx_push   (l_push[n]                                ),
                .rx_wdata  (l_wdata[n]                               ),
                .evt_set   (evt_set                                  ),
                .evt_out   (evt_out[n]                               ),
                .late_clr  (h_wr && (h_addr == A_FAULT) && h_wdata[n]),
                .irq_clr   (h_wr && (h_addr == A_IRQ) && h_wdata[n]  ),
                .late      (late[n]                                  ),
                .irq       (irq[n]                                   ),
                .evt       (evt[n]                                   ),
                .halted    (halted[n]                                ),
                .idle      (idle[n]                                  ),
                .pc        (pc[n]                                    ),
                .in        (in                                       ),
                .out       (l_out[n]                                 ),
                .oe        (l_oe[n]                                  )
            );

            assign m_we[n]    = idle[n] ? host_we : (c_we && !lrst[n]);
            assign m_addr[n]  = idle[n] ? mem_ptr : c_addr;
            assign m_wdata[n] = idle[n] ? {h_wdata, mem_lo} : c_wdata;

            // A TX FIFO is fed by the host or by the push port of one lane.
            assign h_push[n] = h_strobe_fifo && (h_lane == ID) && !src[n][2];
            assign tx_push   = src[n][2] ? (l_push[src[n][1:0]] && !lrst[src[n][1:0]]) : h_push[n];
            assign tx_wdata  = src[n][2] ? l_wdata[src[n][1:0]] : {h_addr[0], h_wdata};

            sync_fifo #(
                .WIDTH      (9),
                .DEPTH_LOG2 (3)
            ) u_tx (
                .clk   (clk        ),
                .rst   (rst_l      ),
                .push  (tx_push    ),
                .wdata (tx_wdata   ),
                .pop   (tx_pop[n]  ),
                .rdata (tx_head[n] ),
                .level (tx_level[n]),
                .full  (tx_full[n] ),
                .empty (tx_empty[n])
            );

            // Lanes that use this lane as their source replace its RX FIFO.
            logic [3:0] dest;
            assign dest      = {src[3] == {1'b1, ID}, src[2] == {1'b1, ID},
                                src[1] == {1'b1, ID}, src[0] == {1'b1, ID}};
            assign linked[n] = (dest != 4'd0);
            assign l_full[n] = linked[n] ? ((dest & tx_full) != 4'd0) : rx_full[n];
            assign h_pop[n]  = h_commit && h_fifo && (h_addr[1:0] == 2'd0) && (h_lane == ID)
                               && h_load_valid;

            sync_fifo #(
                .WIDTH      (9),
                .DEPTH_LOG2 (3)
            ) u_rx (
                .clk   (clk                    ),
                .rst   (rst_l                  ),
                .push  (l_push[n] && !linked[n]),
                .wdata (l_wdata[n]             ),
                .pop   (h_pop[n]               ),
                .rdata (rx_head[n]             ),
                .level (rx_level[n]            ),
                .full  (rx_full[n]             ),
                .empty (rx_empty[n]            )
            );
        end
    endgenerate

    // Written out instead of generated: the floorplan in config.json refers to these
    // instances by name, and names without brackets survive every tool.
    lane_mem u_mem0 (
        .clk   (clk       ),
        .en    (!rst      ),
        .we    (m_we[0]   ),
        .addr  (m_addr[0] ),
        .wdata (m_wdata[0]),
        .rdata (m_rdata[0])
    );

    lane_mem u_mem1 (
        .clk   (clk       ),
        .en    (!rst      ),
        .we    (m_we[1]   ),
        .addr  (m_addr[1] ),
        .wdata (m_wdata[1]),
        .rdata (m_rdata[1])
    );

    lane_mem u_mem2 (
        .clk   (clk       ),
        .en    (!rst      ),
        .we    (m_we[2]   ),
        .addr  (m_addr[2] ),
        .wdata (m_wdata[2]),
        .rdata (m_rdata[2])
    );

    lane_mem u_mem3 (
        .clk   (clk       ),
        .en    (!rst      ),
        .we    (m_we[3]   ),
        .addr  (m_addr[3] ),
        .wdata (m_wdata[3]),
        .rdata (m_rdata[3])
    );

    // ------------------------------------------------------------------
    // Register writes
    // ------------------------------------------------------------------
    logic mem_step;
    assign mem_step = (h_wr || h_commit) && (h_addr == A_MEMDATA);

    always_ff @(posedge clk) begin
        if (rst) begin
            run          <= 4'd0;
            irq_en       <= 8'd0;
            mem_lane     <= 2'd0;
            mem_ptr      <= 9'd0;
            mem_hi       <= 1'b0;
            mem_lo       <= 8'd0;
            src          <= '0;
            uio_cfg      <= '0;
            uo_cfg       <= '0;
            insel        <= '0;
            h_load_valid <= 1'b0;
        end else begin
            if (h_load) h_load_valid <= !rx_empty[h_lane];
            if (h_wr) begin
                case (h_addr)
                    A_RUN:     run           <= h_wdata[3:0];
                    A_IRQEN:   irq_en        <= h_wdata;
                    A_MEMLANE: mem_lane      <= h_wdata[1:0];
                    A_MEMADRL: mem_ptr[7:0]  <= h_wdata;
                    A_MEMADRH: mem_ptr[8]    <= h_wdata[0];
                    A_SRC01:   {src[1], src[0]} <= {h_wdata[6:4], h_wdata[2:0]};
                    A_SRC23:   {src[3], src[2]} <= {h_wdata[6:4], h_wdata[2:0]};
                    default: ;
                endcase
                if (h_uio_cfg) uio_cfg[h_addr[2:0]]       <= h_wdata;
                if (h_uo_cfg)  uo_cfg[h_addr[2:0] - 3'd2] <= h_wdata;
                if (h_insel)   insel[h_addr[2:0]]         <= h_wdata;
            end
            if (h_wr && ((h_addr == A_MEMADRL) || (h_addr == A_MEMADRH))) begin
                mem_hi <= 1'b0;
            end else if (mem_step) begin
                mem_hi <= !mem_hi;
                if (mem_hi) mem_ptr <= mem_ptr + 9'd1;
                else        mem_lo  <= h_wdata;
            end
        end
    end

    always_ff @(posedge clk) begin
        if (rst) ovf <= 4'd0;
        else     ovf <= (h_push & tx_full)
                        | (ovf & ~((h_wr && (h_addr == A_FAULT)) ? h_wdata[7:4] : 4'd0));
    end

    // ------------------------------------------------------------------
    // Register reads
    // ------------------------------------------------------------------
    logic [7:0]  rd_fifo;
    logic [8:0]  sel_head;
    logic [8:0]  sel_pc;
    logic [15:0] sel_mem;
    assign sel_head = rx_empty[h_lane] ? 9'd0 : rx_head[h_lane];
    assign sel_pc   = pc[h_lane];
    assign sel_mem  = m_rdata[mem_lane];
    always_comb begin
        case (h_addr[1:0])
            2'd0:    rd_fifo = sel_head[7:0];
            2'd1:    rd_fifo = {7'd0, sel_head[8]};
            2'd2:    rd_fifo = {rx_level[h_lane], tx_level[h_lane]};
            default: rd_fifo = sel_pc[7:0];
        endcase
    end

    always_comb begin
        case (h_addr)
            A_ID:      h_rdata = 8'h4D;
            A_VERSION: h_rdata = 8'h01;
            A_RUN:     h_rdata = {4'd0, run};
            A_FAULT:   h_rdata = {ovf, late};
            A_IRQ:     h_rdata = {4'd0, irq};
            A_EVT:     h_rdata = {4'd0, evt};
            A_IRQEN:   h_rdata = irq_en;
            A_MEMLANE: h_rdata = {6'd0, mem_lane};
            A_MEMADRL: h_rdata = mem_ptr[7:0];
            A_MEMADRH: h_rdata = {7'd0, mem_ptr[8]};
            A_MEMDATA: h_rdata = mem_hi ? sel_mem[15:8] : sel_mem[7:0];
            A_SRC01:   h_rdata = {1'b0, src[1], 1'b0, src[0]};
            A_SRC23:   h_rdata = {1'b0, src[3], 1'b0, src[2]};
            A_STATE:   h_rdata = {idle, halted};
            default: begin
                h_rdata = 8'd0;
                if (h_fifo)    h_rdata = rd_fifo;
                if (h_uio_cfg) h_rdata = uio_cfg[h_addr[2:0]];
                if (h_uo_cfg)  h_rdata = uo_cfg[h_addr[2:0] - 3'd2];
                if (h_insel)   h_rdata = insel[h_addr[2:0]];
            end
        endcase
    end

    // ------------------------------------------------------------------
    // Output crossbar, registered. Slots 5-7 are constant 0 with oe on.
    // ------------------------------------------------------------------
    logic [31:0] slot_v;
    logic [31:0] slot_oe;
    assign slot_v  = {3'b000, l_out[3], 3'b000, l_out[2], 3'b000, l_out[1], 3'b000, l_out[0]};
    assign slot_oe = {3'b111, l_oe[3],  3'b111, l_oe[2],  3'b111, l_oe[1],  3'b111, l_oe[0]};

    logic [5:0] uo_d;
    logic [7:0] uio_out_d;
    logic [7:0] uio_oe_d;
    generate
        for (n = 0; n < 6; n = n + 1) begin : uo_mux
            logic [7:0] cfg;
            assign cfg     = uo_cfg[n];
            assign uo_d[n] = cfg[7] && (slot_v[cfg[4:0]] ^ cfg[5]);
        end
        for (n = 0; n < 8; n = n + 1) begin : uio_mux
            logic [7:0] cfg;
            logic       v;
            assign cfg          = uio_cfg[n];
            assign v            = slot_v[cfg[4:0]] ^ cfg[5];
            assign uio_out_d[n] = v && !cfg[6];
            assign uio_oe_d[n]  = cfg[7] && slot_oe[cfg[4:0]] && !(cfg[6] && v);
        end
    endgenerate

    always_ff @(posedge clk) begin
        if (rst) begin
            uo      <= '0;
            uio_out <= '0;
            uio_oe  <= '0;
            irq_pin <= 1'b0;
        end else begin
            uo      <= uo_d;
            uio_out <= uio_out_d;
            uio_oe  <= uio_oe_d;
            irq_pin <= ((irq & irq_en[3:0]) | (~rx_empty & irq_en[7:4])) != 4'd0;
        end
    end

endmodule
