import unittest

from deepthought.query.shape.compare import compare
from deepthought.query.shape.flows import KINDS


def card(key, nodes, **kinds):
    out = {"flow": key, "id": key, "start": {"how": "handles"}, "nodes": nodes}
    for kind in KINDS:
        out[kind] = kinds.get(kind, [])
    return out


def effect(kind, what, **more):
    return {"kind": kind, "what": what, "at": "x.py:1", **more}


class CompareTests(unittest.TestCase):
    def test_a_changed_signature_is_proven_and_lists_what_changed(self):
        sends = effect("MessageDestination", "prices")
        base = {"flows": [card("reprice", ["a"], sends=[sends])]}
        plan = {"flows": [card("reprice", ["a2"])]}
        found = compare(base, plan, {"a": ("k", "announce")}, {"a2": ("k", "announce")})
        (entry,) = found["flows"]
        self.assertEqual(entry["mark"], "proven")
        self.assertEqual(entry["removed"], ["sends MessageDestination prices"])
        self.assertEqual(entry["added"], [])
        # The copy and the original are one declaration.
        self.assertEqual(entry["changed_code"], ["announce"])

    def test_changed_code_under_the_same_signature_is_look_here_or_blind(self):
        reads = [effect("DbTable", "items")]
        base = {
            "flows": [
                card("get", ["g"], reads=reads),
                card("list", ["l"], reads=reads, blind=[effect("call", "x")]),
                card("other", ["o"]),
            ]
        }
        plan = {
            "flows": [
                card("get", ["g2"], reads=reads),
                card("list", ["l2"], reads=reads, blind=[effect("call", "x")]),
                card("other", ["o"]),
            ]
        }
        found = compare(
            base,
            plan,
            {"g": ("g", "get"), "l": ("l", "list")},
            {"g2": ("g", "get"), "l2": ("l", "list")},
        )
        marks = {e["flow"]: e["mark"] for e in found["flows"]}
        self.assertEqual(marks, {"get": "look here", "list": "blind"})
        self.assertEqual(found["unchanged"], 1)

    def test_a_flow_reading_data_a_changed_flow_writes_is_look_here(self):
        writes = effect("DbTable", "items")
        base = {
            "flows": [
                card("save", ["s"], writes=[writes]),
                card("show", ["v"], reads=[effect("DbTable", "items")]),
            ]
        }
        plan = {
            "flows": [
                card("save", ["s2"]),
                card("show", ["v"], reads=[effect("DbTable", "items")]),
            ]
        }
        found = compare(base, plan, {"s": ("s", "save")}, {"s2": ("s", "save")})
        show = next(e for e in found["flows"] if e["flow"] == "show")
        self.assertEqual(show["mark"], "look here")
        self.assertEqual(show["reads_changed_data"], ["items"])

    def test_flows_in_one_checkout_only_are_added_or_removed(self):
        base = {"flows": [card("old", ["o"])]}
        plan = {"flows": [card("new", ["n"], answers=[effect("type", "Item")])]}
        found = compare(base, plan, {}, {"n": ("n", "new")})
        marks = {e["flow"]: e["mark"] for e in found["flows"]}
        self.assertEqual(marks, {"new": "added", "old": "removed"})
        self.assertEqual(found["counts"]["added"], 1)

    def test_a_consumer_whose_sender_changes_is_look_here(self):
        sends = effect("MessageDestination", "kafka prices")
        listen = card("kafka prices", ["l"])
        listen["start"]["contract"] = "kafka prices"
        base = {"flows": [card("reprice", ["r"], sends=[sends]), listen]}
        plan = {"flows": [card("reprice", ["r2"]), listen]}
        found = compare(base, plan, {"r": ("r", "announce")}, {"r2": ("r", "announce")})
        consumer = next(e for e in found["flows"] if e["flow"] == "kafka prices")
        self.assertEqual(consumer["mark"], "look here")
        self.assertEqual(consumer["trigger_changed"], "kafka prices")


if __name__ == "__main__":
    unittest.main()
