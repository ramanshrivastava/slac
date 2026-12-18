"""The `slac` command-line interface.

Subcommands:
    slac lint FILE...     validate .slac.md loop files (type-check + lint)
    slac run FILE         execute a loop (maker -> checks -> checker -> until)
    slac new NAME         scaffold a starter loop that lints clean
    slac explain [NAME]   explain a diagnostic (or list them all)
"""

import argparse
import os
import sys

from . import __version__
from .compiler import TARGETS, compile_file
from .linter import run as lint_run
from .runner import run as run_loop

STARTER = """\
---
type: slac.loop
loop: {name}
version: 0.1.0
title: {title}
description: TODO — one sentence on what this loop achieves.

context:
  - cmd: git status --short
  - cmd: git diff --stat

checks:                 # commands the ENGINE runs after the maker: facts, not opinions
  tests:
    cmd: make test      # TODO: your test command
    timeout: 600        # seconds; pass defaults to `exit == 0`

protect: ["tests/**", ".github/**"]   # the maker must not change these (nor this file)
stall_after: 3          # stop if the checks give the same result 3 times in a row

agents:
  maker:
    model: opus
    instructions: |
      TODO: what the implementer should do each iteration.
  checker:
    model: opus
    mode: refute        # a SEPARATE agent confirms "done" — never the maker
    instructions: |
      TODO: what the checker verifies that the checks can't (e.g. intent, scope).

until: tests.pass and checker.approved and consecutive_green >= 2

state: ./log.md         # on-disk memory between runs (OKF log.md)

boundaries:
  always: []
  ask: []
  never:
    - commit secrets

max_iterations: 20
budget:
  tokens: 500_000
---

# Goal

TODO: one clear sentence describing the outcome this loop drives toward.
"""

DIAGNOSTICS = {
    "SLACSyntaxError": "ERROR — the file isn't a well-formed SLAC document "
                       "(no/unclosed frontmatter, or YAML that doesn't parse; the "
                       "line is given). Like Python's SyntaxError.",
    "MissingFieldError": "ERROR — a required field or the '# Goal' section is "
                         "absent. Like a missing function argument.",
    "UnknownFieldError": "ERROR — a frontmatter key SLAC doesn't define; catches "
                         "typos (suggests the nearest real field). Like NameError.",
    "TypeError": "ERROR — a field has the wrong type (e.g. context as a string).",
    "ValueError": "ERROR — a field's value is out of range / not an allowed enum.",
    "NoCheckerWarning": "WARNING — maker but no checker; it grades its own work "
                        "(the /goal footgun). Add agents.checker.",
    "NoStateWarning": "WARNING — no state file; the loop forgets between runs. "
                      "Add state: ./log.md.",
    "UnreachableStopWarning": "WARNING — `until` names a signal nothing produces, "
                              "so the loop can never stop on it.",
    "NoBoundaryWarning": "WARNING — no boundaries.never; the loop has no hard stops.",
    "RunawayWarning": "WARNING — no max_iterations and no budget; it can run forever.",
    "SignalAttributeError": "ERROR — `until` reads a field an engine-owned name doesn't "
                            "define: a check has only .pass, .exit and .timed_out; "
                            "`checker` has only .approved.",
    "NoChecksWarning": "WARNING — `until` reads no engine-run check, so every fact it "
                       "depends on comes from a model. Add `checks:`.",
    "UnusedCheckerWarning": "WARNING — a checker is declared but `until` never reads it "
                            "(no checker signal, no checker.approved), so it is never "
                            "called.",
    "NoProtectWarning": "WARNING — `checks` without `protect`: the maker could edit the "
                        "tests or config the checks run.",
}


def cmd_lint(args):
    return lint_run(args.files, as_json=args.json, strict=args.strict)


def cmd_run(args):
    return run_loop(
        args.file,
        maker_engine=args.maker_engine,
        checker_engine=args.checker_engine,
        max_iter=args.max_iter,
        permission_mode=args.permission_mode,
        dry_run=args.dry_run,
    )


def cmd_compile(args):
    return compile_file(args.file, args.target, output=args.output)


def cmd_new(args):
    name = args.name
    if not name.replace("_", "a").isalnum() or not name[0].isalpha() or not name.islower():
        print("loop name must be snake_case (lowercase letters, digits, underscores)",
              file=sys.stderr)
        return 1
    title = name.replace("_", " ").title()
    content = STARTER.format(name=name, title=title)
    out = args.output or "%s.slac.md" % name
    if os.path.exists(out) and not args.force:
        print("refusing to overwrite %s (use --force)" % out, file=sys.stderr)
        return 1
    with open(out, "w", encoding="utf-8") as f:
        f.write(content)
    print("wrote %s" % out)
    print("next: fill in the TODOs, then `slac lint %s`" % out)
    return 0


def cmd_explain(args):
    if args.name:
        desc = DIAGNOSTICS.get(args.name)
        if not desc:
            print("unknown diagnostic: %s" % args.name, file=sys.stderr)
            print("known: %s" % ", ".join(sorted(DIAGNOSTICS)), file=sys.stderr)
            return 1
        print("%s\n  %s" % (args.name, desc))
        return 0
    for name in sorted(DIAGNOSTICS, key=lambda n: (n.endswith("Warning"), n)):
        print("%-24s %s" % (name, DIAGNOSTICS[name].split(" — ")[0]))
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="slac",
        description="SLAC — Structured Language for Agentic Coding.",
    )
    p.add_argument("--version", action="version", version="slac %s" % __version__)
    sub = p.add_subparsers(dest="command")

    pl = sub.add_parser("lint", help="validate .slac.md loop files")
    pl.add_argument("files", nargs="+", help="one or more .slac.md files")
    pl.add_argument("--json", action="store_true", help="machine-readable findings")
    pl.add_argument("--strict", action="store_true", help="warnings become errors")
    pl.set_defaults(func=cmd_lint)

    pr = sub.add_parser(
        "run", help="execute a loop (maker -> checks -> checker -> until)",
        description="Execute a loop. Exit codes: 0 done, 1 exhausted, 2 refused "
                    "(lint errors), 3 engine unavailable, 4 error (an agent call "
                    "failed), 5 blocked (a protected path changed), 6 stalled.")
    pr.add_argument("file", help="the .slac.md loop to run")
    pr.add_argument("--dry-run", action="store_true",
                    help="show the execution plan and run nothing")
    pr.add_argument("--max-iter", type=int, default=None,
                    help="override the loop's max_iterations")
    pr.add_argument("--maker-engine", default=None,
                    help="engine for the maker (default: agents.maker.engine, "
                         "else claude_cli)")
    pr.add_argument("--checker-engine", default=None,
                    help="engine for the checker (default: agents.checker.engine, "
                         "else the maker's engine)")
    pr.add_argument("--permission-mode", default="default",
                    help="permission mode passed to the CLI backend")
    pr.set_defaults(func=cmd_run)

    pc = sub.add_parser(
        "compile", help="lower a loop: its typed plan, or a /goal for another engine",
        description="Lower a loop. json: the typed plan (slac.plan/1) and its static "
                    "analysis. claude-code / codex: a /goal lowering with a loss report "
                    "of every guarantee the target cannot enforce. Exit codes: 0 ok, 1 "
                    "cannot be lowered onto the target, 2 refused (lint errors).")
    pc.add_argument("file", help="the .slac.md loop to compile")
    pc.add_argument("--target", choices=sorted(TARGETS), default="json",
                    help="what to compile to (default: json)")
    pc.add_argument("-o", "--output", help="write to this file instead of stdout")
    pc.set_defaults(func=cmd_compile)

    pn = sub.add_parser("new", help="scaffold a starter loop that lints clean")
    pn.add_argument("name", help="snake_case loop name")
    pn.add_argument("-o", "--output", help="output path (default: <name>.slac.md)")
    pn.add_argument("--force", action="store_true", help="overwrite if it exists")
    pn.set_defaults(func=cmd_new)

    pe = sub.add_parser("explain", help="explain a diagnostic (or list them all)")
    pe.add_argument("name", nargs="?", help="diagnostic name, e.g. NoCheckerWarning")
    pe.set_defaults(func=cmd_explain)

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
