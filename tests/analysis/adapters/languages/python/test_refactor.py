import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.refactor.model import CallValue, EditRequest, Parameter
from deepthought.analysis.tools.refactor.run import run

try:
    import rope
except ImportError:  # pragma: no cover - rope is in the python extra
    rope = None

FILES = {
    "shop/__init__.py": "",
    "shop/prices.py": (
        "RATE = 2\n\n\n"
        "def total(items, tax):\n"
        "    return sum(items) * tax\n\n\n"
        "class Cart:\n"
        "    def add(self, item):\n"
        "        return item\n"
    ),
    "shop/checkout.py": (
        "from shop.prices import Cart, total\n\n\n"
        "def pay(items):\n"
        "    Cart().add(1)\n"
        "    return total(items, tax=1)\n"
    ),
}


@unittest.skipIf(rope is None, "rope is not installed")
class RopeEngineTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for name, text in FILES.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def read(self, name):
        return (self.root / name).read_text()

    def test_rename_reaches_imports_and_calls(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "rename", "shop/prices.py", 4, "total", new_name="grand_total"
                )
            ],
        )
        self.assertTrue(result.outcomes[0][1].done, result.outcomes)
        self.assertIn("import Cart, grand_total", self.read("shop/checkout.py"))
        self.assertIn("return grand_total(items, tax=1)", self.read("shop/checkout.py"))
        self.assertEqual(sorted(result.files), ["shop/checkout.py", "shop/prices.py"])

    def test_method_rename(self):
        run(
            self.root,
            [EditRequest("rename", "shop/prices.py", 9, "add", new_name="put")],
        )
        self.assertIn("Cart().put(1)", self.read("shop/checkout.py"))

    def test_added_parameter_passes_the_value_in_every_call(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "shop/prices.py",
                    4,
                    "total",
                    parameter=Parameter("currency", value='"EUR"'),
                )
            ],
        )
        self.assertTrue(result.outcomes[0][1].done, result.outcomes)
        self.assertIn("def total(items, tax, currency):", self.read("shop/prices.py"))
        self.assertIn(
            'total(items, tax=1, currency="EUR")', self.read("shop/checkout.py")
        )

    def test_a_file_kept_in_black_style_stays_in_it(self):
        kept = (
            "def describe(first_name: str, last_name: str, job_title_name: str) -> str:\n"
            "    return first_name\n"
        )
        loose = "def other( a ):\n    return a\n"
        (self.root / "shop/names.py").write_text(kept)
        (self.root / "shop/loose.py").write_text(loose)
        run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "shop/names.py",
                    1,
                    "describe",
                    parameter=Parameter("suffix", type="str", default="''"),
                ),
                EditRequest(
                    "add_parameter",
                    "shop/loose.py",
                    1,
                    "other",
                    parameter=Parameter("b", default="''"),
                ),
            ],
        )
        self.assertEqual(
            self.read("shop/names.py"),
            "def describe(\n"
            '    first_name: str, last_name: str, job_title_name: str, suffix: str = ""\n'
            ") -> str:\n"
            "    return first_name\n",
        )
        self.assertEqual(
            self.read("shop/loose.py"), "def other( a, b='' ):\n    return a\n"
        )

    def test_each_caller_passes_the_value_given_for_it(self):
        (self.root / "shop/report.py").write_text(
            "from shop.prices import total\n\n\n"
            "def daily(rows, region):\n"
            "    return total(rows, 1)\n\n\n"
            "def weekly(rows):\n"
            "    return total(rows, 2)\n"
        )
        request = EditRequest(
            "add_parameter",
            "shop/prices.py",
            4,
            "total",
            parameter=Parameter(
                "currency",
                values=(CallValue("shop/report.py", 4, 5, "region.currency"),),
                value='"EUR"',
            ),
        )
        result = run(self.root, [request])
        self.assertTrue(result.outcomes[0][1].done, result.outcomes)
        report = self.read("shop/report.py")
        self.assertIn("return total(rows, 1, region.currency)", report)
        self.assertIn('return total(rows, 2, "EUR")', report)
        self.assertIn(
            'total(items, tax=1, currency="EUR")', self.read("shop/checkout.py")
        )

    def test_a_call_with_no_value_given_leaves_the_edit_undone(self):
        request = EditRequest(
            "add_parameter",
            "shop/prices.py",
            4,
            "total",
            parameter=Parameter(
                "currency",
                values=(CallValue("shop/elsewhere.py", 1, 9, '"EUR"'),),
            ),
        )
        result = run(self.root, [request])
        outcome = result.outcomes[0][1]
        self.assertFalse(outcome.done)
        self.assertIn("shop/checkout.py:6", outcome.reason)
        self.assertEqual(result.patch, "")

    def test_added_parameter_with_a_default_leaves_calls(self):
        run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "shop/prices.py",
                    4,
                    "total",
                    parameter=Parameter("currency", default="None"),
                )
            ],
        )
        self.assertIn(
            "def total(items, tax, currency=None):", self.read("shop/prices.py")
        )
        self.assertEqual(self.read("shop/checkout.py"), FILES["shop/checkout.py"])

    def test_a_parameter_without_default_or_value_is_declined(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "shop/prices.py",
                    4,
                    "total",
                    parameter=Parameter("currency"),
                )
            ],
        )
        self.assertFalse(result.outcomes[0][1].done)
        self.assertEqual(result.patch, "")

    def test_remove_parameter_only_when_the_body_does_not_use_it(self):
        used = run(
            self.root,
            [
                EditRequest(
                    "remove_parameter",
                    "shop/prices.py",
                    4,
                    "total",
                    parameter=Parameter("tax"),
                )
            ],
        )
        self.assertFalse(used.outcomes[0][1].done)
        (self.root / "shop/prices.py").write_text(
            FILES["shop/prices.py"].replace("* tax", "* RATE")
        )
        result = run(
            self.root,
            [
                EditRequest(
                    "remove_parameter",
                    "shop/prices.py",
                    4,
                    "total",
                    parameter=Parameter("tax"),
                )
            ],
        )
        self.assertTrue(result.outcomes[0][1].done, result.outcomes)
        self.assertIn("return total(items)", self.read("shop/checkout.py"))

    def test_move_a_function_and_a_module(self):
        result = run(
            self.root,
            [
                EditRequest(
                    "move", "shop/prices.py", 4, "total", destination="shop/totals.py"
                ),
            ],
        )
        self.assertTrue(result.outcomes[0][1].done, result.outcomes)
        self.assertIn("def total(", self.read("shop/totals.py"))
        self.assertIn("from shop.totals import total", self.read("shop/checkout.py"))
        result = run(
            self.root,
            [EditRequest("move", "shop/totals.py", destination="shop/money.py")],
        )
        self.assertTrue(result.outcomes[0][1].done, result.outcomes)
        self.assertTrue((self.root / "shop/money.py").is_file())
        self.assertIn("shop.money", self.read("shop/checkout.py"))

    def test_calls_keep_their_form(self):
        (self.root / "shop/boxes.py").write_text(
            "class Box:\n"
            "    def __init__(self, w, h=2):\n"
            "        self.w = w\n\n\n"
            "def g(x, y, *rest, c=3, **kw):\n"
            "    return x\n"
        )
        (self.root / "shop/use.py").write_text(
            "from shop.boxes import Box, g\n\n"
            "Box(1)\n"
            "Box(w=1, h=3)\n"
            "g(\n    1,\n    2,\n)\n"
            "g(1, y=2, c=4)\n"
        )
        result = run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "shop/boxes.py",
                    2,
                    "__init__",
                    parameter=Parameter("d", value="0", index=2),
                ),
                EditRequest(
                    "add_parameter",
                    "shop/boxes.py",
                    6,
                    "g",
                    parameter=Parameter("z", value="None", index=2),
                ),
                EditRequest(
                    "remove_parameter",
                    "shop/boxes.py",
                    6,
                    "g",
                    parameter=Parameter("y"),
                ),
                EditRequest(
                    "remove_parameter",
                    "shop/boxes.py",
                    6,
                    "g",
                    parameter=Parameter("c"),
                ),
                EditRequest(
                    "remove_parameter",
                    "shop/boxes.py",
                    6,
                    "g",
                    parameter=Parameter("kw"),
                ),
            ],
        )
        self.assertTrue(all(o.done for _, o in result.outcomes), result.outcomes)
        self.assertIn("def __init__(self, w, d, h=2):", self.read("shop/boxes.py"))
        self.assertIn("def g(x, z, *rest):", self.read("shop/boxes.py"))
        self.assertEqual(
            self.read("shop/use.py"),
            "from shop.boxes import Box, g\n\n"
            "Box(1, 0)\n"
            "Box(w=1, h=3, d=0)\n"
            "g(\n    1,\n    None,\n)\n"
            "g(1, z=None)\n",
        )

    def test_lists_written_one_item_a_line_stay_that_way(self):
        (self.root / "shop/lines.py").write_text(
            "def f(\n    a,\n    b=1,\n    **kw,\n):\n    return a\n\n\n"
            "def g(x):\n    return f(\n        x,\n        b=2,\n    )\n"
        )
        run(
            self.root,
            [
                EditRequest(
                    "add_parameter",
                    "shop/lines.py",
                    1,
                    "f",
                    parameter=Parameter("c", default="None", value="3"),
                )
            ],
        )
        self.assertEqual(
            self.read("shop/lines.py"),
            "def f(\n    a,\n    b=1,\n    c=None,\n    **kw,\n):\n    return a\n\n\n"
            "def g(x):\n    return f(\n        x,\n        b=2,\n        c=3,\n    )\n",
        )

    def test_keyword_only_parameters(self):
        (self.root / "shop/options.py").write_text(
            "def fetch(url, *, timeout=5, **extra):\n    return url\n\n\n"
            "def send(url, *parts, verify=True):\n    return url\n\n\n"
            "def use():\n    fetch('a', timeout=1)\n    send('b', 'c')\n"
        )
        first = EditRequest(
            "add_parameter",
            "shop/options.py",
            1,
            "fetch",
            parameter=Parameter("proxy", value="None", index=2),
        )
        last = EditRequest(
            "add_parameter",
            "shop/options.py",
            5,
            "send",
            parameter=Parameter("retries", default="0", value="2", index=3),
        )
        positional = EditRequest(
            "add_parameter",
            "shop/options.py",
            1,
            "fetch",
            parameter=Parameter("method", default='"GET"', index=1),
        )
        after_extra = EditRequest(
            "add_parameter",
            "shop/options.py",
            1,
            "fetch",
            parameter=Parameter("late", default="1", index=9),
        )
        result = run(self.root, [first, last, positional, after_extra])
        self.assertTrue(all(o.done for _, o in result.outcomes), result.outcomes)
        self.assertEqual(
            self.read("shop/options.py"),
            'def fetch(url, method="GET", *, timeout=5, proxy, late=1, **extra):\n'
            "    return url\n\n\n"
            "def send(url, *parts, verify=True, retries=0):\n    return url\n\n\n"
            "def use():\n    fetch('a', timeout=1, proxy=None)\n"
            "    send('b', 'c', retries=2)\n",
        )


if __name__ == "__main__":
    unittest.main()
