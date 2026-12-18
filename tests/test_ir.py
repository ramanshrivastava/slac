"""The typed plan (ir.py): lowering, JSON round-trip, and the runner interpreting it."""

import glob
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from slac import ir, runner  # noqa: E402
from test_runner import FIXED, Fake, approve, loop_text  # noqa: E402

EXAMPLES = sorted(glob.glob(os.path.join(ROOT, "examples", "*.slac.md")))


class TempLoop(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "t.slac.md")

    def lower(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        return ir.lower(self.path)


class Lowering(TempLoop):
    def test_steps_are_typed_and_ordered(self):
        plan = ir.lower(os.path.join(ROOT, "examples", "pr_babysitter.slac.md"))
        self.assertEqual([(s.id, s.kind) for s in plan.steps],
                         [("context", ir.EXECUTE), ("maker", ir.GENERATE),
                          ("checks", ir.EXECUTE), ("checker", ir.DECIDE)])
        self.assertEqual(plan.checker.reports, ["api.unchanged"])
        self.assertEqual([c.name for c in plan.checks], ["tests", "lint", "ci"])
        self.assertEqual(plan.terminal_states, runner.TERMINAL_STATES)
        self.assertEqual(plan.protected[-1], "pr_babysitter.slac.md")

    def test_no_checker_means_no_decide_step(self):
        plan = self.lower(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                                    checker=None))
        self.assertEqual([s.kind for s in plan.steps],
                         [ir.EXECUTE, ir.GENERATE, ir.EXECUTE])
        self.assertIsNone(plan.checker)

    def test_prose_until_lowers_to_checks_and_verdict(self):
        plan = self.lower(loop_text("the feature works end to end",
                                    checks={"tests": FIXED, "lint": FIXED}, protect="[]"))
        self.assertEqual(plan.until.form, "prose")
        self.assertEqual(plan.until.expression,
                         "tests.pass and lint.pass and checker.approved")
        self.assertEqual(plan.until.source, "the feature works end to end")

    def test_signals_say_who_owns_them(self):
        plan = self.lower(loop_text("tests.pass and api.ok and checker.approved "
                                    "and consecutive_green >= 2",
                                    checks={"tests": FIXED}, protect="[]",
                                    signals=["api"]))
        owners = {s.path: (s.owner, s.source) for s in plan.signals}
        self.assertEqual(owners, {
            "tests.pass": ("engine", "check tests"),
            "consecutive_green": ("engine", "counter"),
            "api.ok": ("model", "reported by the checker"),
            "checker.approved": ("model", "checker verdict"),
        })

    def test_signal_items_are_declarations_not_context_sources(self):
        plan = self.lower(loop_text("tests.pass and api.ok", checks={"tests": FIXED},
                                    protect="[]", signals=["api"]))
        self.assertEqual(plan.context, [{"cmd": "cat note.txt"}])

    def test_no_cap_gets_the_backstop_and_a_budget_does_not(self):
        text = loop_text("tests.pass", checks={"tests": FIXED}, protect="[]", checker=None)
        plan = self.lower(text.replace("max_iterations: 5\n", ""))
        self.assertEqual((plan.caps.max_iterations, plan.caps.backstop),
                         (ir.BACKSTOP_ITERATIONS, True))
        plan = self.lower(text.replace("max_iterations: 5", "budget: { tokens: 10 }"))
        self.assertEqual((plan.caps.max_iterations, plan.caps.budget_tokens), (None, 10))

    def test_with_max_iterations_replaces_the_cap(self):
        plan = ir.with_max_iterations(ir.lower(EXAMPLES[0]), 0)
        self.assertEqual((plan.caps.max_iterations, plan.caps.backstop), (0, False))


class Serialisation(unittest.TestCase):
    def test_every_example_round_trips(self):
        for path in EXAMPLES:
            with self.subTest(path=os.path.basename(path)):
                plan = ir.lower(path)
                text = ir.to_json(plan)
                back = ir.from_json(text)
                self.assertEqual(back, plan)
                self.assertEqual(ir.to_json(back), text)
                self.assertEqual(back.until.condition is not None, True)

    def test_document_is_tagged_and_plain_json(self):
        data = json.loads(ir.to_json(ir.lower(EXAMPLES[0])))
        self.assertEqual(data["schema"], "slac.plan/1")
        self.assertEqual([s["kind"] for s in data["steps"]],
                         ["EXECUTE", "GENERATE", "EXECUTE", "DECIDE"])

    def test_until_tree_is_carried(self):
        data = ir.lower(os.path.join(ROOT, "examples", "flaky_hunter.slac.md")).to_dict()
        self.assertEqual(data["until"]["tree"], {"and": [
            {"signal": "stress.pass"}, {"signal": "checker.approved"},
            {"cmp": [{"signal": "consecutive_green"}, ">=", {"const": 2}]}]})

    def test_derived_keys_are_not_read_back(self):
        data = ir.lower(EXAMPLES[0]).to_dict()
        data["until"]["tree"] = "garbage"
        data["analysis"] = {"anything": 1}
        self.assertEqual(ir.Plan.from_dict(data), ir.lower(EXAMPLES[0]))

    def test_other_schema_is_refused(self):
        data = ir.lower(EXAMPLES[0]).to_dict()
        data["schema"] = "slac.plan/2"
        with self.assertRaises(ValueError):
            ir.Plan.from_dict(data)
        data["schema"] = "slac.plan/1"
        data["steps"].append({"id": "deploy", "kind": "EXECUTE"})
        with self.assertRaises(ValueError):
            ir.Plan.from_dict(data)


class RunnerInterpretsThePlan(TempLoop):
    """`slac run` follows the plan it is given, not the file the plan came from."""

    def execute(self, plan, maker, checker=None):
        self.maker, self.checker, out = Fake(maker), Fake(checker or (
            lambda role, prompt, n: approve())), []
        run = runner._Run(plan, self.maker, self.checker, "fake", "fake", "default",
                          out.append)
        return run.execute(), run

    def test_a_plan_without_its_decide_step_never_calls_the_checker(self):
        plan = self.lower(loop_text("tests.pass and checker.approved",
                                    checks={"tests": '{ cmd: "true" }'}, protect="[]",
                                    max_iterations=2))
        plan.steps = [s for s in plan.steps if s.kind != ir.DECIDE]
        state, run = self.execute(plan, lambda role, prompt, n: approve())
        self.assertEqual(state, "exhausted")  # checker.approved stays UNKNOWN
        self.assertEqual(run.calls["checker"], 0)
        self.assertEqual(self.checker.count("checker"), 0)

    def test_a_plan_read_back_from_json_runs_the_same(self):
        plan = self.lower(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                                    checker=None))
        plan = ir.from_json(ir.to_json(plan))

        def fix(role, prompt, n):
            open(os.path.join(self.dir, "fixed"), "w").close()
            return approve()
        state, run = self.execute(plan, fix)
        self.assertEqual((state, run.calls["maker"]), ("done", 1))

    def test_the_plan_cap_is_the_run_cap(self):
        plan = ir.with_max_iterations(
            self.lower(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                                 checker=None, max_iterations=9)), 2)
        state, run = self.execute(plan, lambda role, prompt, n: approve())
        self.assertEqual((state, run.calls["maker"]), ("exhausted", 2))


if __name__ == "__main__":
    unittest.main()
