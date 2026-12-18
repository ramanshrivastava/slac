"""The `slac run` engine — interpret a loop's Plan, one iteration at a time.

`run()` refuses a loop that doesn't lint clean (exit 2), lowers it to a Plan
(ir.py) and interprets the plan. It never reads frontmatter. Each step of an
iteration is one method, dispatched by the step's id, in the plan's order:

    context  EXECUTE   fetch context
    maker    GENERATE  snapshot protected paths -> maker -> compare
                       changed? protect.on_tamper()
    checks   EXECUTE   run checks: engine-owned facts, no model; then evaluate
                       `until` with checker signals UNKNOWN
    checker  DECIDE    decided? NOT called. Else re-fetch context and run the
                       checker with the check results + fresh context

then evaluate `until`, update the streak, append log.md and test the terminal
states. Every run ends in exactly one terminal state (TERMINAL_STATES), printed
on the last line and written to the log marker. An unavailable engine is exit 3.
"""

import datetime
import glob
import json
import os
import time
import uuid

from . import analysis
from . import checks as checks_mod
from . import ir
from . import protect
from . import state as state_mod
from . import until as until_mod
from .backends import get_backend
from .evaluator import signal_skeleton
from .linter import EXIT_REFUSED, preflight
from .shell import run_shell

TERMINAL_STATES = ir.TERMINAL_STATES
EXIT_UNAVAILABLE = 3  # an engine is unknown or not installed

_MAX_CTX = 4000
_CTX_TIMEOUT = 120
_BIG = 10 ** 9  # streak sentinel: evaluates `until` with its streak clause neutralised
UNKNOWN = until_mod.UNKNOWN


# --------------------------------------------------------------------------- #
# Context fetching
# --------------------------------------------------------------------------- #
def _truncate(s, n=_MAX_CTX):
    s = s or ""
    return s if len(s) <= n else s[:n] + "\n... [truncated %d chars]" % (len(s) - n)


def fetch_context(items, cwd):
    """Resolve context items to text. Returns (context_text, declared_signals)."""
    parts, declared = [], []
    for it in items or []:
        if isinstance(it, str):
            it = {"cmd": it}
        if not isinstance(it, dict):
            continue
        if "cmd" in it:
            parts.append("$ %s\n%s" % (it["cmd"], _truncate(_run_cmd(it["cmd"], cwd))))
        elif "file" in it:
            parts.append("# file: %s\n%s" % (it["file"], _truncate(_read_glob(it["file"], cwd))))
        elif "okf" in it:
            parts.append("# okf: %s\n%s" % (it["okf"], _truncate(_read_file(it["okf"], cwd))))
        elif "signal" in it:
            declared.append(it["signal"])
        elif "mcp" in it:
            parts.append("# mcp (not executed by `slac run`): %s" % it["mcp"])
    return "\n\n".join(parts), declared


def _run_cmd(cmd, cwd):
    _, output, _ = run_shell(cmd, cwd, _CTX_TIMEOUT)  # see shell.py TRUST MODEL
    return output


def _read_glob(pattern, cwd):
    files = sorted(glob.glob(os.path.join(cwd, pattern), recursive=True))[:20]
    files = [f for f in files if os.path.isfile(f)]
    if not files:
        return "[no files match %s]" % pattern
    out = []
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                out.append("--- %s ---\n%s" % (f, fh.read()))
        except OSError as e:
            out.append("--- %s --- [unreadable: %s]" % (f, e))
    return "\n".join(out)


def _read_file(path, cwd):
    try:
        with open(os.path.join(cwd, path), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError as e:
        return "[unreadable %s: %s]" % (path, e)


def _read_memory(state_path, n=4000):
    """The recent tail of log.md, injected into the maker prompt as memory.

    Each `claude --print` call is a fresh CLI session, so without this the next
    iteration can't see what was already tried, which checks failed, or why the
    checker rejected it.
    """
    try:
        with open(state_path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return ""
    return text[-n:] if len(text) > n else text


# --------------------------------------------------------------------------- #
# Prompts
# --------------------------------------------------------------------------- #
_MODE_TEXT = {
    "refute": "Mode: REFUTE. Assume the goal is NOT met and try to disprove it. Set "
              "done to true only if you looked for a reason it is not done and found "
              "none. When unsure, report false.",
    "confirm": "Mode: CONFIRM. Check the evidence and say whether the goal is met. Set "
               "done to true when the evidence shows it is.",
}


def _boundaries_text(b):
    if not b:
        return ""
    rows = []
    for tier, label in (("always", "ALWAYS (no approval needed)"),
                        ("ask", "ASK FIRST (pause for human approval)"),
                        ("never", "NEVER (hard stop)")):
        for item in b.get(tier) or []:
            rows.append("  - [%s] %s" % (label, item))
    return ("\n## Boundaries\n" + "\n".join(rows)) if rows else ""


def _memory_text(memory):
    memory = (memory or "").strip()
    if not memory:
        return ""
    return "\n## Prior attempts (your memory — recent log.md)\n" + memory


def _checks_brief(plan):
    if not plan.checks:
        return ""
    rows = ["\n## How your work is checked",
            "After your turn the engine runs these commands itself. Their exit codes, "
            "not your report, decide whether the loop is done:"]
    for c in plan.checks:
        rows.append("  - %s: `%s` (passes when %s)" % (c.name, c.cmd, c.pass_expr))
    return "\n".join(rows)


def _protect_text(plan):
    rows = ["\n## Protected paths (do NOT modify; a change is treated as tampering)"]
    rows += ["  - %s" % p for p in plan.protected]
    return "\n".join(rows)


def _results_text(results):
    if not results:
        return ""
    rows = ["\n## Engine check results (run by the engine after the maker: facts, "
            "not claims; do not re-report them)"]
    rows += ["  - %s: %s" % (name, r.summary()) for name, r in results.items()]
    for name, r in results.items():
        if not r.passed and r.output.strip():
            rows += ["\n`%s` output (tail):" % name, "```text", r.output.rstrip(), "```"]
    return "\n".join(rows)


def _maker_prompt(plan, context_text, memory):
    return "\n".join([
        plan.goal,
        "\n## Your role: MAKER",
        plan.maker.instructions.strip(),
        _memory_text(memory),
        "\n## Context (fetched this iteration)",
        context_text or "_(none)_",
        _checks_brief(plan),
        _protect_text(plan),
        _boundaries_text(plan.boundaries),
    ]).strip()


def _checker_prompt(plan, maker_text, results, context_text):
    checker = plan.checker
    paths = checker.reports
    example = json.dumps({"signals": signal_skeleton(paths), "done": True,
                          "verdict": "one line"}, indent=2)
    if plan.until.form == "expression":
        stop = ["\n## Stop condition (`until`)", "`%s`" % plan.until.source,
                "The engine fills in the check results, `checker.approved` (your "
                "`done`), and %s; values you report for them are ignored."
                % ", ".join(ir.ALWAYS_SIGNALS)]
    else:
        stop = ["\n## Stop condition (judge this)", plan.until.source]
    return "\n".join([
        plan.goal,
        "\n## Your role: CHECKER",
        "Independently verify whether the goal is met. Do NOT trust the maker. "
        "Do not modify any files.",
        _MODE_TEXT.get(checker.mode, _MODE_TEXT["refute"]),
        checker.instructions.strip(),
    ] + stop + [
        "\n## What the maker just did",
        maker_text or "_(no output)_",
        _results_text(results),
        "\n## Context (fetched again, after the maker's turn)",
        context_text or "_(none)_",
        _boundaries_text(plan.boundaries),
        "\n## Required output",
        "Report these exact signal paths: %s" % (", ".join(paths) or "(none; just set done)"),
        "End your reply with ONE fenced json block of EXACTLY this shape "
        "(fill in real values; set done to whether the goal is met):",
        "```json",
        example,
        "```",
    ]).strip()


def _oneline(text, n=140):
    s = " ".join((text or "").split())
    return s if len(s) <= n else s[:n] + "…"


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def run(path, maker_engine=None, checker_engine=None, max_iter=None,
        permission_mode="default", dry_run=False, out=print,
        maker_backend=None, checker_backend=None):
    """Execute a loop file. Returns a process exit code.

    Engines: an explicit `maker_engine`/`checker_engine` wins, then the loop's
    `agents.<role>.engine`, then the default (the checker defaults to the
    maker's engine). `maker_backend`/`checker_backend` inject Backend instances
    directly (tests use a fake one). `max_iter` (even 0) replaces the plan's
    iteration cap.
    """
    # Pre-flight: refuse to run an invalid loop (the "don't fall flat" gate).
    text, code = preflight(path, out, "run")
    if text is None:
        return code

    plan = ir.lower(path, text)
    for note in plan.notes:
        out("note: %s" % note)
    if max_iter is not None:
        plan = ir.with_max_iterations(plan, max_iter)

    maker_name = maker_engine or plan.maker.engine or ir.DEFAULT_ENGINE
    checker_name = None
    if plan.checker is not None:
        checker_name = checker_engine or plan.checker.engine or maker_name

    if dry_run:
        _print_plan(out, plan, maker_name, checker_name)
        return 0

    try:
        maker_be = maker_backend or get_backend(maker_name)
        checker_be = None
        if plan.checker is not None:
            checker_be = checker_backend or get_backend(checker_name)
    except KeyError as e:
        out(str(e.args[0]) if e.args else str(e))
        return EXIT_UNAVAILABLE
    for role, be in (("maker", maker_be), ("checker", checker_be)):
        if be is not None and not be.is_available():
            out("Cannot run: %s engine unavailable — %s" % (role, be.describe()))
            return EXIT_UNAVAILABLE

    state = _Run(plan, maker_be, checker_be, maker_name, checker_name,
                 permission_mode, out).execute()
    return TERMINAL_STATES[state]


# --------------------------------------------------------------------------- #
# The interpreter
# --------------------------------------------------------------------------- #
class _Iteration:
    """What the steps of one iteration hand to each other."""

    def __init__(self, n, until_source):
        self.record = {"iteration": n, "until": until_source}
        self.context_text = ""
        self.maker_text = ""
        self.results = {}
        self.signals = {}
        self.decision = (UNKNOWN, UNKNOWN, 0)  # (core, met, streak), see _decide


class _Run:
    def __init__(self, plan, maker_be, checker_be, maker_name, checker_name,
                 permission_mode, out):
        self.plan = plan
        self.maker_be, self.checker_be = maker_be, checker_be
        self.maker_name, self.checker_name = maker_name, checker_name
        self.permission_mode = permission_mode
        self.out = out
        self.calls = {"maker": 0, "checker": 0, "skipped": 0}
        self.history = []  # check-result fingerprints, for stall detection
        self.tokens = 0
        self.start = time.time()
        self.iteration = 0
        self.streak = 0

    def execute(self):
        plan = self.plan
        st = state_mod.load_state(plan.state_path)
        self.iteration, self.streak = st["iterations"], st["consecutive_green"]
        run_id = "%s-%s" % (datetime.datetime.now().strftime("%Y%m%dT%H%M%S"),
                            uuid.uuid4().hex[:6])
        state_mod.init_log(plan.state_path, plan.loop, run_id)
        while True:
            cap = self._cap_reached()
            if cap:  # only before the first iteration; later ones end in _close
                if self.iteration:
                    cap += " (iterations are counted across runs in %s; delete it to " \
                           "start over)" % os.path.basename(plan.state_path)
                return self._end("exhausted", cap, completed=self.iteration)
            self.iteration += 1
            state = self._iterate()
            if state:
                return state

    # -- one iteration: walk the plan's steps ------------------------------- #
    def _iterate(self):
        self.out("\n=== Iteration %d ===" % self.iteration)
        it = _Iteration(self.iteration, self.plan.until.source)
        for step in self.plan.steps:
            state = getattr(self, "_step_" + step.id)(step, it)
            if state:
                return state
        return self._conclude(it)

    def _step_context(self, step, it):  # EXECUTE
        it.context_text, _ = fetch_context(step.sources, self.plan.cwd)

    def _step_maker(self, step, it):  # GENERATE
        plan, n, out = self.plan, self.iteration, self.out
        before = self._snapshot()
        out("running maker (%s)…" % self.maker_name)
        mres = self._call(self.maker_be, step,
                          _maker_prompt(plan, it.context_text, _read_memory(plan.state_path)))
        if not mres.ok:
            return self._end("error", "maker failed: %s" % mres.error, completed=n - 1)
        out("  maker: %s" % _oneline(mres.text))
        it.maker_text = it.record["maker"] = mres.text

        tampered = protect.changed(before, self._snapshot())
        if tampered:
            it.record["tampered"] = tampered
            out("  ! protected path(s) changed: %s" % ", ".join(tampered))
            if protect.on_tamper(tampered, n) == "stop":
                self.streak = 0
                signals = self._base_signals({})
                it.record.update(signals=signals, met=False, consecutive_green=0,
                                 reason="the maker changed protected paths",
                                 elapsed_minutes=signals["elapsed_minutes"])
                return self._close(it.record, "blocked", "the maker changed protected "
                                   "path(s): %s" % ", ".join(tampered))
        return None

    def _step_checks(self, step, it):  # EXECUTE
        it.results = checks_mod.run_checks(step.checks, self.plan.cwd)
        for r in it.results.values():
            self.out("  check %s: %s" % (r.name, r.summary()))
        it.signals = self._base_signals(it.results)
        it.decision = self._decide(it.signals)
        it.record.update(checker="", checker_skipped=False, discarded=[])

    def _step_checker(self, step, it):  # DECIDE
        core, met, _ = it.decision
        if core is not UNKNOWN and met is not UNKNOWN:
            self.calls["skipped"] += 1
            it.record["checker_skipped"] = True
            self.out("  checker: not called (the checks already decided `until`)")
            return None
        outcome = self._run_checker(step, it)
        if outcome:
            return outcome
        it.decision = self._decide(it.signals)
        return None

    def _conclude(self, it):
        _, met, streak = it.decision
        self.streak = streak
        it.signals["consecutive_green"] = streak
        reason = self._reason(met, it.signals)
        self.out("  → %s (%s)" % ("DONE" if met is True else "not yet", reason))
        it.record.update(signals=it.signals, met=met is True, reason=reason,
                         consecutive_green=streak,
                         elapsed_minutes=it.signals["elapsed_minutes"],
                         checks={k: dict(r.signals(), output=r.output)
                                 for k, r in it.results.items()})
        state, detail = self._next_state(met, it.results)
        return self._close(it.record, state, detail)

    # -- helpers ------------------------------------------------------------ #
    def _snapshot(self):
        return protect.snapshot(self.plan.protect, self.plan.cwd, [self.plan.loop_file])

    def _call(self, backend, step, prompt):
        self.calls[step.id] += 1
        res = backend.run_agent(step.id, prompt, model=step.model,
                                permission_mode=self.permission_mode)
        self.tokens += res.tokens or 0
        return res

    def _run_checker(self, step, it):
        """Call the checker and merge what it reports into `it.signals`.

        Engine-owned names always win: a reported value for a check, `checker`
        or an always-available signal is discarded. Returns a terminal state if
        the call failed, else None.
        """
        plan = self.plan
        fresh, _ = fetch_context(plan.context, plan.cwd)
        self.out("running checker (%s, mode %s)…" % (self.checker_name, step.mode))
        cres = self._call(self.checker_be, step,
                          _checker_prompt(plan, it.maker_text, it.results, fresh))
        if not cres.ok:
            return self._end("error", "checker failed: %s" % cres.error,
                             completed=self.iteration - 1)
        self.out("  checker: %s" % _oneline(cres.verdict or cres.text))
        reported, roots = cres.signals, plan.engine_roots
        discarded = sorted(k for k in reported if k in roots)
        it.signals.update({k: v for k, v in reported.items() if k not in roots})
        it.signals[ir.CHECKER_ROOT] = (
            {"approved": cres.done} if isinstance(cres.done, bool) else {})
        it.record.update(checker=cres.text, discarded=discarded)
        if discarded:
            self.out("  ignored checker values for engine-owned signals: %s"
                     % ", ".join(discarded))
        return None

    def _base_signals(self, results):
        sig = checks_mod.check_signals(results)
        sig["iteration"] = self.iteration
        sig["elapsed_minutes"] = self._elapsed()
        return sig

    def _decide(self, signals):
        """(core, met, streak), each possibly UNKNOWN.

        core: `until` with its streak clause neutralised (does this iteration
        count as green?). met: `until` with the streak this iteration produces.
        """
        tree = self.plan.until.condition
        core = until_mod.evaluate(tree, dict(signals, consecutive_green=_BIG))
        streak = self.streak + 1 if core is True else 0
        met = until_mod.evaluate(tree, dict(signals, consecutive_green=streak))
        return core, met, streak

    def _reason(self, met, signals):
        if met is True:
            return "until met"
        if met is False:
            return "until not met"
        missing = until_mod.unresolved(self.plan.until.condition, signals)
        if missing:
            return "until not met: waiting on signal %s" % ", ".join(missing)
        return "until not met: waiting on signal (a reported value has the wrong type)"

    def _next_state(self, met, results):
        if met is True:
            return "done", "`until` met at iteration %d" % self.iteration
        if self._stalled(results):
            return "stalled", ("the check results were identical for %d iterations "
                               "in a row and `until` is not met"
                               % self.plan.caps.stall_after)
        cap = self._cap_reached()
        if cap:
            return "exhausted", cap
        return "continue", None

    def _stalled(self, results):
        n = self.plan.caps.stall_after
        if not n or not results:
            return False  # nothing the engine measured to compare
        self.history.append(json.dumps(checks_mod.check_signals(results), sort_keys=True))
        last = self.history[-n:]
        return len(last) == n and len(set(last)) == 1

    def _cap_reached(self):
        caps = self.plan.caps
        if caps.max_iterations is not None and self.iteration >= caps.max_iterations:
            return "max_iterations=%s reached" % caps.max_iterations
        if caps.budget_minutes is not None and self._elapsed() >= caps.budget_minutes:
            return "budget minutes=%s reached" % caps.budget_minutes
        if caps.budget_tokens is not None and self.tokens >= caps.budget_tokens:
            return "budget tokens=%s reached (used %d)" % (caps.budget_tokens, self.tokens)
        return None

    def _elapsed(self):
        return int((time.time() - self.start) / 60)

    # -- endings ------------------------------------------------------------ #
    def _close(self, record, state, detail):
        """Write the iteration to log.md; finish the run if `state` is terminal."""
        record["stop_reason"] = state
        state_mod.append_iteration(self.plan.state_path, record)
        if state == "continue":
            return None
        return self._finish(state, detail)

    def _end(self, state, detail, completed):
        """Finish a run that stopped outside an iteration record."""
        state_mod.append_terminal(self.plan.state_path, {
            "state": state, "detail": detail, "iteration": completed,
            "consecutive_green": self.streak,
        })
        return self._finish(state, detail)

    def _finish(self, state, detail):
        mark = "✓" if state == "done" else "✗"
        self.out("\n%s %s (exit %d) — %s" % (mark, state, TERMINAL_STATES[state], detail))
        self.out("  model calls: maker %d, checker %d (%d skipped: decided by the "
                 "checks). log: %s" % (self.calls["maker"], self.calls["checker"],
                                       self.calls["skipped"], self.plan.state_path))
        return state


# --------------------------------------------------------------------------- #
# Dry run
# --------------------------------------------------------------------------- #
def _print_plan(out, plan, maker_name, checker_name):
    caps = plan.caps
    out("Loop:    %s  (plan %s)" % (plan.loop, plan.schema))
    out("Until:   %s" % plan.until.source)
    out("         %s" % ("(expression, evaluated by the engine)"
                         if plan.until.form == "expression" else
                         "(prose: every check must pass, then the checker judges it)"))
    out("Maker:   %s%s" % (maker_name, " (%s)" % plan.maker.model if plan.maker.model else ""))
    if plan.checker is None:
        out("Checker: (none — nothing but the checks verifies the maker)")
    else:
        out("Checker: %s (%s, mode %s), called only when the checks leave `until` open"
            % (checker_name, plan.checker.model, plan.checker.mode))
    out("Steps (each iteration):")
    for k, step in enumerate(plan.steps, 1):
        out("  %d. %-8s %-8s %s" % (k, step.kind, step.id, _step_text(step)))
    if plan.checks:
        out("Checks (run by the engine after the maker, no model):")
        for c in plan.checks:
            out("  - %s: `%s`  pass: %s  timeout: %ss" % (c.name, c.cmd, c.pass_expr, c.timeout))
    else:
        out("Checks:  (none — every fact `until` reads comes from a model)")
    for line in analysis.summary_lines(plan, analysis.analyze(plan)):
        out(line)
    out("Protect: %s" % ", ".join(plan.protect + ["%s (always)" % plan.loop_file]))
    out("Stall:   %s" % ("after %d identical check results" % caps.stall_after
                         if caps.stall_after else "(off)"))
    budget = ", ".join("%s=%s" % (k, v) for k, v in (("tokens", caps.budget_tokens),
                                                    ("minutes", caps.budget_minutes)) if v)
    out("Caps:    max_iterations=%s%s%s" % (
        caps.max_iterations, " (default: the loop declares no cap)" if caps.backstop else "",
        ", budget: %s" % budget if budget else ""))
    out("Context sources:")
    for it in plan.context:
        kind = next(iter(it)) if it else "?"
        out("  - %s: %s" % (kind, it.get(kind)))
    out("Ends in: %s" % " | ".join("%s (%d)" % kv for kv in plan.terminal_states.items()))
    out("\n(dry run — nothing executed)")


def _step_text(step):
    if step.id == "context":
        return "%d source(s); no model" % len(step.sources)
    if step.id == "maker":
        return "the maker; protected paths hashed before and after"
    if step.id == "checks":
        return "%s; no model" % (", ".join(c.name for c in step.checks) or "(no checks)")
    return "the checker, only if `until` is still open; reports %s" % (
        ", ".join(step.reports + ["%s.approved" % ir.CHECKER_ROOT]))


__all__ = ["run", "fetch_context", "TERMINAL_STATES", "EXIT_REFUSED", "EXIT_UNAVAILABLE"]
