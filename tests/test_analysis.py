"""Static analysis: model-call bounds, signal ownership, and the bounds held by real runs."""

import itertools
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from slac import analysis, ir, runner  # noqa: E402
from slac.backends.base import AgentResult  # noqa: E402
from test_runner import FIXED, Fake, approve, loop_text  # noqa: E402


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "t.slac.md")

    def plan(self, until, checks=None, checker="refute", signals=(), max_iterations=5,
             extra=""):
        text = loop_text(until, checks=checks, protect="[]", checker=checker,
                         signals=signals, max_iterations=max_iterations or 1, extra=extra)
        if max_iterations is None:
            text = text.replace("max_iterations: 1\n", "")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        return ir.lower(self.path)

    def calls(self, plan):
        return analysis.analyze(plan)["model_calls"]


class Bounds(Case):
    def test_pr_babysitter(self):
        plan = ir.lower(os.path.join(ROOT, "examples", "pr_babysitter.slac.md"))
        a = analysis.analyze(plan)
        self.assertEqual(a["model_calls"]["worst"],
                         {"iterations": 20, "maker": 20, "checker": 20, "total": 40})
        # Two green iterations (consecutive_green >= 2), each needing the checker
        # for api.unchanged.
        self.assertEqual(a["model_calls"]["best"],
                         {"iterations": 2, "maker": 2, "checker": 2, "total": 4})
        self.assertEqual(a["signals"]["model"], ["api.unchanged"])
        self.assertEqual(a["no_model_steps"], ["context", "checks"])

    def test_checks_alone_make_the_checker_unreachable(self):
        plan = self.plan("tests.pass and consecutive_green >= 2", checks={"tests": FIXED})
        a = analysis.analyze(plan)
        self.assertFalse(analysis.checker_reachable(plan))
        self.assertEqual(a["model_calls"]["worst"]["total"], 5)
        self.assertEqual(a["model_calls"]["best"]["total"], 2)
        self.assertEqual(a["no_model_steps"], ["context", "checks", "checker"])
        self.assertIn("never called", a["checker"])

    def test_a_type_mismatch_keeps_the_checker_reachable(self):
        # `"0"` is a string, `exit` a number: the comparison is UNKNOWN, so the
        # runner does call the checker. The bound must say so.
        plan = self.plan('tests.exit == "0"', checks={"tests": FIXED})
        self.assertTrue(analysis.checker_reachable(plan))
        self.assertIsNone(self.calls(plan)["best"])  # never `done`

    def test_one_check_or_a_model_signal(self):
        plan = self.plan("tests.pass or api.ok", checks={"tests": FIXED}, signals=["api"])
        calls = self.calls(plan)
        self.assertEqual(calls["per_iteration"], {"maker": 1, "checker": 1})
        self.assertEqual(calls["best"]["total"], 1)  # tests pass: no checker needed

    def test_prose_until(self):
        plan = self.plan("the feature works", checks={"tests": FIXED})
        self.assertEqual(self.calls(plan)["best"]["total"], 2)
        plan = self.plan("the feature works", checker=None)
        self.assertIsNone(self.calls(plan)["best"])  # nobody can say done

    def test_iteration_floor_and_unreachable_done(self):
        plan = self.plan("tests.pass and iteration >= 3", checks={"tests": FIXED},
                         checker=None)
        self.assertEqual(self.calls(plan)["best"]["iterations"], 3)
        plan = self.plan("iteration > 30", checker=None, max_iterations=20)
        self.assertIsNone(self.calls(plan)["best"])
        lines = analysis.summary_lines(plan, analysis.analyze(plan))
        self.assertIn("unreachable within 20 iterations", lines[0])

    def test_unbounded_without_an_iteration_cap(self):
        plan = self.plan("tests.pass", checks={"tests": FIXED}, max_iterations=None,
                         extra="budget: { tokens: 100 }")
        self.assertEqual(self.calls(plan)["worst"], "unbounded")
        lines = analysis.summary_lines(plan, analysis.analyze(plan))
        self.assertIn("unbounded", lines[1])

    def test_no_cap_at_all_is_the_backstop(self):
        plan = self.plan("tests.pass", checks={"tests": FIXED}, checker=None,
                         max_iterations=None)
        self.assertEqual(self.calls(plan)["worst"]["total"], ir.BACKSTOP_ITERATIONS)


class AbstractEvaluation(unittest.TestCase):
    def truths(self, expr, env, default=(analysis.ANY_VALUE,)):
        from slac import until
        return analysis.truths(until.parse(expr), env, list(default))

    def test_kleene_sets(self):
        anyb = {"a": [True, False], "n": [analysis.ANY_NUMBER]}
        self.assertEqual(self.truths("a and m", anyb, [ir_unknown()]), {"F", "U"})
        self.assertEqual(self.truths("a or m", anyb, [ir_unknown()]), {"T", "U"})
        self.assertEqual(self.truths("n >= 2", anyb), {"T", "F"})
        self.assertEqual(self.truths("n", anyb), {"U"})            # a number is no truth value
        self.assertEqual(self.truths("n == True", anyb), {"U"})    # number vs bool
        self.assertEqual(self.truths("not a", anyb), {"T", "F"})
        self.assertEqual(self.truths("1 < n < 3", anyb), {"T", "F"})


def ir_unknown():
    from slac.until import UNKNOWN
    return UNKNOWN


class RealRunsStayWithinTheStaticBounds(Case):
    """Run many loops with the fake backend; `_Run.calls` never beats the analysis."""

    UNTILS = [
        ("tests.pass", (), None),
        ("tests.pass and checker.approved", (), "refute"),
        ("tests.pass and checker.approved and consecutive_green >= 2", (), "refute"),
        ("tests.pass or api.ok", ("api",), "refute"),
        ("api.ok and consecutive_green >= 2", ("api",), "confirm"),
        ("the feature works", (), "refute"),
        ("tests.exit == 0 and iteration >= 2", (), "refute"),
        ("not tests.pass or checker.approved", (), "refute"),
        ('tests.exit == "0" or checker.approved', (), "refute"),
    ]
    MAKERS = {"fixes at 1": 1, "fixes at 3": 3, "never fixes": None}
    CHECKERS = {
        "approves": lambda role, prompt, n: approve(signals={"api": {"ok": True}}),
        "rejects first": lambda role, prompt, n: approve(done=n > 1,
                                                         signals={"api": {"ok": n > 1}}),
        "garbage": lambda role, prompt, n: AgentResult(
            text="?", contract={"signals": {"api": "yes"}, "done": "yes"}),
    }

    def test_calls_never_exceed_the_worst_case(self):
        for (until, sigs, checker), (mname, fix_at), cname in itertools.product(
                self.UNTILS, self.MAKERS.items(), self.CHECKERS):
            with self.subTest(until=until, maker=mname, checker=cname):
                for leftover in ("log.md", "fixed"):
                    if os.path.exists(os.path.join(self.dir, leftover)):
                        os.remove(os.path.join(self.dir, leftover))
                plan = self.plan(until, checks={"tests": FIXED}, checker=checker,
                                 signals=sigs, max_iterations=4)
                bounds = analysis.analyze(plan)["model_calls"]

                def maker(role, prompt, n, fix_at=fix_at):
                    if fix_at is not None and n >= fix_at:
                        open(os.path.join(self.dir, "fixed"), "w").close()
                    return AgentResult(text="did %d" % n)
                maker_be, checker_be = Fake(maker), Fake(self.CHECKERS[cname])
                run = runner._Run(plan, maker_be, checker_be, "fake", "fake",
                                  "default", lambda line: None)
                state = run.execute()
                made = run.calls["maker"] + run.calls["checker"]

                self.assertEqual(run.calls["maker"], maker_be.count("maker"))
                self.assertEqual(run.calls["checker"], checker_be.count("checker"))
                self.assertLessEqual(made, bounds["worst"]["total"])
                self.assertLessEqual(run.calls["checker"], bounds["worst"]["checker"])
                if state == "done":
                    self.assertIsNotNone(bounds["best"])
                    self.assertGreaterEqual(made, bounds["best"]["total"])
                    self.assertGreaterEqual(run.calls["checker"], bounds["best"]["checker"])


if __name__ == "__main__":
    unittest.main()
