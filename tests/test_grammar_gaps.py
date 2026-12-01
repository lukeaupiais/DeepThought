"""Syntax errors the tree-sitter grammar reports in source the language's
own parser accepts (``deepthought.grammar_gaps``)."""

import tempfile
import unittest
from pathlib import Path

from deepthought.engine import analyze_repository
from deepthought.grammar_gaps import GRAMMAR_GAP, with_grammar_gaps

FILES = {
    # Go 1.26's new(expr): tree-sitter-go 0.25 cannot parse it.
    "go.mod": "module example.com/p\n\ngo 1.26\n",
    "deadline.go": (
        'package p\n\nimport "time"\n\n'
        "func Deadline(d time.Duration) *time.Time {\n"
        "\treturn new(time.Now().Add(d))\n}\n"
    ),
    # A call to a function named using after await.
    "sandbox.test.mjs": (
        "async function using(name, body) { return body(name); }\n"
        "export async function run() {\n"
        "  await using('open', async (sb) => sb);\n}\n"
    ),
}


class GrammarGapTests(unittest.TestCase):
    def analyze(self, files):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for name, text in files.items():
            (root / name).write_text(text)
        result = analyze_repository(root, repository_id="r")
        return result, with_grammar_gaps(result, root)

    def test_syntax_the_compiler_accepts_is_a_grammar_gap(self):
        before, (after, gaps) = self.analyze(FILES)
        self.assertEqual(before.status, "partial")
        self.assertEqual(
            {d.file for d in before.diagnostics},
            {"deadline.go", "sandbox.test.mjs"},
        )
        self.assertEqual(after.status, "succeeded")
        self.assertEqual(after.diagnostics, ())
        self.assertEqual(
            sorted((g.code, g.file) for g in gaps),
            [(GRAMMAR_GAP, "deadline.go"), (GRAMMAR_GAP, "sandbox.test.mjs")],
        )
        # The declarations around the unparsed part are still there.
        self.assertTrue(any(d.symbol == "Deadline" for d in after.definitions))

    def test_broken_source_stays_a_syntax_error(self):
        broken = {
            **FILES,
            "broken.go": "package p\n\nfunc Broken( {\n}\n",
            "broken.mjs": "export function broken( {\n",
        }
        _, (after, gaps) = self.analyze(broken)
        self.assertEqual(after.status, "partial")
        self.assertEqual(
            {(d.code, d.file) for d in after.diagnostics},
            {("syntax_error", "broken.go"), ("syntax_error", "broken.mjs")},
        )
        self.assertEqual({g.file for g in gaps}, {"deadline.go", "sandbox.test.mjs"})


if __name__ == "__main__":
    unittest.main()
