"""A plan checked against the written code, flow by flow
(``deepthought.query.shape.versus``)."""

import unittest

from deepthought.query.shape.levels import roll_up
from deepthought.query.shape.versus import VERDICTS, element, versus, versus_text


def flow(key, mark, added=(), removed=(), **more):
    return {
        "flow": key,
        "id": key,
        "mark": mark,
        "start": {"at": f"{key}.py:1"},
        "added": list(added),
        "removed": list(removed),
        **more,
    }


SEND = "sends MessageDestination prices keys id, price"
CHECK_PLANNED = "checks Item.Price value:stops"
CHECK_WRITTEN = "checks Item.Price answer:stops http.Error(w); return"


def run(planned, written):
    return versus({"flows": planned}, {"flows": written})


class VersusTests(unittest.TestCase):
    def verdicts(self, found):
        return {e["id"]: e["verdict"] for e in found["flows"]}

    def test_the_same_change_is_done_and_a_check_matches_by_what_it_tests(self):
        found = run(
            [flow("get", "proven", [CHECK_PLANNED]), flow("save", "proven", [SEND])],
            [flow("get", "proven", [CHECK_WRITTEN]), flow("save", "proven", [SEND])],
        )
        self.assertEqual(self.verdicts(found), {"get": "done", "save": "done"})

    def test_a_planned_change_the_code_leaves_is_missing(self):
        found = run([flow("save", "proven", [SEND])], [flow("save", "look here")])
        (entry,) = found["flows"]
        self.assertEqual(entry["verdict"], "missing")
        self.assertEqual(entry["planned_only"], [f"+ {SEND}"])

    def test_different_changes_differ_and_say_how(self):
        found = run(
            [flow("save", "proven", removed=[SEND])],
            [flow("save", "proven", added=["writes DbTable audit"])],
        )
        (entry,) = found["flows"]
        self.assertEqual(entry["verdict"], "differs")
        self.assertEqual(entry["planned_only"], [f"- {SEND}"])
        self.assertEqual(entry["written_only"], ["+ writes DbTable audit"])

    def test_code_changes_the_plan_did_not_reach_or_only_marked(self):
        found = run(
            [flow("list", "look here")],
            [
                flow("list", "proven", [SEND]),
                flow("other", "added", signature=["reads DbTable items"]),
                flow("quiet", "look here"),
            ],
        )
        self.assertEqual(self.verdicts(found), {"list": "left", "other": "unplanned"})
        self.assertEqual(found["same_signature"], 1)

    def test_a_check_that_only_reads_its_answer_another_way_stays(self):
        found = run(
            [],
            [
                flow(
                    "get",
                    "proven",
                    [CHECK_WRITTEN],
                    ["checks Item.Price failure:stops"],
                )
            ],
        )
        self.assertEqual(found["flows"], [])

    def test_verdicts_roll_up_and_read_as_text(self):
        found = run(
            [flow("a", "proven", [SEND]), flow("b", "proven", [SEND])],
            [flow("a", "proven", [SEND])],
        )
        found["levels"] = roll_up(found, {"a.py": "p", "b.py": "p"}, order=VERDICTS)
        (part,) = found["levels"]["parts"]
        self.assertEqual(part["mark"], "missing")
        self.assertEqual(part["counts"], {"missing": 1, "done": 1})
        (contract,) = found["levels"]["contracts"]
        self.assertEqual(contract["mark"], "missing")
        text = versus_text(found)
        self.assertIn("[missing] b (plan: proven, code: not changed)", text)

    def test_element(self):
        self.assertEqual(element(CHECK_WRITTEN), "checks Item.Price")
        self.assertEqual(element(SEND), SEND)


if __name__ == "__main__":
    unittest.main()
