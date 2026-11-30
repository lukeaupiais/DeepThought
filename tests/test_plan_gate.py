"""Checking an implementation diff against the plan it carries out."""

import os
import unittest

import test_plan_check
from test_plan_check import READY, SERVICES, SOURCES

# helper() gains a parameter; each hunk changes one line of SOURCES.
HELPER = (
    "--- a/base.py\n+++ b/base.py\n"
    "@@ -3,1 +3,1 @@\n-        return helper()\n+        return helper(1)\n"
    "@@ -5,1 +5,1 @@\n-def helper():\n+def helper(x=1):\n"
)
APP = (
    "--- a/app.py\n+++ b/app.py\n"
    "@@ -4,1 +4,1 @@\n-    return helper()\n+    return helper(1)\n"
)
TESTS = (
    "--- a/tests/test_base.py\n+++ b/tests/test_base.py\n"
    "@@ -4,1 +4,1 @@\n-    assert helper() == 1\n+    assert helper(1) == 1\n"
)


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class PlanGateTests(unittest.IsolatedAsyncioTestCase):
    # The graph set-up of the plan check tests, not their tests.
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove
    write = test_plan_check.PlanCheckTests.write

    def plan(self, names):
        return {
            "title": "Add a parameter to helper",
            "edits": [
                {"id": "sig", "op": "change_signature", "target": names["helper"]},
                {"id": "base", "op": "change_behaviour", "target": names["Base"]},
                {"id": "app", "op": "change_behaviour", "target": "app.py:3"},
                {
                    "id": "test",
                    "op": "change_behaviour",
                    "target": "tests/test_base.py",
                },
            ],
        }

    async def gate(self, plan, diff, files=SOURCES, contracts=False):
        repo, snapshot, names = await self.write(files, contracts=contracts)
        if callable(plan):
            plan = plan(names)
        return (
            await self.service.gate_plan(plan, diff, repo, snapshot_id=snapshot),
            names,
        )

    async def test_an_implementation_of_every_edit_matches(self):
        report, _ = await self.gate(self.plan, HELPER + APP + TESTS)
        self.assertEqual(report["verdict"], "matches_plan", report["summary"])
        self.assertEqual(report["title"], "Add a parameter to helper")
        self.assertEqual(
            [(e["id"], e["status"]) for e in report["edits"]],
            [("sig", "done"), ("base", "done"), ("app", "done"), ("test", "done")],
        )
        for key in ("planned_not_done", "done_not_planned", "users_left_unchanged"):
            self.assertEqual(report[key]["count"], 0, key)

    async def test_a_skipped_edit_and_its_callers_diverge(self):
        # The test file is planned but not changed: the edit is not done,
        # and test_helper still calls helper the old way.
        report, _ = await self.gate(self.plan, HELPER + APP)
        self.assertEqual(report["verdict"], "diverges")
        self.assertEqual(
            [e["id"] for e in report["planned_not_done"]["items"]], ["test"]
        )
        (left,) = report["users_left_unchanged"]["items"]
        self.assertEqual(
            (left["name"], left["file"], left["needed_by"]),
            ("test_helper", "tests/test_base.py", ["sig"]),
        )
        self.assertIn("1 planned edit(s) not done", report["summary"])

    async def test_changes_outside_the_plan_are_listed(self):
        def plan(names):
            return [{"op": "change_behaviour", "target": names["helper"]}]

        diff = (
            "--- a/base.py\n+++ b/base.py\n"
            "@@ -6,1 +6,1 @@\n-    return 1\n+    return 2\n"
            "--- a/app.py\n+++ b/app.py\n"
            "@@ -7,1 +7,1 @@\n-    return use()\n+    return use() + 1\n"
            "@@ -9,1 +9,1 @@\n-top()\n+print(top())\n"
        )
        report, _ = await self.gate(plan, diff)
        self.assertEqual(report["verdict"], "diverges")
        self.assertEqual(report["edits"][0]["status"], "done")
        self.assertEqual(
            [
                (p["name"], p["file"], p["changed_lines"])
                for p in report["done_not_planned"]["items"]
            ],
            [("top", "app.py", [7, 7]), ("app.py", "app.py", [9, 9])],
        )
        self.assertEqual(report["done_not_planned"]["items"][1]["kind"], "file")
        # A behaviour change has no places that must change with it.
        self.assertEqual(report["users_left_unchanged"]["count"], 0)

    async def test_an_unplanned_change_the_plan_check_asked_for(self):
        # Only the signature edit is planned; changing the callers anyway is
        # outside the plan, but each was a place the plan had to change.
        def plan(names):
            return [{"op": "change_signature", "target": names["helper"]}]

        report, _ = await self.gate(plan, HELPER + APP + TESTS)
        self.assertEqual(report["verdict"], "diverges")
        items = report["done_not_planned"]["items"]
        self.assertEqual(
            sorted(p["name"] for p in items), ["Base.run", "test_helper", "use"]
        )
        self.assertTrue(all(p.get("in_plan_scope") for p in items))

    async def test_insertions_and_new_files(self):
        def plan(names):
            return [
                {"op": "change_behaviour", "target": names["use"]},
                {"op": "add", "target": "extra.py"},
            ]

        diff = (
            "--- a/app.py\n+++ b/app.py\n"
            "@@ -3,2 +3,3 @@\n def use():\n+    print('use')\n     return helper()\n"
            "--- /dev/null\n+++ b/extra.py\n@@ -0,0 +1,1 @@\n+X = 1\n"
            "--- a/notes.txt\n+++ b/notes.txt\n@@ -1,1 +1,1 @@\n-a\n+b\n"
        )
        report, _ = await self.gate(plan, diff)
        self.assertEqual(
            [(e["id"], e["status"]) for e in report["edits"]],
            [("e1", "done"), ("e2", "not_checked")],
        )
        self.assertEqual(report["added_files"], ["extra.py"])
        # notes.txt is outside the snapshot: no verdict of a match.
        self.assertEqual(report["unanalyzed_files"], ["notes.txt"])
        self.assertEqual(report["verdict"], "not_fully_checked")

    async def test_a_route_change_is_done_through_its_handler(self):
        diff = (
            "--- a/orders/main.py\n+++ b/orders/main.py\n"
            '@@ -5,1 +5,1 @@\n-@app.get("/api/items/{item_id}")\n'
            '+@app.get("/api/v2/items/{item_id}")\n'
        )
        report, _ = await self.gate(
            [{"op": "change_signature", "target": "GET /api/items/{item_id}"}],
            diff,
            files=SERVICES,
            contracts=True,
        )
        self.assertEqual(report["edits"][0]["status"], "done")
        # The decorator line belongs to the handler, which the plan changes.
        self.assertEqual(report["done_not_planned"]["count"], 0)
        # The client in the other service still requests the old path.
        self.assertEqual(
            [p["name"] for p in report["users_left_unchanged"]["items"]], ["fetch"]
        )
        self.assertEqual(report["verdict"], "diverges")

    async def test_unknown_targets_make_the_plan_invalid(self):
        report, _ = await self.gate([{"op": "remove", "target": "nothing.here"}], APP)
        self.assertEqual(report["verdict"], "invalid_plan")
        self.assertEqual(report["edits"][0]["status"], "unknown_target")


if __name__ == "__main__":
    unittest.main()
