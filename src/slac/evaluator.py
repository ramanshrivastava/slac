"""Evaluate a loop's `until` condition at runtime.

A thin layer over `until.py`, which holds the grammar (shared with the linter,
so what the linter proves reachable is exactly what runs) and the three-valued
interpreter. There is no `eval()`.
"""

from . import until as until_mod
from .loop import ALWAYS_SIGNALS


class UntilError(Exception):
    """Raised when `until` is prose (not a machine-evaluable expression)."""


def is_expression(expr):
    """True if `until` is a whitelisted boolean expression (vs prose)."""
    return until_mod.parse(expr) is not None


def signal_roots(expr):
    """The top-level signal names referenced by an expression `until`."""
    return until_mod.analyze(expr)[1]


def signal_paths(expr):
    """The full dotted access paths in an expression `until`.

    e.g. `ci.green and tests.passed == tests.total` -> {'ci.green',
    'tests.passed', 'tests.total'}. Used to tell the checker the exact shape to
    report (so `answer.value` isn't answered with a bare scalar).
    """
    return until_mod.paths(expr)


def signal_skeleton(paths):
    """Build a nested skeleton dict from dotted paths, for the checker prompt."""
    root = {}
    for p in sorted(paths):
        parts = p.split(".")
        d = root
        for part in parts[:-1]:
            d = d.setdefault(part, {})
        d.setdefault(parts[-1], "<value>")
    return root


def evaluate_until(expr, signals):
    """Evaluate an expression `until` against a signal dict, for a final answer.

    Returns (met: bool, reason: str). UNKNOWN (a missing or wrongly-typed
    signal) counts as not met. Raises UntilError if `expr` is prose.
    """
    tree = until_mod.parse(expr)
    if tree is None:
        raise UntilError("until is prose, not an expression")
    result = until_mod.evaluate(tree, signals or {})
    if result is True:
        return True, "until met"
    if result is False:
        return False, "until not yet met"
    missing = until_mod.unresolved(tree, signals or {})
    if missing:
        return False, "waiting on signal: %s" % ", ".join(missing)
    return False, "waiting on signal (a reported value has the wrong type)"


def always_signals(iteration, consecutive_green, elapsed_minutes):
    """The built-in signals every loop can reference in `until`."""
    return {
        "iteration": iteration,
        "consecutive_green": consecutive_green,
        "elapsed_minutes": elapsed_minutes,
    }


# Re-exported so callers don't reach into other modules for the constant.
ALWAYS = frozenset(ALWAYS_SIGNALS)
