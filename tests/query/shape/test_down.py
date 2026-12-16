"""A change stated above functions rolled down to the flows and functions
it implies (``deepthought.query.shape.down``)."""

import asyncio
import unittest

from deepthought.query.shape import down
from deepthought.query.shape.down import Unsupported, roll_down, roll_down_text


def card(key, start_node, nodes, at, contract=None, sends=()):
    return {
        "id": key,
        "flow": key,
        "start": {"at": at, "contract": contract},
        "start_node": start_node,
        "nodes": nodes,
        "sends": [{"what": s} for s in sends],
    }


CARDS = [
    card("GET /items", "h", ["h", "load"], "catalog/api.go:9", contract="GET /items"),
    card("show", "s", ["s"], "web/page.ts:3", sends=["GET /items"]),
    card("reprice", "r", ["r", "save"], "worker/job.py:4"),
]
DECLS = {
    n: {"id": n, "key": f"k:{n}", "name": n, "file": f"{n}.src", "line": 1}
    for n in ("h", "load", "s", "r", "save", "Item")
}


def reader(subject_rows, **answers):
    async def read(query, **params):
        if query == down._SUBJECT:
            return subject_rows
        if query == down._DECLARATIONS:
            return [DECLS[i] for i in params["ids"] if i in DECLS]
        for name, rows in answers.items():
            value = getattr(down, name)
            if query == value or (isinstance(value, tuple) and query in value):
                return rows
        return []

    return read


def subject(label, name, key=None):
    return [{"id": "x", "key": key or name, "name": name, "label": label}]


def run(read, *args, **kwargs):
    return asyncio.run(roll_down(read, *args, cards=CARDS, **kwargs))


class RollDownTests(unittest.TestCase):
    def test_a_contract_lands_on_its_handlers_and_lists_its_clients(self):
        found = run(reader(subject("Contract", "GET /items")), "GET /items", "range")
        roles = {f["id"]: f["role"] for f in found["flows"]}
        self.assertEqual(roles, {"GET /items": "serves it", "show": "sends to it"})
        self.assertEqual([f["key"] for f in found["functions"]], ["k:h"])
        (step,) = found["steps"]
        self.assertEqual(step["target"], "k:h")
        self.assertEqual(step["exactly"], [{"kind": "range"}])

    def test_effects_land_on_the_code_that_writes_or_sends(self):
        read = reader(
            subject("Contract", "GET /items"), _EFFECT_HOLDERS=[{"id": "load"}]
        )
        found = run(read, "GET /items", "effects")
        self.assertEqual([f["key"] for f in found["functions"]], ["k:load"])

    def test_data_lands_on_its_writers_named_by_data(self):
        read = reader(
            subject("DbColumn", "items.price", key="db::items::price"),
            _WRITERS=[{"id": "save"}],
            _READERS=[{"id": "load"}],
        )
        found = run(read, "items.price", "effects")
        roles = {f["id"]: f["role"] for f in found["flows"]}
        self.assertEqual(roles, {"reprice": "writes it", "GET /items": "reads it"})
        (step,) = found["steps"]
        self.assertEqual(step["target"], "k:save")
        self.assertEqual(step["exactly"], [{"kind": "effects", "data": "items.price"}])

    def test_data_refuses_kinds_about_answers(self):
        read = reader(subject("DbTable", "items"))
        for kind in ("range", "input", "shape"):
            with self.assertRaises(Unsupported):
                run(read, "items", kind)

    def test_a_part_holds_the_flows_starting_in_its_files(self):
        read = reader(
            subject("Component", "catalog"),
            _PART_FILES=[{"file": "catalog/api.go"}],
        )
        found = run(read, "catalog", "input", part="limit")
        self.assertEqual([f["id"] for f in found["flows"]], ["GET /items"])
        self.assertEqual(
            found["steps"][0]["exactly"], [{"kind": "input", "part": "limit"}]
        )

    def test_shape_lands_on_the_carried_types_and_asks_for_the_header(self):
        read = reader(
            subject("Contract", "GET /items"),
            _CONTRACT_IDS=[{"id": "c", "name": "GET /items"}],
            _CARRIED=[
                {"id": "Item", "direction": "response", "contract": "GET /items"}
            ],
        )
        found = run(read, "GET /items", "shape")
        self.assertEqual([f["key"] for f in found["functions"]], ["k:Item"])
        self.assertIn("header", found["needs"])
        self.assertIn("Still needed", roll_down_text(found))

    def test_a_flow_by_its_id(self):
        found = run(reader([]), "reprice", "order")
        self.assertEqual([f["key"] for f in found["functions"]], ["k:r"])
        with self.assertRaises(ValueError):
            run(reader([]), "nothing", "order")

    def test_an_ambiguous_name_is_refused(self):
        rows = subject("Contract", "items", key="a::items") + subject(
            "DbTable", "items", key="b::items"
        )
        with self.assertRaises(ValueError) as caught:
            run(reader(rows), "items", "effects")
        self.assertIn("a::items", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
