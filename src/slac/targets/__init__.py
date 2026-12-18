"""Compile targets: lower a Plan onto another engine's loop primitive.

Each target module has `lower(plan) -> str`. A target never reads the loop file,
only the Plan, and every lowering ends with a LOSS REPORT: each guarantee
`slac run` enforces that the target cannot, for the features this loop uses.
Compiling never silently weakens a loop.

This module holds what the targets share: the line format the agent prints for
each check it runs (the only way a transcript can carry a check result), the
legend that explains each `until` signal in those terms, and the report.
"""

import re
import textwrap

from ..ir import CHECKER_ROOT

CHECK_LINE = "SLAC-CHECK <name> exit=<code> timed_out=<true|false>"
LOST, WEAKENED, CHANGED = "LOST", "WEAKENED", "CHANGED"


class LoweringError(Exception):
    """The loop cannot be lowered onto this target; nothing is emitted."""


# --------------------------------------------------------------------------- #
# Text the targets share
# --------------------------------------------------------------------------- #
def flatten(text):
    """One line: runs of whitespace (newlines included) become one space."""
    return " ".join((text or "").split())


def goal_section(body):
    """The text under `# Goal` (up to the next heading), else the whole body."""
    lines = (body or "").splitlines()
    for i, line in enumerate(lines):
        if re.match(r"#\s+Goal\b", line):
            out = []
            for rest in lines[i + 1:]:
                if re.match(r"#{1,2}\s", rest):
                    break
                out.append(rest)
            text = "\n".join(out).strip()
            if text:
                return text
    return (body or "").strip()


def context_steps(plan):
    """How the agent refreshes each context source itself, one phrase each."""
    out = []
    for item in plan.context:
        kind = next(iter(item))
        value = item[kind]
        out.append({"cmd": "run `%s`", "file": "read the files matching `%s`",
                    "okf": "read `%s`", "mcp": "query MCP: %s"}.get(kind, "%s") % value)
    return out


def check_steps(plan):
    """One phrase per check: name, command, pass rule and timeout."""
    return ["%s: `%s` (passes when %s; stop it after %ss and report exit=124 "
            "timed_out=true)" % (c.name, c.cmd, c.pass_expr, c.timeout)
            for c in plan.checks]


def legend(plan, source):
    """`path`: meaning, for every signal `until` reads. `source` is where a
    model-judged value comes from ("the transcript", "the evidence")."""
    checks = {c.name: c for c in plan.checks}
    out = []
    for sig in plan.signals:
        root, _, attr = sig.path.partition(".")
        if root in checks:
            line = "the latest `SLAC-CHECK %s` line" % root
            meaning = {"pass": "%s satisfies `%s`" % (line, checks[root].pass_expr),
                       "exit": "the exit value in %s" % line,
                       "timed_out": "the timed_out value in %s" % line}[attr]
        elif root == "iteration":
            meaning = "the number of check rounds so far, the latest included"
        elif root == "consecutive_green":
            meaning = ("how many check rounds in a row, ending with the latest, "
                       "satisfied the rest of this condition")
        elif root == "elapsed_minutes":
            meaning = "minutes since the first turn, as far as %s shows" % source
        elif root == CHECKER_ROOT and plan.until.form == "prose":
            meaning = "judged from %s, this holds: %s" % (source, flatten(plan.until.source))
        elif root == CHECKER_ROOT:
            meaning = "judged from %s, the goal is met" % source
        else:
            meaning = "judged from %s; no command decides it" % source
        out.append("`%s`: %s" % (sig.path, meaning))
    return out


def judgment(plan):
    """How to judge what no check decides: the checker's mode and instructions."""
    if plan.checker is None:
        return ""
    if plan.checker.mode == "confirm":
        text = "Judge what no check decides from the evidence it shows."
    else:
        text = ("Judge what no check decides skeptically: assume it does not hold "
                "unless the evidence shows it does.")
    if plan.checker.instructions.strip():
        text += " " + brief(plan)
    return text


def brief(plan):
    """The checker's instructions, marked as written for `slac run`'s checker."""
    return ("Reviewer's brief (written for `slac run`, where the engine runs the "
            "checks): %s" % flatten(plan.checker.instructions))


def boundary_phrases(plan):
    b = plan.boundaries or {}
    out = []
    for tier, label in (("never", "Never"), ("ask", "Ask the user before"),
                        ("always", "Always")):
        if b.get(tier):
            out.append("%s: %s." % (label, "; ".join(b[tier])))
    return out


# --------------------------------------------------------------------------- #
# The loss report
# --------------------------------------------------------------------------- #
def common_losses(plan):
    """Guarantees no `/goal` lowering keeps, for the features this loop uses."""
    caps, out = plan.caps, []
    out.append((LOST, "protect", "nothing hashes %s; the agent is only told not to "
                "change them, and a change does not end the run as `blocked`."
                % ", ".join(plan.protected)))
    if caps.stall_after:
        out.append((LOST, "stall_after=%d" % caps.stall_after,
                    "nothing compares check results across turns."))
    out.append((LOST, "terminal states", "there is no `done`, `exhausted`, `error`, "
                "`blocked` or `stalled`, and no exit code that tells them apart."))
    out.append((CHANGED, "state %s" % plan.state, "nothing writes it; the goal's own "
                "session or thread is the memory."))
    if "elapsed_minutes" in [s.path for s in plan.signals]:
        out.append((WEAKENED, "elapsed_minutes", "estimated from the conversation, "
                    "not measured."))
    for note in plan.notes:
        out.append((LOST, note.split("`")[1] if "`" in note else "setting",
                    "not part of a goal; it was not enforced by `slac run` either."))
    return out


def report_lines(losses, width=78, indent="  "):
    """`LEVEL     what: detail`, wrapped."""
    lines = []
    for level, what, detail in losses:
        head = "%s%-9s " % (indent, level)
        body = textwrap.wrap("%s: %s" % (what, detail), width - len(head))
        lines.append(head + body[0])
        lines += [" " * len(head) + rest for rest in body[1:]]
    return lines


__all__ = ["LoweringError", "CHECK_LINE", "LOST", "WEAKENED", "CHANGED", "flatten",
           "goal_section", "context_steps", "check_steps", "legend", "judgment", "brief",
           "boundary_phrases", "common_losses", "report_lines"]
