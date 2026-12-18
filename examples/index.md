---
type: index
title: SLAC Example Loops
description: A loopbook — the canonical example loops shipped with SLAC v0.1.0.
tags: [examples, loopbook]
---

# SLAC Example Loops

This directory is an [OKF](https://github.com/GoogleCloudPlatform/knowledge-catalog/tree/main/okf)
bundle. `index.md` (this file) lists the loops for progressive disclosure; each loop
is one `.slac.md` concept.

| Loop | Goal | Checks (engine) | Stop condition (`until`) |
|---|---|---|---|
| [PR Babysitter](./pr_babysitter.slac.md) | Get a PR's CI green without changing public behavior | `tests`, `lint`, `ci` | `tests.pass and lint.pass and ci.pass and api.unchanged and consecutive_green >= 2` |
| [Bug Fixer](./bug_fixer.slac.md) | Fix a reported bug and lock it with a regression test | `repro`, `tests` | `repro.pass and tests.pass and regression.fails_without_fix` |
| [Flaky Hunter](./flaky_hunter.slac.md) | Kill flaky tests, proven by repeated green runs | `stress` | `stress.pass and checker.approved and consecutive_green >= 2` |

In each one the engine runs the checks itself; the checker model is asked only
about what a command can't settle (`api.unchanged`, `regression.fails_without_fix`,
`checker.approved`), and only once the checks pass.

All three are fully specified — they lint clean under `--strict` (zero errors, zero
warnings):

```bash
python3 ../linter/slac_lint.py --strict *.slac.md
```
