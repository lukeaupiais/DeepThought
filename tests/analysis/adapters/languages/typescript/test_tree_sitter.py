"""TypeScript and JavaScript field writes the index does not record."""

import unittest

from deepthought.analysis.adapters.languages.typescript.tree_sitter import ANY, scan
from deepthought.analysis.tools.tree_sitter.syntax import make_parser


def scanned(source, language="typescript", suffix=".ts"):
    types, fields = set(), set()
    scan("a" + suffix, make_parser(language, suffix).parse(source), types, fields)
    return types, fields


class TypeScriptFieldWritesTests(unittest.TestCase):
    def test_only_private_fields_can_be_complete(self):
        types, fields = scanned(
            b"""interface Opts { hooks?: string[] }
class Server {
  hooks: string[] = [];
  private onClose?: () => void;
  private onOpen: (() => void) | null = null;
  private set = () => 1;
  #drop = undefined;
  #kept = 1;
  constructor(private readonly store: Store, plain: number) {}
}
"""
        )
        self.assertEqual(types, set())
        self.assertEqual(fields, {"hooks", "set", "#kept", "store"})

    def test_writes_without_a_name(self):
        types, fields = scanned(
            b"""class A {
  private x?: () => void;
  constructor(o: object) {
    Object.assign(this, o);
  }
}
class B {
  private y?: () => void;
  set(k: string) { this[k] = 1; }
}
const c = Object.assign({}, a, b);
Object.assign(d, { x, y: 1 });
"""
        )
        self.assertEqual(types, {"A", "B"})
        self.assertEqual(fields, {"x", "y"})
        self.assertIn(ANY, scanned(b"Object.assign(target, source);\n")[0])

    def test_javascript(self):
        types, fields = scanned(
            b"class A { #x = null; y; #z = 1; }\n", "javascript", ".js"
        )
        self.assertEqual(fields, {"y", "#z"})


if __name__ == "__main__":
    unittest.main()
