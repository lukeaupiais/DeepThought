"""The names Go struct fields travel under in JSON."""

import unittest

from deepthought.analysis.adapters.languages.go.wire import members, struct_tag
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

SOURCE = b"""package x

type Item struct {
	Base
	*Other `json:"other"`
	ID, Code string `json:"id"`
	Price float64 `db:"p" json:"price,omitempty"`
	Plain int
	secret int
	Skip int `json:"-"`
	Dash int `json:"-,"`
}
"""


class GoWireTests(unittest.TestCase):
    def test_struct_tag_lookup(self):
        tag = 'db:"p" json:"price,omitempty" x:"a\\"b"'
        self.assertEqual(struct_tag(tag, "json"), "price,omitempty")
        self.assertEqual(struct_tag(tag, "x"), 'a"b')
        self.assertIsNone(struct_tag(tag, "yaml"))
        self.assertIsNone(struct_tag("json:price", "json"))

    def test_fields_by_their_json_names(self):
        tree = make_parser("go", "").parse(SOURCE)
        self.assertEqual(
            members(tree, SOURCE, 3, True),
            [
                (None, 4, None),
                ("Other", 5, "other"),
                ("ID", 6, "id"),
                ("Code", 6, "id"),
                ("Price", 7, "price"),
                ("Plain", 8, "Plain"),
                ("Dash", 11, "-"),
            ],
        )

    def test_a_line_naming_no_struct_has_no_fields(self):
        tree = make_parser("go", "").parse(SOURCE)
        self.assertEqual(members(tree, SOURCE, 1, True), [])


if __name__ == "__main__":
    unittest.main()
