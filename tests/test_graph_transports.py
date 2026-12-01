"""Actual CLI and optional MCP stdio journeys on an explicitly isolated Neo4j.

Tests use the public owned declaration fixture and clean only their unique repo.
Raw-Cypher acceptance requires no unrelated snapshots in the test database; run
these tests serially before populating a public-agent evaluation snapshot.
"""

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import deepthought


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "evals/fixtures/tree_sitter_declarations"
PACK = ROOT / "evals/scenarios/tree_sitter/declarations.json"
DRIVER_AVAILABLE = all(
    importlib.util.find_spec(name) is not None
    for name in ("neo4j", "tree_sitter", "tree_sitter_python")
)
NEO4J_ENABLED = bool(os.environ.get("DEEPTHOUGHT_NEO4J_URI"))
MCP_AVAILABLE = importlib.util.find_spec("mcp") is not None


@unittest.skipUnless(
    NEO4J_ENABLED and DRIVER_AVAILABLE,
    "Explicit isolated Neo4j and Python parser extras required",
)
class GraphTransportIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.repo = "https://github.com/deepthought-transport/" + uuid4().hex
        self.env = dict(os.environ)
        # Exercise source modules during development and installed modules during
        # installed acceptance; never import a different checkout into a child.
        package_parent = Path(deepthought.__file__).resolve().parent.parent
        if package_parent.name == "src":
            self.env["PYTHONPATH"] = str(package_parent)
        else:
            self.env.pop("PYTHONPATH", None)
        self.env.pop("DEEPTHOUGHT_ALLOW_DATABASE_SCOPE_CYPHER", None)
        self.expected = [
            row
            for row in json.loads(PACK.read_text())["expected"]
            if row["file"] == "cases.py"
        ]
        self.addCleanup(lambda: asyncio.run(self.cleanup_repo()))
        imported = self.command(
            "index",
            str(SOURCE),
            "--repository-id",
            self.repo,
            "--language",
            "python",
            "--include",
            "cases.py",
        )
        self.assertTrue(imported["success"], imported.get("errors"))
        self.snapshot = imported["snapshot_id"]
        self.assertIsInstance(self.snapshot, str)
        self.assertTrue(self.snapshot)

    async def cleanup_repo(self):
        from neo4j import AsyncGraphDatabase

        driver = AsyncGraphDatabase.driver(
            self.env["DEEPTHOUGHT_NEO4J_URI"],
            auth=(
                self.env.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
                self.env["DEEPTHOUGHT_NEO4J_PASSWORD"],
            ),
        )
        try:
            async with driver.session(
                database=self.env.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j")
            ) as session:
                result = await session.run(
                    "MATCH (n {repo_url:$repo}) DETACH DELETE n", repo=self.repo
                )
                await result.consume()
        finally:
            await driver.close()

    def command(self, *arguments, expected_exit=0):
        result = subprocess.run(
            [sys.executable, "-m", "deepthought.graph_cli", *arguments],
            env=self.env,
            cwd=SOURCE,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, expected_exit, result.stderr)
        if expected_exit:
            self.assertFalse(result.stdout)
            return result.stderr
        return json.loads(result.stdout)

    def scope_args(self):
        return ["--repository-id", self.repo, "--snapshot", self.snapshot]

    def assert_declarations(self, result):
        claims = [
            {
                "file": row["element"]["file_path"],
                "symbol": row["element"]["name"],
                "kind": row["element"]["kind"],
                "line": row["element"]["start_line"],
            }
            for row in result["items"]
        ]
        self.assertCountEqual(claims, self.expected)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["repo_url"], self.repo)
        self.assertEqual(result["snapshot_id"], self.snapshot)

    def defines_edge(self, context):
        """The File -> DEFINES -> Reader.parse edge returned with the context."""
        rows = [
            row
            for row in context["relationships"]
            if row["relationship"]["type"] == "DEFINES"
            and row["target"]["properties"]["name"] == "Reader.parse"
        ]
        self.assertEqual(len(rows), 1)
        return {
            "edge_id": rows[0]["relationship"]["edge_id"],
            "target_qname": rows[0]["target"]["properties"]["qualified_name"],
        }

    def assert_explained_defines(self, explained):
        self.assertEqual(explained["returned"], 1)
        item = explained["items"][0]
        self.assertEqual(item["type"], "DEFINES")
        self.assertEqual(
            item["location"], {"file": "cases.py", "line": 11, "column": None}
        )
        self.assertEqual(item["evidence"]["evidence_type"], "resolved")
        self.assertEqual(
            item["evidence"]["rule_id"], "tree-sitter.file-defines-declaration"
        )
        self.assertEqual(item["evidence"]["rule_status"], "registered")
        self.assertTrue(
            item["statement"].startswith(
                "DEFINES from cases.py to Reader.parse at cases.py:11."
            )
        )

    def assert_described(self, described):
        self.assertEqual(
            (described["repo_url"], described["snapshot_id"], described["scope"]),
            (self.repo, self.snapshot, "repository_snapshot"),
        )
        self.assertIn("definitions", described["capabilities"])
        self.assertIn("analysis_status", described)
        (item,) = described["items"]
        self.assertEqual(
            sorted(item),
            ["commits", "completed_at", "content_hash", "coverage", "tool_name"],
        )
        # The fixture's one Python file has no call or import. The contract
        # families come from service-contracts, which index runs by default:
        # its parser rules read Python, so none is linked by a compiler.
        coverage = [
            (c["family"], c.get("protocol"), c["language"], c["status"])
            for c in item["coverage"]
        ]
        self.assertEqual(
            [row for row in coverage if row[1] is None],
            [
                ("CALLS", None, "python", "no_sites"),
                ("IMPORTS", None, "python", "no_sites"),
            ],
        )
        self.assertIn(("HANDLES", "http", "python", "not_linked"), coverage)
        self.assertTrue(item["content_hash"])

    def test_cli_index_search_context_structure_and_cypher(self):
        selected = self.command("search", *self.scope_args(), "--query", "")
        self.assert_declarations(selected)
        context = self.command(
            "context", *self.scope_args(), "--file", "cases.py", "--line", "11"
        )
        self.assertEqual(context["items"][0]["element"]["name"], "Reader.parse")
        self.assertTrue(context["relationships"])
        structure = self.command("structure", *self.scope_args(), "--file", "cases.py")
        self.assertEqual(structure["returned"], 1)
        message = self.command(
            "cypher",
            *self.scope_args(),
            "--query",
            "RETURN $message AS value",
            "--parameters",
            '{"message":"transport-check"}',
            "--allow-database-scope",
        )
        self.assertEqual(message["items"], [{"value": "transport-check"}])
        # Only the answer; the snapshot's facts are read once, below.
        self.assertEqual(sorted(message), ["items", "returned", "status", "truncated"])
        self.assert_described(self.command("snapshot", *self.scope_args()))
        graph_map = self.command("map")["map"]
        self.assertIn("snapshot_id: " + self.snapshot, graph_map)
        self.assertIn("None extracted: DbTable, GraphqlField", graph_map)
        denied = self.command(
            "cypher",
            *self.scope_args(),
            "--query",
            "CREATE (n:UnexpectedTransportWrite)",
            "--allow-database-scope",
            expected_exit=2,
        )
        self.assertIn("read query", denied)
        edge = self.defines_edge(context)
        self.assert_explained_defines(
            self.command(
                "explain-edge", *self.scope_args(), "--edge-id", edge["edge_id"]
            )
        )
        same = self.command(
            "diff",
            "--repository-id",
            self.repo,
            "--base",
            self.snapshot,
            "--head",
            self.snapshot,
            "--change",
            "nodes.changed",
        )
        self.assertEqual(list(same["changes"]), ["nodes.changed"])
        self.assertEqual(same["summary"]["nodes"]["changed"], 0)
        importers = self.command("importers", *self.scope_args(), "--file", "cases.py")
        self.assertEqual(importers["status"], "unsupported_or_unobserved")
        self.assert_declarations(
            self.command("search", *self.scope_args(), "--query", "")
        )

    @unittest.skipUnless(MCP_AVAILABLE, "Provision the optional MCP extra")
    def test_mcp_stdio_initialization_discovery_and_actual_queries(self):
        asyncio.run(asyncio.wait_for(self.exercise_mcp(), timeout=60))

    async def exercise_mcp(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def session_journey(raw_enabled):
            env = dict(self.env)
            if raw_enabled:
                env["DEEPTHOUGHT_ALLOW_DATABASE_SCOPE_CYPHER"] = "1"
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["-m", "deepthought.graph_mcp"],
                env=env,
                cwd=SOURCE,
            )
            with tempfile.TemporaryFile(mode="w+") as stderr:
                async with stdio_client(parameters, errlog=stderr) as streams:
                    async with ClientSession(
                        *streams, read_timeout_seconds=timedelta(seconds=15)
                    ) as session:
                        initialized = await session.initialize()
                        self.assertEqual(initialized.serverInfo.name, "DeepThought")
                        # The map of what the graph holds comes before any call.
                        map_ = initialized.instructions
                        self.assertIn("repository_id: " + self.repo, map_)
                        self.assertIn("snapshot_id: " + self.snapshot, map_)
                        self.assertIn("Files: 1 (python 1), all analysed", map_)
                        self.assertIn("getBlastRadius", map_)
                        self.assertEqual("queryGraph" in map_, raw_enabled)
                        tools = (await session.list_tools()).tools
                        expected = {
                            "describeSnapshot",
                            "diffSnapshots",
                            "explainEdge",
                            "findImplementations",
                            "findReferences",
                            "getSupertypes",
                            "getFileDependencies",
                            "getFileDependents",
                            "getCodeContext",
                            "getFileImporters",
                            "getFileImports",
                            "getFileStructure",
                            "getFunctionCallers",
                            "getFunctionCalls",
                            "getBaseTypes",
                            "getMembers",
                            "getImpact",
                            "getBlastRadius",
                            "checkPlan",
                            "checkPlanImplementation",
                            "openPlan",
                            "addPlanEdit",
                            "dropPlanEdit",
                            "getPlan",
                            "reviewPlan",
                            "getFileImpact",
                            "getOwner",
                            "getSubtypes",
                            "listSnapshots",
                            "searchCodeElements",
                            "listComponents",
                            "getFileComponents",
                            "getComponentFiles",
                            "getComponentDependencies",
                            "getComponentImpact",
                            "getSharedTables",
                            "searchContracts",
                            "getContractImpact",
                            "getCallSites",
                        }
                        if raw_enabled:
                            expected.add("queryGraph")
                        self.assertEqual({tool.name for tool in tools}, expected)
                        for tool in tools:
                            if tool.name == "getBlastRadius":
                                # Answers with counts and up to max_entries
                                # entry points instead of pages of elements.
                                bounds = tool.inputSchema["properties"]["max_entries"]
                                self.assertEqual(bounds["maximum"], 200)
                                continue
                            if tool.name == "checkPlan":
                                # Lists places per component: max_items.
                                bounds = tool.inputSchema["properties"]["max_items"]
                                self.assertEqual(bounds["maximum"], 500)
                                continue
                            if tool.name in {"openPlan", "addPlanEdit", "dropPlanEdit"}:
                                # One plan session; nothing to bound.
                                self.assertNotIn(
                                    "max_elements", tool.inputSchema["properties"]
                                )
                                continue
                            if tool.name in {
                                "checkPlanImplementation",
                                "getPlan",
                                "reviewPlan",
                            }:
                                bounds = tool.inputSchema["properties"]["max_elements"]
                                self.assertEqual(bounds["maximum"], 500)
                                continue
                            if tool.name in {"explainEdge", "describeSnapshot"}:
                                # One edge per identity; no element bound applies.
                                self.assertNotIn(
                                    "max_elements", tool.inputSchema["properties"]
                                )
                                continue
                            bounds = tool.inputSchema["properties"]["max_elements"]
                            self.assertEqual(bounds["minimum"], 1)
                            self.assertEqual(bounds["maximum"], 100)
                            self.assertNotIn(
                                "ctx", tool.inputSchema.get("properties", {})
                            )

                        async def call(name, **arguments):
                            result = await session.call_tool(
                                name,
                                {
                                    "repository_id": self.repo,
                                    "snapshot_id": self.snapshot,
                                    **arguments,
                                },
                            )
                            self.assertFalse(result.isError, result.content)
                            if result.structuredContent is not None:
                                self.assertIsInstance(result.structuredContent, dict)
                                return result.structuredContent
                            # The legacy bare-dict FastMCP tools return JSON text;
                            # structuredContent is optional in the MCP protocol.
                            texts = [
                                item.text
                                for item in result.content
                                if item.type == "text"
                            ]
                            self.assertEqual(len(texts), 1)
                            payload = json.loads(texts[0])
                            self.assertIsInstance(payload, dict)
                            return payload

                        if raw_enabled:
                            result = await call(
                                "queryGraph",
                                query="MATCH (n:Symbol) RETURN count(n) AS count",
                                parameters={},
                            )
                            self.assertEqual(
                                result["items"], [{"count": len(self.expected)}]
                            )
                            self.assertEqual(
                                sorted(result),
                                ["items", "returned", "status", "truncated"],
                            )
                            self.assert_described(await call("describeSnapshot"))
                            rows = await session.call_tool(
                                "queryGraph",
                                {
                                    "repository_id": self.repo,
                                    "snapshot_id": self.snapshot,
                                    "query": "MATCH (n:Symbol) RETURN count(n) AS count",
                                    "parameters": {},
                                },
                            )
                            # JSON rows keep their structured content.
                            self.assertEqual(
                                rows.structuredContent["items"],
                                [{"count": len(self.expected)}],
                            )
                            spoken = await session.call_tool(
                                "queryGraph",
                                {
                                    "repository_id": self.repo,
                                    "snapshot_id": self.snapshot,
                                    "query": "MATCH (n:Symbol) RETURN count(n) AS count",
                                    "parameters": {},
                                    "format": "text",
                                },
                            )
                            self.assertFalse(spoken.isError)
                            self.assertEqual(
                                [i.text for i in spoken.content if i.type == "text"],
                                [
                                    f"1 result: every one this query matched.\n- count {len(self.expected)}"
                                ],
                            )
                            denied = await session.call_tool(
                                "queryGraph",
                                {
                                    "repository_id": self.repo,
                                    "snapshot_id": self.snapshot,
                                    "query": "CREATE (n:UnexpectedTransportWrite)",
                                    "parameters": {},
                                },
                            )
                            self.assertTrue(denied.isError)
                        else:
                            self.assert_declarations(
                                await call("searchCodeElements", query="")
                            )
                            context = await call(
                                "getCodeContext", file_path="cases.py", line_number=11
                            )
                            self.assertEqual(
                                context["items"][0]["element"]["name"], "Reader.parse"
                            )
                            structure = await call(
                                "getFileStructure", file_path="cases.py"
                            )
                            self.assertEqual(structure["returned"], 1)
                            edge = self.defines_edge(context)
                            explained = await call(
                                "explainEdge", edge_id=edge["edge_id"]
                            )
                            self.assert_explained_defines(explained)
                            importers = await call(
                                "getFileImporters",
                                file_path="cases.py",
                                evidence_types=["resolved"],
                            )
                            self.assertEqual(importers["items"], [])
                            self.assertEqual(importers["evidence_types"], ["resolved"])
                            callers = await call(
                                "getFunctionCallers",
                                qualified_name=edge["target_qname"],
                            )
                            self.assertEqual(
                                callers["status"], "unsupported_or_unobserved"
                            )
                            paged = await call(
                                "getImpact",
                                qualified_name=edge["target_qname"],
                                offset=5,
                            )
                            self.assertEqual(
                                (paged["offset"], paged["next_offset"]), (5, None)
                            )
                            places = await call(
                                "getBlastRadius", subject=edge["target_qname"]
                            )
                            # Nothing depends on it: no place to list.
                            self.assertTrue(places["says"].startswith("Changing "))
                            self.assertEqual(places["by_component"], [])
                            radius = await call(
                                "getBlastRadius",
                                subject=edge["target_qname"],
                                view="entry_points",
                            )
                            # Nothing calls it: it is its own entry point.
                            self.assertEqual(radius["dependents"], 0)
                            self.assertEqual(
                                [
                                    (g["role"], g["count"], e["hops"])
                                    for g in radius["groups"]
                                    for e in g["examples"]
                                ],
                                [("uncalled", 1, 0)],
                            )
                            self.assertEqual(
                                radius["completeness"]["walk"],
                                "complete over the stored links",
                            )
                            listed = await session.call_tool(
                                "listSnapshots", {"repository_id": self.repo}
                            )
                            self.assertFalse(listed.isError, listed.content)
                            payload = listed.structuredContent or json.loads(
                                listed.content[0].text
                            )
                            self.assertIn(
                                self.snapshot,
                                [item["snapshot_id"] for item in payload["items"]],
                            )
                            same = await session.call_tool(
                                "diffSnapshots",
                                {
                                    "repository_id": self.repo,
                                    "base_snapshot_id": self.snapshot,
                                    "head_snapshot_id": self.snapshot,
                                },
                            )
                            self.assertFalse(same.isError, same.content)
                            payload = same.structuredContent or json.loads(
                                same.content[0].text
                            )
                            self.assertEqual(payload["summary"]["nodes"]["added"], 0)
                            self.assertEqual(payload["summary"]["edges"]["removed"], 0)

        await session_journey(False)
        await session_journey(True)


if __name__ == "__main__":
    unittest.main()
