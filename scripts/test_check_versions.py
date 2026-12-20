#!/usr/bin/env python3
"""Tests for scripts/check_versions.py: every way of hardcoding a pin that the checker once missed stays caught.

    python3 scripts/test_check_versions.py
"""
import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_versions as cv  # noqa: E402

V = {"PYTHON_VERSION": "3.12", "TT_PYTHON_VERSION": "3.11", "UV_VERSION": "0.13.15", "TT_GDS_ACTION_REF": "ttihp27a"}
WF = ".github/workflows/x.yaml"

GOOD = """name: x
on: push
jobs:
  sim:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v6
      - uses: ./.github/actions/versions
      - uses: actions/setup-python@v6
        with:
          python-version: ${{ env.PYTHON_VERSION }}
      - uses: astral-sh/setup-uv@v7
        with:
          version: ${{ env.UV_VERSION }}
      - uses: ./.github/actions/setup-iverilog
      - run: uv sync --frozen
"""


def scan(text, rel=WF):
    return cv.scan_text(rel, text, V)


class Scan(unittest.TestCase):
    def test_good_workflow_is_clean(self):
        self.assertEqual(scan(GOOD), [])

    def assertCaught(self, text, needle):
        found = scan(text)
        self.assertTrue(any(needle in f for f in found), f"{needle!r} not reported: {found}")

    def test_multiline_apt_install(self):
        self.assertCaught(GOOD + "      - run: |\n          sudo apt-get install -y \\\n            iverilog\n", "iverilog installed")

    def test_pinned_distro_iverilog(self):
        self.assertCaught(GOOD + "      - run: sudo apt-get install -y iverilog=12.0-2build2\n", "iverilog installed")

    def test_iverilog_among_other_packages(self):
        self.assertCaught(GOOD + "      - run: sudo apt install -y make iverilog gtkwave\n", "iverilog installed")

    def test_uv_two_part_version(self):
        self.assertCaught(GOOD.replace("${{ env.UV_VERSION }}", '"0.9"'), "setup-uv without")

    def test_uv_without_version(self):
        self.assertCaught(GOOD.replace("          version: ${{ env.UV_VERSION }}\n", "          enable-cache: true\n"), "setup-uv without")

    def test_curl_and_wget_downloads(self):
        self.assertCaught(GOOD + "      - run: curl -fsSL https://example.org/tool.tgz | tar xz\n", "download in a workflow")
        self.assertCaught(GOOD + "      - run: wget https://example.org/tool.deb\n", "download in a workflow")

    def test_python_version(self):
        self.assertCaught(GOOD.replace("${{ env.PYTHON_VERSION }}", "'3.10'"), "not in versions.env")

    def test_gds_action_ref(self):
        self.assertCaught(GOOD + "      - uses: TinyTapeout/tt-gds-action/gl_test@ttihp26a\n", "tt-gds-action@ttihp26a")

    def test_literal_tools_ref(self):
        self.assertCaught(GOOD + "        with:\n          tools-ref: main\n", "tools-ref must come")

    def test_simulating_job_needs_setup_iverilog(self):
        self.assertCaught(GOOD.replace("      - uses: ./.github/actions/setup-iverilog\n", ""), "without ./.github/actions/setup-iverilog")

    def test_version_key_of_other_actions_is_not_ours(self):
        self.assertEqual(scan(GOOD + "      - uses: some/action@v1\n        with:\n          version: 3\n"), [])

    def test_make_in_test_dir_is_a_simulation(self):
        t = GOOD.replace("      - uses: ./.github/actions/setup-iverilog\n", "").replace("uv sync --frozen", "cd test && make")
        self.assertCaught(t, "without ./.github/actions/setup-iverilog")
        self.assertCaught(t.replace("cd test && make", "make -C test"), "without ./.github/actions/setup-iverilog")

    def test_other_ways_into_test_dir(self):
        base = GOOD.replace("      - uses: ./.github/actions/setup-iverilog\n", "")
        forms = ["      - run: |\n          cd test\n          make clean\n          make\n",
                 "      - working-directory: test\n        run: make\n",
                 "      - run: make -f test/Makefile\n", "      - run: make GATES=yes -C test\n",
                 "      - run: make -Ctest\n", "      - run: make --directory=test\n", "      - run: pushd test; make\n"]
        for form in forms:
            self.assertCaught(base.replace("      - run: uv sync --frozen\n", form), "without ./.github/actions/setup-iverilog")

    def test_unrelated_make_is_not(self):
        t = "jobs:\n  d:\n    steps:\n      - name: make docs\n        run: make html && echo make\n"
        self.assertEqual(scan(t), [])

    def test_non_simulating_job_does_not(self):
        text = "jobs:\n  lint:\n    steps:\n      - run: echo hi\n"
        self.assertEqual(scan(text), [])

    def test_comments_are_not_scanned(self):
        self.assertEqual(scan(GOOD + "      # sudo apt-get install iverilog; curl https://x\n"), [])

    def test_owner_actions_may_download(self):
        text = "runs:\n  steps:\n    - run: |\n        curl -o /tmp/s https://github.com/YosysHQ/oss-cad-suite-build/releases/x\n"
        self.assertEqual(scan(text, ".github/actions/setup-oss-cad/action.yml"), [])
        self.assertNotEqual(scan(text, ".github/actions/other/action.yml"), [])


class Pending(unittest.TestCase):
    def run_check(self, text):
        cv.errors.clear()
        old = cv.PENDING_MIGRATION
        cv.PENDING_MIGRATION = {WF}
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                cv.check_text(WF, text, V)
        finally:
            cv.PENDING_MIGRATION = old
        errs = list(cv.errors)
        cv.errors.clear()
        return out.getvalue(), errs

    def test_unmigrated_file_is_exempt_but_loud(self):
        out, errs = self.run_check(GOOD + "      - run: sudo apt-get install -y iverilog\n")
        self.assertEqual(errs, [])
        self.assertIn("::warning", out)
        self.assertIn("WARNING", out)

    def test_migrated_file_must_leave_the_list(self):
        _, errs = self.run_check(GOOD)
        self.assertTrue(any("no longer needs the exemption" in e for e in errs), errs)


class Join(unittest.TestCase):
    def test_continuations_are_joined_and_keep_the_first_line_number(self):
        self.assertEqual(cv.logical_lines("a \\\n  b\nc\n"), [(1, "a    b"), (3, "c")])


if __name__ == "__main__":
    unittest.main()
