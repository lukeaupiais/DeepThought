from types import SimpleNamespace
import unittest

from deepthought.analysis.tools.service_contracts.rpc.generated_fields import (
    GENERATED_FIELD_RULE,
    bind_generated_fields,
    generated_members,
)
from deepthought.core.tools.contracts import NodeData, RelationshipData

REPO = "repo"
MESSAGE = "repo::proto::message::shop.Order"


def field(name, json_name):
    return SimpleNamespace(name=name, json_name=json_name)


class GeneratedMembersTest(unittest.TestCase):
    def test_members_named_after_a_field_or_its_json_name(self):
        found = generated_members(
            [
                ("Order.OrderId", 4, "order_id", "a.go"),
                ("Order.createTime", 5, "createTime"),
                ("Order.state", 6, "unrelated"),
            ],
            [field("order_id", "orderId"), field("create_time", "createTime")],
        )
        self.assertEqual(
            found,
            {
                "field_members": ["Order.OrderId", "Order.createTime"],
                "field_lines": [4, 5],
                "field_names": ["order_id", "create_time"],
            },
        )

    def test_a_field_two_members_name_is_left_out(self):
        found = generated_members(
            [("Order.a", 4, "id"), ("Order.b", 5, "id")],
            [field("id", "id")],
        )
        self.assertEqual(found, {})


class BindGeneratedFieldsTest(unittest.TestCase):
    def symbol(self, name, line, file="order.pb.go"):
        return NodeData(
            ["Symbol", "Field"],
            {
                "qualified_name": f"{REPO}::{file}::{name}::{line}",
                "repo_url": REPO,
                "name": name,
                "file_path": file,
                "start_line": line,
            },
        )

    def type_edge(self, **members):
        return RelationshipData(
            "GENERATED_FROM",
            ["Symbol"],
            {"qualified_name": "repo::order.pb.go::Order", "repo_url": REPO},
            ["ProtoMessage"],
            {"qualified_name": MESSAGE, "repo_url": REPO},
            {
                "evidence_type": "resolved",
                "rule_id": GENERATED_FIELD_RULE.rule_id,
                "file_path": "order.pb.go",
                **members,
            },
        )

    def test_each_member_is_generated_from_its_field(self):
        edges, counts = bind_generated_fields(
            [self.symbol("Order.OrderId", 4), self.symbol("Order.Note", 5)],
            [
                self.type_edge(
                    field_members=["Order.OrderId", "Order.Note"],
                    field_lines=[4, 5],
                    field_names=["order_id", "note"],
                )
            ],
            REPO,
        )
        self.assertEqual(
            [
                (e.source_match["qualified_name"], e.target_match["qualified_name"])
                for e in edges
            ],
            [
                (
                    f"{REPO}::order.pb.go::Order.OrderId::4",
                    f"{MESSAGE}::field::order_id",
                ),
                (f"{REPO}::order.pb.go::Order.Note::5", f"{MESSAGE}::field::note"),
            ],
        )
        self.assertEqual(edges[0].properties["rule_id"], GENERATED_FIELD_RULE.rule_id)
        self.assertEqual(counts, {"generated_fields_linked": 2, "unplaced": 0})

    def test_a_member_no_node_declares_is_counted_unplaced(self):
        edges, counts = bind_generated_fields(
            [self.symbol("Other.OrderId", 4)],
            [
                self.type_edge(
                    field_members=["Order.OrderId"],
                    field_lines=[4],
                    field_names=["order_id"],
                )
            ],
            REPO,
        )
        self.assertEqual(edges, [])
        self.assertEqual(counts, {"generated_fields_linked": 0, "unplaced": 1})

    def test_type_edges_without_members_are_skipped(self):
        edges, counts = bind_generated_fields(
            [self.symbol("Order.OrderId", 4)], [self.type_edge()], REPO
        )
        self.assertEqual((edges, counts["unplaced"]), ([], 0))
