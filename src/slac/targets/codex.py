"""`slac compile --target codex`: lower a Plan onto OpenAI Codex `/goal`.

Verified against the official cookbook ("Using goals in Codex",
developers.openai.com/cookbook/examples/codex/using_goals_in_codex):
- a goal is set with `/goal <outcome>`; `/goal`, `/goal pause`,
  `/goal resume` and `/goal clear` manage it; goals are persisted thread state;
  Codex 0.128.0+;
- the WORKING model marks the goal complete, "only when the evidence supports
  completion": there is no separate evaluator, so verification is written into
  the goal text ("..., verified by ..., while keeping ... green");
- a goal can be budget-limited: when the budget is reached Codex stops
  substantive work and summarises.

NOT stated there, and labelled unverified wherever it comes up: how a budget is
set and whether it is counted in tokens, any flags, headless / `codex exec`
use, tool names (e.g. create_goal / update_goal), any turn or time limit.

The output is text to read: the `/goal` line to type, the budget, what is
unverified, and the loss report. Nothing here is a command to run headless.
"""

import textwrap

from .. import analysis
from . import (CHANGED, CHECK_LINE, LOST, WEAKENED, boundary_phrases, check_steps,
               common_losses, context_steps, flatten, goal_section, judgment, legend,
               report_lines)

REQUIRES = "Codex 0.128.0+"
UNVERIFIED = ("running a goal headless or with `codex exec`, any command-line flags, "
              "goal tool names (e.g. create_goal / update_goal), and any turn or time "
              "limit")


def lower(plan):
    obj = objective(plan)
    lines = [
        "slac compile --target codex: %s (%s)" % (plan.loop, plan.loop_file),
        "An OpenAI Codex /goal lowering. Requires %s." % REQUIRES,
        "",
        "In a Codex session started in the directory that contains %s," % plan.loop_file,
        "set the goal:",
        "",
        "/goal %s" % obj,
        "",
        "Manage it with /goal, /goal pause, /goal resume and /goal clear. A goal is",
        "persisted thread state. The model working on it marks it complete itself.",
        "",
    ]
    if plan.caps.budget_tokens is not None:
        lines += [
            "Budget: budget.tokens = %d. A Codex goal can be budget-limited; when the"
            % plan.caps.budget_tokens,
            "budget is reached Codex stops substantive work and summarises.",
            "UNVERIFIED: how a goal's budget is set, and whether it is counted in",
            "tokens. The official cookbook does not say. Set it as your Codex version",
            "allows, or not at all.",
            "",
        ]
    lines += textwrap.wrap("UNVERIFIED (not in the official cookbook; do not rely on "
                           "it): %s." % UNVERIFIED, 78)
    lines += ["", "LOSS REPORT: what `slac run` enforces that this lowering cannot."]
    lines += report_lines(losses(plan))
    lines += ["", "Under `slac run` the same loop would make (static analysis):"]
    lines += ["  " + line for line in
              analysis.summary_lines(plan, analysis.analyze(plan))[:2]]
    return "\n".join(lines) + "\n"


def objective(plan):
    """The goal text: the outcome, the work, and the verification, on one line."""
    parts = [flatten(goal_section(plan.goal))]
    if plan.maker.instructions.strip():
        parts.append(flatten(plan.maker.instructions))
    ctx = context_steps(plan)
    if ctx:
        parts.append("Each turn, first refresh your context: %s." % "; ".join(ctx))
    if plan.checks:
        parts.append("After your changes each turn, run every check yourself, in the "
                     "directory that contains `%s`, and print one line per check, `%s`: "
                     "%s." % (plan.loop_file, CHECK_LINE, "; ".join(check_steps(plan))))
    parts.append("Do not modify: %s." % ", ".join(plan.protected))
    parts += boundary_phrases(plan)
    rows = legend(plan, "the evidence")
    parts.append("Mark this goal complete only when `%s` holds%s%s." % (
        plan.until.expression,
        ", verified by the SLAC-CHECK lines of your latest round" if plan.checks else "",
        ", where %s" % "; ".join(rows) if rows else ""))
    judge = judgment(plan)
    if judge:
        parts.append("Before marking it complete, review your own work as a separate "
                     "reviewer would. " + judge)
    if plan.caps.max_iterations is not None:
        parts.append("If it is not complete after %d turns, stop and summarise."
                     % plan.caps.max_iterations)
    return " ".join(p for p in parts if p)


def losses(plan):
    caps, out = plan.caps, []
    if plan.checker is not None:
        out.append((LOST, "separate checker", "the working model marks its own goal "
                    "complete when it judges the evidence supports it; Codex has no "
                    "separate evaluator. agents.checker becomes a self-review clause "
                    "in the goal text."))
    elif any(s.owner == "model" for s in plan.signals):
        out.append((CHANGED, "model-reported signals", "with no checker `slac run` "
                    "never sets them; here the working model judges them itself."))
    if plan.checks:
        out.append((WEAKENED, "checks", "the working model runs %s and reports the "
                    "results; nothing outside the model checks an exit code."
                    % ", ".join("`%s`" % c.name for c in plan.checks)))
    if caps.max_iterations is None:
        out.append((LOST, "iteration cap", "this loop has none, and no turn limit for "
                    "Codex goals is documented."))
    else:
        out.append((LOST, "max_iterations=%d%s" % (
            caps.max_iterations, " (the engine default)" if caps.backstop else ""),
            "no turn limit for Codex goals is documented; the goal text asks the "
            "model to stop after %d turns, which only the model enforces."
            % caps.max_iterations))
    if caps.budget_tokens is not None:
        out.append((WEAKENED, "budget tokens=%d" % caps.budget_tokens, "Codex goals "
                    "can be budget-limited, but how to set the budget and its unit are "
                    "UNVERIFIED; it is not set by this lowering."))
    if caps.budget_minutes is not None:
        out.append((LOST, "budget minutes=%d" % caps.budget_minutes, "no time limit "
                    "for Codex goals is documented."))
    out += common_losses(plan)
    out.append((CHANGED, "models and engines", "the thread's model does all the work; "
                "agents.*.model and agents.*.engine are not used."))
    return out
