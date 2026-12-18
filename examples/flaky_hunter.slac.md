---
type: slac.loop
loop: flaky_hunter
version: 0.1.0
title: Flaky Test Hunter
description: Find and kill flaky tests, proving stability with repeated green runs.
tags: [ci, flaky, quality]
timestamp: 2026-06-18T00:00:00Z

schedule: daily          # for an engine's scheduler; `slac run` runs once, now

context:
  - cmd: gh run list --limit 50 --json conclusion,databaseId,headSha
  - file: "tests/**/*.py"

checks:
  stress:                # the whole suite, 20 times; one red run fails the check
    cmd: "for i in $(seq 20); do pytest -q -x || exit 1; done"
    timeout: 3600

protect: [".github/**", "pytest.ini", "pyproject.toml"]   # no sneaking in retries
stall_after: 4

agents:
  maker:
    model: opus
    instructions: |
      Identify flaky tests from CI retry history, diagnose the source of
      non-determinism (timing, ordering, shared state), and make each test
      deterministic. Do not weaken assertions to hide flakiness.
  checker:
    model: opus
    mode: refute
    instructions: |
      The engine has run the suite 20 times and it was green every time. Read the
      diff: reject the fix if any assertion got weaker, a test was skipped or
      deleted, or a sleep or retry hides the race instead of removing it.

until: stress.pass and checker.approved and consecutive_green >= 2

state: ./log.md

boundaries:
  always: [re-run a touched test at least 20 times before declaring it stable]
  ask:    [removing a test entirely]
  never:
    - weaken or delete assertions to make a test pass
    - add blanket retries to mask flakiness

max_iterations: 30
budget:
  tokens: 600_000
---

# Goal

Drive the suite to zero flaky tests, proven by 20 consecutive green runs on two
iterations in a row. Stability must come from determinism, not from hidden
retries.

## Evaluation

The engine runs the suite 20 times after every maker turn. While any run is red,
the checker is not called. Once the stress check passes, the checker reads the
diff and approves only if the assertions are as strong as before.

## Boundaries

Masking flakiness with retries or weakened assertions is forbidden. CI config and
the pytest configuration are protected, so retries can't be switched on there.
