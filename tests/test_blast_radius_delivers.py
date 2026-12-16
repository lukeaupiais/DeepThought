"""DELIVERS: the other methods of a class that subscribes to a destination
get what it receives. A method that only branches on a message it is handed
(a wire value's consumer) holds no subscription its class hands out."""

import asyncio
import os
import unittest
from uuid import uuid4

from deepthought.query import blast_radius as B

_SETUP = """
CREATE (o:Symbol:Struct {repo_url: $repo, snapshot_id: 's1', qualified_name: 'App', name: 'App'})
CREATE (sub:Symbol:Method {repo_url: $repo, snapshot_id: 's1', qualified_name: 'App.listen', name: 'App.listen'})
CREATE (check:Symbol:Method {repo_url: $repo, snapshot_id: 's1', qualified_name: 'App.check', name: 'App.check'})
CREATE (other:Symbol:Method {repo_url: $repo, snapshot_id: 's1', qualified_name: 'App.other', name: 'App.other'})
CREATE (o)-[:CONTAINS]->(sub), (o)-[:CONTAINS]->(check), (o)-[:CONTAINS]->(other)
CREATE (bus:MessageDestination:Contract {repo_url: $repo, snapshot_id: 's1', qualified_name: 'redis chan:a', protocol: 'redis'})
CREATE (wire:MessageDestination:Contract {repo_url: $repo, snapshot_id: 's1', qualified_name: 'wire-value kind=post', protocol: 'wire-value'})
CREATE (sub)-[:CONSUMES]->(bus)
CREATE (check)-[:CONSUMES]->(wire)
"""


@unittest.skipUnless(
    os.environ.get("DEEPTHOUGHT_NEO4J_URI"), "Set DEEPTHOUGHT_NEO4J_URI"
)
class DeliversTest(unittest.TestCase):
    def delivered(self, start):
        from neo4j import AsyncGraphDatabase

        async def run():
            repo = "delivers-" + uuid4().hex
            driver = AsyncGraphDatabase.driver(
                os.environ["DEEPTHOUGHT_NEO4J_URI"],
                auth=(
                    os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
                    os.environ.get("DEEPTHOUGHT_NEO4J_PASSWORD", ""),
                ),
            )
            try:
                async with driver.session() as session:
                    await (await session.run(_SETUP, repo=repo)).consume()
                    ids = await session.run(
                        "MATCH (n {repo_url: $repo, qualified_name: $name}) "
                        "RETURN elementId(n) AS id",
                        repo=repo,
                        name=start,
                    )
                    frontier = [r["id"] async for r in ids]
                    rows = await session.run(
                        B._STEP,
                        frontier=frontier,
                        seen=frontier,
                        repo_url=repo,
                        snapshot_id="s1",
                        contract_kinds=list(B._CONTRACT_KINDS),
                        literal_rule=B.LITERAL_VALUE,
                    )
                    found = sorted(
                        [
                            r["node"]["qualified_name"]
                            async for r in rows
                            if r["type"] == B.DELIVERS
                        ]
                    )
                    await (
                        await session.run(
                            "MATCH (n {repo_url: $repo}) DETACH DELETE n", repo=repo
                        )
                    ).consume()
                return found
            finally:
                await driver.close()

        return asyncio.run(run())

    def test_a_subscriber_hands_its_class_what_it_receives(self):
        self.assertEqual(self.delivered("App.listen"), ["App.check", "App.other"])

    def test_a_method_branching_on_a_handed_message_does_not(self):
        self.assertEqual(self.delivered("App.check"), [])
