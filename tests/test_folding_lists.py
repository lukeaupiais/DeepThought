"""Folded lists of strings: list literals and text split on a fixed
separator, in Python, JavaScript/TypeScript and Go, where a messaging site
asks for them (lists_fold); elsewhere a list stays unknown text."""

import importlib.util
import unittest

from deepthought.service_contracts.folding import ITEMS, Folder, lists_fold
from deepthought.service_contracts.http import PLACEHOLDER
from deepthought.syntax import make_parser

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
