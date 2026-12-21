"""How go_facts.collect runs modules: side by side, and once per source state."""

import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from deepthought.analysis.adapters.languages.go import facts as go_facts
from go_stubs import needs_go

SOURCE = 'package {name}\n\nfunc Hello() string {{ return "{name}" }}\n'


class WorkerTests(unittest.TestCase):
    def test_workers_follow_the_environment_cpus_and_jobs(self):
        variable = go_facts.FACTS_WORKERS_VARIABLE
        self.assertEqual(go_facts.facts_workers(9, environ={variable: "3"}), 3)
        self.assertEqual(go_facts.facts_workers(9, environ={}, cpus=4), 4)
        self.assertEqual(go_facts.facts_workers(2, environ={}, cpus=4), 2)
        self.assertEqual(go_facts.facts_workers(0, environ={}, cpus=4), 1)
        with self.assertRaisesRegex(ValueError, "positive whole number"):
            go_facts.facts_workers(9, environ={variable: "0"})

    def test_a_source_edit_changes_the_run_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "go.mod").write_text("module example.test/a\n\ngo 1.22\n")
            (root / "a.go").write_text(SOURCE.format(name="a"))
            before = go_facts._run_key(root, "", False)
            self.assertEqual(before, go_facts._run_key(root, "", False))
            time.sleep(0.01)
            (root / "a.go").write_text(SOURCE.format(name="a") + "\n")
            self.assertNotEqual(before, go_facts._run_key(root, "", False))


@needs_go
class CollectTests(unittest.TestCase):
    def test_modules_are_checked_once_per_source_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = []
            for name in ("a", "b", "c"):
                (root / name).mkdir()
                (root / name / "go.mod").write_text(
                    f"module example.test/{name}\n\ngo 1.22\n"
                )
                (root / name / f"{name}.go").write_text(SOURCE.format(name=name))
                files.append(f"{name}/{name}.go")
            checked = mock.Mock(wraps=go_facts._check_module)
            with mock.patch.object(go_facts, "_check_module", checked):
                first = go_facts.collect(root, files, ["a", "b", "c"])
                self.assertEqual(checked.call_count, 3)
                self.assertEqual(sorted(first.checked), sorted(files))
                self.assertEqual(
                    first.modules, {"a": "checked", "b": "checked", "c": "checked"}
                )
                # A later call (another tool, another file set) reuses them.
                again = go_facts.collect(root, files[:1], ["a", "b", "c"])
                self.assertEqual(checked.call_count, 3)
                self.assertEqual(sorted(again.checked), files[:1])
                # An edited module is checked again; the others are not.
                time.sleep(0.01)
                (root / "b" / "b.go").write_text(SOURCE.format(name="b") + "\n")
                go_facts.collect(root, files, ["a", "b", "c"])
                self.assertEqual(checked.call_count, 4)

    def test_a_replaced_path_under_the_module_is_the_replacement(self):
        # shop/api is a module of its own at ../shop-api, not shop's api/.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "shop").mkdir()
            (root / "shop-api" / "config").mkdir(parents=True)
            (root / "shop" / "go.mod").write_text(
                "module example.test/shop\n\ngo 1.22\n\n"
                "require example.test/shop/api v0.0.0\n\n"
                "replace example.test/shop/api => ../shop-api // local\n"
            )
            (root / "shop-api" / "go.mod").write_text(
                "module example.test/shop/api\n\ngo 1.22\n"
            )
            (root / "shop-api" / "config" / "config.go").write_text(
                "package config\n\ntype Config struct {\n"
                '\tAddress string `json:"address"`\n}\n'
            )
            (root / "shop" / "main.go").write_text(
                'package main\n\nimport "example.test/shop/api/config"\n\n'
                "func main() { _ = config.Config{} }\n"
            )
            facts = go_facts.collect(root, ["shop/main.go"], ["shop"])
            self.assertEqual(facts.partial, {})
            self.assertEqual(facts.checked, {"shop/main.go"})

    def test_a_dependency_that_fails_to_check_is_checked_once(self):
        # lib's packages form a ladder: each rung's two packages import both
        # of the rung below, down to a package with a duplicate declaration
        # (as a stray copy of a file leaves). Checking a failed package again
        # for every importer takes 2^depth checks; once each, a few dozen.
        depth = 24
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "lib"
            (lib / "p0").mkdir(parents=True)
            (lib / "go.mod").write_text("module example.test/lib\n\ngo 1.22\n")
            (lib / "p0" / "a.go").write_text("package p0\n\nfunc Base() {}\n")
            (lib / "p0" / "a 2.go").write_text("package p0\n\nfunc Base() {}\n")
            below = ["p0"]
            for rung in range(1, depth + 1):
                names = [f"p{rung}a", f"p{rung}b"]
                for name in names:
                    (lib / name).mkdir()
                    imports = "".join(f'\t"example.test/lib/{p}"\n' for p in below)
                    uses = "".join(f"\t{p}.Base()\n" for p in below)
                    (lib / name / f"{name}.go").write_text(
                        f"package {name}\n\nimport (\n{imports})\n\n"
                        f"func Base() {{\n{uses}}}\n"
                    )
                below = names
            (root / "app").mkdir()
            (root / "app" / "go.mod").write_text(
                "module example.test/app\n\ngo 1.22\n\n"
                "require example.test/lib v0.0.0\n\n"
                "replace example.test/lib => ../lib\n"
            )
            (root / "app" / "main.go").write_text(
                f'package main\n\nimport "example.test/lib/{below[0]}"\n\n'
                f"func main() {{ {below[0]}.Base() }}\n"
            )
            facts = go_facts.collect(root, ["app/main.go"], ["app"], timeout=60)
            self.assertEqual(facts.modules, {"app": "checked"})
            self.assertEqual(facts.checked, {"app/main.go"})

    def test_a_later_process_reads_the_output_kept_for_the_same_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            for name in ("a", "b"):
                (root / name).mkdir(parents=True)
                (root / name / "go.mod").write_text(
                    f"module example.test/{name}\n\ngo 1.22\n"
                )
            (root / "a" / "a.go").write_text(SOURCE.format(name="a"))
            # b imports a from the repository (a replace directory).
            (root / "b" / "go.mod").write_text(
                "module example.test/b\n\ngo 1.22\n\nrequire example.test/a v0.0.0\n"
                "\nreplace example.test/a => ../a\n"
            )
            (root / "b" / "b.go").write_text(
                'package b\n\nimport "example.test/a"\n\n'
                "func Hello() string { return a.Hello() }\n"
            )
            files = ["a/a.go", "b/b.go"]
            environ = {"DEEPTHOUGHT_CACHE": str(Path(directory) / "cache")}
            with mock.patch.dict(os.environ, environ):

                def collect():
                    # A new process: nothing is remembered in this one.
                    go_facts._RUNS.clear()
                    runs = mock.Mock(wraps=subprocess.run)
                    with mock.patch.object(go_facts.subprocess, "run", runs):
                        facts = go_facts.collect(root, files, ["a", "b"])
                    gofacts = [
                        call
                        for call in runs.call_args_list
                        if Path(call.args[0][0]).name.startswith("gofacts")
                    ]
                    return facts, len(gofacts)

                first, ran = collect()
                self.assertEqual(ran, 2)
                again, ran = collect()
                self.assertEqual(ran, 0)
                self.assertEqual(again.modules, first.modules)
                self.assertEqual(sorted(again.checked), sorted(first.checked))
                # An edit to a is read again by a and by b, which loads it.
                (root / "a" / "a.go").write_text(SOURCE.format(name="a") + "\n")
                _, ran = collect()
                self.assertEqual(ran, 2)


if __name__ == "__main__":
    unittest.main()
