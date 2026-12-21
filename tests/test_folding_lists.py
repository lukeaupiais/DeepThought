"""Folded lists of strings: list literals and text split on a fixed
separator, in Python, JavaScript/TypeScript and Go, where a messaging site
asks for them (lists_fold); elsewhere a list stays unknown text."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.values.folding import (
    ITEMS,
    Folder,
    lists_fold,
)
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)


def _value(language, suffix, content, expression, lists=True):
    if lists:
        with lists_fold():
            return _value(language, suffix, content, expression, lists=False)
    content = content.encode()
    tree = make_parser(language, suffix).parse(content)
    start = content.rindex(expression.encode())
    node = tree.root_node.descendant_for_byte_range(start, start + len(expression))
    while node.end_byte - node.start_byte < len(expression):
        node = node.parent
    return Folder(language, tree.root_node, content).evaluate(node)


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class FoldedListTests(unittest.TestCase):
    def test_python(self):
        source = 'TOPICS = "a,b"\nx = TOPICS.split(",")\ny = ["c", TOPICS]\n'
        self.assertEqual(
            _value("python", ".py", source, 'TOPICS.split(",")'), "a" + ITEMS + "b"
        )
        self.assertEqual(
            _value("python", ".py", source, '["c", TOPICS]'), "c" + ITEMS + "a,b"
        )
        # An unknown subject, or a separator that is not fixed, is no list.
        self.assertEqual(
            _value("python", ".py", "x = env.split(sep)\n", "env.split(sep)"),
            PLACEHOLDER,
        )

    def test_outside_a_messaging_site(self):
        # A route's list of paths (koa's router.get([...], handler)) is no
        # single path.
        source = 'router.get(["/a", "/b"], handler);\n'
        self.assertEqual(
            _value("typescript", ".ts", source, '["/a", "/b"]', lists=False),
            PLACEHOLDER,
        )

    def test_script(self):
        source = 'const TOPICS = "a b";\nconst x = TOPICS.split(" ");\n'
        self.assertEqual(
            _value("typescript", ".ts", source, 'TOPICS.split(" ")'),
            "a" + ITEMS + "b",
        )

    def test_go(self):
        source = (
            'package p\n\nimport "strings"\n\n'
            'const topics = "a,b"\n\n'
            "func f() {\n"
            '\tx := strings.Split(topics, ",")\n'
            '\ty := []string{"c", topics}\n'
            "}\n"
        )
        self.assertEqual(
            _value("go", ".go", source, 'strings.Split(topics, ",")'),
            "a" + ITEMS + "b",
        )
        self.assertEqual(
            _value("go", ".go", source, '[]string{"c", topics}'),
            "c" + ITEMS + "a,b",
        )


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ListInTextTests(unittest.TestCase):
    """A list built into a text is one text, never a list of texts."""

    def test_script_arrays_convert_with_commas(self):
        source = 'const T = ["a", "b"];\nconst x = `p.${T}`;\nconst y = "p." + T;\n'
        self.assertEqual(_value("typescript", ".ts", source, "`p.${T}`"), "p.a,b")
        self.assertEqual(_value("typescript", ".ts", source, '"p." + T'), "p.a,b")

    def test_python_lists_in_text_are_unknown(self):
        source = 'T = ["a", "b"]\nx = f"p.{T}"\ny = "p.{}".format(T)\n'
        self.assertEqual(
            _value("python", ".py", source, 'f"p.{T}"'), "p." + PLACEHOLDER
        )
        self.assertEqual(
            _value("python", ".py", source, '"p.{}".format(T)'), "p." + PLACEHOLDER
        )

    def test_go_slices_in_text_are_unknown(self):
        source = (
            'package p\n\nimport "fmt"\n\n'
            'var t = []string{"a", "b"}\n\n'
            "func f() {\n"
            '\tx := fmt.Sprintf("p.%v", t)\n'
            "}\n"
        )
        self.assertEqual(
            _value("go", ".go", source, 'fmt.Sprintf("p.%v", t)'), "p." + PLACEHOLDER
        )


def _used(language, suffix, content, call, lists=True):
    """The value of the argument of the last ``use(name)`` written as
    ``call``."""
    if lists:
        with lists_fold():
            return _used(language, suffix, content, call, lists=False)
    data = content.encode()
    tree = make_parser(language, suffix).parse(data)
    start = data.rindex(call.encode()) + len("use(")
    node = tree.root_node.descendant_for_byte_range(start, start + 1)
    return Folder(language, tree.root_node, data).evaluate(node)


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class LoopElementTests(unittest.TestCase):
    """A loop variable over a folded list is each of its items; a function
    literal called where it is written takes the arguments of that call."""

    def test_go(self):
        source = (
            "package p\n\n"
            "func f() {\n"
            '\tfor _, t := range []string{"a", "b"} {\n'
            "\t\tgo func(x string) {\n"
            "\t\t\tuse(x)\n"
            "\t\t}(t)\n"
            "\t}\n"
            '\tfor i := range []string{"a", "b"} {\n'
            "\t\tuse(i)\n"
            "\t}\n"
            "}\n"
        )
        self.assertEqual(_used("go", ".go", source, "use(x)"), "a" + ITEMS + "b")
        # Only where lists fold; an index is no item.
        self.assertEqual(_used("go", ".go", source, "use(x)", lists=False), PLACEHOLDER)
        self.assertEqual(_used("go", ".go", source, "use(i)"), PLACEHOLDER)

    def test_go_loop_variable_copied_for_a_closure(self):
        # ``t := t`` (before Go 1.22) holds the loop variable's value.
        source = (
            "package p\n\n"
            'var topics = []string{"a", "b"}\n\n'
            "func f() {\n"
            "\tfor _, t := range topics {\n"
            "\t\tt := t\n"
            "\t\tgo func() { use(t) }()\n"
            "\t}\n"
            "}\n"
        )
        self.assertEqual(_used("go", ".go", source, "use(t)"), "a" + ITEMS + "b")

    def test_python(self):
        source = 'for t in ["a", "b"]:\n    use(t)\nfor c in "ab":\n    use(c)\n'
        self.assertEqual(_used("python", ".py", source, "use(t)"), "a" + ITEMS + "b")
        # A string iterates over its characters.
        self.assertEqual(_used("python", ".py", source, "use(c)"), PLACEHOLDER)

    def test_script(self):
        source = 'for (const t of ["a", "b"]) use(t);\n((x) => use(x))("c");\n'
        self.assertEqual(
            _used("typescript", ".ts", source, "use(t)"), "a" + ITEMS + "b"
        )
        self.assertEqual(_used("typescript", ".ts", source, "use(x)"), "c")

    def test_script_iteration_callbacks(self):
        source = (
            'const topics = ["a", "b"];\n'
            "topics.forEach((t) => use(t));\n"
            "topics.map(async function (u, i) { use(u); use(i); });\n"
            "topics.forEach(v => use(v));\n"
            "topics.reduce((w) => use(w));\n"
            '"ab".split("").forEach((s) => use(s));\n'
        )
        for call in ("use(t)", "use(u)", "use(v)"):
            self.assertEqual(
                _used("typescript", ".ts", source, call), "a" + ITEMS + "b"
            )
        # Only where lists fold; an index, a callback of another method, or
        # a list that does not fold is no item.
        self.assertEqual(
            _used("typescript", ".ts", source, "use(t)", lists=False), PLACEHOLDER
        )
        for call in ("use(i)", "use(w)", "use(s)"):
            self.assertEqual(_used("typescript", ".ts", source, call), PLACEHOLDER)

    def test_python_comprehensions(self):
        source = (
            'TOPICS = ["a", "b"]\n'
            "x = [use(t) for t in TOPICS]\n"
            "y = {use(k): 1 for k in TOPICS if k}\n"
            'z = [use(c) for c in "ab"]\n'
        )
        self.assertEqual(_used("python", ".py", source, "use(t)"), "a" + ITEMS + "b")
        self.assertEqual(_used("python", ".py", source, "use(k)"), "a" + ITEMS + "b")
        self.assertEqual(_used("python", ".py", source, "use(c)"), PLACEHOLDER)
