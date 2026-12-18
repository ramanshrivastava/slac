# Running a SLAC loop in Codex

A `.slac.md` file is a **loop definition**, not something you execute line by line.
Your job is to be the *engine*: validate it, then drive the loop the spec describes,
on top of a Codex goal, while patching the one place a goal is unsafe: in Codex
the model doing the work also marks the goal complete.

> What is verified about Codex goals (official cookbook, "Using goals in Codex"):
> `/goal <outcome>` sets a goal; `/goal`, `/goal pause`, `/goal resume` and
> `/goal clear` manage it; the working model marks it complete "only when the
> evidence supports completion", so verification is written into the goal text;
> a goal can be budget-limited, and when the budget is reached Codex stops
> substantive work and summarises; goals are persisted thread state (Codex
> 0.128.0+). **Unverified**, so do not rely on it: how a budget is set and its
> unit, flags, headless / `codex exec` use, goal tool names, and any turn or time
> limit. See `mappings/codex.md`.

## Step 1 — Validate first (never skip)

A malformed loop wastes a run. Always lint before executing:

```bash
slac lint --json THE_FILE.slac.md      # or: python3 path/to/linter/slac_lint.py --json THE_FILE.slac.md
```

- Any **error** (`MissingFieldError`, `UnknownFieldError`, `TypeError`,
  `ValueError`, `SLACSyntaxError`, `SignalAttributeError`) → **do not run**. Fix
  it. For findings with `"fixSafety": "safe"` (e.g. a key typo) you may apply the
  fix yourself; for `review`/`needs-human`, ask the user.
- **Warnings** (`NoCheckerWarning`, `NoChecksWarning`, etc.) → surface them, but
  you may proceed if the user accepts the risk.

## Step 2 — Get the goal text, and read its loss report

```bash
slac compile THE_FILE.slac.md --target codex
```

This prints the `/goal` objective (the goal, the maker's instructions, the checks
to run and print, the protected paths, the boundaries, and "mark this goal
complete only when `until` holds, verified by …"), the token budget if the loop
has one, and a **loss report**: every guarantee `slac run` enforces that a Codex
goal cannot. **Show the loss report to the user** before setting the goal. The
biggest item: there is no separate checker; the working model judges itself.

`slac compile THE_FILE.slac.md --target json` gives the loop's typed plan (steps,
signals, caps, protected paths) if you need it in machine-readable form.

## Step 3 — Execute the loop

Each iteration:

1. Read `state` (`log.md`) so the loop remembers prior runs.
2. Fetch `context` fresh: run each `cmd`, read each `file`/`okf`.
3. Do the **maker**'s work, within `boundaries`. Do not change any `protect`
   path or the loop file.
4. Run every **check** yourself, as a command, and record its exit code. Its
   `pass` rule (default `exit == 0`) decides `<name>.pass`. Never estimate a
   check's result; run it.
5. If the checks already decide `until` (e.g. a check in an `and` failed), the
   checker is not needed this iteration. Otherwise the loop's **checker** must
   judge what the checks can't, using its `mode` and instructions. If you can
   have a separate agent do that, do; if not, tell the user the checker is
   being done by the same model, as the loss report says.
6. Evaluate `until`. Mark the goal complete **only** when it holds, and append
   the outcome to `state`.
7. Otherwise append progress (including failed check output) to `state`, and stop
   at `max_iterations`, at the budget, or after `stall_after` identical check
   results.

If the `slac` CLI and the Claude CLI are available, `slac run THE_FILE.slac.md`
does all of this with real guarantees: engine-run checks, a separate checker,
`protect`, hard caps and one named terminal state. A Codex backend for `slac run`
is planned.

## The one rule that matters

In Codex the working model marks its own goal complete. **SLAC forbids the maker
self-declaring done.** Do not mark the goal complete because the work looks
finished: mark it complete when the checks you ran pass and the checker's
judgment says `until` holds.
