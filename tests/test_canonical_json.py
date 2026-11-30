"""The streamed canonical JSON digest equals hashing json.dumps output."""

from hashlib import sha256
import json
import unittest

from deepthought.canonical_json import json_sha256


def expected(value, **options):
    return sha256(json.dumps(value, sort_keys=True, **options).encode()).hexdigest()


class StreamedDigestTests(unittest.TestCase):
    VALUES = (
        None,
        0,
        -1.5,
        "é\u2028" + '"quoted"',
        [],
        {},
        (1, 2),
        {"b": [1, {"z": None, "a": [[], {}]}], "a": "x", "é": {"k": (True, False)}},
        {
            "nodes": [
                {"labels": ["A", "GraphNode"], "properties": {"q": f"n{i}", "v": i}}
                for i in range(2000)
            ],
            "relationships": [{"edge_id": "e", "properties": {"deep": {"x": [1]}}}],
            "metadata": {"custom_metrics": {"nested": {"deeper": {"deepest": 1}}}},
        },
        {1: "int key", 2: "b"},
    )

    def test_same_digest_as_json_dumps(self):
        for value in self.VALUES:
            for options in (
                {},
                {"ensure_ascii": False, "allow_nan": False},
            ):
                with self.subTest(value=str(value)[:60], options=options):
                    self.assertEqual(
                        json_sha256(value, **options), expected(value, **options)
                    )

    def test_refuses_what_json_dumps_refuses(self):
        for value in (
            {"a": [float("nan")]},
            {"a": {"b": {"c": {"d": float("inf")}}}},
            {"a": {1, 2}},
            {"a": {"b": object()}},
            {1: "int key", "b": 2},
        ):
            with self.subTest(value=str(value)[:40]):
                with self.assertRaises((ValueError, TypeError)):
                    json.dumps(value, sort_keys=True, allow_nan=False)
                with self.assertRaises((ValueError, TypeError)):
                    json_sha256(value, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
