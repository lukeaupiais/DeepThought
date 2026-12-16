"""Public interface/conformance tests; no private project inputs or model calls."""

import asyncio
import importlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deepthought import analyze_repository
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.core.tools.base import AnalysisTool, ToolCapability
from deepthought.core.tools.contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.analysis.engine.tools import (
    load_plugins,
    load_tools,
    plugin_modules,
)
from deepthought.core.plugins import ContributionRegistry, Plugin
from deepthought.core.tools.registry import ToolRegistry

from evidence_fixtures import FIXTURE_EVIDENCE

tool_registry = load_tools()

GRAMMARS = all(
    importlib.util.find_spec(name) is not None
    for name in ("tree_sitter", "tree_sitter_python", "tree_sitter_typescript")
)


class RegistryTests(unittest.TestCase):
    def test_builtin_is_discoverable_with_truthful_capabilities(self):
        metadata = tool_registry.list_tools()
        self.assertEqual(
            [m.name for m in metadata],
            [
                "components",
                "data-contracts",
                "scip",
                "service-contracts",
                "tree-sitter",
            ],
        )
        self.assertEqual(metadata[0].capabilities, {ToolCapability.DEPENDENCY_ANALYSIS})
        self.assertFalse(metadata[0].requires_binary)
        self.assertEqual(
            metadata[1].supported_languages,
            {"go", "java", "javascript", "php", "python", "ruby", "typescript"},
        )
        self.assertEqual(metadata[1].capabilities, {ToolCapability.DEPENDENCY_ANALYSIS})
        metadata = metadata[2:]
        self.assertEqual(
            metadata[0].supported_languages,
            {"go", "javascript", "python", "typescript"},
        )
        self.assertEqual(
            metadata[0].capabilities,
            {
                ToolCapability.SYMBOL_INDEXING,
                ToolCapability.REFERENCE_INDEXING,
                ToolCapability.DEPENDENCY_ANALYSIS,
            },
        )
        self.assertEqual(
            metadata[1].supported_languages,
            {"csharp", "go", "java", "javascript", "php", "python", "typescript"},
        )
        self.assertEqual(metadata[1].capabilities, {ToolCapability.DEPENDENCY_ANALYSIS})
        metadata = metadata[2:]
        self.assertEqual(
            metadata[0].supported_languages,
            {
                "c",
                "cpp",
                "csharp",
                "go",
                "java",
                "javascript",
                "php",
                "python",
                "ruby",
                "rust",
                "typescript",
            },
        )
        self.assertEqual(
            metadata[0].capabilities,
            {ToolCapability.AST_EXTRACTION, ToolCapability.SYMBOL_INDEXING},
        )
        self.assertFalse(tool_registry.get_tools_for_language("cobol", Path(".")))
        self.assertFalse(
            tool_registry.get_tools_for_capability(ToolCapability.CALL_GRAPH, Path("."))
        )

    def test_registration_unknown_duplicate_and_abstract_tool(self):
        registry = ToolRegistry()
        self.assertIsNone(registry.get_tool("missing", Path(".")))
        self.assertIs(registry.register(TreeSitterTool), TreeSitterTool)
        with self.assertRaises(ValueError):
            registry.register(TreeSitterTool)
        with self.assertRaises(TypeError):
            registry.register(object)
        with self.assertRaises(TypeError):
            registry.register(AnalysisTool)
        first = registry.get_tool("tree-sitter", Path("a"))
        second = registry.get_tool("tree-sitter", Path("b"))
        self.assertIsNot(first, second)
        self.assertEqual(first.repo_path, Path("a"))
        self.assertEqual(second.repo_path, Path("b"))
        self.assertTrue(first.supports_language("Python"))
        self.assertEqual(len(registry.get_tools_for_language("python", Path("a"))), 1)
        self.assertEqual(
            len(
                registry.get_tools_for_capability(
                    ToolCapability.SYMBOL_INDEXING, Path("a")
                )
            ),
            1,
        )

    def test_import_does_not_load_optional_analyzer_or_storage_dependencies(self):
        code = """
import sys
from deepthought.analysis.engine.tools import load_tools
import deepthought.storage.graph
import deepthought.query.service
import deepthought.apps.graph_cli
import deepthought.apps.mcp_server
assert [m.name for m in load_tools().list_tools()] == ['components', 'data-contracts', 'scip', 'service-contracts', 'tree-sitter']
for module in ('tree_sitter', 'tree_sitter_python', 'tree_sitter_typescript', 'neo4j', 'mcp', 'torch'):
    assert module not in sys.modules, module
"""
        result = subprocess.run(
            [sys.executable, "-c", code], check=False, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_performance_estimate_stays_unknown_and_availability_does_not_install(self):
        tool = TreeSitterTool(Path("."))
        estimate = tool.get_performance_estimate(1000)
        self.assertIsNone(estimate["time_estimate_seconds"])
        self.assertIsNone(estimate["memory_estimate_mb"])
        with self.assertRaises(ValueError):
            tool.get_performance_estimate(-1)
        with patch(
            "deepthought.analysis.tools.tree_sitter.tool.importlib.util.find_spec",
            return_value=None,
        ):
            self.assertFalse(asyncio.run(tool.check_availability()))


class ContractTests(unittest.TestCase):
    def test_records_roundtrip_and_validate_qualified_identity(self):
        node = NodeData(
            ["Function"], {"qualified_name": "repo::a.py::f", "repo_url": "repo"}
        )
        edge = RelationshipData(
            "DECLARES",
            ["File"],
            {"qualified_name": "repo::a.py"},
            ["Function"],
            {"qualified_name": "repo::a.py::f"},
            dict(FIXTURE_EVIDENCE),
        )
        output = StandardizedOutput(
            [node], [edge], ToolExecutionMetadata("test", "1", 0)
        )
        self.assertEqual(json.loads(output.to_json()), output.to_dict())
        self.assertEqual(output.get_statistics()["total_nodes"], 1)
        self.assertEqual(output.get_statistics()["relationship_types"], {"DECLARES": 1})
        self.assertEqual(node.to_cypher_map()["properties"], node.properties)
        with self.assertRaises(ValueError):
            NodeData(["Function"], {"name": "f", "repo_url": "repo"})
        with self.assertRaises(ValueError):
            RelationshipData(
                "CALLS", ["Function"], {"name": "f"}, ["Function"], {"name": "g"}
            )
        with self.assertRaises(ValueError):
            StandardizedOutput([node, node], [], output.metadata)
        with self.assertRaises(ValueError):
            ToolExecutionMetadata("test", "1", float("nan"))
        with self.assertRaises(ValueError):
            NodeData(
                ["Function"],
                {
                    "qualified_name": "repo::a.py::f",
                    "repo_url": "repo",
                    "bad": float("inf"),
                },
            )

    def test_missing_grammar_is_explicit_and_not_empty_success(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "sample.py").write_text("class Available: pass\n")
            tool = TreeSitterTool(Path(root))
            with patch(
                "deepthought.analysis.engine.orchestrator.make_parser",
                side_effect=ImportError,
            ):
                result = asyncio.run(tool.analyze("fixture", {"python"}))
            self.assertEqual(
                result.metadata.custom_metrics["analysis_status"], "failed"
            )
            self.assertFalse([n for n in result.nodes if "Symbol" in n.labels])
            self.assertEqual(
                result.metadata.custom_metrics["coverage"][0]["status"], "unavailable"
            )
            self.assertEqual(
                result.metadata.custom_metrics["diagnostics"][0]["code"],
                "grammar_unavailable",
            )
            self.assertTrue(result.metadata.errors)
            self.assertEqual(asyncio.run(tool.get_symbol_definitions()), {})


@unittest.skipUnless(GRAMMARS, "Provision optional Python/TypeScript grammars")
class TreeSitterTests(unittest.TestCase):
    def test_an_import_of_a_left_out_template_is_not_a_link(self):
        # reducer.ts is a code generator's template, left out of the facts;
        # index.ts imports it, as generated code would.
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "reducer.ts").write_text(
                "{% for s in services %}\nexport { {{ s.name }} } from './x'\n"
                "{% endfor %}\nexport const reduce = 1;\n"
            )
            (Path(root) / "index.ts").write_text(
                "import { reduce } from './reducer';\nexport function x() {\n  return reduce;\n}\n"
            )
            tool = TreeSitterTool(Path(root))
            result = asyncio.run(tool.analyze("fixture", {"typescript"}))
            self.assertEqual(
                result.metadata.custom_metrics["analysis_status"], "succeeded"
            )
            files = {n.properties["path"] for n in result.nodes if "File" in n.labels}
            self.assertEqual(files, {"index.ts"})
            self.assertFalse([r for r in result.relationships if r.type == "IMPORTS"])

    def test_sdk_parity_and_occurrence_identity(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "sample.py").write_text(
                "def repeat(): pass\ndef repeat(): pass\n"
            )
            sdk = analyze_repository(
                root, repository_id="fixture", languages=("python",)
            )
            tool = TreeSitterTool(Path(root))
            result = asyncio.run(tool.analyze("fixture", {"python"}))
            properties = [n.properties for n in result.nodes if "Symbol" in n.labels]
            self.assertEqual(
                [r.type for r in result.relationships],
                ["CONTAINS", "DEFINES", "DEFINES"],
            )
            by_name = {n.properties["qualified_name"]: n for n in result.nodes}
            for edge in result.relationships:
                self.assertIn(edge.source_match["qualified_name"], by_name)
                self.assertIn(edge.target_match["qualified_name"], by_name)
            file = next(n for n in result.nodes if "File" in n.labels)
            self.assertEqual(file.properties["path"], "sample.py")
            self.assertEqual(result.metadata.custom_metrics["model_tokens"], 0)
            self.assertEqual(
                [p["definition_id"] for p in properties],
                [d.id for d in sdk.definitions],
            )
            self.assertEqual(
                [p["start_line"] for p in properties], [d.line for d in sdk.definitions]
            )
            self.assertEqual(len({p["qualified_name"] for p in properties}), 2)
            self.assertEqual(
                result.metadata.custom_metrics["snapshot_id"], sdk.snapshot_id
            )
            self.assertEqual(
                result.metadata.custom_metrics["coverage"], sdk.to_dict()["coverage"]
            )
            definitions = asyncio.run(tool.get_symbol_definitions())
            definitions.clear()
            self.assertEqual(len(asyncio.run(tool.get_symbol_definitions())), 2)
            result.nodes[0].properties["name"] = "modified output"
            self.assertNotEqual(
                next(iter(asyncio.run(tool.get_symbol_definitions()).values()))["name"],
                "modified output",
            )

    def test_filters_typescript_and_partial_coverage(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            (path / "a.tsx").write_text("export function View() { return <p/>; }\n")
            (path / "skip.ts").write_text("export class Skip {}\n")
            (path / "bad.py").write_text("class Visible:\n    pass\nvalue =\n")
            tool = TreeSitterTool(path)
            filtered = asyncio.run(
                tool.analyze("fixture", {"typescript"}, ["*.tsx", "*.ts"], ["skip.ts"])
            )
            self.assertEqual(
                [n.properties["name"] for n in filtered.nodes if "Symbol" in n.labels],
                ["View"],
            )
            self.assertEqual(filtered.metadata.files_processed, 1)
            partial = asyncio.run(tool.analyze("fixture", {"python"}))
            self.assertEqual(
                partial.metadata.custom_metrics["analysis_status"], "partial"
            )
            self.assertTrue(partial.metadata.warnings)
            self.assertEqual(
                partial.metadata.custom_metrics["coverage"][0]["status"], "partial"
            )

    def test_failing_or_empty_reanalysis_clears_owned_definitions(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            (path / "a.py").write_text("class First: pass\n")
            tool = TreeSitterTool(path)
            asyncio.run(tool.analyze("fixture", {"python"}))
            self.assertTrue(asyncio.run(tool.get_symbol_definitions()))
            with self.assertRaises(ValueError):
                asyncio.run(tool.analyze("fixture", {"cobol"}))
            self.assertEqual(asyncio.run(tool.get_symbol_definitions()), {})
            asyncio.run(tool.analyze("fixture", {"python"}))
            (path / "a.py").unlink()
            empty = asyncio.run(tool.analyze("fixture", {"python"}))
            self.assertFalse([n for n in empty.nodes if "Symbol" in n.labels])
            self.assertEqual(asyncio.run(tool.get_symbol_definitions()), {})
            asyncio.run(tool.cleanup())
            self.assertEqual(asyncio.run(tool.get_symbol_definitions()), {})

    def test_source_failures_remain_visible_and_clear_previous_symbols(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            source = path / "sample.py"
            source.write_text("class PreviouslyVisible: pass\n")
            tool = TreeSitterTool(path)
            asyncio.run(tool.analyze("fixture", {"python"}))
            source.write_bytes(b"\xff\xfe")
            failed = asyncio.run(tool.analyze("fixture", {"python"}))
            self.assertEqual(
                failed.metadata.custom_metrics["analysis_status"], "failed"
            )
            self.assertFalse([n for n in failed.nodes if "Symbol" in n.labels])
            self.assertEqual(asyncio.run(tool.get_symbol_definitions()), {})
            self.assertEqual(
                failed.metadata.custom_metrics["diagnostics"][0]["code"],
                "source_unreadable",
            )
            source.write_text("class Current: pass\n")
            # A link to a file of the repository is read as that file.
            (path / "linked.py").symlink_to(source)
            linked = asyncio.run(tool.analyze("fixture", {"python"}))
            self.assertEqual(
                linked.metadata.custom_metrics["analysis_status"], "succeeded"
            )
            self.assertEqual(
                sorted(
                    (n.properties["file_path"], n.properties["name"])
                    for n in linked.nodes
                    if "Symbol" in n.labels
                ),
                [("linked.py", "Current"), ("sample.py", "Current")],
            )
            # One leaving the repository is not read, and only noted.
            (path / "linked.py").unlink()
            with tempfile.TemporaryDirectory() as other:
                outside = Path(other) / "secret.py"
                outside.write_text("class Secret: pass\n")
                (path / "linked.py").symlink_to(outside)
                noted = asyncio.run(tool.analyze("fixture", {"python"}))
            self.assertEqual(
                noted.metadata.custom_metrics["analysis_status"], "succeeded"
            )
            self.assertEqual(
                [n.properties["name"] for n in noted.nodes if "Symbol" in n.labels],
                ["Current"],
            )
            self.assertTrue(noted.metadata.warnings)

    def test_registry_instances_do_not_leak_cross_repository_state(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            (Path(a) / "sample.py").write_text("class First: pass\n")
            (Path(b) / "sample.py").write_text("class Second: pass\n")
            first = tool_registry.get_tool("tree-sitter", Path(a))
            second = tool_registry.get_tool("tree-sitter", Path(b))
            asyncio.run(first.analyze("first", {"python"}))
            asyncio.run(second.analyze("second", {"python"}))
            self.assertEqual(
                [
                    p["name"]
                    for p in asyncio.run(first.get_symbol_definitions()).values()
                ],
                ["First"],
            )
            self.assertEqual(
                [
                    p["name"]
                    for p in asyncio.run(second.get_symbol_definitions()).values()
                ],
                ["Second"],
            )


class PluginRegistryTests(unittest.TestCase):
    def test_contributions_keep_their_plugin_and_order(self):
        registry = ContributionRegistry()

        def first(r):
            r.contribute("tool.readers", "a")
            r.contribute("tool.readers", "b")

        registry.load(Plugin("one", "framework", ("python",), register=first))
        registry.load(
            Plugin(
                "two",
                "framework",
                ("go",),
                register=lambda r: r.contribute("tool.readers", "c"),
            )
        )
        self.assertEqual(
            [(c.plugin, c.value) for c in registry.contributions("tool.readers")],
            [("one", "a"), ("one", "b"), ("two", "c")],
        )
        self.assertEqual(registry.contributions("tool.other"), ())

    def test_a_plugin_loads_once(self):
        registry = ContributionRegistry()
        plugin = Plugin(
            "one", "language", ("go",), register=lambda r: r.contribute("t.x", 1)
        )
        registry.load(plugin)
        registry.load(plugin)
        self.assertEqual(len(registry.contributions("t.x")), 1)

    def test_contributions_only_while_loading(self):
        with self.assertRaises(RuntimeError):
            ContributionRegistry().contribute("t.x", 1)

    def test_a_plugin_names_its_kind_and_languages(self):
        with self.assertRaises(ValueError):
            Plugin("x", "library", ("python",))
        with self.assertRaises(ValueError):
            Plugin("x", "framework", ())

    def test_first_read_discovers_plugins_once(self):
        calls = []
        registry = ContributionRegistry(
            discover=lambda: calls.append(
                registry.load(
                    Plugin(
                        "one",
                        "framework",
                        ("python",),
                        register=lambda r: r.contribute("tool.readers", "a"),
                    )
                )
            )
        )
        self.assertEqual(
            [c.value for c in registry.contributions("tool.readers")], ["a"]
        )
        registry.contributions("tool.readers")
        self.assertEqual(len(calls), 1)


class PluginLoadingTests(unittest.TestCase):
    def test_every_plugin_module_loads(self):
        registry = load_plugins()
        self.assertEqual(
            sorted(name.split(".")[-2] for name in plugin_modules()),
            sorted(registry.plugins),
        )


class TemplateTests(unittest.TestCase):
    """The folders copied to add a plugin or a tool stay loadable."""

    def test_template_plugins_load_and_are_not_discovered(self):
        for kind in ("frameworks", "languages"):
            module = importlib.import_module(
                f"deepthought.analysis.adapters.{kind}._template.plugin"
            )
            registry = ContributionRegistry()
            registry.load(module.PLUGIN)
            self.assertEqual(list(registry.plugins), ["_template"])
        self.assertFalse([m for m in plugin_modules() if "._template." in m])

    def test_template_tool_runs_its_stages(self):
        from deepthought.analysis.tools._template.tool import TemplateTool

        with tempfile.TemporaryDirectory() as directory:
            tool = TemplateTool(Path(directory))
            self.assertTrue(asyncio.run(tool.check_availability()))
            output = asyncio.run(tool.analyze("repo"))
        self.assertEqual((output.nodes, output.relationships), ([], []))
        self.assertNotIn("_template", [m.name for m in load_tools().list_tools()])


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()
