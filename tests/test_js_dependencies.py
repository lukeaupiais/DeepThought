import base64
import hashlib
import http.server
import importlib.util
import io
import json
import os
import shutil
import tarfile
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.adapters.languages.typescript import (
    dependencies as js_dependencies,
)
from deepthought.analysis.adapters.languages.typescript.dependencies import (
    install_directories,
)


def write(root, files):
    for name, content in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


class InstallDirectoriesTest(unittest.TestCase):
    def test_each_lockfile_directory_unless_a_workspace_root_covers_it(self):
        with tempfile.TemporaryDirectory() as scratch:
            write(
                scratch,
                {
                    "package.json": "{}",
                    "pnpm-lock.yaml": "",
                    "pnpm-workspace.yaml": "packages:\n  - packages/*\n",
                    "packages/a/package.json": "{}",
                    "packages/a/package-lock.json": "{}",
                    "node_modules/x/package.json": "{}",
                    "node_modules/x/package-lock.json": "{}",
                },
            )
            self.assertEqual(install_directories(scratch), ["."])
            # A pnpm-workspace.yaml without packages configures the root
            # project alone (coder's holds only overrides), and a lockfile
            # root installs nothing below it that has its own lockfile.
            write(scratch, {"pnpm-workspace.yaml": "overrides:\n  ms: 2.1.3\n"})
            self.assertEqual(install_directories(scratch), [".", "packages/a"])
            os.remove(Path(scratch) / "pnpm-workspace.yaml")
            self.assertEqual(install_directories(scratch), [".", "packages/a"])
            os.remove(Path(scratch) / "pnpm-lock.yaml")
            write(
                scratch,
                {"server/package.json": "{}", "server/package-lock.json": "{}"},
            )
            self.assertEqual(install_directories(scratch), ["packages/a", "server"])
            # A lockfile with no package.json beside it installs nothing and
            # covers nothing.
            write(scratch, {"package-lock.json": "{}"})
            os.remove(Path(scratch) / "package.json")
            self.assertEqual(install_directories(scratch), ["packages/a", "server"])
            for name in ("packages", "server", "node_modules"):
                shutil.rmtree(Path(scratch) / name)
            self.assertEqual(install_directories(scratch), [])

    def test_an_app_with_its_own_lockfile_under_an_npm_root_installs_there(self):
        # A repository whose root package.json only pins tooling, with apps in
        # subdirectories that each have their own lockfile: npm ci at the root
        # installs none of the apps' packages.
        lock = json.dumps({"lockfileVersion": 3})
        tooling = json.dumps({"private": True, "devDependencies": {"lint": "1"}})
        app = json.dumps({"dependencies": {"x": "1"}})
        with tempfile.TemporaryDirectory() as scratch:
            write(
                scratch,
                {
                    "package.json": tooling,
                    "package-lock.json": lock,
                    "src/web/package.json": app,
                    "src/web/package-lock.json": lock,
                    "src/web/lib/package.json": app,
                    "src/mobile/package.json": app,
                    "src/mobile/package-lock.json": lock,
                    "scripts/package.json": app,
                },
            )
            self.assertEqual(
                install_directories(scratch), [".", "src/mobile", "src/web"]
            )
            # A workspace root still installs everything below it.
            write(scratch, {"package.json": json.dumps({"workspaces": ["src/*"]})})
            self.assertEqual(install_directories(scratch), ["."])

    def test_packages_that_are_not_workspaces_install_where_they_are(self):
        declares = json.dumps({"dependencies": {"x": "1"}})
        with tempfile.TemporaryDirectory() as scratch:
            write(
                scratch,
                {
                    "package.json": json.dumps({"devDependencies": {"gulp": "4"}}),
                    "packages/a/package.json": declares,
                    "packages/b/package.json": declares,
                    "packages/b/test/package.json": declares,
                    "packages/c/package.json": "{}",
                },
            )
            self.assertEqual(
                install_directories(scratch),
                [".", "packages/a", "packages/b", "packages/b/test"],
            )
            # A workspace root installs its packages.
            write(
                scratch,
                {"package.json": json.dumps({"workspaces": ["packages/*"]})},
            )
            self.assertEqual(install_directories(scratch), ["."])


class ManagerTest(unittest.TestCase):
    def without_lockfile(self, files):
        with tempfile.TemporaryDirectory() as scratch:
            write(scratch, files)
            return [(m, a, lock) for m, a, lock in js_dependencies._managers(scratch)]

    def test_a_declared_manager_installs_a_workspace_without_lockfile(self):
        # npm stops on the workspace: ranges these workspaces use.
        unfrozen = js_dependencies._UNFROZEN
        pinned = js_dependencies._PINNED_PNPM
        cases = {
            "pnpm pinned": (
                {"package.json": json.dumps({"packageManager": "pnpm@12.4.1"})},
                [
                    ("pnpm", [*unfrozen["pnpm"], pinned], None),
                    ("pnpm", unfrozen["pnpm"], None),
                ],
            ),
            "pnpm workspace": (
                {"package.json": "{}", "pnpm-workspace.yaml": "packages: [a]\n"},
                [("pnpm", unfrozen["pnpm"], None)],
            ),
            "yarn classic": (
                {"package.json": json.dumps({"packageManager": "yarn@1.22.22"})},
                [("yarn", unfrozen["yarn"], None)],
            ),
            "yarn berry": (
                {"package.json": json.dumps({"packageManager": "yarn@4.5.0"})},
                [("yarn", js_dependencies.YARN_BERRY_RELOCK, None)],
            ),
            "bun": (
                {"package.json": json.dumps({"packageManager": "bun@1.1.0"})},
                [("bun", unfrozen["bun"], None)],
            ),
            "nothing declared": (
                {"package.json": "{}"},
                [(*js_dependencies.NO_LOCKFILE, None)],
            ),
        }
        for name, (files, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.without_lockfile(files), expected)

    def test_a_lockfile_still_decides_the_manager(self):
        found = self.without_lockfile(
            {
                "package.json": json.dumps({"packageManager": "pnpm@12.4.1"}),
                "package-lock.json": "{}",
            }
        )
        self.assertEqual(found[0][0], "npm")

    def manager(self, files):
        with tempfile.TemporaryDirectory() as scratch:
            write(scratch, files)
            manager, arguments, lockfile = js_dependencies._managers(scratch)[0]
            command = (
                js_dependencies._yarn_berry_command(scratch, dict(os.environ))
                if arguments is js_dependencies.YARN_BERRY
                else None
            )
            if command and len(command) == 2 and command[1].startswith(scratch):
                command = [Path(command[0]).name, Path(command[1]).name]
            return manager, arguments[:2], lockfile, command

    def test_a_copy_links_the_node_modules_a_directory_already_has(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "ws"
            write(
                root,
                {
                    "app/package.json": '{"dependencies": {"base": "1.0.0"}}',
                    "app/node_modules/base/tsconfig.base.json": "{}",
                    "other/package.json": '{"dependencies": {"left-pad": "1.3.0"}}',
                },
            )

            def install(root, copy, relative, *rest):
                (copy / relative / "node_modules").mkdir()
                return {"directory": relative, "status": "installed"}

            with mock.patch.object(
                js_dependencies, "_install", side_effect=install
            ) as called:
                outcome = js_dependencies.prepare(root, Path(scratch) / "s")
            copy = Path(outcome["root"])
            self.assertEqual(outcome["status"], "installed")
            self.assertEqual([c.args[2] for c in called.call_args_list], ["other"])
            self.assertTrue((copy / "app/node_modules").is_symlink())
            self.assertTrue(
                (copy / "app/node_modules/base/tsconfig.base.json").is_file()
            )
            self.assertEqual(
                [(i["directory"], i.get("source")) for i in outcome["installs"]],
                [("app", "workspace"), ("other", None)],
            )

    def test_the_lockfile_chooses_the_manager(self):
        self.assertEqual(
            self.manager({"bun.lock": "{}", "yarn.lock": ""})[:3],
            ("bun", ["install", "--frozen-lockfile"], "bun.lock"),
        )
        self.assertEqual(
            self.manager({"npm-shrinkwrap.json": "{}", "package-lock.json": "{}"})[:3],
            ("npm", ["ci", "--ignore-scripts"], "npm-shrinkwrap.json"),
        )
        self.assertEqual(
            self.manager({"yarn.lock": "# yarn lockfile v1\n"})[:3],
            ("yarn", ["install", "--frozen-lockfile"], "yarn.lock"),
        )

    def test_every_lockfile_of_a_directory_is_tried_in_order(self):
        with tempfile.TemporaryDirectory() as scratch:
            write(scratch, {"yarn.lock": "", "package-lock.json": "{}"})
            self.assertEqual(
                [m[2] for m in js_dependencies._managers(scratch)],
                ["yarn.lock", "package-lock.json", "package-lock.json"],
            )

    def test_npm_tries_the_configured_registry_then_the_lockfiles_hosts(self):
        with tempfile.TemporaryDirectory() as scratch:
            write(scratch, {"package-lock.json": "{}"})
            self.assertEqual(
                [m[1][-1] for m in js_dependencies._managers(scratch)],
                ["--replace-registry-host=always", "--no-fund"],
            )

    @unittest.skipUnless(shutil.which("node"), "Install node")
    def test_yarn_2_and_later_run_the_projects_own_release(self):
        berry = "# comment\n\n__metadata:\n  version: 8\n"
        manager, arguments, _, command = self.manager(
            {
                "yarn.lock": berry,
                ".yarnrc.yml": "yarnPath: .yarn/releases/yarn-4.5.0.cjs\n",
                ".yarn/releases/yarn-4.5.0.cjs": "",
            }
        )
        self.assertEqual((manager, arguments), ("yarn", ["install", "--immutable"]))
        self.assertEqual(command, ["node", "yarn-4.5.0.cjs"])
        if shutil.which("corepack"):
            *_, command = self.manager({"yarn.lock": berry})
            self.assertEqual(command[1:], ["yarn"])

    @unittest.skipUnless(shutil.which("node"), "Install node")
    def test_a_repositorys_constraints_and_engines_never_stop_the_install(self):
        # A stand-in for the project's Yarn release that fails as Yarn 4
        # does when the repository's constraints (twenty's yarn.config.cjs
        # demanding its exact Node release) are checked.
        release = (
            "const fs = require('fs');\n"
            "if (process.env.YARN_ENABLE_CONSTRAINTS_CHECKS !== 'false') {\n"
            "  console.log('YN0084: Constraint check failed');\n"
            "  process.exit(1);\n"
            "}\n"
            "fs.mkdirSync('node_modules', { recursive: true });\n"
        )
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "repo"
            write(
                root,
                {
                    "package.json": json.dumps(
                        {"name": "app", "engines": {"node": "^99.0.0"}}
                    ),
                    "yarn.lock": "__metadata:\n  version: 8\n",
                    ".yarnrc.yml": (
                        "enableConstraintsChecks: true\n"
                        "yarnPath: .yarn/releases/yarn-4.5.0.cjs\n"
                    ),
                    ".yarn/releases/yarn-4.5.0.cjs": release,
                },
            )
            install = js_dependencies._install(
                root,
                root,
                ".",
                "yarn",
                js_dependencies.YARN_BERRY,
                "yarn.lock",
                dict(os.environ),
                60,
            )
        self.assertEqual(install["status"], "installed", install.get("detail"))
        self.assertEqual(
            js_dependencies._no_scripts()["npm_config_engine_strict"], "false"
        )
        self.assertIn("--ignore-engines", js_dependencies.LOCKFILES[3][2])

    def test_the_pnpm_release_engines_names_installs_through_corepack(self):
        # umami's engines.pnpm names 12.3.4, and pnpm 10 refuses the
        # project whatever engine-strict says.
        self.assertEqual(
            js_dependencies._engines_release(
                self.scratch_with({"pnpm": "12.3.4"}), "pnpm"
            ),
            "12.3.4",
        )
        self.assertIsNone(
            js_dependencies._engines_release(self.scratch_with({"pnpm": ">=9"}), "pnpm")
        )
        # A stand-in corepack recording how it is run.
        root = Path(self.scratch_with({"pnpm": "12.3.4"}))
        bin_ = root / "bin"
        write(
            bin_,
            {
                "corepack": (
                    "#!/bin/sh\n"
                    'echo "$1 $COREPACK_NPM_REGISTRY" > ran.txt\n'
                    "mkdir -p node_modules\n"
                ),
            },
        )
        (bin_ / "corepack").chmod(0o755)
        environ = {
            **os.environ,
            "PATH": f"{bin_}{os.pathsep}{os.environ.get('PATH', '')}",
            "npm_config_registry": "http://mirror.example/",
        }
        install = js_dependencies._install(
            root, root, ".", "pnpm", ["install"], None, environ, 60
        )
        self.assertEqual(install["status"], "installed", install.get("detail"))
        self.assertEqual(
            (root / "ran.txt").read_text().split(),
            ["pnpm@12.3.4", "http://mirror.example/"],
        )

    def test_a_pnpm_range_lists_workspaces_with_the_pinned_release(self):
        # immich: engines.pnpm ">=10.0.0" and packageManager pnpm@12.23.0;
        # pnpm 9 refuses `pnpm ls` there, so the pinned release runs it.
        scratch = self.scratch_with({"pnpm": ">=10.0.0"})
        package = Path(scratch) / "package.json"
        package.write_text(
            json.dumps(
                {
                    "engines": {"pnpm": ">=10.0.0"},
                    "packageManager": "pnpm@12.23.0+sha512.abc",
                }
            )
        )
        self.assertEqual(js_dependencies.pnpm_release(scratch), "12.23.0")
        self.assertEqual(
            js_dependencies.pnpm_release(self.scratch_with({"pnpm": "12.3.4"})),
            "12.3.4",
        )
        # No engines.pnpm: the pnpm on PATH lists them as before.
        package.write_text(json.dumps({"packageManager": "pnpm@12.23.0"}))
        self.assertIsNone(js_dependencies.pnpm_release(scratch))

    def scratch_with(self, engines):
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch, True)
        write(
            scratch, {"package.json": json.dumps({"name": "app", "engines": engines})}
        )
        return scratch


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and shutil.which("npm")
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript, npm and the scip extra",
)
class InstalledPackagesTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        base = Path(self.scratch.name)
        self.root, self.out = base / "work", base / "out"
        write(
            self.root / "vendor" / "tinylib",
            {
                "package.json": json.dumps(
                    {"name": "tinylib", "version": "1.0.0", "types": "index.d.ts"}
                ),
                "index.d.ts": "export declare class Thing { go(): number; }\n",
            },
        )
        write(
            self.root,
            {
                "tsconfig.json": json.dumps(
                    {"compilerOptions": {"strict": True}, "include": ["*.ts"]}
                ),
                "app.ts": (
                    'import { Thing } from "tinylib";\n'
                    "export function run() {\n  return new Thing().go();\n}\n"
                ),
            },
        )
        # Offline: a local package, and a registry nothing listens on.
        self.environ = {
            **os.environ,
            "npm_config_registry": "http://127.0.0.1:9/",
            "npm_config_fetch_retries": "0",
            "npm_config_fetch_timeout": "2000",
        }

    def index(self, dependencies):
        (self.root / "package.json").write_text(
            json.dumps({"name": "app", "private": True, "dependencies": dependencies})
        )
        report = indexers.index_workspace(
            self.root, self.out, languages=("typescript",), environ=self.environ
        )
        run = report["runs"][0]
        from deepthought.analysis.tools.scip.proto import scip_pb2

        index = scip_pb2.Index()
        index.ParseFromString(Path(run["index"]).read_bytes())
        symbols = {o.symbol for d in index.documents for o in d.occurrences}
        return report, run, symbols

    def test_declared_packages_type_calls_and_leave_the_workspace_alone(self):
        report, run, symbols = self.index({"tinylib": "file:./vendor/tinylib"})
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "installed")
        self.assertEqual(run["dependencies"]["installs"][0]["manager"], "npm")
        self.assertEqual(report["coverage"]["app.ts"]["status"], "covered")
        self.assertNotIn("warning", report["coverage"]["app.ts"])
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)
        self.assertFalse((self.root / "node_modules").exists())
        receipt = json.loads(Path(run["index"] + ".sources.json").read_text())
        self.assertEqual(receipt["producer"]["dependencies"]["status"], "installed")
        self.assertEqual(receipt["producer"]["arguments"][:3], ["index", "--cwd", "."])

    def test_a_tsconfig_extending_a_package_indexes_once_installed(self):
        # ky's tsconfig extends @sindresorhus/tsconfig, which exists only in
        # node_modules: without the install, scip-typescript stops with
        # TS6053 and every file is indexer_failed.
        write(
            self.root,
            {
                "vendor/tinylib/tsconfig.json": json.dumps(
                    {"compilerOptions": {"strict": True}}
                ),
                "tsconfig.json": json.dumps(
                    {"extends": "tinylib/tsconfig.json", "include": ["*.ts"]}
                ),
            },
        )
        report, run, symbols = self.index({"tinylib": "file:./vendor/tinylib"})
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "installed")
        self.assertEqual(indexers.failed_files(report), {})
        self.assertEqual(report["coverage"]["app.ts"]["status"], "covered")
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)
        self.assertFalse((self.root / "node_modules").exists())

    def test_a_file_dependency_on_a_missing_tarball_is_left_out(self):
        # Hatchet's serverless examples depend on "file:./vendor/sdk.tgz",
        # a build artifact the repository does not hold: npm stops with
        # ENOENT and nothing of the project installs.
        _, run, symbols = self.index(
            {"tinylib": "file:./vendor/tinylib", "sdk": "file:./vendor/sdk.tgz"}
        )
        self.assertEqual(
            run["dependencies"]["status"], "installed", run["dependencies"]
        )
        self.assertEqual(
            run["dependencies"]["dropped_dependencies"],
            [{"package": ".", "name": "sdk", "spec": "file:./vendor/sdk.tgz"}],
        )
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)
        self.assertIn('"sdk"', (self.root / "package.json").read_text())

    def test_a_lockfile_behind_its_package_json_still_installs(self):
        # A dependency added to package.json without relocking: npm ci
        # refuses a lockfile out of sync with it, and nothing installed.
        write(
            self.root,
            {
                # Typed, so no @types package is fetched for it.
                "vendor/other/package.json": json.dumps(
                    {"name": "other", "version": "1.0.0", "types": "index.d.ts"}
                ),
                "vendor/other/index.d.ts": "export declare const other: number;\n",
                "package-lock.json": json.dumps(
                    {
                        "name": "app",
                        "lockfileVersion": 3,
                        "requires": True,
                        "packages": {
                            "": {
                                "name": "app",
                                "dependencies": {"tinylib": "file:./vendor/tinylib"},
                            },
                            "node_modules/tinylib": {
                                "resolved": "vendor/tinylib",
                                "link": True,
                            },
                            "vendor/tinylib": {"version": "1.0.0"},
                        },
                    }
                ),
            },
        )
        _, run, symbols = self.index(
            {"tinylib": "file:./vendor/tinylib", "other": "file:./vendor/other"}
        )
        install = run["dependencies"]["installs"][0]
        self.assertEqual(run["dependencies"]["status"], "installed", install)
        self.assertEqual(install["command"][:2], ["npm", "install"])
        self.assertTrue(install["failed_attempts"])
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)

    def test_a_peer_range_no_release_meets_still_installs(self):
        # npm 7 and later stop with ERESOLVE before installing anything.
        write(
            self.root,
            {
                # Typed, so no @types package is fetched for it.
                "vendor/other/package.json": json.dumps(
                    {"name": "other", "version": "1.0.0", "types": "index.d.ts"}
                ),
                "vendor/other/index.d.ts": "export declare const other: number;\n",
                "vendor/tinylib/package.json": json.dumps(
                    {
                        "name": "tinylib",
                        "version": "1.0.0",
                        "types": "index.d.ts",
                        "peerDependencies": {"other": "^2.0.0"},
                    }
                ),
            },
        )
        _, run, symbols = self.index(
            {"tinylib": "file:./vendor/tinylib", "other": "file:./vendor/other"}
        )
        # The root's install; vendor/tinylib, declaring a peer, is a
        # directory of its own.
        install = run["dependencies"]["installs"][0]
        self.assertEqual(install["directory"], ".")
        self.assertEqual(install["status"], "installed", install)
        self.assertIn("--legacy-peer-deps", install["command"])
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)

    def test_a_package_never_links_an_output_its_own_project_searches(self):
        # immich's server: tsconfig.json has no include (the whole
        # directory), emits into dist and excludes it. Linked to src, dist
        # took every source with it and the project had no input files.
        (self.root / "app.ts").unlink()
        write(
            self.root,
            {
                "tsconfig.json": json.dumps(
                    {
                        "compilerOptions": {"strict": True, "outDir": "dist"},
                        "exclude": ["dist", "node_modules", "vendor"],
                    }
                ),
                "src/app.ts": (
                    'import { Thing } from "tinylib";\n'
                    "export function run() {\n  return new Thing().go();\n}\n"
                ),
            },
        )
        report, run, symbols = self.index({"tinylib": "file:./vendor/tinylib"})
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["linked_outputs"], [])
        self.assertEqual(report["coverage"]["src/app.ts"]["status"], "covered")
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)

    def test_a_link_dependency_installs_with_npm(self):
        # Hatchet's cloudflare-workers example has no lockfile and depends
        # on "link:../sdk": npm, the manager without a lockfile, stops on
        # link: with EUNSUPPORTEDPROTOCOL and nothing installs.
        _, run, symbols = self.index({"tinylib": "link:./vendor/tinylib"})
        self.assertEqual(
            run["dependencies"]["status"], "installed", run["dependencies"]
        )
        self.assertEqual(
            run["dependencies"]["rewritten_links"],
            [{"package": ".", "name": "tinylib", "spec": "link:./vendor/tinylib"}],
        )
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)
        self.assertIn("link:", (self.root / "package.json").read_text())

    def test_a_file_dependency_on_a_siblings_unbuilt_output_installs(self):
        # Hatchet's sdks depend on "file:../typescript/dist", which the
        # SDK's build writes (package.json included): unbuilt, npm stops
        # with ENOENT and the run is partial.
        write(
            self.root / "sdk",
            {
                "package.json": json.dumps(
                    {
                        "name": "@x/sdk",
                        "version": "1.0.0",
                        "exports": {
                            ".": {"types": "./index.d.ts", "default": "./index.js"}
                        },
                    }
                ),
                "tsconfig.json": json.dumps(
                    {
                        "compilerOptions": {"outDir": "dist", "strict": True},
                        "include": ["src/**/*.ts"],
                    }
                ),
                "src/index.ts": "export class Sdk { run(): number { return 1; } }\n",
            },
        )
        (self.root / "app.ts").write_text(
            'import { Sdk } from "@x/sdk";\n'
            "export function run() {\n  return new Sdk().run();\n}\n"
        )
        (self.root / "tsconfig.json").write_text(
            json.dumps(
                {
                    "compilerOptions": {
                        "strict": True,
                        "moduleResolution": "bundler",
                        "module": "esnext",
                    },
                    "include": ["*.ts"],
                }
            )
        )
        _, run, symbols = self.index({"@x/sdk": "file:./sdk/dist"})
        self.assertEqual(
            run["dependencies"]["status"], "installed", run["dependencies"]
        )
        self.assertEqual(
            run["dependencies"]["materialized_outputs"],
            [{"package": "sdk", "out_dir": "sdk/dist", "source": "sdk/src"}],
        )
        self.assertTrue(any(s.endswith("Sdk#run().") for s in symbols), symbols)
        self.assertFalse((self.root / "sdk" / "dist").exists())

    def test_a_file_dependencys_prepare_script_does_not_run(self):
        marker = Path(self.scratch.name) / "prepare-ran"
        package = self.root / "vendor" / "tinylib" / "package.json"
        manifest = json.loads(package.read_text())
        manifest["scripts"] = {"prepare": f"touch {marker}"}
        package.write_text(json.dumps(manifest))
        _, run, symbols = self.index({"tinylib": "file:./vendor/tinylib"})
        self.assertEqual(run["dependencies"]["status"], "installed")
        self.assertFalse(marker.exists())
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)

    def test_a_javascript_workspace_without_a_tsconfig_is_indexed(self):
        (self.root / "tsconfig.json").unlink()
        (self.root / "app.ts").unlink()
        (self.root / "app.js").write_text(
            'import { Thing } from "tinylib";\n'
            "export function run() {\n  return new Thing().go();\n}\n"
        )
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "name": "app",
                    "private": True,
                    "dependencies": {"tinylib": "file:./vendor/tinylib"},
                }
            )
        )
        report = indexers.index_workspace(
            self.root, self.out, languages=("javascript",), environ=self.environ
        )
        (run,) = report["runs"]
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "installed")
        self.assertEqual(report["coverage"]["app.js"]["status"], "covered")
        self.assertFalse((self.root / "tsconfig.json").exists())
        from deepthought.analysis.tools.scip.proto import scip_pb2

        index = scip_pb2.Index()
        index.ParseFromString(Path(run["index"]).read_bytes())
        symbols = {o.symbol for d in index.documents for o in d.occurrences}
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)

    @unittest.skipUnless(shutil.which("bun"), "Install bun")
    def test_a_bun_lockfile_installs_with_bun(self):
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "name": "app",
                    "private": True,
                    "dependencies": {"tinylib": "file:./vendor/tinylib"},
                }
            )
        )
        import subprocess

        subprocess.run(
            ["bun", "install", "--ignore-scripts"],
            cwd=self.root,
            check=True,
            capture_output=True,
            env=self.environ,
        )
        shutil.rmtree(self.root / "node_modules")
        self.assertTrue((self.root / "bun.lock").is_file())
        report, run, symbols = self.index({"tinylib": "file:./vendor/tinylib"})
        self.assertEqual(run["dependencies"]["status"], "installed")
        self.assertEqual(run["dependencies"]["installs"][0]["manager"], "bun")
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)

    def test_a_failed_install_is_named_on_each_file_and_still_indexes(self):
        report, run, _ = self.index({"no-such-package-anywhere": "1.0.0"})
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "failed")
        self.assertEqual(
            report["coverage"]["app.ts"]["warning"], "dependencies_unavailable"
        )
        self.assertEqual(indexers.failed_files(report), {})
        # The warning says why, from the receipt (no managers' output).
        self.assertTrue(run["dependencies"]["reason"].startswith(". (npm): "))
        missing = indexers.missing_dependencies(run)
        self.assertIn("dependencies failed: . (npm): ", missing.message)

    def test_installs_get_longer_than_an_index_run(self):
        self.assertEqual(indexers.install_timeout(600, {}), 2700)
        self.assertEqual(indexers.install_timeout(4000, {}), 4000)
        self.assertEqual(
            indexers.install_timeout(600, {"DEEPTHOUGHT_INSTALL_TIMEOUT": "60"}), 60
        )


def tarball(files):
    """An npm package tarball, every file under ``package/``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(f"package/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@unittest.skipUnless(shutil.which("npm"), "Install npm")
class UnreachableLockfileHostTest(unittest.TestCase):
    """A lockfile pinning tarballs to a host that is gone still installs
    from the configured registry, checked against its integrity hash."""

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        base = Path(self.scratch.name)
        self.root, self.out = base / "work", base / "out"
        data = tarball(
            {
                "package.json": json.dumps(
                    {"name": "tinylib", "version": "1.0.0", "types": "index.d.ts"}
                ),
                "index.d.ts": "export declare class Thing { go(): number; }\n",
            }
        )
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()

        class Registry(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/tinylib/-/tinylib-1.0.0.tgz":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Registry)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        registry = f"http://127.0.0.1:{server.server_port}/"
        gone = "http://127.0.0.1:9/tinylib/-/tinylib-1.0.0.tgz"
        write(
            self.root,
            {
                "package.json": json.dumps(
                    {
                        "name": "app",
                        "private": True,
                        "dependencies": {"tinylib": "1.0.0"},
                    }
                ),
                "package-lock.json": json.dumps(
                    {
                        "name": "app",
                        "lockfileVersion": 3,
                        "requires": True,
                        "packages": {
                            "": {"name": "app", "dependencies": {"tinylib": "1.0.0"}},
                            "node_modules/tinylib": {
                                "version": "1.0.0",
                                "resolved": gone,
                                "integrity": integrity,
                            },
                        },
                    }
                ),
                "tsconfig.json": json.dumps(
                    {"compilerOptions": {"strict": True}, "include": ["*.ts"]}
                ),
                "app.ts": (
                    'import { Thing } from "tinylib";\n'
                    "export function run() {\n  return new Thing().go();\n}\n"
                ),
            },
        )
        self.environ = {
            **os.environ,
            "npm_config_registry": registry,
            "npm_config_cache": str(base / "cache"),
            "npm_config_fetch_retries": "0",
            "npm_config_fetch_timeout": "2000",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }

    def test_the_configured_registry_serves_the_pinned_tarball(self):
        report = indexers.index_workspace(
            self.root, self.out, languages=("typescript",), environ=self.environ
        )
        (run,) = report["runs"]
        self.assertEqual(run["status"], "indexed", run["detail"])
        install = run["dependencies"]["installs"][0]
        self.assertEqual(install["status"], "installed", install)
        self.assertIn("--replace-registry-host=always", install["command"])
        self.assertNotIn("warning", report["coverage"]["app.ts"])
        from deepthought.analysis.tools.scip.proto import scip_pb2

        index = scip_pb2.Index()
        index.ParseFromString(Path(run["index"]).read_bytes())
        symbols = {o.symbol for d in index.documents for o in d.occurrences}
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols), symbols)


class PinnedPnpmTest(unittest.TestCase):
    def test_the_pinned_pnpm_is_tried_first_with_npm_settings_mirrored(self):
        with tempfile.TemporaryDirectory() as scratch:
            write(
                scratch,
                {
                    "package.json": json.dumps({"packageManager": "pnpm@12.16.1"}),
                    "pnpm-lock.yaml": "",
                },
            )
            managers = js_dependencies._managers(scratch)
            self.assertEqual(
                [arguments[-1] for _, arguments, _ in managers],
                ["--config.manage-package-manager-versions=true", "--ignore-scripts"],
            )
            self.assertIn(
                "--config.manage-package-manager-versions=true",
                js_dependencies._unfrozen("pnpm", managers[0][1]),
            )
            write(scratch, {"package.json": "{}"})
            self.assertEqual(len(js_dependencies._managers(scratch)), 1)
        settings = js_dependencies._settings(
            "pnpm", {"npm_config_registry": "http://r/", "pnpm_config_x": "1"}
        )
        self.assertEqual(settings["pnpm_config_registry"], "http://r/")
        self.assertEqual(
            js_dependencies._settings("npm", {"npm_config_registry": "r"}),
            {"npm_config_registry": "r"},
        )


class UnreachableDependencyLocationTest(unittest.TestCase):
    """Which direct dependencies a failed install's unreachable URLs fetch."""

    def test_locations_are_read_from_failure_lines(self):
        output = (
            "Progress: resolved 10, reused 0\n"
            " ERR_PNPM_FETCH_403  GET https://codeload.github.com/acme/kit/"
            "tar.gz/0abc: Forbidden - 403\n"
            "npm error command git --no-replace-objects ls-remote "
            "ssh://git@github.com/acme/tool.git\n"
            "error Command failed. git@gitlab.com:team/lib.git\n"
            "Downloading https://registry.npmjs.org/ok/-/ok-1.0.0.tgz\n"
        )
        self.assertEqual(
            js_dependencies.unreachable_locations(output),
            [
                "https://codeload.github.com/acme/kit/tar.gz/0abc",
                "ssh://git@github.com/acme/tool.git",
                "ssh://git@gitlab.com/team/lib.git",
            ],
        )

    def test_spec_locations(self):
        location = js_dependencies.dependency_location
        for spec in (
            "github:acme/kit#0abc",
            "acme/kit",
            "acme/kit#semver:^1",
            "git+https://github.com/acme/kit.git#0abc",
            "git+ssh://git@github.com/acme/kit.git",
            "git@github.com:acme/kit.git",
        ):
            self.assertEqual(location(spec), ("github.com", ["acme", "kit"]), spec)
        self.assertEqual(location("gitlab:team/lib"), ("gitlab.com", ["team", "lib"]))
        self.assertEqual(
            location("https://cdn.example/pkgs/x-1.0.0.tgz"),
            ("cdn.example", ["pkgs", "x-1.0.0.tgz"]),
        )
        for spec in (
            "^1.2.0",
            "latest",
            "npm:@scope/x@1",
            "workspace:*",
            "file:../a",
            "link:../a",
            "@scope/x",
        ):
            self.assertIsNone(location(spec), spec)

    def test_only_dependencies_fetched_from_an_unreachable_location_are_left_out(self):
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch)
            write(
                copy,
                {
                    "package.json": json.dumps(
                        {
                            "dependencies": {
                                "kit": "github:acme/kit#0abc",
                                "kitten": "github:acme/kitten#1",
                                "left": "^1.0.0",
                            }
                        }
                    ),
                    "packages/a/package.json": json.dumps(
                        {"devDependencies": {"x": "https://cdn.example/x-1.tgz"}}
                    ),
                },
            )
            # No registry publishes these names: they are left out.
            registry = mock.patch.object(
                js_dependencies, "registry_versions", return_value=[]
            )
            with registry:
                dropped = js_dependencies.drop_unreachable_dependencies(
                    copy,
                    ".",
                    {
                        "https://codeload.github.com/acme/kit/tar.gz/0abc",
                        "https://cdn.example/x-1.tgz",
                        "https://registry.npmjs.org/left/-/left-1.0.0.tgz",
                    },
                )
            self.assertEqual(
                [(d["package"], d["name"]) for d in dropped],
                [(".", "kit"), ("packages/a", "x")],
            )
            root = json.loads((copy / "package.json").read_text())
            self.assertEqual(set(root["dependencies"]), {"kitten", "left"})


class WithdrawnReleaseTest(unittest.TestCase):
    """A pinned release the registry has withdrawn gets the nearest
    published release of its compatible line, and the rest installs as
    the lockfile pins it."""

    BERRY_LOCK = (
        "__metadata:\n  version: 8\n\n"
        '"cal@npm:^0.20.1":\n  version: 0.20.1\n'
        '  resolution: "cal@npm:0.20.1"\n\n'
        '"cal@npm:0.21.0, cal@npm:^0.21.0":\n  version: 0.21.0\n'
        '  resolution: "cal@npm:0.21.0"\n'
    )

    def test_each_manager_reports_the_withdrawn_release(self):
        output = "\n".join(
            [
                '➤ YN0016: │ cal@npm:0.20.1: Registry failed to return reference "0.20.1"',
                "npm error 404 Not Found - GET https://registry.npmjs.org/@acme/kit/-/kit-2.3.4.tgz",
                " ERR_PNPM_FETCH_404  GET https://registry.npmjs.org/left/-/left-1.0.1.tgz: Not Found - 404",
                # A tarball fetched without a failure is not withdrawn.
                "fetched https://registry.npmjs.org/ok/-/ok-1.0.0.tgz",
            ]
        )
        self.assertEqual(
            js_dependencies.withdrawn_releases(output),
            [("@acme/kit", "2.3.4"), ("cal", "0.20.1"), ("left", "1.0.1")],
        )

    def test_yarn_berry_and_npm_report_it_in_other_words(self):
        output = "\n".join(
            [
                # Yarn 2+ fetching the tarball: the 404 and URL come below.
                "YN0035: │ left@npm:1.0.1: Package not found",
                "YN0035: │   Response Code: 404 (Not Found)",
                "YN0035: │   Request Method: GET",
                "YN0035: │   Request URL: https://registry.yarnpkg.com/left/-/left-1.0.1.tgz",
                "npm error notarget No matching version found for @acme/kit@2.3.4.",
            ]
        )
        self.assertEqual(
            js_dependencies.withdrawn_releases(output),
            [("@acme/kit", "2.3.4"), ("left", "1.0.1")],
        )

    def test_npm_asks_for_the_stand_in_and_drops_the_locked_entries(self):
        lock = {
            "lockfileVersion": 3,
            "packages": {
                "": {"dependencies": {"left": "1.0.1", "ok": "^6.0.0"}},
                "node_modules/left": {"version": "1.0.1"},
                "node_modules/b/node_modules/left": {"version": "2.0.0"},
                "node_modules/ok": {"version": "6.0.0"},
            },
        }
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            write(
                root,
                {
                    "package.json": json.dumps(
                        {"dependencies": {"left": "1.0.1", "ok": "^6.0.0"}}
                    ),
                    "package-lock.json": json.dumps(lock),
                },
            )
            with mock.patch.object(
                js_dependencies, "registry_versions", return_value=["1.0.0", "2.0.0"]
            ):
                js_dependencies.pin_withdrawn_releases(
                    root,
                    "npm",
                    False,
                    [("left", "1.0.1")],
                    lockfile="package-lock.json",
                )
            package = json.loads((root / "package.json").read_text())
            # npm refuses an override that contradicts a direct dependency.
            self.assertEqual(package["dependencies"], {"left": "1.0.0", "ok": "^6.0.0"})
            self.assertEqual(package["overrides"], {"left@1.0.1": "1.0.0"})
            kept = json.loads((root / "package-lock.json").read_text())["packages"]
            self.assertEqual(
                sorted(kept),
                ["", "node_modules/b/node_modules/left", "node_modules/ok"],
            )

    def test_yarn_classic_drops_the_locked_entry(self):
        lock = (
            "# yarn lockfile v1\n\n\n"
            'left@^1.0.0:\n  version "1.0.1"\n'
            '  resolved "https://registry.yarnpkg.com/left/-/left-1.0.1.tgz"\n\n'
            'ok@^6.0.0:\n  version "6.0.0"\n'
        )
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            write(root, {"package.json": "{}", "yarn.lock": lock})
            with mock.patch.object(
                js_dependencies, "registry_versions", return_value=["1.0.0"]
            ):
                js_dependencies.pin_withdrawn_releases(
                    root, "yarn", False, [("left", "1.0.1")], lockfile="yarn.lock"
                )
            self.assertEqual(
                (root / "yarn.lock").read_text(),
                '# yarn lockfile v1\n\n\nok@^6.0.0:\n  version "6.0.0"\n',
            )

    def test_the_stand_in_comes_from_the_same_compatible_line(self):
        nearest = js_dependencies.nearest_release
        published = ["0.19.0", "0.20.0", "0.21.0", "1.2.0", "1.4.0", "2.0.0-rc.1"]
        self.assertEqual(nearest("0.20.1", published), "0.20.0")
        self.assertEqual(nearest("1.3.0", published), "1.2.0")
        self.assertEqual(nearest("1.0.0", published), "1.2.0")
        self.assertIsNone(nearest("0.22.0", published))
        self.assertIsNone(nearest("2.0.0", published))

    def test_a_yarn_berry_lockfile_pins_through_its_descriptors(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            write(
                root,
                {
                    "package.json": json.dumps({"resolutions": {"x": "1.0.0"}}),
                    "yarn.lock": self.BERRY_LOCK,
                },
            )
            with mock.patch.object(
                js_dependencies, "registry_versions", return_value=["0.20.0", "0.21.0"]
            ):
                pinned = js_dependencies.pin_withdrawn_releases(
                    root, "yarn", True, [("cal", "0.20.1")]
                )
            self.assertEqual(
                pinned, [{"name": "cal", "version": "0.20.1", "substitute": "0.20.0"}]
            )
            package = json.loads((root / "package.json").read_text())
            self.assertEqual(
                package["resolutions"], {"x": "1.0.0", "cal@npm:^0.20.1": "npm:0.20.0"}
            )

    def test_npm_and_pnpm_pin_the_withdrawn_release_alone(self):
        for manager, field in (("npm", ["overrides"]), ("pnpm", ["pnpm", "overrides"])):
            with tempfile.TemporaryDirectory() as scratch:
                root = Path(scratch)
                write(root, {"package.json": "{}"})
                with mock.patch.object(
                    js_dependencies,
                    "registry_versions",
                    return_value=["1.0.0", "1.1.0"],
                ):
                    js_dependencies.pin_withdrawn_releases(
                        root, manager, False, [("left", "1.0.1")]
                    )
                found = json.loads((root / "package.json").read_text())
                for key in field:
                    found = found[key]
                self.assertEqual(found, {"left@1.0.1": "1.0.0"}, manager)

    def test_prepare_retries_with_the_stand_in_and_records_it(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "ws"
            write(
                root,
                {
                    "package.json": '{"dependencies": {"cal": "^0.20.1"}}',
                    "yarn.lock": self.BERRY_LOCK,
                },
            )
            calls = []

            def install(root, copy, relative, manager, arguments, *rest):
                calls.append(arguments)
                if arguments is js_dependencies.YARN_BERRY_RELOCK:
                    (copy / relative / "node_modules").mkdir()
                    return {"directory": relative, "status": "installed"}
                return {
                    "directory": relative,
                    "status": "failed",
                    "detail": "YN0016: │ cal@npm:0.20.1: Registry failed to"
                    ' return reference "0.20.1"',
                }

            with (
                mock.patch.object(js_dependencies, "_install", side_effect=install),
                mock.patch.object(
                    js_dependencies, "registry_versions", return_value=["0.20.0"]
                ),
                mock.patch.object(js_dependencies, "acquire_types", return_value={}),
                mock.patch.object(
                    js_dependencies, "link_unbuilt_outputs", return_value=[]
                ),
            ):
                outcome = js_dependencies.prepare(root, Path(scratch) / "s")
            self.assertEqual(
                calls, [js_dependencies.YARN_BERRY, js_dependencies.YARN_BERRY_RELOCK]
            )
            self.assertEqual(outcome["status"], "installed")
            self.assertEqual(
                outcome["withdrawn_releases"],
                [
                    {
                        "directory": ".",
                        "name": "cal",
                        "version": "0.20.1",
                        "substitute": "0.20.0",
                    }
                ],
            )
            self.assertIn("cal 0.20.1 withdrawn", outcome["reason"])
            # The workspace itself is untouched.
            self.assertNotIn(
                "resolutions", json.loads((root / "package.json").read_text())
            )


@unittest.skipUnless(shutil.which("npm"), "Install npm")
class UnreachableDependencyHostTest(unittest.TestCase):
    """A dependency on a URL its host refuses is left out, and the
    project's other packages install without it."""

    def test_the_rest_installs_and_the_left_out_package_is_named(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        data = tarball(
            {
                "package.json": json.dumps(
                    {"name": "tinylib", "version": "1.0.0", "types": "index.d.ts"}
                ),
                "index.d.ts": "export declare class Thing {}\n",
            }
        )
        packument = {}

        class Registry(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/tinylib":
                    body = json.dumps(packument).encode()
                elif self.path == "/tinylib/-/tinylib-1.0.0.tgz":
                    body = data
                else:
                    self.send_response(403)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Registry)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        registry = f"http://127.0.0.1:{server.server_port}/"
        packument.update(
            {
                "name": "tinylib",
                "dist-tags": {"latest": "1.0.0"},
                "versions": {
                    "1.0.0": {
                        "name": "tinylib",
                        "version": "1.0.0",
                        "types": "index.d.ts",
                        "dist": {
                            "tarball": registry + "tinylib/-/tinylib-1.0.0.tgz",
                            "integrity": "sha512-"
                            + base64.b64encode(hashlib.sha512(data).digest()).decode(),
                        },
                    }
                },
            }
        )
        refused = registry + "private/gone-1.0.0.tgz"
        root = base / "work"
        write(
            root,
            {
                "package.json": json.dumps(
                    {
                        "name": "app",
                        "private": True,
                        "dependencies": {"tinylib": "1.0.0", "gone": refused},
                    }
                ),
                "app.ts": 'import { Thing } from "tinylib";\n',
            },
        )
        environ = {
            **os.environ,
            "npm_config_registry": registry,
            "npm_config_cache": str(base / "cache"),
            "npm_config_fetch_retries": "0",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        outcome = js_dependencies.prepare(root, base / "out", environ=environ)
        self.assertEqual(outcome["status"], "partial", outcome)
        self.assertEqual(
            outcome["unreachable_dependencies"],
            [
                {
                    "package": ".",
                    "name": "gone",
                    "spec": refused,
                    "location": refused,
                }
            ],
        )
        self.assertIn("gone left out", outcome["reason"])
        installed = Path(outcome["root"]) / "node_modules"
        self.assertTrue((installed / "tinylib" / "index.d.ts").is_file())
        self.assertFalse((installed / "gone").exists())
        # The workspace itself is unchanged.
        self.assertIn(
            "gone", json.loads((root / "package.json").read_text())["dependencies"]
        )

        # A fork of a package the registry publishes, fetched from a host
        # that refuses it: the registry's release stands in, the version
        # its git ref names when published.
        fork = base / "fork"
        spec = registry + "private/tinylib.git#release/v1.0.0-fork.3"
        write(
            fork,
            {
                "package.json": json.dumps(
                    {"name": "app", "private": True, "dependencies": {"tinylib": spec}}
                ),
                "app.ts": 'import { Thing } from "tinylib";\n',
            },
        )
        outcome = js_dependencies.prepare(fork, base / "out-fork", environ=environ)
        self.assertEqual(outcome["status"], "installed", outcome)
        (substituted,) = outcome["unreachable_dependencies"]
        self.assertEqual(
            (substituted["name"], substituted["substitute"]), ("tinylib", "1.0.0")
        )
        self.assertIn("tinylib installed as registry release 1.0.0", outcome["reason"])
        installed = Path(outcome["root"]) / "node_modules"
        self.assertTrue((installed / "tinylib" / "index.d.ts").is_file())


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript and the scip extra",
)
class JsconfigTest(unittest.TestCase):
    """A JavaScript project keeps its compiler options in jsconfig.json:
    preact maps ``preact`` to its own sources through its ``paths``."""

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        base = Path(self.scratch.name)
        self.root, self.out = base / "work", base / "out"
        write(
            self.root,
            {
                "jsconfig.json": json.dumps(
                    {
                        "compilerOptions": {
                            "baseUrl": ".",
                            "paths": {"mylib": ["./lib/index.js"]},
                        }
                    }
                ),
                "lib/index.js": "export function hello() {\n  return 1;\n}\n",
                "src/app.js": (
                    'import { hello } from "mylib";\n'
                    "export function run() {\n  return hello();\n}\n"
                ),
            },
        )

    def symbols(self):
        report = indexers.index_workspace(
            self.root, self.out, languages=("javascript", "typescript")
        )
        from deepthought.analysis.tools.scip.proto import scip_pb2

        found = set()
        for run in report["runs"]:
            self.assertEqual(run["status"], "indexed", run["detail"])
            index = scip_pb2.Index()
            index.ParseFromString(Path(run["index"]).read_bytes())
            for document in index.documents:
                if document.relative_path == "src/app.js":
                    found |= {o.symbol for o in document.occurrences}
        self.assertEqual(report["coverage"]["src/app.js"]["status"], "covered")
        return found

    def test_a_workspace_without_a_tsconfig_reads_the_jsconfig_paths(self):
        symbols = self.symbols()
        self.assertTrue(
            any(s.endswith("`index.js`/hello().") for s in symbols), symbols
        )

    def test_files_outside_every_tsconfig_read_the_jsconfig_paths(self):
        # Like preact's demo/tsconfig.json: the root's files are indexed by
        # the pass over files outside every tsconfig.
        write(
            self.root,
            {
                "demo/tsconfig.json": json.dumps({"include": ["*.ts"]}),
                "demo/main.ts": "export const one = 1;\n",
            },
        )
        symbols = self.symbols()
        self.assertTrue(
            any(s.endswith("`index.js`/hello().") for s in symbols), symbols
        )


if __name__ == "__main__":
    unittest.main()


class UntypedPackagesTest(unittest.TestCase):
    def test_declared_packages_without_declarations_or_types(self):
        with tempfile.TemporaryDirectory() as scratch:
            modules = {
                "plain": {"name": "plain"},
                "typed": {"name": "typed", "types": "index.d.ts"},
                "exported": {"name": "exported", "exports": {".": {"types": "a.d.ts"}}},
                "beside": {"name": "beside"},
                "covered": {"name": "covered"},
                "@scope/thing": {"name": "@scope/thing"},
            }
            files = {
                f"node_modules/{name}/package.json": json.dumps(manifest)
                for name, manifest in modules.items()
            }
            files["node_modules/beside/index.d.ts"] = "export {};\n"
            files["node_modules/@types/covered/package.json"] = "{}"
            files["package.json"] = json.dumps(
                {
                    "dependencies": {name: "1" for name in modules},
                    "devDependencies": {"missing": "1", "@types/node": "1"},
                }
            )
            write(scratch, files)
            self.assertEqual(
                js_dependencies.untyped_packages(scratch),
                [("@scope/thing", "scope__thing"), ("plain", "plain")],
            )


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-typescript"])
    and shutil.which("npm")
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-typescript, npm and the scip extra",
)
class TypeAcquisitionTest(unittest.TestCase):
    """A plain JavaScript package's calls are typed through the
    DefinitelyTyped package the pinned types-registry names."""

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        base = Path(self.scratch.name)
        self.root, self.out = base / "work", base / "out"
        data = tarball(
            {
                "package.json": json.dumps(
                    {
                        "name": "@types/plainlib",
                        "version": "1.0.0",
                        "types": "index.d.ts",
                    }
                ),
                "index.d.ts": "export declare class Thing { go(): number; }\n",
            }
        )
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        holder = {}

        class Registry(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                port = holder["port"]
                if self.path.lower() in ("/@types%2fplainlib", "/@types/plainlib"):
                    body = json.dumps(
                        {
                            "name": "@types/plainlib",
                            "dist-tags": {"latest": "1.0.0"},
                            "versions": {
                                "1.0.0": {
                                    "name": "@types/plainlib",
                                    "version": "1.0.0",
                                    "dist": {
                                        "tarball": f"http://127.0.0.1:{port}/t.tgz",
                                        "integrity": integrity,
                                    },
                                }
                            },
                        }
                    ).encode()
                elif self.path == "/t.tgz":
                    body = data
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Registry)
        holder["port"] = server.server_port
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        write(
            self.root,
            {
                "vendor/plainlib/package.json": json.dumps(
                    {"name": "plainlib", "version": "1.0.0", "main": "index.js"}
                ),
                "vendor/plainlib/index.js": (
                    "class Thing { go() { return 1; } }\nmodule.exports = { Thing };\n"
                ),
                "package.json": json.dumps(
                    {
                        "name": "app",
                        "private": True,
                        "dependencies": {"plainlib": "file:./vendor/plainlib"},
                    }
                ),
                "app.js": (
                    'const { Thing } = require("plainlib");\n'
                    "function run() {\n  return new Thing().go();\n}\n"
                    "module.exports = { run };\n"
                ),
            },
        )
        self.environ = {
            **os.environ,
            "npm_config_registry": f"http://127.0.0.1:{server.server_port}/",
            "npm_config_cache": str(base / "cache"),
            "npm_config_fetch_retries": "0",
            "npm_config_fetch_timeout": "2000",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }

    def index(self, registry):
        original = js_dependencies._types_registry
        js_dependencies._types_registry = registry
        try:
            report = indexers.index_workspace(
                self.root, self.out, languages=("javascript",), environ=self.environ
            )
        finally:
            js_dependencies._types_registry = original
        (run,) = report["runs"]
        from deepthought.analysis.tools.scip.proto import scip_pb2

        index = scip_pb2.Index()
        index.ParseFromString(Path(run["index"]).read_bytes())
        symbols = {o.symbol for d in index.documents for o in d.occurrences}
        return report, run, symbols

    def test_an_untyped_package_gets_its_definitely_typed_package(self):
        report, run, symbols = self.index(
            lambda environ: {"plainlib": {js_dependencies.TYPES_TAG: "1.0.0"}}
        )
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "installed")
        (install,) = run["dependencies"]["installs"]
        self.assertEqual(
            install["types"],
            {
                "status": "acquired",
                "packages": ["@types/plainlib@1.0.0"],
                "detail": None,
            },
        )
        self.assertTrue(
            any("@types/plainlib" in s and s.endswith("Thing#go().") for s in symbols),
            symbols,
        )
        self.assertFalse((self.root / "node_modules").exists())

    def test_a_failed_acquisition_makes_the_install_partial(self):
        from deepthought.common.tool_provisioning import ToolInstallFailed

        def unreachable(environ):
            raise ToolInstallFailed("installing types-registry failed: offline")

        report, run, _ = self.index(unreachable)
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "partial")
        (install,) = run["dependencies"]["installs"]
        self.assertEqual(install["types"]["status"], "failed")
        self.assertIn("offline", install["types"]["detail"])
        self.assertEqual(
            report["coverage"]["app.js"]["warning"], "dependencies_unavailable"
        )


class UnbuiltEntryStubTest(unittest.TestCase):
    def stubs(self, files, built=()):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as copy,
        ):
            write(root, {name: "" for name in built})
            write(copy, files)
            written = js_dependencies.stub_unbuilt_entries(root, copy)
            return {name: (Path(copy) / name).read_text() for name in written}

    def test_each_bundled_entry_reexports_the_source_its_subpath_names(self):
        package = {
            "name": "contracts",
            "exports": {
                ".": "./dist/contracts.js",
                "./resources/site": {
                    "types": "./dist/site.d.mts",
                    "import": "./dist/contracts-resources-site.mjs",
                },
                "./package.json": "./package.json",
            },
        }
        self.assertEqual(
            self.stubs(
                {
                    "packages/contracts/package.json": json.dumps(package),
                    "packages/contracts/src/index.ts": "export default 1;\n",
                    "packages/contracts/src/resources/site.ts": "export const a = 1;\n",
                }
            ),
            {
                "packages/contracts/dist/contracts.d.ts": (
                    'export * from "../src/index.js";\n'
                    'export { default } from "../src/index.js";\n'
                ),
                "packages/contracts/dist/site.d.mts": (
                    'export * from "../src/resources/site.js";\n'
                ),
                "packages/contracts/dist/contracts-resources-site.d.mts": (
                    'export * from "../src/resources/site.js";\n'
                ),
            },
        )

    def test_main_and_types_entries_and_a_condition_naming_the_source(self):
        self.assertEqual(
            self.stubs(
                {
                    "a/package.json": json.dumps(
                        {
                            "name": "a",
                            "main": "dist/index.mjs",
                            "types": "./dist/index.d.ts",
                        }
                    ),
                    "a/src/index.tsx": "export const a = 1;\n",
                    "b/package.json": json.dumps(
                        {
                            "name": "b",
                            "exports": {
                                "source": "./lib/main.ts",
                                "default": "./dist/b.js",
                            },
                        }
                    ),
                    "b/lib/main.ts": "export const b = 1;\n",
                    "b/src/index.ts": "export const other = 1;\n",
                }
            ),
            {
                "a/dist/index.d.mts": 'export * from "../src/index.js";\n',
                "a/dist/index.d.ts": 'export * from "../src/index.js";\n',
                "b/dist/b.d.ts": 'export * from "../lib/main.js";\n',
            },
        )

    def test_built_unclear_or_compiler_resolved_entries_are_left_alone(self):
        self.assertEqual(
            self.stubs(
                {
                    # Built in the workspace.
                    "built/package.json": json.dumps(
                        {"name": "built", "main": "./dist/index.js"}
                    ),
                    "built/src/index.ts": "",
                    # Two sources for one subpath.
                    "two/package.json": json.dumps(
                        {"name": "two", "exports": {"./x": "./dist/x.js"}}
                    ),
                    "two/src/x.ts": "",
                    "two/src/x/index.ts": "",
                    # The compiler reads index.ts for index.js itself.
                    "plain/package.json": json.dumps(
                        {"name": "plain", "main": "./index.js"}
                    ),
                    "plain/index.ts": "",
                    # No source for the subpath.
                    "none/package.json": json.dumps(
                        {"name": "none", "main": "./dist/index.js"}
                    ),
                    "none/lib/other.ts": "",
                },
                built=("built/dist/index.js",),
            ),
            {},
        )
