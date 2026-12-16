"""Calls of a function another function returns in an object: a nested
declaration returned as ``{ get }`` or a function value under a key
(``{ post: wrap((url) => ...) }``), called after ``const { get } =
make()`` or as ``api.post(...)``. The index resolves each call to the
property it reads, and the property to the function."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.values.indexed_calls import (
    IndexedCalls,
)

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

MAKE = """export function useClient() {
  function get(path: string) {
    return fetch(path);
  }
  return {
    get,
    post: wrap(async (url: string, body: any) => fetch(url), []),
  };
}
"""

USE = """import { useClient } from './make';

export function load() {
  const { get, post: send } = useClient();
  get('/api/items');
  send('/api/orders', {});
  const api = useClient();
  api.post('/api/users', {});
}
"""


class _Index:
    """definition_sites of a few names, by position."""

    def __init__(self, files):
        self.files = files
        self.sites = {}

    def position(self, file, needle, nth=0):
        text = self.files[file]
        index = -1
        for _ in range(nth + 1):
            index = text.index(needle, index + 1)
        line = text.count("\n", 0, index) + 1
        return line, index - (text.rfind("\n", 0, index) + 1)

    def site(self, file, needle, target, target_needle, nth=0, at=0):
        self.sites[(file, *self.position(file, needle, nth))] = (
            (target, *self.position(target, target_needle, at)),
        )

    def definition_sites(self, file, line, column):
        return self.sites.get((file, line, column), ())


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ReturnedHelperTests(unittest.TestCase):
    def test_calls_reach_the_returned_functions(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        files = {"make.ts": MAKE, "use.ts": USE}
        index = _Index(files)
        # get('/api/items') -> the destructured binding -> the shorthand
        # property returned -> the nested declaration.
        index.site("use.ts", "get('", "use.ts", "get,")
        index.site("use.ts", "get,", "make.ts", "get,")
        index.site("make.ts", "get,", "make.ts", "get(")
        # send(...) -> its binding; the key it renames -> the key returned.
        index.site("use.ts", "send(", "use.ts", "send }")
        index.site("use.ts", "post: send", "make.ts", "post:")
        # api.post(...) -> the key returned.
        index.site("use.ts", "post('", "make.ts", "post:")
        parser = make_parser("typescript", ".ts")
        sources = {f: (parser.parse(t.encode()), t.encode()) for f, t in files.items()}
        calls = IndexedCalls(index, sources, language="typescript")
        root = sources["make.ts"][0].root_node

        def find(kind):
            stack = [root]
            while stack:
                node = stack.pop()
                if node.type == kind and node.parent.type not in (
                    "program",
                    "export_statement",
                ):
                    return node
                stack.extend(node.children)

        get = find("function_declaration")
        post = find("arrow_function")
        self.assertEqual(
            [(values[0], where) for values, where in calls.calls("make.ts", get)],
            [("/api/items", "use.ts:5")],
        )
        self.assertEqual(
            sorted(
                (values[0], where) for values, where in calls.calls("make.ts", post)
            ),
            [("/api/orders", "use.ts:6"), ("/api/users", "use.ts:8")],
        )


if __name__ == "__main__":
    unittest.main()
