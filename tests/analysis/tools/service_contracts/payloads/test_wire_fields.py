"""Fields the serving side and a client of a contract write and read under
one name, linked when tool outputs are combined."""

import unittest

from deepthought.analysis.tools.service_contracts.payloads.wire_fields import (
    bind_wire_fields,
    edge_properties,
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


if __name__ == "__main__":
    unittest.main()
