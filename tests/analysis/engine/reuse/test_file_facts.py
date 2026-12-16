"""Per-file facts read once and kept between runs by the file's content."""

import os
import tempfile
import unittest
from unittest import mock

from deepthought.analysis.engine.orchestrator import KEEP_ANALYSES_VARIABLE
from deepthought.analysis.engine.reuse import file_facts
from deepthought.analysis.engine.reuse.file_facts import (
    _preorder,
    file_fact,
    keep_file_facts,
    nodes_of,
)
from deepthought.analysis.tools.service_contracts.routes.web import _python_imports
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

CALLS = []


@file_fact
def _names(node, content):
    CALLS.append(content)
    return sorted(
        content[c.start_byte : c.end_byte].decode()
        for c in node.named_children
        if c.type == "expression_statement"
    )


def tree(content):
    return make_parser("python", ".py").parse(content)


class FileFactTests(unittest.TestCase):
    def setUp(self):
        CALLS.clear()
        self.cache = tempfile.TemporaryDirectory()
        patch = mock.patch.dict(
            os.environ,
            {"DEEPTHOUGHT_CACHE": self.cache.name, KEEP_ANALYSES_VARIABLE: "1"},
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.cache.cleanup)
        file_facts._FACTS.clear()

    def test_read_once_per_content_and_kept_for_the_next_run(self):
        a, b = b"x\ny\n", b"z\n"
        self.assertEqual(_names(tree(a).root_node, a), ["x", "y"])
        self.assertEqual(_names(tree(a).root_node, a), ["x", "y"])
        self.assertEqual(_names(tree(b).root_node, b), ["z"])
        self.assertEqual(CALLS, [a, b])
        keep_file_facts()
        # The next run (a save that changed b) reads only the new bytes.
        changed = b"z\nw\n"
        self.assertEqual(_names(tree(a).root_node, a), ["x", "y"])
        self.assertEqual(_names(tree(changed).root_node, changed), ["w", "z"])
        self.assertEqual(CALLS, [a, b, changed])

    def test_a_node_inside_the_file_is_its_own_fact(self):
        content = b"x\ny\n"
        root = tree(content).root_node
        self.assertEqual(_names(root, content), ["x", "y"])
        self.assertEqual(_names(root.named_children[0], content), [])

    def test_other_engine_code_reads_again(self):
        content = b"x\n"
        _names(tree(content).root_node, content)
        keep_file_facts()
        with mock.patch.object(file_facts, "source_digest", return_value="other"):
            _names(tree(content).root_node, content)
        self.assertEqual(len(CALLS), 2)

    def test_not_kept_when_reuse_is_off(self):
        content = b"x\n"
        with mock.patch.dict(os.environ, {KEEP_ANALYSES_VARIABLE: "0"}):
            _names(tree(content).root_node, content)
            keep_file_facts()
            _names(tree(content).root_node, content)
        self.assertEqual(len(CALLS), 2)

    def test_imports_are_a_file_fact(self):
        content = b"import os\nfrom a.b import c as d\n"
        root = tree(content).root_node
        self.assertEqual(_python_imports(root, content), {"os": "os", "d": "a.b.c"})
        self.assertIs(_python_imports(root, content), _python_imports(root, content))

    def test_nodes_of_meets_nodes_as_a_walk_does(self):
        content = (
            b"@d(f(g(1)))\nclass A:\n    def m(self):\n        return h(x)(y)\n"
            b"x = [f(1) for _ in g()]\n"
        )
        root = tree(content).root_node
        for types in (("call",), ("call", "class_definition"), ("identifier",)):
            walked = [n.id for n in _preorder(root) if n.type in types]
            self.assertEqual([n.id for n in nodes_of(root, content, types)], walked)
        body = root.named_children[0]
        self.assertEqual(
            [n.id for n in nodes_of(body, content, ("call",))],
            [n.id for n in _preorder(body) if n.type == "call"],
        )


if __name__ == "__main__":
    unittest.main()
