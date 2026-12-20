# Metronome: a protocol emulator with deadlines in the instruction set

Metronome (`tt_um_metronome`) is a reprogrammable protocol engine for the Tiny Tapeout IHP SG13CMOS5L shuttle
(8x4 tiles, 60 MHz clock, `info.yaml`). It has four identical 16-bit lanes. Each lane is a small CPU with its own
512 x 16 memory, bit shifters, a CRC unit, a run-length counter, a fractional tick timer and two 8-entry FIFOs.
A crossbar connects any lane to any of the 19 protocol pins (5 inputs, 6 outputs, 8 bidirectional). A host loads
programs and moves data over SPI. What a pin does is decided by the firmware in the lane, not by the hardware.

Status: RTL, assembler, golden model, firmware, simulation tests and formal proofs exist. Place and route passes in the
Tiny Tapeout flow (GDS, precheck including DRC, and the gate-level test on the post-layout netlist), with timing met at
60 MHz in all three corners (see [Limits](#limits) and [docs/DESIGN.md](docs/DESIGN.md#8-implementation-numbers)). The layout can
be viewed in 3D at <https://arn477.github.io/emulator-asic/>. No silicon exists and nothing has been tested against a real
device (see [docs/VERIFICATION.md](docs/VERIFICATION.md)).

**Adding a protocol:** [docs/NEW_PROTOCOL.md](docs/NEW_PROTOCOL.md) is a reproducible walkthrough that adds DMX512 (not in `fw/`
before) from the spec: timing table, 38 words of firmware, the assembler's slack report, a deliberately too-tight build that the
checker rejects and that sets `LATE` when run anyway (and the 12 Mbaud build that it accepts, which does not), an independent model, a cocotb test and a sigrok cross-check. No RTL or
toolchain change was needed.

## What is different from a PIO-style state machine

The RP2040 PIO is the obvious comparison: small programmable engines that shift bits on pins. Metronome keeps that
idea and changes these things.

| Feature | How it works here |
|---|---|
| Deadlines in the ISA | Any instruction can carry an `@` prefix (the `S` bit). An `@` instruction issues only on a tick of the lane's timer. If the program arrives after the tick, the instruction still issues, one tick late, and the sticky `LATE` flag is set. The host reads `LATE` from `FAULT` (0x04). |
| Static timing check | The assembler walks the control-flow graph and reports, for every `@` instruction, the worst-case slack between it and the previous anchor (`sync` or another `@`). Negative slack is an error. Indirect jumps need `.targets`, stall-capable `@out`/`@in` are flagged, and every assumption is listed. A firmware that assembles without a violation or warning, runs with `LATE == 0`, and has no FIFO stalls, is on its grid, under the conditions of the `LATE == 0` guarantee (integer tick period, `SYNC` before the first `@`, `MODE.TRACK` off, no `PERIOD`/`FRAC`/`MODE` write after the `SYNC`, no `WAIT.T` timeout: see Limits below). |
| Every instruction is one cycle | Instructions execute straight from the SRAM output, and the next fetch happens in the issue cycle, so taken branches cost nothing. Exceptions: `LD`/`ST` take two cycles, `DLY n` takes `max(n,1)` cycles, and instructions that wait (`WAIT`, `PULL`, `POP`, `PUSH`, `PSH`, `OUT`/`IN` on an empty/full shifter or FIFO) stall until their condition holds. The first instruction after a lane starts is preceded by one `FETCH` cycle. |
| Fractional timer | Tick period is a 16-bit cycle count plus an 8-bit fraction (1/256 cycle). A UART at 115200 baud from a 60 MHz clock is `PERIOD=520, FRAC=213` and the long-term bit time is exact. |
| Clock recovery | With `MODE.TRACK` the timer is re-centred (half a period) on every edge of `in0`. This is a one-bit clock recovery loop in hardware. Used by the UART, USB, CAN and Ethernet receivers. |
| Framing in hardware | NRZI and NRZ-M coding on both `OUT` and `IN`, a bit-stuffing instruction (`stuff`, sends the inverse of the last bit) and a drop-bit form of `IN` for destuffing, a run-length counter that counts ones or equal bits, and a CRC unit (up to 32 bits, programmable reflected polynomial) that steps on every `OUT`/`IN` with the `crc` option. |
| Pin-level options | `OUT`/`IN` take a `side` option that drives a clock slot (`CK`) in the same cycle. `pair` drives a differential pair. Output slots are push-pull or open drain, per pin. |
| Lane-to-lane links | The `SRC` register feeds a lane's TX FIFO from another lane's output instead of the host. A fast lane can decode bits and a second lane can buffer the frame (10BASE-T receive uses this). |
| Events | A lane can raise events on any lane (`CTL evt0..evt3`) and wait on them. The host can too. |

## Block diagram

```mermaid
flowchart LR
  host[Host MCU] -- "SPI: ui_in[2:0], uo_out[1:0]" --> spi[host_spi]
  spi --> regs[Host registers\nRUN, SRC, INSEL, pin config,\nFAULT, IRQ, EVT, memory port, FIFO access]
  regs <--> L0
  regs <--> L1
  regs <--> L2
  regs <--> L3
  subgraph lanes [4 lanes]
    direction TB
    L0[Lane 0\nCPU, timer, shifters, CRC\nTX/RX FIFO 8x9\n512x16 memory]
    L1[Lane 1]
    L2[Lane 2]
    L3[Lane 3]
  end
  L0 <-. "SRC links, events" .-> L1
  L1 <-. " " .-> L2
  L2 <-. " " .-> L3
  pins_in["Inputs: ui_in[7:3], uio[7:0]\n2-flop synchroniser, INSEL picks 4 per lane"] --> lanes
  lanes --> xbar["Output crossbar\nUOCFG / UIOCFG: source slot, invert, open drain, enable\nregistered"]
  xbar --> pins_out["Outputs: uo_out[7:2], uio[7:0]"]
```

Each lane memory is two `RM_IHPSG13_1P_256x16_c2_bm_bist` SRAM macros (eight in total, floorplan in
[docs/FLOORPLAN.md](docs/FLOORPLAN.md)).

## Quick start

All commands run from the repository root in a bash shell.

**What a fresh clone needs.** The easiest way is the dev container in `.devcontainer/` (VS Code "Reopen in Container", or
any devcontainer client). It has the OSS CAD Suite (yosys with the slang plugin, SymbiYosys, bitwuzla), Icarus Verilog,
Verilator, the IHP SG13CMOS5L cell views and the Python dependencies, and its post-create step links the cell views into
`tools/ihp/`. CI sets up the same tools on `ubuntu-24.04`, at the same versions: every pin (OSS CAD Suite release and
sha256, Icarus Verilog 13.0, uv, the IHP-Open-PDK commit, the tt-support-tools commit, LibreLane) lives in
[`.devcontainer/versions.env`](.devcontainer/versions.env), which the Dockerfile, the composite actions in
`.github/actions/`, `gds.yaml` and `scripts/harden_local.sh` all read, and `scripts/check_versions.py` (tested by `scripts/test_check_versions.py`; the `versions`
workflow) fails when anything hardcodes a value that differs from it or when it disagrees with the
`TinyTapeout/tt-gds-action` pin. To change a version, edit that file only. To set up by hand instead:

- Python 3.11 or newer and [uv](https://docs.astral.sh/uv/): `uv sync --frozen --group test` creates `.venv` from `uv.lock`
  (cocotb, pytest) and installs `metronome` (`sw/metronome`) in it. Without uv, `pip install -r test/requirements.txt`
  works too (that file is generated from `uv.lock`; regenerate with `bash scripts/check_requirements.sh --write`). The
  assembler and golden model use only the standard library.
- Icarus Verilog 13.0 (`iverilog`) on `PATH`, for the cocotb tests and the lockstep check: the version Tiny Tapeout's
  gate-level test uses. Debian/Ubuntu's `iverilog` package is 12; the container builds tag `v13_0` from source, and CI
  installs Tiny Tapeout's `.deb` of the same commit. Put it ahead of the OSS CAD Suite on `PATH` (the suite has its own
  iverilog 14-devel, and its `vvp` wrapper forces a `libgpi` that breaks pip's cocotb on arm64).
- Python: 3.12 for the container and our workflows. The Tiny Tapeout actions (gds, precheck, gl_test), the `test` workflow
  and the tt-support-tools venv of `scripts/harden_local.sh` use 3.11 (`TT_PYTHON_VERSION`); the packages are the same
  either way (`uv.lock`).
- For `scripts/formal.sh`, `formal/teeth.py`, `scripts/synth.sh`: the OSS CAD Suite. `scripts/env.sh` expects it in
  `tools/suite/oss-cad-suite` if that directory exists (`tools/` is not tracked), else on `PATH`.
- For `scripts/synth.sh` and gate-level runs: the IHP SG13CMOS5L liberty files and Verilog cell models in `tools/ihp/`
  (`sg13cmos5l_stdcell_<corner>.lib`, `sg13cmos5l_stdcell.v`, `sg13cmos5l_udp.v`).
- `. scripts/env.sh` defines `py`, which runs Python through `uv run --frozen` when uv is installed, else `python3` (set `PY`
  to choose the interpreter, `PY_NO_UV=1` to skip uv). The commands below use `py`.

The project was first developed on Windows (Git Bash); `scripts/env.sh` still has a branch for that, with the tools unpacked
under `tools/`. The Linux path (devcontainer and CI) is the one that is exercised on every push.

**Assemble a firmware file and check its timing:**

```
. scripts/env.sh
py -m metronome.asm fw/uart_tx.asm --timing -o uart_tx.hex
```

`-D NAME=VAL` overrides a `.equ`, for example `-D BAUD=9600`. `--list` prints a listing. Warnings, assumptions and a
one-line summary are always printed. Exit code 1 on a timing violation (or any warning with `--strict`), 2 on an assembly
error; `--force` writes the output despite a timing error. See [docs/ASM.md](docs/ASM.md).

**Unit tests of the assembler and the golden model** (Python only, a few seconds):

```
py -m pytest -q sw/tests              # or: cd sw && python3 -m unittest discover -s tests
```

**Simulate the chip** (Icarus + cocotb, 60 MHz clock, tests talk to the chip only through its pins):

```
py test/run.py test_host                  # host SPI interface and pin routing
py test/run.py test_uart -k tx_115200     # one test case
py test/run.py                            # every test_*.py module, in parallel
```

The run ends with `TESTBENCH_RESULT: PASS|FAIL`.

**Random lockstep of the RTL against the golden model, mutation test, formal proofs:**

```
py scripts/lockstep.py --seeds 16 --cycles 8000
py scripts/mutate.py
scripts/formal.sh                         # or: scripts/formal.sh lane_late
py formal/teeth.py
scripts/synth.sh                          # area and pre-layout critical path on the IHP cells
```

Results of these runs are in [docs/VERIFICATION.md](docs/VERIFICATION.md).

## Worked example: a UART transmitter in 18 words

This is `fw/uart_tx.asm` (the comment header is shortened). One `@` per bit edge, the timer ticks once per bit.

```
.equ BAUD 115200
.equ CLK  60000000
.equ Q    ((CLK * 256 + BAUD / 2) / BAUD)     ; bit time in 1/256 cycle
.equ PER  (Q >> 8)
.equ FRC  (Q & 255)
.period PER                                   ; tell the timing checker the tick period

        li   r0, PER
        mts  period, r0
        li   r0, FRC
        mts  frac, r0
        setp d0=1                   ; line idles high
        sete d0=1

idle:   pull                        ; wait for a byte (osr = byte, ocnt = 8)
        sync 1                      ; line was idle: start a fresh tick grid, first tick next cycle
start:  @setp d0=0                  ; start bit
data:   @out d0                     ; 8 data bits, one per tick
        br   !oe, data              ; oe: no bits left in osr
        @setp d0=1                  ; stop bit
        br   !txne, rest            ; next byte already queued?
        pull                        ;   yes: start bit on the very next tick
        jmp  start
rest:   @nop                        ; hold the stop bit for a full bit time, then go idle
        jmp  idle
```

What the assembler says about it (`py -m metronome.asm fw/uart_tx.asm --timing`): the first `@` (the start bit
after `sync 1`) has slack 0, the other three have slack 518, and the only assumptions are that the two `pull`
instructions do not stall. With the default defines `PER` is 520 and `FRC` is 213. Between two data bits the lane
executes `@out` and `br` and nothing else, so the loop is fine down to a period of a few cycles, as stated in the file's
header. The taken `br !oe, data` costs no extra cycle, which is why the bit time is exactly one tick.

The host side (from the tests; see `test/test_uart.py` and `test/harness.py`): load the file into a lane with
`Chip.load_asm`, route `d0` to a pin with `route_out`, start the lane with `run`, then `send` bytes to the lane's TX FIFO.

## Protocols

Firmware is in `fw/`, written for this ISA. "Test" is the cocotb module that runs it against an independent model of
the device at the other end of the wire (`test/models/`). "Words" is the highest program address + 1 as assembled
with default defines (a lane has 512; `py -m metronome.asm fw/<file>.asm` prints the hex, one word per line). Rates are the ones stated in the firmware headers or test docstrings.

| Protocol | Firmware | Lanes | Words | Test | Stated rates |
|---|---|---|---|---|---|
| UART TX | `uart_tx.asm` | 1 | 18 | `test_uart.py` | 9600 baud to 15 Mbaud |
| UART RX (with optional TRACK) | `uart_rx.asm` | 1 | 20 | `test_uart.py` | 9600 baud to 6 Mbaud (7.5 with TRACK); ±2 % clock error at 115200 to 3M |
| UART RX with auto-baud | `uart_autobaud.asm` | 1 | 48 | `test_uart.py` | measures the rate from a leading 0x55 |
| SPI controller, modes 0-3 | `spi_ctrl.asm` | 1 | 40 | `test_spi.py` | 458 Hz to 7.5 MHz SCK in all modes; CS_n falls `CS_SETUP` (default 12) cycles before the first byte |
| SPI target | `spi_target.asm` | 1 | 31 | `test_spi.py` | SCK up to 5 MHz tested; 6 MHz fails (asserted by `test_target_6mhz_fails`); needs CS_n 10 cycles before the first sample. Controller lane to target lane: 2.5 MHz tested, 5 MHz fails (asserted by `test_lane_to_lane_5mhz_fails`; the two lanes' delays add) |
| QSPI flash read (0x6B) | `qspi_read.asm` | 1 | 50 | `test_spi.py` | up to 15 MHz SCK |
| I2C controller | `i2c_ctrl.asm` | 1 | 104 | `test_i2c.py` | 100 kHz, 400 kHz, fast-mode plus (about 900 kHz) |
| I2C target (24C02-like) | `i2c_target.asm` | 1 | 94 | `test_i2c.py` | 100 kHz, 400 kHz, 1 MHz |
| USB 1.1 low speed HID mouse | `usb_ls_device.asm` | 1 | 503 | `test_usb.py` | 1.5 Mbit/s |
| 10BASE-T transmit | `eth_tx.asm` | 1 | 124 | `test_ethernet.py` | 10 Mbit/s (6 cycles per bit), frames up to 756 bytes (a 756-byte frame is sent and a 757-byte one dropped, `test_tx_largest_default_buffer`) |
| 10BASE-T receive | `eth_rx.asm` + `eth_rx_buf.asm` | 2 (linked) | 63 + 109 | `test_ethernet.py` | 10 Mbit/s; frames received at ±7 ns edge jitter and ±100 ppm (`test_rx_jitter_margin`; larger jitter was not tried), frames up to 796 bytes (`test_rx_frames`) |
| JTAG | `jtag.asm` | 1 | 59 | `test_debug.py` | TCK up to 10 MHz (`HALF=3`) |
| SWD | `swd.asm` | 1 | 208 | `test_debug.py` | 7.5 MHz (`HALF=4`) |
| PS/2 host | `ps2_host.asm` | 1 | 111 | `test_misc.py` | |
| 1-Wire master | `onewire.asm` | 1 | 95 | `test_misc.py` | standard speed |
| WS2812 LED driver | `ws2812.asm` | 1 | 25 | `test_misc.py` | 800 kHz |
| DMX512-A controller | `dmx512.asm` | 1 | 38 | `test_dmx512.py` | 250 kbaud, break 100 us, MAB 16 us, packets of any length up to 513 bytes (the 513-byte packet is exercised only in the sigrok scenario; the cocotb tests use up to 101), padded to the 1204 us minimum; [walkthrough](docs/NEW_PROTOCOL.md) |
| CAN 2.0A node | `can.asm` | 1 | 480 | `test_can.py`, `sw/tests/test_can_fetch.py` (prefetch byte-spacing sweeps on the golden model) | 125 kbit/s to 1 Mbit/s (header); does not reject the reserved IDs 0x7F0-0x7FF (sends and accepts them; hosts must not use them) |

All 114 tests pass on the RTL (CI job `verify`, matrix entry `protocols`; locally `py test/run.py`): 10 host port tests,
94 single-protocol tests and 10 concurrency tests. The unit run (`cd sw && python3 -m unittest discover -s tests`) has 187 tests, among them the timing checker's soundness tests (random programs and deterministic wait.t shapes) and the CAN prefetch sweeps. All 23 firmware files assemble with no timing error and no
warning under `--strict`, including `can.asm`, whose `@` instructions are now anchored (`wait.t` plus `br !z`) and whose prefetch
loop is bounded (`.bound`). The next-frame prefetch is split into a header part and data parts, each inside one tick interval of the
intermission and no pop inside a tick window waits for the host, so every `@` has non-negative slack at all supported rates. The cost: with 5 or 6 data bytes the next SOF can start up to 0.5 bit after the 3-bit intermission, and with 7 or 8 bytes it waits for the host to push them (the TX FIFO holds 8 entries); CAN only fixes a minimum intermission.

Two demos use lanes together (`test_bridge.py`):

| Demo | Firmware | What it does |
|---|---|---|
| UART to SPI bridge | `bridge_uart_rx.asm` + `bridge_spi_tx.asm` | Lane 0 receives UART bytes and hands each one to lane 1, which sends it over SPI. The host does nothing per byte. At 921600 baud the SPI transfer was observed to start about 7 clock cycles after the last data bit (the test asserts only that it is under 12). |
| Trigger | `trigger_match.asm` + `trigger_pulse.asm` | Lane 0 watches a UART line for one byte value and signals lane 3, which drives a pulse an exact number of cycles later. |

Protocols running at the same time on the four lanes are tested in `test_concurrent.py`: each lane has different firmware, its own
pins and its own independent device model, the host serves all four FIFO pairs through the one SPI port, and the test ends with `FAULT == 0`
and empty FIFOs. The combinations, rates and the host bandwidth arithmetic are in [docs/VERIFICATION.md](docs/VERIFICATION.md#9-concurrent-protocols):

| Test | Lanes (rates) |
|---|---|
| nominal controllers | UART TX 115200, SPI controller 1 MHz, I2C controller 400 kHz, CAN 500 kbit/s |
| nominal targets | UART RX 115200, SPI target 2 MHz, I2C target 400 kHz, CAN 500 kbit/s |
| UART duplex | UART TX and RX 115200, SPI controller mode 3 at 2 MHz, I2C controller 100 kHz |
| four UARTs | TX 115200, TX 921600, RX 230400, RX 3 Mbaud on four different pins |
| stress controllers | UART RX 3 Mbaud, SPI controller 7.5 MHz, I2C controller 1 MHz, CAN 1 Mbit/s, host port 94 % busy |
| stress targets | UART TX 3 Mbaud, SPI target 5 MHz, I2C target 1 MHz, CAN 1 Mbit/s |
| link and external protocols | UART to SPI bridge over a lane link (921600 baud to 4 MHz, no host traffic per byte), I2C controller 400 kHz, CAN 500 kbit/s |
| two links | the UART to SPI bridge and the byte-match trigger (two more lanes) at the same time |
| reprogramming while running | one lane rewritten three times through the host memory port while UART RX, an SPI controller and CAN run |
| negative control | a lane the host does not drain loses data (and is caught); the other lanes are unaffected |

What this does not show: the four lanes never ran protocols that need more than the host port can deliver at their full wire rate for
longer than a few frames (the arithmetic is in the verification document), and every device is a model, as everywhere else.

## Repository map

Folders are grouped by who they are for. `src/` and `test/` have the layout the Tiny Tapeout flow requires.

**The product: what a user of the chip needs**

| Path | Contents |
|---|---|
| `src/` | RTL: `isa.sv` (package), `lane.sv`, `lane_mem.sv`, `sync_fifo.sv`, `host_spi.sv`, `metronome_core.sv`, `tt_um_metronome.sv`, `sram_bb.v` (SRAM macro blackbox). `info.yaml` `source_files` is the single file list. |
| `sw/metronome/` | Toolchain (the `metronome` Python package): `asm.py` assembler, `timing.py` static timing checker, `disasm.py`, `model.py` golden model, `isa.py` encodings, `regs.py` host register map, `gen_docs.py` (generates the tables in `docs/ISA.md`) |
| `fw/` | Example firmware, one `.asm` file per lane program |
| `docs/` | `ISA.md` (normative spec), `ASM.md`, `NEW_PROTOCOL.md` (how to add a protocol), `DESIGN.md`, `PIO_COMPARISON.md` (lane versus RP2040/RP2350 PIO, with the gaps), `FLOORPLAN.md`, `info.md` (TT datasheet) |

**Verification: what shows it works** (write-up in `docs/VERIFICATION.md`, numbers in `docs/COVERAGE.md`)

| Path | Contents |
|---|---|
| `sw/tests/` | Unit tests of the toolchain, plus `test_parity.py`, which checks that `isa.sv` and the RTL register decode match `isa.py` and `regs.py` |
| `test/` | cocotb tests: `test_*.py` protocol and host tests against the independent device models in `models/` (with simulator-free self-tests, `models/selftest_*.py`), shared `harness.py`, runner `run.py` (`--blocks`, `--gl`, `--smoke`), `gl_tests.txt` (the tests that also run on gate-level netlists, read by `run.py` and the `Makefile` through `gl_support.py`). `Makefile`, `tb.v` and `requirements.txt` are the Tiny Tapeout contract. |
| `test/xcheck_scenarios.py`, `scripts/sigrok_check.py` | Independent cross-check: scenarios dump the pin levels to VCD and sigrok's protocol decoders (not written by us) decode them (CI entry `sigrok`) |
| `test/published_vectors.py`, `test/test_published.py`, `sw/tests/test_published.py`, `test/blocks/lane/test_published.py` | Known-answer vectors from published sources (RevEng CRC catalogue, USB-IF CRC paper, a captured Ethernet frame) against the golden model, the RTL CRC unit and the firmware; sources cited in the first file |
| `test/blocks/` | Component tests: the lane on its own, compared with the golden model every cycle |
| `test/lockstep/`, `scripts/lockstep.py` | Random programs run on the RTL and the golden model, compared cycle by cycle |
| `formal/`, `scripts/formal.sh` | SymbiYosys proofs; `teeth.py` checks that the proofs catch injected bugs |
| `scripts/mutate.py` | Mutation test of the simulation suite |
| `scripts/coverage.py`, `test/coverage/` | Line, toggle and functional coverage |
| `scripts/lint.sh`, `scripts/lint_waivers.vlt` | Verilator lint with commented waivers |
| `scripts/randinit.py` | The cocotb and block tests on Verilator with random power-up values for every flop and memory, several seeds |
| `scripts/structural_check.sh` (`.ys`, `.py`), `scripts/noreset_allowlist.txt` | Yosys structural checks: no multiple drivers, loops or latches, one clock, every async input (host SPI pins, `rst_n`, protocol pins) only through its named synchroniser flop, unreset flops only from the allowlist |
| `scripts/synth_gate.py`, `scripts/synth_baseline.json` | Fails CI if area, cell count, logic delay or a module's area moves more than 0.5% from the baseline in either direction (synthesis is deterministic; a shrink needs a baseline refresh too) |

**Build and implementation**

| Path | Contents |
|---|---|
| `src/config.json`, `src/pdn_cfg.tcl`, `librelane_plugin_sram_pdn.py`, `odb_stripes.py`, `trim_sram_lef.py` | LibreLane flow settings, SRAM macro placement, the custom power-grid step and the `SramClassic` flow, which uses a trimmed SRAM LEF |
| `scripts/check_lef_trim.py`, `scripts/check_pd_metrics.py`, `scripts/pdn_final_check.tcl`, `scripts/pdn_grid_status.py`, `scripts/repair_design_post_antenna.tcl`, `scripts/gen_vsrc.tcl`, `src/vsrc_*.loc` | LEF-trim guard against the SRAM GDS; metrics gate for the hardening run; final power-grid check step and its status logic; post-antenna design repair; IR-drop voltage-source files (pessimistic and best case) and their generator |
| `scripts/fit_layer_rc.py`, `scripts/magic_drc_summary.py`, `docs/magic_drc_summary.txt` | Reproducible fit of the resizer's wire RC (`LAYERS_RC`) from the extracted SPEF; per-rule summary and macro-containment check of the Magic DRC report |
| `scripts/harden_local.sh`, `scripts/pdn_check.tcl` | Local hardening with LibreLane in Docker: `pdn` (power-grid check in minutes), `place`, `full`, `resume` (see `docs/FLOORPLAN.md`) |
| `scripts/synth.sh`, `scripts/abc.constr` | Synthesis estimate on the IHP cells (area, pre-layout delay) |
| `scripts/filelist.py` | Prints the RTL file list from `info.yaml`; `--check` validates the subsets used elsewhere |
| `fpga/basys3/` | FPGA prototype on a Basys3 board (Vivado); `scripts/fpga_synth.py` checks in CI that it fits (Yosys `synth_xilinx`: resources, block RAM) and that the XDC pin map matches the ports; it does not check FPGA timing |

**Environment and CI**

| Path | Contents |
|---|---|
| `pyproject.toml`, `uv.lock` | Python dependencies (uv). `test/requirements.txt` is generated from the lock (`scripts/check_requirements.sh`). |
| `.devcontainer/` | Container with every tool needed to build and verify (OSS CAD Suite, Icarus 13, cocotb, IHP cell views) and `versions.env`, the one file of tool pins shared with CI |
| `scripts/env.sh` | Puts the tools on `PATH` and defines `py` |
| `.github/workflows/` | Tiny Tapeout jobs (`test`, `gds`, `docs`) and ours: `fpga` (Basys3 fit check with Yosys, pin map and self-test simulation; no timing), `verify` (unit, protocols, blocks, lockstep, mutation, formal, randinit, structural), `lint`, `coverage`, `gl_smoke`, `synth_gate`, `lef_trim_guard` (SRAM LEF trim against the macro GDS), and `pd_gate` (inside `gds.yaml`: metrics gate on the hardening run) |

## Limits

- **Post-layout results come from CI, not from a signoff-grade review.** The Tiny Tapeout `gds`, `precheck` (full KLayout DRC)
  and `gl_test` jobs, and our `pd_gate` (below), pass at `CLOCK_PERIOD` 16.6 ns (60 MHz): run 50638079578 of PR #17
  (`gh run view 50638079578 --repo arn477/emulator-asic`). Worst setup slack is +2.45 ns in the slow corner (1.08 V, 125 C), +7.80 ns
  typical and +10.81 ns fast. Worst hold slack is +0.13 ns (fast corner; +0.34 typical, +0.72 slow). Max-slew, max-cap and
  max-fanout violations are 0 in all three corners, LVS is clean and the power grid is connected. IR drop is a bound, not a
  measurement, because the tile DEF has no power-pin geometry: 2.8 mV (0.23 %) on VPWR and on VGND with an ideal source at one
  end of each stripe (gated), 0.7 / 0.8 mV with sources at both ends (best case). The earlier figures (run 50563759669) had 231 slow-corner
  slew violations that `design__violations` did not show; the cause (the resizer's wire tables were all zero) and the fix are in
  [docs/DESIGN.md](docs/DESIGN.md#8-implementation-numbers), which also explains the fanout fix (antenna diodes count as loads in STA). Those are the flow's own STA numbers with extracted parasitics. They have not been cross-checked with another STA
  tool, and the closure relies on tightened resizer settings. Magic DRC is off (measured locally: 260553 errors, every one inside an SRAM
  macro footprint; per-rule summary in `docs/magic_drc_summary.txt`); the precheck's KLayout DRC covers the whole chip. The CI job `pd_gate` fails on any slew, cap or fanout violation,
  setup or hold below a floor, or LVS, power-grid or IR-drop (VPWR or VGND) failure, so tool drift cannot erase this unnoticed.
  The `gl_test` runs the 33 tests of `test/gl_tests.txt` (all `test_host` tests and at least one test from every protocol family, chosen for runtime) on the post-layout netlist, not the whole protocol suite.
- **Area.** The die is 1.225 mm2 (8x4 tiles), utilisation 56.3 %, 2383 flip-flops. The 8 SRAM macros take 225017 um2
  (`docs/FLOORPLAN.md`). Pre-layout synthesis (`scripts/synth.sh`, `scripts/synth_baseline.json`) gave 287920 um2 of standard
  cells without macros; the placed design is larger because of clock tree, timing repair and antenna cells.
- **No silicon and no real-device test.** All protocol tests run against Python models of the other end, written for
  this project. Passing them does not show interoperability with real devices.
- **Not every instruction behaviour is proven.** The formal proofs cover the lane, the FIFO and the SPI block, under
  stated assumptions. The top-level wiring (`metronome_core.sv`) is covered by simulation only.
- **The `LATE == 0` guarantee has conditions.** The formal proof of it assumes an integer tick period, a `SYNC` before the
  first `@`, `MODE.TRACK` off, no write to `PERIOD`/`FRAC`/`MODE` after the `SYNC`, and a host that never clears `LATE`.
  See [docs/VERIFICATION.md](docs/VERIFICATION.md). `WAIT.T` timeouts consume a tick without setting `LATE` by design.
- **FIFO stalls are not covered by the static check.** The assembler assumes `pull`, `pop`, `push` and `psh` do not stall,
  and lists those as assumptions.
- **Programs are limited to 512 words per lane, 16-bit unsigned arithmetic, 8 registers.** The USB firmware uses 503.
- **Ethernet frames must fit in a lane's memory:** up to 756 bytes sent and 796 received, not the 1514 bytes of a full-size
  frame. Frames that arrive while the host is still reading the previous one are dropped and reported.
- **The USB device does not resend a report whose ACK was lost**, and answers string requests with STALL.
- **Host SPI is at most clk/8** (7.5 MHz at 60 MHz).
- `info.yaml` has an empty `discord` field.

## Credits

The SRAM power-grid method (extending the tile's Metal4 stripes over the macros, the trimmed-LEF `SramClassic` flow, and the
Python/LibreLane plugin structure) is adapted from Ken Pettit's
[kdp1965/ihp-um-janestreet-prism](https://github.com/kdp1965/ihp-um-janestreet-prism) (Apache-2.0), the project the competition brief
cites. The headers of `librelane_plugin_sram_pdn.py`, `odb_stripes.py` and `trim_sram_lef.py` say which parts.

## Use of AI tools

The architecture was planned by the authors, who keep refining it; Claude (Claude Code) implemented it and did the
integration. Claude Sonnet subagents wrote firmware, models,
tests and proofs in parallel, each working from [docs/ISA.md](docs/ISA.md). A second phase (audit, verification infrastructure, place and route,
timing closure, FPGA CI) was done the same way in a Claude Code session directed by the authors, who chose what to act on
and approved each pull request; see [docs/VERIFICATION.md](docs/VERIFICATION.md#second-phase-audit-implementation-and-hardening-december-2026). Because all of these are the same model family,
agreement between the RTL, the golden model, the proofs and the tests is weaker evidence than it would be with independent
human authors; [docs/VERIFICATION.md](docs/VERIFICATION.md#how-ai-tools-were-used) describes the consequences and the
limits. The authors' own contribution and review are described in the same place (section "Authors' contribution and
review"), which is still to be written by them.

## License

See `LICENSE`.
