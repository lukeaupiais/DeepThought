"""``deepthought-graph index --record-keys/--replace-snapshot``: a run that
changes an earlier snapshot into its successor in place stores the same graph
as a full write of the successor."""

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from deepthought.apps.graph_cli import read_record_keys, write_record_keys

DB = os.environ.get("DEEPTHOUGHT_NEO4J_URI")
# Enough declarations that one more is a small share of the graph.
FILES = 30


class RecordKeyFileTests(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keys.json"
            write_record_keys(
                path,
                "s1",
                {"keys": ({"a": b"\x01\x02"}, {"e1": "a"}), "content_hash": "h"},
            )
            self.assertEqual(
                read_record_keys(path, "s1"),
                {
                    "snapshot_id": "s1",
                    "content_hash": "h",
                    "nodes": {"a": b"\x01\x02"},
                    "edges": {"e1": "a"},
                },
            )
            # Another snapshot's keys, or none: nothing to replace.
            self.assertIsNone(read_record_keys(path, "s2"))
            write_record_keys(path, "s3", {})
            self.assertFalse(path.exists())
            self.assertIsNone(read_record_keys(path, "s3"))


def index(workspace, repo, *extra):
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "deepthought.apps.graph_cli",
            "index",
            str(workspace),
            "--repository-id",
            repo,
            "--tool",
            "tree-sitter",
            "--tool",
            "components",
            *extra,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        raise AssertionError(done.stderr[-2000:])
    return json.loads(done.stdout)


@unittest.skipUnless(DB, "needs a Neo4j server (DEEPTHOUGHT_NEO4J_URI)")
class InPlaceIndexTests(unittest.TestCase):
    async def query(self, text, **parameters):
        from deepthought.apps.graph_cli import connection_settings
        from deepthought.storage.graph import Neo4jConnectionManager

        async with Neo4jConnectionManager(**connection_settings()) as manager:
            async with manager.driver.session(database=manager.database) as session:
                result = await session.run(text, **parameters)
                return [dict(row) async for row in result]

    def graph(self, repo, snapshot):
        """The stored records of a snapshot, apart from their identity."""
        nodes = asyncio.run(
            self.query(
                "MATCH (n:GraphNode {repo_url:$repo,snapshot_id:$snapshot}) "
                "RETURN n.qualified_name AS name ORDER BY name",
                repo=repo,
                snapshot=snapshot,
            )
        )
        edges = asyncio.run(
            self.query(
                "MATCH (a:GraphNode {repo_url:$repo,snapshot_id:$snapshot})-[r]->"
                "(b:GraphNode {repo_url:$repo,snapshot_id:$snapshot}) "
                "RETURN a.qualified_name AS a, type(r) AS type, "
                "b.qualified_name AS b ORDER BY a, type, b",
                repo=repo,
                snapshot=snapshot,
            )
        )

        # Qualified names carry the repository id, and digests made with
        # it: compare them without either.
        def plain(name):
            return re.sub(
                r"\b[0-9a-f]{40,64}\b", "DIGEST", (name or "").replace(repo, "REPO")
            )

        return (
            sorted(plain(n["name"]) for n in nodes),
            sorted((plain(e["a"]), e["type"], plain(e["b"])) for e in edges),
        )

    def test_a_save_changes_the_earlier_snapshot_in_place(self):
        repo, fresh = "in-place-" + uuid4().hex, "full-" + uuid4().hex
        self.addCleanup(
            lambda: asyncio.run(
                self.query(
                    "MATCH (n) WHERE n.repo_url IN $repos DETACH DELETE n",
                    repos=[repo, fresh],
                )
            )
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir()
            (root / "pyproject.toml").write_text('[project]\nname = "work"\n')
            for i in range(FILES):
                (root / f"m{i}.py").write_text(
                    f"def f{i}(x):\n    return x + {i}\n\n\n"
                    f"def g{i}(y):\n    return f{i}(y)\n"
                )
            keys = Path(directory) / "keys.json"
            first = index(root, repo, "--record-keys", str(keys))
            self.assertTrue(keys.is_file())
            with (root / "m0.py").open("a") as stream:
                stream.write("\n\ndef added(z):\n    return g0(z)\n")
            second = index(
                root,
                repo,
                "--record-keys",
                str(keys),
                "--replace-snapshot",
                first["snapshot_id"],
            )
            self.assertEqual(second["replaced"], first["snapshot_id"])
            self.assertGreater(second["stats"]["nodes_updated"], 0)
            markers = asyncio.run(
                self.query(
                    "MATCH (s:AnalysisSnapshot {repo_url:$repo}) "
                    "RETURN s.snapshot_id AS id, s.status AS status",
                    repo=repo,
                )
            )
            self.assertEqual(
                markers, [{"id": second["snapshot_id"], "status": "complete"}]
            )
            full = index(root, fresh)
        self.assertEqual(
            self.graph(repo, second["snapshot_id"]),
            self.graph(fresh, full["snapshot_id"]),
        )


if __name__ == "__main__":
    unittest.main()
