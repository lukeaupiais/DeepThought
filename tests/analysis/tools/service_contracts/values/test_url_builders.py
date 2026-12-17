"""A URL builder of the repository, called from another module, folds to
the path it builds: ``new URL(prefix + path, host)`` with query parameters
appended in a loop, the host then stripped. Statements before the
``return`` are read as the folder reads any function body: a name the
returned expression reads holds what its writes before the ``return``
give it, and one a loop writes is unknown."""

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

HELPER = """const parts = { host: "http://localhost.com", prefix: "" };
export function setPrefix(prefix: string) { parts.prefix = prefix; }
export function route(rest: string, params: Record<string, string> | null = null): string {
  const url = new URL(parts.prefix + rest, parts.host);
  if (params) {
    for (const [key, value] of Object.entries(params)) {
      url.searchParams.append(key, value);
    }
  }
  return url.toString().replace("http://localhost.com", "");
}
export function assigning(rest: string, params: string[]) {
  let path = rest;
  for (path of params) {
    log(path);
  }
  return rest;
}
export function looping(rest: string, params: string[]) {
  let path = rest;
  for (path of params) {
    log(path);
  }
  return path;
}
"""
CALLER = """import { route, assigning, looping } from "./helper";
const a = route("/api/items", { page: "1" });
const b = assigning("/api/items", []);
const c = looping("/api/items", []);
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
            if written.startswith("export function " + name):
                return (("helper.ts", number, len("export function ")),)
        return ()


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class UrlBuilderTests(unittest.TestCase):
    def test_the_builder_folds_to_the_path_under_an_unknown_prefix(self):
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
        # The prefix is set elsewhere: unknown, before the known path.
        self.assertEqual(found["a"], PLACEHOLDER + "/api/items")
        # A loop assigning another name: the returned one is the caller's.
        self.assertEqual(found["b"], "/api/items")
        # The returned name is assigned in a loop: not known.
        self.assertEqual(found["c"], PLACEHOLDER)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class PlainArgumentsTests(unittest.TestCase):
    def test_a_condition_on_a_parameter_given_a_plain_dict(self):
        """Callers in other modules give a helper's arguments as a plain
        ``{index: text}``; conditions on its parameters still read them."""
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        content = b"function f(rest) {\n  return rest ? '/a/' + rest : '/a';\n}\n"
        tree = make_parser("typescript", ".ts").parse(content)
        function = tree.root_node.named_children[0]
        start = content.index(b"rest ?")
        condition = tree.root_node.descendant_for_byte_range(start, start + 4)
        folder = Folder("typescript", tree.root_node, content)
        self.assertTrue(folder.with_arguments(function, {0: "tags"})._truthy(condition))
        # An argument the call leaves out is undefined.
        self.assertFalse(folder.with_arguments(function, {})._truthy(condition))
