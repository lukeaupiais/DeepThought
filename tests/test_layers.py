"""Layers read like a full copy of the code with the layer's edits applied."""

import os
import unittest
from collections import Counter

import test_plan_check
from test_plan_check import READY, SOURCES
from deepthought.query import checkout_cypher
from deepthought.planning import layers

# Queries an agent writes against one snapshot; each must read a checkout the
# way it reads a copy of the code with the layer applied.
QUERIES = [
    "MATCH (n:GraphNode) RETURN n.qualified_name AS k",
    "MATCH (a)-[r]->(b) RETURN a.qualified_name AS a, type(r) AS t, b.qualified_name AS b",
    "MATCH (a)-[:CALLS*1..3]->(b) RETURN DISTINCT a.qualified_name AS a, b.qualified_name AS b",
    "MATCH (a)-[:CALLS]->{1,3}(b) RETURN DISTINCT a.qualified_name AS a, b.qualified_name AS b",
    "MATCH (n) WHERE EXISTS { (n)-[:CALLS]->() } RETURN n.qualified_name AS k",
    "MATCH (n) OPTIONAL MATCH (n)<-[:CALLS]-(c) RETURN n.qualified_name AS k, count(c) AS callers",
    "MATCH (n {name:'helper'}) RETURN n.signature AS s, n.name AS name",
    "MATCH (a), (b) WHERE a.name = 'top' AND b.name = 'helper'"
    " MATCH p = shortestPath((a)-[*..4]->(b)) RETURN length(p) AS hops",
    "MATCH (n) WHERE n.qualified_name IS NOT NULL RETURN count(n) AS total",
    # An edit's reason is the layer's own word, never one of the node's
    # properties (an unplaced call has a reason of its own).
    "MATCH (n) RETURN n.qualified_name AS k, n.reason AS reason",
]


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class LayerTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove
    write = test_plan_check.PlanCheckTests.write

    async def run_query(self, query, **params):
        async with self.manager.driver.session(database=self.manager.database) as s:
            return await (await s.run(query, params)).data()

    async def snapshot_graph(self, repo, snapshot):
        nodes = await self.run_query(
            "MATCH (n {repo_url:$repo, snapshot_id:$snap})"
            " WHERE n.qualified_name IS NOT NULL"
            " RETURN n.qualified_name AS key, labels(n) AS labels, properties(n) AS props",
            repo=repo,
            snap=snapshot,
        )
        rels = await self.run_query(
            "MATCH (a {repo_url:$repo, snapshot_id:$snap})-[r]->"
            "(b {repo_url:$repo, snapshot_id:$snap})"
            " RETURN a.qualified_name AS a, type(r) AS t, properties(r) AS props,"
            " b.qualified_name AS b",
            repo=repo,
            snap=snapshot,
        )
        keyed = {n["key"]: n for n in nodes}
        # The oracle copies nodes by key; a snapshot with a repeated or
        # missing key can't be copied faithfully.
        self.assertEqual(len(keyed), len(nodes), "repeated qualified_name")
        unkeyed = await self.run_query(
            "MATCH (n {repo_url:$repo, snapshot_id:$snap})"
            " WHERE n.qualified_name IS NULL AND NOT n:AnalysisSnapshot"
            " RETURN count(n) AS n",
            repo=repo,
            snap=snapshot,
        )
        self.assertEqual(unkeyed[0]["n"], 0, "nodes without qualified_name")
        return keyed, rels

    async def materialize(self, repo, nodes, rels, snapshot):
        """Write ``nodes``/``rels`` as a plain snapshot: the expected checkout."""
        for n in nodes.values():
            await self.run_query(
                "CREATE (c) SET c = $props, c.snapshot_id = $snap SET c:$($labels)",
                props=n["props"],
                snap=snapshot,
                labels=n["labels"],
            )
        for r in rels:
            await self.run_query(
                "MATCH (a {repo_url:$repo, snapshot_id:$snap, qualified_name:$a})"
                " MATCH (b {repo_url:$repo, snapshot_id:$snap, qualified_name:$b})"
                " CREATE (a)-[x:$($t)]->(b) SET x = $props",
                repo=repo,
                snap=snapshot,
                a=r["a"],
                b=r["b"],
                t=r["t"],
                props=r["props"],
            )

    async def read(self, query, base, view=None):
        params = view or checkout_cypher.checkout_params(self.repo, base, [], [])
        rows = await self.run_query(checkout_cypher.rewrite(query), **params)
        # A checkout also shows its Layer and Decision nodes; they have no
        # code key, so rows about them are left out of the comparison.
        return Counter(tuple(sorted(r.items())) for r in rows if None not in r.values())

    def apply(self, nodes, rels, repo, ops):
        """The edits on plain data: an independent statement of what they mean."""
        nodes = {k: {**v, "props": dict(v["props"])} for k, v in nodes.items()}
        rels = [dict(r) for r in rels]
        for op in ops:
            key = op["key"]
            if op["op"] == "add":
                nodes[key] = {
                    "key": key,
                    "labels": sorted(set(op["labels"]) | {"GraphNode"}),
                    "props": {
                        **op.get("props", {}),
                        "qualified_name": key,
                        "repo_url": repo,
                    },
                }
            if op["op"] == "change":
                nodes[key]["props"].update(op.get("props", {}))
            if op["op"] == "delete":
                del nodes[key]
                rels = [r for r in rels if key not in (r["a"], r["b"])]
            if op.get("links") is not None:
                rels = [r for r in rels if r["a"] != key]
                rels += [
                    {"a": key, "t": x["type"], "b": x["to"], "props": {}}
                    for x in op["links"]
                ]
            if op["op"] == "link":
                rels.append({"a": key, "t": op["type"], "b": op["to"], "props": {}})
        return nodes, rels

    async def check(self, repo, layer_id, nodes, rels):
        self.checks = getattr(self, "checks", 0) + 1
        expected = f"expect-{layer_id}-{self.checks}"
        await self.materialize(repo, nodes, rels, expected)
        view = await layers.visibility(self.service, layer_id)
        for query in QUERIES:
            with self.subTest(query=query):
                self.assertEqual(
                    await self.read(query, None, view),
                    await self.read(query, expected),
                )

    async def test_a_checkout_reads_like_the_code_with_the_layer_applied(self):
        repo, snapshot, names = await self.write(SOURCES)
        self.repo = repo
        helper, use, top = names["helper"], names["use"], names["top"]
        mirror = repo + "::mirror"
        nodes, rels = await self.snapshot_graph(repo, snapshot)

        first = await layers.create_layer(
            self.service, repo, snapshot, "plan/core", "ana"
        )
        ops = [
            {
                "op": "change",
                "key": helper,
                "props": {"signature": "helper(flag)"},
                "reason": "takes a flag",
            },
            {"op": "delete", "key": use, "reason": "folded into top"},
            {
                "op": "add",
                "uses": [],
                "key": mirror,
                "labels": ["Symbol"],
                "props": {"name": "mirror", "file_path": "base.py"},
                "links": [{"type": "CALLS", "to": helper}],
                "reason": "one writer",
            },
            {"op": "link", "key": top, "type": "CALLS", "to": mirror, "reason": "new"},
        ]
        await layers.edit_layer(self.service, first, ops)
        nodes1, rels1 = self.apply(nodes, rels, repo, ops)
        await self.check(repo, first, nodes1, rels1)

        # A second person's layer on top of the first.
        second = await layers.create_layer(
            self.service, repo, first, "plan/core-luke", "luke"
        )
        more = [
            {"op": "change", "key": helper, "props": {"signature": "helper(flag, x)"}},
            {"op": "link", "key": top, "type": "CALLS", "to": helper},
            {"op": "delete", "key": mirror},
        ]
        await layers.edit_layer(self.service, second, more)
        nodes2, rels2 = self.apply(nodes1, rels1, repo, more)
        await self.check(repo, second, nodes2, rels2)
        # The first layer still reads as it did.
        await self.check(repo, first, nodes1, rels1)

        diff = await layers.layer_diff(self.service, first)
        roles = {n["key"]: n["role"] for n in diff["nodes"]}
        self.assertEqual(roles[helper], "changed")
        self.assertEqual(roles[use], "deleted")
        self.assertEqual(roles[mirror], "added")
        reasons = {n["key"]: n["reason"] for n in diff["nodes"]}
        self.assertEqual(reasons[helper], "takes a flag")
        self.assertIn(
            {
                "from_key": top,
                "to_key": mirror,
                "type": "CALLS",
                "role": "added",
                "reason": "new",
            },
            diff["links"],
        )
        second_diff = await layers.layer_diff(self.service, second)
        self.assertEqual(
            {n["key"]: n["role"] for n in second_diff["nodes"]},
            {helper: "changed", top: "changed", mirror: "deleted"},
        )

        await layers.set_decision(
            self.service,
            first,
            "Writes go through mirror",
            "## Why\n...",
            about=[mirror, helper],
        )
        diff = await layers.layer_diff(self.service, first)
        self.assertEqual(
            sorted(diff["decisions"][0]["about"]), sorted([mirror, helper])
        )

    async def asyncTearDown(self):
        for repo in self.repos:
            await self.run_query(
                "MATCH (l:Layer {repo_url:$repo}) OPTIONAL MATCH (d:Decision)"
                " WHERE d.layer_id = l.layer_id DETACH DELETE l, d",
                repo=repo,
            )


if __name__ == "__main__":
    unittest.main()
