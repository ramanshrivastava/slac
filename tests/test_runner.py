"""End-to-end tests of `slac run` with a fake backend (no model, no network).

Each test writes a small loop into a temp directory. Checks are real shell
commands (`test -f fixed`), so the fake maker "fixes" things by writing files.
"""

import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from slac import runner, state as state_mod  # noqa: E402
from slac.backends.base import AgentResult, Backend  # noqa: E402


class Fake(Backend):
    """A scripted backend: respond(role, prompt, nth_call_for_role) -> AgentResult."""

    name = "fake"

    def __init__(self, respond):
        self.respond = respond
        self.calls = []

    def is_available(self):
        return True

    def run_agent(self, role, prompt, model=None, permission_mode=None, timeout=None):
        self.calls.append((role, prompt))
        return self.respond(role, prompt, self.count(role))

    def count(self, role):
        return sum(1 for r, _ in self.calls if r == role)

    def prompts(self, role):
        return [p for r, p in self.calls if r == role]


def approve(done=True, signals=None, tokens=0):
    return AgentResult(text="checked", tokens=tokens,
                       contract={"signals": signals or {}, "done": done, "verdict": "v"})


def loop_text(until, checks=None, protect=None, checker="refute", signals=(),
              max_iterations=5, extra=""):
    lines = ["---", "type: slac.loop", "loop: t", "until: %s" % until, "context:",
             "  - cmd: cat note.txt"]
    lines += ["  - signal: %s" % s for s in signals]
    if checks:
        lines.append("checks:")
        for name, spec in checks.items():
            lines.append("  %s: %s" % (name, spec))
    if protect is not None:
        lines.append("protect: %s" % protect)
    lines += ["agents:", "  maker: { model: m }"]
    if checker:
        lines.append("  checker: { model: c, mode: %s }" % checker)
    lines += ["state: ./log.md", "boundaries:", "  never: [x]",
              "max_iterations: %d" % max_iterations]
    if extra:
        lines.append(extra)
    lines += ["---", "# Goal", "Make it so.", ""]
    return "\n".join(lines)


class RunnerCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "t.slac.md")
        self.log = os.path.join(self.dir, "log.md")
        self.write("note.txt", "BEFORE")

    def write(self, rel, text):
        full = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)

    def exists(self, rel):
        return os.path.exists(os.path.join(self.dir, rel))

    def run_loop(self, text, maker, checker=None, **kw):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        self.out = []
        self.maker = Fake(maker)
        self.checker = Fake(checker or (lambda role, prompt, n: approve()))
        code = runner.run(self.path, out=self.out.append, maker_backend=self.maker,
                          checker_backend=self.checker, **kw)
        return code

    def logtext(self):
        with open(self.log, encoding="utf-8") as f:
            return f.read()

    def maker_does(self, action=None, tokens=0, ok=True):
        def respond(role, prompt, n):
            if action:
                action(n)
            if not ok:
                return AgentResult(ok=False, error="boom")
            return AgentResult(text="made change %d" % n, tokens=tokens)
        return respond


FIXED = '{ cmd: "test -f fixed" }'


class CheckerSkipping(RunnerCase):
    def test_checker_not_called_while_checks_fail(self):
        code = self.run_loop(loop_text("tests.pass and checker.approved",
                                       checks={"tests": FIXED}, protect="[]",
                                       max_iterations=3),
                             self.maker_does())
        self.assertEqual(code, 1)  # exhausted
        self.assertEqual(self.maker.count("maker"), 3)
        self.assertEqual(self.checker.count("checker"), 0)
        self.assertIn("checker 0 (3 skipped", "\n".join(self.out))
        self.assertIn("not called", self.logtext())

    def test_done_after_streak_with_checker(self):
        code = self.run_loop(
            loop_text("tests.pass and checker.approved and consecutive_green >= 2",
                      checks={"tests": FIXED}, protect="[]"),
            self.maker_does(lambda n: self.write("fixed", "")))
        self.assertEqual(code, 0)
        self.assertEqual(self.maker.count("maker"), 2)
        self.assertEqual(self.checker.count("checker"), 2)
        self.assertEqual(state_mod.load_state(self.log)["state"], "done")

    def test_until_on_checks_alone_needs_no_checker_call(self):
        code = self.run_loop(loop_text("tests.pass", checks={"tests": FIXED},
                                       protect="[]", checker=None),
                             self.maker_does(lambda n: self.write("fixed", "")))
        self.assertEqual(code, 0)
        self.assertEqual(self.checker.count("checker"), 0)

    def test_prose_until_calls_checker_only_after_checks_pass(self):
        code = self.run_loop(
            loop_text("the feature works end to end", checks={"tests": FIXED},
                      protect="[]"),
            self.maker_does(lambda n: n == 2 and self.write("fixed", "")))
        self.assertEqual(code, 0)
        self.assertEqual(self.maker.count("maker"), 2)
        self.assertEqual(self.checker.count("checker"), 1)
        self.assertIn("the feature works end to end", self.checker.prompts("checker")[0])


class EngineOwnedSignals(RunnerCase):
    def test_checker_cannot_override_check_results(self):
        lie = {"tests": {"pass": True}, "iteration": 99, "api": {"ok": False}}
        code = self.run_loop(
            loop_text("api.ok or tests.pass", checks={"tests": '{ cmd: "exit 1" }'},
                      protect="[]", signals=["api"], max_iterations=1),
            self.maker_does(), lambda role, prompt, n: approve(signals=lie))
        self.assertEqual(code, 1)  # not done: tests.pass stays False
        self.assertEqual(self.checker.count("checker"), 1)
        log = self.logtext()
        self.assertIn("Ignored checker-reported values for engine-owned signals: "
                      "iteration, tests", log)
        self.assertEqual(state_mod.load_state(self.log)["last_signals"]["tests"]["pass"],
                         False)

    def test_wrongly_typed_signal_is_waiting_not_done(self):
        code = self.run_loop(
            loop_text("tests.pass and api.ok", checks={"tests": '{ cmd: "true" }'},
                      protect="[]", signals=["api"], max_iterations=1),
            self.maker_does(), lambda role, prompt, n: approve(signals={"api": {"ok": "yes"}}))
        self.assertEqual(code, 1)
        self.assertIn("wrong type", "\n".join(self.out))

    def test_non_bool_done_does_not_approve(self):
        code = self.run_loop(
            loop_text("tests.pass and checker.approved", checks={"tests": '{ cmd: "true" }'},
                      protect="[]", max_iterations=1),
            self.maker_does(), lambda role, prompt, n: approve(done="yes"))
        self.assertEqual(code, 1)
        self.assertIn("waiting on signal checker.approved", "\n".join(self.out))


class Prompts(RunnerCase):
    def test_checker_gets_context_fetched_after_the_maker(self):
        self.run_loop(loop_text("tests.pass and checker.approved",
                                checks={"tests": '{ cmd: "true" }'}, protect="[]",
                                max_iterations=1),
                      self.maker_does(lambda n: self.write("note.txt", "AFTER")))
        self.assertIn("BEFORE", self.maker.prompts("maker")[0])
        checker_prompt = self.checker.prompts("checker")[0]
        self.assertIn("AFTER", checker_prompt)
        self.assertIn("tests: PASS (exit 0)", checker_prompt)

    def test_mode_changes_checker_instructions(self):
        prompts = {}
        for mode in ("refute", "confirm"):
            self.run_loop(loop_text("tests.pass and checker.approved",
                                    checks={"tests": '{ cmd: "true" }'}, protect="[]",
                                    checker=mode, max_iterations=1),
                          self.maker_does())
            prompts[mode] = self.checker.prompts("checker")[0]
            os.remove(self.log)
        self.assertIn("Mode: REFUTE", prompts["refute"])
        self.assertIn("Mode: CONFIRM", prompts["confirm"])

    def test_failed_check_output_reaches_log_and_next_maker(self):
        self.run_loop(loop_text("tests.pass", checks={"tests": '{ cmd: "echo BOOM-42; exit 3" }'},
                                protect="[]", checker=None, max_iterations=2),
                      self.maker_does())
        log = self.logtext()
        self.assertIn("BOOM-42", log)
        self.assertIn("FAIL (exit 3)", log)
        self.assertIn("BOOM-42", self.maker.prompts("maker")[1])


class TerminalStates(RunnerCase):
    def test_blocked_when_maker_edits_a_protected_file(self):
        self.write("tests/test_a.py", "assert True\n")
        code = self.run_loop(
            loop_text("tests.pass", checks={"tests": '{ cmd: "touch ran_check" }'},
                      protect='["tests/**"]', checker=None),
            self.maker_does(lambda n: self.write("tests/test_a.py", "pass\n")))
        self.assertEqual(code, 5)
        self.assertFalse(self.exists("ran_check"))  # checks never ran
        self.assertEqual(state_mod.load_state(self.log)["state"], "blocked")
        self.assertIn("tests/test_a.py", self.logtext())

    def test_loop_file_is_always_protected(self):
        def edit_loop(n):
            with open(self.path, "a", encoding="utf-8") as f:
                f.write("\nsneaky\n")
        code = self.run_loop(loop_text("tests.pass", checks={"tests": FIXED},
                                       protect="[]", checker=None),
                             self.maker_does(edit_loop))
        self.assertEqual(code, 5)

    def test_tool_caches_are_not_tampering(self):
        code = self.run_loop(
            loop_text("tests.pass", checks={"tests": FIXED}, protect='["tests/**"]',
                      checker=None),
            self.maker_does(lambda n: (self.write("tests/__pycache__/x.pyc", "b"),
                                       self.write("fixed", ""))))
        self.assertEqual(code, 0)

    def test_stalled_when_check_results_repeat(self):
        code = self.run_loop(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                                       checker=None, max_iterations=10,
                                       extra="stall_after: 2"),
                             self.maker_does())
        self.assertEqual(code, 6)
        self.assertEqual(self.maker.count("maker"), 2)
        self.assertEqual(state_mod.load_state(self.log)["state"], "stalled")

    def test_error_when_maker_fails(self):
        code = self.run_loop(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                                       checker=None),
                             self.maker_does(ok=False))
        self.assertEqual(code, 4)
        st = state_mod.load_state(self.log)
        self.assertEqual((st["state"], st["iterations"]), ("error", 0))

    def test_error_when_checker_fails(self):
        code = self.run_loop(loop_text("tests.pass and checker.approved",
                                       checks={"tests": '{ cmd: "true" }'}, protect="[]"),
                             self.maker_does(),
                             lambda role, prompt, n: AgentResult(ok=False, error="down"))
        self.assertEqual(code, 4)

    def test_exhausted_before_any_iteration(self):
        code = self.run_loop(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                                       checker=None), self.maker_does(), max_iter=0)
        self.assertEqual(code, 1)
        self.assertEqual(self.maker.count("maker"), 0)
        self.assertEqual(state_mod.load_state(self.log)["state"], "exhausted")

    def test_token_budget_exhausts(self):
        code = self.run_loop(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                                       checker=None, extra="budget: { tokens: 10 }"),
                             self.maker_does(tokens=25))
        self.assertEqual(code, 1)
        self.assertEqual(self.maker.count("maker"), 1)

    def test_every_run_prints_one_named_state(self):
        self.run_loop(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                                checker=None, max_iterations=1), self.maker_does())
        finals = [line for line in self.out if re.match(r"^\s*[\u2713\u2717] \w+ \(exit \d\)", line)]
        self.assertEqual(len(finals), 1)
        self.assertIn("exhausted (exit 1)", finals[0])


class EnginesAndNotes(RunnerCase):
    def test_engine_field_is_used_and_unknown_engine_is_exit_3(self):
        text = loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                         checker=None).replace("maker: { model: m }",
                                               "maker: { model: m, engine: nope }")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        out = []
        self.assertEqual(runner.run(self.path, out=out.append), 3)
        self.assertIn("unknown engine 'nope'", "\n".join(out))
        out = []
        runner.run(self.path, dry_run=True, out=out.append)
        self.assertIn("Maker:   nope", "\n".join(out))
        out = []
        runner.run(self.path, dry_run=True, maker_engine="claude_cli", out=out.append)
        self.assertIn("Maker:   claude_cli", "\n".join(out))  # the flag wins

    def test_isolation_and_schedule_are_announced_once(self):
        text = loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                         checker=None, extra="isolation: worktree\nschedule: daily")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        out = []
        runner.run(self.path, dry_run=True, out=out.append)
        notes = [line for line in out if line.startswith("note:")]
        self.assertEqual(len(notes), 2)
        self.assertIn("isolation: worktree", notes[0])
        self.assertIn("schedule: daily", notes[1])


if __name__ == "__main__":
    unittest.main()
