"""Declaration sources of unchanged files are kept between runs."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from deepthought.analysis.engine.orchestrator import (
    KEEP_ANALYSES_VARIABLE,
    analyze_repository,
)
from deepthought.analysis.engine.reuse import file_facts
from deepthought.analysis.adapters.languages.python.runtime import read_ast_facts
from deepthought.analysis.tools.tree_sitter import tool


class KeptSourcesTests(unittest.TestCase):
    def test_unchanged_files_are_not_read_again(self):
        with tempfile.TemporaryDirectory() as cache, tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.py").write_text("def a():\n    return 1\n")
            (root / "b.go").write_text("package b\n\nfunc B() int { return 2 }\n")
            env = {"DEEPTHOUGHT_CACHE": cache, KEEP_ANALYSES_VARIABLE: "1"}
            with mock.patch.dict(os.environ, env):
                file_facts._FACTS.clear()
                result = analyze_repository(root, repository_id="r")
                first, changed = tool._declaration_sources(root, result)
                self.assertEqual(changed, [])
                file_facts.keep_file_facts()
                (root / "a.py").write_text("def a():\n    return 3\n")
                result = analyze_repository(root, repository_id="r")
                read = []
                real = tool.map_in_workers

                def counted(function, jobs):
                    read.extend(job[1] for job in jobs)
                    return real(function, jobs)

                with mock.patch.object(tool, "map_in_workers", counted):
                    again, _ = tool._declaration_sources(root, result)
                file_facts._FACTS.clear()
            self.assertEqual(read, ["a.py"])
            fresh, _ = tool._declaration_sources(root, result)
            self.assertEqual(again, fresh)
            self.assertNotEqual(again, first)

    def test_python_syntax_facts_are_kept_per_file(self):
        sources = {
            "app.py": "def f(a, b):\n    return a(b)\n",
            "tests/conftest.py": "import pytest\n\n@pytest.fixture\ndef db():\n    return 1\n",
            "tests/test_a.py": "def test_a(db):\n    assert db\n",
            "bad.py": "def (:\n",
        }
        with tempfile.TemporaryDirectory() as cache, tempfile.TemporaryDirectory() as d:
            env = {"DEEPTHOUGHT_CACHE": cache, KEEP_ANALYSES_VARIABLE: "1"}
            with mock.patch.dict(os.environ, env):
                file_facts._FACTS.clear()
                full, _ = read_ast_facts(d, sources)
                self.assertEqual(tool._kept_ast_facts(d, sources)[0], full)
                file_facts.keep_file_facts()
                for path, added in (
                    ("app.py", "\ndef g(c):\n    return c.x\n"),
                    ("tests/test_a.py", "\ndef test_b(db, tmp_path):\n    pass\n"),
                ):
                    sources = {**sources, path: sources[path] + added}
                    read = []
                    real = tool.read_ast_facts

                    def counted(root, given, **options):
                        read.append(sorted(given))
                        return real(root, given, **options)

                    with mock.patch.object(tool, "read_ast_facts", counted):
                        kept, _ = tool._kept_ast_facts(d, sources)
                    self.assertEqual(kept, read_ast_facts(d, sources)[0])
                    file_facts.keep_file_facts()
                    if path == "app.py":
                        self.assertEqual(read, [["app.py"]])
                    else:
                        # Fixtures read every test module again.
                        self.assertEqual(
                            read, [["tests/conftest.py", "tests/test_a.py"]]
                        )
                file_facts._FACTS.clear()


if __name__ == "__main__":
    unittest.main()
