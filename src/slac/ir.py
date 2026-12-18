"""The typed plan of a loop: what `slac run` interprets and `slac compile` lowers.

`lower(path, text)` turns a `.slac.md` that has passed `slac lint` into a
`Plan`. It is the only code that reads frontmatter for execution; the runner,
the static analysis and every compile target read the Plan and nothing else.

One iteration is an ordered list of steps. Each step has a kind that says what
it may decide:

    EXECUTE   context commands and checks. Never calls a model.
    GENERATE  the maker. Free text. Never chooses the next step.
    DECIDE    the checker. Its output is a closed, typed set of signals
              (the `reports` paths, plus its verdict `checker.approved`).

The order is fixed by the language (SPEC §8.1): context, maker, checks, then the
checker if one is declared. The plan also carries the parsed `until`, the caps,
the protected paths and the terminal states.

A Plan is plain data. `to_dict`/`to_json` give a document tagged
`slac.plan/1`; `from_dict`/`from_json` read it back to an equal Plan. Keys
marked derived (`until.tree`, and `analysis` when `slac compile` adds it) are
recomputed, never read back.
"""

import ast
import json
import os
from dataclasses import dataclass, field, replace
from typing import Optional

from . import until as until_mod
from .checks import CheckSpec
from .frontmatter import parse_frontmatter, split_frontmatter

SCHEMA = "slac.plan/1"
EXECUTE, GENERATE, DECIDE = "EXECUTE", "GENERATE", "DECIDE"

ALWAYS_SIGNALS = ("iteration", "consecutive_green", "elapsed_minutes")
CHECKER_ROOT = "checker"  # reserved: `checker.approved` is the checker's verdict
DEFAULT_ENGINE = "claude_cli"
DEFAULT_MODE = "refute"
DEFAULT_STATE = "./log.md"
BACKSTOP_ITERATIONS = 20  # the cap a loop gets when it declares none at all

# Every run ends in exactly one of these; the value is the process exit code.
TERMINAL_STATES = {"done": 0, "exhausted": 1, "error": 4, "blocked": 5, "stalled": 6}


# --------------------------------------------------------------------------- #
# Steps
# --------------------------------------------------------------------------- #
@dataclass
class ContextStep:
    """EXECUTE: fetch the context (`cmd`, `file`, `okf`, `mcp`) as text."""

    sources: list = field(default_factory=list)  # [{"cmd": ...}, {"file": ...}, ...]
    id = "context"
    kind = EXECUTE

    def to_dict(self):
        return {"id": self.id, "kind": self.kind, "sources": self.sources}

    @classmethod
    def from_dict(cls, d):
        return cls(sources=list(d.get("sources") or []))


@dataclass
class MakerStep:
    """GENERATE: the maker's turn. Protected paths are hashed around it."""

    model: Optional[str] = None
    instructions: str = ""
    engine: Optional[str] = None  # None: the CLI flag or the default decides
    id = "maker"
    kind = GENERATE

    def to_dict(self):
        return {"id": self.id, "kind": self.kind, "model": self.model,
                "engine": self.engine, "instructions": self.instructions}

    @classmethod
    def from_dict(cls, d):
        return cls(model=d.get("model"), instructions=d.get("instructions") or "",
                   engine=d.get("engine"))


@dataclass
class ChecksStep:
    """EXECUTE: the engine runs every check; their results are engine-owned."""

    checks: list = field(default_factory=list)  # [CheckSpec], declared order
    id = "checks"
    kind = EXECUTE

    def to_dict(self):
        return {"id": self.id, "kind": self.kind,
                "checks": [c.to_dict() for c in self.checks]}

    @classmethod
    def from_dict(cls, d):
        return cls(checks=[CheckSpec.from_dict(c) for c in d.get("checks") or []])


@dataclass
class CheckerStep:
    """DECIDE: the checker, called only when the checks leave `until` open.

    It gets the context fetched again after the maker's turn, and its output is
    closed: the `reports` signal paths plus its verdict, `checker.approved`.
    """

    model: Optional[str] = None
    instructions: str = ""
    engine: Optional[str] = None
    mode: str = DEFAULT_MODE                     # "refute" | "confirm"
    reports: list = field(default_factory=list)  # model-reported paths `until` reads
    id = "checker"
    kind = DECIDE

    def to_dict(self):
        return {"id": self.id, "kind": self.kind, "model": self.model,
                "engine": self.engine, "mode": self.mode,
                "instructions": self.instructions, "reports": self.reports,
                "verdict": "%s.approved" % CHECKER_ROOT}

    @classmethod
    def from_dict(cls, d):
        return cls(model=d.get("model"), instructions=d.get("instructions") or "",
                   engine=d.get("engine"), mode=d.get("mode") or DEFAULT_MODE,
                   reports=list(d.get("reports") or []))


_STEP_TYPES = {t.id: t for t in (ContextStep, MakerStep, ChecksStep, CheckerStep)}


# --------------------------------------------------------------------------- #
# The rest of the plan
# --------------------------------------------------------------------------- #
@dataclass
class Until:
    """The stop condition. `expression` is what the engine evaluates.

    For a prose `until` it is `<every check>.pass and checker.approved`, and the
    prose goes to the checker to judge.
    """

    source: str      # as written
    form: str        # "expression" | "prose"
    expression: str  # always a valid expression

    def __post_init__(self):
        self.condition = until_mod.parse(self.expression)  # derived, not a field

    def to_dict(self):
        return {"source": self.source, "form": self.form,
                "expression": self.expression, "tree": tree_to_json(self.condition)}

    @classmethod
    def from_dict(cls, d):
        return cls(d["source"], d["form"], d["expression"])


@dataclass
class Signal:
    """A signal `until` reads, and who sets its value."""

    path: str    # e.g. "tests.pass"
    owner: str   # "engine" | "model"
    source: str  # e.g. "check tests", "counter", "checker verdict"
    type: str    # "bool" | "int" | "any"

    def to_dict(self):
        return {"path": self.path, "owner": self.owner, "source": self.source,
                "type": self.type}

    @classmethod
    def from_dict(cls, d):
        return cls(d["path"], d["owner"], d["source"], d["type"])


@dataclass
class Caps:
    max_iterations: Optional[int] = None  # None: no iteration cap (only a budget)
    budget_tokens: Optional[int] = None
    budget_minutes: Optional[int] = None
    stall_after: Optional[int] = None
    backstop: bool = False  # True: max_iterations is the engine's default

    def to_dict(self):
        return {"max_iterations": self.max_iterations,
                "budget_tokens": self.budget_tokens,
                "budget_minutes": self.budget_minutes,
                "stall_after": self.stall_after, "backstop": self.backstop}

    @classmethod
    def from_dict(cls, d):
        return cls(d.get("max_iterations"), d.get("budget_tokens"),
                   d.get("budget_minutes"), d.get("stall_after"),
                   bool(d.get("backstop")))


@dataclass
class Plan:
    loop: str
    path: str                 # absolute path of the loop file
    goal: str                 # the markdown body
    steps: list               # one iteration, in order
    until: Until
    signals: list             # [Signal], every path `until` reads
    caps: Caps
    protect: list             # globs as written; the loop file is added by `protected`
    state: str = DEFAULT_STATE  # relative to the loop file's directory
    boundaries: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)  # settings `slac run` does not enforce
    terminal_states: dict = field(default_factory=lambda: dict(TERMINAL_STATES))
    schema: str = SCHEMA

    # -- views ---------------------------------------------------------------- #
    def step(self, step_id):
        return next((s for s in self.steps if s.id == step_id), None)

    @property
    def context(self):
        return self.step("context").sources

    @property
    def maker(self):
        return self.step("maker")

    @property
    def checker(self):
        return self.step("checker")  # None when no checker is declared

    @property
    def checks(self):
        step = self.step("checks")
        return step.checks if step else []

    @property
    def cwd(self):
        """Commands run here and globs resolve here: the loop file's directory."""
        return os.path.dirname(self.path)

    @property
    def loop_file(self):
        """The loop file, relative to `cwd` (it is always protected)."""
        return os.path.basename(self.path)

    @property
    def protected(self):
        return list(self.protect) + [self.loop_file]

    @property
    def state_path(self):
        return os.path.join(self.cwd, self.state)

    @property
    def engine_roots(self):
        """Names whose values only the engine may set."""
        return {c.name for c in self.checks} | {CHECKER_ROOT} | set(ALWAYS_SIGNALS)

    # -- serialisation ------------------------------------------------------ #
    def to_dict(self):
        return {
            "schema": self.schema, "loop": self.loop, "path": self.path,
            "goal": self.goal, "steps": [s.to_dict() for s in self.steps],
            "until": self.until.to_dict(),
            "signals": [s.to_dict() for s in self.signals],
            "caps": self.caps.to_dict(), "protect": self.protect,
            "state": self.state, "boundaries": self.boundaries, "notes": self.notes,
            "terminal_states": self.terminal_states,
        }

    @classmethod
    def from_dict(cls, d):
        if d.get("schema") != SCHEMA:
            raise ValueError("not a %s document (schema: %r)" % (SCHEMA, d.get("schema")))
        steps = []
        for s in d["steps"]:
            if s.get("id") not in _STEP_TYPES:
                raise ValueError("unknown step %r" % s.get("id"))
            steps.append(_STEP_TYPES[s["id"]].from_dict(s))
        return cls(
            loop=d["loop"], path=d["path"], goal=d["goal"], steps=steps,
            until=Until.from_dict(d["until"]),
            signals=[Signal.from_dict(s) for s in d.get("signals") or []],
            caps=Caps.from_dict(d.get("caps") or {}), protect=list(d.get("protect") or []),
            state=d.get("state") or DEFAULT_STATE, boundaries=d.get("boundaries") or {},
            notes=list(d.get("notes") or []),
            terminal_states=dict(d.get("terminal_states") or TERMINAL_STATES),
        )


def to_json(plan, extra=None):
    """The plan as JSON text; `extra` adds derived top-level keys (e.g. analysis)."""
    data = plan.to_dict()
    data.update(extra or {})
    return json.dumps(data, indent=2, ensure_ascii=False)


def from_json(text):
    return Plan.from_dict(json.loads(text))


def with_max_iterations(plan, n):
    """The same plan with an explicit iteration cap (`slac run --max-iter`)."""
    return replace(plan, caps=replace(plan.caps, max_iterations=n, backstop=False))


# --------------------------------------------------------------------------- #
# Lowering: a validated loop file -> Plan
# --------------------------------------------------------------------------- #
def lower(path, text=None):
    """Build the Plan of a file that has already passed `slac lint`."""
    path = os.path.abspath(path)
    if text is None:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    fm_text, body, _ = split_frontmatter(text)
    fm = parse_frontmatter(fm_text)
    agents = fm.get("agents") or {}
    checks = [CheckSpec.from_frontmatter(name, spec)
              for name, spec in (fm.get("checks") or {}).items()]
    items = [{"cmd": it} if isinstance(it, str) else dict(it)
             for it in fm.get("context") or []]
    declared = {it["signal"] for it in items if "signal" in it}
    source = fm.get("until", "")
    if until_mod.parse(source) is not None:
        until = Until(source, "expression", source.strip())
    else:
        until = Until(source, "prose", " and ".join(
            ["%s.pass" % c.name for c in checks] + ["%s.approved" % CHECKER_ROOT]))

    engine_roots = {c.name for c in checks} | {CHECKER_ROOT} | set(ALWAYS_SIGNALS)
    reports = sorted(p for p in until_mod.paths(until.expression)
                     if p.split(".")[0] not in engine_roots)
    maker_cfg, checker_cfg = agents.get("maker") or {}, agents.get("checker")
    steps = [ContextStep([it for it in items if "signal" not in it]),
             MakerStep(model=maker_cfg.get("model"),
                       instructions=maker_cfg.get("instructions") or "",
                       engine=maker_cfg.get("engine")),
             ChecksStep(checks)]
    if checker_cfg is not None:
        steps.append(CheckerStep(model=checker_cfg.get("model"),
                                 instructions=checker_cfg.get("instructions") or "",
                                 engine=checker_cfg.get("engine"),
                                 mode=checker_cfg.get("mode") or DEFAULT_MODE,
                                 reports=reports))

    budget = fm.get("budget") or {}
    caps = Caps(max_iterations=fm.get("max_iterations"),
                budget_tokens=budget.get("tokens"), budget_minutes=budget.get("minutes"),
                stall_after=fm.get("stall_after"))
    if caps.max_iterations is None and caps.budget_tokens is None \
            and caps.budget_minutes is None:
        caps.max_iterations, caps.backstop = BACKSTOP_ITERATIONS, True

    return Plan(
        loop=fm.get("loop", "loop"), path=path, goal=body.strip(), steps=steps,
        until=until,
        signals=_signals(until, {c.name for c in checks}, declared,
                         checker_cfg is not None),
        caps=caps, protect=list(fm.get("protect") or []),
        state=fm.get("state") or DEFAULT_STATE, boundaries=fm.get("boundaries") or {},
        notes=_ignored_settings(fm),
    )


def _signals(until, check_names, declared, has_checker):
    """Every path `until` reads, in the order it first reads them."""
    out, seen = [], set()
    for root, attrs in until_mod.references(until.condition):
        path = ".".join((root,) + attrs)
        if path in seen:
            continue
        seen.add(path)
        attr = attrs[0] if attrs else ""
        if root in check_names:
            out.append(Signal(path, "engine", "check %s" % root,
                              "int" if attr == "exit" else "bool"))
        elif root in ALWAYS_SIGNALS:
            out.append(Signal(path, "engine", "counter", "int"))
        elif not has_checker:
            out.append(Signal(path, "model", "never set: no checker is declared", "any"))
        elif root == CHECKER_ROOT:
            out.append(Signal(path, "model", "checker verdict", "bool"))
        elif root in declared:
            out.append(Signal(path, "model", "reported by the checker", "any"))
        else:
            out.append(Signal(path, "model", "reported by the checker (undeclared)", "any"))
    return out


def _ignored_settings(fm):
    notes = []
    if fm.get("isolation") == "worktree":
        notes.append("`isolation: worktree` is not enforced by `slac run`: it runs "
                     "in place, in the loop file's directory.")
    if fm.get("schedule"):
        notes.append("`schedule: %s` is not enforced by `slac run`: it runs once, "
                     "now. Use your engine's scheduler (see mappings/)." % fm["schedule"])
    return notes


# --------------------------------------------------------------------------- #
# The parsed `until`, as JSON (derived: for readers of the plan document)
# --------------------------------------------------------------------------- #
_OPS = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=",
        ast.Gt: ">", ast.GtE: ">="}


def tree_to_json(tree):
    """{"and": [...]}, {"or": [...]}, {"not": x}, {"cmp": [l, op, r, ...]},
    {"signal": "tests.pass"} or {"const": value}."""
    return _node_json(tree.body) if tree is not None else None


def _node_json(node):
    if isinstance(node, ast.BoolOp):
        op = "and" if isinstance(node.op, ast.And) else "or"
        return {op: [_node_json(v) for v in node.values]}
    if isinstance(node, ast.UnaryOp):
        return {"not": _node_json(node.operand)}
    if isinstance(node, ast.Compare):
        chain = [_node_json(node.left)]
        for op, right in zip(node.ops, node.comparators):
            chain += [_OPS[type(op)], _node_json(right)]
        return {"cmp": chain}
    if isinstance(node, ast.Constant):
        return {"const": node.value}
    return {"signal": signal_path(node)}


def signal_path(node):
    """`tests.pass` for an Attribute/Name chain; None if it is not one."""
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id] + list(reversed(attrs)))


__all__ = ["Plan", "ContextStep", "MakerStep", "ChecksStep", "CheckerStep", "Until",
           "Signal", "Caps", "lower", "to_json", "from_json", "with_max_iterations",
           "SCHEMA", "EXECUTE", "GENERATE", "DECIDE", "ALWAYS_SIGNALS", "CHECKER_ROOT",
           "DEFAULT_ENGINE", "TERMINAL_STATES", "BACKSTOP_ITERATIONS"]
