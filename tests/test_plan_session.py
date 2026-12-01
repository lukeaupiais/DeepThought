"""Building a plan one edit at a time, with an answer to each edit."""

import os
import time
import unittest

import test_plan_check
from test_plan_check import READY, SOURCES


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class PlanSessionTests(unittest.IsolatedAsyncioTestCase):
    # The graph set-up of the plan check tests, not their tests.
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove
    write = test_plan_check.PlanCheckTests.write

    async def open(self, files=SOURCES):
        repo, snapshot, names = await self.write(files)
        session = await self.service.open_plan(
            repo, snapshot_id=snapshot, title="Add a parameter to helper"
        )
        return repo, snapshot, names, session["session_id"]

    async def test_each_edit_answers_with_what_it_changes(self):
        repo, snapshot, names, plan = await self.open()

        started = time.perf_counter()
        answer = await self.service.add_plan_edit(
            plan, {"id": "sig", "op": "change_signature", "target": names["helper"]}
        )
        self.assertLess(time.perf_counter() - started, 5)
        self.assertEqual(answer["added"]["forces"], 3)
        self.assertEqual(answer["added"]["layer"], "edits")
        self.assertEqual(answer["coverage"]["text"], "0 of 3 forced place(s) covered")
        self.assertTrue(answer["coverage"]["graph_complete_here"])
        self.assertEqual(
            [i["name"] for i in answer["new_gaps"]["items"]],
            ["use", "Base.run", "test_helper"],
        )
        self.assertEqual(answer["first_unplanned_break"]["name"], "use")
        self.assertTrue(answer["next"].startswith("Add an edit for use (app.py:4)"))

        # Changing the class covers its method, and re-tests its users.
        answer = await self.service.add_plan_edit(
            plan, {"id": "base", "op": "change_behaviour", "target": names["Base"]}
        )
        self.assertEqual(answer["added"]["layer"], "edits")
        self.assertEqual(
            [i["name"] for i in answer["now_covered"]["items"]], ["Base.run"]
        )
        self.assertEqual(answer["coverage"]["covered"], 1)
        self.assertEqual(answer["new_gaps"]["count"], 0)
        self.assertIn("direct_dependents", answer["retest"])

        answer = await self.service.add_plan_edit(
            plan, {"op": "change_behaviour", "target": "app.py:3"}
        )
        self.assertEqual(answer["added"]["id"], "e1")
        answer = await self.service.add_plan_edit(
            plan, {"op": "change_behaviour", "target": "tests/test_base.py"}
        )
        self.assertEqual(answer["added"]["layer"], "components")
        self.assertEqual(answer["coverage"]["text"], "3 of 3 forced place(s) covered")
        self.assertIsNone(answer["first_unplanned_break"])
        self.assertTrue(answer["next"].startswith("No known gaps"))

        # Dropping an edit reopens what only it covered.
        answer = await self.service.drop_plan_edit(plan, "base")
        self.assertEqual([i["name"] for i in answer["reopened"]["items"]], ["Base.run"])
        self.assertEqual(answer["gap"]["places"], 1)
        self.assertIn("Base.run", answer["next"])

        # The session's plan is a plan checkPlan takes, with the same answer.
        status = self.service.plan_status(plan)
        self.assertEqual(status["coverage"]["not_covered"], 1)
        report = await self.service.check_plan(
            status["plan"], repo, snapshot_id=snapshot
        )
        self.assertEqual(report["scope_gap"]["places"], 1)
        self.assertEqual(report["first_unplanned_break"]["name"], "Base.run")

    async def test_unlinked_calls_keep_coverage_from_reading_complete(self):
        _, _, names, plan = await self.open(
            {**SOURCES, "dyn.py": "def dyn(obj):\n    return obj.helper()\n"}
        )
        answer = await self.service.add_plan_edit(
            plan, {"op": "rename", "target": names["helper"]}
        )
        self.assertFalse(answer["coverage"]["graph_complete_here"])
        self.assertEqual(answer["coverage"]["blind_edits"], ["e1"])
        self.assertGreater(answer["unknowns"]["unlinked_calls_by_name"]["helper"], 0)
        for target in (names["Base"], "app.py", "tests/test_base.py"):
            answer = await self.service.add_plan_edit(
                plan, {"op": "change_behaviour", "target": target}
            )
        self.assertEqual(answer["gap"]["places"], 0)
        status = self.service.plan_status(plan)
        self.assertIn("calls named helper", status["next"])
        self.assertFalse(status["coverage"]["graph_complete_here"])

    async def test_bad_targets_and_sessions(self):
        _, _, names, plan = await self.open()
        answer = await self.service.add_plan_edit(
            plan, {"op": "remove", "target": "nothing.here"}
        )
        self.assertEqual(answer["status"], "unknown_target")
        self.assertIn("nothing named nothing.here", answer["reason"])
        self.assertEqual(self.service.plan_status(plan)["edits"], [])
        with self.assertRaisesRegex(ValueError, "no open plan session"):
            await self.service.add_plan_edit("plan-x", {"op": "add", "target": "x"})
        with self.assertRaisesRegex(ValueError, "op must be one of"):
            await self.service.add_plan_edit(plan, {"op": "delete", "target": "x"})
        await self.service.add_plan_edit(
            plan, {"id": "a", "op": "remove", "target": names["use"]}
        )
        with self.assertRaisesRegex(ValueError, "already has an edit a"):
            await self.service.add_plan_edit(
                plan, {"id": "a", "op": "remove", "target": names["top"]}
            )
        with self.assertRaisesRegex(ValueError, "no edit 'b'"):
            await self.service.drop_plan_edit(plan, "b")


if __name__ == "__main__":
    unittest.main()
