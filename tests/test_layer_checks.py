"""Checks a layer gets: stale decisions, contract changes, rule breaks."""

import os
import unittest
from uuid import uuid4

import test_plan_check
from test_plan_check import READY

from deepthought.planning import arch_rules, layer_checks, layers


class DecisionTests(unittest.TestCase):
    def test_a_decision_goes_stale_when_its_code_changes_or_goes(self):
        d = {"about": ["a.f", "a.g"], "fingerprints": {"a.f": "1", "a.g": "2"}}
        now = {"a.f": {"fingerprint": "1"}, "a.g": {"fingerprint": "2"}}
        self.assertEqual(layer_checks.stale_reasons(d, now), [])
        now = {"a.f": {"fingerprint": "9"}, "a.g": None}
        self.assertEqual(
            layer_checks.stale_reasons(d, now),
            ["a.f: code changed since the decision", "a.g: no longer in the code"],
        )

    def test_code_recorded_without_a_fingerprint_is_stale_only_once_gone(self):
        d = {"about": ["new.h"], "fingerprints": {"new.h": None}}
        self.assertEqual(layer_checks.stale_reasons(d, {"new.h": {"name": "h"}}), [])
        self.assertEqual(len(layer_checks.stale_reasons(d, {"new.h": None})), 1)

    def test_follow_takes_only_a_unique_identical_declaration(self):
        follow = layer_checks.follow
        self.assertEqual(follow("a.f", "1", {"b.f2": "1", "b.x": "2"}), "b.f2")
        self.assertIsNone(follow("a.f", "1", {"b.f2": "1", "c.f3": "1"}))
        self.assertIsNone(follow("a.f", "1", {"b.f2": "7"}))
        self.assertIsNone(follow("a.f", None, {"b.f2": "1"}))


class LinkTests(unittest.TestCase):
    def test_only_added_links_are_proposed_and_new_code_keeps_its_place(self):
        diff = {
            "nodes": [
                {"key": "web.v", "role": "changed", "file": "web/v.py"},
                {"key": "web.n", "role": "added", "file": "web/n.py"},
            ],
            "links": [
                {
                    "from_key": "web.v",
                    "to_key": "store.find",
                    "type": "CALLS",
                    "role": "added",
                },
                {
                    "from_key": "web.n",
                    "to_key": "task",
                    "type": "READS",
                    "role": "added",
                },
                {
                    "from_key": "web.v",
                    "to_key": "old",
                    "type": "CALLS",
                    "role": "deleted",
                },
            ],
        }
        self.assertEqual(
            [
                (x["from"], x["to"], x["from_path"])
                for x in layer_checks.proposed_links(diff)
            ],
            [("web.v", "store.find", None), ("web.n", "task", "web/n.py")],
        )


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class LayerGraphTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove

    async def run_query(self, query, **params):
        async with self.manager.driver.session(database=self.manager.database) as s:
            return await (await s.run(query, params)).data()

    async def graph(self):
        """A route served by one handler and called by two clients, written
        in three languages' files."""
        repo, snap = "layer-" + uuid4().hex, "s1"
        self.repos.append(repo)
        self.addAsyncCleanup(self.drop_layers, repo)
        await self.run_query(
            """
            CREATE (:AnalysisSnapshot {repo_url:$r, snapshot_id:$s})
            CREATE (c:GraphNode:Contract:HttpRoute {repo_url:$r, snapshot_id:$s,
                    qualified_name:'GET /tasks', name:'GET /tasks',
                    contract_kind:'HttpRoute'})
            CREATE (h:GraphNode:Function {repo_url:$r, snapshot_id:$s,
                    qualified_name:'api.list_tasks', name:'list_tasks',
                    file_path:'api/tasks.py', fingerprint:'f1'})-[:HANDLES]->(c)
            CREATE (a:GraphNode:Function {repo_url:$r, snapshot_id:$s,
                    qualified_name:'web.load', name:'load',
                    file_path:'web/load.ts', fingerprint:'f2'})-[:REQUESTS]->(c)
            CREATE (b:GraphNode:Function {repo_url:$r, snapshot_id:$s,
                    qualified_name:'cli.show', name:'show',
                    file_path:'cli/show.go', fingerprint:'f3'})-[:REQUESTS]->(c)
            """,
            r=repo,
            s=snap,
        )
        return repo, snap

    async def drop_layers(self, repo):
        await self.run_query(
            "MATCH (l:Layer {repo_url:$r}) OPTIONAL MATCH (d:Decision"
            " {layer_id: l.layer_id}) DETACH DELETE l, d",
            r=repo,
        )
        await self.run_query(
            "MATCH (n) WHERE n.rules_repo = $r DETACH DELETE n", r=repo
        )

    async def layer(self, repo, on, ops):
        layer_id = await layers.create_layer(self.service, repo, on, "plan", "ana")
        if ops:
            await layers.edit_layer(self.service, layer_id, ops)
        return layer_id

    async def test_removing_a_handler_lists_clients_the_layer_leaves(self):
        repo, snap = await self.graph()
        plan = await self.layer(
            repo, snap, [{"op": "delete", "key": "api.list_tasks", "reason": "gone"}]
        )
        found = await layer_checks.contract_changes(self.service, plan)
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["why"], ["api.list_tasks stops HANDLES"])
        self.assertEqual(
            [u["key"] for u in found[0]["unplanned"]], ["cli.show", "web.load"]
        )
        # Changing one client and clearing the other covers the contract.
        await layers.edit_layer(
            self.service,
            plan,
            [{"op": "change", "key": "web.load", "links": [], "reason": "no list"}],
        )
        await layers.clear(self.service, plan, ["cli.show"], "reads a cached copy")
        found = await layer_checks.contract_changes(self.service, plan)
        self.assertEqual(found[0]["unplanned"], [])

    async def test_a_stacked_layer_sees_the_users_its_parent_left(self):
        repo, snap = await self.graph()
        first = await self.layer(
            repo,
            snap,
            [{"op": "change", "key": "web.load", "props": {"x": 1}, "reason": "r"}],
        )
        second = await self.layer(
            repo, first, [{"op": "delete", "key": "GET /tasks", "reason": "retire"}]
        )
        found = await layer_checks.contract_changes(self.service, second)
        self.assertEqual(found[0]["why"], ["deleted"])
        self.assertEqual(
            [u["key"] for u in found[0]["unplanned"]],
            ["api.list_tasks", "cli.show", "web.load"],
        )

    async def test_a_handler_keeping_its_links_changes_no_contract(self):
        repo, snap = await self.graph()
        plan = await self.layer(
            repo,
            snap,
            [
                {
                    "op": "change",
                    "key": "api.list_tasks",
                    "props": {"x": 1},
                    "reason": "faster",
                }
            ],
        )
        self.assertEqual(await layer_checks.contract_changes(self.service, plan), [])

    async def test_decisions_go_stale_when_their_code_changes(self):
        repo, snap = await self.graph()
        plan = await self.layer(repo, snap, [])
        await layers.set_decision(
            self.service,
            plan,
            "Keep the route",
            "Clients depend on it.",
            about=["api.list_tasks", "web.load"],
        )
        self.assertEqual(await layer_checks.stale_decisions(self.service, plan), [])
        await layers.edit_layer(
            self.service,
            plan,
            [
                {
                    "op": "change",
                    "key": "api.list_tasks",
                    "props": {"fingerprint": "f9"},
                    "reason": "rewritten",
                },
                {"op": "delete", "key": "web.load", "reason": "gone"},
            ],
        )
        stale = await layer_checks.stale_decisions(self.service, plan)
        self.assertEqual(
            stale[0]["reasons"],
            [
                "api.list_tasks: code changed since the decision",
                "web.load: no longer in the code",
            ],
        )

    async def test_new_links_are_checked_against_the_rules(self):
        repo, snap = await self.graph()
        await arch_rules.set_rules(
            self.service,
            repo,
            "rules:\n  - id: web-no-cli\n    from: {path: 'web/**'}\n"
            "    to: {path: 'cli/**'}\n",
        )
        plan = await self.layer(
            repo,
            snap,
            [
                {
                    "op": "link",
                    "key": "web.load",
                    "type": "CALLS",
                    "to": "cli.show",
                    "reason": "reuse",
                },
                {
                    "op": "add",
                    "key": "web.extra",
                    "labels": ["Function"],
                    "props": {"name": "extra", "file_path": "web/extra.ts"},
                    "links": [{"type": "CALLS", "to": "cli.show"}],
                    "reason": "new",
                },
            ],
        )
        found = await layer_checks.rule_breaks(self.service, plan)
        self.assertEqual(
            sorted((v["rule"], v["file"]) for v in found),
            [("web-no-cli", "web/extra.ts"), ("web-no-cli", "web/load.ts")],
        )
        await layers.clear(self.service, plan, ["web.load"], "approved exception")
        found = await layer_checks.check_layer(self.service, plan)
        self.assertEqual([v["file"] for v in found["rule_breaks"]], ["web/extra.ts"])
