"""How a caller uses a call's result, read from the syntax tree alone."""

import unittest

from deepthought.analysis.tools.tree_sitter import result_use as ru
from deepthought.analysis.tools.tree_sitter.result_use import result_use

PY = """def a():
    return helper()

def b():
    x = helper() + 1
    return x

def c():
    helper()
"""

TS = """function a() { return helper(); }
const b = () => helper();
function c() { const x = helper(); return x + 1; }
function d() { helper(); }
"""

GO = """package p

func a() int { return helper() }
func b() int { x := helper(); return x + 1 }
func c() { helper() }
func d() { _ = helper() }
"""


class ResultUseTests(unittest.TestCase):
    def check(self, path, code, expected):
        got = {line: result_use(path, code, 1, [line], {"helper"}) for line in expected}
        self.assertEqual(got, expected)

    def test_python(self):
        self.check("m.py", PY, {2: "returns", 5: "uses", 9: "ignores"})

    def test_typescript(self):
        self.check("m.ts", TS, {1: "returns", 2: "returns", 3: "uses", 4: "ignores"})

    def test_go(self):
        self.check("m.go", GO, {3: "returns", 4: "uses", 5: "ignores", 6: "ignores"})

    def test_an_argument_is_not_the_call(self):
        code = "def a():\n    return other(helper)\n"
        self.assertIsNone(result_use("m.py", code, 1, [2], {"helper"}))

    def test_a_go_result_held_beside_an_error_decides_a_branch(self):
        code = (
            "func f() error {\n"
            "\tok, err := check(id)\n"
            "\tif !ok {\n"
            "\t\treturn err\n"
            "\t}\n"
            "\treturn other()\n"
            "}\n"
        )
        names = ["check", "other"]
        self.assertTrue(ru.tests_result("m.go", code, 1, [2], names))
        # Only the trailing error is tested: no branch on the answer, and
        # the later line is still read.
        code = (
            "func f() {\n"
            "\tv, err := check(id)\n"
            "\tif err != nil {\n"
            "\t\treturn\n"
            "\t}\n"
            "\tother(v)\n"
            "}\n"
        )
        self.assertFalse(ru.tests_result("m.go", code, 1, [2, 6], names))

    def test_a_tested_error_is_no_answer_but_a_failure_of_its_own_is(self):
        # Callers that only test whether the call failed (err != nil, is
        # None, === null) decide nothing on its answer: any call that can
        # fail is tested so.
        code = (
            "func f() error {\n"
            "\tif err := record(ctx, x); err != nil {\n"
            "\t\treturn err\n"
            "\t}\n"
            "\treturn nil\n"
            "}\n"
        )
        self.assertFalse(ru.tests_result("m.go", code, 1, [2], ["record"]))
        code = "def f(u):\n    r = find(u)\n    if r is None:\n        return\n"
        self.assertFalse(ru.tests_result("m.py", code, 1, [2], ["find"]))
        code = "def f(u):\n    if not can_view(u):\n        raise Denied()\n"
        self.assertTrue(ru.tests_result("m.py", code, 1, [2], ["can_view"]))

    def test_a_method_is_found_by_its_member_name_at_the_call(self):
        # A method is stored as Type.member; its callers call it through a
        # value, so the member name is what the call site writes.
        code = (
            "func (a *App) f() error {\n"
            "\tif !a.HasPermission(ctx, id) {\n"
            "\t\treturn errDenied\n"
            "\t}\n"
            "\treturn nil\n"
            "}\n"
        )
        self.assertTrue(ru.tests_result("m.go", code, 1, [2], ["App.HasPermission"]))
        code = "def f(self, u):\n    if not self.bucket.allow(u):\n        raise Denied()\n"
        self.assertTrue(ru.tests_result("m.py", code, 1, [2], ["Bucket.allow"]))

    def test_with_stops_only_a_branch_that_fails_counts(self):
        # A check's "no" stops the caller with a failure; a flag or a
        # validity test that only picks what to do next does not.
        denied = (
            "func f() (*Post, error) {\n"
            "\tif !a.CanRead(s, id) {\n"
            "\t\treturn nil, errForbidden\n"
            "\t}\n"
            "\treturn load(id), nil\n"
            "}\n"
        )
        self.assertTrue(
            ru.tests_result("m.go", denied, 1, [2], ["CanRead"], stops=True)
        )
        picks = "def f(addr):\n    if not valid_ip(addr):\n        addr = addr.split(':')[0]\n    return addr\n"
        self.assertTrue(ru.tests_result("m.py", picks, 1, [2], ["valid_ip"]))
        self.assertFalse(
            ru.tests_result("m.py", picks, 1, [2], ["valid_ip"], stops=True)
        )
        early = "function f(u) {\n  if (!enabled(u)) return;\n  send(u);\n}\n"
        self.assertFalse(
            ru.tests_result("m.js", early, 1, [2], ["enabled"], stops=True)
        )
        thrown = "function f(u) {\n  const ok = allowed(u);\n  if (!ok) throw new Denied();\n}\n"
        self.assertTrue(
            ru.tests_result("m.js", thrown, 1, [2], ["allowed"], stops=True)
        )

    def test_a_failure_test_counts_when_asked_for(self):
        # A caller of code that passes on a check's denial as its failure
        # decides on that failure: asked with ``failures``, it counts.
        code = (
            "func f() error {\n"
            "\tpost, err := getIfAuthorized(ctx, id)\n"
            "\tif err != nil {\n"
            "\t\treturn err\n"
            "\t}\n"
            "\treturn send(post)\n"
            "}\n"
        )
        self.assertFalse(ru.tests_result("m.go", code, 1, [2], ["getIfAuthorized"]))
        self.assertTrue(
            ru.tests_result("m.go", code, 1, [2], ["getIfAuthorized"], failures=True)
        )
        code = "function f(id) {\n  if (load(id) === null) return;\n}\n"
        self.assertTrue(ru.tests_result("m.js", code, 1, [2], ["load"], failures=True))


if __name__ == "__main__":
    unittest.main()


class DecidesTests(unittest.TestCase):
    """``CALLS.decides``: what a caller's branches do with a call's value,
    the same in Go, Python, TypeScript and JavaScript."""

    def decided(self, path, source):
        from deepthought.analysis.tools.tree_sitter.result_use import (
            _is_call,
            _tree,
            _walk_nodes,
            decides,
        )

        tree, content = _tree(path, source)
        cache, out = {}, {}
        for node in _walk_nodes(tree.root_node):
            if _is_call(node):
                callee = node.child_by_field_name("function")
                name = content[callee.start_byte : callee.end_byte].decode()
                out[name.rsplit(".", 1)[-1]] = decides(
                    node, content, go=path.endswith(".go"), cache=cache
                )
        return out

    def test_go(self):
        got = self.decided(
            "h.go",
            "package h\n"
            "func H(c *C) {\n"
            "\tif !c.allowed(id) {\n\t\tc.deny()\n\t\treturn\n\t}\n"
            "\tp, err := c.load(id)\n\tif err != nil {\n\t\treturn\n\t}\n"
            "\tok := c.flag()\n\tif ok {\n\t\tc.write(p)\n\t}\n"
            "\tc.log(p)\n}\n",
        )
        self.assertEqual(got["allowed"], "answer:stops")
        self.assertEqual(got["load"], "failure:stops")
        self.assertEqual(got["flag"], "answer")
        self.assertIsNone(got["log"])
        self.assertIsNone(got["deny"])

    def test_python(self):
        got = self.decided(
            "v.py",
            "def view(r):\n"
            "    if not has_perm(r.user):\n        raise Denied()\n"
            "    item = get_item(r)\n    if item is None:\n        return None\n"
            "    if feature():\n        do()\n"
            "    record(item)\n",
        )
        self.assertEqual(got["has_perm"], "answer:stops")
        self.assertEqual(got["get_item"], "failure:stops")
        self.assertEqual(got["feature"], "answer")
        self.assertIsNone(got["record"])

    def test_typescript_and_javascript(self):
        source = (
            "function f(u) {\n"
            "  const ok = canRead(u);\n  if (!ok) { throw new Error('no'); }\n"
            "  const r = load(u);\n  if (r === null) { return; }\n"
            "  send(r);\n}\n"
        )
        for path in ("f.ts", "f.js"):
            got = self.decided(path, source)
            self.assertEqual(got["canRead"], "answer:stops", path)
            self.assertEqual(got["load"], "failure:stops", path)
            self.assertIsNone(got["send"], path)

    def test_a_test_inside_a_function_written_in_the_body_is_its_own(self):
        got = self.decided(
            "g.ts",
            "function f(u) {\n  const ok = check(u);\n"
            "  items.forEach((x) => { if (ok) { return; } });\n}\n",
        )
        # The callback's own return does not leave f.
        self.assertEqual(got["check"], "answer")


class ValueFlowTests(unittest.TestCase):
    """What reaches a caller of a changed call, per channel: its answer and
    its failure, followed through the names the caller keeps them in."""

    def flow(self, path, code, line, signature=None):
        got = ru.value_flow(path, code, 1, [line], {"helper"}, signature)
        return got and (got["answer"], got["failure"])

    def test_reads_of_other_members_of_the_answer_do_not_see_a_changed_one(self):
        # The same caller in each focus language: it keeps the answer in a
        # name and reads one member. Changing "total" leaves it alone;
        # changing "items" reaches it.
        callers = {
            "m.py": "def a():\n    r = helper()\n    return len(r.items)\n",
            "m.js": "function a() {\n  const r = helper();\n  return r.items.length;\n}\n",
            "m.ts": "function a(): number {\n  const r = helper();\n  return r.items.length;\n}\n",
            "m.go": "func a() int {\n\tr := helper()\n\treturn len(r.Items)\n}\n",
        }
        for path, code in callers.items():
            items = "Items" if path.endswith(".go") else "items"
            got = ru.value_flow(path, code, 1, [2], {"helper"}, None, part="total")
            self.assertEqual(got["answer"], "none", path)
            self.assertTrue(got["members"], path)
            got = ru.value_flow(path, code, 1, [2], {"helper"}, None, part=items)
            self.assertEqual(got["answer"], "read", path)
            # A dotted path names its first member too.
            got = ru.value_flow(
                path, code, 1, [2], {"helper"}, None, part=f"{items}.total"
            )
            self.assertEqual(got["answer"], "read", path)

    def test_the_whole_answer_or_a_method_on_it_is_still_a_read(self):
        cases = {
            # Handed on whole, compared, or a method called on it.
            "m.py": "def a():\n    r = helper()\n    send(r)\n    r.save()\n",
            "m.ts": "function a() {\n  const r = helper();\n  r.save();\n}\n",
            "m.js": "function a() {\n  const r = helper();\n  if (r) { go(); }\n}\n",
        }
        for path, code in cases.items():
            got = ru.value_flow(path, code, 1, [2], {"helper"}, None, part="total")
            self.assertEqual(got["answer"], "read", path)

    def test_go_answer_and_failure_handed_back_through_names(self):
        code = (
            "func a() (int, error) {\n"
            "\tx, err := helper()\n"
            "\tif err != nil {\n"
            "\t\treturn 0, err\n"
            "\t}\n"
            "\treturn x, nil\n"
            "}\n"
        )
        sig = "func helper() (int, error)"
        self.assertEqual(self.flow("m.go", code, 2, sig), ("handed", "handed"))
        got = ru.value_flow("m.go", code, 1, [2], {"helper"}, sig)
        self.assertFalse(got["direct"])

    def test_go_failure_tested_with_a_branch_of_its_own_is_read(self):
        # The failure is replaced (return 0), wrapped, or logged: read.
        for branch in ("return 0", 'return 0, fmt.Errorf("w: %w", err)', "log(err)"):
            code = (
                "func a() (int, error) {\n"
                "\tx, err := helper()\n"
                "\tif err != nil {\n"
                f"\t\t{branch}\n"
                "\t}\n"
                "\treturn x, nil\n"
                "}\n"
            )
            self.assertEqual(
                self.flow("m.go", code, 2, "func helper() (int, error)"),
                ("handed", "read"),
                branch,
            )

    def test_go_answer_discarded_and_failure_only_tested(self):
        code = (
            "func c() {\n"
            "\t_, err := helper()\n"
            "\tif err != nil {\n"
            "\t\tlog(err)\n"
            "\t}\n"
            "}\n"
        )
        self.assertEqual(
            self.flow("m.go", code, 2, "func helper() (int, error)"), ("none", "read")
        )
        # A call returning only error answers nothing but its failure.
        code = (
            "func b() error {\n"
            "\tif err := helper(); err != nil {\n"
            "\t\treturn err\n"
            "\t}\n"
            "\treturn nil\n"
            "}\n"
        )
        got = ru.value_flow("m.go", code, 1, [2], {"helper"}, "func helper() error")
        self.assertEqual((got["answer"], got["failure"]), ("none", "handed"))
        self.assertFalse(got["answers"])

    def test_typescript_and_python_names_and_try(self):
        ts = (
            "async function a() { const x = await helper(); return x; }\n"
            "async function b() { const x = await helper(); }\n"
            "async function c() { const x = await helper(); return { x }; }\n"
            "async function d() { try { await helper(); } catch (e) { return null; } }\n"
        )
        rows = {1: ("handed", "handed"), 2: ("none", "handed"), 3: ("read", "handed")}
        for line, want in rows.items():
            own = ts.split("\n")[line - 1]
            self.assertEqual(self.flow("m.ts", own, 1), want, line)
        own = ts.split("\n")[3]
        self.assertEqual(self.flow("m.ts", own, 1), ("none", "read"))
        py = "def a():\n    x = helper()\n    x = 2\n    return x\n"
        self.assertEqual(self.flow("m.py", py, 2), ("read", "handed"))

    def test_a_return_inside_a_callback_is_no_hand_back(self):
        # The callback's return goes to whoever runs it, not to the
        # declaration's callers.
        code = (
            "func (d *B) Delete(ctx context.Context) error {\n"
            "\treturn d.tx(ctx, func() error {\n"
            "\t\treturn helper()\n"
            "\t})\n"
            "}\n"
        )
        self.assertEqual(
            self.flow("m.go", code, 3, "func helper() error"), ("read", "read")
        )
        js = "function f(app) {\n  app.get('/', () => helper());\n}\n"
        self.assertEqual(self.flow("m.js", js, 2), ("read", "read"))

    def test_go_headers(self):
        self.assertEqual(
            ru._go_results(
                "func (d *B) R(ctx context.Context, n string) (proto.Repository, error)"
            ),
            ["proto.Repository", "error"],
        )
        self.assertEqual(
            ru._go_results("func F[T any](a T) (x int, err error)"), ["int", "error"]
        )
        self.assertEqual(ru._go_results("func F()"), [])
        self.assertIsNone(ru._go_results("def f(a)"))


class ChangedChannelTests(unittest.TestCase):
    """Which of a call a behaviour step changes, by its statements."""

    def test_channels(self):
        from deepthought.planning.loop import _changed_channels as ch

        # Nothing said: what it returns (in Go, the failure beside it too).
        self.assertEqual(ch([], False, True), {"answer"})
        self.assertEqual(ch([], True, True), {"answer", "failure"})
        # A changed answer leaves whether it fails as it is.
        self.assertEqual(ch(["range"], True, True), {"answer"})
        self.assertEqual(ch(["input"], False, True), {"answer"})
        # A changed check changes both: a refusal can be an answer too.
        self.assertEqual(ch(["failure"], False, True), {"answer", "failure"})
        # A call that answers nothing but its failure changes there.
        self.assertEqual(ch(["range"], True, False), {"failure"})
        # Every other user: as with nothing said.
        self.assertEqual(ch(["every"], True, True), {"answer", "failure"})


class ClassMemberTextTests(unittest.TestCase):
    """A TypeScript or JavaScript method's own text is a class member, not
    a program: it is read as one, with its rows where they were."""

    # A destructured parameter with its type written out: no program
    # starts like this, and read as one the grammar loses the body.
    METHOD = (
        "public async save({\n"
        "  ids,\n"
        "  owner\n"
        "}: {\n"
        "  ids: string[];\n"
        "  owner: string;\n"
        "}) {\n"
        "  if (ids.length > 10) {\n"
        "    throw new Error('too many');\n"
        "  }\n"
        "  const ok = await this.allowed(ids);\n"
        "  if (!ok) {\n"
        "    return null;\n"
        "  }\n"
        "}"
    )

    def test_a_method_that_throws_on_its_input_stops_its_caller(self):
        self.assertTrue(ru.stops_its_caller("a.ts", self.METHOD))
        self.assertTrue(
            ru.stops_its_caller(
                "a.js",
                "async save(ids) {\n  if (ids.length > 10) {\n"
                "    throw new Error('too many');\n  }\n}",
            )
        )

    def test_a_method_branching_on_a_call_tests_its_result_at_its_row(self):
        self.assertTrue(ru.tests_result("a.ts", self.METHOD, 1, [11], ["allowed"]))
        self.assertFalse(ru.tests_result("a.ts", self.METHOD, 1, [8], ["allowed"]))

    def test_a_whole_program_is_read_as_it_is(self):
        tree, content = ru._tree("a.ts", "class A { m() {} }\n")
        self.assertEqual(content, b"class A { m() {} }\n")
        self.assertFalse(tree.root_node.has_error)


class GoErrorRefusalTests(unittest.TestCase):
    """Go code refuses by returning an error: one it builds or one declared
    elsewhere, on a condition about what it was given, stops its caller as
    a throw would; an error a call handed back, or a lookup that found
    nothing, does not decide anything."""

    def stops(self, code):
        return ru.stops_its_caller("a.go", code)

    def test_an_error_built_on_a_condition_stops_the_caller(self):
        self.assertTrue(
            self.stops(
                "func (p *P) IsValid() error {\n"
                '\tif strings.TrimSpace(p.URL) == "" {\n'
                '\t\treturn fmt.Errorf("url is empty")\n'
                "\t}\n\treturn nil\n}"
            )
        )

    def test_a_declared_error_value_stops_the_caller(self):
        self.assertTrue(
            self.stops(
                "func Limit(n int) (int, error) {\n\tif n > 10 {\n"
                "\t\treturn 0, ErrTooMany\n\t}\n\treturn n, nil\n}"
            )
        )

    def test_passing_a_failure_on_decides_nothing(self):
        for back in ("err", 'fmt.Errorf("get: %w", err)'):
            self.assertFalse(
                self.stops(
                    "func Load(id int) (*R, error) {\n\tr, err := db.Get(id)\n"
                    f"\tif err != nil {{\n\t\treturn nil, {back}\n\t}}\n"
                    "\treturn r, nil\n}"
                )
            )

    def test_returning_what_the_branch_tested_decides_nothing(self):
        self.assertFalse(
            self.stops(
                "func List() ([]R, error) {\n\tout := []R{}\n"
                "\terr := db.Select(&out)\n"
                "\tif err != nil && err != sql.ErrNoRows {\n"
                "\t\treturn nil, errors.WithStack(err)\n\t}\n"
                "\treturn out, nil\n}"
            )
        )

    def test_code_that_never_returns_nil_hands_back_what_calls_give(self):
        self.assertFalse(
            self.stops(
                "func Get(c *Context) error {\n"
                '\tif c.Param("minimal") == "true" {\n'
                "\t\treturn c.JSON(200, empty)\n\t}\n"
                "\treturn c.JSON(200, all)\n}"
            )
        )

    def test_a_lookup_that_found_nothing_decides_nothing(self):
        self.assertFalse(
            self.stops(
                "func Load(id int) (*R, error) {\n\tr := cache[id]\n"
                '\tif r == nil {\n\t\treturn nil, errors.New("not found")\n'
                "\t}\n\treturn r, nil\n}"
            )
        )
        self.assertFalse(
            self.stops(
                "func Load(id int) (R, error) {\n\tvar rs []R\n"
                "\tdb.Select(&rs, id)\n"
                '\tif len(rs) == 0 {\n\t\treturn R{}, errors.New("not found")\n'
                "\t}\n\treturn rs[0], nil\n}"
            )
        )

    def test_a_function_without_an_error_result_returns_values(self):
        self.assertFalse(
            self.stops(
                "func F(n int) int {\n\tif n > 1 {\n\t\treturn g(n)\n\t}\n\treturn 0\n}"
            )
        )


class RefusalConditionsTests(unittest.TestCase):
    """When a check refuses its caller, as the tests of the ifs each
    refusal sits in, read the same way in every grammar."""

    def test_go_returns_of_an_error_name_their_ifs_outermost_first(self):
        code = (
            "func (b *Block) validate() error {\n"
            '\tif b.ID == "" {\n'
            "\t\treturn ErrNoID\n"
            "\t}\n"
            '\tif id, ok := b.Fields["file"].(string); ok && id != "" {\n'
            "\t\tif err := CheckID(id); err != nil {\n"
            "\t\t\treturn err\n"
            "\t\t}\n"
            "\t}\n"
            "\treturn nil\n"
            "}"
        )
        self.assertEqual(
            ru.refusal_conditions("a.go", code),
            [
                'b.ID == ""',
                'id, ok := b.Fields["file"].(string); ok && id != "" > '
                "err := CheckID(id); err != nil",
            ],
        )

    def test_python_raises_else_branches_and_assertions(self):
        code = (
            "    def check(self, x):\n"
            "        if not x.id:\n"
            "            raise ValueError('id')\n"
            "        if x.kind == 'a':\n"
            "            pass\n"
            "        else:\n"
            "            raise ValueError('kind')\n"
            "        assert x.size < 10\n"
        )
        self.assertEqual(
            ru.refusal_conditions("a.py", code),
            ["not x.id", "not (x.kind == 'a')", "x.size < 10"],
        )

    def test_typescript_and_javascript_throws(self):
        self.assertEqual(
            ru.refusal_conditions(
                "a.ts",
                "  validate(x: Foo) {\n"
                "    if (!isValid(x.fileId)) { throw new Error('bad') }\n"
                "    throw new Error('always')\n"
                "  }",
            ),
            ["!isValid(x.fileId)"],
        )
        self.assertEqual(
            ru.refusal_conditions(
                "a.js", "function f(a) { if (a.b) { if (a.c > 2) throw new E() } }"
            ),
            ["a.b > a.c > 2"],
        )

    def test_a_declaration_is_found_by_name_in_a_file(self):
        method = "func (b *Block) validate() error {\n\treturn nil\n}"
        text = "package m\n\n" + method + "\n\nfunc other() error { return nil }\n"
        self.assertEqual(
            ru.declaration_text("a.go", text, "Block.validate", method), method
        )
        self.assertEqual(
            ru.declaration_text(
                "a.ts",
                "class A {\n  run() { return 1 }\n}\nconst g = (y) => { if (y) throw 2 }\n",
                "g",
            ),
            "const g = (y) => { if (y) throw 2 }",
        )
        self.assertEqual(
            ru.declaration_text(
                "a.py", "class A:\n    def check(self):\n        raise X\n", "A.check"
            ),
            "    def check(self):\n        raise X",
        )
        self.assertIsNone(ru.declaration_text("a.py", "x = 1\n", "check"))


class LookupTests(unittest.TestCase):
    """Code that looks stored data up refuses when it has nothing to look
    up by, and tells its callers whether it found anything: neither is a
    decision on the value it was given, in any of the languages."""

    def test_a_lookup_refusing_when_no_key_is_given_decides_nothing(self):
        go = (
            "func (d *DB) Get(id int, url string) (R, bool, error) {\n"
            "\tif id != 0 {\n\t\tq = q.Where(id)\n"
            '\t} else if url != "" {\n\t\tq = q.Where(url)\n'
            "\t} else {\n"
            '\t\treturn R{}, false, fmt.Errorf("id or url is required")\n'
            "\t}\n\treturn r, true, nil\n}"
        )
        self.assertTrue(ru.stops_its_caller("a.go", go))
        self.assertFalse(ru.stops_its_caller("a.go", go, lookup=True))
        py = (
            "def get(slug, id=None):\n"
            "    if not slug and id is None:\n"
            "        raise ValueError('slug or id is required')\n"
            "    return db.fetch(slug, id)\n"
        )
        self.assertFalse(ru.stops_its_caller("a.py", py, lookup=True))
        ts = "function get(id) {\n  if (!id) throw new Error('id');\n  return repo.find(id);\n}"
        self.assertFalse(ru.stops_its_caller("a.ts", ts, lookup=True))

    def test_a_lookup_refusing_on_the_value_still_stops_its_caller(self):
        py = (
            "def get(limit):\n"
            "    if limit > 100:\n"
            "        raise ValueError('too many')\n"
            "    return db.fetch(limit)\n"
        )
        self.assertTrue(ru.stops_its_caller("a.py", py, lookup=True))

    def test_testing_a_lone_go_error_asks_how_the_call_failed(self):
        code = (
            "func f() error {\n"
            "\tif err := db.Select(&out); err != nil && err != sql.ErrNoRows {\n"
            "\t\treturn err\n\t}\n\treturn nil\n}\n"
        )
        args = ("m.go", code, 1, [2], ["dbbase.Select"])
        self.assertTrue(ru.tests_result(*args, stops=True))
        self.assertFalse(
            ru.tests_result(
                *args,
                stops=True,
                callee_signatures=["func (d *dbbase) Select(dest any) error"],
            )
        )

    def test_go_comma_ok_beside_a_value_says_whether_it_was_found(self):
        code = (
            "func f(id int) (R, error) {\n"
            "\tr, ok, err := db.Get(id)\n"
            "\tif err != nil {\n\t\treturn R{}, err\n\t}\n"
            "\tif !ok {\n\t\treturn R{}, errNotFound\n\t}\n"
            "\treturn r, nil\n}\n"
        )
        args = ("m.go", code, 1, [2], ["DB.Get"])
        found = ["func (d *DB) Get(id int) (model.R, bool, error)"]
        verdict = ["func (d *DB) CanRead(id int) (bool, error)"]
        self.assertFalse(ru.tests_result(*args, stops=True, callee_signatures=found))
        self.assertTrue(ru.tests_result(*args, stops=True, callee_signatures=verdict))
