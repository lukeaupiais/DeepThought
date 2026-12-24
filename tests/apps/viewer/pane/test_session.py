"""The live pane's record of what the agent asked, step by step."""

import unittest

from deepthought.apps.viewer.pane.session import (
    Session,
    named_in,
    subjects,
    title,
)


class SessionTests(unittest.TestCase):
    def test_a_step_names_what_it_was_about_and_what_it_reached(self):
        session = Session(clock=lambda: 5)
        step = session.start(
            "editPlan",
            {"intent": "Ship apart", "about": ["orders"], "repository_id": "r"},
        )
        self.assertEqual(session.read()["steps"][0]["state"], "running")
        session.close(
            step,
            *named_in(
                "PLAN plan-0a1b2c3d4e\n Store.Load a/store.go:12\n a/store.go:12"
            ),
        )
        read = session.read()
        self.assertEqual((read["repo"], read["plan"]), ("r", "plan-0a1b2c3d4e"))
        self.assertEqual(read["steps"][0]["places"], [("a/store.go", 12)])
        self.assertEqual(read["steps"][0]["subjects"], ["orders"])
        self.assertEqual(read["steps"][0]["state"], "done")
        self.assertEqual(read["version"], 2)

    def test_places_are_read_from_structured_replies(self):
        session = Session()
        step = session.start("findUses", {"symbol": "Load"})
        session.close(step, *named_in(([], {"uses": [{"file": "b.py", "line": 3}]})))
        self.assertEqual(session.read()["steps"][0]["places"], [("b.py", 3)])

    def test_a_failed_call_is_kept_as_failed(self):
        session = Session()
        session.close(session.start("editPlan", {}), failed=True)
        self.assertEqual(session.read()["steps"][0]["state"], "failed")

    def test_listeners_hear_every_change(self):
        heard, session = [], Session()
        session.listen(lambda: heard.append(session.version))
        session.close(session.start("checkPlan", {"plan": "plan-aaaaaa"}))
        self.assertEqual(heard, [1, 2])

    def test_another_repository_drops_the_snapshot(self):
        session = Session()
        session.start("x", {"repository_id": "a", "snapshot_id": "s1"})
        session.start("x", {"repository_id": "b"})
        self.assertEqual((session.repo, session.snapshot), ("b", None))

    def test_subjects_come_from_nested_steps_and_decisions(self):
        call = {
            "steps": [{"op": "modify", "target": "r::a.go::Store.Load::" + "0" * 64}],
            "decide": [{"places": ["B", "B"], "reason": "stays"}],
        }
        self.assertEqual(len(subjects(call)), 2)
        self.assertEqual(title("editPlan", call), "Plans Store.Load +1")

    def test_titles_say_what_the_step_does(self):
        said = {
            title("editPlan", {"intent": "x", "about": ["a"]}): "Opens the plan",
            title(
                "editPlan", {"plan": "p", "decide": [{"places": ["B"]}]}
            ): "Decides B",
            title("getBlastRadius", {"subject": "orders"}): "What does orders reach?",
            title("checkPlan", {"report": True}): "Writes up the plan",
            title("queryGraph", {}): "Looks something up",
        }
        for got, wanted in said.items():
            self.assertEqual(got, wanted)
