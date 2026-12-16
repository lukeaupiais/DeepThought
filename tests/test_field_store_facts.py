import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.engine.post_processing.field_store_facts import read_stores
from deepthought.analysis.tools.tree_sitter.syntax import (
    declaration_sources,
    make_parser,
    parse_source,
)


class ReadStoresTests(unittest.TestCase):
    def test_reads_what_index_stores_on_each_declaration(self):
        source = (
            "package p\n\n"
            "type T struct{ N int }\n\n"
            "func (t *T) Set(n int) {\n\tt.N = n\n}\n\n"
            "func fill(o *T) {\n\to.N = 1\n}\n\n"
            "func plain() int {\n\treturn 1\n}\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "p.go").write_text(source)
            found = read_stores(directory, "repo", {"p.go": "go"})
        content = source.encode()
        expected = {
            key: value["field_store_lines"]
            for key, value in declaration_sources(
                parse_source(make_parser("go", ".go"), "go", ".go", content),
                content,
                "repo",
                "p.go",
                language="go",
            ).items()
            if value.get("field_store_lines")
        }
        self.assertEqual(found, {"p.go": expected})
        self.assertEqual(sorted(expected.values()), [["10:p0"], ["6:r"]])


if __name__ == "__main__":
    unittest.main()
