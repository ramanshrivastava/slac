# SLAC — Structured Language for Agentic Coding

[![version](https://img.shields.io/badge/spec-v0.1.0-blue)](./SPEC.md)
[![license](https://img.shields.io/badge/license-Apache--2.0-green)](./LICENSE)
[![OKF profile](https://img.shields.io/badge/OKF-profile-4285F4?logo=google&logoColor=white)](https://github.com/GoogleCloudPlatform/knowledge-catalog/tree/main/okf)
[![zero deps](https://img.shields.io/badge/linter-zero--dependency-purple)](./linter/slac_lint.py)

**SLAC is a small, declarative language for *agentic coding loops*.** You write
*what* a loop should achieve, *who* does the work, *which commands* prove it, and
*when* it's done — in a single markdown file. A validator checks the loop is
well-formed *before* an agent runs it, and `slac run` executes it: the engine runs
your checks itself, so "the tests pass" is an exit code, not a model's claim.

A SLAC file is just **markdown + YAML frontmatter** — it is a valid
[Open Knowledge Format](https://github.com/GoogleCloudPlatform/knowledge-catalog/tree/main/okf)
document (`type: slac.loop`), so any OKF-aware agent can read it, and a SLAC engine
can execute it.

## Supported engines

SLAC is **tool-agnostic**: `slac run` executes a loop on the `claude` CLI, and the
guides in [`mappings/`](./mappings) lower the same `.slac.md` by hand onto the loop
primitives of the agent harnesses people actually use.

[![Claude Code](https://img.shields.io/badge/Claude%20Code-%2Floop-D97757?logo=anthropic&logoColor=white)](./mappings/claude-code.md)
[![OpenAI Codex](https://img.shields.io/badge/OpenAI%20Codex-%2Fgoal-412991?logo=openai&logoColor=white)](./mappings/codex.md)

| Engine | SLAC lowers to | Mapping |
|---|---|---|
| <img src="https://img.shields.io/badge/Claude%20Code-D97757?logo=anthropic&logoColor=white" alt="Claude Code" height="18"> | `/loop` cron (`CronTask`) + subagents | [mappings/claude-code.md](./mappings/claude-code.md) |
| <img src="https://img.shields.io/badge/OpenAI%20Codex-412991?logo=openai&logoColor=white" alt="Codex" height="18"> | `/goal` (objective + budget) + `spawn_agent` | [mappings/codex.md](./mappings/codex.md) |

> Each mapping also documents what the engine **cannot enforce** on its own:
> engine-run checks, protected paths, hard caps and named terminal states (see
> below).

## A loop in 25 lines

```markdown
---
type: slac.loop
loop: pr_babysitter
context:
  - cmd: gh pr checks
  - signal: api                     # the checker reports api.unchanged
checks:                             # the ENGINE runs these after every maker turn
  tests: { cmd: pytest -q }
  lint:  { cmd: ruff check . }
protect: ["tests/**", ".github/**"] # the maker may not edit these (or this file)
agents:
  maker:   { model: opus }
  checker: { model: opus, mode: refute }   # a SEPARATE agent judges the rest
until: tests.pass and lint.pass and api.unchanged and consecutive_green >= 2
boundaries:
  never: [edit the public API, skip tests]
max_iterations: 20
stall_after: 3
---

# Goal
Get this PR's CI green without changing public behavior.
```

While `tests.pass` or `lint.pass` is false, `until` is already decided, so the
checker model **is not called** for that iteration. It is called only when the
commands pass and a judgment is left (`api.unchanged`).

## Why SLAC exists

The loop tools that ship today, as we read them:

- **Claude Code `/loop`** is interval cron — it reschedules a prompt and expires
  after ~7 days. It never evaluates whether the goal was met.
- **Claude Code `/goal`** does separate the maker from the judge: a small model
  reads the transcript and decides whether the condition holds. But it only reads
  the transcript and cannot run commands, so "the tests pass" is whatever the
  transcript says.
- **Codex `/goal`** lets the working model mark its own goal `complete`
  (see [mappings/codex.md](./mappings/codex.md)).

So a separate judge is no longer what sets SLAC apart. What does:

- **Engine-run checks.** `checks:` are commands the engine runs itself after the
  maker. Their exit codes are facts that no model reports and no model can
  override; the checker judges only what a command can't. A red test suite costs
  no checker call.
- **Hard caps and named endings.** `max_iterations`, `budget` and `stall_after`
  are enforced by the engine, and every run ends in exactly one state — `done`,
  `exhausted`, `error`, `blocked` or `stalled` — with its own exit code.
- **Tamper protection.** `protect:` paths, and the loop file itself, are hashed
  before and after each maker turn. Editing the tests to get to green ends the
  run as `blocked`.
- **A portable file.** One `.slac.md`, linted before it runs, readable by any
  OKF-aware agent, runnable with `slac run`, and lowered by hand onto `/loop` or
  `/goal` with the guides in [`mappings/`](./mappings).

See [SPEC.md](./SPEC.md) for the full language.

## Install

The linter is **zero-dependency** — stock Python 3.8+. (`pyyaml` is used
automatically if present for maximal YAML coverage; otherwise a bundled parser
handles the SLAC subset.)

```bash
# one-line install (wraps pipx)
curl -fsSL https://raw.githubusercontent.com/ramanshrivastava/slac/main/install.sh | bash

# …or pick a package manager
pipx install slac-lang     # recommended: isolated CLI on your PATH (installs the `slac` command)
pip install slac-lang      # into the current environment

# …or no install at all — run straight from a clone
python3 linter/slac_lint.py examples/*.slac.md
```

> **Distribution status:** the package is built for **PyPI** as
> `slac-lang` (the bare name `slac` is blocked by PyPI as too similar to an
> existing project; the installed **command is still `slac`**); `pipx`/`pip` are the primary
> channels and the `curl … | bash` script just wraps `pipx`. A **Homebrew** tap is
> planned once there's a tagged release. Nothing is published yet — these are the
> targets, and `install.sh` already installs from a local clone today.

## Use the `slac` CLI

```bash
slac lint examples/*.slac.md              # validate (type-check + lint)
slac lint --json my_loop.slac.md          # machine-readable findings (agents auto-fix the `safe` ones)
slac lint --strict examples/*.slac.md     # CI mode: warnings become errors
slac new my_loop                          # scaffold a starter loop that lints clean
slac explain NoCheckerWarning             # what a diagnostic means (or list them all)
slac run my_loop.slac.md --dry-run        # show the execution plan, run nothing
slac run my_loop.slac.md                  # execute: maker -> checks -> checker -> until
```

`slac run` executes a loop on the **CLI you're already logged into** — by default
it shells out to `claude` (no API key, no separate billing). It refuses to run a
loop that doesn't lint clean (exit 2). Each iteration it runs the maker, checks
that no protected path changed, runs your `checks`, and calls the **separate**
checker only if the checks leave `until` undecided; then it records the turn in
`log.md`. The run ends in one named state with its own exit code: `done` 0,
`exhausted` 1, `error` 4, `blocked` 5, `stalled` 6 (3: engine unavailable). A
`codex_cli` backend is next.

Diagnostics read like a **Python traceback**, not a barcode — errors are named
like Python exceptions (`MissingFieldError`, `UnknownFieldError`, `TypeError`)
and **halt** the loop; warnings (`NoCheckerWarning`, `RunawayWarning`) **notify**
but let it run. Loops written for v0.0.1 keep working and get a
`NoChecksWarning`. See [linter/rules.md](./linter/rules.md).

## Use it from an agent

A `.slac.md` is a loop *definition*; an agent harness *runs* it. The bundled
[Claude Code skill](./integrations/claude-code/SKILL.md) teaches an agent to
consume one: validate with `slac lint`, then run it with `slac run`, or drive it
by hand (fetch context → run the maker → run the checks as commands → run a
**separate** checker → evaluate `until` → repeat) on `/loop`. Drop it in `~/.claude/skills/run-slac-loop/` and say *"run this
loop."* See [`mappings/`](./mappings) for the field-by-field lowering onto Claude
Code `/loop` and Codex `/goal`.

## Repository layout

```
slac/
  SPEC.md                    the language definition (fields, semantics, lifecycle)
  pyproject.toml             packaging — installs the `slac` CLI
  src/slac/
    cli.py                   the `slac` command (lint / run / new / explain)
    frontmatter.py           split + parse (PyYAML or the bundled parser, same data)
    linter.py                zero-dependency validator (OKF → schema → semantic)
    slac.schema.json         JSON Schema for the frontmatter (the type-check)
    until.py                 the `until` grammar + three-valued interpreter (no eval)
    loop.py                  a validated file -> the typed Loop the runner executes
    runner.py                `slac run`: the iteration, terminal states
    checks.py  shell.py      engine-run checks
    protect.py               snapshots + the tamper policy (on_tamper)
    state.py                 log.md read/write
    backends/                one agent turn per engine (claude_cli)
  linter/slac_lint.py        back-compat shim (zero-install entry point)
  linter/rules.md            every diagnostic, with rationale
  tests/                     the test suite (stdlib unittest, fake backend)
  examples/
    index.md                 OKF directory index (the "loopbook")
    pr_babysitter.slac.md
    bug_fixer.slac.md
    flaky_hunter.slac.md
  mappings/
    claude-code.md           how SLAC lowers onto /loop
    codex.md                 how SLAC lowers onto /goal
  integrations/
    claude-code/SKILL.md     skill: teach an agent to run a .slac.md loop
  Makefile  .pre-commit-config.yaml
```

## Relationship to OKF

[Open Knowledge Format](https://github.com/GoogleCloudPlatform/knowledge-catalog/tree/main/okf)
(Google Cloud, 2026) standardizes *curated knowledge for agents* as markdown +
frontmatter. **OKF is the fuel; SLAC is the loop that consumes it.** SLAC is an
OKF *profile*: every loop sets the required `type` field to `slac.loop`, reuses
OKF's optional fields (`title`, `description`, `tags`, `timestamp`), and uses OKF's
reserved `log.md` as the loop's on-disk memory between runs.

## License

[Apache-2.0](./LICENSE) — matching OKF, to keep the ecosystem interoperable.
