"""Call targets read from SCIP indexes (deepthought.analysis.tools.scip.calls)."""

import asyncio
import dataclasses
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

import deepthought
from deepthought.core.models import Diagnostic
import deepthought.analysis.tools.tree_sitter.calls
import deepthought.analysis.tools.scip.indexers
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.analysis.engine.orchestrator import (
    analyze_repository as _analyze_repository,
)
from deepthought.analysis.tools.scip import calls as scip_calls
from deepthought.analysis.adapters.languages.typescript.modules import (
    TYPESCRIPT_TOOL,
    with_compiler_modules,
)
import test_scip_tool as fixtures

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

TS = (
    "class Box { constructor() {} }\n"
    "function helper() { return 1 }\n"
    "function over(a: string): void;\n"
    "function over(a: number): void;\n"
    "function over(a: any) {}\n"
    "function main() { const é = new Box(); helper(); over(1);"
    " function inner() {} inner(); console.log(); helper();"
    " const hh = helper; hh(); }\n"
    "export { helper as aliasName };\n"
)
# A name the index links to a declaration of another name: not suspect in
# TypeScript, where re-exports rename.
TS_ALIAS = 'import { aliasName } from "./a";\naliasName();\n'
# Not in the index: its calls keep the parser's rules.
TS_UNCOVERED = 'import { helper } from "./a";\nexport function b() { helper(); }\n'
PY_MODULE = "def thing():\n    pass\n\ndef other():\n    pass\n"
PY = (
    "from m import thing\n"
    "class A:\n"
    "    def x(self):\n"
    "        pass\n"
    "    def y(self):\n"
    '        t = "\U0001f600"; self.x()\n'
    "        thing()\n"
    "        other_name()\n"
    '        len("a")\n'
    "        self.z()\n"
    "        here()\n"
    "def here():\n"
    "    pass\n"
    "class B(A):\n"
    "    def w(self, obj):\n"
    "        self.x()\n"
    "        obj.x()\n"
    "        def inner():\n"
    "            self.x()\n"
    "        inner()\n"
)
BUILTIN = "scip-python python builtins 3 "
EXTERNAL = "scip-typescript npm typescript 5 lib/Console#log()."


def analyze_repository(root, **options):
    """The engine's analysis, with the compiler's JavaScript and TypeScript
    modules attached as the analysis tool attaches them."""
    return with_compiler_modules(_analyze_repository(root, **options), root)


class FakePyright:
    """Answers definitions from a table keyed by (file, line, UTF-16
    column), recording what it was asked."""

    tool = "pyright@1.1.409"

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def definitions(self, file, line, column):
        self.asked.append((file, line, column))
        return self.answers.get((file, line, column), [])


def _column(line, text, encoding, start=0):
    """Where ``text`` begins in ``line``, in ``encoding`` columns."""
    offset = line.index(text, start)
    if encoding == "utf-16":
        return len(line[:offset].encode("utf-16-le")) // 2
    return len(line[:offset].encode("utf-8"))


@unittest.skipUnless(fixtures.PROTOBUF, "Provision the scip extra")
class ScipCallTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.scip.proto import scip_pb2

        self.wire = scip_pb2
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "ws"
        self.root.mkdir()
        self.indexes = Path(temporary.name)

    def index(self, name, tool, documents, encoding):
        """Write an index whose documents are (path, [(line, text, symbol,
        definition, nth)]) and return it ingested, with a receipt."""
        wire = self.wire
        index = wire.Index()
        index.metadata.tool_info.name = tool
        index.metadata.tool_info.version = "1.0"
        for path, occurrences in documents:
            lines = (self.root / path).read_text().split("\n")
            document = index.documents.add(relative_path=path)
            document.position_encoding = encoding
            column_encoding = {2: "utf-16"}.get(encoding, "utf-8")
            if encoding == 0 and tool == "scip-python":
                column_encoding = "utf-16"
            for line, text, symbol, definition, nth in occurrences:
                start = -1
                for _ in range(nth + 1):
                    start = lines[line].index(text, start + 1)
                column = _column(lines[line], text, column_encoding, start)
                width = len(text.encode("utf-16-le")) // 2
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, column, column + width],
                    symbol_roles=wire.Definition if definition else 0,
                )
        path = self.indexes / f"{name}.scip"
        path.write_bytes(index.SerializeToString())
        return deepthought.ingest_scip(path, repository_id="r"), f"sha256:{name}"

    def typescript(self):
        (self.root / "a.ts").write_text(TS)
        (self.root / "b.ts").write_text(TS_UNCOVERED)
        (self.root / "c.ts").write_text(TS_ALIAS)
        p = "scip-typescript npm demo 1 a.ts/"
        return self.index(
            "ts",
            "scip-typescript",
            [
                (
                    "a.ts",
                    [
                        (0, "Box", p + "Box#", True, 0),
                        (0, "constructor", p + "Box#`<constructor>`().", True, 0),
                        (1, "helper", p + "helper().", True, 0),
                        (2, "over", p + "over().", True, 0),
                        (3, "over", p + "over().", True, 0),
                        (4, "over", p + "over().", True, 0),
                        (5, "inner", "local 3", True, 0),
                        (5, "Box", p + "Box#", False, 0),
                        (5, "helper", p + "helper().", False, 0),
                        (5, "over", p + "over().", False, 0),
                        (5, "inner", "local 3", False, 1),
                        (5, "log", EXTERNAL, False, 0),
                        # The second helper() has no occurrence.
                        # `hh` is a variable: no declaration to link.
                        (5, "hh", "local 4", True, 0),
                        (5, "hh", "local 4", False, 1),
                    ],
                ),
                ("c.ts", [(1, "aliasName", p + "helper().", False, 0)]),
            ],
            2,
        )

    def targets(self, result, binding):
        names = {d.id: (d.file, d.symbol, d.line) for d in result.definitions}
        sites = {s.id: s for s in result.call_sites}
        rows = []
        for r in binding.resolutions:
            site = sites[r.call_id]
            rows.append(
                (
                    site.file,
                    site.callee,
                    r.status,
                    names[r.target_id][1:] if r.target_id else r.reason,
                    r.rule_id if r.status == "linked" else None,
                    binding.producers.get(r.call_id),
                )
            )
        return sorted(rows, key=str)

    def test_go_builtins_and_missing_dependencies_are_named(self):
        (self.root / "go.mod").write_text("module example.com/m\n")
        (self.root / "a.go").write_text(
            "package m\n\n"
            'import "example.com/dep"\n\n'
            "func F(err error, b []byte) {\n"
            "\t_ = len(b)\n"
            "\t_ = string(b)\n"
            "\t_ = err.Error()\n"
            "\tdep.Run()\n"
            "\tF(err, b)\n"
            "\tb.Other()\n"
            "\t_ = unsafe.Pointer(&b)\n"
            "\tsub.Go()\n"
            "}\n"
        )
        result = analyze_repository(self.root, repository_id="r", languages=("go",))
        p = "scip-go gomod example.com/m 0 `example.com/m`/"
        occurrences = [
            (4, "F", p + "F().", True, 0),
            (9, "F", p + "F().", False, 0),
            # The import resolved, but nothing at Run: the package's types
            # were not loaded.
            (8, "dep", "scip-go gomod example.com/dep v1 `example.com/dep`/", False, 0),
            # unsafe is the compiler's: none of its members has a symbol.
            (
                11,
                "unsafe",
                "scip-go gomod github.com/golang/go/src go1.26 unsafe/",
                False,
                0,
            ),
            # A package of the workspace's own module, not loaded.
            (12, "sub", "scip-go gomod example.com/m 0 `example.com/m/sub`/", False, 0),
        ]
        ingested = self.index("go", "scip-go", [("a.go", occurrences)], 1)

        def reasons(index):
            binding = scip_calls.bind_calls(result, [index], self.root)
            sites = {s.id: s.callee for s in result.call_sites}
            return sorted(
                (sites[r.call_id], r.status if r.status == "linked" else r.reason)
                for r in binding.resolutions
            )

        builtin = scip_calls.GO_BUILTIN
        self.assertEqual(
            reasons(ingested),
            [
                ("F", "linked"),
                ("b.Other", "scip_no_occurrence"),
                # A module the workspace does not define is outside its
                # code, loaded or not.
                ("dep.Run", scip_calls.EXTERNAL),
                ("err.Error", builtin),
                ("len", builtin),
                ("string", builtin),
                ("sub.Go", scip_calls.PACKAGE_NOT_LOADED),
                ("unsafe.Pointer", builtin),
            ],
        )
        # An index made without the module's dependencies cannot type a
        # call into them: the reason says so, and builtins stay builtins.
        missing = deepthought.analysis.tools.scip.indexers.missing_dependencies(
            {
                "indexer": "scip-go",
                "module": "svc",
                "dependencies": {
                    "status": "failed",
                    "failed": [],
                    "detail": "go: example.com/dep@v1.0.0: not found\n",
                },
            }
        )
        self.assertEqual(missing.code, "dependencies_unavailable")
        self.assertIn("scip-go (svc): dependencies failed", missing.message)
        self.assertIn("example.com/dep@v1.0.0: not found", missing.message)
        index, receipt = ingested
        without = deepthought.analysis.tools.scip.indexers.with_diagnostic(
            index, missing
        )
        self.assertEqual(without.status, "partial")
        self.assertEqual(
            reasons((without, receipt)),
            [
                ("F", "linked"),
                ("b.Other", scip_calls.DEPENDENCIES_UNAVAILABLE),
                ("dep.Run", scip_calls.DEPENDENCIES_UNAVAILABLE),
                ("err.Error", scip_calls.DEPENDENCIES_UNAVAILABLE),
                ("len", builtin),
                ("string", builtin),
                ("sub.Go", scip_calls.DEPENDENCIES_UNAVAILABLE),
                ("unsafe.Pointer", builtin),
            ],
        )
        self.assertIsNone(
            deepthought.analysis.tools.scip.indexers.missing_dependencies(
                {"indexer": "scip-go", "dependencies": {"status": "downloaded"}}
            )
        )

    def test_a_package_left_out_marks_only_the_files_importing_it(self):
        # Everything installed except a package its host refused: a call with
        # no occurrence is put down to missing dependencies only in a file
        # that imports that package.
        index, receipt = self.typescript()
        run = {
            "indexer": "scip-typescript",
            "dependencies": {
                "status": "partial",
                "installs": [{"directory": ".", "status": "installed"}],
                "unreachable_dependencies": [
                    {"package": ".", "name": "@acme/kit", "spec": "github:a/kit"}
                ],
            },
        }
        self.assertEqual(
            deepthought.analysis.tools.scip.indexers.left_out_packages(run),
            ("@acme/kit",),
        )
        index = deepthought.analysis.tools.scip.indexers.with_diagnostic(
            index, deepthought.analysis.tools.scip.indexers.missing_dependencies(run)
        )
        index = deepthought.analysis.tools.scip.indexers.with_diagnostic(
            index,
            Diagnostic(
                deepthought.analysis.tools.scip.indexers.DEPENDENCY_LEFT_OUT,
                "@acme/kit",
            ),
        )

        def no_occurrence():
            result = analyze_repository(
                self.root, repository_id="r", languages=("typescript",)
            )
            binding = scip_calls.bind_calls(result, [(index, receipt)], self.root)
            return [
                r.reason
                for r in binding.resolutions
                if r.reason
                in (scip_calls.NO_OCCURRENCE, scip_calls.DEPENDENCIES_UNAVAILABLE)
            ]

        self.assertEqual(no_occurrence(), [scip_calls.NO_OCCURRENCE])
        with open(self.root / "a.ts", "a") as source:
            source.write('import { Kit } from "@acme/kit/editor";\n')
        self.assertEqual(no_occurrence(), [scip_calls.DEPENDENCIES_UNAVAILABLE])
        # Anything else missing (a directory that did not install) leaves
        # every file without its dependencies.
        run["dependencies"]["installs"].append({"directory": "web", "status": "failed"})
        self.assertEqual(
            deepthought.analysis.tools.scip.indexers.left_out_packages(run), ()
        )

    def test_typescript_rules_encodings_and_uncovered_files(self):
        ingested = self.typescript()
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root)
        tool = ("scip-typescript@1.0", "sha256:ts")
        self.assertEqual(
            self.targets(result, binding),
            sorted(
                [
                    # A class constructed links to its constructor; the
                    # column after "é" is read in UTF-16 code units.
                    (
                        "a.ts",
                        "Box",
                        "linked",
                        ("Box.constructor", 1),
                        scip_calls.SCIP_CALL_CONSTRUCTOR,
                        tool,
                    ),
                    (
                        "a.ts",
                        "helper",
                        "linked",
                        ("helper", 2),
                        scip_calls.SCIP_CALL_OCCURRENCE,
                        tool,
                    ),
                    # A covered call with no occurrence is not given the
                    # parser's target.
                    ("a.ts", "helper", "unresolved", "scip_no_occurrence", None, tool),
                    (
                        "a.ts",
                        "over",
                        "linked",
                        ("over", 5),
                        scip_calls.SCIP_CALL_OVERLOAD_IMPLEMENTATION,
                        tool,
                    ),
                    (
                        "a.ts",
                        "inner",
                        "linked",
                        ("main.inner", 6),
                        scip_calls.SCIP_CALL_LOCAL_SYMBOL,
                        tool,
                    ),
                    ("a.ts", "console.log", "unresolved", "scip_external", None, tool),
                    (
                        "a.ts",
                        "hh",
                        "unresolved",
                        "scip_target_not_declaration",
                        None,
                        tool,
                    ),
                    (
                        "c.ts",
                        "aliasName",
                        "linked",
                        ("helper", 2),
                        scip_calls.SCIP_CALL_OCCURRENCE,
                        tool,
                    ),
                    # b.ts is not covered. It imports `helper`, which a.ts
                    # exports only as `aliasName`: the compiler binds nothing.
                    (
                        "b.ts",
                        "helper",
                        "unresolved",
                        "imported_name_not_declared",
                        None,
                        None,
                    ),
                ],
                key=str,
            ),
        )
        # Where both link, they agree; the parser links the second helper()
        # that the index has nothing for. Uncovered b.ts is not compared.
        self.assertEqual(
            [d.row() for d in binding.disagreements],
            [
                "a.ts\t6\thelper\t-\t0\ta.ts\t2\tscip_no_occurrence\t"
                "tree-sitter.call-lexical-name"
            ],
        )

    def test_scored_with_an_index_and_disagreements_written(self):
        self.typescript()
        import ground_truth

        index = self.indexes / "ts.scip"
        truth = self.indexes / "truth.tsv"
        truth.write_text("a.ts\t6\thelper\ta.ts\t2\tcallable\n")
        written = self.indexes / "disagreements.tsv"
        out = io.StringIO()
        with redirect_stdout(out):
            ground_truth.main(
                [
                    "score",
                    str(self.root),
                    str(truth),
                    "--language",
                    "typescript",
                    "--scip",
                    str(index),
                    "--disagreements",
                    str(written),
                ]
            )
        report = json.loads(out.getvalue())
        self.assertEqual(
            (report["confirmed"], report["by_rule"]["scip.call-occurrence"]),
            (1, {"confirmed": 1, "not_indexed": 1}),
        )
        self.assertEqual(
            written.read_text().splitlines(),
            [
                "# " + "\t".join(ground_truth.DISAGREEMENT_COLUMNS),
                "a.ts\t6\thelper\t-\t0\ta.ts\t2\tscip_no_occurrence\t"
                "tree-sitter.call-lexical-name",
            ],
        )

    def test_calls_on_results_are_recorded_for_the_index_only(self):
        if True:
            root = self.root
            files = {
                "a.ts": "class K { m() {} }\n"
                "function make() { return new K() }\n"
                "class S extends K { n() { super.m(); } }\n"
                "make().m(); new K().m(); xs[0].m(); a?.b(); make()?.m();"
                " (make()).m(); make().m.call(); f?.();\n"
                # A parenthesized receiver no name describes is `(…)`;
                # receivers of other shapes are not recorded.
                "(a as any)().m(); new (f())().m(); (a as any)[0].m(); f?.().m();\n"
                "(a ? new K() : make()).m(); `x`.trim();\n",
                "b.py": "def f():\n    pass\n"
                "f().g()\nxs[0].m()\na.b().c.d()\n(f()).g()\n(a or b).m()\n",
            }
            for name, text in files.items():
                Path(root, name).write_text(text)
            result = analyze_repository(
                root, repository_id="r", languages=("typescript", "python")
            )
            parsed = {
                r.call_id: r
                for r in deepthought.analysis.tools.tree_sitter.calls.resolve_calls(
                    result
                )
            }
            chained = sorted(
                (s.file, s.callee, s.callee_at, parsed[s.id].status)
                for s in result.call_sites
                if any(mark in s.callee for mark in ("(", "[", "?", "super"))
            )
            # No name-binding rule reads them: each is left unlinked.
            self.assertEqual(
                chained,
                sorted(
                    [
                        ("a.ts", "super.m", (3, 32), "unresolved"),
                        ("a.ts", "make().m", (4, 7), "unresolved"),
                        ("a.ts", "new K().m", (4, 20), "unresolved"),
                        ("a.ts", "xs[].m", (4, 31), "unresolved"),
                        ("a.ts", "a?.b", (4, 39), "unresolved"),
                        ("a.ts", "make()?.m", (4, 52), "unresolved"),
                        ("a.ts", "make().m", (4, 66), "unresolved"),
                        ("a.ts", "make().m.call", (4, 80), "unresolved"),
                        ("a.ts", "f?.().m", (5, 60), "unresolved"),
                        ("a.ts", "(…)().m", (5, 13), "unresolved"),
                        ("a.ts", "(…)[].m", (5, 49), "unresolved"),
                        ("a.ts", "(…).m", (6, 23), "unresolved"),
                        ("b.py", "(…).m", (7, 9), "unresolved"),
                        ("b.py", "f().g", (3, 4), "unresolved"),
                        ("b.py", "xs[].m", (4, 6), "unresolved"),
                        ("b.py", "a.b().c.d", (5, 8), "unresolved"),
                        ("b.py", "f().g", (6, 6), "unresolved"),
                    ]
                ),
            )
            p = "scip-typescript npm demo 1 a.ts/"
            ingested = self.index(
                "chain",
                "scip-typescript",
                [
                    (
                        "a.ts",
                        [
                            (0, "K", p + "K#", True, 0),
                            (0, "m", p + "K#m().", True, 0),
                            (2, "m()", p + "K#m().", False, 0),
                            (3, "m()", p + "K#m().", False, 0),
                            (3, "m()", p + "K#m().", False, 1),
                        ],
                    )
                ],
                2,
            )
            binding = scip_calls.bind_calls(result, [ingested], root)
            sites = {s.id: s for s in result.call_sites}
            # The index binds them.
            self.assertEqual(
                sorted(
                    (sites[r.call_id].callee, sites[r.call_id].line)
                    for r in binding.resolutions
                    if r.rule_id == scip_calls.SCIP_CALL_OCCURRENCE
                ),
                [("make().m", 4), ("new K().m", 4), ("super.m", 3)],
            )

    def test_indexes_of_one_indexer_share_global_symbols(self):
        (self.root / "a.ts").write_text("export function helper() {}\n")
        (self.root / "c.ts").write_text(
            'import { helper } from "./a";\nhelper();\nfunction k() {}\nk();\n'
        )
        p = "scip-typescript npm demo 1 a.ts/"
        first = self.index(
            "first",
            "scip-typescript",
            [("a.ts", [(0, "helper", p + "helper().", True, 0)])],
            2,
        )
        # A second pass over files outside the first's project; its local
        # symbol does not reach the first index's documents.
        second = self.index(
            "second",
            "scip-typescript",
            [
                (
                    "c.ts",
                    [
                        (1, "helper", p + "helper().", False, 0),
                        (2, "k", "local 0", True, 0),
                        (3, "k", "local 0", False, 0),
                    ],
                )
            ],
            2,
        )
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, [first, second], self.root)
        self.assertEqual(
            [row[1:5] for row in self.targets(result, binding)],
            [
                ("helper", "linked", ("helper", 1), scip_calls.SCIP_CALL_OCCURRENCE),
                ("k", "linked", ("k", 3), scip_calls.SCIP_CALL_LOCAL_SYMBOL),
            ],
        )

    def test_a_workspace_package_built_output_resolves_to_its_source(self):
        # The app imports a sibling workspace package whose `types` point
        # at its build output; the index names the output's declaration
        # file (lib/client.d.ts), which the repository does not hold, at a
        # version other than the workspace's.
        (self.root / "client" / "src").mkdir(parents=True)
        (self.root / "client" / "src" / "client.ts").write_text(
            "export class Client {\n  getChannel() {}\n}\n"
        )
        (self.root / "app").mkdir()
        (self.root / "app" / "a.ts").write_text(
            'import { Client } from "@x/client";\n'
            "new Client().getChannel();\n"
            "new Client().close();\n"
        )
        source = "scip-typescript npm @x/client 1.2.0 src/`client.ts`/"
        built = "scip-typescript npm @x/client 1.1.0 lib/`client.d.ts`/"
        client = self.index(
            "client",
            "scip-typescript",
            [
                (
                    "client/src/client.ts",
                    [
                        (0, "Client", source + "Client#", True, 0),
                        (1, "getChannel", source + "Client#getChannel().", True, 0),
                    ],
                )
            ],
            2,
        )
        app = self.index(
            "app",
            "scip-typescript",
            [
                (
                    "app/a.ts",
                    [
                        (1, "getChannel", built + "Client#getChannel().", False, 0),
                        # No source declares close(): still outside.
                        (2, "close", built + "Client#close().", False, 0),
                    ],
                )
            ],
            2,
        )
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, [client, app], self.root)
        rows = {row[1]: row[2:4] for row in self.targets(result, binding)}
        self.assertEqual(
            rows["new Client().getChannel"], ("linked", ("Client.getChannel", 2))
        )
        self.assertEqual(
            rows["new Client().close"], ("unresolved", scip_calls.EXTERNAL)
        )

    def test_declaration_symbols_take_the_closest_source_path(self):
        from types import SimpleNamespace

        def definitions(root=None):
            found = scip_calls.SharedDefinitions(root)
            for path in (
                "src/a/`util.ts`/f().",
                "src/b/`util.ts`/f().",
                "`util.ts`/f().",
            ):
                file = "pkg/" + path.split("`/", 1)[0].replace("`", "")
                found[(package + path,)].append(SimpleNamespace(file=file))
            return found

        package = "scip-typescript npm @x/client 1.0.0 "
        built = (package + "lib/b/`util.d.ts`/f().",)
        self.assertEqual(
            [d.file for d in definitions().get(built)], ["pkg/src/b/util.ts"]
        )
        # Two equally close sources: none chosen.
        self.assertIsNone(definitions().get((package + "lib/c/`util.d.ts`/f().",)))
        # Another package's declaration file is not the repository's.
        self.assertIsNone(
            definitions().get(
                ("scip-typescript npm other 1.0.0 lib/b/`util.d.ts`/f().",)
            )
        )
        # A declaration file the workspace holds is the repository's own.
        (self.root / "pkg" / "lib" / "b").mkdir(parents=True)
        (self.root / "pkg" / "lib" / "b" / "util.d.ts").write_text("")
        self.assertIsNone(definitions(self.root).get(built))

    def test_impact_follows_calls_bound_from_an_index(self):
        import ground_truth

        (self.root / "a.ts").write_text(
            "class P { m() {} }\nfunction use(p: any) { p.m(); }\n"
        )
        q = "scip-typescript npm demo 1 a.ts/"
        self.index(
            "impact",
            "scip-typescript",
            [
                (
                    "a.ts",
                    [
                        (0, "P", q + "P#", True, 0),
                        (0, "m", q + "P#m().", True, 0),
                        (1, "use", q + "use().", True, 0),
                        (1, "m()", q + "P#m().", False, 0),
                    ],
                )
            ],
            2,
        )
        calls = self.indexes / "calls.tsv"
        calls.write_text("a.ts\t2\tm\ta.ts\t1\tcallable\n")
        impact = self.indexes / "impact.tsv"
        impact.write_text("a.ts\t1\tm\ta.ts\t2\tuse\t1\n")

        def scored(*extra):
            out = io.StringIO()
            with redirect_stdout(out):
                ground_truth.main(
                    [
                        "score",
                        str(self.root),
                        str(calls),
                        "--language",
                        "typescript",
                        "--impact",
                        str(impact),
                        *extra,
                    ]
                )
            found = json.loads(out.getvalue())["impact"]
            return found["confirmed"], found["missed"]

        # The parser leaves `p.m()` open; the index links it.
        self.assertEqual(scored(), (0, 1))
        self.assertEqual(scored("--scip", str(self.indexes / "impact.scip")), (1, 0))

    def test_calls_the_index_calls_external_keep_the_compilers_binding(self):
        files = {
            "lib.ts": "export function run() {}\nexport function other() {}\n",
            "index.ts": "export { other as again } from './lib';\n",
            "types.d.ts": "export declare function typed(): void;\n",
            "main.ts": (
                "import { run, run as go } from './lib';\n"
                "import * as m from './lib';\n"
                "run(); m.other(); go(); log(); again(); typed();\n"
                "function log() {}\n"
                "import { again } from './index';\n"
                "import { typed } from './types';\n"
                "let h = run;\n"
                "h();\n"
                "import { other as third } from './lib';\n"
                "third();\n"
            ),
            "c.py": "def f():\n    pass\n",
            "b.py": "from c import f\nf()\n",
        }
        for name, text in files.items():
            (self.root / name).write_text(text)
        # The index names ./lib's exports by a package it does not define,
        # as scip-typescript does for a package that imports itself.
        outside = "scip-typescript npm self 1 lib.ts/"
        ts = self.index(
            "ts",
            "scip-typescript",
            [
                (
                    "main.ts",
                    [
                        (0, "go", "local 1", True, 0),
                        (2, "run", outside + "run().", False, 0),
                        (2, "other", outside + "other().", False, 0),
                        (2, "go", "local 1", False, 0),
                        (2, "log", outside + "log().", False, 0),
                        (2, "again", outside + "other().", False, 0),
                        (2, "typed", outside + "typed().", False, 0),
                        (6, "h", "local 2", True, 0),
                        (7, "h", "local 2", False, 0),
                    ],
                ),
                ("lib.ts", []),
            ],
            2,
        )
        py = self.index(
            "py",
            "scip-python",
            [("b.py", [(1, "f", "scip-python python c 1 c/f().", False, 0)])],
            2,
        )
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript", "python")
        )
        binding = scip_calls.bind_calls(result, [ts, py], self.root)
        names = {d.id: d.symbol for d in result.definitions}
        sites = {s.id: s for s in result.call_sites}
        found = {
            (sites[r.call_id].file, sites[r.call_id].callee): (
                names.get(r.target_id),
                r.rule_id,
                r.reason,
                binding.resolver(r.call_id),
            )
            for r in binding.resolutions
        }
        self.assertEqual(
            found,
            {
                # The compiler resolves ./lib in the workspace: its binding
                # stands where the index calls the symbol external.
                ("main.ts", "run"): (
                    "run",
                    deepthought.analysis.tools.tree_sitter.calls.CALL_IMPORTED_NAME,
                    None,
                    "typescript",
                ),
                ("main.ts", "m.other"): (
                    "other",
                    deepthought.analysis.tools.tree_sitter.calls.CALL_MODULE_ATTRIBUTE,
                    None,
                    "typescript",
                ),
                ("main.ts", "again"): (
                    "other",
                    deepthought.analysis.tools.tree_sitter.calls.CALL_TS_COMPILER_EXPORT,
                    None,
                    "typescript",
                ),
                ("main.ts", "typed"): (
                    "typed",
                    deepthought.analysis.tools.tree_sitter.calls.CALL_TS_DECLARATION_FILE,
                    None,
                    "typescript",
                ),
                # The index's target is the import's own local binding,
                # which it does not follow: the compiler's binding stands.
                ("main.ts", "go"): (
                    "run",
                    deepthought.analysis.tools.tree_sitter.calls.CALL_IMPORTED_NAME,
                    None,
                    "typescript",
                ),
                # A target the index defines but the parser does not
                # declare, and a call no import binds, stay the index's.
                ("main.ts", "h"): (
                    None,
                    None,
                    scip_calls.NOT_DECLARATION,
                    "scip",
                ),
                ("main.ts", "log"): (None, None, scip_calls.EXTERNAL, "scip"),
                # Nor does a call the index has no reference at.
                ("main.ts", "third"): (
                    None,
                    None,
                    scip_calls.NO_OCCURRENCE,
                    "scip",
                ),
                # Only JavaScript and TypeScript imports are the compiler's.
                ("b.py", "f"): (None, None, scip_calls.EXTERNAL, "scip"),
            },
        )
        self.assertNotIn(
            next(i for i, s in sites.items() if s.callee == "run"), binding.producers
        )

    def test_calls_the_compiler_binds_count_as_its_coverage(self):
        files = {
            "lib.ts": "export function run() {}\nexport function other() {}\n",
            "index.ts": "export { other as again } from './lib';\n",
            # The index calls run external; the compiler's link stands.
            "y.ts": "import { run } from './lib';\nrun();\n",
            # No index: a call bound through the compiler's exports.
            "x.ts": "import { again } from './index';\nagain();\n",
            # No index: a call the parser's name rules bind, and an import
            # the compiler finds no module for.
            "z.ts": "import { nope } from './missing';\nfunction f() {}\nf();\n",
        }
        for name, text in files.items():
            (self.root / name).write_text(text)
        ts = self.index(
            "ts",
            "scip-typescript",
            [
                (
                    "y.ts",
                    [(1, "run", "scip-typescript npm self 1 lib.ts/run().", False, 0)],
                )
            ],
            2,
        )
        output = asyncio.run(
            TreeSitterTool(self.root).analyze(
                "r", languages=["typescript"], scip_indexes=[ts]
            )
        )
        calls = next(
            n.properties
            for n in output.nodes
            if n.labels == ["EdgeCoverage"] and n.properties["family"] == "CALLS"
        )
        self.assertEqual(
            {k: calls[k] for k in ("status", "resolver", "files", "files_linked")},
            {
                "status": "partial",
                "resolver": [
                    f"tree-sitter@{deepthought.__version__}",
                    TYPESCRIPT_TOOL,
                ],
                "files": 3,
                "files_linked": 2,
            },
        )
        imports = next(
            n.properties
            for n in output.nodes
            if n.labels == ["EdgeCoverage"] and n.properties["family"] == "IMPORTS"
        )
        # Resolved or not, the compiler decided every import.
        self.assertEqual(
            {k: imports[k] for k in ("status", "resolver", "linked", "unresolved")},
            {
                "status": "linked",
                "resolver": [TYPESCRIPT_TOOL],
                "linked": 3,
                "unresolved": 1,
            },
        )

    def test_without_indexes_the_parser_resolves_every_call(self):
        (self.root / "a.ts").write_text(TS)
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, (), self.root)
        self.assertEqual(
            binding.resolutions,
            tuple(deepthought.analysis.tools.tree_sitter.calls.resolve_calls(result)),
        )
        self.assertEqual((binding.producers, binding.disagreements), ({}, ()))

    def test_python_suspect_targets_are_answered_by_pyright(self):
        (self.root / "m.py").write_text(PY_MODULE)
        (self.root / "c.py").write_text(PY)
        m = "scip-python python demo 1 m/"
        c = "scip-python python demo 1 c/"
        ingested = self.index(
            "py",
            "scip-python",
            [
                (
                    "m.py",
                    [
                        (0, "thing", m + "thing().", True, 0),
                        (3, "other", m + "other().", True, 0),
                    ],
                ),
                (
                    "c.py",
                    [
                        (1, "A", c + "A#", True, 0),
                        (2, "x", c + "A#x().", True, 0),
                        (4, "y", c + "A#y().", True, 0),
                        # scip-python 0.6.8 names a builtin for self.x()
                        # and follows a re-export to the wrong function.
                        (5, "x", BUILTIN + "x().", False, 0),
                        (6, "thing", m + "other().", False, 0),
                        # A different name with no import explaining it.
                        (7, "other_name", m + "other().", False, 0),
                        # Builtins the class does not declare stay external.
                        (8, "len", BUILTIN + "len().", False, 0),
                        (9, "z", BUILTIN + "z().", False, 0),
                        # The written name, declared in the file.
                        (10, "here", c + "here().", False, 0),
                        (11, "here", c + "here().", True, 0),
                        (13, "B", c + "B#", True, 0),
                        (14, "w", c + "B#w().", True, 0),
                        # Declared by a base class: suspect.
                        (15, "x", BUILTIN + "x().", False, 0),
                        # Not called on self: an external target stands.
                        (16, "x", BUILTIN + "x().", False, 0),
                        # self in a function nested in a method.
                        (18, "x", BUILTIN + "x().", False, 0),
                    ],
                ),
            ],
            0,
        )
        result = analyze_repository(self.root, repository_id="r", languages=("python",))
        with self.assertRaisesRegex(ValueError, "requires pyright"):
            scip_calls.bind_calls(result, [ingested], self.root)
        lines = PY.splitlines()

        def at(line, text, start=0):
            return ("c.py", line, _column(lines[line - 1], text, "utf-16", start))

        x6, x16, x19 = at(6, "x()"), at(16, "x()"), at(19, "x()")
        pyright = FakePyright(
            {
                x6: [("c.py", 3, 8)],
                x16: [("c.py", 3, 8)],
                x19: [("c.py", 3, 8)],
                at(7, "thing"): [("m.py", 1, 4)],
                at(20, "inner"): [("c.py", 18, 12)],
            }
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root, pyright)
        rows = {(row[1], row[2]): row for row in self.targets(result, binding)}
        tool = ("scip-python@1.0", "sha256:py")
        answered = ("pyright@1.1.409", "sha256:py")
        # Pyright answers the suspect targets and the call with no
        # occurrence; columns are UTF-16, after the emoji too.
        self.assertEqual(x6[2], len('        t = "') + 2 + len('"; self.'))
        self.assertEqual(
            sorted(pyright.asked),
            sorted(
                [x6, x16, x19, at(7, "thing"), at(8, "other_name"), at(20, "inner")]
            ),
        )
        self.assertEqual(
            rows[("thing", "linked")][3:],
            (("thing", 1), scip_calls.PYRIGHT_CALL_DEFINITION, answered),
        )
        self.assertEqual(
            rows[("inner", "linked")][3:],
            (("B.w.inner", 18), scip_calls.PYRIGHT_CALL_DEFINITION, answered),
        )
        # Pyright gives nothing: unresolved, from pyright.
        self.assertEqual(
            rows[("other_name", "unresolved")][3:],
            (scip_calls.PYRIGHT_NO_DEFINITION, None, answered),
        )
        self.assertEqual(rows[("len", "unresolved")][3], "scip_external")
        self.assertEqual(rows[("self.z", "unresolved")][3], "scip_external")
        self.assertEqual(rows[("obj.x", "unresolved")][3], "scip_external")
        self.assertEqual(
            rows[("here", "linked")][3:],
            (("here", 12), scip_calls.SCIP_CALL_OCCURRENCE, tool),
        )
        sites = {s.id: s for s in result.call_sites}
        self.assertEqual(
            sorted(
                (sites[r.call_id].callee, binding.resolver(r.call_id))
                for r in binding.resolutions
                if sites[r.call_id].callee in {"thing", "here", "len"}
            ),
            [("here", "scip"), ("len", "scip"), ("thing", "pyright")],
        )
        # Inherited, and from a function nested in a method, too.
        self.assertEqual(
            [row[3:] for row in self.targets(result, binding) if row[1] == "self.x"],
            [(("A.x", 3), scip_calls.PYRIGHT_CALL_DEFINITION, answered)] * 3,
        )
        # Pyright and the parser agree on every call here.
        self.assertEqual(binding.disagreements, ())

    def test_nested_functions_sharing_a_symbol_are_answered_by_pyright(self):
        # scip-python 0.6.8 names a function nested in a method by the
        # class alone, so both `decorator`s are one symbol.
        source = (
            "class G:\n"
            "    def command(self):\n"
            "        def decorator(f):\n"
            "            return f\n"
            "        return decorator(1)\n"
            "    def group(self):\n"
            "        def decorator(f):\n"
            "            return f\n"
            "        return decorator(2)\n"
        )
        (self.root / "g.py").write_text(source)
        g = "scip-python python demo 1 g/"
        ingested = self.index(
            "nested",
            "scip-python",
            [
                (
                    "g.py",
                    [
                        (0, "G", g + "G#", True, 0),
                        (1, "command", g + "G#command().", True, 0),
                        (2, "decorator", g + "G#decorator().", True, 0),
                        (4, "decorator", g + "G#decorator().", False, 0),
                        (5, "group", g + "G#group().", True, 0),
                        (6, "decorator", g + "G#decorator().", True, 0),
                        (8, "decorator", g + "G#decorator().", False, 0),
                    ],
                ),
            ],
            0,
        )
        result = analyze_repository(self.root, repository_id="r", languages=("python",))
        with self.assertRaisesRegex(ValueError, "requires pyright"):
            scip_calls.bind_calls(result, [ingested], self.root)
        pyright = FakePyright(
            {("g.py", 5, 15): [("g.py", 3, 12)], ("g.py", 9, 15): [("g.py", 7, 12)]}
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root, pyright)
        answered = ("pyright@1.1.409", "sha256:nested")
        self.assertEqual(
            self.targets(result, binding),
            [
                (
                    "g.py",
                    "decorator",
                    "linked",
                    ("G.command.decorator", 3),
                    scip_calls.PYRIGHT_CALL_DEFINITION,
                    answered,
                ),
                (
                    "g.py",
                    "decorator",
                    "linked",
                    ("G.group.decorator", 7),
                    scip_calls.PYRIGHT_CALL_DEFINITION,
                    answered,
                ),
            ],
        )

    def test_typescript_symbols_with_several_declarations_stay_ambiguous(self):
        (self.root / "t.ts").write_text("function f() {}\nfunction f() {}\nf();\n")
        f = "scip-typescript npm demo 1 t.ts/f()."
        ingested = self.index(
            "several",
            "scip-typescript",
            [
                (
                    "t.ts",
                    [(0, "f", f, True, 0), (1, "f", f, True, 0), (2, "f", f, False, 0)],
                )
            ],
            2,
        )
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root)
        (resolution,) = binding.resolutions
        self.assertEqual(
            (resolution.status, resolution.reason, len(resolution.candidates)),
            ("ambiguous", "multiple_declarations", 2),
        )

    def test_a_property_written_as_shorthand_runs_the_name_it_holds(self):
        # A factory returns { end }: the index defines the property where
        # the same text also uses the local const, and a caller elsewhere
        # resolves to the property. The call runs the const's function.
        (self.root / "dal.ts").write_text(
            "export const dal = () => {\n"
            "  const end = () => 1;\n"
            "  return { end };\n"
            "};\n"
        )
        (self.root / "use.ts").write_text(
            'import { dal } from "./dal";\nexport const run = () => dal().end();\n'
        )
        prop = "scip-typescript npm demo 1 `dal.ts`/end0:"
        ingested = self.index(
            "shorthand",
            "scip-typescript",
            [
                (
                    "dal.ts",
                    [
                        (1, "end", "local 1", True, 0),
                        (2, "end", prop, True, 0),
                        (2, "end", "local 1", False, 0),
                    ],
                ),
                ("use.ts", [(1, "end", prop, False, 0)]),
            ],
            2,
        )
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root)
        rows = [r for r in self.targets(result, binding) if r[1] == "dal().end"]
        self.assertEqual(
            [r[:4] for r in rows], [("use.ts", "dal().end", "linked", ("dal.end", 2))]
        )

    def test_a_field_set_by_a_wrapper_runs_the_function_it_wraps(self):
        # A class field holds what a wrapper returns for a function it is
        # given; the wrapper returns a function calling that parameter. A
        # call of the field runs the wrapped function. A field set by a call
        # that never calls a parameter holds no function the index knows, nor
        # does one given a function written in the arguments (what it passes
        # is that function, not the one it names). scip-typescript names a
        # method's parameter as a parameter symbol, not a local.
        (self.root / "find.ts").write_text(
            "export function find(n: number) { return n; }\n"
        )
        (self.root / "model.ts").write_text(
            'import { find } from "./find";\n'
            "export class Model {\n"
            "  private wrap(fn: (n: number) => number) {\n"
            "    return (n: number) => fn(n);\n"
            "  }\n"
            "  find = this.wrap(find);\n"
            "  plain = this.compute(find);\n"
            "  made = this.wrap(() => find(2));\n"
            "  compute(n: unknown) { return () => n; }\n"
            "}\n"
        )
        (self.root / "use.ts").write_text(
            'import { Model } from "./model";\n'
            "export const run = (m: Model) => m.find(1) + m.plain() + m.made(3);\n"
        )
        model = "scip-typescript npm demo 1 `model.ts`/Model#"
        found = "scip-typescript npm demo 1 `find.ts`/find()."
        ingested = self.index(
            "wrapped",
            "scip-typescript",
            [
                ("find.ts", [(0, "find", found, True, 0)]),
                (
                    "model.ts",
                    [
                        (0, "find", found, False, 0),
                        (2, "wrap", model + "wrap().", True, 0),
                        (2, "fn", model + "wrap().(fn)", True, 0),
                        (3, "fn", model + "wrap().(fn)", False, 0),
                        (5, "find", model + "find.", True, 0),
                        (5, "wrap", model + "wrap().", False, 0),
                        (5, "find", found, False, 1),
                        (6, "plain", model + "plain.", True, 0),
                        (6, "compute", model + "compute().", False, 0),
                        (6, "find", found, False, 0),
                        (7, "made", model + "made.", True, 0),
                        (7, "wrap", model + "wrap().", False, 0),
                        (7, "find", found, False, 0),
                        (8, "compute", model + "compute().", True, 0),
                    ],
                ),
                (
                    "use.ts",
                    [
                        (1, "find", model + "find.", False, 0),
                        (1, "plain", model + "plain.", False, 0),
                        (1, "made", model + "made.", False, 0),
                    ],
                ),
            ],
            2,
        )
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root)
        rows = {r[1]: r[2:4] for r in self.targets(result, binding) if r[0] == "use.ts"}
        self.assertEqual(rows["m.find"], ("linked", ("find", 1)))
        wrapped = [r for r in self.targets(result, binding) if r[1] == "m.find"]
        self.assertEqual(wrapped[0][4], scip_calls.SCIP_CALL_WRAPPED)
        self.assertEqual(rows["m.plain"][0], "unresolved")
        self.assertEqual(rows["m.made"][0], "unresolved")

    def test_a_wrapped_field_read_from_another_projects_index(self):
        # The package setting the field and the code calling it are indexed
        # apart (one index a project): the field's initializer is read in
        # the index covering its own file.
        (self.root / "find.ts").write_text(
            "export function find(n: number) { return n; }\n"
        )
        (self.root / "model.ts").write_text(
            'import { find } from "./find";\n'
            "export class Model {\n"
            "  private wrap(fn: (n: number) => number) {\n"
            "    return (n: number) => fn(n);\n"
            "  }\n"
            "  find = this.wrap(find);\n"
            "}\n"
        )
        (self.root / "use.ts").write_text(
            'import { Model } from "./model";\n'
            "export const run = (m: Model) => m.find(1);\n"
        )
        model = "scip-typescript npm demo 1 `model.ts`/Model#"
        found = "scip-typescript npm demo 1 `find.ts`/find()."
        package = self.index(
            "package",
            "scip-typescript",
            [
                ("find.ts", [(0, "find", found, True, 0)]),
                (
                    "model.ts",
                    [
                        (0, "find", found, False, 0),
                        (2, "wrap", model + "wrap().", True, 0),
                        (2, "fn", model + "wrap().(fn)", True, 0),
                        (3, "fn", model + "wrap().(fn)", False, 0),
                        (5, "find", model + "find.", True, 0),
                        (5, "wrap", model + "wrap().", False, 0),
                        (5, "find", found, False, 1),
                    ],
                ),
            ],
            2,
        )
        app = self.index(
            "app",
            "scip-typescript",
            [("use.ts", [(1, "find", model + "find.", False, 0)])],
            2,
        )
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, [app, package], self.root)
        rows = {r[1]: r[2:5] for r in self.targets(result, binding) if r[0] == "use.ts"}
        self.assertEqual(
            rows["m.find"], ("linked", ("find", 1), scip_calls.SCIP_CALL_WRAPPED)
        )

    def test_pyright_external_and_non_declaration_answers(self):
        (self.root / "m.py").write_text(PY_MODULE)
        (self.root / "c.py").write_text(
            "from m import thing\nthing()\nthing()\nthing()\n"
        )
        m = "scip-python python demo 1 m/"
        ingested = self.index(
            "pyx",
            "scip-python",
            [
                (
                    "m.py",
                    [
                        (0, "thing", m + "thing().", True, 0),
                        (3, "other", m + "other().", True, 0),
                    ],
                ),
                (
                    "c.py",
                    [
                        (1, "thing", m + "other().", False, 0),
                        (2, "thing", m + "other().", False, 0),
                    ],
                ),
            ],
            0,
        )
        result = analyze_repository(self.root, repository_id="r", languages=("python",))
        pyright = FakePyright(
            {
                # Outside the repository, and a position no declaration
                # of that name holds (the blank line after `pass`).
                ("c.py", 2, 0): [(None, 1, 0)],
                ("c.py", 3, 0): [("m.py", 2, 4)],
            }
        )
        # A site with no position for its callee's name.
        result = dataclasses.replace(
            result,
            call_sites=tuple(
                dataclasses.replace(s, callee_at=None) if s.line == 4 else s
                for s in result.call_sites
            ),
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root, pyright)
        self.assertEqual(
            [r[3] for r in self.targets(result, binding)],
            [
                scip_calls.PYRIGHT_EXTERNAL,
                # Nothing to ask pyright.
                scip_calls.PYRIGHT_NO_DEFINITION,
                scip_calls.PYRIGHT_NOT_DECLARATION,
            ],
        )
        self.assertEqual(sorted(pyright.asked), [("c.py", 2, 0), ("c.py", 3, 0)])

    def test_python_calls_through_locals_follow_them_with_pyright(self):
        (self.root / "a.py").write_text(
            "class Segment:\n"  # 1
            "    @classmethod\n"
            "    def line(cls):\n"  # 3
            "        return cls()\n"
            "    def split(self):\n"  # 5
            "        _S = Segment\n"
            "        return _S()\n"  # 7
            "class Console:\n"
            "    def get_style(self): pass\n"  # 9
            "def render(console: Console, given):\n"
            "    get = console.get_style\n"  # 11
            "    get()\n"
            "    twice = console.get_style\n"  # 13
            "    twice = console.get_style\n"
            "    twice()\n"  # 15
            "    given()\n"
            "    made = given()\n"  # 17
            "    made()\n"
            "    def plain(cls): return cls()\n"  # 19
            "    plain(1)\n"
            "    typed: object = console.get_style\n"  # 21
            "    typed()\n"
            "    first = second = console.get_style\n"  # 23
            "    first()\n"
            "    made_attr = render(console, given).get_style\n"  # 25
            "    made_attr()\n"
            "class Meta(type):\n"  # 27
            "    @staticmethod\n"
            "    def make(cls): return cls()\n"  # 29
            "G = Segment\n"
            "class Holder:\n"  # 31
            "    made = Segment\n"
            "    def use(self):\n"  # 33
            "        G()\n"
            "        self.made()\n"  # 35
            "def factory():\n"
            "    class Local:\n"  # 37
            "        made = Segment\n"
            "        def use(self):\n"  # 39
            "            self.made()\n"
        )
        locals_ = [
            (2, "cls", "local 0", True, 0),
            (3, "cls", "local 0", False, 0),
            (5, "_S", "local 1", True, 0),
            (6, "_S", "local 1", False, 0),
            (10, "get", "local 2", True, 0),
            (11, "get", "local 2", False, 0),
            (12, "twice", "local 3", True, 0),
            (13, "twice", "local 3", True, 0),
            (14, "twice", "local 3", False, 0),
            (9, "given", "local 4", True, 0),
            (15, "given", "local 4", False, 0),
            (16, "made", "local 5", True, 0),
            (17, "made", "local 5", False, 0),
            (18, "cls", "local 6", True, 0),
            (18, "cls", "local 6", False, 1),
            (20, "typed", "local 7", True, 0),
            (21, "typed", "local 7", False, 0),
            (22, "first", "local 8", True, 0),
            (23, "first", "local 8", False, 0),
            (24, "made_attr", "local 9", True, 0),
            (25, "made_attr", "local 9", False, 0),
            (28, "cls", "local 10", True, 0),
            (28, "cls", "local 10", False, 1),
            (29, "G", "local 11", True, 0),
            (33, "G", "local 11", False, 0),
            (31, "made", "local 12", True, 0),
            (34, "made", "local 12", False, 0),
            (37, "made", "local 13", True, 0),
            (39, "made", "local 13", False, 0),
        ]
        ingested = self.index("aliases", "scip-python", [("a.py", locals_)], 0)
        result = analyze_repository(self.root, repository_id="r", languages=("python",))
        pyright = FakePyright(
            {
                # Pyright gives each local's own place, then the value's.
                ("a.py", 4, 15): [("a.py", 3, 13)],
                ("a.py", 7, 15): [("a.py", 6, 8)],
                ("a.py", 6, 13): [("a.py", 1, 6)],
                ("a.py", 12, 4): [("a.py", 11, 4)],
                ("a.py", 11, 18): [("a.py", 9, 8)],
                ("a.py", 15, 4): [("a.py", 13, 4), ("a.py", 14, 4)],
                ("a.py", 16, 4): [("a.py", 10, 29)],
                ("a.py", 18, 4): [("a.py", 17, 4)],
                ("a.py", 19, 27): [("a.py", 19, 14)],
                ("a.py", 22, 4): [("a.py", 21, 4)],
                ("a.py", 21, 28): [("a.py", 9, 8)],
                ("a.py", 24, 4): [("a.py", 23, 4)],
                ("a.py", 23, 29): [("a.py", 9, 8)],
                ("a.py", 26, 4): [("a.py", 25, 4)],
                ("a.py", 25, 39): [("a.py", 9, 8)],
                ("a.py", 29, 26): [("a.py", 29, 13)],
                ("a.py", 34, 8): [("a.py", 30, 0)],
                ("a.py", 30, 4): [("a.py", 1, 6)],
                ("a.py", 35, 13): [("a.py", 32, 4)],
                ("a.py", 32, 11): [("a.py", 1, 6)],
                ("a.py", 40, 17): [("a.py", 38, 8)],
                ("a.py", 38, 15): [("a.py", 1, 6)],
            }
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root, pyright)
        rows = {
            (s.callee, s.line): (r.status, r.target_id, r.rule_id, r.reason)
            for r in binding.resolutions
            for s in result.call_sites
            if s.id == r.call_id
        }
        symbols = {d.id: d.symbol for d in result.definitions}

        def target(callee, line):
            status, target_id, rule, reason = rows[(callee, line)]
            return (symbols.get(target_id), rule) if status == "linked" else reason

        # A classmethod's first parameter is its class.
        self.assertEqual(
            target("cls", 4),
            ("Segment", scip_calls.PYRIGHT_CALL_CLASS_PARAMETER),
        )
        # A local assigned once from a name or a dotted name is that name.
        self.assertEqual(target("_S", 7), ("Segment", scip_calls.PYRIGHT_CALL_ALIAS))
        for callee, line in (("get", 12), ("typed", 22)):
            self.assertEqual(
                target(callee, line),
                ("Console.get_style", scip_calls.PYRIGHT_CALL_ALIAS),
            )
        # Assigned twice, a parameter, a call's result: still the local.
        # So is a first parameter named `cls` of a function no classmethod.
        for callee, line in (
            ("twice", 15),
            ("given", 16),
            ("made", 18),
            ("cls", 19),
            # Nor are two names assigned at once, an attribute of a call's
            # result, and the `cls` of a method decorated otherwise.
            ("first", 24),
            ("made_attr", 26),
            ("cls", 29),
            # A module global or class attribute can be replaced elsewhere.
            ("G", 34),
            ("self.made", 35),
            ("self.made", 40),
        ):
            self.assertEqual(target(callee, line), scip_calls.PYRIGHT_NOT_DECLARATION)

    def test_python_import_alias_and_constructor_names_are_not_suspect(self):
        (self.root / "m.py").write_text(
            "class Thing:\n    def __init__(self):\n        pass\n"
            "from typing import overload\n"
            "@overload\n"
            "def ov(a: int) -> int: ...\n"
            "@overload\n"
            "def ov(a: str) -> str: ...\n"
            "def ov(a):\n"
            "    return a\n"
        )
        (self.root / "c.py").write_text(
            "from m import Thing as T\nfrom m import Thing\nT()\nThing()\n"
            "from m import ov\nov(1)\n"
        )
        m = "scip-python python demo 1 m/"
        ingested = self.index(
            "alias",
            "scip-python",
            [
                (
                    "m.py",
                    [
                        (0, "Thing", m + "Thing#", True, 0),
                        (1, "__init__", m + "Thing#__init__().", True, 0),
                        # scip-python names the group by its first signature.
                        (5, "ov", m + "ov().", True, 0),
                    ],
                ),
                (
                    "c.py",
                    [
                        (2, "T", m + "Thing#__init__().", False, 0),
                        (3, "Thing", m + "Thing#__init__().", False, 0),
                        (5, "ov", m + "ov().", False, 0),
                    ],
                ),
            ],
            0,
        )
        result = analyze_repository(self.root, repository_id="r", languages=("python",))
        binding = scip_calls.bind_calls(result, [ingested], self.root)
        self.assertEqual(
            [(row[1], row[3], row[4]) for row in self.targets(result, binding)],
            [
                ("T", ("Thing.__init__", 2), scip_calls.SCIP_CALL_OCCURRENCE),
                ("Thing", ("Thing.__init__", 2), scip_calls.SCIP_CALL_OCCURRENCE),
                ("ov", ("ov", 9), scip_calls.SCIP_CALL_OVERLOAD_IMPLEMENTATION),
            ],
        )

    def test_class_and_constructor_together_and_ambiguous_targets(self):
        (self.root / "a.ts").write_text(
            "class K { constructor() {} k() {} }\n"
            "function f() {}\n"
            "function g() {}\n"
            "new K(); f(); f(); K(); new K(); new K(); new K();\n"
            "class O { constructor(a: string); constructor(a: any) {} }\n"
            'new O("o");\n'
            "class P { m() {} }\n"
            "function use(p: any) { p.m(); f(); }\n"
            "class Q { constructor() {} }\n"
        )
        p = "scip-typescript npm demo 1 a.ts/"
        ingested = self.index(
            "two",
            "scip-typescript",
            [
                (
                    "a.ts",
                    [
                        (0, "K", p + "K#", True, 0),
                        (0, "constructor", p + "K#`<constructor>`().", True, 0),
                        (1, "f", p + "f().", True, 0),
                        (2, "g", p + "g().", True, 0),
                        (3, "K", p + "K#", False, 0),
                        (3, "K", p + "K#`<constructor>`().", False, 0),
                        # Two declarations at one occurrence: ambiguous.
                        (3, "f", p + "f().", False, 1),
                        (3, "f", p + "g().", False, 1),
                        # A class called without `new` is the class.
                        (3, "K", p + "K#", False, 1),
                        # A class and its constructor beside a third target.
                        (3, "K", p + "K#", False, 2),
                        (3, "K", p + "K#`<constructor>`().", False, 2),
                        (3, "K", p + "g().", False, 2),
                        (4, "O", p + "O#", True, 0),
                        (4, "constructor", p + "O#`<constructor>`().", True, 0),
                        (4, "constructor", p + "O#`<constructor>`().", True, 1),
                        (5, "O", p + "O#", False, 0),
                        # A class with another class's constructor.
                        (3, "K", p + "K#", False, 3),
                        (3, "K", p + "Q#`<constructor>`().", False, 3),
                        (0, "k", p + "K#k().", True, 0),
                        (8, "Q", p + "Q#", True, 0),
                        (8, "constructor", p + "Q#`<constructor>`().", True, 0),
                        # A class with a method that is not a constructor.
                        (3, "K", p + "K#", False, 4),
                        (3, "K", p + "K#k().", False, 4),
                        (6, "P", p + "P#", True, 0),
                        (6, "m", p + "P#m().", True, 0),
                        # The parser leaves p.m() open, and links f().
                        (7, "m", p + "P#m().", False, 0),
                        (7, "f", p + "g().", False, 1),
                    ],
                )
            ],
            2,
        )
        result = analyze_repository(
            self.root, repository_id="r", languages=("typescript",)
        )
        binding = scip_calls.bind_calls(result, [ingested], self.root)
        names = {d.id: d.symbol for d in result.definitions}
        sites = {s.id: s for s in result.call_sites}
        found = sorted(
            (
                sites[r.call_id].line,
                sites[r.call_id].column,
                r.status,
                names.get(r.target_id),
                r.rule_id,
                tuple(sorted(names[c] for c in r.candidates)),
            )
            for r in binding.resolutions
        )
        occurrence = scip_calls.SCIP_CALL_OCCURRENCE
        constructor = scip_calls.SCIP_CALL_CONSTRUCTOR
        self.assertEqual(
            [row[2:] for row in found],
            [
                ("linked", "K.constructor", constructor, ()),
                ("unresolved", None, None, ()),
                ("ambiguous", None, None, ("f", "g")),
                ("linked", "K", occurrence, ()),
                ("ambiguous", None, None, ("K", "K.constructor", "g")),
                ("ambiguous", None, None, ("K", "Q.constructor")),
                ("ambiguous", None, None, ("K", "K.k")),
                # Of overloaded constructors, the implementation.
                ("linked", "O.constructor", constructor, ()),
                ("linked", "P.m", occurrence, ()),
                ("linked", "g", occurrence, ()),
            ],
        )
        self.assertEqual(
            sorted(d.row() for d in binding.disagreements)[-2:],
            [
                "a.ts\t8\tf\ta.ts\t3\ta.ts\t2\tdifferent_target\t"
                "tree-sitter.call-lexical-name",
                "a.ts\t8\tp.m\ta.ts\t7\t-\t0\tparser_attribute_call\t"
                "scip.call-occurrence",
            ],
        )
        (implementation,) = [
            d.id
            for d in result.definitions
            if d.symbol == "O.constructor" and not d.overload
        ]
        self.assertIn(implementation, {r.target_id for r in binding.resolutions})

    def test_graph_edges_name_the_rule_producer_and_receipt(self):
        ingested = self.typescript()
        output = asyncio.run(
            TreeSitterTool(self.root).analyze(
                "r", languages=["typescript"], scip_indexes=[ingested]
            )
        )
        calls = sorted(
            (
                r.properties["callee"],
                r.properties["rule_id"],
                r.properties["evidence_type"],
                r.properties.get("producer"),
                r.properties.get("receipt"),
            )
            for r in output.relationships
            if r.type == "CALLS"
        )
        self.assertEqual(
            calls,
            [
                (
                    "Box",
                    "scip.call-constructor",
                    "resolved",
                    "scip-typescript@1.0",
                    "sha256:ts",
                ),
                (
                    "aliasName",
                    "scip.call-occurrence",
                    "resolved",
                    "scip-typescript@1.0",
                    "sha256:ts",
                ),
                # The second helper(), which the index has no occurrence for,
                # and a function value: what Jelly finds is called there.
                (
                    "helper",
                    "jelly.call-points-to",
                    "resolved",
                    "jelly@0.13.0",
                    None,
                ),
                (
                    "helper",
                    "scip.call-occurrence",
                    "resolved",
                    "scip-typescript@1.0",
                    "sha256:ts",
                ),
                # b.ts imports helper from a.ts, which exports it only as
                # aliasName: the compiler binds nothing.
                (
                    "hh",
                    "jelly.call-points-to",
                    "resolved",
                    "jelly@0.13.0",
                    None,
                ),
                (
                    "inner",
                    "scip.call-local-symbol",
                    "resolved",
                    "scip-typescript@1.0",
                    "sha256:ts",
                ),
                (
                    "over",
                    "scip.call-overload-implementation",
                    "resolved",
                    "scip-typescript@1.0",
                    "sha256:ts",
                ),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["call_resolution_by_resolver"],
            {
                "scip": {
                    "linked": 5,
                    "unresolved:scip_external": 1,
                    "unresolved:scip_no_occurrence": 1,
                    "unresolved:scip_target_not_declaration": 1,
                },
                "tree-sitter": {"unresolved:imported_name_not_declared": 1},
            },
        )
        unresolved = sorted(
            (
                n.properties["callee"],
                n.properties["resolver"],
                n.properties["reason"],
                n.properties.get("producer"),
            )
            for n in output.nodes
            if "UnresolvedCall" in n.labels
        )
        self.assertEqual(
            unresolved,
            [
                ("console.log", "scip", "scip_external", "scip-typescript@1.0"),
                ("helper", "scip", "scip_no_occurrence", "scip-typescript@1.0"),
                ("helper", "tree-sitter", "imported_name_not_declared", None),
                (
                    "hh",
                    "scip",
                    "scip_target_not_declaration",
                    "scip-typescript@1.0",
                ),
            ],
        )
        # The index covers a.ts and the alias file, not b.ts: the parser's
        # rules decide b.ts.
        coverage = {
            n.properties["qualified_name"]: n.properties
            for n in output.nodes
            if n.labels == ["EdgeCoverage"]
        }
        self.assertEqual(
            sorted(coverage),
            [
                "r::edge-coverage::CALLS::typescript",
                "r::edge-coverage::IMPORTS::typescript",
            ],
        )
        calls = coverage["r::edge-coverage::CALLS::typescript"]
        self.assertEqual(
            {k: v for k, v in calls.items() if k not in {"qualified_name", "repo_url"}},
            {
                "language": "typescript",
                "family": "CALLS",
                "status": "partial",
                "reason": "parser_rules",
                "resolver": [
                    "scip-typescript@1.0",
                    f"tree-sitter@{deepthought.__version__}",
                ],
                "files": 3,
                "files_linked": 2,
                "linked": 5,
                "ambiguous": 0,
                "unresolved": 3,
                "external": 1,
                "unresolved_reasons": {
                    "imported_name_not_declared": 1,
                    "scip_no_occurrence": 1,
                    "scip_target_not_declaration": 1,
                },
            },
        )
        # The TypeScript compiler resolved every import.
        imports = coverage["r::edge-coverage::IMPORTS::typescript"]
        self.assertEqual(
            {k: imports[k] for k in ("status", "resolver", "files", "files_linked")},
            {
                "status": "linked",
                "resolver": [TYPESCRIPT_TOOL],
                "files": 2,
                "files_linked": 2,
            },
        )


class CalleeAtTests(unittest.TestCase):
    def test_callee_at_is_where_the_last_name_starts(self):
        with tempfile.TemporaryDirectory() as root:
            files = {
                "a.ts": "class C { #p() {} m() { this.#p(); a.b.f(); f()(); new a.K(); } }\n",
                "b.py": "x.y.z()\nsuper().__init__()\ng()()\n",
                "c.go": "package c\n\nfunc F() { a.B(); F(); func() {}() }\n",
            }
            for name, text in files.items():
                Path(root, name).write_text(text)
            result = analyze_repository(
                root, repository_id="r", languages=("typescript", "python", "go")
            )
            found = sorted(
                (s.file, s.callee, s.callee_at)
                for s in result.call_sites
                if s.file in files
            )
            self.assertEqual(
                found,
                sorted(
                    [
                        ("a.ts", "this.#p", (1, 29)),
                        ("a.ts", "a.b.f", (1, 39)),
                        ("a.ts", "f", (1, 44)),
                        ("a.ts", "a.K", (1, 57)),
                        ("b.py", "x.y.z", (1, 4)),
                        ("b.py", "super().__init__", (2, 8)),
                        ("b.py", "super", (2, 0)),
                        ("b.py", "g", (3, 0)),
                        ("c.go", "a.B", (3, 13)),
                        ("c.go", "F", (3, 18)),
                    ]
                ),
            )
            restored = type(result).from_json(result.to_json())
            self.assertEqual(
                [s.callee_at for s in restored.call_sites],
                [s.callee_at for s in result.call_sites],
            )
            site = result.call_sites[0]
            for wrong in ((0, 1), (1, -1), (1,), [1, 2], (1, True)):
                with self.assertRaises(ValueError):
                    dataclasses.replace(site, callee_at=wrong)

    def test_awaited_calls_with_type_arguments_are_recorded(self):
        # The grammar reads `await a.f<T>()` as a call of `await a.f`.
        with tempfile.TemporaryDirectory() as root:
            Path(root, "a.ts").write_text(
                "async function h(c) {\n"
                "  await c.req.parseBody<{ a: string }>();\n"
                "  await f<T>(); await g(); x.y<T>();\n"
                "}\n"
            )
            result = analyze_repository(
                root, repository_id="r", languages=("typescript",)
            )
            self.assertEqual(
                sorted((s.callee, s.callee_at) for s in result.call_sites),
                [
                    ("c.req.parseBody", (2, 14)),
                    ("f", (3, 8)),
                    ("g", (3, 22)),
                    ("x.y", (3, 29)),
                ],
            )


# A class and a namespace of the same name share one symbol in the index.
MERGED_NAMESPACE = {
    "tsconfig.json": '{"compilerOptions": {"strict": true}, "include": ["src"]}\n',
    "src/err.ts": (
        "export class ApplicationError extends Error {\n"
        "    constructor(readonly code: number, message: string) { super(message); }\n"
        "}\n"
        "export namespace ApplicationError {\n"
        "    export function is(e: unknown): e is ApplicationError {\n"
        "        return e instanceof ApplicationError;\n"
        "    }\n"
        "}\n"
    ),
    "src/use.ts": (
        'import { ApplicationError } from "./err";\n'
        'export function fail() { throw new ApplicationError(1, "x"); }\n'
        "export function check(e: unknown) { return ApplicationError.is(e); }\n"
    ),
}


@unittest.skipUnless(
    deepthought.analysis.tools.scip.indexers.locate(
        deepthought.analysis.tools.scip.indexers.INDEXERS["scip-typescript"]
    ),
    "Install scip-typescript",
)
class MergedNamespaceTests(unittest.TestCase):
    def test_a_call_of_a_class_merged_with_a_namespace_runs_the_constructor(self):
        with tempfile.TemporaryDirectory() as scratch:
            for path, text in MERGED_NAMESPACE.items():
                target = Path(scratch) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            output = asyncio.run(
                TreeSitterTool(scratch).analyze("repo", languages={"typescript"})
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in output.nodes
        }
        calls = sorted(
            (
                names[r.source_match["qualified_name"]],
                names[r.target_match["qualified_name"]],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "CALLS"
        )
        self.assertIn(
            ("fail", "ApplicationError.constructor", scip_calls.SCIP_CALL_OCCURRENCE),
            calls,
        )
        self.assertIn(
            ("check", "ApplicationError.is", scip_calls.SCIP_CALL_OCCURRENCE), calls
        )
        self.assertFalse(
            [
                n
                for n in output.nodes
                if n.properties.get("reason") == "multiple_declarations"
            ]
        )


if __name__ == "__main__":
    unittest.main()
