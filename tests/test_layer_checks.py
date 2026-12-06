"""Checks a plan layer gets: stale decisions, contract changes, rule breaks."""

import os
import unittest
from uuid import uuid4

import test_plan_check
from test_plan_check import READY

from deepthought import arch_rules, layer_checks


class DecisionTests(unittest.TestCase):
    def diff(self, **decision):
        return {"decisions": [{"id": "d1", "title": "Keep retries", **decision}]}

    def test_a_decision_goes_stale_when_its_code_changes_or_goes(self):
        diff = self.diff(about=["a.f", "a.g"], fingerprints={"a.f": "1", "a.g": "2"})
        self.assertEqual(
            layer_checks.stale_decisions(diff, {"a.f": "1", "a.g": "2"}), []
        )
        stale = layer_checks.stale_decisions(diff, {"a.f": "9", "a.g": None})
        self.assertEqual(
            stale[0]["reasons"],
            ["a.f: code changed since the decision", "a.g: no longer in the code"],
        )

    def test_code_the_layer_adds_is_stale_only_once_gone(self):
        diff = self.diff(about=["new.h"], fingerprints={})
        self.assertEqual(layer_checks.stale_decisions(diff, {"new.h": "5"}), [])
        self.assertEqual(len(layer_checks.stale_decisions(diff, {})), 1)

    def test_closed_decisions_are_not_checked(self):
        diff = self.diff(about=["a.f"], status="superseded")
        self.assertEqual(layer_checks.stale_decisions(diff, {}), [])

    def test_follow_takes_only_a_unique_identical_declaration(self):
        self.assertEqual(
            layer_checks.follow("a.f", "1", {"b.f2": "1", "b.x": "2"}), "b.f2"
        )
        self.assertIsNone(layer_checks.follow("a.f", "1", {"b.f2": "1", "c.f3": "1"}))
        self.assertIsNone(layer_checks.follow("a.f", "1", {"b.f2": "7"}))
        self.assertIsNone(layer_checks.follow("a.f", None, {"b.f2": "1"}))


class LinkTests(unittest.TestCase):
    def test_changed_and_added_nodes_propose_their_links(self):
        diff = {
            "nodes": [
                {
                    "key": "web.v",
                    "role": "changed",
                    "file": "web/v.py",
                    "links": [{"type": "CALLS", "to": "store.find"}],
                },
                {
                    "key": "web.n",
                    "role": "added",
                    "file": "web/n.py",
                    "links": [{"type": "READS", "to": "task"}],
                },
                {
                    "key": "old.x",
                    "role": "deleted",
                    "links": [{"type": "CALLS", "to": "y"}],
                },
            ]
        }
        links = layer_checks.proposed_links(diff)
        self.assertEqual(
            [(x["from"], x["to"], x["from_path"]) for x in links],
            [("web.v", "store.find", None), ("web.n", "task", "web/n.py")],
        )


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class LayerGraphTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove

    async def graph(self):
        """A route served by one handler and called by two clients."""
        repo, snap = "layer-" + uuid4().hex, "s1"
        self.repos.append(repo)
        async with self.manager.driver.session(database=self.manager.database) as s:
            await s.run(
                """
                CREATE (c:GraphNode:Contract:HttpRoute {repo_url:$r, snapshot_id:$s,
                        qualified_name:'GET /tasks', name:'GET /tasks',
                        contract_kind:'HttpRoute'})
                CREATE (h:GraphNode:Function {repo_url:$r, snapshot_id:$s,
                        qualified_name:'api.list_tasks', name:'list_tasks',
                        file_path:'api/tasks.py'})-[:HANDLES]->(c)
                CREATE (a:GraphNode:Function {repo_url:$r, snapshot_id:$s,
                        qualified_name:'web.load', name:'load',
                        file_path:'web/load.ts'})-[:REQUESTS]->(c)
                CREATE (b:GraphNode:Function {repo_url:$r, snapshot_id:$s,
                        qualified_name:'cli.show', name:'show',
                        file_path:'cli/show.go'})-[:REQUESTS]->(c)
                """,
                r=repo,
                s=snap,
            )
        return repo, snap

    async def test_removing_a_handler_lists_clients_the_layer_leaves(self):
        repo, snap = await self.graph()
        diff = {"nodes": [{"key": "api.list_tasks", "role": "deleted", "links": []}]}
        found = await layer_checks.contract_changes(self.service, repo, snap, diff)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["why"], ["api.list_tasks stops HANDLES"])
        self.assertEqual(
            sorted(u["key"] for u in found[0]["unplanned"]), ["cli.show", "web.load"]
        )
        # Changing one client and clearing the other covers the contract.
        diff["nodes"].append({"key": "web.load", "role": "changed", "links": []})
        diff["clears"] = [{"key": "cli.show", "reason": "reads a cached copy"}]
        found = await layer_checks.contract_changes(self.service, repo, snap, diff)
        self.assertEqual(found[0]["unplanned"], [])

    async def test_a_handler_keeping_its_links_changes_no_contract(self):
        repo, snap = await self.graph()
        diff = {
            "nodes": [
                {
                    "key": "api.list_tasks",
                    "role": "changed",
                    "links": [{"type": "HANDLES", "to": "GET /tasks"}],
                }
            ]
        }
        self.assertEqual(
            await layer_checks.contract_changes(self.service, repo, snap, diff), []
        )

    async def test_changing_the_contract_itself_counts(self):
        repo, snap = await self.graph()
        diff = {
            "nodes": [
                {
                    "key": "GET /tasks",
                    "role": "changed",
                    "labels": ["Contract", "HttpRoute"],
                    "links": [],
                }
            ]
        }
        found = await layer_checks.contract_changes(self.service, repo, snap, diff)
        self.assertEqual(found[0]["why"], ["changed"])
        self.assertEqual(len(found[0]["unplanned"]), 3)

    async def test_new_links_are_checked_against_the_rules(self):
        repo, snap = await self.graph()
        self.addAsyncCleanup(self._drop_rules, repo)
        await arch_rules.set_rules(
            self.service,
            repo,
            "rules:\n  - id: web-no-cli\n    from: {path: 'web/**'}\n"
            "    to: {path: 'cli/**'}\n",
        )
        diff = {
            "nodes": [
                {
                    "key": "web.load",
                    "role": "changed",
                    "file": "web/load.ts",
                    "links": [{"type": "CALLS", "to": "cli.show"}],
                }
            ]
        }
        found = await layer_checks.rule_breaks(self.service, repo, snap, diff)
        self.assertEqual([v["rule"] for v in found], ["web-no-cli"])
        diff["clears"] = [{"key": "web.load", "reason": "approved exception"}]
        self.assertEqual(
            await layer_checks.rule_breaks(self.service, repo, snap, diff), []
        )

    async def _drop_rules(self, repo):
        async with self.manager.driver.session(database=self.manager.database) as s:
            await s.run("MATCH (n) WHERE n.rules_repo = $r DETACH DELETE n", r=repo)
