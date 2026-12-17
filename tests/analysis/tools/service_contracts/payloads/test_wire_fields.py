"""Fields the serving side and a client of a contract write and read under
one name, linked when tool outputs are combined."""

import unittest

from deepthought.analysis.tools.service_contracts.payloads.wire_fields import (
    bind_wire_fields,
    edge_properties,
    mapped_names,
    renamed,
    sent_types,
)
from deepthought.core.tools.contracts import NodeData, RelationshipData

ROUTE = "r::api/main.go::http-route::1"


def field(file, line, name):
    return NodeData(
        ["Field", "Symbol"],
        {
            "qualified_name": f"r::{file}::{name}",
            "repo_url": "r",
            "file_path": file,
            "start_line": line,
            "name": name,
        },
    )


def carries(file, members, direction="response", side=None, path=(), fold=False):
    return RelationshipData(
        "CARRIES",
        ["Contract"],
        {"qualified_name": ROUTE, "repo_url": "r"},
        ["Struct", "Symbol"],
        {"qualified_name": f"r::{file}::type", "repo_url": "r"},
        {
            "direction": direction,
            **({"side": side} if side else {}),
            "evidence_type": "resolved",
            "rule_id": "service-contracts.wire-field",
            **edge_properties(file, members, path, fold),
        },
    )


def links(edges):
    return sorted(
        (
            e.source_match["qualified_name"].split("::")[-1],
            e.target_match["qualified_name"].split("::")[-1],
            tuple(e.properties["wire"]),
        )
        for e in edges
    )


NODES = [
    field("api/main.go", 3, "Item.ID"),
    field("api/main.go", 4, "Item.UnitPrice"),
    field("api/main.go", 5, "Item.Hidden"),
    field("web/api.ts", 2, "Item.id"),
    field("web/api.ts", 3, "Item.unit_price"),
    field("web/api.ts", 4, "Item.note"),
    field("api/main.go", 9, "Page.Items"),
    field("web/api.ts", 8, "Page.items"),
]
SERVER = [("ID", 3, "id"), ("UnitPrice", 4, "unit_price")]
CLIENT = [("id", 2, "id"), ("unit_price", 3, "unit_price"), ("note", 4, "note")]


class WireFieldTests(unittest.TestCase):
    def test_a_reply_field_reaches_the_client_field_of_its_name(self):
        edges, counts = bind_wire_fields(
            NODES,
            [
                carries("api/main.go", SERVER, fold=True),
                carries("web/api.ts", CLIENT, side="client"),
            ],
            "r",
        )
        self.assertEqual(
            links(edges),
            [
                ("Item.ID", "Item.id", ("id",)),
                ("Item.UnitPrice", "Item.unit_price", ("unit_price",)),
            ],
        )
        self.assertEqual(counts, {"fields_linked": 2, "fields_unplaced": 0})

    def test_a_field_declared_in_another_file_is_found_there(self):
        # The server type's "unit_price" is a field of another class (a
        # serializer taking a model's field), declared in its own file.
        server = [("ID", 3, "id", None), ("UnitPrice", 4, "unit_price", "api/model.go")]
        edges, counts = bind_wire_fields(
            [*NODES, field("api/model.go", 4, "Model.UnitPrice")],
            [
                carries("api/main.go", server),
                carries("web/api.ts", CLIENT, side="client"),
            ],
            "r",
        )
        self.assertEqual(
            links(edges),
            [
                ("Item.ID", "Item.id", ("id",)),
                ("Model.UnitPrice", "Item.unit_price", ("unit_price",)),
            ],
        )
        self.assertEqual(counts, {"fields_linked": 2, "fields_unplaced": 0})

    def test_a_request_body_goes_from_the_client_to_the_server(self):
        edges, _ = bind_wire_fields(
            NODES,
            [
                carries("api/main.go", SERVER, direction="request", fold=True),
                carries("web/api.ts", CLIENT, direction="request", side="client"),
            ],
            "r",
        )
        self.assertEqual(
            links(edges),
            [
                ("Item.id", "Item.ID", ("id",)),
                ("Item.unit_price", "Item.UnitPrice", ("unit_price",)),
            ],
        )

    def test_only_a_reader_that_folds_case_matches_names_in_any_case(self):
        server = [("ID", 3, "ID")]
        client = [("id", 2, "id")]
        folding, _ = bind_wire_fields(
            NODES,
            [
                carries("api/main.go", server, direction="request", fold=True),
                carries("web/api.ts", client, direction="request", side="client"),
            ],
            "r",
        )
        exact, _ = bind_wire_fields(
            NODES,
            [
                carries("api/main.go", server),
                carries("web/api.ts", client, side="client"),
            ],
            "r",
        )
        self.assertEqual(links(folding), [("Item.id", "Item.ID", ("id",))])
        self.assertEqual(exact, [])

    def test_types_pair_only_at_the_same_place_of_the_document(self):
        edges, _ = bind_wire_fields(
            NODES,
            [
                carries("api/main.go", [("Items", 9, "items")]),
                carries("web/api.ts", [("items", 8, "items")], side="client"),
                carries("api/main.go", SERVER, path=("items",)),
                carries("web/api.ts", CLIENT, side="client", path=("items",)),
                carries("web/api.ts", CLIENT, side="client", path=("other",)),
            ],
            "r",
        )
        self.assertEqual(
            links(edges),
            [
                ("Item.ID", "Item.id", ("items", "id")),
                ("Item.UnitPrice", "Item.unit_price", ("items", "unit_price")),
                ("Page.Items", "Page.items", ("items",)),
            ],
        )

    def test_two_sides_of_one_type_and_unknown_fields_link_nothing(self):
        edges, counts = bind_wire_fields(
            NODES,
            [
                carries("web/api.ts", CLIENT),
                carries("web/api.ts", CLIENT, side="client"),
                carries("api/main.go", [("Gone", 7, "gone")]),
                carries("web/api.ts", [("gone", 4, "gone")], side="client"),
            ],
            "r",
        )
        self.assertEqual(edges, [])
        self.assertEqual(counts["fields_unplaced"], 2)


# A generated client: the request's function maps the reply with
# ItemFromJSON (which hands on to ItemFromJSONTyped, which maps the nested
# Tag) and the body with ItemToJSON; rowToItem maps a database row to the
# same type and is named by no request's function.
API = b"""export async function getItem(id) {
  const response = await request({ path: '/items', body: ItemToJSON(item) });
  return new JSONApiResponse(response, (v) => ItemFromJSON(v));
}
"""
MODEL = b"""export function ItemFromJSON(json) { return ItemFromJSONTyped(json); }
export function ItemFromJSONTyped(json) {
  return { workingTime: json['working_time'], tags: json['tags'].map(TagFromJSON) };
}
export function ItemToJSON(value) { return { working_time: value['workingTime'] }; }
export function TagFromJSON(json) { return { label: json['tag_label'] }; }
export function rowToItem(row) { return { workingTime: row['working_minutes'] }; }
"""
ITEM, TAG = ("web/item.ts", 1), ("web/tag.ts", 1)


def mapper(name, returns=(), takes=(), pairs=()):
    lines = MODEL.split(b"\n")
    line = next(
        i
        for i, text in enumerate(lines, 1)
        if text.startswith(b"export function " + name.encode() + b"(")
    )
    start = sum(len(t) + 1 for t in lines[: line - 1])
    end = MODEL.find(b"\nexport", start)
    end = len(MODEL) if end < 0 else end
    return (
        "web/model.ts",
        name,
        line,
        start,
        end,
        frozenset(returns),
        frozenset(takes),
        pairs,
    )


def declarations(file, line, column, name):
    # Every name resolves to its declaration in model.ts.
    lines = MODEL.split(b"\n")
    return [
        ("web/model.ts", i)
        for i, text in enumerate(lines, 1)
        if text.startswith(b"export function " + name.encode() + b"(")
    ]


class MapperTests(unittest.TestCase):
    def test_mappers_a_request_names_give_the_names_on_the_wire(self):
        found = [
            mapper("ItemFromJSON", [ITEM], [], ()),
            mapper("ItemFromJSONTyped", [ITEM], [], (("workingTime", "working_time"),)),
            mapper("ItemToJSON", [], [ITEM], (("working_time", "workingTime"),)),
            mapper("TagFromJSON", [TAG], [], (("label", "tag_label"),)),
            mapper("rowToItem", [ITEM], [], (("workingTime", "working_minutes"),)),
        ]
        names = mapped_names(
            found,
            {("web/api.ts", 0, len(API))},
            {"web/api.ts": API, "web/model.ts": MODEL},
            declarations,
        )
        self.assertEqual(
            names,
            {
                (*ITEM, False): {"workingTime": "working_time"},
                (*ITEM, True): {"workingTime": "working_time"},
                (*TAG, False): {"label": "tag_label"},
            },
        )

    def test_mappers_named_by_no_request_count_for_nothing(self):
        found = [mapper("rowToItem", [ITEM], [], (("workingTime", "working_minutes"),))]
        names = mapped_names(
            found,
            {("web/api.ts", 0, len(API))},
            {"web/api.ts": API, "web/model.ts": MODEL},
            declarations,
        )
        self.assertEqual(names, {})

    def test_a_mapper_from_one_type_to_another_counts_for_neither(self):
        found = [
            mapper("ItemFromJSON", [ITEM], [TAG], (("workingTime", "working_time"),))
        ]
        names = mapped_names(
            found,
            {("web/api.ts", 0, len(API))},
            {"web/api.ts": API, "web/model.ts": MODEL},
            declarations,
        )
        self.assertEqual(names, {})

    def test_two_mappers_naming_a_field_differently_leave_its_own_name(self):
        api = b"function f() { request(); AFromJSON(x); BFromJSON(y); }"
        model = b"function AFromJSON(j) {}\nfunction BFromJSON(j) {}"
        found = [
            (
                "m.ts",
                "AFromJSON",
                1,
                0,
                24,
                frozenset([ITEM]),
                frozenset(),
                (("a", "x"), ("b", "y")),
            ),
            (
                "m.ts",
                "BFromJSON",
                2,
                25,
                49,
                frozenset([ITEM]),
                frozenset(),
                (("a", "z"),),
            ),
        ]
        names = mapped_names(
            found,
            {("api.ts", 0, len(api))},
            {"api.ts": api, "m.ts": model},
            lambda f, line, c, name: [("m.ts", 1 if name == "AFromJSON" else 2)],
        )
        self.assertEqual(names, {(*ITEM, False): {"b": "y"}})
        self.assertEqual(
            renamed(
                [("a", 2, "a"), ("b", 3, "b"), ("c", 4, None)], names[(*ITEM, False)]
            ),
            [("a", 2, "a"), ("b", 3, "y"), ("c", 4, None)],
        )

    def test_a_function_sends_the_type_the_mapper_it_names_takes(self):
        found = [
            mapper("ItemFromJSON", [ITEM], [], ()),
            mapper("ItemToJSON", [], [ITEM], (("working_time", "workingTime"),)),
            mapper("TagFromJSON", [TAG], [], (("label", "tag_label"),)),
        ]
        span = ("web/api.ts", 0, len(API))
        self.assertEqual(
            sent_types(
                found, [span], {"web/api.ts": API, "web/model.ts": MODEL}, declarations
            ),
            {span: [ITEM]},
        )
        # A mapper the function does not name itself is not followed.
        plain = ("web/model.ts", 0, MODEL.find(b"\n"))
        self.assertEqual(
            sent_types(found, [plain], {"web/model.ts": MODEL}, declarations), {}
        )

    def test_a_mapper_handing_the_value_on_is_followed(self):
        # The generated ItemToJSON is typed (json: any): Item and only hands
        # its parameter to ItemToJSONTyped, which writes the document.
        api = b"function create(item) { return { body: ItemToJSON(item) }; }"
        model = (
            b"function ItemToJSON(json) { return ItemToJSONTyped(json); }\n"
            b"function ItemToJSONTyped(value) { return { a_b: value['aB'] }; }"
        )
        first = model.index(b"\n")
        found = [
            ("m.ts", "ItemToJSON", 1, 0, first, frozenset([ITEM]), frozenset(), ()),
            (
                "m.ts",
                "ItemToJSONTyped",
                2,
                first + 1,
                len(model),
                frozenset(),
                frozenset([ITEM]),
                (("a_b", "aB"),),
            ),
        ]
        span = ("api.ts", 0, len(api))
        self.assertEqual(
            sent_types(
                found,
                [span],
                {"api.ts": api, "m.ts": model},
                lambda f, line, c, name: [("m.ts", 1 if name == "ItemToJSON" else 2)],
            ),
            {span: [ITEM]},
        )


if __name__ == "__main__":
    unittest.main()
