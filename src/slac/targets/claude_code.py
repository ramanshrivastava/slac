"""`slac compile --target claude-code`: lower a Plan onto Claude Code `/goal`.

What `/goal` is (checked against code.claude.com/docs/en/goal):
- the condition is free text, at most 4,000 characters;
- a separate small, fast model judges it from the conversation only; it does
  not run commands or read files itself;
- there is no default turn, token or time cap, but a clause such as "or stop
  after 20 turns" can be added to the condition;
- headless: `claude -p "/goal <condition>" --permission-mode auto`;
- a goal is session state, one per session; Claude Code v2.1.139+.

So the evaluator can only know "the tests pass" if the transcript shows it.
The maker prompt therefore tells the agent to run every check itself each turn
and print one `SLAC-CHECK` line per check; the condition is written over those
lines. The output is a POSIX shell script: run it for the headless form, or
read the interactive steps in its header.

The maker prompt is passed with `--append-system-prompt`. That is a Claude Code
CLI flag, not part of the /goal page above, and the script says so.
"""

from .. import analysis
from . import (CHANGED, CHECK_LINE, LOST, WEAKENED, LoweringError, boundary_phrases,
               brief, check_steps, common_losses, context_steps, goal_section, judgment,
               legend, report_lines)

CONDITION_LIMIT = 4000
REQUIRES = "Claude Code v2.1.139+"


def lower(plan):
    maker = maker_prompt(plan)
    condition = goal_condition(plan)
    if len(condition) > CONDITION_LIMIT:
        raise LoweringError(
            "the /goal condition would be {:,} characters; Claude Code allows {:,}. "
            "It is built from `until`, a legend entry per signal and the checker's "
            "instructions: shorten agents.checker.instructions or `until`.".format(
                len(condition), CONDITION_LIMIT))
    return _script(plan, maker, condition)


def maker_prompt(plan):
    rows = [goal_section(plan.goal), "", "## Your role: MAKER"]
    if plan.maker.instructions.strip():
        rows.append(plan.maker.instructions.strip())
    rows += ["", "## Every turn"]
    step = 1
    ctx = context_steps(plan)
    if ctx:
        rows.append("%d. Refresh your context: %s." % (step, "; ".join(ctx)))
        step += 1
    rows.append("%d. Work toward the goal." % step)
    step += 1
    if plan.checks:
        rows += ["%d. Then run every check below yourself, exactly as written, in the "
                 "directory that contains `%s`, and print one line per check, exactly:"
                 % (step, plan.loop_file), "   %s" % CHECK_LINE]
        rows += ["   - %s" % c for c in check_steps(plan)]
        rows.append("   Print a line only for a command you ran this turn, with its real "
                    "exit code.")
        step += 1
    if plan.checker is not None and plan.checker.instructions.strip():
        rows.append("%d. Show the evidence a reviewer needs to judge what no check "
                    "decides; it only reads this conversation. %s" % (step, brief(plan)))
    rows += ["", "You do not decide when the goal is met: a separate evaluator reads "
             "this conversation and judges the /goal condition."]
    rows += ["", "## Protected paths (do NOT modify)"]
    rows += ["- %s" % p for p in plan.protected]
    bounds = boundary_phrases(plan)
    if bounds:
        rows += ["", "## Boundaries"] + ["- %s" % b for b in bounds]
    return "\n".join(rows).strip()


def goal_condition(plan):
    """One line: `until` over the printed facts, a legend, the judgment, the cap."""
    parts = ["Met when `%s` holds." % plan.until.expression]
    if plan.checks:
        parts.append("Read check results only from the `%s` lines the agent printed "
                     "after running each command; a check with no line in the latest "
                     "round has failed." % CHECK_LINE)
    rows = legend(plan, "the transcript")
    if rows:
        parts.append("Where %s." % "; ".join(rows))
    judge = judgment(plan)
    if judge:
        parts.append(judge)
    if plan.caps.max_iterations is not None:
        parts.append("Or stop after %d turns." % plan.caps.max_iterations)
    return " ".join(parts)


def losses(plan):
    caps, out = plan.caps, []
    if plan.checks:
        out.append((WEAKENED, "checks", "the agent, not the engine, runs %s and prints "
                    "the results; the evaluator reads only the transcript, so a "
                    "misreported or stale SLAC-CHECK line counts as a fact. Timeouts are "
                    "the agent's to honour."
                    % ", ".join("`%s`" % c.name for c in plan.checks)))
    if plan.checker is not None:
        out.append((WEAKENED, "checker", "the /goal evaluator is a separate model, so "
                    "the maker still does not judge itself; but it reads only the "
                    "conversation and cannot run commands or read files. "
                    "agents.checker.model is not used; its instructions and mode are "
                    "written into the condition."))
    elif any(s.owner == "model" for s in plan.signals):
        out.append((CHANGED, "model-reported signals", "with no checker `slac run` "
                    "never sets them; the /goal evaluator judges them from the "
                    "transcript."))
    if caps.max_iterations is None:
        out.append((LOST, "iteration cap", "this loop has none, and /goal has no "
                    "default cap: the compiled goal has no cap at all."))
    else:
        out.append((WEAKENED, "max_iterations=%d%s" % (
            caps.max_iterations, " (the engine default)" if caps.backstop else ""),
            "becomes \"Or stop after %d turns\", judged by the evaluator. A turn is "
            "not a SLAC iteration, and reaching it reads as the goal being met."
            % caps.max_iterations))
    for key, value in (("tokens", caps.budget_tokens), ("minutes", caps.budget_minutes)):
        if value is not None:
            out.append((LOST, "budget %s=%s" % (key, value), "/goal has no token or "
                        "time cap; nothing stops the session at this budget."))
    out += common_losses(plan)
    out.append((CHANGED, "models and engines", "the session's model does the maker's "
                "work and Claude Code chooses the evaluator's model; agents.*.model "
                "and agents.*.engine are not used."))
    return out


def _script(plan, maker, condition):
    head = [
        "#!/bin/sh",
        "# slac compile --target claude-code: %s (%s)" % (plan.loop, plan.loop_file),
        "# A Claude Code /goal lowering. Requires %s." % REQUIRES,
        "#",
        "# Headless: run this script from the directory that contains %s." % plan.loop_file,
        "# Interactive: start `claude` there, send the text in maker() below as your",
        "# first message, then type `/goal ` followed by the text in goal(). One goal",
        "# per session.",
        "#",
        "# The goal condition is {:,} of {:,} characters. A separate small model "
        "judges it".format(len(condition), CONDITION_LIMIT),
        "# from the conversation only; it does not run commands or read files.",
        "#",
        "# LOSS REPORT: what `slac run` enforces that this lowering cannot.",
    ]
    head += ["#" + line[1:] for line in report_lines(losses(plan))]
    head += ["#", "# Under `slac run` the same loop would make (static analysis):"]
    head += ["#   " + line for line in
             analysis.summary_lines(plan, analysis.analyze(plan))[:2]]
    head += [
        "#",
        "# Unverified: --append-system-prompt is a Claude Code CLI flag, not part of",
        "# the /goal documentation this lowering was checked against. Without it,",
        "# use the interactive steps above.",
        "",
    ]
    # Here-documents inside functions, not inside $(...): bash 3.2 (macOS
    # /bin/sh) misparses a here-document in $(...) whose text has a lone quote.
    return "\n".join(head + [
        "maker() {", "cat <<'%s'" % _delimiter(maker), maker, _delimiter(maker), "}",
        "goal() {", "cat <<'%s'" % _delimiter(condition), condition,
        _delimiter(condition), "}",
        'exec claude -p "/goal $(goal)" --permission-mode auto '
        '--append-system-prompt "$(maker)"',
    ]) + "\n"


def _delimiter(text):
    """A here-document delimiter that is not a line of `text`."""
    lines, name, n = set(text.splitlines()), "SLAC_EOF", 0
    while name in lines:
        n += 1
        name = "SLAC_EOF_%d" % n
    return name
