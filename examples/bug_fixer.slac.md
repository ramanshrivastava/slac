---
type: slac.loop
loop: bug_fixer
version: 0.1.0
title: Bug Fixer
description: Reproduce a reported bug, fix it, and lock it down with a regression test.
tags: [bugs, quality]
timestamp: 2026-06-18T00:00:00Z

context:
  - okf: ./reports/bug-1234.md   # the bug report as an OKF concept
  - cmd: git diff --stat
  - signal: regression           # the checker fills regression.fails_without_fix

checks:
  repro:
    cmd: python3 reports/repro_1234.py   # exits 0 once the bug no longer reproduces
    timeout: 120
  tests:
    cmd: pytest -q
    timeout: 900

# The maker must ADD a regression test, so tests/ stays writable; what it may not
# touch is the repro script and anything that could switch tests off.
protect: ["reports/**", "**/conftest.py", "pytest.ini", "pyproject.toml"]
stall_after: 3

agents:
  maker:
    model: opus
    instructions: |
      Reproduce the bug from the report, find the root cause, and fix it. Add a
      regression test that fails before your fix and passes after.
  checker:
    model: opus
    mode: refute
    instructions: |
      The engine has confirmed the repro script and the suite pass. Verify the new
      regression test is meaningful: stash the fix (`git stash push -- src`), run
      the test and see it fail, then restore the fix. Reject a trivial test.

until: repro.pass and tests.pass and regression.fails_without_fix

state: ./log.md

boundaries:
  always: [add a regression test for every fix]
  ask:    [changing behavior other code depends on]
  never:
    - suppress or xfail the failing test instead of fixing it
    - commit secrets

max_iterations: 15
budget:
  tokens: 400_000
---

# Goal

Fix the bug described in `reports/bug-1234.md` and prove it stays fixed with a
regression test. Done only when the bug no longer reproduces, the suite is green,
and the regression test fails without the fix.

## Evaluation

Two facts come from the engine: `reports/repro_1234.py` exits 0, and `pytest`
passes. One judgment comes from the checker: the regression test fails on the
original code. The checker is called only once both commands pass.

## Boundaries

Never paper over the failure by skipping the test. The repro script and the
pytest configuration are protected, so the bug can't be "fixed" by editing them.
