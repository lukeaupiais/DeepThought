"""JavaScript and TypeScript calls through function values, from the pinned
Jelly call graph (deepthought.analysis.adapters.languages.typescript.callgraph)."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from deepthought.analysis.adapters.languages.typescript import callgraph as js_callgraph
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.analysis.engine.orchestrator import analyze_repository


def _pinned():
    try:
        return js_callgraph.locate_jelly()
    except js_callgraph.JellyUnavailable:
        return None


FILES = {
    "tsconfig.json": json.dumps(
        {"compilerOptions": {"module": "commonjs"}, "include": ["src"]}
    ),
    # Plugins kept in an array and hooks in a map, run later.
    "src/registry.ts": (
        "type Plugin = (input: string) => string;\n"
        "const plugins: Plugin[] = [];\n"
        "export function register(plugin: Plugin): void {\n"
        "  plugins.push(plugin);\n"
        "}\n"
        "export function runAll(input: string): string {\n"
        "  let value = input;\n"
        "  for (const plugin of plugins) {\n"
        "    value = plugin(value);\n"
        "  }\n"
        "  return value;\n"
        "}\n"
        "const hooks = new Map<string, () => void>();\n"
        "export function on(name: string, hook: () => void) {\n"
        "  hooks.set(name, hook);\n"
        "}\n"
        "export function emit(name: string) {\n"
        "  const hook = hooks.get(name);\n"
        "  if (hook) hook();\n"
        "}\n"
    ),
    "src/plugins.ts": (
        "import { register, on } from './registry';\n"
        "import { expect } from 'unanalyzed';\n"
        "export function upper(s: string): string { return s.toUpperCase(); }\n"
        "export const trim = (s: string): string => s.trim();\n"
        "export function unused(s: string): string { return s; }\n"
        "export function onStart(): void {}\n"
        "register(upper);\n"
        "register(trim);\n"
        "on('start', onStart);\n"
        # A function handed to code that is not analyzed is not called here.
        "expect(unused);\n"
    ),
    "src/main.ts": (
        "import './plugins';\n"
        "import { runAll, emit } from './registry';\n"
        "runAll(' a ');\n"
        "emit('start');\n"
    ),
}


class LocateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory)

    def test_missing_tool_is_an_error(self):
        with self.assertRaisesRegex(js_callgraph.JellyUnavailable, "needs npm"):
            js_callgraph.locate_jelly(
                {"PATH": self.directory, "DEEPTHOUGHT_CACHE": self.directory}
            )

    def test_another_version_is_refused(self):
        fake = Path(self.directory) / "jelly"
        fake.write_text("#!/bin/sh\necho 0.1.0\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        with self.assertRaisesRegex(
            js_callgraph.JellyUnavailable, "0.13.0 is required"
        ):
            js_callgraph.locate_jelly(
                {js_callgraph.JELLY_ENVIRONMENT_VARIABLE: str(fake), "PATH": ""}
            )


@unittest.skipUnless(_pinned(), "Install the pinned Jelly")
@unittest.skipUnless(
    os.environ.get("DEEPTHOUGHT_SCIP_TYPESCRIPT") or shutil.which("scip-typescript"),
    "Install the pinned scip-typescript",
)
class PointsToTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name, text in FILES.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def test_calls_through_values_reach_the_functions_that_flow_there(self):
        result = analyze_repository(self.root, repository_id="r")
        calls = js_callgraph.points_to_calls(
            self.root, js_callgraph.analyzed_scripts(result), _pinned()
        )
        symbols = {d.id: d.symbol for d in result.definitions}
        sites = {s.id: s for s in result.call_sites}
        bound = js_callgraph.bind_points_to_calls(result, calls, self.root)
        self.assertEqual(
            sorted(
                (sites[s].file, sites[s].line, sites[s].callee, symbols[t])
                for s, targets in bound.items()
                if sites[s].file == "src/registry.ts"
                for t in targets
            ),
            # Not unused, which is only handed to code that is not analyzed.
            [
                ("src/registry.ts", 9, "plugin", "trim"),
                ("src/registry.ts", 9, "plugin", "upper"),
                ("src/registry.ts", 19, "hook", "onStart"),
            ],
        )
        self.assertNotIn(
            "unused", {symbols[t] for targets in bound.values() for t in targets}
        )

    def test_an_awaited_call_with_type_arguments_is_bound(self):
        # The grammar reads ``await f<T>(...)`` as a call of ``await f``:
        # the parsed call starts at the keyword, Jelly's after it.
        (self.root / "src/query.ts").write_text(
            "async function query<T>(sql: string): Promise<T> {\n"
            "  return null as T;\n"
            "}\n"
            "export default { query };\n"
        )
        (self.root / "src/reports.ts").write_text(
            "import db from './query';\n"
            "export async function report() {\n"
            "  const { query } = db;\n"
            "  const rows = await query<\n"
            "    { name: string }[]\n"
            "  >('select 1');\n"
            "  const total = await query<{ n: number }>('select 2');\n"
            "  return [rows, total];\n"
            "}\n"
        )
        result = analyze_repository(self.root, repository_id="r")
        calls = js_callgraph.points_to_calls(
            self.root, js_callgraph.analyzed_scripts(result), _pinned()
        )
        symbols = {d.id: d.symbol for d in result.definitions}
        sites = {s.id: s for s in result.call_sites}
        bound = js_callgraph.bind_points_to_calls(result, calls, self.root)
        self.assertEqual(
            sorted(
                (sites[s].line, symbols[t])
                for s, targets in bound.items()
                if sites[s].file == "src/reports.ts"
                for t in targets
            ),
            [(4, "query"), (7, "query")],
        )

    def test_graph_edges_only_for_calls_no_other_rule_links(self):
        output = asyncio.run(
            TreeSitterTool(self.root).analyze("r", languages=["typescript"])
        )
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.properties["callee"],
                r.target_match["qualified_name"].split("::")[2],
                r.properties["producer"],
            )
            for r in output.relationships
            if r.type == "CALLS"
            and r.properties.get("rule_id") == js_callgraph.JS_CALL_POINTS_TO
        )
        self.assertEqual(
            edges,
            [
                ("emit", "hook", "onStart", js_callgraph.JELLY_TOOL),
                ("runAll", "plugin", "trim", js_callgraph.JELLY_TOOL),
                ("runAll", "plugin", "upper", js_callgraph.JELLY_TOOL),
            ],
        )
        metrics = output.metadata.custom_metrics["js_points_to_calls"]
        self.assertEqual(
            (metrics["sites"], metrics["edges"], metrics["error"]), (2, 3, None)
        )


LITERAL = """export function run(fn: () => number) {
  return fn();
}
export function handle() {
  return run(() => 1);
}
"""


class LiteralTests(unittest.TestCase):
    def test_a_call_running_an_arrow_function_names_the_code_holding_it(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "a.ts").write_text(LITERAL)
        result = analyze_repository(root, repository_id="r", languages=("typescript",))
        (site,) = [s for s in result.call_sites if s.callee == "fn"]
        arrow = LITERAL.splitlines()[4].index("() => 1")

        def call(line, start, end_line, end):
            return js_callgraph.PointsToCall(
                "a.ts",
                site.line,
                site.column,
                site.end_line,
                site.end_column,
                "a.ts",
                line,
                start,
                end_line,
                end,
            )

        found = js_callgraph.literal_points_to_calls(
            result,
            [
                call(5, arrow, 5, arrow + 7),
                # A declared function is bound, not a literal.
                call(1, 7, 3, 1),
            ],
            root,
        )
        names = {d.id: d.symbol for d in result.definitions}
        self.assertEqual(
            {s: [(names[d], a, b) for d, a, b in held] for s, held in found.items()},
            {site.id: [("handle", 5, 5)]},
        )


class MemoryTests(unittest.TestCase):
    def test_heap_limit_follows_free_memory(self):
        # Jelly's heap gets a share of the memory free when it starts, so a
        # project too large ends Jelly with a heap error, not the system
        # killing it.
        with mock.patch.object(
            js_callgraph, "available_memory", return_value=10000 << 20
        ):
            environ = js_callgraph.jelly_environment({"NODE_OPTIONS": "--trace-gc"})
        self.assertEqual(
            environ["NODE_OPTIONS"], "--trace-gc --max-old-space-size=6000"
        )
        with mock.patch.object(
            js_callgraph, "available_memory", return_value=100 << 20
        ):
            environ = js_callgraph.jelly_environment({})
        self.assertEqual(environ["NODE_OPTIONS"], "--max-old-space-size=512")

    def test_a_heap_limit_given_is_kept(self):
        given = {"NODE_OPTIONS": "--max-old-space-size=2048"}
        with mock.patch.object(
            js_callgraph, "available_memory", return_value=100 << 20
        ):
            self.assertEqual(js_callgraph.jelly_environment(given), given)
        with mock.patch.object(js_callgraph, "available_memory", return_value=None):
            self.assertEqual(js_callgraph.jelly_environment({"A": "b"}), {"A": "b"})

    def test_a_program_running_alone_raises_a_smaller_heap_limit_given(self):
        given = {"NODE_OPTIONS": "--trace-gc --max-old-space-size=8192"}
        with mock.patch.object(
            js_callgraph, "available_memory", return_value=12000 << 20
        ):
            raised = js_callgraph.jelly_environment(given, 0.85)
            # Jelly's own share keeps the limit given.
            kept = js_callgraph.jelly_environment(given)
        self.assertEqual(
            raised["NODE_OPTIONS"], "--trace-gc --max-old-space-size=10200"
        )
        self.assertEqual(kept, given)
        with mock.patch.object(
            js_callgraph, "available_memory", return_value=5000 << 20
        ):
            # Never lowered.
            self.assertEqual(js_callgraph.jelly_environment(given, 0.85), given)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(_pinned(), "Install the pinned Jelly")
class KeptRunTests(unittest.TestCase):
    """A finished Jelly run is kept under what it reads, so another copy of
    the same workspace is answered without running Jelly again."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        patcher = mock.patch.dict(
            os.environ, {"DEEPTHOUGHT_CACHE": str(self.base / "cache")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _copy(self, name, files):
        root = self.base / name
        for file, text in files.items():
            path = root / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return root

    def _calls(self, root):
        scripts = sorted(f for f in FILES if f.endswith(".ts"))
        runs = []
        real = js_callgraph.run_node

        def counted(*args, **kwargs):
            runs.append(args)
            return real(*args, **kwargs)

        with mock.patch.object(js_callgraph, "run_node", counted):
            calls = js_callgraph.points_to_calls(root, scripts, _pinned())
        return calls, len(runs)

    def test_a_copy_reuses_the_run_and_a_changed_file_runs_again(self):
        first, ran = self._calls(self._copy("one", FILES))
        self.assertEqual(ran, 1)
        self.assertTrue(first)
        again, ran = self._calls(self._copy("two", FILES))
        self.assertEqual((again, ran), (first, 0))
        changed = dict(FILES)
        changed["src/plugins.ts"] += "export function added(): void {}\n"
        _, ran = self._calls(self._copy("three", changed))
        self.assertEqual(ran, 1)
