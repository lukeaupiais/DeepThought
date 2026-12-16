"""The field a call's function is read from (``CallSite.callee_read``)."""

import unittest

from deepthought.analysis.tools.tree_sitter.syntax import _callee_read, make_parser
from deepthought.core.models import AnalysisResult

from test_calls import analyze

CALLS = {"call", "call_expression"}


def reads(language, source):
    tree = make_parser(language, "").parse(source)
    out, stack = [], [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in CALLS:
            out.append(_callee_read(node))
        stack.extend(reversed(node.children))
    return out


class CalleeReadTests(unittest.TestCase):
    def test_python(self):
        source = b"""class A:
    def run(self, x):
        for hook in self.hooks:
            hook(x)
        self.on_error(x)
        plain(x)
        for other in items:
            other(x)
"""
        self.assertEqual(
            reads("python", source), [(3, "hooks"), (5, "on_error"), None, None]
        )

    def test_typescript(self):
        source = b"""class A {
  run(x: number) {
    for (const hook of this.hooks) {
      hook(x);
    }
    this.opts.onError(x);
    const f = (hook: any) => hook(x);
  }
}
"""
        self.assertEqual(
            reads("typescript", source), [(3, "hooks"), (6, "onError"), None]
        )

    def test_go(self):
        source = b"""package main

func (s S) Handle(x int) int {
	for _, m := range s.mws {
		x = m(x)
	}
	s.opts.OnErr(nil)
	go func() { m(x) }()
	return x
}
"""
        self.assertEqual(reads("go", source), [(4, "mws"), (7, "OnErr"), None, None])

    def test_stored_with_the_call_site(self):
        result = analyze(
            {"app.py": "class A:\n    def run(self):\n        self.hook()\n"},
            "python",
        )
        (site,) = [c for c in result.call_sites if c.callee == "self.hook"]
        self.assertEqual(site.callee_read, (3, "hook"))
        self.assertEqual(AnalysisResult.from_json(result.to_json()), result)
        self.assertNotIn('"callee_read": null', result.to_json())


if __name__ == "__main__":
    unittest.main()
