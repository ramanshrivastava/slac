# Changelog

All notable changes to SLAC are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> **Draft notice.** SLAC **0.1.0** is still a draft. Breaking changes to the
> language, schema, and diagnostics are possible before 1.0. Pin the `version`
> field in your loops and read this file before upgrading.

## [Unreleased] — 0.1.0

Facts come from commands, not from a model's report; and fewer model calls.

### Added
- **`checks:` — commands the engine runs after the maker.** A check `n` gives
  `until` the engine-owned signals `n.pass`, `n.exit` and `n.timed_out`. `pass` is
  a restricted expression over `exit` and `timed_out` (default `exit == 0`);
  `timeout` defaults to 600 s and kills the whole process group. Failed check
  output is written to `log.md` so the next maker turn sees why.
- **`checker.approved`** — the checker's `done` verdict, always available.
  Engine-owned signals always win: a checker-reported value for a check,
  `checker` or an always-available signal is discarded and noted in the log.
- **`protect:`** — globs the maker must not change; the loop file is always
  protected. Content-hash snapshots (works outside git) before and after each
  maker turn. The policy is one small function, `protect.on_tamper`; by default a
  change ends the run as `blocked`.
- **`stall_after:`** — end as `stalled` after N iterations in a row with identical
  check results.
- **Named terminal states and exit codes.** Every `slac run` ends in exactly one
  of `done` (0), `exhausted` (1), `error` (4), `blocked` (5), `stalled` (6),
  printed and written to the `log.md` marker. 2 (refused) and 3 (engine
  unavailable) are unchanged.
- **New diagnostics:** `SignalAttributeError` (error: `until` reads a field a
  check doesn't define, e.g. `tests.passed`), `NoChecksWarning`,
  `UnusedCheckerWarning`, `NoProtectWarning`; check names that collide with a
  signal, an always-available signal, `checker` or a keyword are a `ValueError`.
- `agents.<role>.engine` is legal in the schema (the runner already read it).
- **`slac run` — the execution engine.** Pre-flight lint gate → fetch context →
  maker → checks → checker → `until` → `log.md` → caps. The default `claude_cli`
  backend shells out to the user's logged-in `claude` CLI (no API key, no metered
  billing); `--dry-run` shows the plan without spawning anything.
- The checker is told the exact dotted signal paths `until` needs (with a nested
  JSON skeleton), so structured conditions like `answer.value == 42` resolve.

### Changed
- **`until` is evaluated by a three-valued interpreter, not `eval()`.** Signals
  not yet reported are UNKNOWN (Kleene logic). After the checks, `until` is
  evaluated with every checker signal UNKNOWN; a definite answer means **the
  checker is not called** that iteration. Stricter typing: only a real bool is a
  truth value, and comparing different kinds (`"5" >= 1`) is UNKNOWN, i.e. not
  met. `tests.pass` parses even though `pass` is a Python keyword.
- The checker now gets the context **re-fetched after the maker's turn** (it used
  to get the context the maker saw) plus the engine's check results.
- `agents.checker.mode` now changes the checker's instructions (`refute`: try to
  disprove; `confirm`: confirm from the evidence). `isolation` and `schedule` are
  announced once as not enforced by `slac run` instead of being silently ignored.
- `--maker-engine`/`--checker-engine` now override `agents.<role>.engine`; before,
  the loop file won over the CLI default.
- A prose `until` means "every check passes and the checker says done".
- The examples and the `slac new` scaffold use `checks` and `protect` and lint
  clean under `--strict`. `make lint` is strict; `make check` runs the suite under
  both YAML parsers.
- Version 0.1.0 (package, schema, scaffold, SPEC).

### Fixed
- **Both YAML paths now give the same data.** With PyYAML installed, an unquoted
  `timestamp: 2026-06-18T00:00:00Z` became a `datetime` and every example failed
  lint (`'timestamp' must be of type string`). PyYAML now runs through a
  SafeLoader that leaves timestamps as written, and parsed data is normalised
  (dates to ISO-8601 strings, keys to strings). The bundled parser uses PyYAML's
  YAML 1.1 scalar rules (`yes`, `010`, `10:30`, `1.`), handles quotes the way
  YAML does (`don't` is not a quote; `\"` and `''` escapes), and rejects what it
  cannot parse faithfully instead of guessing.
- **A YAML error is a `SLACSyntaxError` with a line number**, never a traceback.
- **`slac new` emitted invalid YAML** (`- cmd: echo "TODO: real fuel (...)"`: a
  plain value containing `': '`). PyYAML rejected it, the bundled parser accepted
  it. The scaffold now quotes it, and the bundled parser rejects the case too.
- The test suite runs under both parsers (`SLAC_NO_PYYAML=1` forces the bundled
  one); CI gains a PyYAML leg, pip caching, `concurrency` with
  `cancel-in-progress`, and a timeout on every job.
- The `log.md` state marker can no longer be cut short by a signal value that
  contains `-->`.
- Context commands that time out kill their process group, so a child process
  can't keep the run waiting.

### Planned
- A compiler: a typed plan of the loop, static bounds on model calls, and
  `slac compile --target json|claude-code|codex` with a report of every guarantee
  a target can't enforce.
- Multi-engine: a `codex_cli` backend so the maker and checker can run on
  different engines.
- Language: `params`/variables, fan-out, composition/sub-loops.
- Editor support — syntax highlighting and inline diagnostics for `.slac.md`.

## [0.0.1] - 2026-06-18

First public draft: the language, its compiler front-end, and the tooling to
write and validate loops.

### Added
- **SLAC language specification** ([SPEC.md](./SPEC.md)) — the normative
  reference: file format (`.slac.md` = markdown + YAML frontmatter), the OKF
  profile (`type: slac.loop`), the frontmatter and body field reference, the
  two-form `until` condition (machine-evaluated expression over a signal
  namespace, or checker-judged prose), three-tier `boundaries`, the validation
  model, and the execution lifecycle.
- **JSON Schema type-check layer** (`src/slac/slac.schema.json`) — validates the
  frontmatter: required keys, types, enum values, and `additionalProperties:
  false` (so typos like `untill:` are caught).
- **Zero-dependency linter** (stock Python 3.8+; uses `pyyaml` if present)
  running **three ordered stages** that stop at the first hard failure:
  **OKF conformance → schema type-check → semantic lint**. Diagnostics read like
  a **Python traceback**, not numeric codes — errors named like Python
  exceptions (`SLACSyntaxError`, `MissingFieldError`, `UnknownFieldError`,
  `TypeError`, `ValueError`) that **halt**, and warnings (`NoCheckerWarning`,
  `NoStateWarning`, `UnreachableStopWarning`, `NoBoundaryWarning`,
  `RunawayWarning`) that **notify**. Every finding carries a `fixSafety` label
  (`safe` / `review` / `needs-human`). `--json` emits machine-readable findings
  so an agent can auto-apply the `safe` fixes; `--strict` promotes warnings to
  errors for CI.
- **`slac` CLI** (`src/slac/cli.py`) — `slac lint` (type-check + lint, with
  `--json` and `--strict`), `slac new` (scaffold a starter loop that lints
  clean), and `slac explain` (describe a diagnostic, or list them all).
- **Three worked examples** + **OKF index** (`examples/`) — `pr_babysitter`,
  `bug_fixer`, and `flaky_hunter`, plus an `index.md` directory ("loopbook").
- **Engine mappings** (`mappings/`) — field-by-field lowering onto **Claude Code
  `/loop`** (cron + subagents) and **OpenAI Codex `/goal`** (objective +
  budget + `spawn_agent`), each documenting what the engine **cannot yet
  enforce** — notably, neither enforces a separate checker.
- **Claude Code integration skill**
  (`integrations/claude-code/SKILL.md`) — teaches an agent to consume a
  `.slac.md`: validate with `slac lint`, then drive the loop on `/loop`.
- **Test suite** (`tests/test_linter.py`) — stdlib `unittest`, zero deps.
- **Makefile** and **pre-commit** config — `make check` (lint + test) is what CI
  runs.

[Unreleased]: https://github.com/ramanshrivastava/slac/compare/v0.0.1...HEAD
[0.0.1]: https://github.com/ramanshrivastava/slac/releases/tag/v0.0.1
