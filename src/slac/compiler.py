"""`slac compile` — lower a loop to a typed plan, or onto another engine.

    slac compile FILE --target json         the Plan (slac.plan/1) + its analysis
    slac compile FILE --target claude-code  a Claude Code /goal script
    slac compile FILE --target codex        a Codex /goal objective

Like `slac run`, it refuses a loop that does not lint clean (exit 2). A loop
that cannot be lowered onto a target (e.g. a /goal condition over Claude Code's
4,000-character limit) is exit 1 and nothing is written. Lint warnings go to
stderr, so stdout is only the compiled output.
"""

import sys

from . import analysis, ir
from .linter import preflight
from .targets import LoweringError
from .targets import claude_code, codex

TARGETS = {"json": None, "claude-code": claude_code, "codex": codex}
EXIT_CANNOT_LOWER = 1


def render(plan, target):
    """The compiled text of `plan` for `target`. Raises LoweringError."""
    if target == "json":
        return ir.to_json(plan, {"analysis": analysis.analyze(plan)}) + "\n"
    return TARGETS[target].lower(plan)


def compile_file(path, target, output=None, out=None, err=None):
    """Compile one loop file. Returns a process exit code."""
    out = out or (lambda text: sys.stdout.write(text))
    err = err or (lambda line: print(line, file=sys.stderr))
    if target not in TARGETS:
        err("unknown target %r (known: %s)" % (target, ", ".join(TARGETS)))
        return EXIT_CANNOT_LOWER
    text, code = preflight(path, err, "compile")
    if text is None:
        return code
    plan = ir.lower(path, text)
    try:
        doc = render(plan, target)
    except LoweringError as e:
        err("cannot compile %s to %s: %s" % (path, target, e))
        return EXIT_CANNOT_LOWER
    if output:
        with open(output, "w", encoding="utf-8") as f:
            f.write(doc)
        err("wrote %s" % output)
    else:
        out(doc)
    return 0


__all__ = ["compile_file", "render", "TARGETS", "EXIT_CANNOT_LOWER"]
