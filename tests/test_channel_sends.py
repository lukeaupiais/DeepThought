"""Adding Go channel sends to a stored snapshot as field writes."""

import asyncio
import importlib.util
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from deepthought.analysis.engine.post_processing.channel_sends import (
    add_channel_sends,
    read_sends,
)

READY = all(
    importlib.util.find_spec(name)
    for name in ("neo4j", "tree_sitter", "tree_sitter_go")
) and os.environ.get("DEEPTHOUGHT_NEO4J_URI")

SOURCE = (
    "package hub\n\n"
    "type Hub struct{ queue chan int }\n\n"
    "func (h *Hub) Put(v int) {\n"
    "\th.queue <- v\n"
    "}\n\n"
    "func (h *Hub) Both(v int) int {\n"
    "\th.queue <- v\n"
    "\treturn len(h.queue)\n"
    "}\n"
)

_SETUP = """
CREATE (:AnalysisSnapshot {repo_url: $repo, snapshot_id: 's1'})
CREATE (:File {repo_url: $repo, snapshot_id: 's1', path: 'hub.go', language: 'go',
               file_sha256: $digest})
CREATE (f:Field {repo_url: $repo, snapshot_id: 's1', name: 'Hub.queue',
                 file_path: 'hub.go'})
CREATE (p:Symbol {repo_url: $repo, snapshot_id: 's1', name: 'Hub.Put', file_path: 'hub.go'})
CREATE (b:Symbol {repo_url: $repo, snapshot_id: 's1', name: 'Hub.Both', file_path: 'hub.go'})
CREATE (p)-[:READS_FIELD {file_path: 'hub.go', line: 6, column: 3, sites: 1}]->(f)
CREATE (b)-[:READS_FIELD {file_path: 'hub.go', line: 10, column: 3, sites: 2,
                          lines: [10, 11]}]->(f)
"""

_LINKS = """
MATCH (s {repo_url: $repo})-[r:READS_FIELD|WRITES_FIELD]->(f:Field)
RETURN s.name AS source, type(r) AS kind, r.line AS line ORDER BY source, kind
"""


class ChannelSendsTest(unittest.TestCase):
    def test_sends_are_read_from_go_source(self):
        self.assertEqual(
            read_sends("hub.go", SOURCE.encode()), [(6, "queue"), (10, "queue")]
        )

    @unittest.skipUnless(READY, "Set DEEPTHOUGHT_NEO4J_URI and install the Go grammar")
    def test_a_send_becomes_a_write_and_its_only_read_goes(self):
        from neo4j import AsyncGraphDatabase

        async def run():
            repo = "sends-" + uuid4().hex
            driver = AsyncGraphDatabase.driver(
                os.environ["DEEPTHOUGHT_NEO4J_URI"],
                auth=(
                    os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
                    os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
                ),
            )
            try:
                with tempfile.TemporaryDirectory() as scratch:
                    (Path(scratch) / "hub.go").write_text(SOURCE)
                    async with driver.session() as session:
                        await (
                            await session.run(
                                _SETUP,
                                repo=repo,
                                digest=sha256(SOURCE.encode()).hexdigest(),
                            )
                        ).consume()
                    report = await add_channel_sends(driver, repo, "s1", scratch)
                    async with driver.session() as session:
                        result = await session.run(_LINKS, repo=repo)
                        links = [tuple(r.values()) async for r in result]
                    async with driver.session() as session:
                        await (
                            await session.run(
                                "MATCH (n {repo_url: $repo}) DETACH DELETE n", repo=repo
                            )
                        ).consume()
                return report, links
            finally:
                await driver.close()

        report, links = asyncio.run(run())
        self.assertEqual(report["writes_added"], 2)
        self.assertEqual(report["reads_removed"], 1)
        self.assertEqual(
            links,
            [
                ("Hub.Both", "READS_FIELD", 10),
                ("Hub.Both", "WRITES_FIELD", 10),
                ("Hub.Put", "WRITES_FIELD", 6),
            ],
        )
