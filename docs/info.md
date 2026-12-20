<!--- Datasheet source. docs/ISA.md is the full specification. -->

## How it works

Metronome is a reprogrammable protocol engine. It has four identical 16-bit lanes. Each lane has its own 512 x 16 memory
(two IHP SRAM macros), bit shifters, a CRC unit, a fractional tick timer and two 8-entry FIFOs. A crossbar connects any lane
to any protocol pin, and a lane can feed another lane directly. What a pin does is decided by the program in the lane.

Every instruction takes one cycle, taken branches included (loads, stores and explicit waits are the exceptions). An
instruction prefixed with `@` executes exactly on a tick of the lane's timer. If the program gets there too late, the
hardware sets a sticky `LATE` flag that the host can read. The assembler checks the same deadlines before the program runs.

Programs for UART, SPI, QSPI, I2C, low-speed USB, 10BASE-T, CAN, JTAG, SWD, PS/2, 1-Wire and WS2812 are in `fw/`.

## How to test

The host port is SPI mode 0, MSB first, SCK at most clk/8 (7.5 MHz at 60 MHz): `ui[0]` SCK, `ui[1]` MOSI, `ui[2]` CS_n,
`uo[0]` MISO, `uo[1]` IRQ.

1. Read register 0x00: send the command byte, one dummy byte, then read `0x4D`.
2. Assemble a program: `python3 -m metronome.asm fw/uart_tx.asm --timing -o uart_tx.hex` (from `sw/`, or with `PYTHONPATH=sw`).
3. Write it through `MEMLANE`, `MEMADRL`/`MEMADRH` and `MEMDATA`, route a lane output to a pin with `UOCFG` or `UIOCFG`, and
   start the lane with `RUN`.
4. Push bytes to the lane's FIFO (`DATA` n) and watch the pin. `FAULT` bit n must stay 0: the lane met every deadline.

The register map is in `docs/ISA.md` section 7. `test/harness.py` shows the same steps in Python.

## External hardware

None for a first test: a lane can drive a pin that another lane reads. Real buses need their usual parts: pull-up
resistors for I2C, 1-Wire and PS/2, a transceiver for CAN, and series resistors or magnetics for USB and 10BASE-T.
The pins are 3.3 V. Check each device's levels first.
