"""Turn a validated `.slac.md` into the `Loop` the runner executes.

This is the only place that reads frontmatter for execution: the runner works
from a `Loop` and never looks at the YAML. Everything is resolved here once
(defaults, the condition tree, which signals the engine owns and which the
checker model must report), so the runner's per-iteration code stays small.
"""

import os
from dataclasses import dataclass, field
from typing import Optional

from . import until as until_mod
from .checks import CheckSpec
from .frontmatter import parse_frontmatter, split_frontmatter

ALWAYS_SIGNALS = ("iteration", "consecutive_green", "elapsed_minutes")
CHECKER_ROOT = "checker"  # reserved: `checker.approved` is the checker's verdict
DEFAULT_ENGINE = "claude_cli"
DEFAULT_MODE = "refute"


@dataclass
class Agent:
    role: str
    model: Optional[str] = None
    instructions: str = ""
    engine: Optional[str] = None  # None: the CLI flag or the default decides
    mode: Optional[str] = None    # checker only: "refute" | "confirm"


@dataclass
class Loop:
    path: str               # absolute path of the loop file
    cwd: str                # its directory: commands run here, globs resolve here
    name: str
    goal: str
    until: str              # the source text
    is_expression: bool     # False: prose, judged by the checker
    condition: object       # the parsed tree the runner evaluates (see below)
    maker: Agent
    checker: Optional[Agent] = None
    checks: list = field(default_factory=list)       # [CheckSpec], declared order
    protect: list = field(default_factory=list)      # globs
    stall_after: Optional[int] = None
    context: list = field(default_factory=list)      # raw context items
    boundaries: dict = field(default_factory=dict)
    state_path: str = ""
    max_iterations: Optional[int] = None
    budget_minutes: Optional[int] = None
    budget_tokens: Optional[int] = None
    model_paths: list = field(default_factory=list)  # what the checker must report
    notes: list = field(default_factory=list)        # settings `slac run` ignores

    @property
    def engine_roots(self):
        """Names whose values only the engine may set."""
        return {c.name for c in self.checks} | {CHECKER_ROOT} | set(ALWAYS_SIGNALS)

    @property
    def loop_file(self):
        """The loop file, relative to `cwd` (it is always protected)."""
        return os.path.basename(self.path)


def load(path, text=None):
    """Build a `Loop` from a file that has already passed `slac lint`."""
    path = os.path.abspath(path)
    if text is None:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    fm_text, body, _ = split_frontmatter(text)
    fm = parse_frontmatter(fm_text)
    cwd = os.path.dirname(path)
    agents = fm.get("agents") or {}
    checks = [CheckSpec.from_frontmatter(name, spec)
              for name, spec in (fm.get("checks") or {}).items()]
    budget = fm.get("budget") or {}
    until = fm.get("until", "")
    tree = until_mod.parse(until)

    loop = Loop(
        path=path, cwd=cwd, name=fm.get("loop", "loop"), goal=body.strip(),
        until=until, is_expression=tree is not None,
        condition=tree if tree is not None else _prose_condition(checks),
        maker=_agent("maker", agents.get("maker")),
        checker=_agent("checker", agents.get("checker")) if agents.get("checker") else None,
        checks=checks, protect=list(fm.get("protect") or []),
        stall_after=fm.get("stall_after"), context=list(fm.get("context") or []),
        boundaries=fm.get("boundaries") or {},
        state_path=os.path.join(cwd, fm.get("state") or "./log.md"),
        max_iterations=fm.get("max_iterations"),
        budget_minutes=budget.get("minutes"), budget_tokens=budget.get("tokens"),
    )
    loop.model_paths = sorted(
        p for p in until_mod.paths(until) if p.split(".")[0] not in loop.engine_roots)
    loop.notes = _ignored_settings(fm)
    return loop


def _agent(role, cfg):
    cfg = cfg or {}
    return Agent(role=role, model=cfg.get("model"),
                 instructions=cfg.get("instructions") or "", engine=cfg.get("engine"),
                 mode=(cfg.get("mode") or DEFAULT_MODE) if role == "checker" else None)


def _prose_condition(checks):
    """Prose `until` means: every check passes, and the checker says done."""
    clauses = ["%s.pass" % c.name for c in checks] + ["%s.approved" % CHECKER_ROOT]
    return until_mod.parse(" and ".join(clauses))


def _ignored_settings(fm):
    notes = []
    if fm.get("isolation") == "worktree":
        notes.append("`isolation: worktree` is not enforced by `slac run`: it runs "
                     "in place, in the loop file's directory.")
    if fm.get("schedule"):
        notes.append("`schedule: %s` is not enforced by `slac run`: it runs once, "
                     "now. Use your engine's scheduler (see mappings/)." % fm["schedule"])
    return notes


__all__ = ["Agent", "Loop", "load", "ALWAYS_SIGNALS", "CHECKER_ROOT", "DEFAULT_ENGINE"]
