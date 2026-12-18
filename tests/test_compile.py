"""`slac compile`: the json, claude-code and codex targets, and their loss reports."""

import contextlib
import glob
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from slac import cli, compiler, ir  # noqa: E402
from slac.targets import claude_code, codex  # noqa: E402
from test_runner import FIXED, loop_text  # noqa: E402

EXAMPLES = sorted(glob.glob(os.path.join(ROOT, "examples", "*.slac.md")))
PR = os.path.join(ROOT, "examples", "pr_babysitter.slac.md")


def compile_(path, target, output=None):
    out, err = [], []
    code = compiler.compile_file(path, target, output=output, out=out.append,
                                 err=err.append)
    return code, "".join(out), "\n".join(err)


class TempLoop(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "t.slac.md")

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        return self.path


class EveryTarget(unittest.TestCase):
    def test_every_example_compiles_to_every_target(self):
        for path in EXAMPLES:
            for target in compiler.TARGETS:
                with self.subTest(example=os.path.basename(path), target=target):
                    code, out, err = compile_(path, target)
                    self.assertEqual(code, 0, err)
                    self.assertTrue(out.strip())
                    if target != "json":
                        self.assertIn("LOSS REPORT", out)

    def test_lint_errors_are_refused_like_slac_run(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "broken.slac.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("---\ntype: slac.loop\nloop: broken\ncontext: nope\n---\nNo goal.\n")
        for target in compiler.TARGETS:
            code, out, err = compile_(path, target)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("Refusing to compile", err)

    def test_cli_entry_point(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        out = os.path.join(d, "plan.json")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["compile", PR, "--target", "json", "-o", out]), 0)
            with self.assertRaises(SystemExit):  # argparse rejects an unknown target
                cli.main(["compile", PR, "--target", "nope"])
        self.assertIn("invalid choice: 'nope'", err.getvalue())
        with open(out, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["schema"], "slac.plan/1")


class JsonTarget(TempLoop):
    def test_json_is_the_plan_plus_its_analysis(self):
        code, out, _ = compile_(PR, "json")
        data = json.loads(out)
        self.assertEqual(ir.Plan.from_dict(data), ir.lower(PR))
        self.assertEqual(data["analysis"]["model_calls"]["worst"]["total"], 40)

    def test_warnings_go_to_stderr_so_stdout_stays_json(self):
        self.write(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                             checker=None))
        code, out, err = compile_(self.path, "json")
        self.assertEqual(code, 0)
        json.loads(out)
        self.assertIn("NoCheckerWarning", err)


class ClaudeCodeTarget(TempLoop):
    def test_condition_is_built_from_printed_check_lines(self):
        plan = ir.lower(PR)
        cond = claude_code.goal_condition(plan)
        self.assertLessEqual(len(cond), claude_code.CONDITION_LIMIT)
        self.assertNotIn("\n", cond)
        self.assertIn("`%s`" % plan.until.expression, cond)
        self.assertIn("`tests.pass`: the latest `SLAC-CHECK tests` line satisfies "
                      "`exit == 0`", cond)
        self.assertIn("`api.unchanged`: judged from the transcript", cond)
        self.assertTrue(cond.endswith("Or stop after 20 turns."))
        maker = claude_code.maker_prompt(plan)
        self.assertIn("SLAC-CHECK <name> exit=<code> timed_out=<true|false>", maker)
        self.assertIn("`pytest -q`", maker)
        self.assertIn("- tests/**", maker)

    def test_loss_report_names_what_goal_cannot_enforce(self):
        _, out, _ = compile_(PR, "claude-code")
        for needle in ("WEAKENED  checks:", "WEAKENED  checker:",
                       "WEAKENED  max_iterations=20:", "LOST      budget tokens=500000",
                       "LOST      protect:", "LOST      stall_after=3",
                       "LOST      terminal states"):
            self.assertIn(needle, out)
        self.assertIn('exec claude -p "/goal $(goal)" --permission-mode auto', out)
        self.assertIn("Requires Claude Code v2.1.139+", out)
        self.assertIn("Unverified: --append-system-prompt", out)

    def test_over_4000_characters_is_an_error_not_a_truncation(self):
        long = "x " * 2100
        self.write(loop_text("tests.pass and checker.approved", checks={"tests": FIXED},
                             protect="[]").replace(
            "checker: { model: c, mode: refute }",
            "checker: { model: c, mode: refute, instructions: \"%s\" }" % long))
        code, out, err = compile_(self.path, "claude-code")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Claude Code allows 4,000", err)

    def test_prose_until_and_no_cap(self):
        text = loop_text("the feature works end to end", checks={"tests": FIXED},
                         protect="[]").replace("max_iterations: 5",
                                               "budget: { minutes: 30 }")
        self.write(text)
        cond = claude_code.goal_condition(ir.lower(self.path))
        self.assertIn("`tests.pass and checker.approved`", cond)
        self.assertIn("this holds: the feature works end to end", cond)
        self.assertNotIn("Or stop after", cond)
        _, out, _ = compile_(self.path, "claude-code")
        self.assertIn("the compiled goal has no cap at all", out)
        self.assertIn("LOST      budget minutes=30", out)

    def test_model_signals_without_a_checker_are_reported(self):
        self.write(loop_text("tests.pass and api.ok", checks={"tests": FIXED},
                             protect="[]", checker=None, signals=["api"]))
        _, out, _ = compile_(self.path, "claude-code")
        self.assertIn("CHANGED   model-reported signals", out)

    def test_the_script_hands_claude_exactly_the_prompt_and_condition(self):
        sh = shutil.which("sh")
        if not sh:
            self.skipTest("no sh")
        fakebin = os.path.join(self.dir, "bin")
        os.makedirs(fakebin)
        argv_file = os.path.join(self.dir, "argv.json")
        fake = os.path.join(fakebin, "claude")
        with open(fake, "w", encoding="utf-8") as f:
            f.write("#!%s\nimport json, sys\nwith open(%r, 'w') as f:\n"
                    "    json.dump(sys.argv[1:], f)\n" % (sys.executable, argv_file))
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        path = os.pathsep.join([fakebin, "/usr/bin", "/bin"])
        # Never let a real `claude` run: only go on if the fake is the one found.
        if shutil.which("claude", path=path) != fake:
            self.skipTest("a real `claude` would be found first")
        script = os.path.join(self.dir, "goal.sh")
        self.assertEqual(compile_(PR, "claude-code", output=script)[0], 0)
        subprocess.run([sh, script], env={"PATH": path}, stdin=subprocess.DEVNULL,
                       check=True, timeout=30)
        with open(argv_file, encoding="utf-8") as f:
            argv = json.load(f)
        plan = ir.lower(PR)
        self.assertEqual(argv, ["-p", "/goal " + claude_code.goal_condition(plan),
                                "--permission-mode", "auto", "--append-system-prompt",
                                claude_code.maker_prompt(plan)])


class CodexTarget(TempLoop):
    def test_objective_writes_verification_into_the_goal(self):
        plan = ir.lower(PR)
        obj = codex.objective(plan)
        self.assertNotIn("\n", obj)
        self.assertIn("Mark this goal complete only when `%s` holds, verified by the "
                      "SLAC-CHECK lines of your latest round" % plan.until.expression, obj)
        self.assertIn("review your own work as a separate reviewer would", obj)
        self.assertIn("If it is not complete after 20 turns, stop and summarise.", obj)

    def test_unverified_claims_are_labelled(self):
        _, out, _ = compile_(PR, "codex")
        self.assertIn("/goal Get this pull request", out)
        self.assertIn("Requires Codex 0.128.0+", out)
        self.assertIn("UNVERIFIED: how a goal's budget is set, and whether it is "
                      "counted in", out)
        self.assertIn("UNVERIFIED (not in the official cookbook", out)
        self.assertIn("LOST      separate checker:", out)
        self.assertIn("WEAKENED  budget tokens=500000", out)
        self.assertNotIn("codex exec ", out.replace("`codex exec`", ""))

    def test_no_budget_means_no_budget_section(self):
        self.write(loop_text("tests.pass", checks={"tests": FIXED}, protect="[]",
                             checker=None))
        _, out, _ = compile_(self.path, "codex")
        self.assertNotIn("Budget:", out)
        self.assertNotIn("LOST      separate checker", out)


if __name__ == "__main__":
    unittest.main()
