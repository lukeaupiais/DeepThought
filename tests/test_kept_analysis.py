import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deepthought.analysis.engine import orchestrator as engine
from deepthought.analysis.engine.orchestrator import analyze_repository

FILES = {
    "app/main.py": "def handler(request):\n    return request.body\n",
    "web/client.ts": "export class Client {\n  get(path: string) { return path; }\n}\n",
    "svc/go.mod": "module example.com/svc\n\ngo 1.22\n",
    "svc/server.go": "package svc\n\nfunc New(name string) string { return name }\n",
    **{f"many/m{n}.py": f"def f{n}(x):\n    return x + {n}\n" for n in range(30)},
}
LANGUAGES = ("go", "python", "typescript")


class KeptAnalysisTests(unittest.TestCase):
    """An analysis is kept on disk, and a later run of the same engine code
    parses only the files whose bytes changed, with the same result."""

    def setUp(self):
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        environ = patch.dict(
            os.environ,
            {
                "DEEPTHOUGHT_CACHE": self.cache.name,
                "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "1",
            },
        )
        environ.start()
        self.addCleanup(environ.stop)
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        for name, text in FILES.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def analyze(self, root=None):
        # As a new process would: nothing of an earlier run in memory.
        engine._LAST_ANALYSIS.clear()
        engine._LAST_SOURCES.clear()
        stats, sources = {}, {}
        result = analyze_repository(
            root or self.root,
            repository_id="repo",
            languages=LANGUAGES,
            reuse=stats,
            sources=sources,
        )
        return result, sources, stats

    def test_a_later_run_parses_only_changed_files(self):
        self.analyze()
        (self.root / "svc/server.go").write_text(
            "package svc\n\nfunc New(name string) string { return name + name }\n"
        )
        result, sources, stats = self.analyze()
        self.assertEqual(stats["parsed"], 1)
        self.assertEqual(stats["reused"], len(FILES) - 2)
        with patch.dict(os.environ, {"DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "0"}):
            full, full_sources, full_stats = self.analyze()
        self.assertEqual(full_stats["reused"], 0)
        self.assertEqual(result.to_dict(), full.to_dict())
        self.assertEqual(sources, full_sources)

    def test_a_copy_of_the_tree_reuses_it(self):
        self.analyze()
        with tempfile.TemporaryDirectory() as other:
            for name, text in FILES.items():
                (Path(other) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(other) / name).write_text(text)
            _result, _sources, stats = self.analyze(Path(other))
        self.assertEqual(stats["parsed"], 0)

    def test_other_engine_code_parses_again(self):
        self.analyze()
        with patch.object(engine, "_SOURCE_DIGEST", ["other code"]):
            _result, _sources, stats = self.analyze()
        self.assertEqual(stats["reused"], 0)

    def test_switched_off_nothing_is_kept(self):
        with patch.dict(os.environ, {"DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "0"}):
            self.analyze()
        self.assertFalse((Path(self.cache.name) / "tool-outputs").exists())

    def test_kept_within_the_kept_output_budget(self):
        with patch.dict(os.environ, {"DEEPTHOUGHT_KEPT_OUTPUT_BYTES": "1"}):
            self.analyze()
        self.assertEqual(
            list((Path(self.cache.name) / "tool-outputs").glob("*/*/output.pickle")),
            [],
        )
        _result, _sources, stats = self.analyze()
        self.assertEqual(stats["reused"], 0)


if __name__ == "__main__":
    unittest.main()
