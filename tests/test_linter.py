"""Tests for the SLAC linter. Runs under plain `unittest` (zero deps) or pytest.

    python3 -m unittest discover -s tests        # from the repo root
    pytest                                        # if pytest is installed
"""

import os
import sys
import unittest

# Make the package importable without installing it.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from slac.linter import lint_text, load_schema, analyze_until  # noqa: E402

SCHEMA = load_schema()
EXAMPLES = os.path.join(ROOT, "examples")


def names(diags):
    return [d.name for d in diags]


class ExamplesLintClean(unittest.TestCase):
    def test_all_examples_pass_strict(self):
        for fn in sorted(os.listdir(EXAMPLES)):
            if not fn.endswith(".slac.md"):
                continue
            with open(os.path.join(EXAMPLES, fn), encoding="utf-8") as f:
                diags = lint_text(f.read(), SCHEMA)
            self.assertEqual(diags, [], "%s should lint clean, got %s" % (fn, names(diags)))


BROKEN = """\
---
type: slac.loop
loop: BadName
untill: ci.green
context: "should be a list"
agents:
  maker:
    model: opus
isolation: docker
---
No goal heading here.
"""

RISKY = """\
---
type: slac.loop
loop: risky
until: mystery.signal and ci.green
context:
  - cmd: gh pr checks
agents:
  maker:
    model: opus
---
# Goal
Do a thing with no checker, state, boundaries, or cap.
"""

GOOD = """\
---
type: slac.loop
loop: good_loop
until: tests.pass and ci.green and consecutive_green >= 2
context:
  - signal: ci
checks:
  tests: { cmd: pytest -q }
protect: ["tests/**"]
agents:
  maker: { model: opus, engine: claude_cli }
  checker: { model: opus, mode: refute }
state: ./log.md
boundaries:
  never: [commit secrets]
max_iterations: 10
---
# Goal
A fully specified loop.
"""

# A complete v0.0.1 loop: still valid, but every fact comes from a model.
V001 = """\
---
type: slac.loop
loop: old_loop
until: ci.green and consecutive_green >= 2
context:
  - signal: ci
agents:
  maker: { model: opus }
  checker: { model: opus, mode: refute }
state: ./log.md
boundaries:
  never: [commit secrets]
max_iterations: 10
---
# Goal
A v0.0.1 loop.
"""


def loop(until, checks="  tests: { cmd: pytest -q }\n", protect='["tests/**"]',
         checker="  checker: { model: opus }\n", context="  - signal: ci\n"):
    return ("---\ntype: slac.loop\nloop: x\nuntil: %s\ncontext:\n%s"
            "%sagents:\n  maker: { model: opus }\n%sstate: ./log.md\n"
            "boundaries:\n  never: [a]\nmax_iterations: 3\n%s---\n# Goal\nG.\n"
            % (until, context, "checks:\n" + checks if checks else "", checker,
               "protect: %s\n" % protect if protect else ""))


class BrokenFileHalts(unittest.TestCase):
    def setUp(self):
        self.diags = lint_text(BROKEN, SCHEMA)
        self.names = names(self.diags)

    def test_all_errors(self):
        self.assertTrue(all(d.severity == "error" for d in self.diags))

    def test_missing_until(self):
        self.assertIn("MissingFieldError", self.names)

    def test_typo_is_unknown_field_with_suggestion(self):
        unknown = [d for d in self.diags if d.name == "UnknownFieldError"]
        self.assertTrue(unknown)
        self.assertIn("until", unknown[0].message)  # "did you mean 'until'?"

    def test_bad_loop_name_and_enum(self):
        self.assertIn("ValueError", self.names)

    def test_context_wrong_type(self):
        self.assertIn("TypeError", self.names)

    def test_typo_fixsafety_is_safe(self):
        unknown = [d for d in self.diags if d.name == "UnknownFieldError"][0]
        self.assertEqual(unknown.fix_safety, "safe")


class RiskyFileWarns(unittest.TestCase):
    def setUp(self):
        self.diags = lint_text(RISKY, SCHEMA)
        self.names = names(self.diags)

    def test_no_errors(self):
        self.assertTrue(all(d.severity == "warning" for d in self.diags))

    def test_expected_warnings_present(self):
        for expected in ["NoCheckerWarning", "NoStateWarning",
                         "NoBoundaryWarning", "RunawayWarning",
                         "UnreachableStopWarning"]:
            self.assertIn(expected, self.names)

    def test_unreachable_names_the_signals(self):
        unreach = [d for d in self.diags if d.name == "UnreachableStopWarning"]
        joined = " ".join(d.message for d in unreach)
        self.assertIn("mystery", joined)
        self.assertIn("ci", joined)


class GoodFileClean(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(names(lint_text(GOOD, SCHEMA)), [])

    def test_v001_loop_still_valid_with_no_checks_warning(self):
        diags = lint_text(V001, SCHEMA)
        self.assertEqual(names(diags), ["NoChecksWarning"])
        self.assertEqual(diags[0].severity, "warning")
        self.assertEqual(diags[0].fix_safety, "needs-human")


class ChecksDiagnostics(unittest.TestCase):
    def lint(self, text):
        return names(lint_text(text, SCHEMA))

    def test_signal_attribute_error(self):
        diags = lint_text(loop("tests.passed and ci.green"), SCHEMA)
        err = [d for d in diags if d.name == "SignalAttributeError"]
        self.assertEqual(len(err), 1)
        self.assertEqual(err[0].severity, "error")
        self.assertIn("tests.pass", err[0].message)  # did you mean
        for until in ("tests and ci.green", "tests.pass.x and ci.green",
                      "tests.pass and checker.verdict", "tests.pass and iteration.x"):
            self.assertIn("SignalAttributeError", self.lint(loop(until)), until)

    def test_check_fields_are_fine(self):
        self.assertEqual(self.lint(loop(
            "tests.pass and tests.exit == 0 and not tests.timed_out and ci.green")), [])

    def test_no_checks_warning_for_prose_without_checks(self):
        self.assertIn("NoChecksWarning", self.lint(loop("it works", checks=None,
                                                        protect=None)))
        self.assertNotIn("NoChecksWarning", self.lint(loop("it works")))

    def test_unused_checker_warning(self):
        self.assertIn("UnusedCheckerWarning",
                      self.lint(loop("tests.pass and consecutive_green >= 2")))
        self.assertNotIn("UnusedCheckerWarning",
                         self.lint(loop("tests.pass and checker.approved")))
        self.assertNotIn("UnusedCheckerWarning", self.lint(loop("tests.pass", checker="")))

    def test_no_protect_warning(self):
        self.assertIn("NoProtectWarning", self.lint(loop("tests.pass and ci.green",
                                                         protect=None)))

    def test_checker_approved_needs_a_checker(self):
        diags = self.lint(loop("tests.pass and checker.approved", checker=""))
        self.assertIn("UnreachableStopWarning", diags)

    def test_check_name_collisions_are_value_errors(self):
        for name in ("ci", "iteration", "checker", "and"):
            text = loop("tests.pass and ci.green",
                        checks="  tests: { cmd: x }\n  %s: { cmd: y }\n" % name)
            self.assertIn("ValueError", self.lint(text), name)

    def test_check_name_pattern_and_fields(self):
        self.assertIn("ValueError", self.lint(loop(
            "tests.pass", checks="  Bad-Name: { cmd: x }\n")))
        self.assertIn("UnknownFieldError", self.lint(loop(
            "tests.pass", checks="  tests: { cmd: x, retries: 2 }\n")))
        self.assertIn("MissingFieldError", self.lint(loop(
            "tests.pass", checks="  tests: { pass: exit == 0 }\n")))
        self.assertIn("ValueError", self.lint(loop(
            "tests.pass", checks="  tests: { cmd: x, pass: tests.exit == 0 }\n")))
        self.assertIn("ValueError", self.lint(loop(
            "tests.pass", checks="  tests: { cmd: x, timeout: 0 }\n")))

    def test_protect_must_stay_inside_the_loop_directory(self):
        self.assertIn("ValueError", self.lint(loop("tests.pass and ci.green",
                                                   protect='["../x/**"]')))

    def test_stall_after_minimum(self):
        text = loop("tests.pass and ci.green").replace("max_iterations: 3",
                                                       "max_iterations: 3\nstall_after: 1")
        self.assertIn("ValueError", self.lint(text))


class DiagnosticsAreDocumented(unittest.TestCase):
    def test_every_name_has_fixsafety_explain_and_rules_entry(self):
        from slac.cli import DIAGNOSTICS
        from slac.linter import DEFAULT_FIXSAFETY, ERROR_NAMES, WARNING_NAMES
        all_names = ERROR_NAMES | WARNING_NAMES
        self.assertEqual(set(DEFAULT_FIXSAFETY), all_names)
        self.assertEqual(set(DIAGNOSTICS), all_names)
        with open(os.path.join(ROOT, "linter", "rules.md"), encoding="utf-8") as f:
            rules = f.read()
        for name in all_names:
            self.assertIn("### `%s`" % name, rules, name)


class UntilGrammar(unittest.TestCase):
    def test_expression_collects_roots(self):
        is_expr, roots = analyze_until("ci.green and tests.passed == tests.total")
        self.assertTrue(is_expr)
        self.assertEqual(roots, {"ci", "tests"})

    def test_prose_is_not_expression(self):
        is_expr, _ = analyze_until("CI is green twice in a row")
        self.assertFalse(is_expr)

    def test_function_calls_rejected_as_prose(self):
        # A call is forbidden in the whitelist, so it is treated as prose.
        is_expr, _ = analyze_until("len(failures) == 0")
        self.assertFalse(is_expr)


if __name__ == "__main__":
    unittest.main()
