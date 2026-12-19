#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs the board self-test (basys3.py, the same code as on the real board) on a simulation of basys3_top.

    py fpga/basys3/sim.py [-k name]

Differences from the board: the 60 MHz clock comes from the testbench instead of the MMCM, the block RAM model is the
one used for synthesis, and the serial link runs at 7.5 Mbaud to save time. `-k link` checks the real 1 Mbaud setting.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "sw"))

if "cocotb" in sys.modules:  # loaded by the simulator
    import cocotb
    from cocotb.clock import Clock
    from cocotb.task import bridge, resume
    from cocotb.triggers import ClockCycles, FallingEdge, Timer, with_timeout

    import basys3

    CLK_PS = 16666

    class SimLink:
        def __init__(self, dut):
            self.dut = dut
            self.bit = int(dut.UART_DIV.value)

        async def _rx(self, n, out):
            for _ in range(n):
                await FallingEdge(self.dut.RsTx)
                await ClockCycles(self.dut.clk, self.bit + self.bit // 2)
                v = 0
                for i in range(8):
                    v |= int(self.dut.RsTx.value) << i
                    await ClockCycles(self.dut.clk, self.bit)
                assert self.dut.RsTx.value == 1, "stop bit"
                out.append(v)

        async def _transfer(self, tx, n_rx):
            out = []
            task = cocotb.start_soon(self._rx(n_rx, out))
            for byte in tx:
                for bit in [0] + [byte >> i & 1 for i in range(8)] + [1]:
                    self.dut.RsRx.value = bit
                    await ClockCycles(self.dut.clk, self.bit)
            await with_timeout(task, 20, "ms")
            return bytes(out)

        def transfer(self, tx, n_rx):
            return resume(self._transfer)(tx, n_rx)

        def sleep_us(self, us):
            resume(self._sleep)(us)

        async def _sleep(self, us):
            await Timer(us, "us")

    async def start(dut):
        dut.btnC.value = 0
        dut.RsRx.value = 1
        dut.JC.value = 0
        cocotb.start_soon(Clock(dut.clk, CLK_PS, unit="ps").start())
        await ClockCycles(dut.clk, 60)
        return basys3.Board(SimLink(dut))

    @cocotb.test()
    async def selftest(dut):
        b = await start(dut)
        failed = await bridge(basys3.selftest)(b, os.environ["SELFTEST"], True, dut._log.info)
        assert failed == 0

    @cocotb.test()
    async def link(dut):
        """Serial link: register access, recovery from a broken command, 256-byte bursts, Pmod mode."""
        b = await start(dut)

        def body():
            b.reset()
            basys3.check(b.read(basys3.ID, 2), b"\x4D\x01", "ID")
            b.link.transfer(b"\x8B\x05\x00", 0)      # a write that never gets its data
            b.link.sleep_us(2500)                    # longer than the (shortened) timeout
            basys3.check(b.read(basys3.ID), b"\x4D", "ID after a broken command")
            words = [(i * 40503) & 0xFFFF for i in range(128)]
            b.write_mem(2, words)
            basys3.check(b.read_mem(2, 128), words, "256-byte burst")
            basys3.check(b.read(basys3.BOARD), b"\x00", "loopback off after reset")
            b.loopback(True)
            basys3.check(b.read(basys3.BOARD), b"\x01", "loopback on")
            b.loopback(False)
            b.route_out("uio3", 0, "d0")
        await bridge(body)()
        assert str(dut.JA.value).upper() == "ZZZZZZZZ", f"idle lanes must not drive JA: {dut.JA.value}"
else:
    def run(job):
        from cocotb_tools.runner import get_runner
        case, only = job
        real = case == "link"
        d = os.path.join(ROOT, "build", "basys3_sim", f"{case}_{only}")
        src = [os.path.join(ROOT, "src", f) for f in ("isa.sv", "sync_fifo.sv", "lane_mem.sv", "lane.sv", "host_spi.sv",
                                                      "metronome_core.sv", "tt_um_metronome.sv")]
        src += [os.path.join(HERE, f) for f in ("sram_fpga.sv", "usb_bridge.sv", "basys3_top.sv")]
        r = get_runner("icarus")
        r.build(sources=src, hdl_toplevel="basys3_top", build_dir=d, defines={"SIM": "1"}, build_args=["-g2012"],
                parameters={"UART_DIV": 60, "SPI_HALF": 8, "TIMEOUT_LOG2": 17} if real
                else {"UART_DIV": 8, "SPI_HALF": 4}, timescale=("1ns", "1ps"), always=True, log_file=os.path.join(d, "build.log"))
        log = os.path.join(d, "sim.log")
        try:
            r.test(hdl_toplevel="basys3_top", test_module="sim", build_dir=d, test_dir=HERE, test_filter=case + "$",
                   extra_env={"SELFTEST": only}, results_xml=os.path.join(d, "results.xml"), log_file=log)
            ok = True
        except BaseException:  # noqa: BLE001 - the runner raises on a failing test
            ok = False
        with open(log, encoding="utf8", errors="replace") as f:
            text = f.read()
        ok = ok and "PASS=1 FAIL=0" in text
        return case, only, ok, [ln for ln in text.splitlines() if "PASS " in ln or "FAIL " in ln or "Error" in ln], log

    def main():
        import concurrent.futures as cf
        import multiprocessing

        import basys3
        ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        ap.add_argument("-k", default="")
        a = ap.parse_args()
        jobs = [("selftest", t.__name__[5:]) for t in basys3.TESTS] + [("link", "")]
        jobs = [j for j in jobs if a.k in " ".join(j)]
        bad = 0
        with cf.ProcessPoolExecutor(6, mp_context=multiprocessing.get_context("spawn")) as ex:
            for case, only, ok, lines, log in ex.map(run, jobs):
                bad += not ok
                print(f"{'PASS' if ok else 'FAIL'} {case} {only}", flush=True)
                if not ok:
                    print("\n".join(lines[-6:]) + f"\n  see {log}")
        print("TESTBENCH_RESULT: " + ("PASS" if jobs and not bad else "FAIL"))
        return 1 if bad or not jobs else 0

    if __name__ == "__main__":
        sys.exit(main())
