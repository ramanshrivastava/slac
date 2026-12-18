# SLAC Specification — v0.1.0

**Structured Language for Agentic Coding**

> Status: draft (v0.1.0). The language is small on purpose. This document is the
> normative reference; the JSON Schema (`src/slac/slac.schema.json`) and the linter
> (`src/slac/linter.py`, exposed as `slac lint`) implement it, `slac run`
> (`src/slac/runner.py`) executes it, and `slac compile` (§9) lowers it to a typed
> plan or onto another engine.

---

## 1. What SLAC is (and isn't)

SLAC is a **declarative language for describing agentic coding loops**. A *loop* is
a recurring goal: an agent is given a goal, fetches context, does work, and a check
decides whether the goal is met — repeating until it is (or a limit is hit).

SLAC describes **what the loop is**. Running a loop is the job of an **engine**:
`slac run` (bundled), or an agent harness such as Claude Code or Codex that a loop
is lowered onto with `slac compile` (§9) or by hand (see `mappings/`). This is the
same split every programming language has:

```
  LANGUAGE = a spec (what is valid)      ENGINE = the thing that runs it
  Python grammar        + CPython
  ECMAScript            + V8
  ───────────────────────────────────────────────
  SLAC (this document)  + slac run, or an agent harness (/loop, /goal, …)
```

### Facts come from commands, judgment from a model

The thing that finally does the work in a SLAC loop is an **LLM**, which is
non-deterministic, so **outcome-correctness cannot be proven before the run**. The
linter can only prove the loop is *well-formed*. Whether the loop *succeeded* is
decided at runtime, from two sources that SLAC keeps apart:

- **Checks** — commands the **engine** runs after the maker (`pytest -q`,
  `ruff check .`). Their exit codes are facts no model reports, and no model can
  override.
- **The checker** — a **separate** agent that judges what a command can't (did the
  public API change? is the regression test meaningful?). Its verdict is
  `checker.approved`.

The maker never decides it is done. Model calls are the cost of a loop (SLAC's own
work takes milliseconds), so the engine calls the checker **only when the checks
leave the answer open**: a red test suite costs no checker call.

---

## 2. File format

A SLAC loop is a single UTF-8 text file with the extension **`.slac.md`**. It has
two parts:

1. **YAML frontmatter** — a `---`-delimited block at the very top. Structured,
   machine-checked configuration.
2. **Markdown body** — prose the agent reads, beginning after the closing `---`.

```markdown
---
type: slac.loop
loop: my_loop
until: tests.pass and checker.approved
context: [ ... ]
checks: { tests: { cmd: pytest -q } }
agents: { maker: { ... }, checker: { ... } }
---

# Goal
<prose>
```

The frontmatter is YAML 1.1 as PyYAML reads it, minus timestamp resolution: an
unquoted `timestamp: 2026-06-18T00:00:00Z` stays a string. When PyYAML is not
installed, a bundled parser reads the same subset and gives the same data; it
refuses (with a line number) what it can't read the same way, such as a plain
value containing `': '`, anchors and aliases, or multi-line flow collections.
Quote values that contain `': '`.

### 2.1 OKF profile

A `.slac.md` file is a valid **Open Knowledge Format** document. SLAC is an OKF
*profile*: it satisfies OKF's single requirement (a `type` field) by fixing
`type: slac.loop`, and it reuses OKF's reserved optional fields. Consequences:

- Any OKF-aware agent can *read* a SLAC file as a knowledge concept.
- OKF's reserved **`log.md`** is the conventional `state` file (the loop's memory).
- OKF's reserved **`index.md`** lists the loops in a directory (a "loopbook").
- A directory of loops + knowledge is a single OKF bundle: **OKF is the fuel,
  SLAC is the loop that consumes it.**

---

## 3. Frontmatter reference

Legend: **R** = required (else `MissingFieldError`); **O** = optional;
**O‡** = optional but its absence raises a *warning* (a footgun).

| field | type | req | meaning |
|---|---|:---:|---|
| `type` | const `"slac.loop"` | **R** | OKF discriminator. Any other value → `ValueError`. |
| `loop` | string (snake_case) | **R** | Unique loop id, like a Python module name. |
| `until` | string | **R** | Stop condition. See §5. Absent → `MissingFieldError` (a loop with no stop is a "slop cannon"). |
| `context` | list | **R** | The fuel. Items are `{cmd: ...}`, `{file: glob}`, `{signal: name}`, `{okf: path}`, or `{mcp: query}`. Absent/empty → `MissingFieldError`. |
| `checks` | mapping name → check | **O‡** | Commands the **engine** runs after the maker (§3.2). Without a check in `until` → `NoChecksWarning`. |
| `protect` | list of globs | **O‡** | Paths the maker must not change (§6.1). `checks` without `protect` → `NoProtectWarning`. |
| `stall_after` | integer ≥ 2 | **O** | End in `stalled` after this many iterations in a row with identical check results (§8). |
| `agents` | mapping | **R** | Must contain `maker`. |
| `agents.maker` | mapping `{model, instructions?, engine?}` | **R** | The implementer. |
| `agents.checker` | mapping `{model, mode?, instructions?, engine?}` | **O‡** | The separate verifier. Absent → `NoCheckerWarning`. `mode` ∈ `{refute, confirm}` (default `refute`). |
| `agents.<role>.engine` | string | **O** | The backend that runs this agent (e.g. `claude_cli`). A `--maker-engine`/`--checker-engine` flag overrides it; the checker defaults to the maker's engine. |
| `state` | path (string) | **O‡** | On-disk memory between runs. Defaults to sibling `log.md`. Absent → `NoStateWarning`. |
| `boundaries` | mapping `{always?, ask?, never?}` of string-lists | **O‡** | Three-tier safety (§6). No `never` list → `NoBoundaryWarning`. |
| `schedule` | string | **O** | Cadence for automation, e.g. `"15m"`, `"daily"`, or a 5-field cron. Not enforced by `slac run` (§8.4). |
| `isolation` | enum `none \| worktree` | **O** | Parallel-safety. Default `none`. Other value → `ValueError`. `worktree` is not enforced by `slac run` (§8.4). |
| `max_iterations` | integer ≥ 1 | **O‡** | Runaway backstop. Absent *and* no `budget` → `RunawayWarning`. |
| `budget` | mapping `{tokens?, minutes?}` | **O** | Resource ceiling, per run. A Codex goal can be budget-limited (§9.3). |
| `version` | string | **O** | SLAC version this file targets. Default `"0.1.0"`. |
| `title`, `description`, `tags`, `timestamp` | OKF | **O** | Inherited from OKF verbatim. |

Unknown frontmatter keys are an **error** (`UnknownFieldError`) — this is what
catches typos like `untill:`. (The schema sets `additionalProperties: false`.)

### 3.1 `context` item forms

| form | example | meaning |
|---|---|---|
| `cmd` | `{cmd: "gh pr checks"}` | A shell command; its output is fuel. |
| `file` | `{file: "src/**/*.py"}` | Files matching a glob. |
| `signal` | `{signal: "ci"}` | Declares a **model-reported** signal usable in `until` (§5). |
| `okf` | `{okf: "/knowledge/payments.md"}` | An OKF cross-link into a knowledge bundle. |
| `mcp` | `{mcp: "linear.issues(state=open)"}` | An MCP connector query. |

A bare string item is shorthand for `{cmd: "<string>"}`.

### 3.2 `checks`

```yaml
checks:
  tests: { cmd: pytest -q }       # pass defaults to `exit == 0`
  lint:
    cmd: ruff check .
    pass: exit == 0               # restricted expression over: exit, timed_out
    timeout: 300                  # seconds, default 600
```

| field | type | req | meaning |
|---|---|:---:|---|
| `cmd` | string | **R** | Shell command, run in the loop file's directory after every maker turn. |
| `pass` | string | O | When the check passes: a restricted boolean expression over `exit` (int) and `timed_out` (bool). Default `exit == 0`. Anything else (another name, a field, a call) → `ValueError`. |
| `timeout` | integer ≥ 1 | O | Seconds. Default 600. A timed-out check has `timed_out` true and `exit` 124 (as coreutils `timeout`); its whole process group is killed. |

A check named `n` defines three **engine-owned** signals for `until`:

| signal | type | meaning |
|---|---|---|
| `n.pass` | bool | its `pass` expression. Anything but a definite true is false. |
| `n.exit` | int | the command's exit code |
| `n.timed_out` | bool | whether it hit `timeout` |

Check names follow the `loop` id pattern (`^[a-z][a-z0-9_]*$`) and must not collide
with a declared `signal:`, an always-available signal, the reserved name `checker`,
or a Python keyword (`ValueError`). Reading any other field of a check in `until`
(`tests.passed`, bare `tests`) is a `SignalAttributeError`.

Checks run in declaration order. Each check's output tail (truncated) goes to the
checker's prompt, and for a failed check to `log.md`, so the next maker turn sees
why it failed. Like `context` commands, checks are shell written by the loop
author: only run loops you trust (`slac run --dry-run` lists every command).

---

## 4. Body reference

| section | req | meaning |
|---|:---:|---|
| `# Goal` | **R** | Prose objective. Absent → `MissingFieldError` (`Goal`). |
| `## Context` | O | Human elaboration of the fuel. |
| `## Evaluation` | O | How "done" is decided; elaborates `until`. |
| `## Boundaries` | O | Rationale for the three-tier rules. |
| `## Notes` | O | Anything else. |

---

## 5. The `until` condition

`until` answers *"when is this loop done?"* It has two forms; the linter picks
automatically.

### 5.1 Expression form (machine-evaluated)

A **restricted Python boolean expression** over a *signal namespace*. Example:

```yaml
until: tests.pass and lint.pass and checker.approved and consecutive_green >= 2
```

Allowed syntax (whitelist, checked via Python's `ast`):

- Boolean ops: `and`, `or`, `not`
- Comparisons: `==`, `!=`, `<`, `<=`, `>`, `>=` (chains allowed)
- Names and attribute access: `ci`, `ci.green`, `tests.pass`
- Literals: numbers, strings, `True`/`False`/`None`

**Forbidden:** function calls, subscripts, imports, comprehensions, lambdas,
conditional expressions, and any dunder (`__...__`). `pass` (a Python keyword) is
accepted as an attribute name so that `tests.pass` works.

**Signal namespace.** A name in `until` is one of:

| name | owner | type | meaning |
|---|---|---|---|
| a check `n` | engine | `n.pass` bool, `n.exit` int, `n.timed_out` bool | §3.2 |
| `checker.approved` | checker | bool | the checker's `done` verdict (always available when a checker is declared) |
| `iteration` | engine | int | Current loop count (1-based, counted across runs in `log.md`). |
| `consecutive_green` | engine | int | How many consecutive iterations met the goal so far. |
| `elapsed_minutes` | engine | int | Minutes since this run started. |
| a declared `signal` | checker | any JSON value | reported by the checker, e.g. `api.unchanged` |

**Engine-owned signals always win.** A value the checker reports for a check name,
for `checker`, or for an always-available signal is discarded (and noted in the
log). A name that is neither declared nor engine-owned →
`UnreachableStopWarning`; reading `checker.approved` with no checker declared is
also unreachable.

### 5.2 Three-valued evaluation

`until` is evaluated by a small interpreter (no `eval()`) with three truth values,
**true**, **false** and **UNKNOWN** (Kleene logic):

| | |
|---|---|
| `False and UNKNOWN` → `False` | `True or UNKNOWN` → `True` |
| `True and UNKNOWN` → `UNKNOWN` | `not UNKNOWN` → `UNKNOWN` |

- A signal nobody has reported is UNKNOWN; so is any comparison involving UNKNOWN.
- Comparisons are between values of the same kind (number, string, bool, null);
  anything else (`"5" >= 1`) is UNKNOWN. Ordering (`<` …) is for numbers and
  strings only.
- Where a truth value is needed, only a real bool counts: `"false"`, `1` or `null`
  is UNKNOWN, never true.

The engine evaluates `until` twice per iteration (§8): once after the checks with
every checker signal UNKNOWN — a definite answer means the checker is **not
called** — and once after the checker, when a remaining UNKNOWN (a missing or
wrongly-typed signal) means **not met** ("waiting on signal").

**Streak.** `consecutive_green` counts consecutive iterations whose *core*
condition held: `until` evaluated with its streak clause neutralised. A
`consecutive_green >= 2` clause therefore means "the rest of `until` held on two
iterations in a row".

### 5.3 Prose form (checker-judged)

If `until` does not parse as a whitelisted expression, it is **prose**, judged by
the checker:

```yaml
until: "the bug from the report no longer reproduces and a regression test covers it"
```

A prose `until` means: **every check passes, and the checker says done**
(`<each check>.pass and checker.approved`). The checker is called only once every
check passes. Without a checker, a prose `until` can never be met
(`NoCheckerWarning` says so). Prefer the expression form when the goal is
observable through checks.

---

## 6. Boundaries (three-tier)

From a study of 2,500+ real agent config files, the effective constraint model is
three tiers. SLAC adopts it directly:

```yaml
boundaries:
  always: [run the test suite before pushing]      # ✅ do without asking
  ask:    [changing a database schema]              # ⚠️ pause for human approval
  never:  [edit the public API, commit secrets]     # 🚫 hard stop
```

Boundaries are instructions to the agents. Omitting a `never` list raises
`NoBoundaryWarning`: a loop with no hard stops is a loop that can do anything.

### 6.1 `protect` (enforced)

`protect` is the one boundary the engine enforces itself:

```yaml
protect: ["tests/**", ".github/**", "pyproject.toml"]
```

Globs are relative to the loop file's directory: `*` (within a directory), `**`
(any depth), `?`, `[ab]`; a directory name protects everything under it. The
**loop file itself is always protected**. The engine hashes every protected file
just before the maker's turn and again right after it; a file added, removed or
modified is a change. Tool caches (`__pycache__`, `.pytest_cache`, `.mypy_cache`,
`.ruff_cache`) and `.git` are ignored. This needs no git.

What happens on a change is the **tamper policy** (`protect.on_tamper` in the
reference engine). Default: stop the run in the terminal state `blocked`
(exit 5), leave the change in place, and list it in `log.md`.

---

## 7. Validation model

The linter runs **three ordered stages and stops at the first hard failure**
(progressive validation, borrowed from zerolang):

1. **OKF conformance** — the file parses as frontmatter + body and `type` is present.
2. **Type check** — frontmatter validates against `src/slac/slac.schema.json`:
   required keys, correct types, enum values, and `additionalProperties: false`.
3. **Semantic lint** — what the schema can't see (§3 `O‡` rows, `until`
   reachability and field access, check-name collisions, `pass` expressions,
   missing `# Goal` body).

### 7.1 Diagnostics — Python's model, not numeric codes

Diagnostics are **named like Python exceptions** and split into errors and warnings,
mirroring Python's `Exception` vs `warnings` distinction:

**Errors (HALT — the loop is refused):**

| name | Python analog | when |
|---|---|---|
| `SLACSyntaxError` | `SyntaxError` | no/unclosed frontmatter, or YAML that won't parse (with its line) |
| `MissingFieldError` | `TypeError` (missing arg) | a required field/section is absent |
| `UnknownFieldError` | `NameError` | a frontmatter key isn't defined in SLAC |
| `TypeError` | `TypeError` | a field has the wrong type |
| `ValueError` | `ValueError` | a field value is out of range, not an allowed enum, or a check name collides |
| `SignalAttributeError` | `AttributeError` | `until` reads a field a check (or `checker`) does not define |

**Warnings (NOTIFY — the loop still runs):**

| name | when |
|---|---|
| `NoCheckerWarning` | `maker` present but no `checker` |
| `NoStateWarning` | no `state` set |
| `UnreachableStopWarning` | `until` names a signal nothing produces |
| `NoBoundaryWarning` | no `boundaries.never` |
| `RunawayWarning` | no `max_iterations` and no `budget` |
| `NoChecksWarning` | `until` depends only on model-reported signals (an expression reading no check, or prose with no `checks`) |
| `UnusedCheckerWarning` | a checker is declared but `until` reads no checker signal and not `checker.approved` |
| `NoProtectWarning` | `checks` present but no `protect` |

Every diagnostic carries a **`fixSafety`** label — `safe` (auto-fixable, e.g. a
key typo), `review` (needs a human glance), or `needs-human` (a real design gap).
`--json` emits `{name, message, line, fixSafety}` so an agent can apply the `safe`
fixes itself. `--strict` promotes all warnings to errors (for CI). The process exits
non-zero if any error remains. See `linter/rules.md` for each diagnostic.

---

## 8. Execution lifecycle

How a conformant engine runs a validated loop (`slac run` implements this).

### 8.1 One iteration

```
refuse the loop if `slac lint` reports any error            (exit 2)
load state (log.md): iteration count, streak
┌─► fetch context
│   snapshot protected paths ─► run the maker ─► compare
│                                 changed? ─► tamper policy (default: stop, `blocked`)
│   run checks                    (engine, no model)
│   evaluate `until` with checker signals UNKNOWN
│                                 decided? ─► the checker is NOT called
│   else: fetch context again, run the checker with the
│         check results + the fresh context
│   evaluate `until`; update the streak; append to log.md
│   met? ─► done · stalled? ─► stalled · cap reached? ─► exhausted
└── otherwise, next iteration
```

The checker sees the context as it is **after** the maker's turn, and the engine's
check results as facts it cannot change.

### 8.2 Terminal states

Every run ends in exactly **one** named state, printed and written to the log
marker:

| state | meaning | exit code |
|---|---|---|
| `done` | `until` met | 0 |
| `exhausted` | `max_iterations` or `budget` reached | 1 |
| `error` | an agent call failed | 4 |
| `blocked` | a protected path changed | 5 |
| `stalled` | `stall_after` iterations in a row with identical check results, not met | 6 |

Exit codes 2 (refused: the loop has lint errors) and 3 (an engine is unknown or
unavailable) happen before a run starts. When several apply at the end of an
iteration, the order is `done`, then `stalled`, then `exhausted`. Stall detection
compares the checks' `pass`/`exit`/`timed_out` within one run; a loop with no
checks never stalls.

### 8.3 Caps and memory

`max_iterations` counts iterations across runs (the count is kept in `log.md`;
delete it to start over). `budget.tokens` and `budget.minutes` apply to one run. A
loop with no cap at all gets a backstop of 20 iterations (in its plan, §9.1). `log.md` is
human-readable markdown with one machine-readable marker per section; its recent
tail is given to the maker each iteration as memory.

### 8.4 Settings `slac run` does not enforce

`schedule` and `isolation: worktree` are for an engine that has a scheduler or
worktrees. `slac run` runs once, now, in place, and says so once at start instead
of silently ignoring them.

---

## 9. The plan and compilation

### 9.1 One typed plan

A validated loop is lowered to one **plan** (`slac.plan/1`, `src/slac/ir.py`).
`slac run` interprets the plan and never reads the frontmatter; every compile
target reads the plan too. One iteration is an ordered list of steps, and each
step's **kind** says what it may decide:

| step | kind | calls a model | decides control flow |
|---|---|---|---|
| `context` | `EXECUTE` | never | no |
| `maker` | `GENERATE` | yes | **never**: free text; it does not choose the next step |
| `checks` | `EXECUTE` | never | through its results, which are engine-owned signals |
| `checker` | `DECIDE` | only when the checks leave `until` open | through a closed, typed output: the signal paths it `reports`, plus `checker.approved` |

The order is fixed by §8.1; `checker` is absent when no checker is declared. The
plan also carries `until` (as written, its form, the expression the engine
evaluates (a prose `until` lowers to `<each check>.pass and checker.approved`),
and its parsed tree), every signal `until` reads with its owner (`engine` or
`model`), the caps (a loop with no cap at all gets `max_iterations: 20`, marked
`backstop`), the protected paths, `state`, `boundaries`, the terminal states, and
notes on settings `slac run` does not enforce.

A plan is plain JSON and round-trips: reading back what was written gives an
equal plan. Keys derived from the rest (`until.tree`, and `analysis` when
`slac compile` adds it) are recomputed, never read back.

### 9.2 Static analysis

Computed from the plan before anything runs, and shown by `slac run --dry-run`
and `slac compile`:

- **Worst case**: the most model calls a run can make. Each iteration calls the
  maker once, plus the checker once when the checks can leave `until` open; times
  the iteration cap. **Unbounded** when there is no iteration cap (a `budget`
  stops a run, but does not bound how many calls it makes).
- **Best case**: the fewest model calls a fresh run (no `log.md` yet) needs to
  end `done`; or a statement that `done` is unreachable within the cap.
- Which signals the engine owns and which a model reports, and which steps never
  call a model (the `EXECUTE` steps, and the checker when the checks and counters
  always decide `until`).

`until` is evaluated abstractly: each signal stands for every value it could take
(a check's `pass` is true or false, its `exit` any number; a model-reported
signal is UNKNOWN before the checker and anything after it), and each
sub-expression gives the set of truth values it could have, under the Kleene
rules of §5.2. The sets over-approximate the runtime, so the bounds are safe: a
run never makes more calls than the worst case, and never ends `done` with fewer
than the best case. For `examples/pr_babysitter.slac.md`: best case 4 (two green
iterations, each needing the checker for `api.unchanged`), worst case 40.

### 9.3 `slac compile`

```
slac compile FILE --target json | claude-code | codex   [-o OUT]
```

Like `slac run`, it refuses a loop with lint errors (exit 2). A loop that cannot
be lowered onto the target is exit 1 and nothing is written. Lint warnings go to
stderr, so stdout is only the compiled output.

- **`json`**: the plan, plus its static analysis under `analysis`.
- **`claude-code`**: a POSIX `sh` script for Claude Code `/goal` (v2.1.139+). The
  `/goal` evaluator is a separate small model that judges the condition from the
  conversation only; it does not run commands or read files. So the maker prompt
  tells the agent to run every check itself each turn and print
  `SLAC-CHECK <name> exit=<code> timed_out=<true|false>`, and the condition is
  `until` over those lines, with a legend for every signal, the checker's mode and
  instructions, and `Or stop after N turns` for `max_iterations` (`/goal` has no
  default turn, token or time cap). The condition may be at most 4,000
  characters; a longer one is an error, never truncated. Run the script for the
  headless form (`claude -p "/goal <condition>" --permission-mode auto`, the
  maker prompt passed with `--append-system-prompt`), or follow its header to set
  the goal in an interactive session. A goal is session state, one per session.
- **`codex`**: the objective for Codex `/goal <outcome>` (Codex 0.128.0+). In
  Codex the **working model** marks its goal complete, when it judges the
  evidence supports it; there is no separate evaluator. So verification is
  written into the goal text: the checks to run and print, and "mark this goal
  complete only when `until` holds, verified by the SLAC-CHECK lines of your
  latest round". The output also gives `budget.tokens`, because a Codex goal can
  be budget-limited. How a budget is set and whether it counts tokens, any
  flags, headless or `codex exec` use, goal tool names and any turn or time limit
  are not in the official documentation; the output labels each one
  **UNVERIFIED**.

### 9.4 The loss report

Compiling never silently weakens a loop. Every non-JSON target ends with a
**loss report**: each guarantee `slac run` enforces that the target cannot, for
the features this loop uses, marked `LOST` (not enforced at all), `WEAKENED`
(enforced by a model, or only partly) or `CHANGED` (different behaviour).

| `slac run` guarantee | `claude-code` | `codex` |
|---|---|---|
| engine-run `checks` | WEAKENED: the agent runs them and prints the results; the evaluator reads the transcript | WEAKENED: the working model runs them and reports the results |
| a separate checker | WEAKENED: the evaluator is a separate model but cannot run commands or read files | LOST: the working model marks its own goal complete |
| `protect` | LOST | LOST |
| `max_iterations` | WEAKENED: `Or stop after N turns`, judged by the evaluator | LOST: an instruction to the model only |
| `budget.tokens` | LOST | WEAKENED: budget-limited goals exist; how to set one is unverified |
| `budget.minutes` | LOST | LOST |
| `stall_after` | LOST | LOST |
| terminal states and exit codes | LOST | LOST |
| `state` (`log.md`) | CHANGED: the session is the memory | CHANGED: the goal is thread state |

---

## 10. Versioning

SLAC uses semantic versioning. This is **v0.1.0**. Loops written for v0.0.1 still
validate and run; they get `NoChecksWarning`. A file may pin the version it targets
via the `version` field; an engine should warn on a mismatch it cannot honor.
Breaking changes are still possible before 1.0.

---

## 11. Relationship to the engines (summary)

| SLAC field | Claude Code | Codex `/goal` |
|---|---|---|
| `schedule` | `/loop` `CronTask.cron` (interval cron) | automation cadence |
| `until` | the `/goal` condition, judged by a separate small model from the transcript; it cannot run commands (`slac compile --target claude-code`) | written into the `/goal` objective; the working model marks it complete (`slac compile --target codex`) |
| `checks` | *(none — the engine must run the commands itself, or have the agent print each exit code for the evaluator to read)* | *(none)* |
| `protect` | *(none)* | *(none)* |
| `agents.maker` | the session / a subagent | the working model on the thread |
| `agents.checker` | a second subagent, or the `/goal` evaluator | *(none: the working model judges its own goal)* |
| `budget` | — (no token or time cap) | a budget-limited goal (how to set it: unverified) |
| `isolation: worktree` | (manual) | (manual) |
| `state` | disk `log.md` | disk `log.md` (vs Codex's SQLite memories) |

Full details, with sources, in `mappings/claude-code.md` and `mappings/codex.md`;
what each compile target cannot enforce is in §9.4.
