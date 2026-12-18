# SLAC diagnostics

Every check the linter (`slac_lint.py`) can emit, with rationale. Diagnostics are
named like **Python exceptions**, and split the way Python splits problems:

- **Errors** behave like a raised `Exception` — they **halt**. The loop is *refused,
  not run*. (`SLACSyntaxError`, `MissingFieldError`, `UnknownFieldError`,
  `TypeError`, `ValueError`, `SignalAttributeError`)
- **Warnings** behave like the `warnings` module — they **notify** but the loop
  still runs. (`*Warning`)

Each finding carries a **`fixSafety`** label:

| fixSafety | meaning |
|---|---|
| `safe` | mechanically fixable (e.g. a key typo, applying a default) — an agent may auto-apply |
| `review` | a human should glance at it before accepting a fix |
| `needs-human` | a real design gap; only a human can supply the missing intent |

Validation runs in three ordered stages and **stops at the first stage that
produces an error**:

1. **OKF conformance** → 2. **type check (schema)** → 3. **semantic lint**

## At a glance

| name | kind | fixSafety | when |
|---|---|---|---|
| `SLACSyntaxError` | error | needs-human | no/unclosed frontmatter, or YAML that doesn't parse |
| `MissingFieldError` | error | needs-human | a required field or the `# Goal` section is absent |
| `UnknownFieldError` | error | safe | a key SLAC doesn't define (typo) |
| `TypeError` | error | review | a field has the wrong type |
| `ValueError` | error | review | a value is out of range, not allowed, or a check name collides |
| `SignalAttributeError` | error | review | `until` reads a field a check (or `checker`) does not define |
| `NoCheckerWarning` | warning | review | no `agents.checker` |
| `NoStateWarning` | warning | safe | no `state` |
| `UnreachableStopWarning` | warning | review | `until` reads a signal nothing produces |
| `NoBoundaryWarning` | warning | review | no `boundaries.never` |
| `RunawayWarning` | warning | review | no `max_iterations` and no `budget` |
| `NoChecksWarning` | warning | needs-human | `until` depends only on model-reported signals |
| `UnusedCheckerWarning` | warning | review | a checker is declared but `until` never reads it |
| `NoProtectWarning` | warning | review | `checks` present but no `protect` |

---

## Errors (halt the loop)

### `SLACSyntaxError`  — *like Python's `SyntaxError`*
The file isn't a well-formed SLAC document at all: no opening `---`, an unclosed
frontmatter block, frontmatter that isn't a mapping, or YAML that doesn't parse.
The diagnostic carries the file line. Both YAML parsers (PyYAML and the bundled
one) refuse the same things; the common one is a plain value containing `': '`
(`- cmd: echo "TODO: x"`): quote the value.
`fixSafety: needs-human`.

### `MissingFieldError`  — *like a missing function argument (`TypeError`)*
A required field or body section is absent: `type`, `loop`, `until`, `context`,
`agents.maker`, or the `# Goal` body heading. An empty `context` list counts as
missing.
`fixSafety: needs-human`.

### `UnknownFieldError`  — *like Python's `NameError`*
A frontmatter key that SLAC doesn't define. This is what catches typos — the
linter suggests the nearest real field (`'untill' … did you mean 'until'?`).
`fixSafety: safe`.

### `TypeError`  — *same name as Python*
A field has the wrong type: `context` as a string instead of a list, `agents` as a
list instead of a mapping, a `context` item that is neither a string nor a
single-key `cmd/file/signal/okf/mcp` mapping.
`fixSafety: review`.

### `ValueError`  — *same name as Python*
A field has a valid type but a disallowed value: `type` other than `slac.loop`,
`isolation` not in `{none, worktree}`, a `loop` name that isn't snake_case, a
`max_iterations` below 1, a `stall_after` below 2, a check `timeout` below 1, a
`protect` glob outside the loop's directory. Also:

- a **check name** that collides with a declared `signal:`, an always-available
  signal (`iteration`, `consecutive_green`, `elapsed_minutes`), the reserved name
  `checker`, or a Python keyword — `until` could not tell them apart;
- a check's **`pass`** that isn't a restricted expression over `exit` and
  `timed_out` (e.g. `exit == 0`, `exit in (0, 1)` is not allowed).

`fixSafety: review`.

### `SignalAttributeError`  — *like Python's `AttributeError`*
`until` reads a field that an engine-owned name does not define. A check named
`tests` defines exactly `tests.pass`, `tests.exit` and `tests.timed_out`;
`checker` defines only `checker.approved`; `iteration`, `consecutive_green` and
`elapsed_minutes` are numbers with no fields. So `tests.passed`, bare `tests`, or
`checker.verdict` is an error: it could never have a value. The message suggests
the nearest real field.
`fixSafety: review`.

---

## Warnings (loop runs, but it's a footgun)

### `NoCheckerWarning`
A `maker` is defined but no `checker`. Nothing but the engine checks (if any)
verifies the maker's work, and nothing judges what a command can't (scope, intent,
API stability). A prose `until` can never be met without a checker.
*Fix:* add `agents.checker`. `fixSafety: review`.

### `NoStateWarning`
No `state` file. The loop forgets everything between runs ("the model forgets
between runs, so the memory has to be on disk"). It defaults to `./log.md`, but you
should set it explicitly.
*Fix:* add `state: ./log.md`. `fixSafety: safe`.

### `UnreachableStopWarning`
The `until` expression references a signal that nothing produces, so the loop can
never observe it and can never stop on it.
*Fix:* declare the signal with a `context` item `- signal: <name>`, or remove it
from `until`. `fixSafety: review`.

### `NoBoundaryWarning`
No `boundaries.never` list. A loop with no hard stops can do anything — edit public
APIs, delete tests, commit secrets.
*Fix:* add a `boundaries.never` list. `fixSafety: review`.

### `RunawayWarning`
Neither `max_iterations` nor `budget` is set. The loop can run forever.
*Fix:* add `max_iterations`, a `budget`, or both. `fixSafety: review`.

### `NoChecksWarning`
Every fact `until` depends on is reported by a model: an expression `until` reads
no check (`tests.pass`, ...), or a prose `until` has no `checks` at all. A model
can be wrong, or simply say what the maker wants to hear. Facts that a command can
establish (tests pass, the linter is clean, CI is green) should come from a
command the engine runs itself. Loops written for v0.0.1 get this warning and
otherwise keep working.
*Fix:* add `checks:` and read them in `until`. Only you know your project's
commands. `fixSafety: needs-human`.

### `UnusedCheckerWarning`
A checker is declared but `until` reads no checker signal and not
`checker.approved`, so the engine decides `until` from the checks alone and never
calls the checker. It costs nothing, but it is almost always a mistake.
*Fix:* add `and checker.approved` (or a declared signal the checker reports), or
remove the checker. `fixSafety: review`.

### `NoProtectWarning`
`checks` are declared but `protect` is not. The checks are only as honest as the
files they run: a maker that edits the tests, the CI config or the linter config
can turn a check green without doing the work.
*Fix:* list those paths under `protect:` (the loop file is always protected).
`fixSafety: review`.

---

## Why named diagnostics instead of numeric codes

Numeric codes (`E501`, `SLAC010`) force you to memorize a lookup table. A name like
`NoCheckerWarning` *is* the explanation. Since SLAC's audience already knows
Python, reusing Python's exception vocabulary means there is no new error language
to learn — a `TypeError` here means what it means everywhere.
