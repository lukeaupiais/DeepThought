"""Reusing a tool's kept output when nothing that decides it changed."""

from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deepthought import code_trace
from deepthought.analysis_tools import AnalysisTool, ToolCapability, ToolMetadata
from deepthought.analysis_tools.contracts import (
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.analysis_tools.registry import ToolRegistry
from deepthought.evaluation import prepare

CALLS = []


class CountedTool(AnalysisTool):
    def _get_metadata(self):
        return ToolMetadata(
            name="counted",
            version="1",
            capabilities={ToolCapability.SEMANTIC_ANALYSIS},
            supported_languages={"python"},
            requires_binary=False,
            binary_name=None,
            performance_class="fast",
        )

    async def check_availability(self):
        return True

    async def analyze(
        self, repo_url, languages=None, file_patterns=None, skip_patterns=None
    ):
        CALLS.append(sorted(file_patterns))
        return StandardizedOutput(
            nodes=[],
            relationships=[],
            metadata=ToolExecutionMetadata(
                tool_name="counted",
                tool_version="1",
                execution_time_seconds=0,
                custom_metrics={
                    "analysis_status": "succeeded",
                    "files": sorted(file_patterns),
                },
            ),
        )

    async def get_symbol_definitions(self):
        return {}


def git(directory, *args):
    return subprocess.run(
        ["git", "-C", str(directory), *args],
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        },
    ).stdout.strip()


class KeptToolOutputTests(unittest.TestCase):
    def setUp(self):
        CALLS.clear()
        self.workspace = Path(tempfile.mkdtemp())
        self.cache = tempfile.mkdtemp()
        (self.workspace / "a.py").write_text("def f():\n    return 1\n")
        git(self.workspace, "init", "-q")
        git(self.workspace, "add", "a.py")
        git(self.workspace, "commit", "-q", "-m", "a")
        self.registry = ToolRegistry()
        self.registry.register(CountedTool)

    def scenario(self):
        return {
            "schema_version": 1,
            "id": "kept-tool-output",
            "tool": "counted",
            "grader": "declarations-v1",
            "task": "List the declarations.",
            "languages": ["python"],
            "source": {
                "kind": "public_repository",
                "repository": "https://github.com/example/example",
                "revision": git(self.workspace, "rev-parse", "HEAD"),
                "files": {
                    "a.py": sha256((self.workspace / "a.py").read_bytes()).hexdigest()
                },
            },
            "expected": [
                {"file": "a.py", "symbol": "f", "kind": "function", "line": 1}
            ],
        }

    def prepared(self, reuse="1"):
        code_trace.record_process()
        with patch.dict(
            os.environ,
            {"DEEPTHOUGHT_CACHE": self.cache, "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": reuse},
        ):
            return prepare(self.scenario(), self.workspace, registry=self.registry)

    def test_a_second_run_of_the_same_code_on_the_same_source_reuses_the_output(self):
        first = self.prepared()
        second = self.prepared()
        self.assertEqual(len(CALLS), 1)
        self.assertEqual(first["contexts"], second["contexts"])
        self.assertEqual(first["provenance"], second["provenance"])

    def test_session_variables_and_path_do_not_decide_reuse(self):
        self.prepared()
        with patch.dict(
            os.environ,
            {
                "TRACEPARENT": "00-another-trace",
                "PATH": "/nowhere:" + os.environ.get("PATH", ""),
            },
        ):
            self.prepared()
        self.assertEqual(len(CALLS), 1)

    def test_a_toolchain_setting_runs_the_tool_again(self):
        self.prepared()
        with patch.dict(os.environ, {"GOFLAGS": "-mod=mod"}):
            self.prepared()
        self.assertEqual(len(CALLS), 2)

    def test_outputs_are_reused_only_when_asked(self):
        self.prepared(reuse="0")
        self.prepared(reuse="0")
        self.assertEqual(len(CALLS), 2)

    def test_an_untracked_file_in_the_workspace_runs_the_tool_again(self):
        self.prepared()
        (self.workspace / "generated.py").write_text("x = 1\n")
        self.prepared()
        self.assertEqual(len(CALLS), 2)

    def test_changed_engine_code_runs_the_tool_again(self):
        self.prepared()
        with patch.object(code_trace, "unchanged", lambda kept: False):
            self.prepared()
        self.assertEqual(len(CALLS), 2)


class FingerprintTests(unittest.TestCase):
    def test_a_fingerprint_names_the_functions_that_ran_as_they_are_now(self):
        code_trace.record_process()
        with code_trace.trace() as recorded:
            code_trace.function_digest("code_trace.py", "function_digest")
        self.assertTrue(recorded.complete)
        self.assertIn(("code_trace.py", "function_digest"), recorded.functions)
        kept = code_trace.fingerprint(recorded)
        self.assertTrue(code_trace.unchanged(kept))
        key = "code_trace.py\0function_digest"
        self.assertTrue(kept["functions"][key])
        changed = {**kept, "functions": {**kept["functions"], key: "0" * 64}}
        self.assertFalse(code_trace.unchanged(changed))
        self.assertFalse(code_trace.unchanged({**kept, "package": "other"}))

    def test_code_an_earlier_step_ran_counts_for_a_later_one(self):
        # A later step can reuse what an earlier one computed in memory
        # without running the code again.
        code_trace.record_process()
        with code_trace.trace():
            code_trace.package_digest()
        with code_trace.trace() as later:
            pass
        self.assertTrue(later.complete)
        self.assertIn(("code_trace.py", "package_digest"), later.functions)

    def test_module_level_code_is_named_without_function_bodies(self):
        import ast

        first = ast.parse("X = 1\ndef f():\n    return 1\nclass C:\n    y = 2\n")
        second = ast.parse("X = 1\ndef f():\n    return 2\nclass C:\n    y = 2\n")
        third = ast.parse("X = 2\ndef f():\n    return 1\nclass C:\n    y = 2\n")

        def level(tree):
            return ast.dump(ast.Module(code_trace._without_bodies(tree.body), []))

        self.assertEqual(level(first), level(second))
        self.assertNotEqual(level(first), level(third))


if __name__ == "__main__":
    unittest.main()
