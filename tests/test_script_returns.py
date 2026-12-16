"""Calls of the repository's own one-return script functions fold to the
value the function returns, with the call's arguments in place of its
parameters (a URL helper in another module)."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.values.folding import (
    PLACEHOLDER,
    Folder,
    module_constants,
)

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

HELPER = """const BASE = process.env.API_URL;
export const apiUrl = (path: string) => {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  log(normalized);
  return `${BASE}${normalized}`;
};
export function twice(path: string) {
  if (path) return path;
  return path + path;
}
export function withQuery(path: string, params?: object) {
  if (params) {
    const url = new URL(path, window.location.href);
    url.search = new URLSearchParams(params).toString();
    return url.pathname + url.search;
  }
  return path;
}
"""
CALLER = """import { apiUrl, twice, withQuery } from "./helper";
const a = apiUrl("/users");
const b = apiUrl("orders");
const c = twice("/x");
const d = apiUrl(...parts);
const e = withQuery(`/items/${id}`, query);
"""


class _Index:
    """``definition_sites``: a name written in the caller resolves to its
    declaration in the helper."""

    def __init__(self, sources):
        self.sources = sources

    def definition_sites(self, file, line, column):
        _, _, content = self.sources[file]
        row = content.decode().split("\n")[line - 1]
        name = row[column:].split("(")[0]
        helper = self.sources["helper.ts"][2].decode().split("\n")
        for number, written in enumerate(helper, 1):
            for prefix in ("export const ", "export function "):
                if written.startswith(prefix + name):
                    return (("helper.ts", number, len(prefix)),)
        return ()


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class ScriptReturnTests(unittest.TestCase):
    def test_a_helper_call_folds_to_what_the_helper_returns(self):
        from deepthought.analysis.tools.service_contracts.values.script_returns import (
            ScriptReturns,
        )
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {}
        for file, written in (("helper.ts", HELPER), ("caller.ts", CALLER)):
            content = written.encode()
            sources[file] = (
                "typescript",
                make_parser("typescript", ".ts").parse(content),
                content,
            )
        returns = ScriptReturns(_Index(sources), sources)
        _, tree, content = sources["caller.ts"]
        found = {}
        with module_constants(dict.fromkeys(returns.file_of_contents(), returns)):
            folder = Folder("typescript", tree.root_node, content)
            for statement in tree.root_node.named_children[1:]:
                declarator = statement.named_children[0]
                found[declarator.child_by_field_name("name").text.decode()] = (
                    folder.evaluate(declarator.child_by_field_name("value"))
                )
        # The leading "/" is added only where the path lacks one.
        self.assertEqual(found["a"], PLACEHOLDER + "/users")
        self.assertEqual(found["b"], PLACEHOLDER + "/orders")
        # Several returns of different resources, or a spread argument:
        # not known.
        self.assertEqual(found["c"], PLACEHOLDER)
        self.assertEqual(found["d"], PLACEHOLDER)
        # Several returns of one resource, with or without a query.
        self.assertEqual(found["e"], "/items/" + PLACEHOLDER)


if __name__ == "__main__":
    unittest.main()
