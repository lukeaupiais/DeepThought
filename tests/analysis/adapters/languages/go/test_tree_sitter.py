"""Go writes of struct fields that do not name the field."""

import unittest

from deepthought.analysis.adapters.languages.go.tree_sitter import scan
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

SOURCE = b"""package x

type U V

var a = T{1, 2}
var b = K{F: 1}
var c = []W{{1}, {2}}
var d = map[string]pkg.Y{"a": {3}}
var e = &x.Addr
var f = Z{}

func g(p *P) { use(&p.Other) }
"""


class GoFieldWritesTests(unittest.TestCase):
    def test_writes_that_name_no_field(self):
        types, fields = set(), set()
        scan("internal/x/x.go", make_parser("go", "").parse(SOURCE), types, fields)
        self.assertEqual(types, {"T", "U", "V", "W", "Y"})
        self.assertEqual(fields, {"Addr", "Other"})

    def test_exported_fields_other_modules_can_write(self):
        source = b"package %s\n\ntype O struct {\n\tHook func()\n\tlocal func()\n}\n"
        for file, package, written in (
            ("pkg/o.go", b"pkg", {"Hook"}),
            ("internal/o.go", b"pkg", set()),
            ("cmd/o.go", b"main", set()),
        ):
            with self.subTest(file=file):
                types, fields = set(), set()
                scan(file, make_parser("go", "").parse(source % package), types, fields)
                self.assertEqual(fields, written)


if __name__ == "__main__":
    unittest.main()
