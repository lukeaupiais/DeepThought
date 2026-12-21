"""Function literals named by where they are written (syntax.function_literal)."""

import importlib.util
import unittest

from deepthought.analysis.tools.scip.indexers import LANGUAGE_SUFFIXES
from deepthought.analysis.tools.tree_sitter.syntax import (
    extract,
    extract_call_sites,
    make_parser,
    parse_source,
)

GRAMMARS = all(
    importlib.util.find_spec(m)
    for m in (
        "tree_sitter",
        "tree_sitter_go",
        "tree_sitter_javascript",
        "tree_sitter_typescript",
        "tree_sitter_python",
    )
)

GO = b"""package a
func TestX(t *testing.T) {
	t.Run("rejects expired", func(t *testing.T) { check(1) })
	r.HandleFunc("/users", func(w http.ResponseWriter, r *http.Request) { load() })
	go func() { work() }()
	t.Run(name, func(t *testing.T) { check(2) })
	t.Run("a\\tb", func(t *testing.T) { check(3) })
}
func (s *Server) Auth() gin.HandlerFunc {
	return func(c *gin.Context) { s.verify(c) }
}
"""
JS = b"""app.get("/users/:id", async (req, res) => { res.json(await svc.find(req.params.id)) });
router.route("/x").post("/y", function (req, res) { save() });
describe("thing", () => { it("works", () => { run() }) });
items.forEach((x) => use(x));
const mw = (opts) => (req, res, next) => { check(opts) };
function make() { return function () { inner() } }
bus.on(`saved`, () => notify());
bus.on(`saved ${x}`, () => notify());
class Repo { cte() { return this.db.with("asset", (qb) => qb.selectFrom("asset")) } }
"""
PY = b"""def setup(app):
    app.add_url_rule("/x", view_func=lambda: render())
    signal.connect("saved", lambda s: notify(s))
    signal.connect(f"saved{x}", lambda s: notify(s))
    return lambda: go()
"""


def facts(name, source):
    suffix = "." + name.rsplit(".", 1)[1]
    language = LANGUAGE_SUFFIXES[suffix]
    tree = parse_source(make_parser(language, suffix), language, suffix, source)
    definitions = extract(tree, source, "r", name)
    sites = extract_call_sites(tree, source, "r", name, definitions)
    symbols = {d.id: d.symbol for d in definitions}
    return (
        [(d.kind, d.symbol, d.line, d.function_value) for d in definitions],
        {(s.callee, s.line): symbols.get(s.caller_id) for s in sites},
    )


@unittest.skipUnless(GRAMMARS, "tree-sitter grammars required")
class FunctionLiteralTests(unittest.TestCase):
    def test_go(self):
        definitions, callers = facts("a_test.go", GO)
        self.assertEqual(
            definitions,
            [
                ("Function", "TestX", 2, None),
                ("Function", 'TestX.t.Run("rejects expired")', 3, True),
                ("Function", 'TestX.r.HandleFunc("/users")', 4, True),
                ("Method", "Server.Auth", 9, None),
                ("Function", "Server.Auth.(returned)", 10, True),
            ],
        )
        self.assertEqual(callers[("check", 3)], 'TestX.t.Run("rejects expired")')
        self.assertEqual(callers[("load", 4)], 'TestX.r.HandleFunc("/users")')
        # The call that is handed the literal belongs to the code around it.
        self.assertEqual(callers[("t.Run", 3)], "TestX")
        # Without a string written out whole, the literal stays inside.
        self.assertEqual(callers[("work", 5)], "TestX")
        self.assertEqual(callers[("check", 6)], "TestX")
        self.assertEqual(callers[("check", 7)], "TestX")
        self.assertEqual(callers[("s.verify", 10)], "Server.Auth.(returned)")

    def test_javascript(self):
        definitions, callers = facts("a.js", JS)
        self.assertEqual(
            definitions,
            [
                ("Function", 'app.get("/users/:id")', 1, True),
                ("Function", 'post("/y")', 2, True),
                ("TestSuite", 'describe("thing")', 3, None),
                ("Test", 'describe("thing").it("works")', 3, None),
                ("Function", "mw", 5, None),
                ("Function", "mw.(returned)", 5, True),
                ("Function", "make", 6, None),
                ("Function", "make.(returned)", 6, True),
                ("Function", 'bus.on("saved")', 7, True),
                ("Class", "Repo", 9, None),
                ("Method", "Repo.cte", 9, None),
                ("Function", 'Repo.cte.db.with("asset")', 9, True),
            ],
        )
        self.assertEqual(callers[("svc.find", 1)], 'app.get("/users/:id")')
        self.assertIsNone(callers[("app.get", 1)])
        self.assertEqual(callers[("run", 3)], 'describe("thing").it("works")')
        self.assertIsNone(callers[("use", 4)])
        self.assertEqual(callers[("check", 5)], "mw.(returned)")
        self.assertIsNone(callers[("notify", 8)])

    def test_typescript_reads_the_same(self):
        definitions, _ = facts("a.ts", JS)
        self.assertEqual(
            [d for d in definitions if d[3]],
            [d for d in facts("a.js", JS)[0] if d[3]],
        )

    def test_python(self):
        definitions, callers = facts("a.py", PY)
        self.assertEqual(
            definitions,
            [
                ("Function", "setup", 1, None),
                ("Function", 'setup.signal.connect("saved")', 3, True),
                ("Function", "setup.(returned)", 5, True),
            ],
        )
        # A keyword argument is not after a string argument's position.
        self.assertEqual(callers[("render", 2)], "setup")
        self.assertEqual(callers[("notify", 3)], 'setup.signal.connect("saved")')
        # An f-string with a substitution is not written out.
        self.assertEqual(callers[("notify", 4)], "setup")
        self.assertEqual(callers[("go", 5)], "setup.(returned)")


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(GRAMMARS, "tree-sitter grammars required")
class FunctionLiteralGraphTests(unittest.TestCase):
    def test_the_code_around_a_literal_holds_it_as_a_value(self):
        import asyncio
        from pathlib import Path
        import tempfile

        from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool

        with tempfile.TemporaryDirectory() as root:
            Path(root, "a.js").write_text(
                "function helper() {}\n"
                'app.get("/x", (req, res) => { helper() });\n'
                "export function setup() { return () => helper() }\n"
            )
            output = asyncio.run(
                TreeSitterTool(root).analyze("r", languages=["javascript"])
            )
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2]
                if "Symbol" in r.source_labels
                else "file",
                r.target_match["qualified_name"].split("::")[2],
                r.properties["line"],
                r.properties["evidence_type"],
            )
            for r in output.relationships
            if r.properties.get("rule_id") == "tree-sitter.function-literal-value"
        )
        self.assertEqual(
            edges,
            [
                ("file", 'app.get("/x")', 2, "resolved"),
                ("setup", "setup.(returned)", 3, "resolved"),
            ],
        )
        self.assertTrue(
            all(
                r.type == "REFERENCES_FUNCTION"
                for r in output.relationships
                if r.properties.get("rule_id") == "tree-sitter.function-literal-value"
            )
        )
        callers = {
            (
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].split("::")[2],
            )
            for r in output.relationships
            if r.type == "CALLS"
        }
        self.assertIn(('app.get("/x")', "helper"), callers)
        self.assertIn(("setup.(returned)", "helper"), callers)

    def test_values_made_from_function_literals(self):
        source = b"""export const sel = createSelector(getCards, (cards) => cards.filter(pick));
const handler = wrap(async (req, res) => { save() });
const store = create((set) => ({ add: () => set(add()) }));
const count = compute(items);
function outer() { const inner = wrap(() => { local() }); }
"""
        for name in ("a.js", "a.ts"):
            definitions, callers = facts(name, source)
            made = [
                d[:3]
                for d in definitions
                if d[1] in ("sel", "handler", "store", "count", "inner")
            ]
            self.assertEqual(
                made,
                [
                    ("Function", "sel", 1),
                    ("Function", "handler", 2),
                    ("Function", "store", 3),
                ],
            )
            # The literal's code belongs to the value it makes.
            self.assertEqual(callers[("cards.filter", 1)], "sel")
            self.assertEqual(callers[("save", 2)], "handler")
            self.assertEqual(callers[("set", 3)], "store")
            # Inside a function body the value stays part of that function.
            self.assertEqual(callers[("local", 5)], "outer")
