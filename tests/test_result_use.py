"""How a caller uses a call's result, read from the syntax tree alone."""

import unittest

from deepthought import result_use as ru
from deepthought.result_use import result_use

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
        from deepthought.result_use import _is_call, _tree, _walk_nodes, decides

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
