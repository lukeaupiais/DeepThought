"""A closure reads the parameters of the function around it: a name a
function literal, lambda, arrow function or nested def neither declares
nor assigns is the enclosing function's, so it folds through that
function's callers in Python, JavaScript/TypeScript and Go alike."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.values.folding import Folder
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_go")
    and importlib.util.find_spec("tree_sitter_python")
    and importlib.util.find_spec("tree_sitter_typescript")
)


def _parameter(language, suffix, source, line):
    """(function name, or type when it has none; parameter index) the
    identifier ``topic`` on the 1-based ``line`` names, or None."""
    content = source.encode()
    tree = make_parser(language, suffix).parse(content)
    folder = Folder(language, tree.root_node, content)
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if (
            node.type == "identifier"
            and node.start_point.row + 1 == line
            and content[node.start_byte : node.end_byte] == b"topic"
        ):
            found = folder.parameter(node)
            if found is None:
                return None
            function, index, _ = found
            name = function.child_by_field_name("name")
            if name is None:
                return function.type, index
            return content[name.start_byte : name.end_byte].decode(), index
        stack.extend(node.named_children)
    raise AssertionError(f"no topic on line {line}")


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ClosureParameterTests(unittest.TestCase):
    def test_go(self):
        source = (
            "package p\n"
            "func Consume(brokers []string, topic string) {\n"
            "\tgo func() {\n"
            "\t\tread(topic)\n"
            "\t}()\n"
            "}\n"
            "func Shadow(topic string) {\n"
            "\tgo func(topic string) {\n"
            "\t\tread(topic)\n"
            "\t}(topic)\n"
            '\tfunc() { topic = "x"; read(topic) }()\n'
            "}\n"
        )
        self.assertEqual(_parameter("go", ".go", source, 4), ("Consume", 1))
        # The literal's own parameter, or a name it assigns, is its own.
        self.assertIsNone(_parameter("go", ".go", source, 9))
        self.assertIsNone(_parameter("go", ".go", source, 11))

    def test_python(self):
        source = (
            "def consume(client, topic):\n"
            "    def run():\n"
            "        client.subscribe(topic)\n"
            "    return lambda: client.subscribe(topic)\n"
            "def shadow(topic):\n"
            "    def run():\n"
            "        topic = 'x'\n"
            "        client.subscribe(topic)\n"
        )
        self.assertEqual(_parameter("python", ".py", source, 3), ("consume", 1))
        self.assertEqual(_parameter("python", ".py", source, 4), ("consume", 1))
        self.assertIsNone(_parameter("python", ".py", source, 8))

    def test_typescript(self):
        source = (
            "function consume(client, topic) {\n"
            "  return async () => {\n"
            "    await client.subscribe({ topic: topic });\n"
            "  };\n"
            "}\n"
            "function shadow(topic) {\n"
            "  return (topic) => client.subscribe(topic);\n"
            "}\n"
        )
        self.assertEqual(_parameter("typescript", ".ts", source, 3), ("consume", 1))
        # The arrow function's own parameter.
        self.assertEqual(
            _parameter("typescript", ".ts", source, 7), ("arrow_function", 0)
        )


if __name__ == "__main__":
    unittest.main()
