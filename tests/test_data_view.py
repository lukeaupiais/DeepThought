import os
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from deepthought.apps.viewer.data_view import assemble_data_map

try:
    import neo4j  # noqa: F401
    import tree_sitter_java  # noqa: F401

    READY = True
except ImportError:
    READY = False


def component(name, kind="go_module"):
    return {
        "qualified_name": f"r::{name}",
        "name": name,
        "kind": kind,
        "root": name,
        "manifest": f"{name}/go.mod",
    }


def link(kind, file, contract, owner=None, evidence="resolved"):
    return {
        "type": kind,
        "properties": {"evidence_type": evidence, "rule_id": "rule." + kind.lower()},
        "source": {"id": f"{file}::f", "file": file, "name": "f", "line": 3},
        "contract": {
            "id": contract[0],
            "name": contract[0],
            "kind": contract[1],
            "owner": owner,
        },
    }


ORDERS = ("orders", "Table")
TOPIC = ("order-created", "MessageDestination")
HOMES = {
    "orders/w.go": [component("orders")],
    "billing/r.go": [component("billing")],
}
LINKS = [
    link("WRITES", "orders/w.go", ORDERS),
    link(
        "READS_COLUMN",
        "billing/r.go",
        ("orders.total", "Column"),
        owner={"id": "orders", "name": "orders", "kind": "Table"},
    ),
    link("PUBLISHES", "orders/w.go", TOPIC, evidence="pattern_matched"),
    link("CONSUMES", "nowhere/x.go", TOPIC),
    link("SOMETHING_ELSE", "orders/w.go", ORDERS),
]


class DataMapTests(unittest.TestCase):
    def test_lines_follow_the_data_and_columns_fold_into_tables(self):
        view = assemble_data_map("r", "s", LINKS, HOMES)
        self.assertEqual(view["level"], "data")
        drawn = {(x["kind"], x["from"], x["to"]) for x in view["lines"]}
        self.assertEqual(
            drawn,
            {
                ("WRITES", "r::orders", "orders"),
                ("READS", "orders", "r::billing"),
                ("PUBLISHES", "r::orders", "order-created"),
            },
        )
        boxes = {b["id"]: b for b in view["boxes"]}
        self.assertTrue(boxes["orders"]["shared"])
        self.assertEqual(boxes["orders"]["components"], 2)
        self.assertFalse(boxes["order-created"]["shared"])
        self.assertEqual(boxes["r::orders"]["open"], {"component": "r::orders"})
        self.assertNotIn("orders.total", boxes)
        # Code in no component, and relationships that carry no data, are left out.
        self.assertEqual(view["summary"]["links_left_out"], 2)
        self.assertEqual(view["summary"]["shared_contracts"], 1)

    def test_a_line_gives_its_links_read_from_the_code(self):
        view = assemble_data_map("r", "s", LINKS, HOMES)
        read = next(x for x in view["lines"] if x["kind"] == "READS")
        evidence = assemble_data_map("r", "s", LINKS, HOMES, keep_links_of=read["id"])
        self.assertEqual(evidence["level"], "inside-evidence")
        (only,) = evidence["links"]
        self.assertEqual(only["reads_as"], "reads")
        self.assertEqual(only["source"]["file"], "billing/r.go")
        self.assertEqual(only["target"]["name"], "orders.total")
        with self.assertRaises(ValueError):
            assemble_data_map("r", "s", LINKS, HOMES, keep_links_of="no-such-line")


class FoldTests(unittest.TestCase):
    def test_many_unshared_contracts_of_one_component_fold_into_one_box(self):
        from deepthought.apps.viewer.data_view import FOLD_OVER

        tables = [(f"t{i}", "Table") for i in range(FOLD_OVER + 2)]
        links = [link("WRITES", "orders/w.go", t) for t in tables]
        links += [link("READS", "billing/r.go", tables[0])]
        view = assemble_data_map("r", "s", links, HOMES)
        boxes = {b["id"]: b for b in view["boxes"]}
        # t0 is shared with billing, so it stays; the other tables fold.
        self.assertIn("t0", boxes)
        folded = [b for b in view["boxes"] if b["id"].startswith("fold:")]
        self.assertEqual(len(folded), 1)
        self.assertEqual(folded[0]["contracts"], FOLD_OVER + 1)
        self.assertEqual(folded[0]["name"], "only orders uses")
        line = next(x for x in view["lines"] if x["to"] == folded[0]["id"])
        self.assertEqual(line["links"], FOLD_OVER + 1)
        self.assertEqual(len(line["contracts"]), FOLD_OVER + 1)
        evidence = assemble_data_map("r", "s", links, HOMES, keep_links_of=line["id"])
        self.assertEqual(len(evidence["links"]), FOLD_OVER + 1)

    def test_a_few_unshared_contracts_stay_apart(self):
        links = [link("WRITES", "orders/w.go", (f"t{i}", "Table")) for i in range(3)]
        view = assemble_data_map("r", "s", links, HOMES)
        self.assertFalse([b for b in view["boxes"] if b["id"].startswith("fold:")])


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j, the python extra and the java grammar",
)
class StoredDataMapTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from deepthought.storage.graph import Neo4jConnectionManager, setup_schema
        from deepthought.analysis.engine.write_coordinator import WriteCoordinator
        from deepthought.apps.viewer.system_view import SystemViews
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
        self.repo = "data-" + uuid4().hex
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

    async def test_a_route_is_requested_by_one_component_and_handled_by_another(self):
        view = await self.views.data_map(self.repo, self.snapshot)
        names = {b["id"]: b["name"] for b in view["boxes"]}
        drawn = {(x["kind"], names[x["from"]], names[x["to"]]) for x in view["lines"]}
        self.assertIn(("REQUESTS", "web", "GET /stats/latest"), drawn)
        self.assertIn(("HANDLES", "GET /stats/latest", "stats"), drawn)
        route = next(b for b in view["boxes"] if b["name"] == "GET /stats/latest")
        self.assertTrue(route["shared"])
        handles = next(
            x
            for x in view["lines"]
            if x["kind"] == "HANDLES" and x["from"] == route["id"]
        )
        evidence = await self.views.data_map(
            self.repo, self.snapshot, line=handles["id"]
        )
        self.assertTrue(evidence["links"])
        self.assertEqual(evidence["links"][0]["reads_as"], "handles")
        self.assertIn("StatsController", evidence["links"][0]["source"]["file"])
