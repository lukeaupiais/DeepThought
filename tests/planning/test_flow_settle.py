"""Places the plan's flows settle (``planning.loop._flow_settled``) and the
marks by declaration they are read from (``query.shape.compare``)."""

import unittest
from unittest import mock

from deepthought.planning import loop
from deepthought.query.shape.compare import marks_by_node


def _card(ident, nodes, complete=True, contract=None, reads=(), writes=(), sends=()):
    return {
        "id": ident,
        "nodes": nodes,
        "complete": complete,
        "start": {"contract": contract},
        "reads": [{"what": w} for w in reads],
        "checks": [],
        "writes": [{"what": w} for w in writes],
        "sends": [{"what": w} for w in sends],
    }


def _row(kind, node, auto=None):
    return {"kind": kind, "node": node, "auto": auto, "steps": {"e1"}}


class MarksByNodeTests(unittest.TestCase):
    def test_each_flow_marks_what_it_runs(self):
        plan = {
            "flows": [
                _card("a", ["n1", "n2"]),
                _card("b", ["n2", "n3"]),
                _card("c", ["n4"], complete=False),
            ]
        }
        found = {"flows": [{"id": "b", "mark": "look here"}]}
        self.assertEqual(
            marks_by_node(plan, found),
            {
                "n1": [None],
                "n2": [None, "look here"],
                "n3": ["look here"],
                "n4": ["cut"],
            },
        )

    def test_flows_sharing_data_or_a_contract_with_a_marked_one(self):
        plan = {
            "flows": [
                # Changed: serves GET /items and writes orders.
                _card("h", ["h"], contract="GET /items", writes=["orders"]),
                # Requests GET /items: its answer changes.
                _card("client", ["c"], sends=["GET /items"]),
                # Reads orders, then sends to a queue a third flow serves.
                _card("report", ["r"], reads=["orders"], sends=["topic"]),
                _card("consumer", ["k"], contract="topic"),
                _card("alone", ["a"], reads=["users"]),
            ]
        }
        found = {"flows": [{"id": "h", "mark": "look here"}]}
        marks = {n: m[0] for n, m in marks_by_node(plan, found).items()}
        self.assertEqual(
            marks,
            {
                "h": "look here",
                "c": "reached",
                "r": "reached",
                "k": "reached",
                "a": None,
            },
        )


class FlowSettledTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(loop, "_overlay", return_value=[])
        patch.start()
        self.addCleanup(patch.stop)
        self.plan = {"snapshot_id": "s"}
        self.key = loop._overlay_key(self.plan)

    def settled(self, rows, whole=True, key=None):
        self.plan["flows"] = {
            "key": key or self.key,
            "whole": whole,
            "marks": {"n1": [None, None], "n2": [None, "look here"], "n3": ["cut"]},
        }
        return loop._flow_settled(self.plan, rows)

    def test_only_places_every_flow_keeps(self):
        rows = {
            "a": _row("stated", "n1"),
            "b": _row("retest", "n1"),
            "c": _row("stated", "n2"),
            "d": _row("stated", "n3"),
            # In no flow: nothing to say.
            "e": _row("stated", "n9"),
            # Forced, a step, or covered: not the flows' to settle.
            "f": _row("forced", "n1"),
            "g": _row("stated", "n1", auto="covered"),
        }
        self.assertEqual(self.settled(rows), {"a": 2, "b": 2})

    def test_code_doing_the_same_thing_stays(self):
        same = _row("stated", "n1")
        same["statements"] = {"users", "seam"}
        used = _row("stated", "n1")
        used["statements"] = {"users", "range"}
        rows = {"same": same, "used": used}
        self.assertEqual(self.settled(rows), {"used": 2})

    def test_nothing_when_unsure(self):
        rows = {"a": _row("stated", "n1")}
        self.assertEqual(self.settled(rows, whole=False), {})
        # Marks read for other proposed code.
        self.assertEqual(self.settled(rows, key="stale"), {})


if __name__ == "__main__":
    unittest.main()
