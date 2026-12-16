"""Changing a stored snapshot into its successor in place (only the records
that changed are written) stores the same graph as a full write."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from deepthought.evaluation.neo4j import prepare_neo4j
from deepthought.storage.graph import writer
from deepthought.storage.graph.writer import GraphWriter

from test_neo4j_evaluation import DB, PACK, SOURCE

CHANGED = """

def added_later(value):
    return value
"""


@unittest.skipUnless(DB, "needs a Neo4j server (DEEPTHOUGHT_NEO4J_URI)")
class IncrementalWriteTests(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        environ = patch.dict(
            os.environ,
            {
                "DEEPTHOUGHT_CACHE": self.cache.name,
                "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "1",
            },
        )
        environ.start()
        self.addCleanup(environ.stop)
        # These graphs are tiny: any change is a large share of them.
        share = patch.object(writer, "REPLACE_SHARE", 1.0)
        share.start()
        self.addCleanup(share.stop)
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work, True)
        self.before = self.scenario("before", "")
        self.after = self.scenario("after", CHANGED)
        self.addCleanup(lambda: asyncio.run(self.query("MATCH (n) DETACH DELETE n")))

    def scenario(self, name, appended):
        source = self.work / name
        shutil.copytree(SOURCE, source)
        with open(source / "cases.py", "a") as stream:
            stream.write(appended)
        pack = json.loads(PACK.read_text())
        pack["source"]["files"] = {
            path: sha256((source / path).read_bytes()).hexdigest()
            for path in pack["source"]["files"]
        }
        path = self.work / f"{name}.json"
        path.write_text(json.dumps(pack))
        return path, source

    async def query(self, text, **parameters):
        from deepthought.apps.graph_cli import connection_settings
        from deepthought.storage.graph import Neo4jConnectionManager

        async with Neo4jConnectionManager(**connection_settings()) as manager:
            async with manager.driver.session(database=manager.database) as session:
                result = await session.run(text, **parameters)
                return [dict(row) async for row in result]

    def snapshots(self):
        return asyncio.run(
            self.query(
                "MATCH (s:AnalysisSnapshot) RETURN s.snapshot_id AS id, "
                "s.status AS status ORDER BY id"
            )
        )

    def full(self):
        """The successor written in full into an empty database."""
        asyncio.run(self.query("MATCH (n) DETACH DELETE n"))
        with patch.dict(os.environ, {"DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "0"}):
            return prepare_neo4j(*self.after)["neo4j"]

    def test_a_successor_is_written_by_changing_the_stored_snapshot(self):
        first = prepare_neo4j(*self.before)["neo4j"]
        replace = GraphWriter.replace
        written = []

        async def spied(writer, *args, **kwargs):
            stats = await replace(writer, *args, **kwargs)
            written.append(stats)
            return stats

        with patch.object(GraphWriter, "replace", spied):
            changed = prepare_neo4j(*self.after)["neo4j"]
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0].errors, [])
        # Only the changed file's records were written; the rest were kept.
        self.assertGreater(written[0].nodes_updated, written[0].nodes_created)
        self.assertNotEqual(changed["snapshot_id"], first["snapshot_id"])
        self.assertEqual(
            self.snapshots(), [{"id": changed["snapshot_id"], "status": "complete"}]
        )
        full = self.full()
        for key in ("snapshot_id", "content_hash", "nodes", "relationships"):
            self.assertEqual(changed[key], full[key])

    def test_trusted_reads_back_only_the_written_records(self):
        from deepthought.evaluation import neo4j as evaluation_neo4j
        from deepthought.evaluation import readback

        prepare_neo4j(*self.before)
        with (
            patch.dict(os.environ, {evaluation_neo4j.TRUST_VERIFIED_VARIABLE: "1"}),
            patch.object(readback, "read_digests") as read,
        ):
            changed = prepare_neo4j(*self.after)["neo4j"]
        read.assert_not_called()
        verified = asyncio.run(
            self.query("MATCH (s:AnalysisSnapshot) RETURN s.verified_content_hash AS v")
        )
        self.assertEqual(verified, [{"v": changed["content_hash"]}])
        self.assertEqual(changed["content_hash"], self.full()["content_hash"])

    def test_a_changed_written_record_is_caught_when_trusted(self):
        from deepthought.evaluation import neo4j as evaluation_neo4j

        prepare_neo4j(*self.before)
        verify = evaluation_neo4j._verify_changed

        async def corrupted(driver, database, scope, changed):
            await self.query(
                "MATCH (n:GraphNode {snapshot_id:$snapshot}) "
                "WHERE n.qualified_name IN $names SET n.name='corrupted'",
                snapshot=scope["snapshot_id"],
                names=list(changed["nodes"]),
            )
            await verify(driver, database, scope, changed)

        with (
            patch.dict(os.environ, {evaluation_neo4j.TRUST_VERIFIED_VARIABLE: "1"}),
            patch.object(evaluation_neo4j, "_verify_changed", corrupted),
            self.assertRaisesRegex(ValueError, "node readback differs"),
        ):
            prepare_neo4j(*self.after)

    def test_stale_kept_records_fall_back_to_a_full_write(self):
        prepare_neo4j(*self.before)
        # Something else changed the stored graph after its records were kept.
        asyncio.run(
            self.query(
                "MATCH (n:GraphNode) WITH n LIMIT 1 "
                "CREATE (n)-[:ADDED_ELSEWHERE]->(:GraphNode {repo_url:n.repo_url,"
                "snapshot_id:n.snapshot_id,qualified_name:'elsewhere'})"
            )
        )
        changed = prepare_neo4j(*self.after)["neo4j"]
        self.assertEqual(
            self.snapshots(), [{"id": changed["snapshot_id"], "status": "complete"}]
        )
        self.assertEqual(changed["content_hash"], self.full()["content_hash"])

    def test_a_large_change_is_written_in_full(self):
        prepare_neo4j(*self.before)
        with patch.object(writer, "REPLACE_SHARE", 0):
            changed = prepare_neo4j(*self.after)["neo4j"]
        self.assertEqual(
            self.snapshots(), [{"id": changed["snapshot_id"], "status": "complete"}]
        )
        self.assertEqual(changed["content_hash"], self.full()["content_hash"])

    def test_an_interrupted_replacement_is_cleared(self):
        prepare_neo4j(*self.before)

        async def interrupted(*args, **kwargs):
            raise KeyboardInterrupt

        # Stopped mid-way and its clean-up never ran (the process was killed).
        with (
            patch.object(writer.GraphWriter, "_write_nodes", interrupted),
            patch.object(writer.GraphWriter, "_abandon", interrupted),
            patch.object(writer.GraphWriter, "_clear", self.keep_clear()),
            self.assertRaises(KeyboardInterrupt),
        ):
            prepare_neo4j(*self.after)
        changed = prepare_neo4j(*self.after)["neo4j"]
        self.assertEqual(
            self.snapshots(), [{"id": changed["snapshot_id"], "status": "complete"}]
        )
        self.assertEqual(changed["content_hash"], self.full()["content_hash"])

    def keep_clear(self):
        clear = writer.GraphWriter._clear

        async def only_new(self, session, scope, token, clearing=None):
            if clearing is None:
                await clear(self, session, scope, token)

        return only_new

    def test_without_kept_records_another_snapshot_is_refused(self):
        with patch.dict(os.environ, {"DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "0"}):
            prepare_neo4j(*self.before)
        with self.assertRaisesRegex(ValueError, "dedicated repository/snapshot"):
            prepare_neo4j(*self.after)


if __name__ == "__main__":
    unittest.main()
