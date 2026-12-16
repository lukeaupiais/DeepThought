"""The names TypeScript object fields travel under in JSON."""

import unittest

from deepthought.analysis.adapters.languages.typescript.wire import members
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

SOURCE = b"""export interface Item extends Base {
  id: number;
  "full-name"?: string;
  get(): void;
}
type Page = { items: Item[]; total: number };
export class Row {
  static count = 1;
  price: number = 1;
  #secret = 2;
  constructor(public owner: string, unused: number) {}
  method() {}
}
export type ReadItemResponses = {
  /** Successful Response */
  200: Item;
  '201': Item;
  404: unknown;
};
"""


class TypeScriptWireTests(unittest.TestCase):
    def setUp(self):
        self.tree = make_parser("typescript", "").parse(SOURCE)

    def test_interface_properties(self):
        self.assertEqual(
            members(self.tree, SOURCE, 1, True),
            [("id", 2, "id"), ("full-name", 3, "full-name")],
        )

    def test_object_type_alias(self):
        self.assertEqual(
            members(self.tree, SOURCE, 6, False),
            [("items", 6, "items"), ("total", 6, "total")],
        )

    def test_class_instance_fields_and_parameter_properties(self):
        self.assertEqual(
            members(self.tree, SOURCE, 7, True),
            [("price", 9, "price"), ("owner", 11, "owner")],
        )

    def test_replies_by_status_code_are_their_success_bodies(self):
        self.assertEqual(
            members(self.tree, SOURCE, 14, False),
            [("200", 16, None), ("201", 17, None)],
        )


if __name__ == "__main__":
    unittest.main()
