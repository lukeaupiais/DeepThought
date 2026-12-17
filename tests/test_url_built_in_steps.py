"""A URL that a client wrapper builds in several steps still folds to the
path its callers give: a helper that checks its input and reassigns its
variables and parameters before one ``return``, a conditional whose
branches both hold unknown parts, and a path template whose ``$name``
placeholders a function fills in."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.values.folding import (
    ALTERNATIVES,
    PLACEHOLDER,
    Folder,
    alternatives_fold,
    module_constants,
)

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

HELPER = """export function buildUrl(baseUrl: string, path: string, options: any) {
  if (path.includes("..")) {
    throw new Error("relative path");
  }
  let params: string;
  try {
    params = encode(options.query);
  } catch (err) {
    throw err;
  }
  let fullUrl = path.startsWith(baseUrl) ? path : baseUrl + path;
  fullUrl = withHost(fullUrl, options.host);
  if (params) {
    fullUrl += `?${params}`;
  }
  return fullUrl;
}
export function withHost(path: string, host?: string): string {
  if (host) {
    path = `${host}${path}`;
  }
  return path;
}
const placeholder = /\\$([\\w-]+)/g;
export function fill(path: string, values: any) {
  return path.replace(placeholder, (_, key) => values[key]);
}
export function early(path: string) {
  if (!path) {
    return "/";
  }
  let url = path;
  url = url + "/";
  return url;
}
"""
CALLER = """import { buildUrl, withHost, fill, early } from "./helper";
const a = buildUrl("/api/0", `/organizations/${slug}/details/`, {});
const b = withHost("/users/", host);
const c = fill("/organizations/$slug/runs/$id/", { slug, id });
const d = early("/x");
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
            prefix = "export function "
            if written.startswith(prefix + name + "("):
                return (("helper.ts", number, len(prefix)),)
        return ()


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class UrlBuiltInStepsTests(unittest.TestCase):
    def folded(self):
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
        with (
            module_constants(dict.fromkeys(returns.file_of_contents(), returns)),
            alternatives_fold(),
        ):
            folder = Folder("typescript", tree.root_node, content)
            for statement in tree.root_node.named_children[1:]:
                declarator = statement.named_children[0]
                found[declarator.child_by_field_name("name").text.decode()] = set(
                    folder.evaluate(declarator.child_by_field_name("value")).split(
                        ALTERNATIVES
                    )
                )
        return found

    def test_a_helper_building_the_url_in_steps_folds(self):
        found = self.folded()
        u = PLACEHOLDER
        # The base is joined in front of a path lacking it, and a host may
        # be put in front of that; the query is not part of the path.
        self.assertIn(f"/api/0/organizations/{u}/details/", found["a"])
        self.assertIn(f"{u}/api/0/organizations/{u}/details/", found["a"])
        # A parameter written again in a branch: what the call passed, or
        # what the branch writes.
        self.assertEqual(found["b"], {"/users/", f"{u}/users/"})

    def test_placeholders_a_function_fills_in_are_unknown_text(self):
        u = PLACEHOLDER
        self.assertEqual(self.folded()["c"], {f"/organizations/{u}/runs/{u}/"})

    def test_an_early_return_is_one_of_the_texts(self):
        # Two returns: the value is either, not the last one alone.
        self.assertEqual(self.folded()["d"], {"/x/", "/"})


if __name__ == "__main__":
    unittest.main()
