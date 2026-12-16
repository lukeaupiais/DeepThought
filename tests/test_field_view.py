import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from deepthought.apps.viewer.field_view import assemble_field_path

try:
    import neo4j  # noqa: F401

    READY = True
except ImportError:
    READY = False


def component(name):
    return {
        "qualified_name": f"r::{name}",
        "name": name,
        "kind": "go_module",
        "root": name,
        "manifest": f"{name}/go.mod",
    }


PLACES = {
    "rec.Name": {
        "id": "rec.Name",
        "name": "Record.Name",
        "kind": "field",
        "file": "store/rec.go",
        "line": 4,
        "step": 0,
    },
    "msg.name": {
        "id": "msg.name",
        "name": "Message.name",
        "kind": "field",
        "file": "api/msg.go",
        "line": 9,
        "step": 1,
    },
    "t.name": {
        "id": "t.name",
        "name": "t.name",
        "kind": "column",
        "file": None,
        "line": None,
        "step": 1,
    },
}
HOMES = {
    "store/rec.go": [component("store")],
    "store/save.go": [component("store")],
    "api/msg.go": [component("api")],
    "web/view.go": [component("web")],
}


def site(place, kind, file, line=3):
    return {
        "place": place,
        "type": kind,
        "evidence_type": "resolved",
        "rule_id": "rule." + kind.lower(),
        "at": line,
        "code": {
            "id": f"{file}::f",
            "name": "f",
            "file": file,
            "line": 1,
            "kind": "Function",
        },
    }


HOPS = [
    {
        "from": "rec.Name",
        "to": "msg.name",
        "kind": "COPIES",
        "evidence_type": "resolved",
        "rule_id": "copy",
        "at": 12,
        "file": "api/convert.go",
    },
    {
        "from": "rec.Name",
        "to": "t.name",
        "kind": "STORED_AS",
        "evidence_type": "resolved",
        "rule_id": "orm",
        "at": 4,
        "file": None,
    },
]
SITES = [
    site("rec.Name", "WRITES_FIELD", "store/save.go"),
    site("t.name", "WRITES_COLUMN", "store/save.go", 7),
    site("msg.name", "READS_FIELD", "web/view.go"),
    site("msg.name", "READS_FIELD", "web/view.go", 8),
    site("msg.name", "READS_FIELD", "nowhere/x.go"),
]


class AssembleTests(unittest.TestCase):
    def test_places_hops_and_the_components_that_write_and_read_them(self):
        view = assemble_field_path("r", "s", "rec.Name", PLACES, HOPS, SITES, HOMES)
        self.assertEqual(view["level"], "field")
        datums = [b for b in view["boxes"] if b["group"] == "datum"]
        self.assertEqual([b["id"] for b in datums], ["rec.Name", "t.name", "msg.name"])
        self.assertTrue(datums[0]["start"])
        self.assertEqual(datums[0]["component"], "store")
        drawn = {(x["from"], x["reads_as"], x["to"]): x["links"] for x in view["lines"]}
        self.assertEqual(
            drawn,
            {
                ("rec.Name", "is copied to", "msg.name"): 1,
                ("rec.Name", "is stored as", "t.name"): 1,
                ("r::store", "writes", "rec.Name"): 1,
                ("r::store", "writes", "t.name"): 1,
                ("msg.name", "is read by", "r::web"): 2,
            },
        )
        # Code in no component is counted, not drawn.
        self.assertEqual(view["summary"]["links_left_out"], 1)
        self.assertTrue(view["complete"])

    def test_the_links_behind_a_line(self):
        view = assemble_field_path("r", "s", "rec.Name", PLACES, HOPS, SITES, HOMES)
        read = next(x for x in view["lines"] if x["kind"] == "READS")
        evidence = assemble_field_path(
            "r", "s", "rec.Name", PLACES, HOPS, SITES, HOMES, keep_links_of=read["id"]
        )
        self.assertEqual(evidence["level"], "inside-evidence")
        self.assertEqual([x["at"] for x in evidence["links"]], [3, 8])
        self.assertEqual(evidence["links"][0]["reads_as"], "reads")
        self.assertEqual(evidence["links"][0]["target"]["name"], "Message.name")
        copy = next(x for x in view["lines"] if x["kind"] == "COPIES")
        evidence = assemble_field_path(
            "r", "s", "rec.Name", PLACES, HOPS, SITES, HOMES, keep_links_of=copy["id"]
        )
        self.assertEqual(evidence["links"][0]["source"]["file"], "api/convert.go")
        with self.assertRaises(ValueError):
            assemble_field_path(
                "r", "s", "rec.Name", PLACES, HOPS, SITES, HOMES, keep_links_of="nope"
            )

    def test_an_unknown_start_is_refused(self):
        with self.assertRaises(ValueError):
            assemble_field_path("r", "s", "missing", PLACES, HOPS, SITES, HOMES)


@unittest.skipUnless(
    READY
    and os.environ.get("DEEPTHOUGHT_NEO4J_URI")
    and os.environ.get("DEEPTHOUGHT_NEO4J_PASSWORD"),
    "needs Neo4j",
)
class StoredFieldPathTests(unittest.IsolatedAsyncioTestCase):
    """A record type stored in a column and copied into a message type, read
    in another component: the walk follows the copy, the column mapping and
    both directions from the column."""

    async def asyncSetUp(self):
        from neo4j import AsyncGraphDatabase

        from deepthought.apps.viewer.system_view import SystemViews

        self.driver = AsyncGraphDatabase.driver(
            os.environ["DEEPTHOUGHT_NEO4J_URI"],
            auth=(
                os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
                os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
            ),
        )
        self.addAsyncCleanup(self.driver.close)
        self.repo = "field-" + uuid4().hex
        self.snapshot = "rev-1"
        self.addAsyncCleanup(self.remove)
        await self.driver.execute_query(
            """
            WITH $repo AS repo, $snap AS snap
            CREATE (:AnalysisSnapshot {repo_url: repo, snapshot_id: snap, status: 'complete'})
            CREATE (store:Component:GraphNode {repo_url: repo, snapshot_id: snap, qualified_name: 'c::store',
                    name: 'store', kind: 'go_module', root: 'store'})
            CREATE (web:Component:GraphNode {repo_url: repo, snapshot_id: snap, qualified_name: 'c::web',
                    name: 'web', kind: 'go_module', root: 'web'})
            CREATE (f1:File:GraphNode {repo_url: repo, snapshot_id: snap, file_path: 'store/rec.go', path: 'store/rec.go'})-[:PART_OF]->(store)
            CREATE (f2:File:GraphNode {repo_url: repo, snapshot_id: snap, file_path: 'web/view.go', path: 'web/view.go'})-[:PART_OF]->(web)
            CREATE (rec:Symbol:GraphNode:Struct {repo_url: repo, snapshot_id: snap, qualified_name: 'store.Record',
                    name: 'Record', file_path: 'store/rec.go', start_line: 3})
            CREATE (name:Symbol:GraphNode:Field {repo_url: repo, snapshot_id: snap, qualified_name: 'store.Record.Name',
                    name: 'Record.Name', file_path: 'store/rec.go', start_line: 4})
            CREATE (view:Symbol:GraphNode:Struct {repo_url: repo, snapshot_id: snap, qualified_name: 'web.View',
                    name: 'View', file_path: 'web/view.go', start_line: 2})
            CREATE (title:Symbol:GraphNode:Field {repo_url: repo, snapshot_id: snap, qualified_name: 'web.View.Title',
                    name: 'View.Title', file_path: 'web/view.go', start_line: 3})
            CREATE (show:Symbol:GraphNode:Function {repo_url: repo, snapshot_id: snap, qualified_name: 'web.show',
                    name: 'show', file_path: 'web/view.go', start_line: 8})
            CREATE (table:Contract:GraphNode:DbTable {repo_url: repo, snapshot_id: snap, qualified_name: 't::records',
                    name: 'records', file_path: 'store/rec.go', line: 3})
            CREATE (column:Contract:GraphNode:DbColumn {repo_url: repo, snapshot_id: snap, qualified_name: 't::records::name',
                    name: 'records.name'})
            CREATE (rec)-[:CONTAINS]->(name), (view)-[:CONTAINS]->(title), (table)-[:HAS_COLUMN]->(column)
            CREATE (rec)-[:MAPS_COLUMN {field: 'Name', evidence_type: 'resolved', rule_id: 'orm', line: 4}]->(column)
            CREATE (name)-[:COPIES_FIELD {evidence_type: 'resolved', rule_id: 'copy', line: 9, file_path: 'web/view.go'}]->(title)
            CREATE (show)-[:READS_FIELD {evidence_type: 'resolved', rule_id: 'read', line: 10}]->(title)
            """,
            repo=self.repo,
            snap=self.snapshot,
        )
        self.views = SystemViews(self.driver)

    async def remove(self):
        await self.driver.execute_query(
            "MATCH (n {repo_url: $repo}) DETACH DELETE n", repo=self.repo
        )

    async def test_the_path_from_a_column(self):
        view = await self.views.field_path(self.repo, self.snapshot, "t::records::name")
        steps = {b["id"]: b.get("step") for b in view["boxes"] if b["group"] == "datum"}
        self.assertEqual(
            steps, {"t::records::name": 0, "store.Record.Name": 1, "web.View.Title": 2}
        )
        drawn = {(x["from"], x["kind"], x["to"]) for x in view["lines"]}
        self.assertEqual(
            drawn,
            {
                ("store.Record.Name", "STORED_AS", "t::records::name"),
                ("store.Record.Name", "COPIES", "web.View.Title"),
                ("web.View.Title", "READS", "c::web"),
            },
        )
        column = next(b for b in view["boxes"] if b["id"] == "t::records::name")
        self.assertEqual(column["component"], "store")
        read = next(x for x in view["lines"] if x["kind"] == "READS")
        evidence = await self.views.field_path(
            self.repo, self.snapshot, "t::records::name", line=read["id"]
        )
        self.assertEqual(evidence["links"][0]["at"], 10)
        with self.assertRaises(ValueError):
            await self.views.field_path(self.repo, self.snapshot, "web.show")


if __name__ == "__main__":
    unittest.main()
