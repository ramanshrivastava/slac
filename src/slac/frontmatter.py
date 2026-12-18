"""Split a `.slac.md` file into frontmatter + body, and parse the frontmatter.

Two YAML paths, one result. Whichever parser runs, the same file gives the same
data:

- **PyYAML** (optional), through a SafeLoader that does not resolve timestamps,
  so an unquoted `timestamp: 2026-06-18T00:00:00Z` stays the string the author
  wrote instead of becoming a `datetime`.
- **The bundled parser** (zero dependencies) for the subset of YAML that SLAC
  files use. Its scalar rules (bool, null, int, float) are PyYAML's YAML 1.1
  rules, and it *rejects* what it cannot parse the way PyYAML would (a plain
  value containing ': ', an alias, a multi-line flow list, ...) instead of
  guessing.

After parsing, `normalise` turns any remaining date/datetime into an ISO-8601
string and every mapping key into a string. Any parse failure is raised as
`SlacSyntax` with a line number (relative to the frontmatter text), never as a
raw traceback.

Set `SLAC_NO_PYYAML=1` to force the bundled parser; the test suite and CI use it
to run everything against both.
"""

import datetime
import os
import re

TIMESTAMP_TAG = "tag:yaml.org,2002:timestamp"


class SlacSyntax(Exception):
    """The file is not a well-formed SLAC document. `line` is 1-based, or None."""

    def __init__(self, message, line=None):
        Exception.__init__(self, message)
        self.message = message
        self.line = line


# --------------------------------------------------------------------------- #
# Splitting
# --------------------------------------------------------------------------- #
def split_frontmatter(text):
    """Return (frontmatter_text, body_text, fm_first_line).

    `fm_first_line` is the 1-based line number, in the file, of the first line of
    frontmatter content (the line after the opening `---`).
    """
    text = text.lstrip("﻿").replace("\r\n", "\n")
    lines = text.split("\n")
    i = 0
    while i < len(lines) and lines[i].strip() == "":
        i += 1
    if i >= len(lines) or lines[i].strip() != "---":
        raise SlacSyntax("file must start with a '---' YAML frontmatter block", line=1)
    fm_start = i + 1
    j = fm_start
    while j < len(lines) and lines[j].strip() != "---":
        j += 1
    if j >= len(lines):
        raise SlacSyntax("frontmatter block is not closed with '---'", line=i + 1)
    return "\n".join(lines[fm_start:j]), "\n".join(lines[j + 1:]), fm_start + 1


# --------------------------------------------------------------------------- #
# Parsing: pick a parser, then normalise
# --------------------------------------------------------------------------- #
def active_parser():
    """'pyyaml' if PyYAML is importable and not disabled, else 'bundled'."""
    if os.environ.get("SLAC_NO_PYYAML", "") not in ("", "0"):
        return "bundled"
    try:
        import yaml  # noqa: F401
    except ImportError:
        return "bundled"
    return "pyyaml"


def parse_frontmatter(fm_text, parser=None):
    """Parse frontmatter YAML into a dict.

    parser: None (choose with `active_parser`), 'pyyaml' or 'bundled'.
    Raises SlacSyntax (with a 1-based line relative to `fm_text`) on any failure.
    """
    parser = parser or active_parser()
    data = _pyyaml_parse(fm_text) if parser == "pyyaml" else _bundled_parse(fm_text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SlacSyntax("frontmatter must be a mapping", line=1)
    try:
        return normalise(data)
    except RecursionError:
        raise SlacSyntax("frontmatter contains a recursive alias", line=1) from None


def normalise(value):
    """Make parsed YAML plain data: ISO-8601 strings for dates, string keys."""
    if isinstance(value, dict):
        return {_key(k): normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalise(v) for v in value]
    if isinstance(value, datetime.date):  # datetime.datetime is a subclass
        return _iso(value)
    return value


def _iso(value):
    text = value.isoformat()
    return text[:-6] + "Z" if text.endswith("+00:00") else text


def _key(k):
    if isinstance(k, str):
        return k
    if isinstance(k, bool):
        return "true" if k else "false"
    if k is None:
        return "null"
    if isinstance(k, datetime.date):
        return _iso(k)
    return str(k)


# --------------------------------------------------------------------------- #
# PyYAML path
# --------------------------------------------------------------------------- #
_LOADER = []


def _pyyaml_loader():
    """A SafeLoader that leaves timestamps as the strings the author wrote."""
    if not _LOADER:
        import yaml

        class Loader(yaml.SafeLoader):
            pass

        Loader.yaml_implicit_resolvers = {
            first: [(tag, rx) for tag, rx in resolvers if tag != TIMESTAMP_TAG]
            for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
        }
        _LOADER.append((yaml, Loader))
    return _LOADER[0]


_HINTS = {
    "mapping values are not allowed here":
        " (a plain value can't contain ': '; quote it)",
}


def _pyyaml_parse(fm_text):
    yaml, loader = _pyyaml_loader()
    try:
        return yaml.load(fm_text, Loader=loader)  # noqa: S506 (a SafeLoader subclass)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        problem = getattr(e, "problem", None) or str(e).split("\n")[0]
        if problem in _HINTS:
            problem += _HINTS[problem]
        raise SlacSyntax("frontmatter is not valid YAML: %s" % problem,
                         line=mark.line + 1 if mark is not None else 1) from None


# --------------------------------------------------------------------------- #
# Bundled path: a small block-YAML parser for the SLAC subset
# --------------------------------------------------------------------------- #
class _Line(str):
    """A source line that remembers its 1-based line number (`no`)."""

    no = 0

    def __new__(cls, text, no):
        s = str.__new__(cls, text)
        s.no = no
        return s


def _bundled_parse(fm_text):
    lines = [_Line(t, k + 1) for k, t in enumerate(fm_text.split("\n"))]
    return _parse_all(lines)


def _parse_all(lines):
    """Parse one node from `lines` and insist that nothing is left over."""
    value, i = _parse_node(lines, 0)
    i = _next_meaningful(lines, i)
    if i < len(lines):
        raise SlacSyntax(
            "frontmatter is not valid YAML: unexpected indentation or text "
            "(multi-line plain or quoted values are not supported by the bundled "
            "parser; use a | block)", line=lines[i].no)
    return value


def _fail(message, line):
    raise SlacSyntax("frontmatter is not valid YAML: %s" % message, line=line.no)


def _scan(s):
    """mask[i] is True where s[i] is inside a quoted scalar (quotes included).

    A quote opens a quoted scalar only where a YAML token may start: at the start
    of the text, after `[`, `{` or `,`, after `: `, or after a `- `/`? ` indicator.
    Anywhere else (`don't`) it is an ordinary character of a plain scalar.
    """
    mask = [False] * len(s)
    at_start, i, n = True, 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t":
            i += 1
            continue
        if at_start and c in "\"'":
            j = _close_quote(s, i)
            end = n if j < 0 else j + 1
            for k in range(i, end):
                mask[k] = True
            at_start, i = False, end
            continue
        spaced = i + 1 >= n or s[i + 1] in " \t"
        if c in "[{,":
            at_start = True
        elif c == ":" and spaced:
            at_start = True
        elif c in "-?" and at_start and spaced:
            at_start = True
        else:
            at_start = False
        i += 1
    return mask


def _close_quote(s, i):
    """Index of the quote that closes the one at s[i], or -1."""
    q, j = s[i], i + 1
    while j < len(s):
        c = s[j]
        if q == '"' and c == "\\":
            j += 2
            continue
        if c == q:
            if q == "'" and j + 1 < len(s) and s[j + 1] == "'":
                j += 2
                continue
            return j
        j += 1
    return -1


def _strip_comment(s):
    mask = _scan(s)
    for i, c in enumerate(s):
        if c == "#" and not mask[i] and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def _is_blank_or_comment(s):
    return _strip_comment(s).strip() == ""


def _next_meaningful(lines, i):
    while i < len(lines) and _is_blank_or_comment(lines[i]):
        i += 1
    return i


def _indent(s):
    return len(s) - len(s.lstrip(" "))


def _is_seq_entry(content):
    return content == "-" or content.startswith("- ")


def _split_key(content):
    """(key, value) at the first unquoted top-level ': ' (or final ':'), else None."""
    mask, depth = _scan(content), 0
    for i, c in enumerate(content):
        if mask[i]:
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == ":" and depth == 0 and (i + 1 == len(content) or content[i + 1] in " \t"):
            return content[:i].strip(), content[i + 1:].strip()
    return None


def _split_top_commas(s):
    mask, depth, parts, start = _scan(s), 0, [], 0
    for i, c in enumerate(s):
        if mask[i]:
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(s[start:i])
            start = i + 1
    parts.append(s[start:])
    if parts and parts[-1].strip() == "":
        parts.pop()  # a trailing comma is allowed: [a, b,]
    return parts


def _check_indent(line):
    lead = line[:len(line) - len(line.lstrip(" \t"))]
    if "\t" in lead:
        _fail("tabs are not allowed in indentation", line)


def _parse_node(lines, i):
    """Parse the block node at the next meaningful line. Returns (value, next_i)."""
    i = _next_meaningful(lines, i)
    if i >= len(lines):
        return None, i
    line = lines[i]
    _check_indent(line)
    content = _strip_comment(line).strip()
    if _is_seq_entry(content):
        return _parse_sequence(lines, i, _indent(line))
    if _split_key(content) is not None:
        return _parse_mapping(lines, i, _indent(line))
    if content in _BLOCK_HEADERS:
        _fail("block scalars (| or >) are only supported as mapping values by "
              "the bundled parser", line)
    return _scalar(content, line), i + 1


_BLOCK_HEADERS = ("|", "|-", "|+", ">", ">-", ">+")


def _parse_mapping(lines, i, indent):
    result = {}
    while True:
        i = _next_meaningful(lines, i)
        if i >= len(lines):
            break
        line = lines[i]
        _check_indent(line)
        content = _strip_comment(line).strip()
        if _indent(line) != indent or _is_seq_entry(content):
            break
        kv = _split_key(content)
        if kv is None:
            _fail("expected 'key: value', got %r" % content, line)
        key, val = _scalar(kv[0], line), kv[1]
        if val == "":
            j = _next_meaningful(lines, i + 1)
            nxt = lines[j] if j < len(lines) else None
            if nxt is not None and _indent(nxt) > indent:
                result[key], i = _parse_node(lines, j)
            elif (nxt is not None and _indent(nxt) == indent
                  and _is_seq_entry(_strip_comment(nxt).strip())):
                result[key], i = _parse_sequence(lines, j, indent)  # "key:\n- item"
            else:
                result[key], i = None, i + 1
        elif val in _BLOCK_HEADERS:
            result[key], i = _block_scalar(lines, i + 1, indent, val, line)
        else:
            result[key], i = _scalar(val, line), i + 1
    return result, i


def _block_scalar(lines, i, parent_indent, header, header_line):
    captured, base = [], None
    while i < len(lines):
        raw = lines[i].rstrip("\r")
        if raw.strip() == "":
            captured.append("")
            i += 1
            continue
        ind = _indent(raw)
        if ind <= parent_indent:
            break
        if base is None:
            base = ind
        elif ind < base:
            _fail("a block scalar line is less indented than its first line", lines[i])
        captured.append(raw[base:])
        i += 1
    trailing = 0
    while captured and captured[-1] == "":
        captured.pop()
        trailing += 1
    if header.startswith(">"):
        if any(ln[:1] in (" ", "\t") for ln in captured):
            _fail("folded (>) blocks with extra-indented lines are not supported by "
                  "the bundled parser; use |", header_line)
        text = _fold(captured)
    else:
        text = "\n".join(captured)
    if not captured:
        return "", i
    chomp = header[1:]
    if chomp == "-":
        return text, i
    if chomp == "+":
        return text + "\n" * (1 + trailing), i
    return text + "\n", i


def _fold(lines):
    """YAML folding for plain text lines: single breaks become spaces, and each
    empty line becomes one newline."""
    out = lines[0] if lines else ""
    for k in range(1, len(lines)):
        cur, prev = lines[k], lines[k - 1]
        if cur == "":
            out += "\n"
        elif prev != "":
            out += " " + cur
        else:
            out += cur
    return out


def _parse_sequence(lines, i, indent):
    items = []
    while True:
        i = _next_meaningful(lines, i)
        if i >= len(lines):
            break
        line = lines[i]
        _check_indent(line)
        content = _strip_comment(line).strip()
        if _indent(line) != indent or not _is_seq_entry(content):
            break
        rest = content[1:]
        child_indent = indent + 1 + (len(rest) - len(rest.lstrip(" ")))
        rest = rest.strip()
        sub = [_Line(" " * child_indent + rest, line.no)] if rest else []
        i += 1
        while i < len(lines):
            nxt = lines[i]
            if _is_blank_or_comment(nxt):
                i += 1
                continue
            if _indent(nxt) >= child_indent and not (
                    _indent(nxt) == indent and _is_seq_entry(_strip_comment(nxt).strip())):
                sub.append(nxt)
                i += 1
            else:
                break
        items.append(_parse_all(sub) if sub else None)
    return items, i


# -- scalars ---------------------------------------------------------------- #
# PyYAML's YAML 1.1 implicit resolvers (resolver.py), so both parsers type a
# plain scalar the same way. Timestamps are deliberately left as strings.
_BOOL = re.compile(r"^(?:yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE"
                   r"|on|On|ON|off|Off|OFF)$")
_FLOAT = re.compile(r"""^(?:[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+][0-9]+)?
                    |\.[0-9_]+(?:[eE][-+][0-9]+)?
                    |[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*
                    |[-+]?\.(?:inf|Inf|INF)
                    |\.(?:nan|NaN|NAN))$""", re.X)
_INT = re.compile(r"""^(?:[-+]?0b[0-1_]+
                  |[-+]?0[0-7_]+
                  |[-+]?(?:0|[1-9][0-9_]*)
                  |[-+]?0x[0-9a-fA-F_]+
                  |[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+)$""", re.X)
_NULL = re.compile(r"^(?:~|null|Null|NULL)$")

_ESCAPES = {
    "0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v",
    "f": "\f", "r": "\r", "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\",
    "N": "\x85", "_": "\xa0", "L": " ", "P": " ",
}
_HEX_WIDTH = {"x": 2, "u": 4, "U": 8}


def _scalar(s, line):
    s = s.strip()
    if s == "":
        return None
    if s[0] in "\"'":
        return _unquote(s, line)
    if s[0] == "[":
        return _flow(s, line, "[", "]", _flow_seq)
    if s[0] == "{":
        return _flow(s, line, "{", "}", _flow_map)
    _check_plain(s, line)
    return _resolve_plain(s)


def _check_plain(s, line):
    """Reject plain scalars that PyYAML rejects (or reads as something else)."""
    if s[0] in "@`%":
        _fail("a plain value can't start with %r; quote it" % s[0], line)
    if s[0] in "*&!":
        _fail("aliases, anchors and tags (%r) are not supported by the bundled "
              "parser; quote the value" % s[0], line)
    if s[0] in "|>":
        _fail("unsupported block scalar header %r" % s, line)
    if s in ("-", "?", "=") or s.startswith(("- ", "? ")):
        _fail("unexpected %r; quote the value" % s.split(" ")[0], line)
    if ": " in s or s.endswith(":") or ":\t" in s:
        _fail("a plain value can't contain ': ' (%s); quote it" % s, line)


def _resolve_plain(s):
    if _BOOL.match(s):
        return s.lower() in ("yes", "true", "on")
    if _FLOAT.match(s):
        return _to_float(s)
    if _INT.match(s):
        return _to_int(s)
    if _NULL.match(s):
        return None
    return s


def _sign(s):
    if s[0] in "+-":
        return (-1 if s[0] == "-" else 1), s[1:]
    return 1, s


def _base60(digits, conv):
    value = 0
    for part in digits.split(":"):
        value = value * 60 + conv(part)
    return value


def _to_int(s):
    sign, v = _sign(s.replace("_", ""))
    if v == "0":
        return 0
    if v.startswith("0b"):
        return sign * int(v[2:], 2)
    if v.startswith("0x"):
        return sign * int(v[2:], 16)
    if v[0] == "0":
        return sign * int(v, 8)
    if ":" in v:
        return sign * _base60(v, int)
    return sign * int(v)


def _to_float(s):
    sign, v = _sign(s.replace("_", "").lower())
    if v == ".inf":
        return sign * float("inf")
    if v == ".nan":
        return float("nan")
    if ":" in v:
        return sign * _base60(v, float)
    return sign * float(v)


def _unquote(s, line):
    j = _close_quote(s, 0)
    if j < 0:
        _fail("unclosed quote (multi-line quoted values are not supported by the "
              "bundled parser; use a | block)", line)
    if s[j + 1:].strip():
        _fail("unexpected text after a quoted value: %r" % s[j + 1:].strip(), line)
    body = s[1:j]
    if s[0] == "'":
        return body.replace("''", "'")
    out, k = [], 0
    while k < len(body):
        c = body[k]
        if c != "\\":
            out.append(c)
            k += 1
            continue
        esc = body[k + 1:k + 2]
        if esc in _ESCAPES:
            out.append(_ESCAPES[esc])
            k += 2
        elif esc in _HEX_WIDTH:
            digits = body[k + 2:k + 2 + _HEX_WIDTH[esc]]
            if len(digits) != _HEX_WIDTH[esc] or not re.match(r"^[0-9a-fA-F]+$", digits):
                _fail("bad \\%s escape in a quoted value" % esc, line)
            out.append(chr(int(digits, 16)))
            k += 2 + len(digits)
        else:
            _fail("unknown escape \\%s in a quoted value" % esc, line)
    return "".join(out)


def _flow(s, line, opener, closer, parse_inner):
    mask, depth = _scan(s), 0
    for i, c in enumerate(s):
        if mask[i]:
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                if c != closer:
                    _fail("mismatched %r in a flow collection" % c, line)
                if s[i + 1:].strip():
                    _fail("unexpected text after %r: %r" % (closer, s[i + 1:].strip()), line)
                return parse_inner(s[1:i], line)
    _fail("unclosed %r (multi-line flow collections are not supported by the "
          "bundled parser)" % opener, line)


def _flow_seq(inner, line):
    if inner.strip() == "":
        return []
    items = []
    for part in _split_top_commas(inner):
        if part.strip() == "":
            _fail("empty item in a flow sequence", line)
        kv = _split_key(part.strip())
        if kv is not None and part.strip()[0] not in "[{":
            items.append({_scalar(kv[0], line): _scalar(kv[1], line)})  # [a: b]
        else:
            items.append(_scalar(part, line))
    return items


def _flow_map(inner, line):
    out = {}
    for part in _split_top_commas(inner):
        if part.strip() == "":
            _fail("empty entry in a flow mapping", line)
        kv = _split_key(part.strip())
        if kv is None:
            out[_scalar(part, line)] = None
        else:
            out[_scalar(kv[0], line)] = _scalar(kv[1], line)
    return out
