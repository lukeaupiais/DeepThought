import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.refactor.model import CallValue, EditRequest, Parameter
from deepthought.analysis.tools.refactor.run import run

FILES = {
    "go.mod": "module example.com/shop\n\ngo 1.22\n",
    "store/store.go": (
        "package store\n\n"
        "// Store keeps rows.\n"
        "type Store interface {\n"
        "\tGet(id string) string\n"
        "}\n\n"
        "type Memory struct{}\n\n"
        "func (m *Memory) Get(id string) string { return id }\n\n"
        "// Total adds.\n"
        "func Total(a, b int) int { return a + b }\n\n"
        "func Unused(a int, b int) int { return a }\n"
    ),
    "api/api.go": (
        "package api\n\n"
        'import "example.com/shop/store"\n\n'
        "func Serve(s store.Store) string {\n"
        "\tm := &store.Memory{}\n"
        '\treturn s.Get("x") + m.Get("y") + string(rune(store.Total(1, 2)+store.Unused(3, 4)))\n'
        "}\n"
    ),
}


def _go_builds_gopls():
    """gopls is built with the go on PATH, which must be new enough."""
    go = shutil.which("go")
    if go is None:
        return False
    version = subprocess.run(
        [go, "env", "GOVERSION"], capture_output=True, text=True, check=False
    )
    parts = version.stdout.strip().removeprefix("go").split(".")
    return len(parts) > 1 and (int(parts[0]), int(parts[1])) >= (1, 27)


@unittest.skipUnless(_go_builds_gopls(), "needs go 1.27 or later to build gopls")
class GoEngineTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for name, text in FILES.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def read(self, name):
        return (self.root / name).read_text()

    def done(self, result):
        self.assertTrue(all(o.done for _, o in result.outcomes), result.outcomes)

    def test_rename_through_gopls(self):
        self.done(
            run(
                self.root,
                [EditRequest("rename", "store/store.go", 13, "Total", new_name="Sum")],
            )
        )
        self.assertIn("store.Sum(1, 2)", self.read("api/api.go"))

    def test_rename_in_a_workspace_that_does_not_compile(self):
        (self.root / "api/broken.go").write_text(
            "package api\n\nfunc broken() int { return missing() }\n"
        )
        with (self.root / "api/api.go").open("a") as api:
            api.write("\n//Unformatted keeps its spacing.\nvar  spaced = 1\n")
        result = run(
            self.root,
            [EditRequest("rename", "store/store.go", 9, "Get", new_name="Fetch")],
        )
        self.done(result)
        self.assertTrue(result.outcomes[0][1].notes)
        self.assertIn("Fetch(id string) string\n}", self.read("store/store.go"))
        self.assertIn("func (m *Memory) Fetch(", self.read("store/store.go"))
        self.assertIn('s.Fetch("x") + m.Fetch("y")', self.read("api/api.go"))
        self.assertIn("missing()", self.read("api/broken.go"))
        self.assertIn(
            "//Unformatted keeps its spacing.\nvar  spaced", self.read("api/api.go")
        )

    def test_add_parameter_to_an_interface_family(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "store/store.go",
                    5,
                    "Get",
                    parameter=Parameter(
                        "ctx", type="context.Context", value="context.TODO()", index=0
                    ),
                )
            ],
        )
        self.done(result)
        store, api = self.read("store/store.go"), self.read("api/api.go")
        self.assertIn("Get(ctx context.Context, id string) string\n", store)
        self.assertIn("func (m *Memory) Get(ctx context.Context, id string)", store)
        self.assertIn('s.Get(context.TODO(), "x")', api)
        self.assertIn('m.Get(context.TODO(), "y")', api)
        self.assertIn('"context"', api)

    def test_a_parameter_inside_a_group_keeps_the_others_typed(self):
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "store/store.go",
                        13,
                        "Total",
                        parameter=Parameter(
                            "scale", type="float64", value="1", index=1
                        ),
                    )
                ],
            )
        )
        self.assertIn(
            "func Total(a int, scale float64, b int) int", self.read("store/store.go")
        )
        self.assertIn("store.Total(1, 1, 2)", self.read("api/api.go"))

    def test_a_parameter_of_a_neighbour_s_type_joins_its_group(self):
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "store/store.go",
                        13,
                        "Total",
                        parameter=Parameter("c", type="int", value="0"),
                    ),
                    EditRequest(
                        "add_parameter",
                        "store/store.go",
                        5,
                        "Get",
                        parameter=Parameter("label", type="string", value='""'),
                    ),
                ],
            )
        )
        text = self.read("store/store.go")
        self.assertIn("func Total(a, b, c int) int", text)
        self.assertIn("Get(id, label string) string\n}", text)
        self.assertIn("func (m *Memory) Get(id, label string) string", text)
        self.assertIn("store.Total(1, 2, 0)", self.read("api/api.go"))

    def test_a_parameter_the_function_already_has_is_declined(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "store/store.go",
                    13,
                    "Total",
                    parameter=Parameter("b", type="int", value="0"),
                )
            ],
        )
        self.assertFalse(result.outcomes[0][1].done)
        self.assertIn("already has b", result.outcomes[0][1].reason)

    def test_the_blank_name_may_repeat(self):
        (self.root / "store/blank.go").write_text(
            "package store\n\nfunc Skip(_ int) int { return 0 }\n"
        )
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "store/blank.go",
                    3,
                    "Skip",
                    parameter=Parameter("_", type="int", value="0"),
                )
            ],
        )
        self.done(result)
        self.assertIn("func Skip(_, _ int) int", self.read("store/blank.go"))

    def test_a_call_holding_a_variable_of_the_parameter_passes_it(self):
        (self.root / "api/more.go").write_text(
            'package api\n\nimport "example.com/shop/store"\n\n'
            "func held(limit int) int { return store.Total(1, 2) }\n\n"
            "func wrong(limit string) int { return store.Total(3, 4) }\n"
        )
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "store/store.go",
                    13,
                    "Total",
                    parameter=Parameter("limit", type="int", value="0"),
                )
            ],
        )
        self.done(result)
        more = self.read("api/more.go")
        self.assertIn("store.Total(1, 2, limit)", more)
        self.assertIn("store.Total(3, 4, 0)", more)
        self.assertIn("store.Total(1, 2, 0)", self.read("api/api.go"))
        self.assertIn(
            "1 calls pass the limit they already hold", result.outcomes[0][1].notes
        )

    def test_each_caller_passes_the_value_given_for_it(self):
        (self.root / "api/more.go").write_text(
            'package api\n\nimport "example.com/shop/store"\n\n'
            "func held(limit int, n int) int {\n"
            "\treturn store.Total(1, 2)\n"
            "}\n\n"
            "func other() int { return store.Total(3, 4) }\n"
        )
        limit = Parameter(
            "limit",
            type="int",
            value="0",
            values=(CallValue("api/more.go", 5, 7, "n * 2"),),
        )
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter", "store/store.go", 13, "Total", parameter=limit
                )
            ],
        )
        self.done(result)
        more = self.read("api/more.go")
        # The value chosen for the caller wins over the variable it holds.
        self.assertIn("store.Total(1, 2, n*2)", more.replace("n * 2", "n*2"))
        self.assertIn("store.Total(3, 4, 0)", more)
        self.assertIn("store.Total(1, 2, 0)", self.read("api/api.go"))

    def test_a_call_with_no_value_given_leaves_the_edit_undone(self):
        limit = Parameter(
            "limit", type="int", values=(CallValue("api/other.go", 1, 9, "1"),)
        )
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter", "store/store.go", 13, "Total", parameter=limit
                )
            ],
        )
        outcome = result.outcomes[0][1]
        self.assertFalse(outcome.done)
        self.assertIn("api/api.go:7", outcome.reason)
        self.assertEqual(result.patch, "")

    def test_go_needs_a_value_for_existing_calls(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "store/store.go",
                    13,
                    "Total",
                    parameter=Parameter("scale", type="float64", default="1"),
                )
            ],
        )
        self.assertFalse(result.outcomes[0][1].done)
        self.assertEqual(result.patch, "")

    def test_remove_only_unused_parameters(self):
        used = run(
            self.root,
            [
                EditRequest(
                    "remove_parameter",
                    "store/store.go",
                    13,
                    "Total",
                    parameter=Parameter("b"),
                )
            ],
        )
        self.assertFalse(used.outcomes[0][1].done)
        self.assertEqual(used.patch, "")
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "remove_parameter",
                        "store/store.go",
                        15,
                        "Unused",
                        parameter=Parameter("b"),
                    )
                ],
            )
        )
        self.assertIn("store.Unused(3)", self.read("api/api.go"))

    def test_move_within_the_package(self):
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "move",
                        "store/store.go",
                        13,
                        "Total",
                        destination="store/math.go",
                    )
                ],
            )
        )
        self.assertIn("// Total adds.\nfunc Total(", self.read("store/math.go"))
        self.assertNotIn("Total", self.read("store/store.go"))
        across = run(
            self.root,
            [
                EditRequest(
                    "move", "store/math.go", 4, "Total", destination="api/math.go"
                )
            ],
        )
        self.assertFalse(across.outcomes[0][1].done)

    def test_lists_written_one_item_a_line_stay_that_way(self):
        (self.root / "store/lines.go").write_text(
            "package store\n\nfunc Lines(\n\ta int,\n\tb int,\n) int {\n\treturn a\n}\n\n"
            "func use() int {\n\treturn Lines(\n\t\t1,\n\t\t2,\n\t)\n}\n"
        )
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "store/lines.go",
                        3,
                        "Lines",
                        parameter=Parameter("c", type="int", value="3"),
                    )
                ],
            )
        )
        self.assertEqual(
            self.read("store/lines.go"),
            "package store\n\nfunc Lines(\n\ta int,\n\tb int,\n\tc int,\n) int {\n"
            "\treturn a\n}\n\nfunc use() int {\n\treturn Lines(\n\t\t1,\n\t\t2,\n\t\t3,\n\t)\n}\n",
        )


class ModuleFilesTest(unittest.TestCase):
    def test_an_edit_leaves_module_files_as_they_were(self):
        from unittest import mock

        from deepthought.analysis.adapters.languages.go import refactor
        from deepthought.analysis.tools.refactor.model import Outcome

        root = Path(tempfile.mkdtemp())
        (root / "go.mod").write_text("module example.com/shop\n")
        (root / "shop.go").write_text("package shop\n")

        def tidy(root, request):
            (root / "go.mod").write_text("module example.com/shop\n\ngo 1.27\n")
            (root / "go.sum").write_text("example.com/x v1 h1:x=\n")
            (root / "shop.go").write_text("package shop\n\nvar X = 1\n")
            return Outcome(True)

        with mock.patch.object(refactor, "_edit", tidy):
            refactor.edit(root, EditRequest("rename", "shop.go", 1, "X", "Y"))
        self.assertEqual((root / "go.mod").read_text(), "module example.com/shop\n")
        self.assertFalse((root / "go.sum").exists())
        self.assertIn("var X", (root / "shop.go").read_text())


if __name__ == "__main__":
    unittest.main()
