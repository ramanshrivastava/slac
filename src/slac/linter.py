#!/usr/bin/env python3
"""
slac_lint.py — the SLAC type-checker + linter (SLAC v0.1.0).

Zero-dependency: runs on a stock Python 3.8+. If PyYAML is installed it is used
for frontmatter parsing; otherwise a small bundled parser handles the SLAC subset
(see frontmatter.py; both give the same data, SLAC_NO_PYYAML=1 forces the bundled one).

It runs three ordered stages and stops at the first that produces a hard error:

    1. OKF conformance  — frontmatter parses and `type` is present
    2. Type check       — frontmatter validates against src/slac/slac.schema.json
    3. Semantic lint     — footguns the schema can't see (no checker, runaway, ...)

Diagnostics are named like Python exceptions. Errors HALT (loop refused); warnings
NOTIFY (loop still runs). See linter/rules.md.

Usage:
    python3 slac_lint.py FILE...           # human report
    python3 slac_lint.py --json FILE...    # machine-readable findings
    python3 slac_lint.py --strict FILE...  # warnings become errors (CI)
"""

import argparse
import difflib
import json
import keyword
import os
import re
import sys

from . import until as until_mod
from .checks import CHECK_FIELDS, pass_expression_error
from .frontmatter import (  # noqa: F401  (split/parse are re-exported)
    SlacSyntax, active_parser, parse_frontmatter, split_frontmatter,
)
from .ir import ALWAYS_SIGNALS as _ALWAYS, CHECKER_ROOT
from .protect import pattern_error

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "slac.schema.json")

ERROR_NAMES = {
    "SLACSyntaxError", "MissingFieldError", "UnknownFieldError",
    "TypeError", "ValueError", "SignalAttributeError",
}
WARNING_NAMES = {
    "NoCheckerWarning", "NoStateWarning", "UnreachableStopWarning",
    "NoBoundaryWarning", "RunawayWarning", "NoChecksWarning",
    "UnusedCheckerWarning", "NoProtectWarning",
}

ALWAYS_SIGNALS = set(_ALWAYS)

DEFAULT_FIXSAFETY = {
    "SLACSyntaxError": "needs-human",
    "MissingFieldError": "needs-human",
    "UnknownFieldError": "safe",
    "TypeError": "review",
    "ValueError": "review",
    "NoCheckerWarning": "review",
    "NoStateWarning": "safe",
    "UnreachableStopWarning": "review",
    "NoBoundaryWarning": "review",
    "RunawayWarning": "review",
    "SignalAttributeError": "review",
    "NoChecksWarning": "needs-human",
    "UnusedCheckerWarning": "review",
    "NoProtectWarning": "review",
}


class Diagnostic:
    def __init__(self, name, message, line=None, fix_safety=None):
        self.name = name
        self.message = message
        self.line = line
        self.fix_safety = fix_safety or DEFAULT_FIXSAFETY.get(name, "review")

    @property
    def severity(self):
        return "error" if self.name in ERROR_NAMES else "warning"

    def as_dict(self):
        return {
            "name": self.name,
            "message": self.message,
            "line": self.line,
            "fixSafety": self.fix_safety,
            "severity": self.severity,
        }


# --------------------------------------------------------------------------- #
# Locating line numbers for diagnostics (best effort)
# --------------------------------------------------------------------------- #
def find_line(file_lines, key):
    pat = re.compile(r"^\s*" + re.escape(key) + r"\s*:")
    for idx, line in enumerate(file_lines):
        if pat.match(line):
            return idx + 1
    return None


# --------------------------------------------------------------------------- #
# Minimal JSON Schema validation (the subset our schema uses)
# --------------------------------------------------------------------------- #
_TYPE_MAP = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
}


def _type_ok(value, t):
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "null":
        return value is None
    return isinstance(value, _TYPE_MAP[t])


def _resolve(root, schema):
    if "$ref" in schema:
        ref = schema["$ref"]
        node = root
        for part in ref.lstrip("#/").split("/"):
            node = node[part]
        return node
    return schema


def _validate(value, schema, root, path):
    schema = _resolve(root, schema)
    errs = []

    if "type" in schema and not _type_ok(value, schema["type"]):
        errs.append(("TypeError",
                     "%s must be of type %s, got %s"
                     % (_p(path), schema["type"], _typename(value)), path))
        return errs

    if "const" in schema and value != schema["const"]:
        errs.append(("ValueError",
                     "%s must be %r" % (_p(path), schema["const"]), path))
    if "enum" in schema and value not in schema["enum"]:
        errs.append(("ValueError",
                     "%s must be one of %s" % (_p(path), schema["enum"]), path))
    if "minLength" in schema and isinstance(value, str) and len(value) < schema["minLength"]:
        errs.append(("ValueError", "%s must not be empty" % _p(path), path))
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        errs.append(("ValueError",
                     "%s does not match required pattern %s"
                     % (_p(path), schema["pattern"]), path))
    if "minimum" in schema and isinstance(value, (int, float)) and value < schema["minimum"]:
        errs.append(("ValueError",
                     "%s must be >= %s" % (_p(path), schema["minimum"]), path))

    if isinstance(value, list) and "minItems" in schema and len(value) < schema["minItems"]:
        if len(value) == 0:
            errs.append(("MissingFieldError",
                         "%s must not be empty" % _p(path), path))
        else:
            errs.append(("ValueError",
                         "%s needs at least %d items" % (_p(path), schema["minItems"]), path))

    if isinstance(value, dict):
        props = schema.get("properties", {})
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errs.append(("ValueError", "%s has too few keys" % _p(path), path))
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            errs.append(("ValueError", "%s has too many keys" % _p(path), path))
        for req in schema.get("required", []):
            if req not in value:
                errs.append(("MissingFieldError",
                             "required field %s is missing" % _p(path + [req]),
                             path + [req]))
        extra = schema.get("additionalProperties", True)
        if extra is False:
            allowed = set(props.keys())
            for k in value:
                if k not in allowed:
                    suggestion = _suggest(k, allowed)
                    hint = " — did you mean '%s'?" % suggestion if suggestion else ""
                    errs.append(("UnknownFieldError",
                                 "'%s' is not a valid field here%s" % (k, hint),
                                 path + [k]))
        elif isinstance(extra, dict):  # a schema every undeclared key's value must meet
            for k in value:
                if k not in props:
                    errs += _validate(value[k], extra, root, path + [k])
        name_pattern = (schema.get("propertyNames") or {}).get("pattern")
        if name_pattern:
            for k in value:
                if not re.search(name_pattern, str(k)):
                    errs.append(("ValueError",
                                 "%s has an invalid name '%s' (must match %s)"
                                 % (_p(path), k, name_pattern), path + [str(k)]))
        for k, sub in props.items():
            if k in value:
                errs += _validate(value[k], sub, root, path + [k])

    if isinstance(value, list) and "items" in schema:
        item_schema = schema["items"]
        for idx, item in enumerate(value):
            if "oneOf" in item_schema:
                if not any(not _validate(item, br, root, path + [idx]) for br in item_schema["oneOf"]):
                    errs.append(("TypeError",
                                 "%s[%d] must be a string or a single-key mapping "
                                 "(cmd/file/signal/okf/mcp)" % (_p(path), idx),
                                 path))
            else:
                errs += _validate(item, item_schema, root, path + [idx])

    if "oneOf" in schema and "items" not in schema and not isinstance(value, list):
        if not any(not _validate(value, br, root, path) for br in schema["oneOf"]):
            errs.append(("TypeError", "%s does not match any allowed form" % _p(path), path))

    return errs


def _suggest(key, allowed):
    m = difflib.get_close_matches(str(key), list(allowed), n=1, cutoff=0.7)
    return m[0] if m else None


def _typename(v):
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, str):
        return "string"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    if v is None:
        return "null"
    return type(v).__name__


def _p(path):
    if not path:
        return "frontmatter"
    out = str(path[0])
    for seg in path[1:]:
        if isinstance(seg, int):
            out += "[%d]" % seg
        else:
            out += "." + str(seg)
    return "'%s'" % out


# --------------------------------------------------------------------------- #
# `until` expression analysis (the grammar lives in until.py)
# --------------------------------------------------------------------------- #
ALLOWED_AST = until_mod.ALLOWED_NODES


def analyze_until(expr):
    """Return (is_expression, root_names) or (False, set()) if it's prose."""
    return until_mod.analyze(expr)


# --------------------------------------------------------------------------- #
# The three stages
# --------------------------------------------------------------------------- #
def lint_text(text, schema):
    file_lines = text.split("\n")

    # Stage 1: OKF conformance --------------------------------------------- #
    try:
        fm_text, body, fm_line = split_frontmatter(text)
    except SlacSyntax as e:
        return [Diagnostic("SLACSyntaxError", e.message, line=e.line or 1)]
    try:
        data = parse_frontmatter(fm_text)
    except SlacSyntax as e:
        # e.line is relative to the frontmatter; report it as a file line.
        line = fm_line + e.line - 1 if e.line else fm_line
        return [Diagnostic("SLACSyntaxError", e.message, line=line)]

    if not isinstance(data, dict):
        return [Diagnostic("SLACSyntaxError", "frontmatter must be a mapping", line=1)]

    if "type" not in data:
        return [Diagnostic("MissingFieldError",
                           "required field 'type' is missing (OKF requires it; "
                           "use type: slac.loop)", line=find_line(file_lines, "type"))]

    # Stage 2: type check against the schema ------------------------------- #
    raw_errs = _validate(data, schema, schema, [])
    if raw_errs:
        diags = []
        for name, msg, path in raw_errs:
            key = next((str(s) for s in reversed(path) if isinstance(s, str)), None)
            diags.append(Diagnostic(name, msg, line=find_line(file_lines, key) if key else None))
        return diags

    # Stage 3: semantic lint ----------------------------------------------- #
    return _semantic(data, body, file_lines)


def _semantic(data, body, file_lines):
    """Footguns the schema can't see. Errors here still refuse the loop."""
    diags = []

    def add(name, message, key=None):
        diags.append(Diagnostic(name, message, line=find_line(file_lines, key) if key else None))

    if not re.search(r"(?m)^\#\s+Goal\b", body):
        add("MissingFieldError", "body is missing a required '# Goal' section")

    agents = data.get("agents", {})
    has_checker = "checker" in agents
    checks = data.get("checks") or {}
    until = data.get("until", "")
    tree = until_mod.parse(until)
    if not has_checker:
        add("NoCheckerWarning",
            "'maker' has no 'checker' — nothing but the checks verifies its work%s. "
            "Add agents.checker." % ("" if tree is not None else
                                     ", and a prose `until` can never be met without one"),
            "agents")

    if "state" not in data:
        add("NoStateWarning", "no 'state' set — the loop has no memory between "
            "runs. Defaults to ./log.md; set it explicitly.")

    boundaries = data.get("boundaries") or {}
    if not boundaries.get("never"):
        add("NoBoundaryWarning", "no 'boundaries.never' — the loop has no hard stops.",
            "boundaries")

    if "max_iterations" not in data and not data.get("budget"):
        add("RunawayWarning", "no 'max_iterations' and no 'budget' — the loop can "
            "run forever. Add at least one cap.")

    declared = {item["signal"] for item in data.get("context", [])
                if isinstance(item, dict) and "signal" in item}
    _lint_checks(checks, declared, add)
    for pattern in data.get("protect") or []:
        reason = pattern_error(pattern)
        if reason:
            add("ValueError", "protect entry %r %s" % (pattern, reason), "protect")
    if checks and not data.get("protect"):
        add("NoProtectWarning", "'checks' but no 'protect' — the maker can edit the "
            "tests or config the checks run. List them under protect.", "checks")

    if tree is None:
        if not checks:
            add("NoChecksWarning", "no 'checks' — the prose `until` is judged by a "
                "model alone. Add checks: commands the engine runs itself.", "until")
        return diags
    _lint_until(tree, set(checks), declared, has_checker, add)
    return diags


def _lint_checks(checks, declared, add):
    for name, spec in checks.items():
        clash = ("the declared signal '%s'" % name if name in declared else
                 "an always-available signal" if name in ALWAYS_SIGNALS else
                 "the reserved name 'checker'" if name == CHECKER_ROOT else
                 "a Python keyword" if keyword.iskeyword(name) else None)
        if clash:
            add("ValueError", "check name '%s' collides with %s; rename the check"
                % (name, clash), name)
        reason = pass_expression_error(spec.get("pass") or "exit == 0")
        if reason:
            add("ValueError", "'checks.%s.pass' %s (e.g. `exit == 0`)" % (name, reason),
                "pass")


def _lint_until(tree, check_names, declared, has_checker, add):
    refs = until_mod.references(tree)
    roots = {root for root, _ in refs}
    known = declared | ALWAYS_SIGNALS | check_names | {CHECKER_ROOT}
    for name in sorted(roots - known):
        add("UnreachableStopWarning", "until references signal '%s', which nothing "
            "produces (declare it with a context item `- signal: %s`, or add a "
            "check named %s)." % (name, name, name), "until")
    if CHECKER_ROOT in roots and not has_checker:
        add("UnreachableStopWarning", "until reads 'checker.approved' but no checker "
            "is declared, so it is never set. Add agents.checker.", "until")

    seen = set()
    for root, attrs in refs:
        problem = _attribute_problem(root, attrs, check_names)
        if problem and (root, attrs) not in seen:
            seen.add((root, attrs))
            add("SignalAttributeError", problem, "until")

    if not roots & check_names:
        add("NoChecksWarning", "`until` reads no engine-run check — every fact it "
            "depends on is reported by a model. Add checks and read e.g. "
            "`tests.pass`.", "until")
    if has_checker and not roots - check_names - ALWAYS_SIGNALS:
        add("UnusedCheckerWarning", "a checker is declared but `until` reads no "
            "checker signal and not 'checker.approved', so it is never called. Add "
            "`and checker.approved`, or remove the checker.", "checker")


def _attribute_problem(root, attrs, check_names):
    """Why `root.attrs` is not a field an engine-owned name defines, or None."""
    path = ".".join((root,) + attrs)
    if root in check_names:
        if len(attrs) == 1 and attrs[0] in CHECK_FIELDS:
            return None
        hint = _suggest(attrs[0], CHECK_FIELDS) if attrs else None
        return ("until reads '%s', but a check only defines %s%s" % (
            path, ", ".join("%s.%s" % (root, f) for f in CHECK_FIELDS),
            " — did you mean '%s.%s'?" % (root, hint) if hint else ""))
    if root == CHECKER_ROOT and attrs != ("approved",):
        return "until reads '%s', but 'checker' only defines checker.approved" % path
    if root in ALWAYS_SIGNALS and attrs:
        return "until reads '%s', but '%s' is a number with no fields" % (path, root)
    return None


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def load_schema():
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


EXIT_REFUSED = 2  # `slac run` / `slac compile`: the loop does not lint clean


def preflight(path, out, verb, warn=None):
    """The gate before `slac run` and `slac compile`: refuse a loop with errors.

    Returns (text, None) when the loop may proceed (warnings are passed to
    `warn`, default `out`), else (None, EXIT_REFUSED) after saying why.
    """
    warn = warn or out
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        out("cannot read %s: %s" % (path, e))
        return None, EXIT_REFUSED
    diags = lint_text(text, load_schema())
    errors = [d for d in diags if d.severity == "error"]
    if errors:
        out("Refusing to %s %s — %d error(s). Fix them first (`slac lint %s`):"
            % (verb, path, len(errors), path))
        for d in errors:
            out("  %s: %s" % (d.name, d.message))
        return None, EXIT_REFUSED
    for d in diags:
        warn("warning: %s: %s" % (d.name, d.message))
    return text, None


def run(files, as_json=False, strict=False):
    """Lint ``files`` and print a report. Returns a process exit code.

    Shared entry point used by both the standalone shim and the ``slac`` CLI.
    """
    try:
        schema = load_schema()
    except Exception as e:  # pragma: no cover
        print("could not load schema at %s: %s" % (SCHEMA_PATH, e), file=sys.stderr)
        return 2

    results = {}
    total_errors = 0
    total_warnings = 0
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            results[path] = [Diagnostic("SLACSyntaxError", "cannot read file: %s" % e)]
            total_errors += 1
            continue
        diags = lint_text(text, schema)
        results[path] = diags
        for d in diags:
            if d.severity == "error":
                total_errors += 1
            else:
                total_warnings += 1

    exit_code = 1 if (total_errors or (strict and total_warnings)) else 0

    if as_json:
        out = {
            p: [d.as_dict() for d in diags] for p, diags in results.items()
        }
        print(json.dumps(out, indent=2))
        return exit_code

    for path, diags in results.items():
        if not diags:
            print("\033[32mPASS\033[0m %s" % path)
            continue
        n_err = sum(1 for d in diags if d.severity == "error")
        tag = "\033[31mFAIL\033[0m" if n_err else "\033[33mWARN\033[0m"
        print("%s %s" % (tag, path))
        for d in diags:
            loc = ":%d" % d.line if d.line else ""
            colour = "\033[31m" if d.severity == "error" else "\033[33m"
            print("  %s%s\033[0m%s: %s  [fixSafety: %s]"
                  % (colour, d.name, loc, d.message, d.fix_safety))
        print()

    summary = "%d error(s), %d warning(s)" % (total_errors, total_warnings)
    if strict and total_warnings:
        summary += " (--strict: warnings count as errors)"
    print(summary)
    return exit_code


def main(argv=None):
    """Standalone lint entry point (used by the back-compat shim)."""
    parser = argparse.ArgumentParser(description="SLAC linter (type-check + lint).")
    parser.add_argument("files", nargs="+", help="one or more .slac.md files")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--strict", action="store_true",
                        help="treat warnings as errors")
    args = parser.parse_args(argv)
    return run(args.files, args.json, args.strict)


if __name__ == "__main__":
    sys.exit(main())
