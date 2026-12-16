"""Files with the same bytes (a module copied into each service) each keep
their own entry in the folding registries: the registries key a file by its
content object, and equal contents would be one key of a mapping."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.values.folding import (
    PLACEHOLDER,
    Folder,
    compiler_values,
    module_constants,
)

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)
SOURCE = b'import { TOPICS } from "@shop/constants";\nsend(TOPICS.ORDERS);\n'


def _copy():
    # A distinct bytes object with the same bytes, as each file read gives.
    return bytes(bytearray(SOURCE))


@unittest.skipUnless(READY, "tree-sitter-typescript is not installed")
class CopiedFileTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.parser = make_parser("typescript", ".ts")
        self.start = SOURCE.index(b"TOPICS.ORDERS")
        self.span = (self.start, self.start + len(b"TOPICS.ORDERS"))

    def value(self, content, kind="member_expression"):
        tree = self.parser.parse(content)
        node = tree.root_node.descendant_for_byte_range(*self.span)
        while node.type != kind:
            node = node.parent
        return Folder("typescript", tree.root_node, content).evaluate(node)

    def test_each_copy_takes_the_compiler_value(self):
        first, second = _copy(), _copy()
        self.assertIsNot(first, second)
        with compiler_values(
            [(first, {self.span: "orders"}), (second, {self.span: "orders"})]
        ):
            self.assertEqual(self.value(first), "orders")
            self.assertEqual(self.value(second), "orders")
        self.assertEqual(self.value(first), PLACEHOLDER)

    def test_each_copy_keeps_its_own_resolver(self):
        class Resolver:
            def __init__(self, name):
                self.name = name

            def value(self, node, folder, depth):
                return self.name if node.type == "call_expression" else None

        first, second = _copy(), _copy()
        with module_constants([(first, Resolver("a")), (second, Resolver("b"))]):
            self.assertEqual(self.value(first, "call_expression"), "a")
            self.assertEqual(self.value(second, "call_expression"), "b")


if __name__ == "__main__":
    unittest.main()
