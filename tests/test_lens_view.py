import os
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from deepthought.lens_view import (  # noqa: E402
    LENS_ROWS,
    assemble_lens,
    path_legs,
)

try:
    import neo4j  # noqa: F401
    import tree_sitter_java  # noqa: F401

    READY = True
except ImportError:
    READY = False


def component(name):
    return {
        "qualified_name": f"r::{name}",
        "name": name,
        "kind": "go_module",
        "root": name,
    }


HOMES = {"a/x.go": [component("a")], "b/y.go": [component("b")]}
HERE = {"id": "x.F", "name": "F", "kind": "Function", "file": "a/x.go", "line": 3}


def call(other, line=None, relation="CALLS", evidence="resolved"):
    return {
        "type": relation,
        "properties": {"evidence_type": evidence, **({"line": line} if line else {})},
        "other": other,
    }


G = {"id": "x.G", "name": "G", "kind": "Function", "file": "a/x.go", "line": 20}
H = {"id": "y.H", "name": "H", "kind": "Function", "file": "b/y.go", "line": 7}


class LensTests(unittest.TestCase):
    def test_flow_merges_links_and_lists_other_components_first(self):
        lens = assemble_lens(
            "r",
            "s",
            HERE,
            homes=HOMES,
            callers=[
                call(G, 22),
                call(G, 25, relation="DISPATCHES_TO", evidence="name_matched"),
                call(H, 9),
            ],
        )
        self.assertEqual(lens["here"]["component"]["name"], "a")
        callers = lens["flow"]["callers"]
        self.assertEqual(callers["count"], 2)
        self.assertEqual([c["name"] for c in callers["items"]], ["H", "G"])
        g = callers["items"][1]
        self.assertEqual(g["relations"], ["CALLS", "DISPATCHES_TO"])
        self.assertEqual(g["at"], [22, 25])
        self.assertEqual(g["evidence_type"], "resolved")
        self.assertTrue(callers["items"][0]["elsewhere"])
        self.assertFalse(g["elsewhere"])
        self.assertEqual(lens["flow"]["callees"]["count"], 0)
        self.assertIsNone(lens["impact"])

    def test_fields_whose_value_travels_are_listed(self):
        rows = [{"id": "m.User.id", "name": "id", "line": 4, "links": 3}]
        lens = assemble_lens("r", "s", HERE, homes=HOMES, fields=rows)
        self.assertEqual(lens["fields"], rows)
        self.assertEqual(assemble_lens("r", "s", HERE, homes=HOMES)["fields"], [])

    def test_long_flows_say_what_they_leave_out(self):
        many = [
            call({**G, "id": f"x.G{i}", "name": f"G{i}", "line": i}, i)
            for i in range(LENS_ROWS + 5)
        ]
        flow = assemble_lens("r", "s", HERE, homes=HOMES, callees=many)["flow"]
        self.assertEqual(flow["callees"]["count"], LENS_ROWS + 5)
        self.assertEqual(len(flow["callees"]["items"]), LENS_ROWS)
        self.assertFalse(flow["callees"]["complete"])

    def test_coupling_names_the_code_sharing_a_contract(self):
        table = {"id": "t:orders", "name": "orders", "kind": "DbTable"}
        rows = [
            {
                "type": "WRITES",
                "contract": table,
                "other": {
                    **H,
                    "relation": "READS_COLUMN",
                    "evidence_type": "resolved",
                    "via": "orders.total",
                },
            },
            {
                "type": "WRITES",
                "contract": table,
                "other": {
                    **H,
                    "relation": "READS",
                    "evidence_type": "resolved",
                    "via": None,
                },
            },
            {
                "type": "PUBLISHES",
                "contract": {"id": "q", "name": "q", "kind": "Queue"},
                "other": None,
            },
        ]
        coupling = assemble_lens("r", "s", HERE, homes=HOMES, contracts=rows)[
            "coupling"
        ]
        self.assertEqual([c["contract"]["name"] for c in coupling], ["orders", "q"])
        orders = coupling[0]
        self.assertEqual(orders["here"], ["writes"])
        self.assertEqual(orders["other_components"], 1)
        (reader,) = orders["others"]
        self.assertEqual(
            (reader["name"], reader["role"], reader["via"]),
            ("H", "reads", ["orders.total"]),
        )
        self.assertEqual(coupling[1]["other_count"], 0)

    def test_impact_keeps_what_a_pane_shows(self):
        radius = {
            "dependents": 4,
            "files": 2,
            "entry_points": {"api": 1},
            "by_component": [
                {"id": "component:a", "dependents": 4, "entry_points": {"api": 1}}
            ],
            "groups": [
                {
                    "id": "api:C",
                    "role": "api",
                    "count": 1,
                    "file": "a/c.go",
                    "examples": [
                        {"line": 5, "serves": "GET /x", "chain": "C.Get > F", "hops": 1}
                    ],
                }
            ],
            "crosses_contracts": ["HttpRoute GET /x"],
            "completeness": {
                "walk": "complete over the stored links",
                "unresolved_calls_with_these_names": 2,
            },
        }
        impact = assemble_lens("r", "s", HERE, homes=HOMES, radius=radius)["impact"]
        self.assertEqual(impact["dependents"], 4)
        self.assertEqual(
            impact["groups"][0]["examples"],
            [{"line": 5, "serves": "GET /x", "chain": "C.Get > F"}],
        )
        self.assertEqual(impact["unlinked_calls"], 2)
        self.assertEqual(impact["walk"], "complete over the stored links")


class RequestPathLegTests(unittest.TestCase):
    def test_legs_come_in_call_order_with_every_handler_once(self):
        orders = {"id": "c:orders", "name": "POST /orders", "kind": "HttpRoute"}
        rows_table = {"id": "c:audit", "name": "audit", "kind": "Table"}
        handler = {"id": "h", "name": "create", "file": "b/api.py", "line": 3}
        other = {"id": "h2", "name": "create2", "file": "c/api.go", "line": 9}
        rows = [
            {
                "calls": [20, 4],
                "file": "a/x.py",
                "line": 1,
                "type": "WRITES",
                "contract": rows_table,
                "handler": None,
            },
            {
                "calls": [10, 7],
                "file": "a/x.py",
                "line": 1,
                "type": "REQUESTS",
                "contract": orders,
                "handler": other,
            },
            {
                "calls": [10, 7],
                "file": "a/x.py",
                "line": 1,
                "type": "REQUESTS",
                "contract": orders,
                "handler": handler,
            },
            {
                "calls": [10, 7],
                "file": "a/x.py",
                "line": 1,
                "type": "REQUESTS",
                "contract": orders,
                "handler": handler,
            },
        ]
        legs = path_legs(rows)
        self.assertEqual(
            [leg["contract"]["name"] for leg in legs], ["POST /orders", "audit"]
        )
        self.assertEqual([h["id"] for h in legs[0]["handlers"]], ["h", "h2"])
        self.assertEqual(legs[1]["handlers"], [])


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j, the python extra and the java grammar",
)
class StoredLensTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from deepthought.storage.graph import Neo4jConnectionManager, setup_schema
        from deepthought.analysis.engine.write_coordinator import WriteCoordinator
        from deepthought.system_view import SystemViews
        from test_components import contract_outputs

        self.manager = Neo4jConnectionManager(
            os.environ["DEEPTHOUGHT_NEO4J_URI"],
            os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
            os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
            database=os.environ.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j"),
        )
        await self.manager.connect()
        self.addAsyncCleanup(self.manager.close)
        await setup_schema(self.manager.driver, database=self.manager.database)
        self.repo = "lens-" + uuid4().hex
        self.addAsyncCleanup(self.remove)
        with tempfile.TemporaryDirectory() as directory:
            outputs = await contract_outputs(directory, self.repo)
        self.snapshot = "rev-" + uuid4().hex
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs(outputs, self.repo, snapshot_id=self.snapshot)
        self.assertTrue(written.success, written.errors)
        self.views = SystemViews(self.manager.driver, database=self.manager.database)

    async def remove(self):
        async with self.manager.driver.session(
            database=self.manager.database
        ) as session:
            await (
                await session.run(
                    "MATCH (n {repo_url:$r}) DETACH DELETE n", r=self.repo
                )
            ).consume()

    async def test_a_handler_is_coupled_to_the_clients_of_its_route(self):
        lens = await self.views.lens(
            self.repo, self.snapshot, "stats/src/main/java/s/StatsController.java", 6
        )
        self.assertEqual(lens["here"]["name"], "StatsController.latest")
        self.assertEqual(lens["here"]["component"]["name"], "stats")
        (route,) = [
            c for c in lens["coupling"] if c["contract"]["name"] == "GET /stats/latest"
        ]
        self.assertEqual(route["here"], ["handles"])
        others = {(o["name"], o["role"], o["elsewhere"]) for o in route["others"]}
        self.assertIn(("StatsReader.read", "requests", True), others)
        self.assertIn(("StatsReader.again", "requests", True), others)
        self.assertIsNone(lens["impact"])
        impact = await self.views.lens_impact(
            self.repo, self.snapshot, "stats/src/main/java/s/StatsController.java", 6
        )
        self.assertEqual(impact["qualified_name"], lens["here"]["qualified_name"])
        self.assertGreaterEqual(impact["impact"]["dependents"], 2)
        with self.assertRaises(ValueError):
            await self.views.lens(self.repo, self.snapshot, "nowhere.java", 1)

    async def test_a_request_path_follows_a_request_into_its_handler(self):
        trail = await self.views.request_path(
            self.repo, self.snapshot, "web/src/main/java/w/StatsReader.java", 5
        )
        self.assertEqual(trail["level"], "request-path")
        self.assertEqual(trail["here"]["name"], "StatsReader.read")
        (leg,) = trail["legs"]
        self.assertEqual(leg["number"], 1)
        self.assertEqual(leg["relation"], "REQUESTS")
        self.assertEqual(leg["contract"]["name"], "GET /stats/latest")
        self.assertEqual(leg["handler"]["name"], "StatsController.latest")
        self.assertFalse(leg["followed"])
        self.assertEqual(trail["left_out"], 0)
