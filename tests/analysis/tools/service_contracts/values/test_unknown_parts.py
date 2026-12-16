"""Text with an unknown start keeps its known end through the calls that
cannot reach it: a WHATWG ``new URL(input, base)`` whose input is an
unknown start before a path, and a replacement of fixed text that cannot
occur in the known parts or run across where an unknown part meets one."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.values.folding import Folder
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

READY = importlib.util.find_spec("tree_sitter_typescript") is not None


def _value(content, expression):
    content = content.encode()
    tree = make_parser("typescript", ".ts").parse(content)
    start = content.rindex(expression.encode())
    node = tree.root_node.descendant_for_byte_range(start, start + len(expression))
    while node.end_byte - node.start_byte < len(expression):
        node = node.parent
    return Folder("typescript", tree.root_node, content).evaluate(node)


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
class UnknownStartTests(unittest.TestCase):
    def test_a_url_built_from_an_unknown_prefix_keeps_its_path(self):
        written = (
            "const url = new URL(prefix() + '/api/items', 'http://localhost');\n"
            "url.toString().replace('http://localhost', '')"
        )
        self.assertEqual(
            _value(written, "url.toString().replace('http://localhost', '')"),
            PLACEHOLDER + "/api/items",
        )

    def test_an_unknown_input_that_is_not_before_a_path_stays_unknown(self):
        written = "new URL(prefix() + 'items', 'http://localhost').toString()"
        self.assertEqual(_value(written, written), PLACEHOLDER)

    def test_a_replacement_in_the_known_parts_is_unknown(self):
        # The first match may be in the unknown part or in the known one.
        written = "`${p}/api/v1/items`.replace('/v1', '')"
        self.assertEqual(_value(written, written), PLACEHOLDER)

    def test_a_replacement_running_across_an_unknown_part_is_unknown(self):
        # p may end with "http://localhost", the pattern then ends in ".com".
        written = "`${p}.com/items`.replace('http://localhost.com', '')"
        self.assertEqual(_value(written, written), PLACEHOLDER)
        written = "`/items/${p}`.replace('//', '/')"
        self.assertEqual(_value(written, written), PLACEHOLDER)

    def test_a_replacement_the_known_parts_cannot_hold_keeps_them(self):
        written = "`${p}/items`.replace('http://localhost.com', '')"
        self.assertEqual(_value(written, written), PLACEHOLDER + "/items")


if __name__ == "__main__":
    unittest.main()
