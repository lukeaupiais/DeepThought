"""A function's local variable written more than once holds, where it is
read, what the writes before the read leave in it: a write in the statement
list around the read replaces what came before, a write in a branch adds a
value, and an ``if`` with an ``else`` whose branches all write replaces it.
Where values are used one at a time they are alternatives; elsewhere one
value, or unknown. A write in a loop leaves the variable unknown."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.values.folding import (
    ALTERNATIVES,
    PLACEHOLDER,
    Folder,
    alternatives_fold,
)

READY = all(
    importlib.util.find_spec(name)
    for name in (
        "tree_sitter",
        "tree_sitter_javascript",
        "tree_sitter_python",
        "tree_sitter_go",
    )
)


def _values(language, extension, code, needle):
    from deepthought.analysis.tools.tree_sitter.syntax import make_parser

    tree = make_parser(language, extension).parse(code.encode())
    at = code.rindex(needle)

    def find(node):
        if node.start_byte == at and node.type == "identifier":
            return node
        for child in node.children:
            found = find(child)
            if found is not None:
                return found
        return None

    plain = Folder(language, tree.root_node, code.encode()).evaluate(
        find(tree.root_node)
    )
    with alternatives_fold():
        chosen = Folder(language, tree.root_node, code.encode()).evaluate(
            find(tree.root_node)
        )
    return plain, chosen


def _either(*values):
    return ALTERNATIVES.join(values)


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ReassignedLocalTests(unittest.TestCase):
    def test_a_branch_adds_a_value(self):
        self.assertEqual(
            _values(
                "javascript",
                ".js",
                "function g(q) { let u = '/a'; if (q) { u = `${u}/b` } fetch(u) }",
                "u)",
            ),
            (PLACEHOLDER, _either("/a", "/a/b")),
        )

    def test_writes_in_sequence_replace(self):
        self.assertEqual(
            _values(
                "go",
                ".go",
                'package m\nfunc g() {\n\tu := "/a"\n\tu += "/b"\n\tget(u)\n}\n',
                "u)",
            ),
            ("/a/b", "/a/b"),
        )

    def test_an_if_with_else_writing_in_every_branch_replaces(self):
        code = (
            "def g(q):\n    u = '/a'\n    if q:\n        u += '/b'\n"
            "    else:\n        u = '/c'\n    get(u)\n"
        )
        self.assertEqual(
            _values("python", ".py", code, "u)"),
            (PLACEHOLDER, _either("/a/b", "/c")),
        )
        code = (
            "function g(q) { let u; if (q) { u = '/a' } else if (q > 1) "
            "{ u = '/b' } else { u = '/c' } fetch(u) }"
        )
        self.assertEqual(
            _values("javascript", ".js", code, "u)")[1], _either("/a", "/b", "/c")
        )

    def test_a_write_in_another_branch_does_not_reach_the_read(self):
        code = (
            "function g(q) { let u = '/z'; if (q) { u = '/a'; fetch(u) } "
            "else { u = '/b' } }"
        )
        self.assertEqual(_values("javascript", ".js", code, "u)"), ("/a", "/a"))

    def test_a_write_in_a_loop_leaves_it_unknown(self):
        code = "function g(q) { let u = '/z'; for (const x of q) { u += x } fetch(u) }"
        self.assertEqual(
            _values("javascript", ".js", code, "u)"), (PLACEHOLDER, PLACEHOLDER)
        )


if __name__ == "__main__":
    unittest.main()
