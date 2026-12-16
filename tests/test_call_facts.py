"""Adding call facts to a stored snapshot equals indexing it with them."""

import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from test_incremental import run_module

READY = all(
    importlib.util.find_spec(name)
    for name in ("neo4j", "tree_sitter", "tree_sitter_python")
) and os.environ.get("DEEPTHOUGHT_NEO4J_URI")

SOURCES = {
    "app.py": (
        "def load(key):\n    return key\n\n\n"
        "def allowed(user):\n    return bool(user)\n\n\n"
        "def view(user, key):\n"
        "    if not allowed(user):\n        raise PermissionError(user)\n"
        "    item = load(key)\n    if item is None:\n        return None\n"
        "    return item\n"
    ),
    "other.py": (
        "def find(name):\n    return name or None\n\n\n"
        "def show(name):\n    found = find(name)\n    if found is None:\n"
        "        raise KeyError(name)\n    return found\n"
    ),
}

_LINKS = """
MATCH (a {repo_url: $repo})-[r:CALLS]->(b)
WHERE r.call_id IS NOT NULL
RETURN r.call_id AS id, properties(r) AS props,
       coalesce(a.file_path, a.path) AS file
"""

_STRIP = """
MATCH ({repo_url: $repo})-[r:CALLS]->()
WHERE r.call_id IS NOT NULL
SET r.result_use = null, r.decides = null, r.forwards = null,
    r.value_from = null, r.receiver_from = null, r.caught = null,
    r.runs_in = null, r.catch_handling = null
"""


async def _run(query, repo):
    from neo4j import AsyncGraphDatabase

    driver = AsyncGraphDatabase.driver(
        os.environ["DEEPTHOUGHT_NEO4J_URI"],
        auth=(
            os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
            os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
        ),
    )
    try:
        async with driver.session(
            database=os.environ.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j")
        ) as session:
            result = await session.run(query, repo=repo)
            return [record.data() async for record in result]
    finally:
        await driver.close()


@unittest.skipUnless(
    READY, "Explicit isolated Neo4j settings and neo4j, python extras required"
)
class AddCallFactsTests(unittest.TestCase):
    def test_added_facts_equal_the_indexed_ones(self):
        repo = "https://github.com/deepthought-call-facts/" + uuid4().hex
        self.addCleanup(
            lambda: asyncio.run(
                _run("MATCH (n {repo_url:$repo}) DETACH DELETE n", repo)
            )
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in SOURCES.items():
                (root / name).write_text(text)
            scope = ["--repository-id", repo]
            indexed = run_module(
                "deepthought.apps.graph_cli",
                "index",
                str(root),
                *scope,
                "--language",
                "python",
            )
            self.assertEqual(indexed.returncode, 0, indexed.stderr)
            snapshot = json.loads(indexed.stdout)["snapshot_id"]
            rows = asyncio.run(_run(_LINKS, repo))
            before = {r["id"]: r["props"] for r in rows}
            files = {r["id"]: r["file"] for r in rows}
            self.assertIn("answer:stops", {p.get("decides") for p in before.values()})
            self.assertIn("failure:stops", {p.get("decides") for p in before.values()})
            asyncio.run(_run(_STRIP, repo))
            stripped = {r["id"]: r["props"] for r in asyncio.run(_run(_LINKS, repo))}
            self.assertNotEqual(stripped, before)

            added = run_module(
                "deepthought.apps.graph_cli",
                "add-call-facts",
                str(root),
                *scope,
                "--snapshot",
                snapshot,
            )
            self.assertEqual(added.returncode, 0, added.stderr)
            report = json.loads(added.stdout)
            self.assertEqual(report["files_left_as_they_were"], 0)
            self.assertEqual(report["links_not_matched"], 0)
            self.assertEqual(report["links_written"], len(before))
            after = {r["id"]: r["props"] for r in asyncio.run(_run(_LINKS, repo))}
            self.assertEqual(after, before)

            # A file whose bytes differ from the snapshot's is left as it is.
            (root / "app.py").write_text(SOURCES["app.py"] + "\n# edited\n")
            asyncio.run(_run(_STRIP, repo))
            again = json.loads(
                run_module(
                    "deepthought.apps.graph_cli",
                    "add-call-facts",
                    str(root),
                    *scope,
                    "--snapshot",
                    snapshot,
                ).stdout
            )
            self.assertEqual(again["files_left_as_they_were"], 1)
            self.assertEqual(again["first_files_left"], ["app.py"])
            after = {r["id"]: r["props"] for r in asyncio.run(_run(_LINKS, repo))}
            self.assertEqual(
                {i for i, p in after.items() if p.get("decides")},
                {
                    i
                    for i, p in before.items()
                    if p.get("decides") and files[i] == "other.py"
                },
            )


if __name__ == "__main__":
    unittest.main()
