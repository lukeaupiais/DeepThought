"""A tool that crashes leaves its facts out of the snapshot, and says so."""

import asyncio
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from deepthought.query.graph_map import render
from deepthought.analysis.engine.write_coordinator import (
    WriteCoordinatorConfig,
    _combine,
)
from test_graph_map import FACTS

FAILED = [{"tool": "components", "error": "AttributeError: 'NoneType' object"}]


class FailedToolTests(unittest.TestCase):
    def test_the_snapshot_records_failed_tools(self):
        from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "a.py").write_text("def f():\n    return 1\n")
            output = asyncio.run(
                TreeSitterTool(directory).analyze("repo", languages={"python"})
            )
        merged, _ = _combine([output], "repo", "rev", WriteCoordinatorConfig(), FAILED)
        self.assertEqual(merged.metadata.custom_metrics["failed_tools"], FAILED)
        alone, _ = _combine([output], "repo", "rev", WriteCoordinatorConfig())
        self.assertNotIn("failed_tools", alone.metadata.custom_metrics)

    def test_the_startup_map_names_failed_tools(self):
        text = render({**FACTS, "failed_tools": FAILED})
        self.assertIn(
            "Tool components failed, so its facts are missing from this "
            "snapshot: search for them as text (AttributeError:",
            text,
        )
        self.assertNotIn("failed, so", render(FACTS))


class _Crashing:
    """An AnalysisTool whose analysis raises."""

    async def check_availability(self):
        return True

    async def analyze(self, *args, **kwargs):
        raise AttributeError("'NoneType' object has no attribute 'split'")

    async def cleanup(self):
        pass


@unittest.skipUnless(
    importlib.util.find_spec("neo4j")
    and importlib.util.find_spec("tree_sitter_python")
    and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Explicit isolated Neo4j settings and the neo4j and python extras required",
)
class IndexToolFailureTests(unittest.TestCase):
    def test_a_crashing_tool_does_not_abort_the_index(self):
        from uuid import uuid4

        from deepthought.apps import graph_cli
        from deepthought.analysis.engine.tools import load_tools

        tool_registry = load_tools()

        repo = "https://github.com/deepthought-tool-failure/" + uuid4().hex
        self.addCleanup(lambda: asyncio.run(self.cleanup(repo)))
        get_tool = tool_registry.get_tool

        def tool(name, *args, **kwargs):
            return (
                _Crashing() if name == "components" else get_tool(name, *args, **kwargs)
            )

        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "a.py").write_text("def f():\n    return 1\n")
            arguments = graph_cli.parser().parse_args(
                [
                    "index",
                    directory,
                    "--repository-id",
                    repo,
                    "--language",
                    "python",
                    "--tool",
                    "tree-sitter",
                    "--tool",
                    "components",
                    "--snapshot",
                    "rev-" + uuid4().hex,
                ]
            )
            with mock.patch.object(tool_registry, "get_tool", side_effect=tool):
                report = asyncio.run(graph_cli.execute(arguments))
        self.assertTrue(report["success"], report)
        self.assertEqual(report["failed_tools"][0]["tool"], "components")
        self.assertTrue(
            report["failed_tools"][0]["error"].startswith("AttributeError:")
        )

        async def read():
            from deepthought.query.graph_map import snapshot_facts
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
                    return await session.execute_read(
                        snapshot_facts, repo, report["snapshot_id"]
                    )
            finally:
                await driver.close()

        facts = asyncio.run(read())
        self.assertEqual(facts["failed_tools"][0]["tool"], "components")

    async def cleanup(self, repo):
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
                result = await session.run(
                    "MATCH (n {repo_url:$repo}) DETACH DELETE n", repo=repo
                )
                await result.consume()
        finally:
            await driver.close()


if __name__ == "__main__":
    unittest.main()
