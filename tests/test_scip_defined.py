"""ScipReferences.defined in a file the index covers but references nothing
in (a module of definitions only)."""

import types
import unittest

from deepthought.analysis.tools.scip.calls import ScipReferences


class DefinedTest(unittest.TestCase):
    def test_a_file_with_definitions_and_no_references(self):
        definition = types.SimpleNamespace(
            file="models.py", line=1, column=6, native_id="pkg/models.Item#"
        )
        view = types.SimpleNamespace(
            definitions={("models.py", "pkg/models.Item#"): [definition]},
            encodings={},
            encoding=lambda _: "utf-8",
        )
        references = object.__new__(ScipReferences)
        references.covering = {"models.py": view}
        references.lines = types.SimpleNamespace(get=lambda f, n: "class Item:")
        self.assertEqual(references.defined("models.py", 1, 6), ("pkg/models.Item#",))


if __name__ == "__main__":
    unittest.main()
