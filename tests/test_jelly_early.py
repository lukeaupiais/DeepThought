import unittest
from unittest.mock import patch

from deepthought.analysis.adapters.languages.typescript import callgraph as js_callgraph
from deepthought.analysis.tools.tree_sitter import tool as tree_sitter


class EarlyPointsToTests(unittest.TestCase):
    def test_the_early_run_stands_in_only_for_the_same_scripts(self):
        runs = []

        def run(root, files, binary):
            runs.append(tuple(files))
            return ["edge"]

        with (
            patch.object(js_callgraph, "analyzed_scripts", return_value=["a.ts"]),
            patch.object(js_callgraph, "locate_jelly", return_value="jelly"),
            patch.object(js_callgraph, "points_to_calls", run),
            patch.object(
                js_callgraph,
                "bind_points_to_calls",
                lambda r, calls, root, linked: calls,
            ),
            patch.object(
                js_callgraph,
                "literal_points_to_calls",
                lambda r, calls, root, linked: {},
            ),
        ):
            early = tree_sitter._EarlyPointsTo(None, "/r")
            self.assertEqual(early.outcome(["a.ts"]), ("calls", ["edge"]))
            self.assertIsNone(early.outcome(["b.ts"]))
            self.assertEqual(
                tree_sitter._points_to_calls(None, "/r", set(), early=early),
                {"targets": ["edge"], "literals": {}, "error": None},
            )
        self.assertEqual(runs, [("a.ts",)])

    def test_a_jelly_failure_is_reported_as_the_late_run_reports_it(self):
        def fail(root, files, binary):
            raise RuntimeError("heap")

        with (
            patch.object(js_callgraph, "analyzed_scripts", return_value=["a.ts"]),
            patch.object(js_callgraph, "locate_jelly", return_value="jelly"),
            patch.object(js_callgraph, "points_to_calls", fail),
        ):
            early = tree_sitter._EarlyPointsTo(None, "/r")
            self.assertEqual(
                tree_sitter._points_to_calls(None, "/r", set(), early=early),
                {"targets": {}, "literals": {}, "error": "heap"},
            )
            self.assertEqual(
                tree_sitter._points_to_calls(None, "/r", set()),
                {"targets": {}, "literals": {}, "error": "heap"},
            )

    def test_a_missing_tool_is_met_by_the_late_run(self):
        def missing(environ=None):
            raise RuntimeError("Jelly is required")

        with (
            patch.object(js_callgraph, "analyzed_scripts", return_value=["a.ts"]),
            patch.object(js_callgraph, "locate_jelly", missing),
        ):
            early = tree_sitter._EarlyPointsTo(None, "/r")
            self.assertIsNone(early.outcome(["a.ts"]))
            with self.assertRaises(RuntimeError):
                tree_sitter._points_to_calls(None, "/r", set(), early=early)


if __name__ == "__main__":
    unittest.main()
