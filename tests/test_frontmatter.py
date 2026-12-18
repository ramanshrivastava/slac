"""Both YAML paths (PyYAML and the bundled parser) must give the same data.

The parity tests need PyYAML and are skipped without it; everything else runs
against whichever parser is active (SLAC_NO_PYYAML=1 forces the bundled one).
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from slac import cli  # noqa: E402
from slac.frontmatter import (  # noqa: E402
    SlacSyntax, active_parser, parse_frontmatter, split_frontmatter,
)
from slac.linter import lint_text, load_schema  # noqa: E402

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False

SCHEMA = load_schema()


def _loop_files():
    files = [os.path.join(ROOT, "examples", f)
             for f in sorted(os.listdir(os.path.join(ROOT, "examples")))
             if f.endswith(".slac.md")]
    return files + [os.path.join(ROOT, "test1_raman.slac.md")]


def _both(fm_text):
    return (parse_frontmatter(fm_text, parser="pyyaml"),
            parse_frontmatter(fm_text, parser="bundled"))


# Valid YAML that both parsers must read identically.
AGREE = [
    "a: yes\nb: No\nc: on\nd: OFF\ne: true\nf: nUll",
    "a: ~\nb: null\nc: Null\nd:",
    "a: 010\nb: 0x1F\nc: 1_000\nd: 10:30\ne: -7\nf: 0",
    "a: 1.\nb: .5\nc: 1e3\nd: 1.5e+3\ne: 0.1.0",
    "a: don't do it  # trailing comment\nb: [don't skip, b]",
    "a: 'it''s'\nb: \"x \\\" y \\u00e9\"\nc: '#not a comment'",
    "a: |\n  one\n  two\nb: |-\n  one\nc: |+\n  one\n\nd: x",
    "a: >\n  one\n  two\n\n  three\nb: >-\n  x\n  y",
    "a:\n- x\n- y\nb: 1",
    "a: [x, y,]\nb: {k: v, 'q': \"w\"}\nc: []\nd: {}",
    "yes: 1\n010: 2\nnull: 3",
    "t: 2026-06-18T00:00:00Z\nd: 2026-06-18\ne: 2026-06-18 10:00:00",
    "context:\n  - cmd: 'echo \"TODO: x\"'\n  - signal: ci   # c\n  -\n    file: a",
    "a:\n  -x\n  # comment\nb: x # c",
    "a: [x: y]",
    "a: http://example.com/x",
]

# Invalid YAML (or YAML the bundled parser can't do faithfully): both refuse.
REJECT = [
    '- cmd: echo "TODO: real fuel (x)"',
    "a: b: c",
    'a: {cmd: echo "a: b"}',
    "a: *.py",
    "a: @x",
    "a: - x",
    'a: "x" y',
    "a: [x,,y]",
    "a:\n\tb: 1",
    "a: 1\n  b: 2",
    "a: 'unclosed",
    "a: =",
]


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class ParsersAgree(unittest.TestCase):
    def test_every_loop_file(self):
        for path in _loop_files():
            with open(path, encoding="utf-8") as f:
                fm_text, _, _ = split_frontmatter(f.read())
            py, bundled = _both(fm_text)
            self.assertEqual(py, bundled, path)

    def test_scaffold(self):
        fm_text, _, _ = split_frontmatter(cli.STARTER.format(name="x", title="X"))
        py, bundled = _both(fm_text)
        self.assertEqual(py, bundled)

    def test_corpus(self):
        for text in AGREE:
            py, bundled = _both(text)
            # NaN != NaN, but the corpus has none; compare directly.
            self.assertEqual(py, bundled, text)

    def test_both_reject(self):
        for text in REJECT:
            for parser in ("pyyaml", "bundled"):
                with self.assertRaises(SlacSyntax, msg="%s: %r" % (parser, text)) as cm:
                    parse_frontmatter(text, parser=parser)
                self.assertIsNotNone(cm.exception.line)

    def test_same_line_for_the_scaffold_bug(self):
        text = "type: slac.loop\ncontext:\n  - cmd: echo \"TODO: x\"\n"
        lines = []
        for parser in ("pyyaml", "bundled"):
            with self.assertRaises(SlacSyntax) as cm:
                parse_frontmatter(text, parser=parser)
            lines.append(cm.exception.line)
        self.assertEqual(lines, [3, 3])


class Timestamps(unittest.TestCase):
    def test_unquoted_timestamp_stays_a_string(self):
        data = parse_frontmatter("timestamp: 2026-06-18T00:00:00Z")
        self.assertEqual(data["timestamp"], "2026-06-18T00:00:00Z")

    @unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
    def test_explicit_timestamp_tag_is_normalised(self):
        data = parse_frontmatter("t: !!timestamp 2026-06-18T00:00:00Z", parser="pyyaml")
        self.assertEqual(data["t"], "2026-06-18T00:00:00Z")


class SyntaxErrorsAreDiagnostics(unittest.TestCase):
    def test_bad_yaml_is_a_diagnostic_with_a_file_line(self):
        text = ("---\ntype: slac.loop\nloop: x\ncontext:\n"
                "  - cmd: echo \"TODO: x\"\n---\n# Goal\n")
        diags = lint_text(text, SCHEMA)  # must not raise
        self.assertEqual([d.name for d in diags], ["SLACSyntaxError"])
        self.assertEqual(diags[0].line, 5)
        self.assertIn("quote", diags[0].message)

    def test_unclosed_frontmatter(self):
        diags = lint_text("---\ntype: slac.loop\n", SCHEMA)
        self.assertEqual([d.name for d in diags], ["SLACSyntaxError"])

    def test_crlf_and_bom(self):
        fm, body, line = split_frontmatter("\ufeff---\r\na: 1\r\n---\r\n# Goal\r\n")
        self.assertEqual(parse_frontmatter(fm), {"a": 1})
        self.assertEqual(line, 2)


class ForceBundled(unittest.TestCase):
    def test_env_var_forces_the_bundled_parser(self):
        with mock.patch.dict(os.environ, {"SLAC_NO_PYYAML": "1"}):
            self.assertEqual(active_parser(), "bundled")

    def test_zero_means_not_forced(self):
        with mock.patch.dict(os.environ, {"SLAC_NO_PYYAML": "0"}):
            self.assertEqual(active_parser(), "pyyaml" if HAVE_YAML else "bundled")


class ScaffoldRoundTrip(unittest.TestCase):
    def test_new_loop_lints_clean_under_both_parsers(self):
        d = tempfile.mkdtemp()
        out = os.path.join(d, "demo_loop.slac.md")
        with mock.patch("sys.stdout"):
            self.assertEqual(cli.main(["new", "demo_loop", "-o", out]), 0)
        with open(out, encoding="utf-8") as f:
            text = f.read()
        parsers = ["bundled"] + (["pyyaml"] if HAVE_YAML else [])
        for parser in parsers:
            env = {"SLAC_NO_PYYAML": "1" if parser == "bundled" else "0"}
            with mock.patch.dict(os.environ, env):
                self.assertEqual([d.name for d in lint_text(text, SCHEMA)], [], parser)


if __name__ == "__main__":
    unittest.main()
