---
type: slac.loop
loop: pr_babysitter
version: 0.1.0
title: PR Babysitter
description: Drive an open PR to green CI without changing public behavior.
tags: [ci, maintenance]
timestamp: 2026-06-18T00:00:00Z

context:
  - cmd: git diff main...HEAD
  - cmd: gh pr checks
  - signal: api         # the checker fills api.unchanged (is the public API untouched?)

checks:                 # run by the ENGINE after every maker turn; no model involved
  tests:
    cmd: pytest -q
    timeout: 900
  lint: { cmd: ruff check . }
  ci:
    cmd: gh pr checks --required --watch --fail-fast
    timeout: 1800       # waits for the required checks on the pushed commit

protect: ["tests/**", ".github/**", "pyproject.toml"]   # green by fixing code, not tests
stall_after: 3

agents:
  maker:
    model: opus
    instructions: |
      Read the failing CI logs and the diff against main, then fix the code so the
      failing checks pass. Touch only what is needed. Run the tests locally, then
      commit and push so CI runs on your change.
  checker:
    model: opus
    mode: refute        # try to DISPROVE "done"; default to not-done if unsure
    instructions: |
      The engine has already run the tests, the linter and `gh pr checks`; you
      cannot change those results. Judge what they can't: did the public API
      change? Compare exported names and signatures in the diff against main.

until: tests.pass and lint.pass and ci.pass and api.unchanged and consecutive_green >= 2

state: ./log.md         # OKF log.md doubles as on-disk memory

boundaries:
  always: [run the test suite before pushing]
  ask:    [changing a database schema]
  never:
    - edit the public API
    - skip or delete tests
    - commit secrets

max_iterations: 20
budget:
  tokens: 500_000
---

# Goal

Get this pull request's CI to green **without changing public behavior**. A run is
done only when the tests, the linter and the required CI checks pass twice in a
row and the checker finds the public API untouched.

## Context

The failing checks and the diff against `main` are the fuel. Pull fresh logs every
iteration; never trust the previous run's output.

## Evaluation

The engine runs `pytest`, `ruff` and `gh pr checks` itself after every maker turn,
so "CI is green" is an exit code, not a claim. When any of them fails, the checker
is not called at all. The checker only judges what a command can't: whether the
public API changed.

## Boundaries

Public API stability is the hard line. Tests, CI config and `pyproject.toml` are
protected: a maker that edits them to get to green ends the run as `blocked`.
