"""Go interface implementations recorded by scip-go, end to end through
TreeSitterTool."""

import asyncio
import importlib.util
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.adapters.languages.go.interfaces import (
    GO_INTERFACE_METHOD_SET,
)
from deepthought.analysis.adapters.languages.go.toolchain.types_implements import (
    GO_TYPES_IMPLEMENTATION,
)
from deepthought.analysis.tools.scip.implements import (
    SCIP_GO_IMPLEMENTATION,
    SCIP_PYTHON_IMPLEMENTATION,
    SCIP_TYPESCRIPT_IMPLEMENTATION,
)

FILES = {
    "go.mod": "module example.com/app\n\ngo 1.22\n",
    "store/store.go": (
        "package store\n\n"
        "type Item struct{ Key string }\n\n"
        "type Getter interface{ Get(k string) Item }\n\n"
        "type Store interface {\n\tGetter\n\tPut(i Item)\n}\n\n"
        "type Sizer interface{ Size() int }\n\n"
        "type Mem struct{}\n\n"
        "func (*Mem) Get(k string) Item { return Item{k} }\n\n"
        "func (*Mem) Put(i Item) {}\n"
    ),
    # An in-package test: scip-go 0.2.7 reads store's interfaces from its
    # test variant.
    "store/store_test.go": (
        'package store\n\nimport "testing"\n\nfunc TestMem(t *testing.T) {}\n'
    ),
    "disk/disk.go": (
        "package disk\n\n"
        'import "example.com/app/store"\n\n'
        "type Disk struct{}\n\n"
        "func (*Disk) Get(k string) store.Item { return store.Item{} }\n\n"
        "func (*Disk) Put(i store.Item) {}\n\n"
        "func (Disk) Size() int { return 0 }\n\n"
        # Promoted methods: the method-set rule does not count them.
        "type Cached struct{ *Disk }\n\n"
        "func Pick(v any) bool {\n"
        "\ttype closer interface{ Size() int }\n"
        "\t_, ok := v.(closer)\n"
        "\treturn ok\n"
        "}\n"
    ),
    "log/log.go": (
        "package log\n\n"
        "type Writer struct{}\n\n"
        # Implements io.Writer, declared outside the repository.
        "func (Writer) Write(p []byte) (int, error) { return len(p), nil }\n"
    ),
}


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and importlib.util.find_spec("tree_sitter_go"),
    "Install scip-go and the languages extra",
)
class ScipGoImplementationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

        with tempfile.TemporaryDirectory() as scratch:
            for path, text in FILES.items():
                target = Path(scratch) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            cls.output = asyncio.run(
                TreeSitterTool(scratch).analyze("repo", languages={"go"})
            )
        cls.names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in cls.output.nodes
        }

    def edges(self, kind):
        return sorted(
            (
                self.names[r.source_match["qualified_name"]],
                self.names[r.target_match["qualified_name"]],
                r.properties["rule_id"],
            )
            for r in self.output.relationships
            if r.type == kind
        )

    def test_types_implement_what_the_type_checker_says(self):
        scip, methods = SCIP_GO_IMPLEMENTATION, GO_INTERFACE_METHOD_SET
        typed = GO_TYPES_IMPLEMENTATION
        self.assertEqual(
            self.edges("IMPLEMENTS"),
            [
                # Promoted from the embedded *Disk. scip-go misses Getter and
                # Store (it reads store's test variant); the type checker
                # does not.
                ("Cached", "Getter", typed),
                ("Cached", "Sizer", scip),
                ("Cached", "Store", typed),
                # scip-go reads store from its test variant, where
                # store.Item is another type; the type checker reads the
                # package disk imports.
                ("Disk", "Getter", typed),
                # Declared inside a function, which neither indexer reads.
                ("Disk", "Pick.closer", methods),
                ("Disk", "Sizer", scip),
                ("Disk", "Store", typed),
                ("Mem", "Getter", scip),
                ("Mem", "Store", scip),
            ],
        )

    def test_interface_methods_dispatch_to_the_methods_calls_run(self):
        self.assertIn(
            ("Getter.Get", "Mem.Get", SCIP_GO_IMPLEMENTATION),
            self.edges("DISPATCHES_TO"),
        )
        self.assertIn(
            ("Sizer.Size", "Disk.Size", SCIP_GO_IMPLEMENTATION),
            self.edges("DISPATCHES_TO"),
        )
        self.assertIn(
            ("Store.Put", "Disk.Put", GO_TYPES_IMPLEMENTATION),
            self.edges("DISPATCHES_TO"),
        )

    def test_links_name_the_indexer(self):
        edge = next(
            r
            for r in self.output.relationships
            if r.properties.get("rule_id") == SCIP_GO_IMPLEMENTATION
        )
        self.assertTrue(edge.properties["producer"].startswith("scip-go@"))
        self.assertEqual(edge.properties["evidence_type"], "resolved")
        self.assertEqual(
            self.output.metadata.custom_metrics["go_implementations"],
            {
                GO_INTERFACE_METHOD_SET: 1,
                SCIP_GO_IMPLEMENTATION: 4,
                GO_TYPES_IMPLEMENTATION: 4,
            },
        )


TYPESCRIPT_FILES = {
    "package.json": '{"name": "app", "version": "1.0.0"}\n',
    "tsconfig.json": '{"compilerOptions": {"strict": true}, "include": ["src"]}\n',
    "src/job.ts": (
        "export interface Job { run(): void; name: string }\n"
        "export abstract class Base {\n"
        "  abstract go(): void;\n"
        "  shared(): void {}\n"
        "  only(): void {}\n"
        "}\n"
    ),
    "src/impl.ts": (
        'import { Base, Job } from "./job";\n'
        "export class Impl extends Base implements Job {\n"
        '  name = "impl";\n'
        "  run(): void {}\n"
        "  go(): void {}\n"
        "  shared(): void {}\n"
        "}\n"
        "export class Other implements Job {\n"
        '  name = "other";\n'
        "  run() {}\n"
        "}\n"
        "export function all(jobs: Job[], base: Base) {\n"
        "  for (const job of jobs) job.run();\n"
        "  base.go();\n"
        "}\n"
    ),
    # A member typed as a function is a method classes implement.
    "src/task.ts": (
        "export interface Task { readonly name: string; run: () => Promise<number> }\n"
        "export class Sweep implements Task {\n"
        '  name = "sweep";\n'
        "  async run(): Promise<number> { return 1; }\n"
        "}\n"
        "export async function loop(tasks: Task[]) {\n"
        "  for (const task of tasks) await task.run();\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("tree_sitter_typescript"),
    "Install scip-typescript and the languages extra",
)
class ScipTypeScriptDispatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

        with tempfile.TemporaryDirectory() as scratch:
            for path, text in TYPESCRIPT_FILES.items():
                target = Path(scratch) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            cls.output = asyncio.run(
                TreeSitterTool(scratch).analyze("repo", languages={"typescript"})
            )
        cls.names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in cls.output.nodes
        }

    def edges(self, kind):
        return sorted(
            (
                self.names[r.source_match["qualified_name"]],
                self.names[r.target_match["qualified_name"]],
                r.properties["rule_id"],
            )
            for r in self.output.relationships
            if r.type == kind
        )

    def test_base_and_interface_methods_dispatch_to_overrides(self):
        rule = SCIP_TYPESCRIPT_IMPLEMENTATION
        self.assertEqual(
            self.edges("DISPATCHES_TO"),
            [
                ("Base.go", "Impl.go", rule),
                ("Base.shared", "Impl.shared", rule),
                ("Job.run", "Impl.run", rule),
                ("Job.run", "Other.run", rule),
                ("Task.run", "Sweep.run", rule),
            ],
        )

    def test_calls_stop_at_the_declared_method_and_name_the_indexer(self):
        calls = {
            self.names[r.target_match["qualified_name"]]
            for r in self.output.relationships
            if r.type == "CALLS"
        }
        self.assertEqual(calls, {"Job.run", "Base.go", "Task.run"})
        edge = next(
            r
            for r in self.output.relationships
            if r.properties.get("rule_id") == SCIP_TYPESCRIPT_IMPLEMENTATION
        )
        self.assertTrue(edge.properties["producer"].startswith("scip-typescript@"))
        self.assertEqual(
            self.output.metadata.custom_metrics["typescript_dispatches"],
            {SCIP_TYPESCRIPT_IMPLEMENTATION: 5},
        )


PYTHON_FILES = {
    "pyproject.toml": '[project]\nname = "app"\nversion = "1.0.0"\n',
    "app/__init__.py": "",
    "app/job.py": (
        "from abc import ABC, abstractmethod\n"
        "\n"
        "\n"
        "class Base(ABC):\n"
        "    @abstractmethod\n"
        "    def go(self) -> None: ...\n"
        "\n"
        "    def shared(self) -> None:\n"
        "        pass\n"
        "\n"
        "    def only(self) -> None:\n"
        "        pass\n"
    ),
    "app/impl.py": (
        "from app.job import Base\n"
        "\n"
        "\n"
        "class Impl(Base):\n"
        "    def __init__(self) -> None:\n"
        "        self.name = 'impl'\n"
        "\n"
        "    def go(self) -> None:\n"
        "        pass\n"
        "\n"
        "    def shared(self) -> None:\n"
        "        pass\n"
        "\n"
        "\n"
        "def run(base: Base) -> None:\n"
        "    base.go()\n"
    ),
}


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-python"])
    and importlib.util.find_spec("tree_sitter_python"),
    "Install scip-python and the languages extra",
)
class ScipPythonDispatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

        with tempfile.TemporaryDirectory() as scratch:
            for path, text in PYTHON_FILES.items():
                target = Path(scratch) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            cls.output = asyncio.run(
                TreeSitterTool(scratch).analyze("repo", languages={"python"})
            )
        cls.names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in cls.output.nodes
        }

    def test_base_methods_dispatch_to_overrides(self):
        rule = SCIP_PYTHON_IMPLEMENTATION
        self.assertEqual(
            sorted(
                (
                    self.names[r.source_match["qualified_name"]],
                    self.names[r.target_match["qualified_name"]],
                    r.properties["rule_id"],
                )
                for r in self.output.relationships
                if r.type == "DISPATCHES_TO"
            ),
            [("Base.go", "Impl.go", rule), ("Base.shared", "Impl.shared", rule)],
        )
        edge = next(
            r for r in self.output.relationships if r.properties.get("rule_id") == rule
        )
        self.assertTrue(edge.properties["producer"].startswith("scip-python@"))
        self.assertEqual(
            self.output.metadata.custom_metrics["python_dispatches"], {rule: 2}
        )


# Sibling workspace packages imported through their unbuilt lib/ output.
MONOREPO_FILES = {
    # Not private, so each tsconfig project is indexed on its own and the test
    # needs no Yarn (--yarn-workspaces runs `yarn workspaces info`).
    "package.json": '{"name": "mono", "workspaces": ["packages/*"]}\n',
    "packages/a/package.json": (
        '{"name": "@x/a", "version": "1.0.0", "main": "./lib/index.js", '
        '"types": "./lib/index.d.ts"}\n'
    ),
    "packages/a/tsconfig.json": (
        '{"compilerOptions": {"outDir": "lib", "declaration": true}, '
        '"include": ["src"]}\n'
    ),
    "packages/a/src/index.ts": 'export function hello(): string { return "hi"; }\n',
    "packages/a/src/service.ts": (
        "export abstract class Service { abstract start(): void }\n"
        "export function make(): number { return 1; }\n"
    ),
    "packages/b/package.json": (
        '{"name": "@x/b", "version": "1.0.0", "dependencies": {"@x/a": "1.0.0"}}\n'
    ),
    "packages/b/tsconfig.json": (
        '{"compilerOptions": {"outDir": "lib"}, "include": ["src"]}\n'
    ),
    "packages/b/src/main.ts": (
        'import { hello } from "@x/a";\n'
        'import { make, Service } from "@x/a/lib/service";\n'
        "export class Web extends Service { start(): void { hello(); make(); } }\n"
        "export function boot(s: Service) { s.start(); }\n"
    ),
}


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("tree_sitter_typescript"),
    "Install scip-typescript and the languages extra",
)
class UnbuiltSiblingPackageTest(unittest.TestCase):
    files = MONOREPO_FILES

    @classmethod
    def setUpClass(cls):
        from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

        with tempfile.TemporaryDirectory() as scratch:
            for path, text in cls.files.items():
                target = Path(scratch) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            tool = TreeSitterTool(scratch)
            cls.output = asyncio.run(tool.analyze("repo", languages={"typescript"}))
            cls.report = tool.last_scip_report
            # The workspace itself is never changed.
            cls.workspace_lib = (Path(scratch) / "packages/a/lib").exists()
        cls.names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in cls.output.nodes
        }

    def test_calls_into_the_sibling_reach_its_source(self):
        calls = sorted(
            (
                self.names[r.source_match["qualified_name"]],
                self.names[r.target_match["qualified_name"]],
            )
            for r in self.output.relationships
            if r.type == "CALLS"
        )
        self.assertEqual(
            calls,
            [("Web.start", "hello"), ("Web.start", "make"), ("boot", "Service.start")],
        )
        self.assertFalse([n for n in self.output.nodes if "UnresolvedCall" in n.labels])
        self.assertIn(
            ("Service.start", "Web.start"),
            [
                (
                    self.names[r.source_match["qualified_name"]],
                    self.names[r.target_match["qualified_name"]],
                )
                for r in self.output.relationships
                if r.type == "DISPATCHES_TO"
            ],
        )

    def test_the_link_is_reported_and_only_in_the_copy(self):
        self.assertFalse(self.workspace_lib)
        run = next(r for r in self.report["runs"] if r["indexer"] == "scip-typescript")
        self.assertIn(
            {
                "package": "packages/a",
                "out_dir": "packages/a/lib",
                "source": "packages/a/src",
            },
            run["dependencies"]["linked_outputs"],
        )


def _pinned_yarn():
    from deepthought.common import tool_provisioning

    found = shutil.which("yarn")
    return bool(found) and tool_provisioning._version(found, os.environ) == (
        tool_provisioning.YARN_VERSION
    )


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("tree_sitter_typescript")
    and _pinned_yarn(),
    "Install scip-typescript, the languages extra and the pinned Yarn",
)
class YarnWorkspaceSiblingPackageTest(UnbuiltSiblingPackageTest):
    """The same monorepo as a Yarn workspace (a private root), which
    scip-typescript indexes with --yarn-workspaces through the pinned Yarn."""

    files = {
        **MONOREPO_FILES,
        "package.json": (
            '{"name": "mono", "private": true, "workspaces": ["packages/*"]}\n'
        ),
    }


class YarnWorkspaceOtherPackageManagerTest(YarnWorkspaceSiblingPackageTest):
    """A Yarn workspace whose packageManager names another manager: Yarn 1
    refuses to run there unless its Corepack check is skipped, and the
    workspaces are still listed and indexed."""

    files = {
        **MONOREPO_FILES,
        "package.json": (
            '{"name": "mono", "private": true, "workspaces": ["packages/*"], '
            '"packageManager": "npm@10.0.0"}\n'
        ),
    }


# The same monorepo, where packages/a's build runs tsconfig.build.json (its
# tsconfig.json emits nothing) and a test config emits elsewhere.
BUILD_CONFIG_FILES = {
    **MONOREPO_FILES,
    "packages/a/tsconfig.json": '{"include": ["src", "test"]}\n',
    "packages/a/tsconfig.build.json": (
        '{"extends": "./tsconfig.json", "compilerOptions": {"outDir": "lib", '
        '"rootDir": "src", "declaration": true}, "include": ["src"]}\n'
    ),
    "packages/a/tsconfig.spec.json": (
        '{"extends": "./tsconfig.json", "compilerOptions": {"outDir": "out-tsc"}, '
        '"include": ["test"]}\n'
    ),
    "packages/a/test/index.spec.ts": "export const checked = true;\n",
}


class BuildConfigSiblingPackageTest(UnbuiltSiblingPackageTest):
    """The output linked is the build config's, the one package.json's
    entry points sit in; the test config's output is not linked."""

    files = BUILD_CONFIG_FILES

    def test_only_the_entry_points_output_is_linked(self):
        run = next(r for r in self.report["runs"] if r["indexer"] == "scip-typescript")
        self.assertNotIn(
            "packages/a/out-tsc",
            [r.get("out_dir") for r in run["dependencies"]["linked_outputs"]],
        )


if __name__ == "__main__":
    unittest.main()
