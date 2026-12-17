"""SCIP reference pilot: frozen gold, grader controls and condition interfaces."""

import asyncio
from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
import os
import tempfile
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from check_scip_eval import check  # noqa: E402
from prepare_scip_eval import SCIP_TOOLS, TREE_TOOLS, reference_tool_access  # noqa: E402
from scip_eval_grader import score, validate_expected  # noqa: E402

SCENARIOS = sorted((ROOT / "evals/scenarios/scip/references").glob("*.json"))
FIXTURE = ROOT / "tests/fixtures/scip_alias_reexport"
HAVE = lambda *modules: all(importlib.util.find_spec(m) for m in modules)  # noqa: E731


def oracle_for(scenario):
    """A source oracle that agrees with the frozen gold."""
    target = scenario["expected"][0]["target"]
    return {
        "targets": {
            target: {
                "references": [
                    {
                        **{k: v for k, v in row.items() if k != "target"},
                        "source_text": target,
                    }
                    for row in scenario["expected"]
                ],
                "definitions": [
                    {
                        "file": scenario["expected"][0]["file"],
                        "line": 1,
                        "column": 0,
                        "end_line": 1,
                        "end_column": len(target),
                    }
                ],
            }
        },
        "source_sha256": dict(scenario["source"]["files"]),
    }


class FrozenScenarioTests(unittest.TestCase):
    def test_gold_is_valid_and_every_falsification_control_is_rejected(self):
        self.assertEqual(len(SCENARIOS), 2)
        for path in SCENARIOS:
            scenario = json.loads(path.read_text())
            with self.subTest(path.name):
                validate_expected(scenario)
                self.assertEqual(scenario["grader"], "scip-reference-locations-v1")
                result = check(scenario, oracle_for(scenario))
                self.assertTrue(all(result["controls_rejected"].values()))
                self.assertEqual(result["expected"], len(scenario["expected"]))

    def test_check_rejects_an_oracle_that_disagrees_with_the_gold(self):
        scenario = json.loads(SCENARIOS[0].read_text())
        moved = oracle_for(scenario)
        target = next(iter(moved["targets"].values()))
        target["references"][0]["line"] += 1
        target["references"][0]["end_line"] += 1
        with self.assertRaisesRegex(ValueError, "differs from frozen"):
            check(scenario, moved)
        edited = oracle_for(scenario)
        name = next(iter(edited["source_sha256"]))
        edited["source_sha256"][name] = sha256(b"other").hexdigest()
        with self.assertRaisesRegex(ValueError, "hashes differ"):
            check(scenario, edited)

    def test_score_counts_partial_answers(self):
        scenario = json.loads(SCENARIOS[0].read_text())
        half = deepcopy(scenario["expected"][: len(scenario["expected"]) // 2])
        result = score(scenario, {"references": half, "limitations": ["partial"]})
        self.assertFalse(result["quality_pass"])
        self.assertEqual(result["correct_count"], len(half))
        self.assertEqual(result["precision"], 1.0)
        self.assertEqual(len(result["missing"]), len(scenario["expected"]) - len(half))
        self.assertTrue(score(scenario, {"references": []})["recall"] == 0)
        self.assertFalse(
            score(scenario, {"references": [], "notes": 1})["quality_pass"]
        )

    def test_gold_that_escapes_the_selected_source_is_rejected(self):
        scenario = json.loads(SCENARIOS[0].read_text())
        scenario["expected"][0]["file"] = "outside.ts"
        with self.assertRaisesRegex(ValueError, "escapes selected source"):
            validate_expected(scenario)
        scenario = json.loads(SCENARIOS[0].read_text())
        scenario["expected"].append(deepcopy(scenario["expected"][0]))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            validate_expected(scenario)


class ConditionInterfaceTests(unittest.TestCase):
    def test_conditions_differ_only_by_the_scip_capabilities(self):
        tree, scip = reference_tool_access("tree"), reference_tool_access("scip")
        self.assertEqual(tree["tools"], list(TREE_TOOLS))
        self.assertEqual(scip["tools"], list(SCIP_TOOLS))
        self.assertEqual(
            set(scip["tools"]) - set(tree["tools"]),
            {"findReferences", "getFileDependencies"},
        )
        for access in (tree, scip):
            # The help text names no scenario target.
            self.assertNotIn("getNamedType", access["help"])
            self.assertNotIn("typeFromAST", access["help"])
            for name in access["tools"]:
                if name != "queryGraph":
                    self.assertIn(name, access["help"])

    @unittest.skipUnless(HAVE("mcp"), "Provision the mcp extra")
    def test_every_listed_tool_exists_in_the_served_mcp(self):
        from deepthought.apps.mcp_server import create_server

        with patch.dict(os.environ, {"DEEPTHOUGHT_ALLOW_DATABASE_SCOPE_CYPHER": "1"}):
            server = create_server()
        served = {tool.name for tool in asyncio.run(server.list_tools())}
        self.assertLessEqual(set(SCIP_TOOLS), served)


@unittest.skipUnless(
    os.environ.get("DEEPTHOUGHT_NEO4J_URI")
    and HAVE("neo4j", "tree_sitter_typescript", "google.protobuf"),
    "Provision isolated Neo4j and the typescript and scip extras",
)
class CombinedPreparationTests(unittest.TestCase):
    def scenario(self):
        files = {
            name: sha256((FIXTURE / name).read_bytes()).hexdigest()
            for name in ("a.ts", "b.ts", "c.ts")
        }
        return {
            "schema_version": 1,
            "id": "scip-eval-combined-control",
            "tool": "tree-sitter",
            "grader": "scip-reference-locations-v1",
            "task": "Inventory references to alpha.",
            "languages": ["typescript"],
            "source": {"kind": "synthetic", "files": files},
            "expected": [
                {
                    "target": "alpha",
                    "file": "b.ts",
                    "line": 1,
                    "column": 9,
                    "end_line": 1,
                    "end_column": 14,
                }
            ],
        }

    def tearDown(self):
        self.clean()

    def clean(self):
        from deepthought.apps.graph_cli import connection_settings
        from deepthought.storage.graph import Neo4jConnectionManager

        async def clean():
            manager = Neo4jConnectionManager(**connection_settings())
            async with manager:
                async with manager.driver.session(database=manager.database) as s:
                    await (
                        await s.run(
                            "MATCH (n {repo_url:$repo}) DETACH DELETE n",
                            repo="synthetic://scip-eval-combined-control",
                        )
                    ).consume()

        asyncio.run(clean())

    def test_scip_condition_stores_both_tools_in_one_verified_revision(self):
        from deepthought.evaluation.neo4j import prepare_neo4j

        prepared = {}
        for condition in ("tree", "scip"):
            # Each condition needs its own dedicated database.
            self.clean()
            prepared[condition] = prepare_neo4j(
                self.scenario(),
                FIXTURE,
                tool_access=reference_tool_access(condition),
                additional_tools=("scip",) if condition == "scip" else (),
            )
        tree, scip = prepared["tree"], prepared["scip"]
        self.assertTrue(tree["neo4j"]["verified"] and scip["neo4j"]["verified"])
        self.assertEqual(tree["contexts"]["baseline"], scip["contexts"]["baseline"])
        self.assertEqual(
            [t["name"] for t in scip["provenance"]["contributing_tools"]],
            ["tree-sitter", "scip"],
        )
        self.assertNotIn("contributing_tools", tree["provenance"])
        self.assertGreater(scip["neo4j"]["nodes"], tree["neo4j"]["nodes"])
        metrics = scip["private_tool_output"]["metadata"]["custom_metrics"]
        self.assertEqual(metrics["declaration_binding"]["bound"], 3)
        with self.assertRaisesRegex(ValueError, "once"):
            prepare_neo4j(
                self.scenario(),
                FIXTURE,
                tool_access=reference_tool_access("scip"),
                additional_tools=("tree-sitter",),
            )

    def test_contributing_tools_resolve_names_through_the_same_indexes(self):
        import deepthought.evaluation as evaluation
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool
        from deepthought.evaluation.neo4j import prepare_neo4j

        runs, given = [], []
        index = evaluation._index_scip
        analyze = DataContractTool.analyze

        def counted(*args, **kwargs):
            runs.append(args[0]["tool"])
            return index(*args, **kwargs)

        async def recorded(tool, *args, **kwargs):
            given.append(kwargs.get("scip_indexes"))
            return await analyze(tool, *args, **kwargs)

        self.clean()
        with (
            patch.object(evaluation, "_index_scip", counted),
            patch.object(DataContractTool, "analyze", recorded),
            # One process, so the recorded calls are this process's.
            patch.dict(os.environ, {"DEEPTHOUGHT_TOOL_PROCESSES": "1"}),
        ):
            prepared = prepare_neo4j(
                self.scenario(),
                FIXTURE,
                tool_access=reference_tool_access("tree"),
                additional_tools=("data-contracts",),
            )
        self.assertTrue(prepared["neo4j"]["verified"])
        # Indexed once, for the first tool; data-contracts gets those indexes.
        self.assertEqual(runs, ["tree-sitter"])
        self.assertEqual(len(given), 1)
        self.assertTrue(given[0])


class SideBySideToolTests(unittest.TestCase):
    def test_additional_tools_beside_the_first_prepare_what_one_by_one_does(self):
        from deepthought.analysis.engine import orchestrator as engine
        from deepthought.common import tool_processes
        from deepthought.evaluation.neo4j import _prepare_tools

        scenario = CombinedPreparationTests.scenario(self)
        access = reference_tool_access("tree")
        tools = ("data-contracts", "components")

        def outputs(processes, reuse="0"):
            forks = []
            fork = tool_processes.fork_analysis

            def counted(analyze):
                # Forked once the first tool's analysis is kept for reuse.
                forks.append(bool(engine._LAST_ANALYSIS))
                return fork(analyze)

            with (
                tempfile.TemporaryDirectory() as cache,
                patch.dict(
                    os.environ,
                    {
                        "DEEPTHOUGHT_TOOL_PROCESSES": processes,
                        "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": reuse,
                        "DEEPTHOUGHT_CACHE": cache,
                    },
                ),
                patch.object(tool_processes, "fork_analysis", counted),
                # Room for every child, whatever this machine has free.
                patch.object(
                    tool_processes, "affordable_children", lambda wanted: wanted
                ),
            ):
                engine._LAST_ANALYSIS.clear()
                first, extras, kept = _prepare_tools(
                    scenario, FIXTURE, None, access, tools
                )
            prepared = [first, *extras]
            for item in prepared:
                item.pop("preparation")
                metadata = item["private_tool_output"]["metadata"]
                metadata.pop("timestamp")
                metadata.pop("execution_time_seconds")
                item["provenance"].pop("tool_output_sha256")
                item.pop("input_id")
            names = [output.metadata.tool_name for output in kept]
            return prepared, names, forks

        serial, serial_names, serial_forks = outputs("1")
        side_by_side, names, forks = outputs("3")
        # With outputs kept, each later tool runs in a child of its own even
        # one at a time: what one runs must not count for the next.
        alone, alone_names, alone_forks = outputs("1", reuse="1")
        self.assertEqual((serial_forks, forks), ([], [True, True]))
        self.assertEqual(alone_forks, [True, True])
        self.assertEqual(names, serial_names)
        self.assertEqual(alone_names, serial_names)
        self.assertEqual(serial, alone)
        self.assertEqual(
            [p["provenance"]["tool"]["name"] for p in side_by_side],
            ["tree-sitter", "data-contracts", "components"],
        )
        self.assertEqual(serial, side_by_side)


class ReadEarlyTests(unittest.TestCase):
    def test_a_tool_that_reads_sources_reads_them_beside_the_indexers(self):
        from deepthought.evaluation import _read_early

        calls = []

        class Reads:
            def read_sources(self, repo_url, languages=None, file_patterns=None):
                calls.append((repo_url, languages, file_patterns))

        scenario = {"languages": ["go", "typescript"], "source": {"files": ["a.go"]}}
        _read_early(scenario, Reads(), "repo").join()
        self.assertEqual(calls, [("repo", {"go", "typescript"}, ["a.go"])])
        # A tool without the step, or one whose read fails, is left alone.
        self.assertIsNone(_read_early(scenario, object(), "repo"))

        class Fails:
            def read_sources(self, *args, **kwargs):
                raise OSError("unreadable")

        _read_early(scenario, Fails(), "repo").join()


class GoEarlyTests(unittest.TestCase):
    def test_go_modules_are_checked_beside_the_indexers(self):
        from deepthought import evaluation
        from deepthought.analysis.tools.scip import indexers
        from deepthought.analysis.adapters.languages.go import (
            callgraph as go_callgraph,
            dependencies as go_dependencies,
            facts as go_facts,
        )

        files = ["go.mod", "a.go", "sub/go.mod", "sub/b.go", "empty/go.mod", "x.ts"]
        scenario = {"tool": "tree-sitter", "source": {"files": dict.fromkeys(files)}}
        order = []
        with (
            patch.object(indexers, "go_modules", return_value=[".", "sub"]),
            patch.object(
                go_dependencies,
                "download",
                side_effect=lambda *a, **k: order.append("download"),
            ) as download,
            patch.object(
                go_facts, "collect", side_effect=lambda *a: order.append("collect")
            ) as collect,
            patch.object(
                go_callgraph,
                "start_early",
                side_effect=lambda *a: order.append("start"),
            ) as start,
        ):
            evaluation._check_go_early(scenario, "/w").join()
            # A tool that takes no call graph starts none.
            evaluation._check_go_early(
                {**scenario, "tool": "data-contracts"}, "/w"
            ).join()
        start.assert_called_once_with("/w", tuple(files))
        # The modules' requirements are downloaded before either loads them.
        self.assertEqual(download.call_args.args[:2], ("/w", [".", "sub"]))
        self.assertEqual(order, ["download", "start", "collect", "download", "collect"])
        # The modules holding Go files, checked once each time.
        self.assertEqual(
            [c.args for c in collect.call_args_list],
            [("/w", ["a.go", "sub/b.go"], ["", "sub"])] * 2,
        )


if __name__ == "__main__":
    unittest.main()
