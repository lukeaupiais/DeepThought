"""Reusing a tool's kept output when nothing that decides it changed."""

from hashlib import sha256
import os
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deepthought.analysis.engine import code_trace
from deepthought.core.tools.base import AnalysisTool, ToolCapability, ToolMetadata
from deepthought.core.tools.contracts import StandardizedOutput, ToolExecutionMetadata
from deepthought.core.tools.registry import ToolRegistry
from deepthought.evaluation import prepare

CALLS = []


# Code fingerprints come from sys.monitoring (Python 3.12+). Without it a
# fingerprint is never complete, so outputs are never reused.
NEEDS_MONITORING = unittest.skipUnless(
    hasattr(sys, "monitoring"), "code fingerprints need sys.monitoring"
)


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


def forget_earlier_code():
    """Start this test's process history afresh: programs an earlier test
    ran and then deleted would make every output look changed."""
    code_trace._HISTORY["functions"].clear()
    code_trace._HISTORY["programs"].clear()
    code_trace._HISTORY["complete"] = True


class KeptToolOutputTests(unittest.TestCase):
    def setUp(self):
        forget_earlier_code()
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

    @NEEDS_MONITORING
    def test_a_second_run_of_the_same_code_on_the_same_source_reuses_the_output(self):
        first = self.prepared()
        second = self.prepared()
        self.assertEqual(len(CALLS), 1)
        self.assertEqual(first["contexts"], second["contexts"])
        self.assertEqual(first["provenance"], second["provenance"])

    @NEEDS_MONITORING
    def test_the_output_is_kept_by_a_child_or_here_when_memory_is_short(self):
        from deepthought import evaluation
        from deepthought.common import tool_processes

        for room in (1, 0):
            with self.subTest(room=room):
                CALLS.clear()
                self.cache = tempfile.mkdtemp()
                with patch.object(
                    tool_processes, "affordable_children", lambda wanted: room
                ):
                    self.prepared()
                    self.assertEqual(bool(evaluation._WRITERS), bool(room))
                    second = self.prepared()
                self.assertEqual(evaluation._WRITERS, [])
                self.assertEqual(len(CALLS), 1)
                self.assertTrue(second["contexts"])

    @NEEDS_MONITORING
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

    @NEEDS_MONITORING
    def test_outputs_are_reused_unless_turned_off(self):
        self.prepared(reuse="0")
        self.prepared(reuse="0")
        self.assertEqual(len(CALLS), 2)
        with patch.dict(os.environ, {"DEEPTHOUGHT_CACHE": self.cache}):
            os.environ.pop("DEEPTHOUGHT_REUSE_TOOL_OUTPUTS", None)
            code_trace.record_process()
            prepare(self.scenario(), self.workspace, registry=self.registry)
            prepare(self.scenario(), self.workspace, registry=self.registry)
        self.assertEqual(len(CALLS), 3)

    def test_least_recently_used_outputs_go_past_the_byte_budget(self):
        from deepthought.evaluation import _prune_kept

        root = Path(self.cache) / "tool-outputs"
        for age, name in enumerate(["aa/old", "bb/mid", "cc/new"]):
            directory = root / name
            directory.mkdir(parents=True)
            (directory / "output.pickle").write_bytes(b"x" * 100)
            os.utime(directory / "output.pickle", (1000 + age, 1000 + age))
        with patch.dict(os.environ, {"DEEPTHOUGHT_KEPT_OUTPUT_BYTES": "250"}):
            _prune_kept(root)
        self.assertEqual(
            sorted(p.parent.name + "/" + p.name for p in root.glob("*/*")),
            ["bb/mid", "cc/new"],
        )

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


class IndexedTool(CountedTool):
    async def analyze(self, repo_url, scip_indexes=(), **options):
        return await super().analyze(repo_url, **options)


class OtherCountedTool(IndexedTool):
    def _get_metadata(self):
        metadata = super()._get_metadata()
        metadata.name = "other-counted"
        return metadata


@NEEDS_MONITORING
class KeptIndexesTests(KeptToolOutputTests.__base__):
    """The SCIP stage a tool runs first is kept like a tool's output, and
    shared by every tool of the scenario."""

    scenario = KeptToolOutputTests.scenario

    def prepared(self, tool):
        from deepthought import evaluation

        indexed = []

        def index_scip(scenario, workspace, directory, repository):
            receipts = {"runs": [], "uncovered": []}
            indexed.append(receipts)
            evaluation._INDEXED_COMPLETE[id(receipts)] = (receipts, True)
            return receipts, ["ingested"]

        scenario = {**self.scenario(), "tool": tool}
        code_trace.record_process()
        with (
            patch.dict(
                os.environ,
                {
                    "DEEPTHOUGHT_CACHE": self.cache,
                    "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "1",
                },
            ),
            patch.object(evaluation, "SCIP_TOOLS", {"counted", "other-counted"}),
            patch.object(evaluation, "_index_scip", index_scip),
            patch.object(evaluation, "_read_early", lambda *a: None),
        ):
            prepare(scenario, self.workspace, registry=self.registry)
        return len(indexed)

    def setUp(self):
        KeptToolOutputTests.setUp(self)
        self.registry = ToolRegistry()
        self.registry.register(IndexedTool)
        self.registry.register(OtherCountedTool)

    def test_a_tool_that_runs_again_reuses_the_kept_indexes(self):
        self.assertEqual(self.prepared("counted"), 1)
        # Another tool's output is not kept, the indexes are.
        self.assertEqual(self.prepared("other-counted"), 0)
        self.assertEqual(len(CALLS), 2)

    def test_changed_indexing_code_indexes_again(self):
        self.prepared("counted")
        with patch.object(code_trace, "unchanged", lambda kept: False):
            self.assertEqual(self.prepared("other-counted"), 1)


class EngineFolderTests(KeptToolOutputTests.__base__):
    setUp = KeptToolOutputTests.setUp

    def test_the_engine_folder_and_running_programs_do_not_decide_reuse(self):
        from deepthought.evaluation import _kept_key

        engine = Path(code_trace.PACKAGE).parent
        with tempfile.TemporaryDirectory() as other:
            link = Path(other) / "checkout"
            link.symlink_to(engine)
            keys = []
            for path, heavy in ((str(engine), "/tmp/a"), (str(link), "/tmp/b")):
                with patch.dict(
                    os.environ,
                    {
                        "PYTHONPATH": path,
                        "DEEPTHOUGHT_HEAVY_PROGRAMS": heavy,
                        "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "1",
                    },
                ):
                    keys.append(_kept_key(*self.inputs()))
            with patch.dict(
                os.environ,
                {"PYTHONPATH": other, "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "1"},
            ):
                keys.append(_kept_key(*self.inputs()))
        self.assertIsNotNone(keys[0])
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[0], keys[2])

    def inputs(self):
        from types import SimpleNamespace

        tool = SimpleNamespace(metadata=SimpleNamespace(name="t", version="1"))
        return {"id": "s"}, {"revision": "r", "workspace": str(self.workspace)}, tool


class VerifiedSourceTests(KeptToolOutputTests.__base__):
    setUp = KeptToolOutputTests.setUp
    scenario = KeptToolOutputTests.scenario

    def test_a_verified_source_stands_in_for_the_checks(self):
        from deepthought import evaluation

        with patch.dict(os.environ, {"DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "0"}):
            first = prepare(self.scenario(), self.workspace, registry=self.registry)
            with patch.object(evaluation, "_verify_source", side_effect=AssertionError):
                second = prepare(
                    self.scenario(),
                    self.workspace,
                    registry=self.registry,
                    verified=first["provenance"]["source"],
                )
        self.assertEqual(first["provenance"]["source"], second["provenance"]["source"])
        other = {**first["provenance"]["source"], "workspace": "/elsewhere"}
        with self.assertRaises(ValueError):
            prepare(
                self.scenario(), self.workspace, registry=self.registry, verified=other
            )


@NEEDS_MONITORING
class FingerprintTests(unittest.TestCase):
    def setUp(self):
        forget_earlier_code()

    def test_a_fingerprint_names_the_functions_that_ran_as_they_are_now(self):
        code_trace.record_process()
        with code_trace.trace() as recorded:
            code_trace.function_digest(
                "analysis/engine/code_trace.py", "function_digest"
            )
        self.assertTrue(recorded.complete)
        self.assertIn(
            ("analysis/engine/code_trace.py", "function_digest"), recorded.functions
        )
        kept = code_trace.fingerprint(recorded)
        self.assertTrue(code_trace.unchanged(kept))
        key = "analysis/engine/code_trace.py\0function_digest"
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
        self.assertIn(
            ("analysis/engine/code_trace.py", "package_digest"), later.functions
        )

    def test_so_far_names_what_ran_before_now_inside_a_trace(self):
        code_trace.record_process()
        self.assertFalse(code_trace.so_far().complete)
        with code_trace.trace():
            code_trace.package_digest()
            now = code_trace.so_far()
        self.assertTrue(now.complete)
        self.assertIn(
            ("analysis/engine/code_trace.py", "package_digest"), now.functions
        )

    def test_a_killed_child_process_has_recorded_what_it_ran(self):
        import signal
        import sys

        code_trace.record_process()
        program = (
            "import os, time\n"
            "import deepthought.analysis.engine.code_trace as t\n"
            "t.package_digest()\n"
            "print('ready', flush=True)\n"
            "time.sleep(60)\n"
        )
        with code_trace.trace() as recorded:
            child = subprocess.Popen(
                [sys.executable, "-c", program],
                stdout=subprocess.PIPE,
                text=True,
                env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            )
            self.assertEqual(child.stdout.readline().strip(), "ready")
            child.send_signal(signal.SIGKILL)
            child.wait()
            child.stdout.close()
        self.assertTrue(recorded.complete)
        self.assertIn(
            ("analysis/engine/code_trace.py", "_without_bodies"), recorded.functions
        )
        # A later step may use what the child computed: it names that code.
        with code_trace.trace() as later:
            pass
        self.assertIn(
            ("analysis/engine/code_trace.py", "_without_bodies"), later.functions
        )

    def test_module_level_code_is_named_without_function_bodies(self):
        import ast

        first = ast.parse("X = 1\ndef f():\n    return 1\nclass C:\n    y = 2\n")
        second = ast.parse("X = 1\ndef f():\n    return 2\nclass C:\n    y = 2\n")
        third = ast.parse("X = 2\ndef f():\n    return 1\nclass C:\n    y = 2\n")

        def level(tree):
            return ast.dump(ast.Module(code_trace._without_bodies(tree.body), []))

        self.assertEqual(level(first), level(second))
        self.assertNotEqual(level(first), level(third))


class ForkedSinkTests(unittest.TestCase):
    def test_a_child_forked_before_exec_writes_nothing(self):
        # Package code a forked child runs before exec (preexec_fn) must not
        # write to the trace stream: another thread may have held its lock
        # at the fork, and nothing in the child would release it.
        parent = os.getpid()
        written = []

        class Stream:
            def write(self, text):
                if os.getpid() != parent:
                    raise RuntimeError("trace written from a forked child")
                written.append(text)

            def flush(self):
                pass

        saved = dict(code_trace._ACTIVE)
        code_trace._ACTIVE.update(sink=Stream(), sink_pid=parent, programs=set())
        try:
            subprocess.run(
                ["true"],
                check=True,
                preexec_fn=lambda: code_trace._sink(["program", "x"]),
            )
            code_trace._sink(["program", "y"])
        finally:
            code_trace._ACTIVE.clear()
            code_trace._ACTIVE.update(saved)
        self.assertIn('["program", "y"]\n', written)
        self.assertNotIn('["program", "x"]\n', written)


if __name__ == "__main__":
    unittest.main()
