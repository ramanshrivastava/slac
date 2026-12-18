---
name: run-slac-loop
description: >
  Run an agentic coding loop defined in a .slac.md file. Use when the user asks
  to "run", "start", or "kick off" a SLAC loop, or points at a *.slac.md file.
  Validates the loop, then executes it with `slac run`, compiles it onto /goal
  with `slac compile`, or drives the maker, the engine-run checks and a separate
  checker subagent by hand.
---

# Running a SLAC loop in Claude Code

A `.slac.md` file is a **loop definition**, not something you execute line by line.
Your job is to be the *engine*: validate it, then drive the loop the spec describes.

## Step 1 — Validate first (never skip)

A malformed loop wastes a run. Always lint before executing:

```bash
slac lint --json THE_FILE.slac.md      # or: python3 path/to/linter/slac_lint.py --json THE_FILE.slac.md
```

- Any **error** (`MissingFieldError`, `UnknownFieldError`, `TypeError`,
  `ValueError`, `SLACSyntaxError`) → **do not run**. Fix it. For findings with
  `"fixSafety": "safe"` (e.g. a key typo) you may apply the fix yourself; for
  `review`/`needs-human`, ask the user.
- **Warnings** (`NoCheckerWarning`, `NoChecksWarning`, etc.) → surface them, but
  you may proceed if the user accepts the risk.

## Step 2 — Prefer `slac run`

If the `slac` CLI is installed, run the loop with it: it enforces everything below
(checks, protected paths, caps, terminal states) and is the reference behaviour.

```bash
slac run THE_FILE.slac.md --dry-run   # show the plan: checks, signals, caps
slac run THE_FILE.slac.md             # exit 0 done, 1 exhausted, 4 error, 5 blocked, 6 stalled
```

`--dry-run` also shows the loop's static bounds: the best and worst case number
of model calls, which signals the engine owns, and which steps never call a model.

Only drive the loop by hand (Steps 3–4) when the user wants it to run inside this
session.

### Or compile it onto `/goal`

```bash
slac compile THE_FILE.slac.md --target claude-code > goal.sh
```

This writes a `sh` script: a maker prompt that has the agent run every check and
print `SLAC-CHECK <name> exit=<code> timed_out=<true|false>`, and a `/goal`
condition (at most 4,000 characters) over those lines. `sh goal.sh` runs it
headless (`claude -p "/goal …" --permission-mode auto`); its header says how to
set the goal in an interactive session instead. **Read the script's LOSS REPORT
to the user first.** `/goal`'s evaluator reads only the conversation, so the
checks become the agent's claims, and `protect`, `budget`, `stall_after` and the
terminal states are not enforced.

## Step 3 — Read the loop into a run plan

`slac compile THE_FILE.slac.md --target json` prints the loop's typed plan
(`slac.plan/1`): the steps in order, the checks, the signals with their owners,
the caps and the protected paths. Use it, or parse the frontmatter + body and
extract:

- `# Goal` and `agents.maker.instructions` → the maker's task
- `context` → fetch each item (`cmd` output, `file` globs, `okf` links, `mcp`
  queries) fresh **every iteration**
- `checks` → shell commands **you** run after the maker, with the Bash tool. Their
  exit codes are facts: `tests.pass` is `exit == 0` (or the check's `pass`).
  Never ask a model what a check returned, and never take the maker's word for it.
- `protect` (+ the loop file) → paths the maker must not change. Hash them before
  the maker's turn and compare after; a change ends the run as `blocked`.
- `agents.checker` → a SEPARATE verifier (different instructions, often
  `mode: refute`). **Never let the maker decide it's done.**
- `until` → the stop condition (a Python boolean over signals, or prose)
- `boundaries` → `never` = hard rules, `ask` = pause for approval, `always` = do freely
- `state` (default `./log.md`) → read it at the start of each iteration
- `max_iterations` / `budget` → hard caps

## Step 4 — Execute the loop

Each iteration:

1. Read `state` (`log.md`) so you remember prior runs.
2. Fetch `context`.
3. Run the **maker** as a subagent, within `boundaries`. Then check `protect`.
4. Run every **check** yourself and record `pass`/`exit`/`timed_out`.
5. If `until` is already decided by the checks (e.g. `tests.pass and …` with a
   failing test), **skip the checker**. Otherwise run the **checker** as a
   *separate* subagent with the check results and freshly fetched context; have
   it report the model signals `until` reads (e.g. `api.unchanged`) and `done`
   (`checker.approved`), or judge a prose `until`.
6. Evaluate `until`. If met → **STOP (done)**. Append the outcome to `state`.
7. Else append progress (including failed check output) to `state`, and stop as
   **exhausted** at `max_iterations`/`budget`, or **stalled** after `stall_after`
   identical check results.

If the loop has a `schedule`, register it with `/loop` so it re-fires on cadence;
the per-fire prompt is the maker task plus the freshly fetched context.

## The two rules that matter

1. **Facts come from commands.** Whatever a check can establish, you establish by
   running it, not by asking a model.
2. **The maker never judges its own work.** The maker and checker MUST be
   different agents with different instructions. Claude Code's `/loop` does not
   enforce this on its own.

See `mappings/claude-code.md` in the SLAC repo for the field-by-field lowering onto
`CronTask` and subagents.
