"""The three-valued `until` interpreter (Kleene logic, no eval)."""

import itertools
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from slac.until import UNKNOWN, analyze, evaluate, parse, paths, references, unresolved  # noqa: E402

T, F, U = True, False, UNKNOWN


def ev(expr, signals):
    return evaluate(parse(expr), signals)


def env(x, y):
    sig = {}
    if x is not U:
        sig["x"] = x
    if y is not U:
        sig["y"] = y
    return sig


class KleeneTruthTables(unittest.TestCase):
    AND = {(T, T): T, (T, F): F, (T, U): U, (F, T): F, (F, F): F, (F, U): F,
           (U, T): U, (U, F): F, (U, U): U}
    OR = {(T, T): T, (T, F): T, (T, U): T, (F, T): T, (F, F): F, (F, U): U,
          (U, T): T, (U, F): U, (U, U): U}

    def test_and(self):
        for (x, y), want in self.AND.items():
            self.assertIs(ev("x and y", env(x, y)), want, (x, y))

    def test_or(self):
        for (x, y), want in self.OR.items():
            self.assertIs(ev("x or y", env(x, y)), want, (x, y))

    def test_not(self):
        self.assertIs(ev("not x", {"x": True}), F)
        self.assertIs(ev("not x", {"x": False}), T)
        self.assertIs(ev("not x", {}), U)

    def test_false_dominates_regardless_of_order(self):
        for order in itertools.permutations(["x", "y", "z"]):
            expr = " and ".join(order)
            self.assertIs(ev(expr, {"y": False}), F, expr)


class Comparisons(unittest.TestCase):
    def test_with_unknown_is_unknown(self):
        self.assertIs(ev("n >= 2", {}), U)
        self.assertIs(ev("n == m", {"n": 1}), U)

    def test_different_kinds_are_unknown(self):
        self.assertIs(ev("n >= 1", {"n": "5"}), U)
        self.assertIs(ev("n == 1", {"n": True}), U)  # bool is not a number here
        self.assertIs(ev("n == 'x'", {"n": 1}), U)

    def test_same_kinds_compare(self):
        self.assertIs(ev("n >= 1", {"n": 5}), T)
        self.assertIs(ev("n == 1.0", {"n": 1}), T)
        self.assertIs(ev("s != 'a'", {"s": "b"}), T)
        self.assertIs(ev("x == None", {"x": None}), T)

    def test_chained(self):
        self.assertIs(ev("0 < n < 10", {"n": 5}), T)
        self.assertIs(ev("0 < n < 10", {"n": 50}), F)
        self.assertIs(ev("10 < n < m", {"n": 5}), F)  # False dominates the UNKNOWN

    def test_ordering_bools_is_unknown(self):
        self.assertIs(ev("x < y", {"x": False, "y": True}), U)


class TruthValues(unittest.TestCase):
    def test_only_real_bools_are_truth_values(self):
        for value in ("false", "yes", 1, 0, None, {"k": 1}, [True]):
            self.assertIs(ev("x", {"x": value}), U, value)

    def test_unknown_has_no_python_truth_value(self):
        with self.assertRaises(TypeError):
            bool(UNKNOWN)


class Grammar(unittest.TestCase):
    def test_pass_keyword_attribute(self):
        tree = parse("tests.pass and lint.pass")
        self.assertIsNotNone(tree)
        self.assertEqual(references(tree), [("tests", ("pass",)), ("lint", ("pass",))])
        self.assertIs(evaluate(tree, {"tests": {"pass": True}, "lint": {"pass": True}}), T)

    def test_keyword_inside_a_string_is_left_alone(self):
        self.assertEqual(paths("a.pass == 'x.pass'"), {"a.pass"})
        self.assertIs(ev("a.name == 'b.pass'", {"a": {"name": "b.pass"}}), T)

    def test_prose_and_forbidden_syntax(self):
        for text in ("CI is green twice in a row", "it's done", "len(x) == 0",
                     "x[0]", "x.__class__", "__import__", "lambda: 1", "x if y else z",
                     "-1 < x", "", "a.slac_kw_pass"):
            self.assertIsNone(parse(text), text)

    def test_analyze_roots(self):
        self.assertEqual(analyze("ci.green and tests.passed >= 1"), (True, {"ci", "tests"}))
        self.assertEqual(analyze("not done"), (True, {"done"}))

    def test_unresolved_paths(self):
        tree = parse("a.b and c and d.e")
        self.assertEqual(unresolved(tree, {"a": {"b": True}, "d": 1}), ["c", "d.e"])


if __name__ == "__main__":
    unittest.main()
