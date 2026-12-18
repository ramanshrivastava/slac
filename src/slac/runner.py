"""The `slac run` engine — execute a validated loop, one iteration at a time.

Per iteration:

    fetch context
    snapshot protected paths -> maker -> compare   changed? protect.on_tamper()
    run checks                                     engine-owned facts, no model
    evaluate `until` with checker signals UNKNOWN  decided? the checker is NOT called
    else re-fetch context; run the checker with the check results + fresh context
    evaluate `until`, update the streak, append log.md, test the terminal states

Every run ends in exactly one terminal state (TERMINAL_STATES), printed on the
last line and written to the log marker. Loops that don't lint clean are
refused (exit 2); an unavailable engine is exit 3.

The executor (`_Run`) works from a `Loop` (loop.py) and never reads
frontmatter; each step is one method, so a different front end (e.g. a typed
plan) can drive the same steps.
"""

import datetime
import glob
import json
import os
import time
import uuid

from . import checks as checks_mod
from . import loop as loop_mod
from . import protect
from . import state as state_mod
from . import until as until_mod
from .backends import get_backend
from .evaluator import signal_skeleton
from .linter import lint_text, load_schema
from .shell import run_shell

TERMINAL_STATES = {"done": 0, "exhausted": 1, "error": 4, "blocked": 5, "stalled": 6}
EXIT_REFUSED = 2      # the loop does not lint clean
EXIT_UNAVAILABLE = 3  # an engine is unknown or not installed

_MAX_CTX = 4000
_CTX_TIMEOUT = 120
_DEFAULT_MAX_ITER = 20  # when a loop declares no cap at all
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


def _checks_brief(loop):
    if not loop.checks:
        return ""
    rows = ["\n## How your work is checked",
            "After your turn the engine runs these commands itself. Their exit codes, "
            "not your report, decide whether the loop is done:"]
    for c in loop.checks:
        rows.append("  - %s: `%s` (passes when %s)" % (c.name, c.cmd, c.pass_expr))
    return "\n".join(rows)


def _protect_text(loop):
    rows = ["\n## Protected paths (do NOT modify; a change is treated as tampering)"]
    rows += ["  - %s" % p for p in loop.protect + [loop.loop_file]]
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


def _maker_prompt(loop, context_text, memory):
    return "\n".join([
        loop.goal,
        "\n## Your role: MAKER",
        loop.maker.instructions.strip(),
        _memory_text(memory),
        "\n## Context (fetched this iteration)",
        context_text or "_(none)_",
        _checks_brief(loop),
        _protect_text(loop),
        _boundaries_text(loop.boundaries),
    ]).strip()


def _checker_prompt(loop, maker_text, results, context_text):
    paths = loop.model_paths
    example = json.dumps({"signals": signal_skeleton(paths), "done": True,
                          "verdict": "one line"}, indent=2)
    if loop.is_expression:
        stop = ["\n## Stop condition (`until`)", "`%s`" % loop.until,
                "The engine fills in the check results, `checker.approved` (your "
                "`done`), and %s; values you report for them are ignored."
                % ", ".join(loop_mod.ALWAYS_SIGNALS)]
    else:
        stop = ["\n## Stop condition (judge this)", loop.until]
    return "\n".join([
        loop.goal,
        "\n## Your role: CHECKER",
        "Independently verify whether the goal is met. Do NOT trust the maker. "
        "Do not modify any files.",
        _MODE_TEXT.get(loop.checker.mode, _MODE_TEXT["refute"]),
        loop.checker.instructions.strip(),
    ] + stop + [
        "\n## What the maker just did",
        maker_text or "_(no output)_",
        _results_text(results),
        "\n## Context (fetched again, after the maker's turn)",
        context_text or "_(none)_",
        _boundaries_text(loop.boundaries),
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
    directly (tests use a fake one).
    """
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        out("cannot read %s: %s" % (path, e))
        return EXIT_REFUSED

    # Pre-flight: refuse to run an invalid loop (the "don't fall flat" gate).
    diags = lint_text(text, load_schema())
    errors = [d for d in diags if d.severity == "error"]
    if errors:
        out("Refusing to run %s — %d error(s). Fix them first (`slac lint %s`):"
            % (path, len(errors), path))
        for d in errors:
            out("  %s: %s" % (d.name, d.message))
        return EXIT_REFUSED
    for d in diags:
        out("warning: %s: %s" % (d.name, d.message))

    loop = loop_mod.load(path, text)
    for note in loop.notes:
        out("note: %s" % note)
    # Honor an explicit --max-iter (even 0); else the loop's value; else a backstop.
    if max_iter is None:
        max_iter = loop.max_iterations
    if max_iter is None and loop.budget_minutes is None and loop.budget_tokens is None:
        max_iter = _DEFAULT_MAX_ITER

    maker_name = maker_engine or loop.maker.engine or loop_mod.DEFAULT_ENGINE
    checker_name = None
    if loop.checker is not None:
        checker_name = checker_engine or loop.checker.engine or maker_name

    if dry_run:
        _print_plan(out, loop, maker_name, checker_name, max_iter)
        return 0

    try:
        maker_be = maker_backend or get_backend(maker_name)
        checker_be = None
        if loop.checker is not None:
            checker_be = checker_backend or get_backend(checker_name)
    except KeyError as e:
        out(str(e.args[0]) if e.args else str(e))
        return EXIT_UNAVAILABLE
    for role, be in (("maker", maker_be), ("checker", checker_be)):
        if be is not None and not be.is_available():
            out("Cannot run: %s engine unavailable — %s" % (role, be.describe()))
            return EXIT_UNAVAILABLE

    state = _Run(loop, maker_be, checker_be, maker_name, checker_name, max_iter,
                 permission_mode, out).execute()
    return TERMINAL_STATES[state]


# --------------------------------------------------------------------------- #
# The executor
# --------------------------------------------------------------------------- #
class _Run:
    def __init__(self, loop, maker_be, checker_be, maker_name, checker_name,
                 max_iter, permission_mode, out):
        self.loop = loop
        self.maker_be, self.checker_be = maker_be, checker_be
        self.maker_name, self.checker_name = maker_name, checker_name
        self.max_iter = max_iter
        self.permission_mode = permission_mode
        self.out = out
        self.calls = {"maker": 0, "checker": 0, "skipped": 0}
        self.history = []  # check-result fingerprints, for stall detection
        self.tokens = 0
        self.start = time.time()
        self.iteration = 0
        self.streak = 0

    def execute(self):
        lp = self.loop
        st = state_mod.load_state(lp.state_path)
        self.iteration, self.streak = st["iterations"], st["consecutive_green"]
        run_id = "%s-%s" % (datetime.datetime.now().strftime("%Y%m%dT%H%M%S"),
                            uuid.uuid4().hex[:6])
        state_mod.init_log(lp.state_path, lp.name, run_id)
        while True:
            cap = self._cap_reached()
            if cap:  # only before the first iteration; later ones end in _close
                if self.iteration:
                    cap += " (iterations are counted across runs in %s; delete it to " \
                           "start over)" % os.path.basename(lp.state_path)
                return self._end("exhausted", cap, completed=self.iteration)
            self.iteration += 1
            state = self._iterate()
            if state:
                return state

    # -- one iteration -------------------------------------------------------- #
    def _iterate(self):
        lp, n, out = self.loop, self.iteration, self.out
        out("\n=== Iteration %d ===" % n)
        record = {"iteration": n, "until": lp.until}

        context_text, _ = fetch_context(lp.context, lp.cwd)
        before = self._snapshot()
        out("running maker (%s)…" % self.maker_name)
        mres = self._call(self.maker_be, lp.maker,
                          _maker_prompt(lp, context_text, _read_memory(lp.state_path)))
        if not mres.ok:
            return self._end("error", "maker failed: %s" % mres.error, completed=n - 1)
        out("  maker: %s" % _oneline(mres.text))
        record["maker"] = mres.text

        tampered = protect.changed(before, self._snapshot())
        if tampered:
            record["tampered"] = tampered
            out("  ! protected path(s) changed: %s" % ", ".join(tampered))
            if protect.on_tamper(tampered, n) == "stop":
                self.streak = 0
                signals = self._base_signals({})
                record.update(signals=signals, met=False, consecutive_green=0,
                              reason="the maker changed protected paths",
                              elapsed_minutes=signals["elapsed_minutes"])
                return self._close(record, "blocked", "the maker changed protected "
                                   "path(s): %s" % ", ".join(tampered))

        results = self._run_checks()
        signals = self._base_signals(results)
        core, met, streak = self._decide(signals)

        record.update(checker="", checker_skipped=False, discarded=[])
        if lp.checker is not None and (core is UNKNOWN or met is UNKNOWN):
            outcome = self._run_checker(mres.text, results, signals, record)
            if outcome:
                return outcome
            core, met, streak = self._decide(signals)
        elif lp.checker is not None:
            self.calls["skipped"] += 1
            record["checker_skipped"] = True
            out("  checker: not called (the checks already decided `until`)")

        self.streak = streak
        signals["consecutive_green"] = streak
        reason = self._reason(met, signals)
        out("  → %s (%s)" % ("DONE" if met is True else "not yet", reason))
        record.update(signals=signals, met=met is True, reason=reason,
                      consecutive_green=streak, elapsed_minutes=signals["elapsed_minutes"],
                      checks={k: dict(r.signals(), output=r.output)
                              for k, r in results.items()})
        state, detail = self._next_state(met, results)
        return self._close(record, state, detail)

    # -- steps -------------------------------------------------------------- #
    def _snapshot(self):
        return protect.snapshot(self.loop.protect, self.loop.cwd, [self.loop.loop_file])

    def _call(self, backend, agent, prompt):
        self.calls[agent.role] += 1
        res = backend.run_agent(agent.role, prompt, model=agent.model,
                                permission_mode=self.permission_mode)
        self.tokens += res.tokens or 0
        return res

    def _run_checks(self):
        results = checks_mod.run_checks(self.loop.checks, self.loop.cwd)
        for r in results.values():
            self.out("  check %s: %s" % (r.name, r.summary()))
        return results

    def _run_checker(self, maker_text, results, signals, record):
        """Call the checker and merge what it reports into `signals` (in place).

        Engine-owned names always win: a reported value for a check, `checker`
        or an always-available signal is discarded. Returns a terminal state if
        the call failed, else None.
        """
        lp = self.loop
        fresh, _ = fetch_context(lp.context, lp.cwd)
        self.out("running checker (%s, mode %s)…" % (self.checker_name, lp.checker.mode))
        cres = self._call(self.checker_be, lp.checker,
                          _checker_prompt(lp, maker_text, results, fresh))
        if not cres.ok:
            return self._end("error", "checker failed: %s" % cres.error,
                             completed=self.iteration - 1)
        self.out("  checker: %s" % _oneline(cres.verdict or cres.text))
        reported = cres.signals
        discarded = sorted(k for k in reported if k in lp.engine_roots)
        signals.update({k: v for k, v in reported.items() if k not in lp.engine_roots})
        signals[loop_mod.CHECKER_ROOT] = (
            {"approved": cres.done} if isinstance(cres.done, bool) else {})
        record.update(checker=cres.text, discarded=discarded)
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
        tree = self.loop.condition
        core = until_mod.evaluate(tree, dict(signals, consecutive_green=_BIG))
        streak = self.streak + 1 if core is True else 0
        met = until_mod.evaluate(tree, dict(signals, consecutive_green=streak))
        return core, met, streak

    def _reason(self, met, signals):
        if met is True:
            return "until met"
        if met is False:
            return "until not met"
        missing = until_mod.unresolved(self.loop.condition, signals)
        if missing:
            return "until not met: waiting on signal %s" % ", ".join(missing)
        return "until not met: waiting on signal (a reported value has the wrong type)"

    def _next_state(self, met, results):
        if met is True:
            return "done", "`until` met at iteration %d" % self.iteration
        if self._stalled(results):
            return "stalled", ("the check results were identical for %d iterations "
                               "in a row and `until` is not met" % self.loop.stall_after)
        cap = self._cap_reached()
        if cap:
            return "exhausted", cap
        return "continue", None

    def _stalled(self, results):
        n = self.loop.stall_after
        if not n or not results:
            return False  # nothing the engine measured to compare
        self.history.append(json.dumps(checks_mod.check_signals(results), sort_keys=True))
        last = self.history[-n:]
        return len(last) == n and len(set(last)) == 1

    def _cap_reached(self):
        lp = self.loop
        if self.max_iter is not None and self.iteration >= self.max_iter:
            return "max_iterations=%s reached" % self.max_iter
        if lp.budget_minutes is not None and self._elapsed() >= lp.budget_minutes:
            return "budget minutes=%s reached" % lp.budget_minutes
        if lp.budget_tokens is not None and self.tokens >= lp.budget_tokens:
            return "budget tokens=%s reached (used %d)" % (lp.budget_tokens, self.tokens)
        return None

    def _elapsed(self):
        return int((time.time() - self.start) / 60)

    # -- endings ------------------------------------------------------------ #
    def _close(self, record, state, detail):
        """Write the iteration to log.md; finish the run if `state` is terminal."""
        record["stop_reason"] = state
        state_mod.append_iteration(self.loop.state_path, record)
        if state == "continue":
            return None
        return self._finish(state, detail)

    def _end(self, state, detail, completed):
        """Finish a run that stopped outside an iteration record."""
        state_mod.append_terminal(self.loop.state_path, {
            "state": state, "detail": detail, "iteration": completed,
            "consecutive_green": self.streak,
        })
        return self._finish(state, detail)

    def _finish(self, state, detail):
        mark = "✓" if state == "done" else "✗"
        self.out("\n%s %s (exit %d) — %s" % (mark, state, TERMINAL_STATES[state], detail))
        self.out("  model calls: maker %d, checker %d (%d skipped: decided by the "
                 "checks). log: %s" % (self.calls["maker"], self.calls["checker"],
                                       self.calls["skipped"], self.loop.state_path))
        return state


# --------------------------------------------------------------------------- #
# Dry run
# --------------------------------------------------------------------------- #
def _print_plan(out, loop, maker_name, checker_name, max_iter):
    check_names = {c.name for c in loop.checks}
    from_checks, from_models, counters = set(), set(), set()
    for root, attrs in until_mod.references(loop.condition):
        path = ".".join((root,) + attrs)
        if root in check_names:
            from_checks.add(path)
        elif root in loop_mod.ALWAYS_SIGNALS:
            counters.add(path)
        else:
            from_models.add(path)
    from_checks, from_models, counters = (sorted(from_checks), sorted(from_models),
                                          sorted(counters))

    out("Loop:    %s" % loop.name)
    out("Until:   %s" % loop.until)
    out("         %s" % ("(expression, evaluated by the engine)" if loop.is_expression
                         else "(prose: every check must pass, then the checker judges it)"))
    out("Maker:   %s%s" % (maker_name, " (%s)" % loop.maker.model if loop.maker.model else ""))
    if loop.checker is None:
        out("Checker: (none — nothing but the checks verifies the maker)")
    else:
        out("Checker: %s (%s, mode %s), called only when the checks leave `until` open"
            % (checker_name, loop.checker.model, loop.checker.mode))
    if loop.checks:
        out("Checks (run by the engine after the maker, no model):")
        for c in loop.checks:
            out("  - %s: `%s`  pass: %s  timeout: %ss" % (c.name, c.cmd, c.pass_expr, c.timeout))
    else:
        out("Checks:  (none — every fact `until` reads comes from a model)")
    out("Signals: from checks: %s" % (", ".join(from_checks) or "(none)"))
    out("         from the checker model: %s" % (", ".join(from_models) or "(none)"))
    if counters:
        out("         engine counters: %s" % ", ".join(counters))
    out("Protect: %s" % ", ".join(loop.protect + ["%s (always)" % loop.loop_file]))
    out("Stall:   %s" % ("after %d identical check results" % loop.stall_after
                         if loop.stall_after else "(off)"))
    budget = ", ".join("%s=%s" % (k, v) for k, v in (("tokens", loop.budget_tokens),
                                                    ("minutes", loop.budget_minutes)) if v)
    out("Caps:    max_iterations=%s%s" % (max_iter, ", budget: %s" % budget if budget else ""))
    out("Context sources:")
    for it in loop.context:
        if isinstance(it, str):
            it = {"cmd": it}
        kind = next(iter(it)) if isinstance(it, dict) and it else "?"
        out("  - %s: %s" % (kind, it.get(kind) if isinstance(it, dict) else it))
    out("Ends in: %s" % " | ".join("%s (%d)" % kv for kv in TERMINAL_STATES.items()))
    out("\n(dry run — nothing executed)")


__all__ = ["run", "fetch_context", "TERMINAL_STATES", "EXIT_REFUSED", "EXIT_UNAVAILABLE"]
