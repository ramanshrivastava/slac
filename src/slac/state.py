"""Read and write a loop's on-disk memory (`log.md`).

`log.md` is the OKF-reserved file SLAC uses as the loop's state between runs.
It is human-readable markdown: one `## Iteration N` section per turn, plus a
`## Run ended` section when a run stops outside an iteration. Every section
ends with one machine-readable HTML-comment marker (`<!-- slac-state {...} -->`)
that `load_state` reads, so agent output that happens to contain
`## Iteration 999` or `- consecutive_green: 7` can never corrupt the counters.

The marker carries the run's state: `continue`, or the terminal state the run
ended in (`done`, `exhausted`, `error`, `blocked`, `stalled`).
"""

import json
import os
import re

# The state marker is written by us at the end of each section; agent text is
# written before it, so the LAST marker in the file is always the latest one.
_STATE_RE = re.compile(r"<!-- slac-state (.*?) -->", re.DOTALL)


def load_state(path):
    """Return {iterations, consecutive_green, last_signals, state} from a log."""
    empty = {"iterations": 0, "consecutive_green": 0, "last_signals": {}, "state": None}
    if not path or not os.path.exists(path):
        return empty
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    markers = _STATE_RE.findall(text)
    if not markers:
        return empty
    try:
        st = json.loads(markers[-1])
    except ValueError:
        return empty
    sig = st.get("signals")
    return {
        "iterations": int(st.get("iteration", 0)),
        "consecutive_green": int(st.get("consecutive_green", 0)),
        "last_signals": sig if isinstance(sig, dict) else {},
        "state": st.get("state"),
    }


def init_log(path, loop, run_id):
    """Create the log header if the file doesn't already exist."""
    if os.path.exists(path):
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "---\n"
            "type: okf.log\n"
            "loop: %s\n"
            "run_id: %s\n"
            "---\n\n"
            "# Execution Log\n\n" % (loop, run_id)
        )


def append_iteration(path, record):
    """Append one iteration section.

    record: {iteration, maker, checker, signals, until, met, stop_reason,
             consecutive_green, elapsed_minutes} and optionally
             {reason, checks, checker_skipped, tampered, discarded}.
    `checks` maps a name to {pass, exit, timed_out, output}.
    """
    state = record.get("stop_reason") or "continue"
    checks = record.get("checks") or {}
    lines = [
        "## Iteration %d" % record["iteration"],
        "",
        "- elapsed_minutes: %s" % record.get("elapsed_minutes", 0),
        "- consecutive_green: %s" % record.get("consecutive_green", 0),
        "- until: `%s`" % record.get("until", ""),
        "- met: %s%s" % (bool(record.get("met")),
                         " (%s)" % record["reason"] if record.get("reason") else ""),
        "- stop_reason: %s" % state,
        "",
        "**Maker**",
        "",
        (record.get("maker") or "").strip() or "_(no output)_",
        "",
    ]
    if record.get("tampered"):
        lines += ["**Protected paths changed by the maker**", ""]
        lines += ["- `%s`" % p for p in record["tampered"]] + [""]
    if checks:
        lines += _checks_lines(checks)
    lines += ["**Checker**", ""]
    if state == "blocked":
        lines.append("_(not called: the run was blocked)_")
    elif record.get("checker_skipped"):
        lines.append("_(not called: the engine checks already decided `until`)_")
    else:
        lines.append((record.get("checker") or "").strip() or "_(no output)_")
    lines.append("")
    if record.get("discarded"):
        lines += ["_Ignored checker-reported values for engine-owned signals: %s_"
                  % ", ".join(record["discarded"]), ""]
    lines += ["**Signals**", "", "```json",
              json.dumps(record.get("signals") or {}, indent=2, sort_keys=True), "```"]
    lines.append(_marker(record["iteration"], record.get("consecutive_green", 0),
                         record.get("signals") or {}, state, checks))
    _append(path, lines)


def append_terminal(path, record):
    """Append a section for a run that ended outside an iteration.

    record: {state, detail, iteration (last completed), consecutive_green,
             signals?}
    """
    lines = [
        "## Run ended: %s" % record["state"],
        "",
        record.get("detail") or "",
        "",
        _marker(record.get("iteration", 0), record.get("consecutive_green", 0),
                record.get("signals") or {}, record["state"], {}),
    ]
    _append(path, lines)


def _checks_lines(checks):
    lines = ["**Checks** (run by the engine, not reported by a model)", ""]
    for name, c in checks.items():
        status = "PASS" if c.get("pass") else "FAIL"
        lines.append("- `%s`: %s (exit %s%s)" % (
            name, status, c.get("exit"), ", timed out" if c.get("timed_out") else ""))
    lines.append("")
    for name, c in checks.items():
        if not c.get("pass") and (c.get("output") or "").strip():
            fence = _fence(c["output"])
            lines += ["`%s` output (tail):" % name, "", fence + "text",
                      c["output"].rstrip(), fence, ""]
    return lines


def _fence(text):
    """A code fence longer than any backtick run inside `text`."""
    longest = max([len(m) for m in re.findall(r"`+", text)] or [0])
    return "`" * max(3, longest + 1)


def _marker(iteration, consecutive_green, signals, state, checks):
    data = {
        "iteration": iteration,
        "consecutive_green": consecutive_green,
        "signals": signals,
        "state": state,
        "checks": {n: {k: c.get(k) for k in ("pass", "exit", "timed_out")}
                   for n, c in checks.items()},
    }
    text = json.dumps(data, sort_keys=True)
    # Escape '<' and '>' (valid JSON escapes) so a value like "a --> b" can't
    # end the HTML comment early and corrupt load_state.
    text = text.replace("<", "\\u003c").replace(">", "\\u003e")
    return "<!-- slac-state %s -->" % text


def _append(path, lines):
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n\n")
