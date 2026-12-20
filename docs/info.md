<!--- Datasheet source. docs/ISA.md is the full specification. -->

## How it works

Metronome is a reprogrammable protocol engine. It has four identical 16-bit lanes. Each lane has its own 512 x 16 memory
(two IHP SRAM macros), bit shifters, a CRC unit, a fractional tick timer and two 8-entry FIFOs. A crossbar connects any lane
to any protocol pin, and a lane can feed another lane directly. What a pin does is decided by the program in the lane.

Every instruction takes one cycle, taken branches included (loads, stores and explicit waits are the exceptions). An
instruction prefixed with `@` executes on a tick of the lane's timer. If the program gets there too late, the
hardware sets a sticky `LATE` flag that the host can read. `LATE == 0` means every `@` was on the grid only under
conditions: an integer tick period, a `SYNC` before the first `@`, `MODE.TRACK` off, no write to `PERIOD`/`FRAC`/`MODE`
after the `SYNC`, no `WAIT.T` timeout, the host never pauses the lane (`RUN = 0`) after the `SYNC`, and no FIFO stall (a non-empty
TX FIFO that the firmware pulls from does not run dry, the RX FIFO is not full) (see `docs/VERIFICATION.md`, section 4, assumptions 4 to 6,
and section 4a). The assembler checks
the same deadlines before the program runs.

Programs for UART, SPI, QSPI, I2C, low-speed USB, 10BASE-T, CAN, JTAG, SWD, PS/2, 1-Wire and WS2812 are in `fw/`.

## How to test

The host port is SPI mode 0, MSB first, SCK at most clk/8 (7.5 MHz at 60 MHz): `ui[0]` SCK, `ui[1]` MOSI, `ui[2]` CS_n,
`uo[0]` MISO, `uo[1]` IRQ.

0. Reset: the chip has no power-up state. Pulse `rst_n` low first (a button or software on the demo board). Reset puts every
   register and lane into a known state, and the lanes are stopped. Program memory is not cleared by reset and its contents
   after power-up are undefined. When the project is deselected it is powered down and loses its state, so load the
   programs again every time it is selected.
1. Read register 0x00: send the command byte, one dummy byte, then read `0x4D`.
2. Assemble a program: `python3 -m metronome.asm fw/uart_tx.asm --timing -o uart_tx.hex` (from `sw/`, or with `PYTHONPATH=sw`).
3. Write it through `MEMLANE`, `MEMADRL`/`MEMADRH` and `MEMDATA`, route a lane output to a pin with `UOCFG` or `UIOCFG`, and
   start the lane with `RUN`.
4. Push bytes to the lane's FIFO (`DATA` n) and watch the pin. `FAULT` bit n must stay 0: the lane met every deadline.

The register map is in `docs/ISA.md` section 7. `test/harness.py` shows the same steps in Python.

## External hardware

None for a first test: a lane can drive a pin that another lane reads. Real buses need their usual parts: pull-up
resistors for I2C, 1-Wire and PS/2, a transceiver for CAN, and series resistors or magnetics for USB and 10BASE-T.
The Tiny Tapeout demo board's digital I/O is 3.3 V according to the competition brief's FAQ
(https://blog.janestreet.com/protocol-emulator-asic-competition/); we found no statement of the I/O voltage in
Tiny Tapeout's own IHP documentation, so check the board documentation and each device's levels first.
