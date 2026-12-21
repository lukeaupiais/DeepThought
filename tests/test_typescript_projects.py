import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.scip import indexers


def write(root, files):
    for name, content in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


class ProjectsTest(unittest.TestCase):
    def test_nested_tsconfigs_unless_the_root_indexes_workspaces(self):
        with tempfile.TemporaryDirectory() as scratch:
            write(
                scratch,
                {
                    "tsconfig.json": json.dumps({"include": ["*.ts"]}),
                    "server/tsconfig.json": "{}",
                    "server/node_modules/x/tsconfig.json": "{}",
                    "web/app/tsconfig.json": "{}",
                    ".hidden/tsconfig.json": "{}",
                },
            )
            self.assertEqual(
                indexers.typescript_projects(scratch), ["server", "web/app"]
            )
            # Yarn lists the workspaces of a private root only; an npm
            # workspace root that is not private keeps its projects.
            write(scratch, {"package.json": json.dumps({"workspaces": ["web/*"]})})
            self.assertEqual(
                indexers.typescript_projects(scratch), ["server", "web/app"]
            )
            write(
                scratch,
                {"package.json": json.dumps({"private": True, "workspaces": ["*"]})},
            )
            self.assertEqual(indexers.typescript_projects(scratch), [])
            # Yarn's object form lists them under "packages"; with only
            # "nohoist" it names none, and the root is no workspace.
            write(
                scratch,
                {
                    "package.json": json.dumps(
                        {"private": True, "workspaces": {"packages": ["*"]}}
                    )
                },
            )
            self.assertEqual(indexers.typescript_projects(scratch), [])
            write(
                scratch,
                {
                    "package.json": json.dumps(
                        {"private": True, "workspaces": {"nohoist": ["**"]}}
                    )
                },
            )
            self.assertEqual(
                indexers.typescript_projects(scratch), ["server", "web/app"]
            )
            (Path(scratch) / "package.json").unlink()
            # A pnpm-workspace.yaml without packages (coder's holds only
            # overrides) is no workspace: each tsconfig project is indexed.
            write(scratch, {"pnpm-workspace.yaml": "overrides:\n  ms: 2.1.3\n"})
            self.assertEqual(
                indexers.typescript_projects(scratch), ["server", "web/app"]
            )
            write(scratch, {"pnpm-workspace.yaml": "packages: ['*']\n"})
            self.assertEqual(indexers.typescript_projects(scratch), [])
            # A root tsconfig compiling every file below it: scip-typescript
            # would compile each package's files with the root's options
            # first and then skip them, so each project is indexed alone.
            write(scratch, {"tsconfig.json": "{}"})
            self.assertEqual(
                indexers.typescript_projects(scratch), ["server", "web/app"]
            )
            write(scratch, {"tsconfig.json": json.dumps({"extends": "./base.json"})})
            self.assertEqual(indexers.typescript_projects(scratch), [])


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript and the scip extra",
)
class NestedProjectIndexTest(unittest.TestCase):
    def test_a_nested_project_resolves_through_its_own_base_url(self):
        from deepthought.analysis.tools.scip.proto import scip_pb2

        with tempfile.TemporaryDirectory() as scratch:
            root, out = Path(scratch) / "work", Path(scratch) / "out"
            write(
                root,
                {
                    # The server's imports resolve only through its baseUrl.
                    "server/tsconfig.json": json.dumps(
                        {
                            "compilerOptions": {"baseUrl": ".", "strict": True},
                            "include": ["src"],
                        }
                    ),
                    "server/src/b.ts": "export function helper() { return 1; }\n",
                    "server/src/a.ts": (
                        'import { helper } from "src/b";\n'
                        "export const run = () => helper();\n"
                    ),
                    "scripts/tool.ts": "export const tool = 1;\n",
                },
            )
            report = indexers.index_workspace(root, out, languages=("typescript",))
            runs = {(r["module"] if "module" in r else None): r for r in report["runs"]}
            self.assertEqual(runs["server"]["status"], "indexed", runs["server"])
            coverage = report["coverage"]
            self.assertEqual(coverage["server/src/a.ts"]["status"], "covered")
            self.assertEqual(coverage["scripts/tool.ts"]["status"], "covered")
            index = scip_pb2.Index()
            index.ParseFromString(Path(runs["server"]["index"]).read_bytes())
            documents = {d.relative_path: d for d in index.documents}
            self.assertEqual(sorted(documents), ["server/src/a.ts", "server/src/b.ts"])
            defined = {
                o.symbol
                for o in documents["server/src/b.ts"].occurrences
                if o.symbol_roles & 1 and "helper" in o.symbol
            }
            used = {o.symbol for o in documents["server/src/a.ts"].occurrences}
            self.assertTrue(defined and defined <= used, (defined, used))
            # The root run keeps none of the server's documents.
            root_index = scip_pb2.Index()
            root_index.ParseFromString(Path(runs[None]["index"]).read_bytes())
            self.assertFalse(
                any(d.relative_path.startswith("server/") for d in root_index.documents)
            )


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and shutil.which("pnpm")
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript, pnpm and the scip extra",
)
@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript and the scip extra",
)
class EmptyProjectTest(unittest.TestCase):
    def test_a_project_without_files_is_skipped_not_failed(self):
        # Its source folder links to one that is missing: the compiler
        # reads no file of it, and the other projects still index.
        with tempfile.TemporaryDirectory() as scratch:
            root, out = Path(scratch) / "work", Path(scratch) / "out"
            write(
                root,
                {
                    "tsconfig.json": json.dumps({"include": ["src"]}),
                    "src/a.ts": "export const a = 1;\n",
                    "apps/ws/tsconfig.json": json.dumps({"include": ["src"]}),
                },
            )
            (root / "apps/ws/src").symlink_to("../../missing")
            out.mkdir()
            report = indexers.index_workspace(root, out, languages=("typescript",))
            runs = {run.get("module"): run for run in report["runs"]}
            self.assertEqual(runs["apps/ws"]["status"], "unavailable")
            self.assertEqual(runs["apps/ws"]["reason"], "no_files_in_project")
            self.assertEqual(report["coverage"]["src/a.ts"]["status"], "covered")
            self.assertEqual(indexers.failed_files(report), {})


class PnpmVersionTest(unittest.TestCase):
    def test_a_pnpm_workspace_pinning_another_pnpm_still_indexes(self):
        # hono pins packageManager pnpm@12.6.0: pnpm 10 switched to that
        # release, the download failed, and scip-typescript's `pnpm ls`
        # with it. The pnpm on PATH lists the workspaces instead.
        from deepthought.analysis.tools.scip.proto import scip_pb2

        with tempfile.TemporaryDirectory() as scratch:
            root, out = Path(scratch) / "work", Path(scratch) / "out"
            write(
                root,
                {
                    "package.json": json.dumps(
                        {
                            "name": "root",
                            "private": True,
                            "packageManager": "pnpm@99.0.0",
                        }
                    ),
                    "pnpm-workspace.yaml": "packages: ['packages/*']\n",
                    "packages/a/package.json": json.dumps({"name": "a"}),
                    "packages/a/tsconfig.json": json.dumps({"include": ["*.ts"]}),
                    "packages/a/index.ts": "export const one = 1;\n",
                },
            )
            environ = {
                **os.environ,
                "npm_config_registry": "http://127.0.0.1:9/",
                "npm_config_fetch_retries": "0",
            }
            report = indexers.index_workspace(
                root, out, languages=("typescript",), environ=environ
            )
            self.assertEqual(indexers.failed_files(report), {})
            self.assertEqual(
                report["coverage"]["packages/a/index.ts"]["status"], "covered"
            )
            (run,) = [r for r in report["runs"] if "uncovered" not in r["index"]]
            index = scip_pb2.Index()
            index.ParseFromString(Path(run["index"]).read_bytes())
            self.assertIn(
                "packages/a/index.ts", {d.relative_path for d in index.documents}
            )


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("google.protobuf")
    and shutil.which("npm"),
    "Install scip-typescript, npm and the scip extra",
)
class GeneratedConfigTest(unittest.TestCase):
    def test_a_sveltekit_project_indexes_without_its_generated_config(self):
        # web/tsconfig.json extends .svelte-kit/tsconfig.json, which only
        # `svelte-kit sync` writes, by running the repository's own
        # svelte.config.js; the compiler could not read it and no web file
        # indexed (immich).
        from deepthought.analysis.tools.scip.proto import scip_pb2

        with tempfile.TemporaryDirectory() as scratch:
            root, out = Path(scratch) / "work", Path(scratch) / "out"
            write(
                root,
                {
                    "web/package.json": json.dumps(
                        {"name": "web", "dependencies": {"local": "file:./local"}}
                    ),
                    "web/local/package.json": json.dumps({"name": "local"}),
                    "web/tsconfig.json": json.dumps(
                        {
                            "extends": "./.svelte-kit/tsconfig.json",
                            "compilerOptions": {"strict": True},
                        }
                    ),
                    "web/src/lib/a.ts": "export const one = 1;\n",
                    "web/src/b.ts": 'import { one } from "./lib/a";\n'
                    "export const two = one + 1;\n",
                },
            )
            report = indexers.index_workspace(root, out, languages=("typescript",))
            self.assertEqual(indexers.failed_files(report), {})
            (run,) = [r for r in report["runs"] if r.get("module") == "web"]
            self.assertEqual(run["status"], "indexed", run)
            self.assertEqual(
                run["dependencies"]["placeholder_configs"],
                ["web/.svelte-kit/tsconfig.json"],
            )
            self.assertEqual(report["coverage"]["web/src/b.ts"]["status"], "covered")
            index = scip_pb2.Index()
            index.ParseFromString(Path(run["index"]).read_bytes())
            self.assertIn("web/src/b.ts", {d.relative_path for d in index.documents})
            # The workspace itself is left as it was.
            self.assertFalse((root / "web" / ".svelte-kit").exists())

    def test_aliases_the_generated_config_would_carry_are_read_from_imports(self):
        # The generated configuration also maps the project's path aliases,
        # written by running the framework's config file. The project's own
        # imports show them: "~/..." names files under app/ every time, while
        # "kit/..." is a declared package and "#virtual/..." names no file.
        from deepthought.analysis.tools.scip.proto import scip_pb2

        with tempfile.TemporaryDirectory() as scratch:
            root, out = Path(scratch) / "work", Path(scratch) / "out"
            write(
                root,
                {
                    "web/package.json": json.dumps(
                        {"name": "web", "dependencies": {"kit": "1.0.0"}}
                    ),
                    "web/tsconfig.json": json.dumps(
                        {"extends": "./.generated/tsconfig.json"}
                    ),
                    "web/app/lib/api.ts": "export function load() { return 1; }\n",
                    "web/app/lib/types.ts": "export type Row = { id: number };\n",
                    "web/app/util/index.ts": "export const pad = (s: string) => s;\n",
                    "web/app/page.ts": 'import { load } from "~/lib/api";\n'
                    'import type { Row } from "~/lib/types";\n'
                    'import { pad } from "~/util";\n'
                    'import { mount } from "kit/dom";\n'
                    'import { a } from "#virtual/a";\n'
                    'import { b } from "#virtual/b";\n'
                    'import { c } from "#virtual/c";\n'
                    "export const row: Row = { id: load() };\n"
                    "export const name = pad('x');\n",
                },
            )
            self.assertEqual(
                indexers._inferred_import_aliases(root / "web", root),
                {"~/*": [f"{(root / 'web' / 'app').resolve()}/*"]},
            )
            report = indexers.index_workspace(root, out, languages=("typescript",))
            (run,) = [r for r in report["runs"] if r.get("module") == "web"]
            self.assertEqual(
                run["dependencies"]["inferred_import_aliases"],
                {"web/.generated/tsconfig.json": {"~/*": ["web/app/*"]}},
            )
            index = scip_pb2.Index()
            index.ParseFromString(Path(run["index"]).read_bytes())
            documents = {d.relative_path: d for d in index.documents}
            defined = {
                o.symbol
                for o in documents["web/app/lib/api.ts"].occurrences
                if o.symbol_roles & 1
            }
            used = {o.symbol for o in documents["web/app/page.ts"].occurrences}
            self.assertTrue(
                any(s.endswith("load().") for s in defined & used), defined & used
            )
            self.assertFalse((root / "web" / ".generated").exists())

    def test_projects_extending_a_package_nothing_installed_still_index(self):
        # An example app outside the workspace extends a framework's base
        # config that is never installed for it, and a package extends a
        # sibling config package it does not declare: the compiler reports
        # both unresolved and indexed none of their files (supabase). npm
        # links every workspace package at the root, so here only the
        # example needs a stand-in.
        with tempfile.TemporaryDirectory() as scratch:
            root, out = Path(scratch) / "work", Path(scratch) / "out"
            write(
                root,
                {
                    "package.json": json.dumps(
                        {"name": "root", "workspaces": ["packages/*"]}
                    ),
                    "packages/tsconfig/package.json": json.dumps({"name": "tsconfig"}),
                    "packages/tsconfig/react-library.json": json.dumps(
                        {"compilerOptions": {"strict": True}}
                    ),
                    "packages/icons/package.json": json.dumps(
                        {"name": "icons", "dependencies": {"left-pad": "1.3.0"}}
                    ),
                    "packages/icons/tsconfig.json": json.dumps(
                        {"extends": "tsconfig/react-library.json", "include": ["."]}
                    ),
                    "packages/icons/a.ts": "export const one = 1;\n",
                    "examples/app/package.json": json.dumps(
                        {"name": "app", "dependencies": {"left-pad": "1.3.0"}}
                    ),
                    "examples/app/tsconfig.json": json.dumps(
                        {"extends": "framework/tsconfig.base", "include": ["**/*.ts"]}
                    ),
                    "examples/app/b.ts": "export const two = 2;\n",
                },
            )
            report = indexers.index_workspace(root, out, languages=("typescript",))
            self.assertEqual(indexers.failed_files(report), {})
            for path in ("packages/icons/a.ts", "examples/app/b.ts"):
                self.assertEqual(report["coverage"][path]["status"], "covered", path)
            placeholders = {
                p
                for r in report["runs"]
                for p in r.get("dependencies", {}).get("placeholder_configs", ())
            }
            # The example always needs one. The package needs one only when
            # the install failed (offline) and npm linked no sibling.
            self.assertIn(
                "examples/app/node_modules/framework/tsconfig.base.json", placeholders
            )
            self.assertLessEqual(
                placeholders,
                {
                    "examples/app/node_modules/framework/tsconfig.base.json",
                    "packages/icons/node_modules/tsconfig/react-library.json",
                },
            )
            self.assertFalse((root / "examples/app/node_modules").exists())
            self.assertFalse((root / "packages/icons/node_modules").exists())

    def test_a_stand_in_extends_the_workspace_package_of_that_name(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            write(
                root,
                {
                    "packages/tsconfig/package.json": json.dumps({"name": "tsconfig"}),
                    "packages/tsconfig/react-library.json": "{}",
                    "packages/icons/tsconfig.json": json.dumps(
                        {"extends": "tsconfig/react-library.json"}
                    ),
                    "apps/web/tsconfig.json": json.dumps(
                        {"extends": ["@acme/kit/base", "./local.json"]}
                    ),
                },
            )
            log = (
                "error TS6053: File 'tsconfig/react-library.json' not found.\n"
                "error TS6053: File '@acme/kit/base' not found.\n"
                "error TS6053: File './local.json' not found.\n"
            )
            missing = indexers._missing_package_configs(log, root)
            self.assertEqual(
                missing,
                [
                    "apps/web/node_modules/@acme/kit/base.json",
                    "packages/icons/node_modules/tsconfig/react-library.json",
                ],
            )
            indexers._write_placeholder_configs(root, missing)
            stand_in = json.loads((root / missing[1]).read_text())
            self.assertEqual(
                Path(stand_in["extends"]).resolve(),
                (root / "packages/tsconfig/react-library.json").resolve(),
            )
            self.assertEqual((root / missing[0]).read_text(), "{}\n")
