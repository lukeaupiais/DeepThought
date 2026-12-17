"""The names TypeScript object fields travel under in JSON."""

import unittest

from deepthought.analysis.adapters.languages.typescript.wire import mappers, members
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
export type Shown = Base & { label: string } & ({ kind: "a"; at: number } | { kind: "b" });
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

    def test_intersection_literals(self):
        # "kind" is written in two literals: left out, as the index leaves
        # it; the named part (Base) is not read here.
        self.assertEqual(
            members(self.tree, SOURCE, 20, True),
            [("label", 20, "label"), ("at", 20, "at")],
        )

    def test_replies_by_status_code_are_their_success_bodies(self):
        self.assertEqual(
            members(self.tree, SOURCE, 14, False),
            [("200", 16, None), ("201", 17, None)],
        )


MAPPERS = b"""import { Item } from "./item";
export function ItemFromJSON(json: any, strict: boolean): Item {
  if (json == null) {
    return json;
  }
  const nested = () => ({ ignored: json['other'] });
  return {
    'id': json['id'],
    'workingTime': json['working_time'] == null ? undefined : json['working_time'],
    'owner': OwnerFromJSON(json.created_by),
    'both': json['a'] + json['b'],
    'fixed': 1,
    ...json,
  };
}
export const ItemToJSON = (value?: Omit<Item, 'id'> | null): any => ({
  'working_time': value['workingTime'],
});
export function untyped(row) { return { name: row.full_name }; }
export function none(json: any): Item { return json; }
export function plain(json: any): Item { return ItemFromJSON(json, false); }
export function fromDto(dto: ItemDto, extra: any): Item {
  return { workingTime: dto.working_time, count: dto.items.length, name: extra.x.trim(), all: dto.slice() };
}
"""


class MapperTests(unittest.TestCase):
    def setUp(self):
        self.tree = make_parser("typescript", "").parse(MAPPERS)

    def resolve(self, node):
        # As the index resolves type names: Item is declared in item.ts.
        if node.text == b"Item":
            return [("src/item.ts", None, None, 1, None)]
        if node.text == b"ItemDto":
            return [("src/dto.ts", None, None, 1, None)]
        return []

    def test_object_literals_read_from_a_parameter(self):
        found = {m[0]: m for m in mappers(self.tree, MAPPERS, self.resolve)}
        self.assertEqual(
            sorted(found),
            ["ItemFromJSON", "ItemToJSON", "fromDto", "plain", "untyped"],
        )
        name, line, _, _, returns, takes, pairs = found["ItemFromJSON"]
        self.assertEqual((line, returns, takes), (2, {("src/item.ts", 1)}, set()))
        # One key read per property; the nested function's literal, a
        # property read from two keys, a constant and a spread are not.
        self.assertEqual(
            pairs,
            (("id", "id"), ("workingTime", "working_time"), ("owner", "created_by")),
        )
        _, line, _, _, returns, takes, pairs = found["ItemToJSON"]
        self.assertEqual((line, returns, takes), (16, set(), {("src/item.ts", 1)}))
        self.assertEqual(pairs, (("working_time", "workingTime"),))
        self.assertEqual(found["untyped"][4:6], (set(), set()))
        # Handing the document on to another function: followed, no names.
        self.assertEqual(found["plain"][4:], ({("src/item.ts", 1)}, set(), ()))
        # The document is the parameter most properties are read from; a
        # method called on it reads no key.
        _, _, _, _, returns, takes, pairs = found["fromDto"]
        self.assertEqual((returns, takes), ({("src/item.ts", 1)}, {("src/dto.ts", 1)}))
        self.assertEqual(pairs, (("workingTime", "working_time"), ("count", "items")))


if __name__ == "__main__":
    unittest.main()
