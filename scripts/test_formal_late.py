#!/usr/bin/env python3
"""Tests for the table checks of scripts/formal_late.py (no solver needed).

    python3 scripts/test_formal_late.py
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import formal_late as fl  # noqa: E402

PROVED = {"name": "a", "expect": "proved", "reach": [{"n": 1}]}
EXCL = {"name": "b", "expect": "excluded", "reason": "times out"}


class StaleTable(unittest.TestCase):
    def test_consistent(self):
        self.assertEqual(fl.check_stale([PROVED, EXCL], {"a", "b"}), [])

    def test_firmware_missing_from_table(self):
        errs = fl.check_stale([PROVED], {"a", "b"})
        self.assertEqual(len(errs), 1)
        self.assertIn("fw/b.asm is not in", errs[0])

    def test_table_names_missing_firmware(self):
        errs = fl.check_stale([PROVED, EXCL], {"a"})
        self.assertEqual(len(errs), 1)
        self.assertIn("names b", errs[0])

    def test_duplicate(self):
        self.assertTrue(any("more than once" in e for e in fl.check_stale([PROVED, PROVED], {"a"})))

    def test_excluded_needs_reason(self):
        bad = {"name": "b", "expect": "excluded"}
        self.assertTrue(any("reason" in e for e in fl.check_stale([PROVED, bad], {"a", "b"})))

    def test_proved_needs_reach(self):
        bad = {"name": "a", "expect": "proved"}
        self.assertTrue(any("reach" in e for e in fl.check_stale([bad], {"a"})))

    def test_unknown_expect(self):
        bad = {"name": "a", "expect": "maybe"}
        self.assertTrue(any("expect" in e for e in fl.check_stale([bad], {"a"})))

    def test_real_table_matches_fw(self):
        _, entries = fl.load_table()
        self.assertEqual(fl.check_stale(entries), [])


class Sources(unittest.TestCase):
    def test_only_the_lane_closure(self):
        names = [Path(p).name for p in fl.lane_sources()]
        self.assertIn("lane.sv", names)
        self.assertIn("isa.sv", names)
        for other in ("host_spi.sv", "metronome_core.sv", "tt_um_metronome.sv", "sram_bb.v", "lane_mem.sv"):
            self.assertNotIn(other, names)


class Jobs(unittest.TestCase):
    def test_every_proved_entry_has_a_proof_and_a_reach_job(self):
        d, entries = fl.load_table()
        jobs = fl.make_jobs(d, entries)
        for e in entries:
            if e["expect"] == "proved":
                kinds = {j.kind for j in jobs if j.fw == e["name"]}
                self.assertTrue({"proof", "reach"} <= kinds, e["name"])
            else:
                self.assertFalse([j for j in jobs if j.fw == e["name"]])

    def test_required_teeth_present(self):
        d, entries = fl.load_table()
        ids = {j.id for j in fl.make_jobs(d, entries)}
        for need in ("uart_tx.teeth.baud20M", "dmx512.teeth.clk1M", "uart_tx.teeth.no_run1", "uart_tx.teeth.no_fifoa"):
            self.assertIn(need, ids)


if __name__ == "__main__":
    unittest.main()
