"""Places past a changed check are asked once per step changing it."""

import unittest
from types import SimpleNamespace

from deepthought.planning import loop


def _row(name, group, step, serves):
    return {
        "place": SimpleNamespace(name=name),
        "group": group,
        "weakened_by": {step},
        "unchecked": (
            f"step {step} changes Svc.get, a check on what it is given: "
            f"takes input from {serves} and answers after Svc.get(id)"
        ),
    }


class UncheckedQuestionsTest(unittest.TestCase):
    def test_places_past_one_changed_check_are_one_question(self):
        unchecked = {
            "a.ts:3": _row("A.show", "s1", "e2", "GET /a"),
            "b.ts:9": _row("B.show", "s1", "e2", "GET /b"),
            "c.ts:4": _row("C.show", "s2", "e5", "POST /c"),
        }
        asked = loop._unchecked_questions(unchecked)
        self.assertEqual(
            [anchors for _, anchors in asked], [["a.ts:3", "b.ts:9"], ["c.ts:4"]]
        )
        grouped, single = asked[0][0], asked[1][0]
        self.assertTrue(
            grouped.startswith(
                "s1: step e2 changes Svc.get, a check on what it is given: 2 place(s)"
            )
        )
        self.assertIn("one answer for all by this id", grouped)
        self.assertTrue(grouped.endswith("to decide: a.ts:3 A.show, b.ts:9 B.show"))
        # A place asked alone keeps its own line.
        self.assertEqual(single, "c.ts:4 C.show: " + unchecked["c.ts:4"]["unchecked"])
        # Cut to length, the id and the places it asks about stay whole.
        cut = loop._ask_line(grouped)
        self.assertTrue(cut.startswith("s1: step e2"))
        self.assertTrue(cut.endswith("b.ts:9 B.show"))


if __name__ == "__main__":
    unittest.main()
