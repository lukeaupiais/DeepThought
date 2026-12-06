"""Plans refined in rounds and kept in the graph like commits."""

import os
import unittest

import test_plan_check
from test_plan_check import READY, SOURCES
from deepthought import plan_loop, plan_session


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class PlanLoopTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove
    write = test_plan_check.PlanCheckTests.write

    async def plan_nodes(self, plan, query):
        async with self.manager.driver.session(database=self.manager.database) as s:
            return await (await s.run(query, plan=plan)).data()

    async def open(self):
        repo, snapshot, names = await self.write(SOURCES)
        opened = await plan_loop.edit_plan(
            self.service,
            intent="Make helper take a flag",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(
            self.plan_nodes,
            plan,
            "MATCH (n) WHERE n.plan_id = $plan DETACH DELETE n",
        )
        return plan, names

    async def test_the_viewer_reads_a_graph_plan_without_writing(self):
        from deepthought.system_view import SystemViews

        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_signature", "target": names["helper"]}],
        )
        await plan_loop.edit_plan(
            self.service, plan=plan, decide=["app.py"], verdict="change"
        )
        exported = await plan_loop.export_plan(self.service, plan)
        repo, snapshot = exported["repo"], exported["snapshot"]
        count = "MATCH (n) WHERE n.plan_id = $plan RETURN count(n) AS n"
        before = await self.plan_nodes(plan, count)

        views = SystemViews(self.manager.driver, database=self.manager.database)
        listed = await views.graph_plans(repo)
        self.assertEqual([p["name"] for p in listed], [f"graph:{plan}"])
        self.assertEqual(listed[0]["branch"], "draft")
        self.assertEqual(listed[0]["title"], "Make helper take a flag")
        drawn = await views.plan(repo, snapshot, f"graph:{plan}")
        roles = {(p["file"], p["role"]) for p in drawn["places"]}
        self.assertIn(("app.py", "change"), roles)
        self.assertEqual(len(drawn["places"]), len(exported["places"]), drawn["places"])
        summary, marked, lines = await views._plan_marks(
            repo, snapshot, f"graph:{plan}"
        )
        # Plans made before the overlay propose no code.
        self.assertEqual(summary["planned"], {"added": 0, "removed": 0, "changed": 0})
        self.assertEqual(lines, [])
        self.assertEqual(len(marked), len(drawn["places"]))
        # Proposed code is drawn where it goes: by the file it is about, by
        # the first file under a folder, or by the file declaring a name.
        anchored = await views._anchor_overlay(
            repo,
            snapshot,
            [
                {
                    "step": "e1",
                    "op": "add",
                    "name": "n",
                    "target": "app.py",
                    "node": None,
                    "links": [],
                },
                {
                    "step": "e2",
                    "op": "add",
                    "name": "m",
                    "target": names["helper"],
                    "node": None,
                    "links": [],
                },
                {
                    "step": "e3",
                    "op": "add",
                    "name": "z",
                    "target": "nowhere/",
                    "node": None,
                    "links": [],
                },
            ],
        )
        self.assertEqual(anchored[0]["anchor"], "app.py")
        self.assertIsNotNone(anchored[1]["anchor"])
        self.assertIsNone(anchored[2]["anchor"])
        self.assertEqual(summary["source"], "graph")
        self.assertEqual(sum(summary["places"].values()), len(drawn["places"]))
        self.assertFalse(summary["other_snapshot"])
        with self.assertRaises(ValueError):
            await views.plan(repo, snapshot, "graph:plan-missing")
        # Reading wrote nothing.
        self.assertEqual(await self.plan_nodes(plan, count), before)

    async def test_a_step_opens_what_it_reaches_and_decisions_close_it(self):
        plan, names = await self.open()
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_signature", "target": names["helper"]}],
        )
        self.assertIn("commit", answer)
        # Its callers must change and have no decision yet.
        self.assertIn("app.py", answer["newly_reached"])
        self.assertIn("use", answer["newly_reached"])
        self.assertGreater(answer["open_count"], 0)

        with self.assertRaisesRegex(ValueError, "needs a reason"):
            await plan_loop.edit_plan(
                self.service, plan=plan, decide=["app.py"], verdict="not_affected"
            )
        # Marking a place the step breaks as not affected is contradicted.
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["app.py"],
            verdict="not_affected",
            reason="only reads the result",
        )
        self.assertTrue(
            any("app.py" in c and "breaks" in c for c in answer["contradicted"]),
            answer,
        )
        bad = answer["commit"]
        # Undo it with a revert: a new commit, nothing erased.
        answer = await plan_loop.edit_plan(self.service, plan=plan, revert=bad)
        self.assertNotIn("contradicted", answer)
        answer = await plan_loop.edit_plan(
            self.service, plan=plan, decide=["app.py"], verdict="change"
        )
        report = await plan_loop.check_plan(self.service, plan, report=True)
        self.assertIn("app.py", report["plan_places"])
        self.assertNotIn("contradicted", report)
        # A plain check lists only what changed since the last one.
        again = await plan_loop.check_plan(self.service, plan)
        self.assertNotIn("plan_places", again)
        self.assertNotIn("open", again)
        self.assertTrue(again["since_last_check"].startswith("0 newly open"), again)

        log = await plan_loop.log_plan(self.service, plan)
        self.assertEqual([c["seq"] for c in log], [1, 2, 3, 4, 5])
        rows = await self.plan_nodes(
            plan,
            "MATCH (c:PlanCommit {plan_id: $plan})-[:PARENT]->(p:PlanCommit) "
            "RETURN count(*) AS n",
        )
        self.assertEqual(rows[0]["n"], 4)
        # The current decisions are graph nodes linked to the code.
        rows = await self.plan_nodes(
            plan,
            "MATCH (d:PlanDecision {plan_id: $plan})-[:ABOUT]->(n) "
            "RETURN d.verdict AS verdict, n.name AS name",
        )
        self.assertIn({"verdict": "change", "name": "use"}, rows)
        rows = await self.plan_nodes(
            plan,
            "MATCH (s:PlanStep {plan_id: $plan})-[:TARGETS]->(n) RETURN n.name AS name",
        )
        self.assertEqual(rows, [{"name": "helper"}])

    async def test_a_plan_is_read_back_from_the_graph_and_merged_by_a_person(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_signature", "target": names["helper"]}],
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["tests/test_base.py"],
            verdict="change",
        )
        before = await plan_loop.export_plan(self.service, plan)
        # A restarted server holds nothing in memory: the plan is replayed
        # from its commits.
        self.service._plan_loops.clear()
        plan_session._sessions(self.service).clear()
        after = await plan_loop.export_plan(self.service, plan)
        self.assertEqual(before["places"], after["places"])
        self.assertTrue(any(p["verdict"] == "open" for p in after["places"]))

        diff = await plan_loop.diff_plan(self.service, plan)
        self.assertEqual(len(diff["steps_added"]), 1)
        merged = await plan_loop.merge_plan(self.service, plan, "reviewer")
        self.assertEqual(merged["merged_by"], "reviewer")
        diff = await plan_loop.diff_plan(self.service, plan)
        self.assertEqual(diff["steps_added"], [])
        self.assertEqual(diff["decisions"], [])

    async def test_removing_a_step_leaves_its_decisions_stale(self):
        plan, names = await self.open()
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_signature", "target": names["helper"]}],
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            decide=["app.py"],
            verdict="change",
        )
        step = (await plan_loop.export_plan(self.service, plan))["steps"][0]["id"]
        await plan_loop.edit_plan(self.service, plan=plan, remove_step=step)
        report = await plan_loop.check_plan(self.service, plan)
        self.assertTrue(report["stale"], report)
        self.assertNotIn("open", report)


if __name__ == "__main__":
    unittest.main()
