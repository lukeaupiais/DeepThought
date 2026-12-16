import shutil
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.refactor.model import CallValue, EditRequest, Parameter
from deepthought.analysis.tools.refactor.run import run

FILES = {
    "tsconfig.json": '{"compilerOptions": {"strict": true}, "include": ["src"]}\n',
    "src/lib/prices.ts": (
        "export interface Pricer {\n"
        "  price(id: string): number;\n"
        "}\n\n"
        "export class Flat implements Pricer {\n"
        "  price(id: string): number {\n"
        "    return 1;\n"
        "  }\n"
        "}\n\n"
        "export function total(items: number[], tax: number): number {\n"
        "  return items.length * tax;\n"
        "}\n\n"
        "export function unused(a: number, b: number): number {\n"
        "  return a;\n"
        "}\n\n"
        "export class Base {\n"
        "  constructor(public name: string) {}\n"
        "}\n"
    ),
    "src/app.ts": (
        'import { total, unused, Flat, Pricer, Base } from "./lib/prices";\n\n'
        "class Child extends Base {\n"
        "  constructor() {\n"
        '    super("c");\n'
        "  }\n"
        "}\n\n"
        "export function run(p: Pricer): number {\n"
        "  const f = new Flat();\n"
        '  return total([1], 2) + unused(1, 2) + p.price("a") + f.price("b") +\n'
        '    new Base("x").name.length;\n'
        "}\n"
    ),
    "lib/geo.js": "function area(w, h) {\n  return w * h;\n}\nmodule.exports = { area };\n",
}


@unittest.skipIf(shutil.which("node") is None, "needs Node.js")
class TypeScriptEngineTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for name, text in FILES.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def read(self, name):
        return (self.root / name).read_text()

    def done(self, result):
        self.assertTrue(all(o.done for _, o in result.outcomes), result.outcomes)
        return result

    def test_rename_follows_imports(self):
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "rename",
                        "src/lib/prices.ts",
                        11,
                        "total",
                        new_name="grandTotal",
                    )
                ],
            )
        )
        self.assertIn("import { grandTotal, unused", self.read("src/app.ts"))
        self.assertIn("grandTotal([1], 2)", self.read("src/app.ts"))

    def test_add_parameter_reaches_implementations_and_calls(self):
        result = self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "src/lib/prices.ts",
                        2,
                        "price",
                        parameter=Parameter("currency", type="string", value='"EUR"'),
                    )
                ],
            )
        )
        prices = self.read("src/lib/prices.ts")
        self.assertIn("price(id: string, currency: string): number;", prices)
        self.assertIn("price(id: string, currency: string): number {", prices)
        self.assertIn(
            'p.price("a", "EUR") + f.price("b", "EUR")', self.read("src/app.ts")
        )
        self.assertEqual(result.outcomes[0][1].notes, [])

    def test_a_parameter_defaulting_to_undefined_is_optional(self):
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "src/lib/prices.ts",
                        2,
                        "price",
                        parameter=Parameter(
                            "currency", type="string", default="undefined"
                        ),
                    )
                ],
            )
        )
        prices = self.read("src/lib/prices.ts")
        self.assertIn("price(id: string, currency?: string): number;", prices)
        self.assertIn('p.price("a") + f.price("b")', self.read("src/app.ts"))

    def test_a_call_holding_a_variable_of_the_parameter_passes_it(self):
        (self.root / "src/more.ts").write_text(
            'import { total } from "./lib/prices";\n\n'
            "export function held(limit: number): number {\n"
            "  return total([1], 2);\n"
            "}\n\n"
            "export function wrong(limit: string): number {\n"
            "  return total([3], 4);\n"
            "}\n"
        )
        result = self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "src/lib/prices.ts",
                        10,
                        "total",
                        parameter=Parameter("limit", type="number", value="0"),
                    )
                ],
            )
        )
        more = self.read("src/more.ts")
        self.assertIn("total([1], 2, limit)", more)
        self.assertIn("total([3], 4, 0)", more)
        self.assertIn("total([1], 2, 0)", self.read("src/app.ts"))
        self.assertIn(
            "1 calls pass the limit they already hold", result.outcomes[0][1].notes
        )

    def test_each_caller_passes_the_value_given_for_it(self):
        (self.root / "src/more.ts").write_text(
            'import { total } from "./lib/prices";\n\n'
            "export function held(limit: number, n: number): number {\n"
            "  return total([1], 2);\n"
            "}\n"
        )
        limit = Parameter(
            "limit",
            type="number",
            value="0",
            values=(CallValue("src/more.ts", 3, 5, "n * 2"),),
        )
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "src/lib/prices.ts",
                        10,
                        "total",
                        parameter=limit,
                    )
                ],
            )
        )
        # The value chosen for the caller wins over the variable it holds.
        self.assertIn("total([1], 2, n * 2)", self.read("src/more.ts"))
        self.assertIn("total([1], 2, 0)", self.read("src/app.ts"))

    def test_a_call_with_no_value_given_leaves_the_edit_undone(self):
        limit = Parameter(
            "limit", type="number", values=(CallValue("src/other.ts", 1, 9, "1"),)
        )
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter", "src/lib/prices.ts", 10, "total", parameter=limit
                )
            ],
        )
        outcome = result.outcomes[0][1]
        self.assertFalse(outcome.done)
        self.assertIn("src/app.ts:11", outcome.reason)
        self.assertEqual(result.patch, "")

    def test_constructor_parameter_reaches_new_and_super(self):
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "src/lib/prices.ts",
                        20,
                        "constructor",
                        parameter=Parameter("age", type="number", value="0"),
                    )
                ],
            )
        )
        app = self.read("src/app.ts")
        self.assertIn('super("c", 0);', app)
        self.assertIn('new Base("x", 0)', app)

    def test_remove_only_unused_parameters(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "remove_parameter",
                    "src/lib/prices.ts",
                    15,
                    "unused",
                    parameter=Parameter("b"),
                ),
                EditRequest(
                    "remove_parameter",
                    "src/lib/prices.ts",
                    11,
                    "total",
                    parameter=Parameter("tax"),
                ),
            ],
        )
        self.assertTrue(result.outcomes[0][1].done)
        self.assertFalse(result.outcomes[1][1].done)
        self.assertIn("unused(1) +", self.read("src/app.ts"))

    def test_moves(self):
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "move",
                        "src/lib/prices.ts",
                        15,
                        "unused",
                        destination="src/lib/extra.ts",
                    )
                ],
            )
        )
        self.assertTrue(
            self.read("src/lib/extra.ts").startswith(
                "export function unused(a: number, b: number): number {\n  return a;\n}"
            )
        )
        self.assertIn('import { unused } from "./lib/extra";', self.read("src/app.ts"))
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "move", "src/lib/prices.ts", destination="src/pricing/prices.ts"
                    )
                ],
            )
        )
        self.assertIn('from "./pricing/prices"', self.read("src/app.ts"))
        self.assertFalse((self.root / "src/lib/prices.ts").exists())

    def test_javascript_default_parameter_leaves_calls(self):
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "lib/geo.js",
                        1,
                        "area",
                        parameter=Parameter("unit", default='"m"'),
                    )
                ],
            )
        )
        self.assertIn('function area(w, h, unit = "m") {', self.read("lib/geo.js"))

    def test_lists_written_one_item_a_line_stay_that_way(self):
        (self.root / "src/lines.ts").write_text(
            "export function f(\n  a: number,\n  b: number,\n): number {\n  return a;\n}\n"
            "f(\n  1,\n  2,\n);\n"
        )
        self.done(
            run(
                self.root,
                [
                    EditRequest(
                        "add_parameter",
                        "src/lines.ts",
                        1,
                        "f",
                        parameter=Parameter("c", type="number", value="3"),
                    )
                ],
            )
        )
        self.assertEqual(
            self.read("src/lines.ts"),
            "export function f(\n  a: number,\n  b: number,\n  c: number,\n): number {\n"
            "  return a;\n}\nf(\n  1,\n  2,\n  3,\n);\n",
        )


if __name__ == "__main__":
    unittest.main()
