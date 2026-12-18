# Mapping: SLAC → Codex (`/goal`)

How a validated `.slac.md` *lowers* onto OpenAI Codex's goals. This is the Codex
back end of the SLAC compiler: `slac compile THE_FILE --target codex` emits it,
with a loss report (SPEC §9.3, §9.4).

> **Source:** the official cookbook,
> [Using goals in Codex](https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex).
> Only what that page states is stated as fact here. Everything else is marked
> **unverified**; do not rely on it.

## What a Codex goal is (verified)

- A goal is set with **`/goal <outcome>`**. `/goal`, `/goal pause`,
  `/goal resume` and `/goal clear` manage it.
- **The working model marks the goal complete.** In the cookbook's words: "The
  model can start a Goal and can mark an existing Goal complete only when the
  evidence supports completion." There is **no separate evaluator**.
- So **verification is written into the goal text**, e.g. "…, verified by the
  checkout benchmark, while keeping the correctness suite green".
- A goal can be **budget-limited**: when the budget is reached, Codex stops
  substantive work and summarises.
- Goals are **persisted thread state**.
- Goals are available from **Codex 0.128.0**.

## Not stated by the official page (unverified)

- **How a budget is set, and whether it is counted in tokens.**
- Any command-line **flags**.
- **Headless** use, or using a goal with **`codex exec`**.
- **Tool names**, such as `create_goal` or `update_goal`.
- Any **turn or time limit** on a goal.

An earlier version of this mapping described Codex internals from a read of the
Codex source: a `Goal` struct with `token_budget` and statuses (`Paused`,
`Blocked`, `BudgetLimited`, …), an `update_goal(status="complete")` tool, a
hidden continuation prompt, stopping after three blocked turns, `spawn_agent`,
`approvals_reviewer` and `spawn_agents_on_csv`. None of that is in the official
documentation. It may be out of date or wrong; treat all of it as unverified.

## The crucial gap

The model doing the work decides when it is done: the maker grades its own
homework. That is the footgun SLAC's separate `checker` exists to remove. Writing
the verification into the goal text helps the model ask the right question, but
no one else asks it.

## Field-by-field lowering (`slac compile --target codex`)

| SLAC field | Lowers to | Notes |
|---|---|---|
| `# Goal` + `agents.maker.instructions` | the start of the `/goal` objective | One line. |
| `checks` | "run every check yourself and print `SLAC-CHECK <name> exit=<code> timed_out=<true\|false>`" in the objective | **Weakened**: the working model runs them and reports the results; nothing outside the model checks an exit code. |
| `until` | "Mark this goal complete only when `<until>` holds, verified by the SLAC-CHECK lines of your latest round, where …", with a legend per signal | The working model applies it to its own work. |
| `agents.checker` | a self-review clause: "review your own work as a separate reviewer would", with the checker's `mode` and instructions | **Lost** as a separate agent. |
| `context` | "each turn, first refresh your context: run …" | — |
| `protect` | "Do not modify: …" (the loop file included) | **Lost** as a guarantee: nothing hashes the paths. |
| `boundaries` | "Never: …", "Ask the user before: …", "Always: …" | Instructions only. |
| `max_iterations` | "If it is not complete after N turns, stop and summarise." | **Lost**: no documented turn limit; only the model enforces it. |
| `budget.tokens` | printed beside the objective | **Weakened**: budget-limited goals exist, but how to set one, and its unit, are unverified. |
| `budget.minutes` | — | **Lost**: no documented time limit. |
| `stall_after` | — | **Lost**. |
| terminal states | — | **Lost**: no `done`/`exhausted`/`error`/`blocked`/`stalled`, no exit codes. |
| `state` | — | **Changed**: the goal is thread state; `log.md` is not written. |
| `schedule`, `isolation` | — | Not part of a goal (`slac run` does not enforce them either). |

## Keeping the guarantees

For engine-run checks, a separate checker, `protect`, hard caps and named
terminal states, run the loop with `slac run` (the default backend is the Claude
CLI; a Codex backend is planned). To drive a loop inside Codex by hand, follow
`integrations/codex/AGENTS.md`: run the checks yourself as commands, keep the
checker a separate agent, and do not mark the goal complete until `until` holds.
