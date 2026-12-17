"""A kept source analysis is named by the code that read it."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from deepthought.analysis.engine import code_trace, orchestrator
from deepthought.analysis.engine.orchestrator import (
    KEEP_ANALYSES_VARIABLE,
    analyze_repository,
)


@unittest.skipUnless(
    hasattr(sys, "monitoring"), "code fingerprints need sys.monitoring"
)
class KeptAnalysisTests(unittest.TestCase):
    def setUp(self):
        code_trace._HISTORY["functions"].clear()
        code_trace._HISTORY["programs"].clear()
        code_trace._HISTORY["complete"] = True
        code_trace.record_process()
        orchestrator._KEPT_MADE_BY.clear()
        self.cache = tempfile.TemporaryDirectory()
        self.tree = tempfile.TemporaryDirectory()
        self.root = Path(self.tree.name)
        (self.root / "a.py").write_text("def a():\n    return 1\n")
        (self.root / "b.py").write_text("def b():\n    return 2\n")
        patched = mock.patch.dict(
            os.environ,
            {"DEEPTHOUGHT_CACHE": self.cache.name, KEEP_ANALYSES_VARIABLE: "1"},
        )
        patched.start()
        self.addCleanup(patched.stop)
        self.addCleanup(self.cache.cleanup)
        self.addCleanup(self.tree.cleanup)
        self.addCleanup(orchestrator._LAST_ANALYSIS.clear)

    def analyse(self):
        """(counts of reused and parsed files) of a run in a fresh process
        state: nothing of an earlier run in memory."""
        orchestrator._LAST_ANALYSIS.clear()
        orchestrator._LAST_SOURCES.clear()
        orchestrator._KEPT_MADE_BY.clear()
        counts = {}
        with code_trace.trace():
            analyze_repository(self.root, repository_id="r", reuse=counts)
        return counts["reused"], counts["parsed"]

    def test_code_that_did_not_read_the_files_keeps_the_analysis(self):
        self.assertEqual(self.analyse(), (0, 2))
        real = code_trace.function_digest

        def changed(module, name):
            # A function that runs only after reading (a linking rule).
            if name == "unrelated_rule":
                return "0" * 64
            return real(module, name)

        with mock.patch.object(code_trace, "function_digest", changed):
            self.assertEqual(self.analyse(), (2, 0))

    def test_code_that_read_the_files_reads_them_again(self):
        self.assertEqual(self.analyse(), (0, 2))
        real = code_trace.function_digest

        def changed(module, name):
            if name == "analyze_repository":
                return "0" * 64
            return real(module, name)

        with mock.patch.object(code_trace, "function_digest", changed):
            self.assertEqual(self.analyse(), (0, 2))

    def test_a_rekept_analysis_still_names_the_code_of_the_facts_it_reused(self):
        self.assertEqual(self.analyse(), (0, 2))
        first = {}
        real = orchestrator._code_so_far

        def recorded(kept_as):
            made_by = real(kept_as)
            first.setdefault("code", made_by)
            return made_by

        (self.root / "b.py").write_text("def b():\n    return 3\n")
        with mock.patch.object(orchestrator, "_code_so_far", recorded):
            self.assertEqual(self.analyse(), (1, 1))
        self.assertIn("code", first["code"])
        # Code the first run ran is still named after the second run kept
        # the analysis again, even where the second run did not run it.
        earlier = {("analysis/engine/orchestrator.py", "analyze_repository")}
        names = {
            tuple(key.split("\0", 1)) for key in first["code"]["code"]["functions"]
        }
        self.assertTrue(earlier <= names)

    def test_without_a_complete_record_the_whole_engine_names_it(self):
        orchestrator._LAST_ANALYSIS.clear()
        counts = {}
        analyze_repository(self.root, repository_id="r", reuse=counts)
        kept_as = next(iter(orchestrator._KEPT_MADE_BY), None)
        self.assertIsNone(kept_as)
        made_by = orchestrator._code_so_far(("r",))
        self.assertEqual(made_by, {"source": orchestrator.source_digest()})


if __name__ == "__main__":
    unittest.main()
