"""Behavior through the standalone SDK; source truth is independent fixture data."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from pathlib import Path

from deepthought import AnalysisResult, analyze_repository

FIXTURES = Path(__file__).parent / "fixtures"


class EngineTests(unittest.TestCase):
    def test_reading_files_in_worker_processes_gives_the_serial_result(self):
        def write(workspace):
            for index in range(150):
                (Path(workspace) / f"m{index}.py").write_text(
                    f"import m{(index + 1) % 150}\n\n"
                    f"def f{index}(value):\n"
                    f"    return m{(index + 1) % 150}.f{(index + 1) % 150}(value)\n"
                )
            (Path(workspace) / "broken.py").write_text("def (:\n")

        results = []
        for workers in ("1", "3"):
            with tempfile.TemporaryDirectory() as workspace:
                write(workspace)
                previous = os.environ.get("DEEPTHOUGHT_PARSE_WORKERS")
                os.environ["DEEPTHOUGHT_PARSE_WORKERS"] = workers
                try:
                    results.append(
                        analyze_repository(
                            workspace,
                            repository_id="fixture",
                            languages=("python",),
                        )
                    )
                finally:
                    if previous is None:
                        os.environ.pop("DEEPTHOUGHT_PARSE_WORKERS")
                    else:
                        os.environ["DEEPTHOUGHT_PARSE_WORKERS"] = previous

        serial, parallel = results
        self.assertEqual(len(serial.coverage), 151)
        self.assertTrue(serial.call_sites)
        self.assertEqual(serial, parallel)

    def test_oversized_files_consume_the_aggregate_read_budget(self):
        with tempfile.TemporaryDirectory() as workspace:
            for name in ("a.py", "b.py", "c.py"):
                (Path(workspace) / name).write_text("#" * 100)
            result = analyze_repository(
                workspace,
                repository_id="fixture",
                languages=("python",),
                max_file_bytes=8,
                max_total_bytes=10,
            )
        self.assertEqual(result.status, "failed")
        self.assertIn("total_byte_limit", {d.code for d in result.diagnostics})
        self.assertEqual([c.file for c in result.coverage], ["a.py", "b.py"])

    def test_a_go_vendor_directory_is_not_repository_source(self):
        # vendor/ beside a go.mod with modules.txt holds dependency copies; a
        # directory merely named vendor is the repository's own code.
        with tempfile.TemporaryDirectory() as workspace:
            files = {
                "go.mod": "module example.com/app\n\ngo 1.21\n",
                "main.go": "package main\n\nfunc main() {}\n",
                "vendor/modules.txt": "# example.com/dep v1.0.0\nexample.com/dep\n",
                "vendor/example.com/dep/dep.go": "package dep\n\nfunc Hello() {}\n",
                "web/vendor/lib.go": "package vendor\n\nfunc Own() {}\n",
            }
            for name, text in files.items():
                path = Path(workspace) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            result = analyze_repository(
                workspace, repository_id="fixture", languages=("go",)
            )
        self.assertEqual(
            sorted(c.file for c in result.coverage),
            ["go.mod", "main.go", "web/vendor/lib.go"],
        )

    def test_snapshot_distinguishes_complete_and_cancelled_empty_analysis(self):
        with tempfile.TemporaryDirectory() as workspace:
            complete = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
            cancel = Event()
            cancel.set()
            cancelled = analyze_repository(
                workspace,
                repository_id="fixture",
                languages=("python",),
                cancel_event=cancel,
            )
        self.assertEqual(complete.status, "succeeded")
        self.assertEqual(cancelled.status, "cancelled")
        self.assertNotEqual(complete.snapshot_id, cancelled.snapshot_id)

    def test_incompatible_source_paths_are_disclosed_without_aborting_analysis(self):
        with tempfile.TemporaryDirectory() as workspace:
            (Path(workspace) / "good.py").write_text("class Good: pass\n")
            (Path(workspace) / "C:helper.py").write_text("class DriveName: pass\n")
            (Path(workspace) / "bad\\helper.py").write_text("class Backslash: pass\n")
            result = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
        self.assertEqual(result.status, "partial")
        self.assertEqual([d.symbol for d in result.definitions], ["Good"])
        self.assertEqual(
            [d.code for d in result.diagnostics], ["invalid_source_path"] * 2
        )
        self.assertTrue(all(d.file is None for d in result.diagnostics))
        self.assertEqual(AnalysisResult.from_json(result.to_json()), result)

    def test_python_definitions_match_owned_fixture(self):
        result = analyze_repository(
            FIXTURES / "python", repository_id="fixture", languages=("python",)
        )
        expected = json.loads((FIXTURES / "expected.json").read_text())["languages"][
            "python"
        ]["definitions"]
        observed = [
            {key: item[key] for key in ("file", "symbol", "kind", "line")}
            for item in result.to_dict()["definitions"]
        ]
        self.assertCountEqual(observed, expected)
        self.assertEqual(result.status, "succeeded")

    def test_cli_emits_the_same_artifact_as_sdk(self):
        result = analyze_repository(
            FIXTURES / "python", repository_id="fixture", languages=("python",)
        )
        command = [
            sys.executable,
            "-m",
            "deepthought",
            "analyze",
            str(FIXTURES / "python"),
            "--repository-id",
            "fixture",
            "--language",
            "python",
        ]
        run = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), result.to_dict())

    def test_typescript_definitions_and_file_coverage_match_fixture(self):
        result = analyze_repository(
            FIXTURES / "typescript", repository_id="fixture", languages=("typescript",)
        )
        expected = json.loads((FIXTURES / "expected.json").read_text())["languages"][
            "typescript"
        ]["definitions"]
        observed = [
            {key: item[key] for key in ("file", "symbol", "kind", "line")}
            for item in result.to_dict()["definitions"]
        ]
        self.assertCountEqual(observed, expected)
        manifests = {"package.json", "tsconfig.json"}
        self.assertEqual(
            {item.file for item in result.coverage},
            {item["file"] for item in expected} | manifests,
        )
        self.assertTrue(all(item.status == "analyzed" for item in result.coverage))
        self.assertEqual(
            result.capabilities,
            ("call_sites", "definitions", "impls", "imports", "packages", "supertypes"),
        )

    def test_artifact_round_trip_and_relocation_are_stable(self):
        original = analyze_repository(
            FIXTURES / "python", repository_id="fixture", languages=("python",)
        )
        self.assertEqual(AnalysisResult.from_json(original.to_json()), original)
        with tempfile.TemporaryDirectory() as workspace:
            shutil.copytree(FIXTURES / "python", Path(workspace) / "copy")
            relocated = analyze_repository(
                Path(workspace) / "copy", repository_id="fixture", languages=("python",)
            )
        self.assertEqual(original.to_json(), relocated.to_json())
        encoded = json.loads(original.to_json())
        encoded["schema_version"] = "999"
        with self.assertRaises(ValueError):
            AnalysisResult.from_json(json.dumps(encoded))

    def test_syntax_error_is_partial_and_cli_is_nonzero(self):
        with tempfile.TemporaryDirectory() as workspace:
            (Path(workspace) / "valid.py").write_text("def useful():\n    return 1\n")
            (Path(workspace) / "broken.py").write_text("def broken(:\n")
            result = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
            self.assertEqual(result.status, "partial")
            self.assertIn("syntax_error", {d.code for d in result.diagnostics})
            run = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "deepthought",
                    "analyze",
                    workspace,
                    "--repository-id",
                    "fixture",
                    "--language",
                    "python",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(run.returncode, 1, run.stderr)
            self.assertEqual(json.loads(run.stdout)["status"], "partial")

    def test_symlink_escape_is_not_read(self):
        with tempfile.TemporaryDirectory() as directory:
            outer = Path(directory)
            workspace = outer / "workspace"
            workspace.mkdir()
            (outer / "secret.py").write_text("class Confidential: pass\n")
            (workspace / "escape.py").symlink_to(outer / "secret.py")
            (workspace / "escape_dir").symlink_to(outer, target_is_directory=True)
            result = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
            self.assertFalse(result.definitions)
            self.assertNotEqual(result.status, "succeeded")

    def test_link_inside_the_repository_is_read_as_its_target(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "src").mkdir()
            (workspace / "src" / "real.py").write_text("class Shared: pass\n")
            (workspace / "ui").mkdir()
            (workspace / "ui" / "alias.py").symlink_to(Path("../src/real.py"))
            result = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
            self.assertEqual(result.status, "succeeded", result.diagnostics)
            self.assertEqual(
                sorted((d.file, d.symbol) for d in result.definitions),
                [("src/real.py", "Shared"), ("ui/alias.py", "Shared")],
            )

    def test_link_out_of_the_repository_is_noted_and_settled(self):
        from deepthought.analysis.engine.grammar_gaps import settled
        from deepthought.common.repo_files import LINK_OUTSIDE

        with tempfile.TemporaryDirectory() as directory:
            outer = Path(directory)
            workspace = outer / "workspace"
            workspace.mkdir()
            (outer / "secret.py").write_text("class Confidential: pass\n")
            (workspace / "own.py").write_text("class Own: pass\n")
            (workspace / "escape.py").symlink_to(outer / "secret.py")
            (workspace / "dangling.py").symlink_to(workspace / "missing.py")
            result = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
            self.assertEqual(
                sorted((d.code, d.file) for d in result.diagnostics),
                [(LINK_OUTSIDE, "dangling.py"), (LINK_OUTSIDE, "escape.py")],
            )
            self.assertEqual([d.symbol for d in result.definitions], ["Own"])
            settled_result, warnings = settled(result, workspace)
            # Not the repository's source: a warning, never a partial run.
            self.assertEqual(settled_result.status, "succeeded")
            self.assertEqual(
                sorted(w.file for w in warnings), ["dangling.py", "escape.py"]
            )

    def test_oversized_source_is_not_analyzed(self):
        with tempfile.TemporaryDirectory() as workspace:
            (Path(workspace) / "large.py").write_text("class TooLarge: pass\n")
            result = analyze_repository(
                workspace,
                repository_id="fixture",
                languages=("python",),
                max_file_bytes=8,
            )
            self.assertEqual(result.status, "failed")
            self.assertFalse(result.definitions)
            self.assertIn("file_limit", {d.code for d in result.diagnostics})

    def test_precancelled_run_reports_cancelled_without_facts(self):
        cancel = Event()
        cancel.set()
        result = analyze_repository(
            FIXTURES / "python",
            repository_id="fixture",
            languages=("python",),
            cancel_event=cancel,
        )
        self.assertEqual(result.status, "cancelled")
        self.assertFalse(result.definitions)

    def test_file_budget_returns_incomplete_instead_of_silent_success(self):
        result = analyze_repository(
            FIXTURES / "python",
            repository_id="fixture",
            languages=("python",),
            max_files=1,
        )
        self.assertNotEqual(result.status, "succeeded")
        self.assertIn("file_count_limit", {d.code for d in result.diagnostics})

    def test_explicit_exclusion_is_not_read(self):
        with tempfile.TemporaryDirectory() as workspace:
            (Path(workspace) / "keep.py").write_text("class Keep: pass\n")
            (Path(workspace) / "secret.py").write_text("class Secret: pass\n")
            result = analyze_repository(
                workspace,
                repository_id="fixture",
                languages=("python",),
                exclude=("secret.py",),
            )
            self.assertEqual([d.symbol for d in result.definitions], ["Keep"])
            self.assertEqual(result.status, "succeeded")

    def test_untrusted_artifacts_reject_invalid_status_and_paths(self):
        result = analyze_repository(
            FIXTURES / "python", repository_id="fixture", languages=("python",)
        )
        for field in ("status", "path"):
            data = result.to_dict()
            if field == "status":
                data["status"] = "invented-success"
            else:
                data["definitions"][0]["file"] = "../outside.py"
            with self.subTest(field=field), self.assertRaises(ValueError):
                AnalysisResult.from_json(json.dumps(data))

    def test_dirty_content_changes_snapshot_but_preserves_symbol_identity(self):
        with tempfile.TemporaryDirectory() as workspace:
            source = Path(workspace) / "sample.py"
            source.write_text("def sample():\n    return 1\n")
            first = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
            source.write_text("def sample():\n    return 2\n")
            second = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
        self.assertNotEqual(first.snapshot_id, second.snapshot_id)
        self.assertEqual(first.definitions[0].id, second.definitions[0].id)

    def test_nested_methods_have_distinct_scopes(self):
        with tempfile.TemporaryDirectory() as workspace:
            source = Path(workspace) / "sample.py"
            source.write_text(
                "class One:\n    def action(self): pass\n\nclass Two:\n    def action(self): pass\n"
            )
            result = analyze_repository(
                workspace, repository_id="fixture", languages=("python",)
            )
        self.assertEqual(
            {(d.symbol, d.kind) for d in result.definitions},
            {
                ("One", "Class"),
                ("Two", "Class"),
                ("One.action", "Method"),
                ("Two.action", "Method"),
            },
        )

    def test_unreadable_directory_does_not_become_empty_success(self):
        if os.geteuid() == 0:
            self.skipTest("Permission behavior requires an unprivileged user")
        with tempfile.TemporaryDirectory() as workspace:
            hidden = Path(workspace) / "hidden"
            hidden.mkdir()
            (hidden / "secret.py").write_text("class Hidden: pass\n")
            hidden.chmod(0)
            try:
                result = analyze_repository(
                    workspace, repository_id="fixture", languages=("python",)
                )
            finally:
                hidden.chmod(0o700)
        self.assertEqual(result.status, "failed")
        self.assertIn("directory_unreadable", {d.code for d in result.diagnostics})


if __name__ == "__main__":
    unittest.main()
