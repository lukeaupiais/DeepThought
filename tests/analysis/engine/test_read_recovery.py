"""A file the grammar reads only in part is kept as partial: names it
recovers empty from a syntax error are left out, and a file that fails
after its parse is reported once, as failed."""

import hashlib
import importlib.util
import unittest

from deepthought.analysis.engine import orchestrator

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

# TypeScript 4.9's `accessor` keyword makes a method named accessor with
# type parameters a syntax error for the grammar.
SOURCE = b"""export class Builder<T> {
\tprivate config: Partial<T>;
\taccessor<V>(
\t\taccessor: Fn<T, V>
\t): Builder<T> {
\t\treturn this;
\t}
}
"""


def read(source):
    job = (
        "typescript",
        "",
        source,
        "r",
        "x.ts",
        hashlib.sha256(source).hexdigest(),
        None,
    )
    return orchestrator._read_facts(job, None)


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar not installed")
class RecoveryTests(unittest.TestCase):
    def test_a_partly_read_class_keeps_its_named_members(self):
        found = read(SOURCE)
        self.assertEqual([c.status for c in found.coverage], ["partial"])
        (builder,) = [d for d in found.definitions if d.fields]
        self.assertEqual(builder.fields, (("config", "Partial"),))
        self.assertTrue(all(builder.properties))

    def test_a_file_failing_after_its_parse_is_reported_once(self):
        original = orchestrator.extract

        def failing(*args, **kwargs):
            raise ValueError("broken")

        orchestrator.extract = failing
        try:
            found = read(SOURCE)
        finally:
            orchestrator.extract = original
        self.assertEqual([c.status for c in found.coverage], ["failed"])


if __name__ == "__main__":
    unittest.main()
