"""The values a JavaScript/TypeScript route handler sends through the reply
object its router library gives it (routes.script_replies)."""

import importlib.util
import unittest

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

SOURCE = b"""
const a = async (c) => { const t = await get(); return c.json(t, 200); };
const b = (ctx, next) => { ctx.body = { items }; other.body = x; };
const d = (req, res) => {
  res.status(201).json(created);
  [1].forEach((res) => res.json(shadowed));
  res.send();
};
const e = c => c.json(single);
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ReplyPayloadTests(unittest.TestCase):
    def handlers(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(SOURCE)
        found = []
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            value = (
                node.child_by_field_name("value")
                if node.type == "variable_declarator"
                else None
            )
            if value is not None and value.type == "arrow_function":
                found.append(value)
            stack.extend(node.named_children)
        # The handlers, not the callback inside one.
        return [
            n
            for n in sorted(found, key=lambda n: n.start_byte)
            if n.parent.parent.parent.type == "program"
        ]

    def sent(self, handler, framework):
        from deepthought.analysis.tools.service_contracts.routes.script_replies import (
            reply_payloads,
        )

        return [
            SOURCE[start:end].decode()
            for _, start, end, _ in reply_payloads(handler, framework, SOURCE)
        ]

    def test_each_librarys_reply_object(self):
        a, b, d, e = self.handlers()
        self.assertEqual(self.sent(a, "hono"), ["t"])
        self.assertEqual(self.sent(b, "koa-router"), ["{ items }"])
        # Through a chain on the reply object; not a parameter of the same
        # name of another function, nor a call without a body.
        self.assertEqual(self.sent(d, "express"), ["created"])
        self.assertEqual(self.sent(e, "hono"), ["single"])
        # Which parameter holds the reply object is the library's.
        self.assertEqual(self.sent(a, "express"), [])
        self.assertEqual(self.sent(a, "unknown-router"), [])
