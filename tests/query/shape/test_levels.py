"""Flow marks rolled up to parts, areas, contracts, data and the system
(``deepthought.query.shape.levels``)."""

import unittest

from deepthought.query.shape.cards import levels_text
from deepthought.query.shape.levels import element, roll_up, start_file, strongest


def flow(key, mark, at, **more):
    return {"flow": key, "id": key, "mark": mark, "start": {"at": at}, **more}


CHANGES = {
    "flows": [
        flow(
            "GET /items/{id}",
            "proven",
            "catalog/api.py:10",
            changed_code=["load"],
            added=["checks price"],
            removed=[],
        ),
        flow("GET /items", "look here", "catalog/api.py:30", changed_code=["load"]),
        flow(
            "reprice",
            "proven",
            "worker/main.go:5",
            changed_code=["announce"],
            added=["writes DbColumn items.price"],
            removed=["sends MessageDestination prices keys id, price"],
        ),
        flow(
            "showItem",
            "look here",
            "web/item.ts:3",
            reads_changed_data=["items"],
        ),
    ],
    "unchanged": 7,
}
HOMES = {
    "catalog/api.py": "pkg:catalog",
    "worker/main.go": "pkg:worker",
    "web/item.ts": "pkg:web",
}


class LevelTests(unittest.TestCase):
    def test_marks_roll_up_to_the_strongest_with_counts(self):
        levels = roll_up(CHANGES, HOMES, names={"pkg:catalog": "catalog"})
        self.assertEqual(levels["system"]["mark"], "proven")
        self.assertEqual(levels["system"]["parts"], 3)
        self.assertEqual(levels["system"]["unchanged"], 7)
        parts = {p["key"]: p for p in levels["parts"]}
        catalog = parts["pkg:catalog"]
        self.assertEqual(catalog["name"], "catalog")
        self.assertEqual(catalog["mark"], "proven")
        self.assertEqual(catalog["counts"], {"proven": 1, "look here": 1})
        self.assertEqual(parts["pkg:web"]["mark"], "look here")
        # Strongest first.
        self.assertEqual(levels["parts"][-1]["key"], "pkg:web")

    def test_contracts_and_data_a_changed_flow_touches_are_changed(self):
        levels = roll_up(CHANGES, HOMES)
        data = {d["key"]: d for d in levels["data"]}
        self.assertEqual(data["items.price"]["mark"], "proven")
        self.assertEqual(data["items.price"]["changed_by"], ["reprice"])
        self.assertEqual(data["items"]["mark"], "look here")
        contracts = {c["key"]: c for c in levels["contracts"]}
        self.assertEqual(contracts["prices"]["mark"], "proven")
        self.assertEqual(contracts["prices"]["senders_changed"], ["reprice"])

    def test_a_function_lists_the_flows_that_run_it(self):
        levels = roll_up(CHANGES, HOMES)
        functions = {f["key"]: f for f in levels["functions"]}
        self.assertEqual(functions["load"]["flows"], ["GET /items", "GET /items/{id}"])
        self.assertEqual(functions["load"]["mark"], "proven")

    def test_areas_hold_their_parts(self):
        areas = {
            "pkg:catalog": [("team:a", "Team A")],
            "pkg:web": [("team:a", "Team A")],
        }
        (area,) = roll_up(CHANGES, HOMES, areas)["areas"]
        self.assertEqual(area["parts"], ["pkg:catalog", "pkg:web"])
        self.assertEqual(area["mark"], "proven")
        self.assertEqual(area["counts"], {"proven": 1, "look here": 2})

    def test_a_flow_outside_any_part_is_kept(self):
        changes = {"flows": [flow("main", "blind", "tool.py:1")], "unchanged": 0}
        (part,) = roll_up(changes, {})["parts"]
        self.assertIsNone(part["key"])
        self.assertEqual(roll_up(changes, {})["system"]["parts"], 0)

    def test_text_reads_top_down(self):
        text = levels_text(roll_up(CHANGES, HOMES))
        self.assertTrue(text.startswith("System: [proven] 4 flows in 3 parts"))
        self.assertIn("[proven] items.price (1 proven), changed by: reprice", text)
        self.assertIn("load (1 proven, 1 look here), runs in 2 flows", text)

    def test_helpers(self):
        self.assertEqual(start_file({"start": {"at": "a/b.go:12"}}), "a/b.go")
        self.assertEqual(start_file({"start": {"at": "a/b.go"}}), "a/b.go")
        self.assertEqual(
            element("sends Topic prices keys id"), ("sends", "Topic", "prices")
        )
        self.assertIsNone(element("checks load decides"))
        self.assertEqual(strongest(["look here", "blind"]), "blind")
        self.assertIsNone(strongest([]))


if __name__ == "__main__":
    unittest.main()
