import asyncio
import shutil
import subprocess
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


def _go_is_new_enough():
    go = shutil.which("go")
    if go is None:
        return False
    version = subprocess.run(
        [go, "env", "GOVERSION"], capture_output=True, text=True, check=False
    ).stdout.strip()
    parts = version.removeprefix("go").split(".")
    return len(parts) > 1 and (int(parts[0]), int(parts[1])) >= (1, 27)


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

    def test_arguments_give_each_caller_its_value(self):
        found, left = apply.parameter_requests(
            "a.go",
            1,
            "F",
            "func F(a int) error",
            "func F(ctx context.Context, a int) error",
            arguments={"ctx": {"api.Serve": "r.Context()", "*": "context.TODO()"}},
            callers={"api.Serve": ("api/api.go", 4, 9)},
        )
        self.assertEqual(left, [])
        self.assertEqual(
            found[0]["parameter"],
            {
                "name": "ctx",
                "type": "context.Context",
                "default": None,
                "index": 0,
                "value": "context.TODO()",
                "values": [
                    {
                        "file": "api/api.go",
                        "first": 4,
                        "last": 9,
                        "value": "r.Context()",
                    }
                ],
            },
        )

    def test_one_value_for_every_call(self):
        found, _ = apply.parameter_requests(
            "a.py", 1, "f", "def f(a)", "def f(a, b)", arguments={"b": "0"}
        )
        self.assertEqual(found[0]["parameter"]["value"], "0")

    def test_a_caller_the_graph_does_not_hold_leaves_the_parameter_open(self):
        found, left = apply.parameter_requests(
            "a.py",
            1,
            "f",
            "def f(a)",
            "def f(a, b)",
            arguments={"b": {"pkg.gone": "1"}},
        )
        self.assertEqual(found, [])
        self.assertIn("pkg.gone", left[0])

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
        # The file was in black's style, so it stays in it.
        self.assertIn('+def total(items, currency="EUR"):', out["patch"])
        self.assertIn("+display(total([1]))", out["patch"])
        self.assertIn("3 of 3", out["edits"])


def _refactor(root, changes, rows):
    """``loop._refactored`` on a plan over ``root`` whose steps are
    ``changes`` and whose graph rows are ``rows``."""
    plan = {
        "service": SimpleNamespace(workspace=str(root)),
        "repo_url": "r",
        "snapshot_id": "s",
    }

    async def read(service, query, **params):
        return [r for r in rows if r["qn"] in params["qns"]]

    with (
        mock.patch.object(loop, "_changes", return_value=changes),
        mock.patch.object(loop, "_read", side_effect=read),
    ):
        return asyncio.run(loop._refactored(plan))


def _write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


class PerCallerArgumentsTest(unittest.TestCase):
    """A settled signature step that adds a parameter without a default,
    with the value each caller passes, becomes one patch in each focus
    language."""

    def step(self, target, signature, arguments):
        return [
            {
                "id": "e1",
                "op": "modify",
                "aspect": "signature",
                "target": target,
                "signature": signature,
                "arguments": arguments,
            }
        ]

    @unittest.skipIf(rope is None, "rope is not installed")
    def test_python(self):
        root = Path(tempfile.mkdtemp())
        _write(
            root,
            {
                "pkg/__init__.py": "",
                "pkg/a.py": "def total(items):\n    return sum(items)\n",
                "pkg/b.py": (
                    "from pkg.a import total\n\n\n"
                    "def daily(rows, region):\n    return total(rows)\n\n\n"
                    "def weekly(rows):\n    return total(rows)\n"
                ),
            },
        )
        out, covered = _refactor(
            root,
            self.step(
                "pkg.a.total",
                "def total(items, currency)",
                {"currency": {"pkg.b.daily": "region.currency", "*": '"EUR"'}},
            ),
            [
                {
                    "qn": "pkg.a.total",
                    "file": "pkg/a.py",
                    "line": 1,
                    "last": 2,
                    "name": "total",
                    "signature": "def total(items)",
                },
                {
                    "qn": "pkg.b.daily",
                    "file": "pkg/b.py",
                    "line": 4,
                    "last": 5,
                    "name": "daily",
                    "signature": "def daily(rows, region)",
                },
            ],
        )
        self.assertEqual(covered, {"e1"}, out)
        self.assertIn("+def total(items, currency):", out["patch"])
        self.assertIn("+    return total(rows, region.currency)", out["patch"])
        self.assertIn('+    return total(rows, "EUR")', out["patch"])

    @unittest.skipIf(shutil.which("node") is None, "needs Node.js")
    def test_typescript(self):
        root = Path(tempfile.mkdtemp())
        _write(
            root,
            {
                "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
                "src/a.ts": (
                    "export function total(items: number[]): number {\n"
                    "  return items.length;\n}\n"
                ),
                "src/b.ts": (
                    'import { total } from "./a";\n\n'
                    "export function daily(rows: number[], rate: number): number {\n"
                    "  return total(rows);\n}\n\n"
                    "export function weekly(rows: number[]): number {\n"
                    "  return total(rows);\n}\n"
                ),
            },
        )
        out, covered = _refactor(
            root,
            self.step(
                "src/a.ts:total",
                "function total(items: number[], scale: number): number",
                {"scale": {"src/b.ts:daily": "rate", "*": "1"}},
            ),
            [
                {
                    "qn": "src/a.ts:total",
                    "file": "src/a.ts",
                    "line": 1,
                    "last": 3,
                    "name": "total",
                    "signature": "function total(items: number[]): number",
                },
                {
                    "qn": "src/b.ts:daily",
                    "file": "src/b.ts",
                    "line": 3,
                    "last": 5,
                    "name": "daily",
                    "signature": "function daily(rows: number[], rate: number): number",
                },
            ],
        )
        self.assertEqual(covered, {"e1"}, out)
        self.assertIn("+  return total(rows, rate);", out["patch"])
        self.assertIn("+  return total(rows, 1);", out["patch"])

    @unittest.skipUnless(_go_is_new_enough(), "needs go 1.27 or later")
    def test_go(self):
        root = Path(tempfile.mkdtemp())
        _write(
            root,
            {
                "go.mod": "module example.com/shop\n\ngo 1.22\n",
                "store/store.go": (
                    "package store\n\nfunc Total(a int) int { return a }\n"
                ),
                "api/api.go": (
                    'package api\n\nimport "example.com/shop/store"\n\n'
                    "func Daily(n int) int {\n\treturn store.Total(n)\n}\n\n"
                    "func Weekly() int {\n\treturn store.Total(7)\n}\n"
                ),
            },
        )
        out, covered = _refactor(
            root,
            self.step(
                "example.com/shop/store.Total",
                "func Total(a int, scale int) int",
                {"scale": {"example.com/shop/api.Daily": "n", "*": "1"}},
            ),
            [
                {
                    "qn": "example.com/shop/store.Total",
                    "file": "store/store.go",
                    "line": 3,
                    "last": 3,
                    "name": "Total",
                    "signature": "func Total(a int) int",
                },
                {
                    "qn": "example.com/shop/api.Daily",
                    "file": "api/api.go",
                    "line": 5,
                    "last": 7,
                    "name": "Daily",
                    "signature": "func Daily(n int) int",
                },
            ],
        )
        self.assertEqual(covered, {"e1"}, out)
        self.assertIn("+\treturn store.Total(n, n)", out["patch"])
        self.assertIn("+\treturn store.Total(7, 1)", out["patch"])


if __name__ == "__main__":
    unittest.main()


class RefactorWhilePlanningTest(unittest.TestCase):
    """The refactoring tool runs as soon as a step it carries out is in the
    plan, once per set of steps, and the next answer says what it wrote."""

    @unittest.skipIf(rope is None, "rope is not installed")
    def test_a_rename_step_is_written_while_planning(self):
        root = Path(tempfile.mkdtemp())
        _write(
            root,
            {
                "pkg/__init__.py": "",
                "pkg/a.py": "def show(x):\n    return x\n\n\nshow(1)\n",
            },
        )
        changes = [
            {
                "id": "e1",
                "op": "modify",
                "aspect": "name",
                "target": "pkg.a.show",
                "to": "display",
            }
        ]
        rows = [
            {
                "qn": "pkg.a.show",
                "file": "pkg/a.py",
                "line": 1,
                "name": "show",
                "signature": "def show(x)",
            }
        ]
        session = {}
        plan = {
            "service": SimpleNamespace(workspace=str(root)),
            "repo_url": "r",
            "snapshot_id": "s",
            "session_id": "x",
            "commits": [],
            "reverted": set(),
        }

        async def read(service, query, **params):
            return rows

        async def plan_twice():
            first = loop._refactoring(plan)
            again = loop._refactoring(plan)
            self.assertIs(first[1], again[1])
            self.assertIsNone(loop._refactor_note(plan))
            out, covered = await first[1]
            return out, covered, loop._refactor_note(plan), loop._refactor_note(plan)

        with (
            mock.patch.object(loop, "_changes", return_value=changes),
            mock.patch.object(loop, "_read", side_effect=read),
            mock.patch.object(loop.ps, "_session", return_value=session),
        ):
            out, covered, note, repeated = asyncio.run(plan_twice())
        self.assertEqual(covered, {"e1"})
        self.assertIn("+def display(x):", out["patch"])
        self.assertIn("already wrote 1 rename, move or signature edit", note)
        # Said once for the same steps.
        self.assertIsNone(repeated)
        # The workspace itself is untouched.
        self.assertIn("def show(x)", (root / "pkg/a.py").read_text())
