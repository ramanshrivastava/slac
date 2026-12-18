"""Engine-run checks and tamper protection."""

import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from slac import protect  # noqa: E402
from slac.checks import CheckSpec, check_signals, pass_expression_error, run_check, run_checks  # noqa: E402
from slac.shell import tail  # noqa: E402


class TempDir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, rel, text="x"):
        full = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)


class Checks(TempDir):
    def test_exit_code_decides_by_default(self):
        ok = run_check(CheckSpec("t", "true"), self.dir)
        bad = run_check(CheckSpec("t", "echo nope; exit 3"), self.dir)
        self.assertEqual(ok.signals(), {"pass": True, "exit": 0, "timed_out": False})
        self.assertEqual((bad.passed, bad.exit), (False, 3))
        self.assertIn("nope", bad.output)

    def test_custom_pass_expression(self):
        r = run_check(CheckSpec("t", "exit 3", pass_expr="exit == 3"), self.dir)
        self.assertTrue(r.passed)

    def test_timeout_kills_the_process_group(self):
        start = time.time()
        r = run_check(CheckSpec("t", "sleep 30 & sleep 30; wait", timeout=1), self.dir)
        self.assertLess(time.time() - start, 10)
        self.assertEqual((r.timed_out, r.exit, r.passed), (True, 124, False))
        r = run_check(CheckSpec("t", "sleep 30", pass_expr="timed_out", timeout=1), self.dir)
        self.assertTrue(r.passed)

    def test_runs_in_order_in_the_loop_directory(self):
        self.write("marker.txt", "here")
        results = run_checks([CheckSpec("b", "cat marker.txt"), CheckSpec("a", "false")],
                             self.dir)
        self.assertEqual(list(results), ["b", "a"])
        self.assertEqual(check_signals(results)["b"]["pass"], True)

    def test_output_tail_is_truncated(self):
        r = run_check(CheckSpec("t", "python3 -c \"print('x' * 5000)\"; exit 1"), self.dir)
        self.assertLess(len(r.output), 1700)
        self.assertIn("truncated", r.output)
        self.assertEqual(tail("abc", 5), "abc")

    def test_pass_expression_validation(self):
        self.assertIsNone(pass_expression_error("exit == 0 or timed_out"))
        self.assertIn("only read exit", pass_expression_error("tests.pass"))
        self.assertIn("only read exit", pass_expression_error("exit.code == 0"))
        self.assertIn("not a restricted", pass_expression_error("exit in (0, 1)"))


class Protect(TempDir):
    def snap(self, patterns, always=()):
        return protect.snapshot(patterns, self.dir, always)

    def test_modify_add_and_delete_are_changes(self):
        self.write("tests/a.py")
        self.write("tests/b.py")
        before = self.snap(["tests/**"])
        self.write("tests/a.py", "changed")
        os.remove(os.path.join(self.dir, "tests", "b.py"))
        self.write("tests/sub/c.py")
        self.assertEqual(protect.changed(before, self.snap(["tests/**"])),
                         ["tests/a.py", "tests/b.py", "tests/sub/c.py"])

    def test_unprotected_and_cache_paths_are_ignored(self):
        self.write("tests/a.py")
        before = self.snap(["tests/**"])
        self.write("src/x.py")
        self.write("tests/__pycache__/a.cpython-312.pyc")
        self.write("tests/.pytest_cache/v")
        self.assertEqual(protect.changed(before, self.snap(["tests/**"])), [])

    def test_glob_forms(self):
        for rel in ("pytest.ini", "a/conftest.py", "conftest.py", "docs/x.md",
                    ".github/workflows/ci.yml", "tests/.keep"):
            self.write(rel)
        snap = self.snap(["pytest.ini", "**/conftest.py", ".github", "tests/"])
        self.assertEqual(sorted(snap), [".github/workflows/ci.yml", "a/conftest.py",
                                        "conftest.py", "pytest.ini", "tests/.keep"])
        self.assertEqual(sorted(self.snap(["*.ini", "[ab]/*.py"])),
                         ["a/conftest.py", "pytest.ini"])

    def test_always_paths(self):
        self.write("loop.slac.md", "v1")
        before = self.snap([], always=["loop.slac.md"])
        self.write("loop.slac.md", "v2")
        self.assertEqual(protect.changed(before, self.snap([], always=["loop.slac.md"])),
                         ["loop.slac.md"])

    def test_default_policy_stops(self):
        self.assertEqual(protect.on_tamper(["tests/a.py"], 1), "stop")

    def test_pattern_validation(self):
        self.assertIsNone(protect.pattern_error("tests/**"))
        self.assertIsNotNone(protect.pattern_error("/etc/passwd"))
        self.assertIsNotNone(protect.pattern_error("../outside/**"))


if __name__ == "__main__":
    unittest.main()
