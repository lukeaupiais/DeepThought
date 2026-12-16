"""A class method's arguments fold through the calls the index resolves to
it from outside its class (``client.get(...)``), not only through its own
``this.get(...)`` calls."""

import types
import unittest

from deepthought.analysis.tools.service_contracts.values.indexed_calls import (
    IndexedCalls,
)
from deepthought.analysis.tools.service_contracts.values.script_constants import (
    ScriptCalls,
    ScriptConstants,
)
from test_python_jobs import READY

CLIENT = b"""export class Client {
  get(config) {
    return this.request({ ...config, method: 'GET' });
  }
  request({ endpoint, method }) {
    return fetch(endpoint, { method });
  }
}
"""

PAGE = b"""import { Client } from './client';
const client = new Client();
export function load() {
  return client.get({ endpoint: '/api/items' });
}
"""

TEST = b"""import { Client } from './client';
new Client().get({ endpoint: '/only/in/tests' });
"""


def _place(content, token, nth=0):
    start = -1
    for _ in range(nth + 1):
        start = content.index(token.encode(), start + 1)
    line = content.count(b"\n", 0, start) + 1
    return line, start - (content.rfind(b"\n", 0, start) + 1)


class _Index:
    """``get`` written in the page and the test resolves to the method."""

    def __init__(self):
        self.method = ("client.ts", *_place(CLIENT, "get"))
        self.calls = {
            ("page.ts", *_place(PAGE, "get")),
            ("client.test.ts", *_place(TEST, "get")),
        }

    def definition_sites(self, file, line, column):
        return (self.method,) if (file, line, column) in self.calls else ()

    def implementation_sites(self, file, line, column):
        return ()


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class IndexedMethodCallTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        parser = make_parser("typescript", ".ts")
        files = {"client.ts": CLIENT, "page.ts": PAGE, "client.test.ts": TEST}
        trees = {name: parser.parse(content) for name, content in files.items()}
        constants = ScriptConstants(
            {
                name: (trees[name], content, "typescript")
                for name, content in files.items()
                if name != "client.test.ts"
            },
            types.SimpleNamespace(modules={}),
        )
        self.calls = ScriptCalls(constants)
        self.calls.indexed = IndexedCalls(
            _Index(),
            {name: (trees[name], content) for name, content in files.items()},
            tests=["client.test.ts"],
            language="typescript",
        )
        self.tree = trees["client.ts"]

    def _method(self, name):
        line, column = _place(CLIENT, f"  {name}(")
        column += 2
        node = self.tree.root_node.descendant_for_point_range(
            (line - 1, column), (line - 1, column)
        )
        while node.type != "method_definition":
            node = node.parent
        return node

    def test_calls_from_outside_the_class_give_values(self):
        found = self.calls.calls("client.ts", "request", self._method("request"))
        self.assertEqual(
            [(dict(values[0]), site) for values, site in found],
            [({"endpoint": "/api/items", "method": "GET"}, "page.ts:4")],
        )


if __name__ == "__main__":
    unittest.main()
