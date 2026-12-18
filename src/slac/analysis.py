"""Static analysis of a Plan: what a run can cost, before anything runs.

Model calls are the cost of a loop, so this answers, from the plan alone:

- worst case: the most model calls a run can make. Every iteration calls the
  maker once, and the checker once when `until` can still be open after the
  checks; times the iteration cap. "unbounded" when there is no iteration cap.
- best case: the fewest model calls a fresh run (no log.md yet) can need to
  end `done`; None when `done` cannot be reached within the cap.
- which signals the engine owns and which a model reports, and which steps
  never call a model.

How: `until` is evaluated abstractly. Each signal stands for every value it
could take (a check's `pass` is "true or false", its `exit` "any number"; a
model-reported signal is UNKNOWN before the checker runs and "anything" after
it), and each sub-expression evaluates to the SET of truth values it could
have, under the same Kleene rules as the real interpreter. The sets
over-approximate what can happen at runtime, so both bounds are safe: the worst
case is never exceeded and the best case never undercuts a real `done` run.
"""

import ast

from . import until as until_mod
from .ir import EXECUTE, signal_path

T, F, U = "T", "F", "U"
SEARCH_LIMIT = 100  # iterations searched for the best case
_BIG = 10 ** 9      # as in the runner: the streak clause neutralised


class _Any:
    """A value known only by its kind (or not at all)."""

    def __init__(self, kind):
        self.kind = kind  # "number", or None for "any value of any kind"

    def __repr__(self):
        return "<any %s>" % (self.kind or "value")


ANY_NUMBER = _Any("number")
ANY_VALUE = _Any(None)


# --------------------------------------------------------------------------- #
# Abstract evaluation
# --------------------------------------------------------------------------- #
def truths(tree, env, default):
    """The set of truth values ({"T", "F", "U"}) `tree` can evaluate to.

    env: {dotted path: [possible values]}; a path not in env takes `default`.
    """
    return _truths(tree.body, env, default)


def _truths(node, env, default):
    if isinstance(node, ast.BoolOp):
        is_and = isinstance(node.op, ast.And)
        acc = {T} if is_and else {F}
        for operand in node.values:
            acc = {_kleene(is_and, a, b) for a in acc for b in _truths(operand, env, default)}
        return acc
    if isinstance(node, ast.UnaryOp):
        return {{T: F, F: T, U: U}[t] for t in _truths(node.operand, env, default)}
    if isinstance(node, ast.Compare):
        acc, left = {T}, _values(node.left, env, default)
        for op, comparator in zip(node.ops, node.comparators):
            right = _values(comparator, env, default)
            pair = set()
            for a in left:
                for b in right:
                    pair |= _compare(op, a, b)
            acc = {_kleene(True, x, y) for x in acc for y in pair}
            left = right
        return acc
    out = set()
    for v in _values(node, env, default):
        out |= _truth(v)
    return out


def _values(node, env, default):
    if isinstance(node, ast.Constant):
        return [node.value]
    if isinstance(node, (ast.Name, ast.Attribute)):
        path = signal_path(node)
        return env.get(path, default) if path else [until_mod.UNKNOWN]
    return [{T: True, F: False, U: until_mod.UNKNOWN}[t] for t in _truths(node, env, default)]


def _truth(v):
    if v is ANY_VALUE:
        return {T, F, U}
    if v is True:
        return {T}
    if v is False:
        return {F}
    return {U}  # UNKNOWN, a number, a string, None: not a truth value


def _kleene(is_and, a, b):
    if is_and:
        return F if F in (a, b) else (U if U in (a, b) else T)
    return T if T in (a, b) else (U if U in (a, b) else F)


def _compare(op, a, b):
    if a is until_mod.UNKNOWN or b is until_mod.UNKNOWN:
        return {U}
    if a is ANY_VALUE or b is ANY_VALUE:
        return {T, F, U}
    if isinstance(a, _Any) or isinstance(b, _Any):  # a number we don't know
        other = b if isinstance(a, _Any) else a
        return {T, F} if (other is ANY_NUMBER or until_mod.kind_of(other) == "number") \
            else {U}
    r = until_mod.compare(op, a, b)
    return {T} if r is True else {F} if r is False else {U}


# --------------------------------------------------------------------------- #
# The analysis
# --------------------------------------------------------------------------- #
def _env(plan, iteration=ANY_NUMBER, streak=ANY_NUMBER):
    env = {"iteration": [iteration], "consecutive_green": [streak],
           "elapsed_minutes": [ANY_NUMBER]}
    for c in plan.checks:
        env["%s.pass" % c.name] = [True, False]
        env["%s.timed_out" % c.name] = [True, False]
        env["%s.exit" % c.name] = [ANY_NUMBER]
    return env


def checker_reachable(plan):
    """Can the checks leave `until` open, so that the checker is called?"""
    if plan.checker is None:
        return False
    return U in truths(plan.until.condition, _env(plan), [until_mod.UNKNOWN])


def analyze(plan):
    """A plain-data summary (JSON-serialisable) of the plan's static properties."""
    tree = plan.until.condition
    reachable = checker_reachable(plan)
    cap = plan.caps.max_iterations
    per_iteration = {"maker": 1, "checker": 1 if reachable else 0}

    if cap is None:
        worst = "unbounded"
    else:
        worst = {"iterations": cap, "maker": cap,
                 "checker": cap * per_iteration["checker"],
                 "total": cap * (1 + per_iteration["checker"])}

    if plan.checker is None:
        checker = "absent"
    elif reachable:
        checker = "called only when the checks leave `until` open"
    else:
        checker = "never called: the checks and counters always decide `until`"

    return {
        "model_calls": {"per_iteration": per_iteration,
                        "best": _best_case(plan, tree, reachable, cap),
                        "worst": worst},
        "checker": checker,
        "signals": {
            "engine": [s.path for s in plan.signals if s.owner == "engine"],
            "model": [s.path for s in plan.signals if s.owner == "model"],
        },
        "no_model_steps": [s.id for s in plan.steps if s.kind == EXECUTE] +
                          ([] if reachable or plan.checker is None else [plan.checker.id]),
    }


def _best_case(plan, tree, reachable, cap):
    """The fewest model calls a fresh run needs to end `done` (a lower bound)."""
    after = [ANY_VALUE] if plan.checker is not None else [until_mod.UNKNOWN]
    before = [until_mod.UNKNOWN]
    limit = min(cap, SEARCH_LIMIT) if cap is not None else SEARCH_LIMIT
    for n in range(1, limit + 1):
        for streak in range(n + 1):
            if T not in truths(tree, _env(plan, n, streak), after):
                continue
            checker = 0
            if reachable:
                # The iteration that ends `done`.
                checker += T not in truths(tree, _env(plan, n, streak), before)
                # The streak before it: each of those iterations was green.
                for i in range(n - streak + 1, n):
                    checker += T not in truths(tree, _env(plan, i, _BIG), before)
                # The rest: the checker is called only if the checks can't decide.
                for i in range(1, n - max(streak, 1) + 1):
                    checker += truths(tree, _env(plan, i), before) == {U}
            return {"iterations": n, "maker": n, "checker": checker, "total": n + checker}
    return None


def summary_lines(plan, result):
    """Human-readable lines for `slac run --dry-run` and the compile targets."""
    calls = result["model_calls"]
    best, worst = calls["best"], calls["worst"]
    cap = plan.caps.max_iterations
    if best is None:
        best_text = ("`done` is unreachable within %s iterations" % cap
                     if cap is not None and cap <= SEARCH_LIMIT else
                     "`done` is not reachable within the first %d iterations" % SEARCH_LIMIT)
    else:
        best_text = "%d (%d iteration%s: maker %d, checker %d) to end `done`" % (
            best["total"], best["iterations"], "" if best["iterations"] == 1 else "s",
            best["maker"], best["checker"])
    if worst == "unbounded":
        limits = ", ".join("%s=%s" % kv for kv in (("tokens", plan.caps.budget_tokens),
                                                   ("minutes", plan.caps.budget_minutes))
                           if kv[1] is not None)
        worst_text = ("unbounded: no iteration cap (budget %s stops the run, but does "
                      "not bound the number of calls)" % limits)
    else:
        worst_text = "%d (%d iterations x (maker 1 + checker %d))" % (
            worst["total"], worst["iterations"], calls["per_iteration"]["checker"])
    signals = result["signals"]
    return [
        "Model calls: best case %s" % best_text,
        "             worst case %s" % worst_text,
        "Checker:     %s" % result["checker"],
        "Signals:     engine-owned: %s" % (", ".join(signals["engine"]) or "(none)"),
        "             model-reported: %s" % (", ".join(signals["model"]) or "(none)"),
        "No model:    %s" % ", ".join(result["no_model_steps"]),
    ]


__all__ = ["analyze", "checker_reachable", "summary_lines", "truths", "SEARCH_LIMIT"]
