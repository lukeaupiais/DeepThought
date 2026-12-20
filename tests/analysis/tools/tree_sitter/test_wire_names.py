"""Fields record the name they travel under in a document."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.scip.uses import Field
from deepthought.analysis.tools.tree_sitter import tool
from deepthought.core.models import Definition


def _type(id_, file, symbol, line):
    return Definition(id_, file, symbol, "class", line, 0, line + 3, 0)


def _field(owner, file, name, line):
    return Field(f"{owner}.{name}", file, owner, name, line, 4, "", ())


GO = """package a

type Bookmark struct {
\tID      int    `json:"id"`
\tTitle   string
\tSecret  string `json:"-"`
}
"""

PYTHON = """from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class Base(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)


class Item(Base):
    created_at: int
    item_id: int = Field(alias="id")
"""


class WireNamesTests(unittest.TestCase):
    def names(self, files, types, fields, bases):
        with tempfile.TemporaryDirectory() as d:
            for name, text in files.items():
                (Path(d) / name).write_text(text)
            languages = {
                name: "go" if name.endswith(".go") else "python" for name in files
            }
            return tool._wire_names(
                d, fields, {t.id: t for t in types}, languages, bases
            )

    def test_go_fields_take_their_json_key(self):
        found = self.names(
            {"a.go": GO},
            [_type("B", "a.go", "Bookmark", 3)],
            [
                _field("B", "a.go", "ID", 4),
                _field("B", "a.go", "Title", 5),
                _field("B", "a.go", "Secret", 6),
            ],
            {},
        )
        self.assertEqual(found, {"B.ID": "id", "B.Title": "Title"})

    def test_python_fields_take_an_inherited_alias_generator(self):
        found = self.names(
            {"m.py": PYTHON},
            [_type("Base", "m.py", "Base", 5), _type("Item", "m.py", "Item", 9)],
            [
                _field("Item", "m.py", "created_at", 10),
                _field("Item", "m.py", "item_id", 11),
            ],
            {"Item": ["Base"]},
        )
        self.assertEqual(found, {"Item.created_at": "createdAt", "Item.item_id": "id"})

    def test_python_fields_renamed_by_an_unknown_function_get_no_name(self):
        base = "from pydantic import BaseModel\n\n\ndef shout(name):\n    return name.upper()\n\n\nclass Base(BaseModel):\n    class Config:\n        alias_generator = shout\n"
        item = "from m import Base\n\n\nclass Item(Base):\n    created_at: int\n"
        found = self.names(
            {"m.py": base, "n.py": item},
            [_type("Base", "m.py", "Base", 8), _type("Item", "n.py", "Item", 4)],
            [_field("Item", "n.py", "created_at", 5)],
            {"Item": ["Base"]},
        )
        self.assertEqual(found, {})


if __name__ == "__main__":
    unittest.main()
