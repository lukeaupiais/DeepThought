import json
import math
import unittest

from deepthought.analysis_tools.contracts import NodeData, RelationshipData, _json


class _Text(str):
    pass


def _dumps_accepts(value):
    try:
        json.dumps(value, allow_nan=False)
    except (ValueError, TypeError):
        return False
    return True


class RecordJsonCheckTests(unittest.TestCase):
    def test_check_accepts_exactly_what_json_dumps_accepts(self):
        circular = []
        circular.append(circular)
        deep = []
        for _ in range(60):
            deep = [deep]
        values = [
            {"a": 1, "b": [1.5, "x", None, True, {"c": []}]},
            {"a": math.nan},
            [math.inf],
            -math.inf,
            {1: "int key"},
            {(1, 2): "tuple key"},
            (1, 2),
            {"a": (1, "x")},
            {"a": {1, 2}},
            {"a": b"bytes"},
            {"a": object()},
            _Text("subclass"),
            {"a": _Text("subclass")},
            circular,
            deep,
        ]
        for value in values:
            with self.subTest(value=repr(value)[:40]):
                try:
                    _json(value)
                    accepted = True
                except ValueError:
                    accepted = False
                self.assertEqual(accepted, _dumps_accepts(value))

    def test_records_still_refuse_values_json_cannot_hold(self):
        with self.assertRaises(ValueError):
            NodeData(["File"], {"qualified_name": "a", "size": math.nan})
        with self.assertRaises(ValueError):
            RelationshipData(
                "CALLS",
                ["F"],
                {"qualified_name": "a", "x": {1, 2}},
                ["F"],
                {"qualified_name": "b"},
            )


if __name__ == "__main__":
    unittest.main()
