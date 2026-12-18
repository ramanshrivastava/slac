"""Engine-run checks: commands the ENGINE runs after the maker, with no model.

A check named `n` gives `until` three engine-owned signals:

    n.pass       bool  its `pass` expression (default `exit == 0`)
    n.exit       int   the command's exit code (124 if it timed out)
    n.timed_out  bool  whether it hit its `timeout` (seconds, default 600)

`pass` is a restricted expression over `exit` and `timed_out`, evaluated by the
same three-valued interpreter as `until`; anything but a definite True fails.
"""

from dataclasses import dataclass

from . import until as until_mod
from .shell import run_shell, tail

DEFAULT_PASS = "exit == 0"
DEFAULT_TIMEOUT = 600
CHECK_FIELDS = ("pass", "exit", "timed_out")
PASS_NAMES = ("exit", "timed_out")
OUTPUT_TAIL = 1500  # characters of output kept per check (log.md, checker prompt)


@dataclass
class CheckSpec:
    """One declared check, from the `checks:` mapping (a field of the Plan)."""

    name: str
    cmd: str
    pass_expr: str = DEFAULT_PASS
    timeout: int = DEFAULT_TIMEOUT

    def __post_init__(self):
        # Derived, not a field: rebuilt from `pass_expr`, never serialised.
        self.pass_tree = until_mod.parse(self.pass_expr)

    @classmethod
    def from_frontmatter(cls, name, spec):
        return cls(name, spec["cmd"], spec.get("pass") or DEFAULT_PASS,
                   spec.get("timeout") or DEFAULT_TIMEOUT)

    def to_dict(self):
        return {"name": self.name, "cmd": self.cmd, "pass": self.pass_expr,
                "timeout": self.timeout}

    @classmethod
    def from_dict(cls, d):
        return cls(d["name"], d["cmd"], d.get("pass") or DEFAULT_PASS,
                   d.get("timeout") or DEFAULT_TIMEOUT)


class CheckResult:
    def __init__(self, name, exit_code, timed_out, passed, output):
        self.name = name
        self.exit = exit_code
        self.timed_out = timed_out
        self.passed = passed
        self.output = output  # tail only

    def signals(self):
        return {"pass": self.passed, "exit": self.exit, "timed_out": self.timed_out}

    def summary(self):
        status = "PASS" if self.passed else "FAIL"
        extra = ", timed out" if self.timed_out else ""
        return "%s (exit %d%s)" % (status, self.exit, extra)


def pass_expression_error(expr):
    """None if `expr` is a valid `pass` expression, else a short reason."""
    tree = until_mod.parse(expr)
    if tree is None:
        return "is not a restricted boolean expression"
    for root, attrs in until_mod.references(tree):
        if root not in PASS_NAMES or attrs:
            return "may only read exit and timed_out, not %r" % ".".join((root,) + attrs)
    return None


def run_check(spec, cwd):
    exit_code, output, timed_out = run_shell(spec.cmd, cwd, spec.timeout)
    verdict = until_mod.evaluate(spec.pass_tree, {"exit": exit_code, "timed_out": timed_out})
    return CheckResult(spec.name, exit_code, timed_out, verdict is True,
                       tail(output, OUTPUT_TAIL))


def run_checks(specs, cwd):
    """Run every check, in declaration order. Returns {name: CheckResult}."""
    return {spec.name: run_check(spec, cwd) for spec in specs}


def check_signals(results):
    """{name: {pass, exit, timed_out}} for the `until` namespace."""
    return {name: r.signals() for name, r in results.items()}
