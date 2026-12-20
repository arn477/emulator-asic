# Tests: shared conventions

Simulator: Icarus + cocotb 2.x (`py test/run.py`, see the README for setup; the component tests in `test/blocks/` run with `py test/run.py --blocks`, and `--gl <netlist>` runs the same tests on a gate-level netlist). Clock is 60 MHz (use period 16666 ps rounded to an even number). Top level is `tb` in `test/tb.v`
with `ui_in, uo_out, uio_in, uio_out, uio_oe, clk, rst_n, ena` as in the Tiny Tapeout template.

## `test/harness.py` (shared)

```python
class Chip:                       # everything goes through the real pins, so the same tests run on the gate-level netlist
    def __init__(self, dut)
    async def start(self)                                   # clock, reset, idle pins, undriven uio float high by default
    async def write(self, addr, *data)                      # host SPI
    async def read(self, addr, n=1) -> list[int]
    async def load(self, lane, words, base=0)               # stops the lane, writes memory
    async def load_asm(self, lane, path, **defines) -> Program   # assembles fw/<path>; fails the test on timing violations
    async def run(self, *lanes); async def stop(self, *lanes); async def reset_lanes(self, *lanes)
    async def route_out(self, pin, lane, slot, *, invert=False, od=False)  # pin: "uio0".."uio7","uo2".."uo7"; slot: "d0".."d3","ck"
    async def route_in(self, lane, i0=None, i1=None, i2=None, i3=None)     # pins: "uio0".., "ui3".."ui7", "0", "1"
    async def send(self, lane, data, tag_last=False)        # respects TX level
    async def recv(self, lane, n, timeout_us=1000, poll=20) -> list[int]    # polls RX level, `poll` idle cycles between polls
    async def recv_tagged(self, lane, n, timeout_us=1000, poll=20) -> list[tuple[int,int]]  # (tag, byte)
    async def check_no_late(self)                           # asserts FAULT == 0
    def host_stats(self) -> dict                            # host SPI port use: transactions, bytes clocked, busy cycles
    # external wiring
    def pin(self, name) -> int                              # resolved level of a pin as seen outside the chip
    def drive(self, name, value)                            # value 0, 1 or None (release). ui pins and uio pins
    async def pin_change(self, *names)                      # returns when the resolved level of any of them changes
```

The host port is one SPI bus: every transaction holds a lock, and so do the `RUN` read-modify-write and the memory port sequences
(`load`, `read_mem`), so several tasks can serve different lanes at once (`test_concurrent.py`). A single task never waits on them.

A uio pin resolves to: the chip's value if it drives, else the model's value if it drives, else the pull (1 by default, `set_pull(name, 0|1)`).
With open-drain use, 0 wins when both drive. Two opposite push-pull drivers fail the test.

## `test/models/*.py`

Independent models of the devices at the other end of the wire. They only use `chip.pin`, `chip.drive`, `chip.pin_change` and cocotb triggers,
take pin *names* as constructor arguments, check the timing limits of the protocol they model, and raise `AssertionError` on violations.
They must not import anything from `sw/` or read the ISA: they are the independent reference.

The models have a simulator-free self-test: `python3 test/models/selftest_serial.py` and `python3 test/models/selftest_usb_eth.py` (CI job `verify`, entry `models`).
