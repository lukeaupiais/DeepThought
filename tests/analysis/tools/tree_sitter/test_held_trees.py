"""Trees memory cannot hold are parsed again when read, and read the same."""

import unittest

from deepthought.analysis.tools.tree_sitter import held_trees
from deepthought.analysis.tools.tree_sitter.held_trees import HeldTrees, ReparsedTree
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

FIRST = b"def first(a):\n    return a + 1\n"
SECOND = b"class Second:\n    def method(self):\n        pass\n"


def shape(node):
    return (
        node.type,
        node.start_byte,
        node.end_byte,
        [shape(c) for c in node.children],
    )


class HeldTreesTest(unittest.TestCase):
    def test_trees_beyond_the_room_are_parsed_again_when_read(self):
        parser = make_parser("python", "")
        room = len(FIRST) * held_trees.TREE_BYTES_PER_SOURCE_BYTE
        held = HeldTrees(room)
        first = held.parse(parser, "python", "", FIRST)
        second = held.parse(parser, "python", "", SECOND)
        self.assertNotIsInstance(first, ReparsedTree)
        self.assertIsInstance(second, ReparsedTree)
        self.assertEqual(shape(second.root_node), shape(parser.parse(SECOND).root_node))
        # A second read while it is among the recent trees parses nothing.
        second.root_node
        self.assertEqual(held.parsed_again, 1)

    def test_an_unknown_room_holds_every_tree(self):
        held = HeldTrees()
        held.left = None
        tree = held.parse(make_parser("python", ""), "python", "", FIRST)
        self.assertNotIsInstance(tree, ReparsedTree)

    def test_a_tree_whose_nodes_are_held_is_given_again(self):
        parser = make_parser("python", "")
        held = HeldTrees(0)
        stand_ins = [
            held.parse(parser, "python", "", source)
            for source in [FIRST] * (held_trees.RECENT * 8) + [SECOND]
        ]
        kept = stand_ins[-1].root_node.children[0]
        for stand_in in stand_ins[:-1]:
            stand_in.root_node
        # Nodes read before and after the other trees are the same nodes.
        self.assertEqual(stand_ins[-1].root_node.children[0], kept)
        self.assertEqual(held.parsed_again, len(stand_ins))
        # The trees nothing holds were let go along the way.
        self.assertLess(len(held._live), len(stand_ins))
        del kept
        held._sweep()
        self.assertLessEqual(len(held._live), held_trees.RECENT)
        stand_ins[0].root_node
        self.assertEqual(held.parsed_again, len(stand_ins) + 1)


if __name__ == "__main__":
    unittest.main()
