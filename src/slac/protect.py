"""Tamper protection: paths the maker must not change.

The runner snapshots the protected paths just before the maker's turn and
compares right after it. A file added, removed or modified under a protected
glob is a change; so is any change to the loop file itself, which is always
protected. What happens next is decided by `on_tamper`, below.

Snapshots are content hashes (stdlib `hashlib`), so this works outside git and
is not fooled by preserved mtimes. Tool caches that test runs write on their own
(`__pycache__`, `.pytest_cache`, ...) and `.git` are never part of a snapshot.

Glob syntax, relative to the loop file's directory:

    *    any characters except '/'        **   any number of directories
    ?    one character except '/'         [ab] a character class
    a directory name (or `dir/`) protects everything under it
"""

import hashlib
import os
import re

IGNORED_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})

_GLOB_CHARS = "*?["


# --------------------------------------------------------------------------- #
# The tamper policy. Kept deliberately small and on its own, so it can be
# changed by hand without touching the runner.
# --------------------------------------------------------------------------- #
def on_tamper(changed_paths, iteration):
    """Decide what happens when the maker changed a protected path.

    Args:
        changed_paths: sorted list of paths (relative to the loop file's
            directory, '/'-separated) that were added, removed or modified
            under a `protect` glob, or the loop file itself.
        iteration: the 1-based iteration in which the maker changed them.

    Returns:
        "stop"     end the run now in the terminal state `blocked` (exit 5).
                   The change is NOT reverted; it is listed in log.md.
        "continue" record the change in log.md and carry on with the checks.

    Default: "stop". A maker that edits the tests or the loop file to get to
    green has stopped doing the job, so nothing it reports after that can be
    trusted, including the engine's checks it may have rewritten.
    """
    return "stop"


# --------------------------------------------------------------------------- #
# Snapshot and compare
# --------------------------------------------------------------------------- #
def snapshot(patterns, root, always=()):
    """{relpath: sha256} for every file under `root` matched by `patterns`.

    `always` are extra relative paths (e.g. the loop file) included whenever
    they exist.
    """
    root = os.path.abspath(root)
    files = {}
    for pattern in patterns or []:
        regex, base = _compile(pattern)
        for rel in _walk(root, base):
            if regex.match(rel):
                files[rel] = None
    for rel in always:
        if os.path.isfile(os.path.join(root, rel)):
            files[rel.replace(os.sep, "/")] = None
    return {rel: _hash(os.path.join(root, rel)) for rel in sorted(files)}


def changed(before, after):
    """Sorted paths added, removed or modified between two snapshots."""
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


def pattern_error(pattern):
    """None if `pattern` can be a protect glob, else a short reason."""
    p = pattern.replace("\\", "/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        return "must be relative to the loop file's directory"
    if ".." in p.split("/"):
        return "must not contain '..'"
    return None


def _hash(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except OSError as e:
        return "unreadable: %s" % e.strerror
    return h.hexdigest()


def _walk(root, base):
    """Relative '/'-paths of the files under root/base, skipping IGNORED_DIRS."""
    start = os.path.join(root, base) if base else root
    if os.path.isfile(start):
        yield base
        return
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
        for name in sorted(filenames):
            yield name if rel_dir == "." else rel_dir + "/" + name


def _compile(pattern):
    """(regex over relative '/'-paths, literal base directory to walk from)."""
    p = pattern.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    if p.endswith("/"):
        p += "**"
    parts = [s for s in p.split("/") if s]
    literal = []
    for part in parts:
        if any(c in part for c in _GLOB_CHARS):
            break
        literal.append(part)
    if len(literal) == len(parts):  # no glob characters: a file or a directory
        return re.compile("^" + re.escape("/".join(parts)) + "(?:/.*)?$"), "/".join(parts)
    return re.compile("^" + _glob_regex(parts) + "$"), "/".join(literal)


def _glob_regex(parts):
    out = []
    for k, part in enumerate(parts):
        last = k == len(parts) - 1
        if part == "**":
            out.append(".*" if last else "(?:.*/)?")
            continue
        out.append(_segment_regex(part) + ("" if last else "/"))
    return "".join(out)


def _segment_regex(seg):
    out, i = [], 0
    while i < len(seg):
        c = seg[i]
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = seg.find("]", i + 2)
            if j < 0:
                out.append(re.escape(c))
            else:
                body = seg[i + 1:j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)
