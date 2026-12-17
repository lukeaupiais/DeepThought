"""What each call gives (``CallSite.passes``), and whether a call gives a
parameter or request field a plan statement names (``plan_statements.gives``)."""

import unittest

from deepthought.planning.statements import gives, rebuilt_without, when_absent
from deepthought.analysis.tools.tree_sitter.syntax import (
    extract,
    extract_call_sites,
    make_parser,
)


def passes(language, suffix, source):
    content = source.encode()
    tree = make_parser(language, suffix).parse(content)
    definitions = extract(tree, content, "r", "x" + suffix)
    return {
        (s.line, s.callee): s.passes
        for s in extract_call_sites(tree, content, "r", "x" + suffix, definitions)
    }


class PassesTests(unittest.TestCase):
    def test_typescript(self):
        found = passes(
            "typescript",
            ".ts",
            "function a(svc: any, q: any) {\n"
            "  svc.list({ query: { limit: 10 }, ...rest });\n"
            "  svc.list({});\n"
            "  const req = { query: q };\n"
            "  req.sorting = 1;\n"
            "  svc.granted(req);\n"
            "  svc.all(1, ...more);\n"
            "}\n",
        )
        self.assertEqual(
            found[(2, "svc.list")], ("0", "0.query", "0.query.limit", "0.*")
        )
        self.assertEqual(found[(3, "svc.list")], ("0",))
        self.assertEqual(found[(6, "svc.granted")], ("0", "0.query", "0.sorting"))
        self.assertEqual(found[(7, "svc.all")], ("0", "*"))

    def test_python(self):
        found = passes(
            "python",
            ".py",
            "def a(repo, q):\n"
            "    repo.page(q, limit=10, **extra)\n"
            "    repo.page(q)\n"
            "    d = {'limit': 5}\n"
            "    d['order'] = 1\n"
            "    repo.find(d)\n",
        )
        self.assertEqual(found[(2, "repo.page")], ("0", "limit=", "*"))
        self.assertEqual(found[(3, "repo.page")], ("0",))
        self.assertEqual(found[(6, "repo.find")], ("0", "0.limit", "0.order"))

    def test_go(self):
        found = passes(
            "go",
            ".go",
            "package x\n"
            "func a(c Client) {\n"
            "\tc.List(ctx, &pb.ListReq{Query: &pb.Query{Limit: 10}})\n"
            "\treq := &pb.ListReq{}\n"
            "\treq.Offset = 3\n"
            "\tc.List(ctx, req)\n"
            "\tc.Many(xs...)\n"
            "}\n",
        )
        self.assertEqual(found[(3, "c.List")], ("0", "1", "1.Query", "1.Query.Limit"))
        self.assertEqual(found[(6, "c.List")], ("0", "1", "1.Offset"))
        self.assertEqual(found[(7, "c.Many")], ("*",))

    def test_a_local_bound_twice_has_no_known_keys(self):
        found = passes(
            "javascript",
            ".js",
            "function a(c, x) { let r = {}; if (x) r = x; c.get(r); }\n",
        )
        self.assertEqual(found[(1, "c.get")], ("0",))


class GivesTests(unittest.TestCase):
    def test_keys_and_keywords(self):
        self.assertEqual(
            gives(("0", "0.query", "0.query.limit"), "query.limit"), "passes"
        )
        self.assertEqual(gives(("0", "0.query"), "limit"), "omits")
        self.assertEqual(gives(("0", "limit="), "limit"), "passes")

    def test_parameters_by_position(self):
        python = "def page(self, q, limit=None)"
        self.assertEqual(gives(("0", "1"), "limit", python, "Method"), "passes")
        self.assertEqual(gives(("0",), "limit", python, "Method"), "omits")
        go = "func (s *S) List(ctx context.Context, limit int)"
        self.assertEqual(gives(("0", "1"), "limit", go, "Method"), "passes")

    def test_unknown(self):
        self.assertIsNone(
            gives(("0", "*"), "limit", "function f(a, limit)", "Function")
        )
        self.assertIsNone(gives(("0", "0.*"), "limit"))
        self.assertIsNone(gives(None, "limit"))


if __name__ == "__main__":
    unittest.main()


class RebuiltWithoutTests(unittest.TestCase):
    def test_a_record_written_out_member_by_member_drops_a_new_member(self):
        members = {"id", "value", "operand", "target"}
        cases = [
            ("const f = all.map((x) => ({\n  id: x.id,\n  value: x.value,\n}));", True),
            ("const f = all.map((x) => ({ ...x, value: norm(x.value) }));", False),
            ("const f = { id: x.id, value: x.value, target: x.target };", False),
            ("f = Filter(id=x.id, value=x.value, operand=x.operand)", True),
            ("f = Filter(**x.dict(), value=1)", False),
            ('f = {"id": x["id"], "value": x["value"]}', True),
            ("f := Filter{id: x.id, value: x.value}", True),
            ("run(x)", False),
            ("const r = { id: x.id, value }", True),
        ]
        for text, dropped in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    rebuilt_without(text, "target", members), dropped, text
                )


class WhenAbsentTests(unittest.TestCase):
    def test_what_code_does_without_an_input(self):
        cases = [
            (
                "if (!isDefined(filter.target)) {\n  return turnLeaf(filter);\n}",
                "target",
                (1, "it returns turnLeaf(filter)"),
            ),
            (
                "for (const f of all) {\n  if (f.target === undefined) continue;\n}",
                "target",
                (2, "it skips to the next item"),
            ),
            (
                "const t = deps.resolve?.(id);",
                "resolve",
                (1, "the call to resolve is skipped"),
            ),
            ("const zone = opts.zone ?? 'UTC';", "zone", (1, "it falls back to 'UTC'")),
            (
                "lang: string;\nconst ok = lang && lang !== 'en';",
                "lang",
                (2, "what follows lang && is skipped"),
            ),
            (
                "def pick(required: bool = True):\n    return a if required else b\n",
                "required",
                (2, "it falls back to b"),
            ),
            (
                "import { type Field } from './f';\nlet a: Array<Field> = [];",
                "Field",
                None,
            ),
            (
                "import {\n  Field,\n} from './f';\nclass A {\n  f: Field;\n}",
                "Field",
                None,
            ),
            (
                "from x import limit\nrun(limit)",
                "limit",
                (2, "it uses limit with no check: run(limit)"),
            ),
            (
                "const tags = account?.tags?.length;",
                "account",
                (1, "account?.tags?.length gives nothing"),
            ),
            (
                "if (opts.v2) {\n  mount(v2);\n}",
                "v2",
                (1, "the branch at line 1 is skipped"),
            ),
            (
                "def f(a, strict=False):\n    if not strict:\n        return a\n",
                "strict",
                (2, "it returns a"),
            ),
            (
                "if x is None:\n    raise ValueError('x')\n",
                "x",
                (1, "it fails: raise ValueError('x')"),
            ),
            (
                "if o.Limit == nil {\n\treturn nil, errNoLimit\n}",
                "Limit",
                (1, "it returns nil, errNoLimit"),
            ),
            ("return a + b", "limit", None),
            (
                "x = deps.lookup(id)",
                "lookup",
                (1, "it uses lookup with no check: x = deps.lookup(id)"),
            ),
        ]
        for text, name, want in cases:
            with self.subTest(name=name, text=text):
                self.assertEqual(when_absent(text, name), want)
