"""The names Python class attributes travel under in JSON."""

import unittest

from deepthought.analysis.adapters.languages.python.wire import members
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

SOURCE = b"""from typing import ClassVar


class Item(Base):
    id: int
    title: str = "x"
    registry: ClassVar[dict] = {}
    plain = 3

    def method(self) -> None:
        local: int = 1
"""


class PythonWireTests(unittest.TestCase):
    def test_annotated_attributes(self):
        tree = make_parser("python", "").parse(SOURCE)
        self.assertEqual(
            members(tree, SOURCE, 4, True),
            [("id", 5, "id"), ("title", 6, "title")],
        )


if __name__ == "__main__":
    unittest.main()
