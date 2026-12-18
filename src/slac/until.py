"""The `until` language: parse, analyse and evaluate a loop's stop condition.

One grammar serves the linter (is `until` an expression? which signals does it
read?) and the runner (is it met?). There is no `eval()`: evaluation is a small
interpreter over the whitelisted AST with three truth values (Kleene logic):

    False and UNKNOWN  ->  False        True or UNKNOWN  ->  True
    True  and UNKNOWN  ->  UNKNOWN      not UNKNOWN      ->  UNKNOWN

A signal nobody has reported yet is UNKNOWN; so is a comparison with UNKNOWN,
a comparison between different kinds of value ("5" >= 1), and anything that is
not a real bool where a truth value is needed. That is what lets the runner
decide `until` from engine-run checks alone and skip the checker model.

`pass` is a Python keyword, so `tests.pass` is not valid Python. Keyword
attribute names are renamed before `ast.parse` and restored in the tree.
"""

import ast
import io
import keyword
import tokenize

# Allowed syntax: boolean ops, comparisons, names, attribute access, literals.
ALLOWED_NODES = (
    ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not,
    ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
    ast.Name, ast.Attribute, ast.Load, ast.Constant,
)
_LITERAL_TYPES = (bool, int, float, str, type(None))
_KW_PREFIX = "slac_kw_"  # keyword attributes (tests.pass) during parsing


class _Unknown:
    """The third truth value. It has no Python truth value, on purpose."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = object.__new__(cls)
        return cls._instance

    def __bool__(self):
        raise TypeError("UNKNOWN has no truth value; compare with `is UNKNOWN`")

    def __repr__(self):
        return "UNKNOWN"


UNKNOWN = _Unknown()


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def parse(expr):
    """The whitelisted AST of an expression `until`, or None if it is prose."""
    text = (expr or "").strip()
    if not text or _KW_PREFIX in text:
        return None
    try:
        tree = ast.parse(_rename_keyword_attrs(text), mode="eval")
    except (SyntaxError, ValueError, tokenize.TokenError):
        return None
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED_NODES):
            return None  # a call, subscript, lambda, ... -> prose
        if isinstance(node, ast.Constant) and type(node.value) not in _LITERAL_TYPES:
            return None
        if isinstance(node, ast.Attribute):
            if node.attr.startswith(_KW_PREFIX):
                node.attr = node.attr[len(_KW_PREFIX):]
            if _is_dunder(node.attr):
                return None
        if isinstance(node, ast.Name) and _is_dunder(node.id):
            return None
    return tree


def _is_dunder(name):
    return name.startswith("__") and name.endswith("__")


def _rename_keyword_attrs(text):
    """`tests.pass` -> `tests.slac_kw_pass`, leaving strings untouched."""
    tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    out, prev, changed = [], None, False
    for tok in tokens:
        kind, value = tok[0], tok[1]
        if (kind == tokenize.NAME and keyword.iskeyword(value)
                and prev is not None and prev[1] == "."):
            value, changed = _KW_PREFIX + value, True
        out.append((kind, value))
        if kind not in (tokenize.NL, tokenize.COMMENT):
            prev = (kind, value)
    return tokenize.untokenize(out) if changed else text


def references(tree):
    """Every signal read, as (root, attrs): `tests.pass` -> ('tests', ('pass',))."""
    refs = []

    def visit(node):
        if isinstance(node, ast.Attribute):
            attrs, cur = [], node
            while isinstance(cur, ast.Attribute):
                attrs.append(cur.attr)
                cur = cur.value
            if isinstance(cur, ast.Name):
                refs.append((cur.id, tuple(reversed(attrs))))
            return
        if isinstance(node, ast.Name):
            refs.append((node.id, ()))
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return refs


def analyze(expr):
    """(is_expression, root_names). Prose gives (False, set())."""
    tree = parse(expr)
    if tree is None:
        return False, set()
    return True, {root for root, _ in references(tree)}


def paths(expr):
    """The dotted signal paths an expression reads: {'ci.green', 'tests.total'}."""
    tree = parse(expr)
    if tree is None:
        return set()
    return {".".join((root,) + attrs) for root, attrs in references(tree)}


# --------------------------------------------------------------------------- #
# Three-valued evaluation
# --------------------------------------------------------------------------- #
def evaluate(tree, signals):
    """True, False or UNKNOWN for a parsed `until` over a signal namespace.

    `signals` is a dict of plain data; a missing name is UNKNOWN.
    """
    return _truth(_eval(tree.body, signals or {}))


def _truth(value):
    """Only a real bool is a truth value; anything else is UNKNOWN."""
    return value if isinstance(value, bool) else UNKNOWN


def _eval(node, env):
    if isinstance(node, ast.BoolOp):
        is_and = isinstance(node.op, ast.And)
        result = True if is_and else False
        for operand in node.values:
            t = _truth(_eval(operand, env))
            if is_and and t is False:
                return False
            if not is_and and t is True:
                return True
            if t is UNKNOWN:
                result = UNKNOWN
        return result
    if isinstance(node, ast.UnaryOp):  # `not` is the only unary op allowed
        t = _truth(_eval(node.operand, env))
        return UNKNOWN if t is UNKNOWN else (not t)
    if isinstance(node, ast.Compare):
        result, left = True, _eval(node.left, env)
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval(comparator, env)
            r = _compare(op, left, right)
            if r is False:
                return False
            if r is UNKNOWN:
                result = UNKNOWN
            left = right
        return result
    if isinstance(node, ast.Name):
        return env.get(node.id, UNKNOWN)
    if isinstance(node, ast.Attribute):
        base = _eval(node.value, env)
        return base.get(node.attr, UNKNOWN) if isinstance(base, dict) else UNKNOWN
    if isinstance(node, ast.Constant):
        return node.value
    raise ValueError("node not allowed in `until`: %s" % type(node).__name__)


def _kind(value):
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if value is None:
        return "null"
    return None  # UNKNOWN, dicts, lists: not comparable


def _compare(op, a, b):
    """Compare two values of the same kind; anything else is UNKNOWN."""
    ka, kb = _kind(a), _kind(b)
    if ka is None or ka != kb:
        return UNKNOWN
    if isinstance(op, ast.Eq):
        return a == b
    if isinstance(op, ast.NotEq):
        return a != b
    if ka not in ("number", "string"):
        return UNKNOWN  # True < False is not a question a loop should ask
    if isinstance(op, ast.Lt):
        return a < b
    if isinstance(op, ast.LtE):
        return a <= b
    if isinstance(op, ast.Gt):
        return a > b
    return a >= b


# Public names for the static analysis (analysis.py), which reuses these rules.
compare = _compare
kind_of = _kind


def unresolved(tree, signals):
    """Dotted paths whose value is missing (UNKNOWN), for "waiting on" messages."""
    out = []
    for root, attrs in references(tree):
        value = (signals or {}).get(root, UNKNOWN)
        for attr in attrs:
            value = value.get(attr, UNKNOWN) if isinstance(value, dict) else UNKNOWN
        if value is UNKNOWN:
            path = ".".join((root,) + attrs)
            if path not in out:
                out.append(path)
    return out
