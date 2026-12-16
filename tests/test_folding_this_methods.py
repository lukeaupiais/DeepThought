"""URLs a class builds through its own methods (``this.route(id)``)."""

import importlib.util
import unittest

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

CLIENT = """
class Client {
  url = 'http://api';
  getBaseRoute() { return `${this.url}/api/v4`; }
  getChannelsRoute() { return `${this.getBaseRoute()}/channels`; }
  getChannelRoute(id: string) { return `${this.getChannelsRoute()}/${id}`; }
  route = (id) => `${this.getChannelRoute(id)}/members`;
  a(id) { return `${this.getChannelRoute(id)}/patch`; }
  b() { return this.getChannelRoute('town'); }
  c() { return this.route('x'); }
  d() { return this.overridden(); }
  e() { return this.longer(); }
  f() { return this.loop(); }
  g() { return this.held(); }
  h() { return this.early(); }
  loop() { return this.loop(); }
  overridden() { return '/a'; }
  longer() { const x = '/b'; return x; }
  held() { return '/d'; }
  early() { if (this.url) { return '/x'; } return '/y'; }
  reset() { this.held = () => '/e'; }
}
class Sub extends Client { overridden() { return '/c'; } }
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ThisMethodTests(unittest.TestCase):
    def test_methods_returning_one_expression_fold(self):
        from deepthought.analysis.tools.service_contracts.values.folding import (
            Folder,
            _returned,
        )
        from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        content = CLIENT.encode()
        tree = make_parser("typescript", ".ts").parse(content)
        folder = Folder("typescript", tree.root_node, content)
        found = {}
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            name = node.child_by_field_name("name")
            if (
                node.type == "method_definition"
                and name.end_byte - name.start_byte == 1
            ):
                body = _returned(node.child_by_field_name("body"))
                found[content[name.start_byte : name.end_byte].decode()] = (
                    folder.evaluate(body)
                )
            stack.extend(node.named_children)
        self.assertEqual(
            found,
            {
                # Methods calling methods, with the call's arguments for
                # their parameters (unknown text where not fixed).
                "a": f"http://api/api/v4/channels/{PLACEHOLDER}/patch",
                "b": "http://api/api/v4/channels/town",
                # A field holding an arrow function is a method too.
                "c": "http://api/api/v4/channels/x/members",
                # A same-file subclass declares the method again.
                "d": PLACEHOLDER,
                # A body's last statement, when it is its only return.
                "e": "/b",
                "f": PLACEHOLDER,
                "h": PLACEHOLDER,
                # Code assigns this.held.
                "g": PLACEHOLDER,
            },
        )


if __name__ == "__main__":
    unittest.main()
