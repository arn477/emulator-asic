"""Component-test environment for one `lane` (test/blocks/lane/lane_dut.sv).

The golden model (sw/metronome/model.py, class Lane) runs next to the RTL. `LaneEnv.step()` drives one clock
cycle on both with the same stimulus and, at the falling edge, compares the whole architectural state and the
combinational FIFO / event outputs. So every test is also a cycle-accurate lockstep check; directed asserts
on top of it pin the expected values independently of the model.

Protocol of one cycle (call right after a rising edge):
  1. drive run / in / FIFO views / clears from the model-side state,
  2. wait for the falling edge: compare RTL state with the model state before the cycle,
  3. step the model, wait for the rising edge (the RTL flops capture).
FIFOs are Python lists owned by the model lane (`ln.tx`, `ln.rx`, depth 8). The host-side helpers push
into `ln.tx` / pop from `ln.rx` between cycles.
"""

import os
import random
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
for p in (os.path.join(ROOT, "sw"),):
    if p not in sys.path:
        sys.path.insert(0, p)

from metronome.asm import assemble  # noqa: E402
from metronome.model import Lane  # noqa: E402

HALT = 0xE780  # CTL halt
M16 = 0xFFFF
SEED = int(os.environ.get("BLOCK_SEED", "20260601"), 0)

STATES = ["IDLE", "FETCH", "EXEC", "MEM2"]
SCALARS = {  # model field -> dut signal
    "pc": "pc", "Z": "dbg_z", "C": "dbg_c", "lr": "dbg_lr", "osr": "dbg_osr", "ocnt": "dbg_ocnt",
    "otag": "dbg_otag", "isr": "dbg_isr", "icnt": "dbg_icnt", "bit_": "dbg_bit", "lvl": "dbg_lvl",
    "run": "dbg_run", "crc": "dbg_crc", "poly": "dbg_poly", "out": "out", "oe": "oe",
    "period": "dbg_period", "frac": "dbg_frac", "tcnt": "dbg_tcnt", "acc": "dbg_acc", "pend": "dbg_pend",
    "mode": "dbg_mode", "dact": "dbg_dact", "dcnt": "dbg_dcnt", "late": "late", "irq": "irq", "evt": "evt",
    "halted": "halted", "now": "dbg_now",
}


def log_seed(dut, name, seed=None):
    s = SEED if seed is None else seed
    dut._log.info("test %s: random seed %#x (override with BLOCK_SEED)", name, s)
    return random.Random(s)


def val(handle):
    v = handle.value
    if not v.is_resolvable:
        raise AssertionError(f"{handle._name} is {v} (X/Z)")
    return int(v)


def asm(src, **defines):
    p = assemble(src, defines=defines, timing=False)
    return p.words


class Mismatch(AssertionError):
    pass


class LaneEnv:
    def __init__(self, dut, lane_id=0):
        self.dut = dut
        self.lane_id = lane_id
        self.ln = Lane(lane_id)
        self.cycle = 0          # lockstep cycles executed (since the last reset_lane)
        self.trace = []         # one dict per lockstep cycle
        self.force_rx_full = False
        self.compare = True
        self.ins = 0            # default `in` value
        self.history = []

    # ------------------------------------------------------------ setup
    async def start(self):
        d = self.dut
        cocotb.start_soon(Clock(d.clk, 10, unit="ns").start())
        d.chip_rst.value = 1
        d.rst.value = 1
        d.run.value = 0
        d.lane_id.value = self.lane_id
        for n in ("host_we", "host_addr", "host_wdata", "tx_empty", "tx_head", "rx_full", "evt_set",
                  "late_clr", "irq_clr", "in"):
            getattr(d, n).value = 1 if n == "tx_empty" else 0
        for _ in range(4):
            await RisingEdge(d.clk)
        d.chip_rst.value = 0
        d.rst.value = 0
        await RisingEdge(d.clk)
        self.ln.reset()
        self.ln.in0_prev = 0
        await self.fill_mem([], clear=True)

    async def reset_lane(self):
        """Lane reset (LRST): everything but memory; model and RTL."""
        d = self.dut
        d.run.value = 0
        d.rst.value = 1
        await RisingEdge(d.clk)
        d.rst.value = 0
        await RisingEdge(d.clk)
        self.ln.reset()
        self.ln.in0_prev = int(self.ins) & 1
        self.cycle = 0
        self.trace = []
        self.force_rx_full = False

    # ------------------------------------------------------------ memory (host port, lane idle)
    async def fill_mem(self, words, base=0, clear=False):
        d = self.dut
        assert self.ln.state == "IDLE", "lane must be idle to use the host memory port"
        if clear:
            image = {a: HALT for a in range(512)}
        else:
            image = {}
        for i, w in enumerate(words):
            image[(base + i) & 511] = w & M16
        for a, w in sorted(image.items()):
            d.host_we.value = 1
            d.host_addr.value = a
            d.host_wdata.value = w
            await RisingEdge(d.clk)
            self.ln.mem[a] = w
        d.host_we.value = 0
        await RisingEdge(d.clk)

    async def load(self, src_or_words, **defines):
        """Assemble (or take words), reset the lane, fill the whole memory with HALT, store the program."""
        self.prog = None
        if isinstance(src_or_words, str):
            self.prog = assemble(src_or_words, defines=defines, timing=False)
            words = self.prog.words
        else:
            words = list(src_or_words)
        await self.reset_lane()
        await self.fill_mem(words, clear=True)
        return words

    async def read_mem(self, addr):
        d = self.dut
        assert self.ln.state == "IDLE"
        d.host_we.value = 0
        d.host_addr.value = addr
        await RisingEdge(d.clk)
        await FallingEdge(d.clk)
        return val(d.mem_rdata)

    async def check_mem(self):
        """The RTL memory must equal the model memory (after the lane has gone idle)."""
        for a in range(512):
            got = await self.read_mem(a)
            assert got == self.ln.mem[a], f"mem[{a}] rtl {got:#06x} model {self.ln.mem[a]:#06x}"

    # ------------------------------------------------------------ state
    def rtl_state(self):
        d = self.dut
        s = {"state": STATES[val(d.dbg_state)]}
        for k, n in SCALARS.items():
            s[k] = val(getattr(d, n))
        regs = val(d.dbg_regs)
        for i in range(8):
            s[f"r{i}"] = (regs >> (16 * i)) & M16
        return s

    def model_state(self):
        ln = self.ln
        s = {"state": ln.state}
        for k in SCALARS:
            s[k] = getattr(ln, k)
        for i in range(8):
            s[f"r{i}"] = ln.r[i]
        return s

    def rtl_fifo(self):
        d = self.dut
        return val(d.tx_pop), val(d.rx_push), val(d.rx_wdata), val(d.evt_out)

    # ------------------------------------------------------------ cycle
    async def step(self, run=1, ins=None, evt_set=0, clr_late=0, clr_irq=0, tx_view=True):
        d, ln = self.dut, self.ln
        ins = self.ins if ins is None else ins
        if callable(ins):
            ins = ins(self)
        rxfull = self.force_rx_full or len(ln.rx) >= 8
        d.run.value = run
        d.__getattr__("in").value = ins
        d.tx_empty.value = 0 if ln.tx else 1
        d.tx_head.value = ln.tx[0] if ln.tx else 0
        d.rx_full.value = 1 if rxfull else 0
        d.evt_set.value = evt_set
        d.late_clr.value = clr_late
        d.irq_clr.value = clr_irq
        await FallingEdge(d.clk)
        rtl = self.rtl_state()
        mod = self.model_state()
        issue = val(d.dbg_issue)
        pop, push, pushd, evo = self.rtl_fifo()
        rec = dict(cycle=self.cycle, pc=rtl["pc"], state=rtl["state"], issue=issue, out=rtl["out"], oe=rtl["oe"],
                   ins=ins, pop=pop, push=push, pushd=pushd, rtl=rtl)
        self.trace.append(rec)
        if self.compare:
            # dcnt means nothing while no DLY is running (dact == 0): the RTL clears it, the model keeps it
            bad = [k for k in mod if rtl[k] != mod[k] and not (k == "dcnt" and not mod["dact"] and not rtl["dact"])]
            if bad:
                lines = [f"{k}: rtl {rtl[k]:#x} model {mod[k]:#x}" for k in bad]
                raise Mismatch(f"lane state differs from the golden model before cycle {self.cycle} "
                               f"(pc {rtl['pc']}, {rtl['state']}): " + "; ".join(lines))
        ntx = len(ln.tx)
        mpush, mevt = ln.step(run, ins, rxfull, clr_late, clr_irq)
        if evt_set:
            ln.evt = 1
        if mpush >= 0:
            ln.rx.append(mpush)
        mpop = ntx - len(ln.tx)
        if self.compare:
            assert pop == mpop, f"cycle {self.cycle}: tx_pop rtl {pop} model {mpop}"
            assert push == (mpush >= 0), f"cycle {self.cycle}: rx_push rtl {push} model {mpush >= 0}"
            if mpush >= 0:
                assert pushd == mpush, f"cycle {self.cycle}: rx_wdata rtl {pushd:#x} model {mpush:#x}"
            assert evo == mevt, f"cycle {self.cycle}: evt_out rtl {evo:#x} model {mevt:#x}"
        rec["mpop"], rec["mpush"] = mpop, mpush
        # The RTL flops capture at the next rising edge with the same pre-step FIFO views.
        await RisingEdge(d.clk)
        self.cycle += 1
        return rec

    async def run(self, cycles, **kw):
        for _ in range(cycles):
            await self.step(**kw)

    async def run_until(self, cond, max_cycles=3000, **kw):
        """Step until cond(env) is true (checked before each cycle); returns the cycle count."""
        for n in range(max_cycles):
            if cond(self):
                return n
            await self.step(**kw)
        raise AssertionError(f"condition not reached in {max_cycles} cycles (pc {self.ln.pc}, state {self.ln.state})")

    async def run_to_halt(self, max_cycles=3000, **kw):
        """Run until the lane has halted and gone idle."""
        n = await self.run_until(lambda e: e.ln.halted and e.ln.state == "IDLE", max_cycles, **kw)
        await self.step(run=0)  # the compare of this cycle checks the RTL is idle too
        return n

    # ------------------------------------------------------------ helpers
    def label(self, name):
        return self.prog.labels[name]

    def issues(self, pcs):
        """[(state_before, state_after)] (RTL dicts) for every issue of an instruction at one of `pcs`,
        in time order. The last cycle's `after` needs one more cycle to be traced (run_to_halt does)."""
        pcs = {pcs} if isinstance(pcs, int) else set(pcs)
        r = []
        for i, t in enumerate(self.trace[:-1]):
            if t["issue"] and t["pc"] in pcs:
                r.append((t["rtl"], self.trace[i + 1]["rtl"]))
        return r

    def push_tx(self, byte, tag=0):
        assert len(self.ln.tx) < 8
        self.ln.tx.append((tag << 8) | byte)

    def pop_rx(self):
        return self.ln.rx.pop(0) if self.ln.rx else None

    def reg(self, i):
        return self.ln.r[i]

    def outs(self, bit):
        """out[bit] after each issued cycle (the value visible in the cycle after the issue)."""
        r = []
        for i, t in enumerate(self.trace[:-1]):
            if t["issue"]:
                r.append((self.trace[i + 1]["out"] >> bit) & 1)
        return r


class BitFeeder:
    """`ins` callback: drives in0 with bits[k], k = number of IN/drop instructions issued so far
    (instructions at `pcs`). Holds the last bit when the list is exhausted."""

    def __init__(self, bits, pcs, bit=0, default=0):
        self.bits, self.pcs, self.k, self.bit, self.default = list(bits), set(pcs), 0, bit, default
        self.seen = 0

    def __call__(self, env):
        tr = env.trace
        while self.seen < len(tr):
            t = tr[self.seen]
            if t["issue"] and t["pc"] in self.pcs:
                self.k += 1
            self.seen += 1
        v = self.bits[self.k] if self.k < len(self.bits) else self.default
        return v << self.bit
