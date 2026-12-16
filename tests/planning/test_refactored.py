import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from deepthought.analysis.tools.refactor.run import run_on_copy
from deepthought.planning import apply, loop

try:
    import rope
except ImportError:  # pragma: no cover
    rope = None


class ParameterRequestsTest(unittest.TestCase):
    def test_removed_and_defaulted_parameters_become_requests(self):
        found, left = apply.parameter_requests(
            "a.py", 3, "f", "def f(a, b, c)", "def f(a, c, d: int = 1)"
        )
        self.assertEqual(left, [])
        self.assertEqual(
            found,
            [
                {
                    "op": "remove_parameter",
                    "file": "a.py",
                    "line": 3,
                    "name": "f",
                    "parameter": {"name": "b"},
                },
                {
                    "op": "add_parameter",
                    "file": "a.py",
                    "line": 3,
                    "name": "f",
                    "parameter": {
                        "name": "d",
                        "type": "int",
                        "default": "1",
                        "index": 2,
                    },
                },
            ],
        )

    def test_a_parameter_without_default_is_left_to_the_agent(self):
        found, left = apply.parameter_requests(
            "a.go",
            1,
            "F",
            "func F(a int) error",
            "func F(ctx context.Context, a int) error",
        )
        self.assertEqual(found, [])
        self.assertEqual(len(left), 1)

    def test_typescript_optional_parameter_counts_as_defaulted(self):
        found, _ = apply.parameter_requests(
            "a.ts", 1, "f", "function f(a: string)", "function f(a: string, b?: number)"
        )
        self.assertEqual(found[0]["parameter"]["default"], "undefined")
        self.assertEqual(found[0]["parameter"]["type"], "number")


class RunOnCopyTest(unittest.TestCase):
    @unittest.skipIf(rope is None, "rope is not installed")
    def test_the_workspace_stays_as_it_is(self):
        root = Path(tempfile.mkdtemp())
        (root / "pkg").mkdir()
        (root / "pkg/__init__.py").write_text("")
        (root / "pkg/a.py").write_text("def old():\n    return 1\n\n\nold()\n")
        (root / "node_modules").mkdir()
        from deepthought.analysis.tools.refactor.model import EditRequest

        result = run_on_copy(
            root, [EditRequest("rename", "pkg/a.py", 1, "old", new_name="new")]
        )
        self.assertIn("+def new():", result.patch)
        self.assertIn("+new()", result.patch)
        self.assertEqual(
            (root / "pkg/a.py").read_text(), "def old():\n    return 1\n\n\nold()\n"
        )


@unittest.skipIf(rope is None, "rope is not installed")
class RefactoredStepsTest(unittest.TestCase):
    def test_a_green_plans_rename_and_signature_steps_become_a_patch(self):
        root = Path(tempfile.mkdtemp())
        (root / "pkg").mkdir()
        (root / "pkg/__init__.py").write_text("")
        (root / "pkg/a.py").write_text(
            "def total(items, tax):\n    return sum(items)\n\n\n"
            "def show(x):\n    return x\n\n\nshow(total([1], 2))\n"
        )
        plan = {
            "service": SimpleNamespace(workspace=str(root)),
            "repo_url": "r",
            "snapshot_id": "s",
        }
        changes = [
            {
                "id": "e1",
                "op": "modify",
                "aspect": "name",
                "target": "pkg.a.show",
                "to": "display",
            },
            {
                "id": "e2",
                "op": "modify",
                "aspect": "signature",
                "target": "pkg.a.total",
                "signature": "def total(items, currency='EUR')",
            },
            {
                "id": "e3",
                "op": "modify",
                "aspect": "behaviour",
                "target": "pkg.a.total",
            },
        ]
        rows = [
            {
                "qn": "pkg.a.show",
                "file": "pkg/a.py",
                "line": 5,
                "name": "show",
                "signature": "def show(x)",
            },
            {
                "qn": "pkg.a.total",
                "file": "pkg/a.py",
                "line": 1,
                "name": "total",
                "signature": "def total(items, tax)",
            },
        ]

        async def read(service, query, **params):
            return rows

        with (
            mock.patch.object(loop, "_changes", return_value=changes),
            mock.patch.object(loop, "_read", side_effect=read),
        ):
            out, covered = asyncio.run(loop._refactored(plan))
        self.assertEqual(covered, {"e1", "e2"})
        self.assertIn("+def display(x):", out["patch"])
        self.assertIn("+def total(items, currency='EUR'):", out["patch"])
        self.assertIn("+display(total([1]))", out["patch"])
        self.assertIn("3 of 3", out["edits"])


if __name__ == "__main__":
    unittest.main()
