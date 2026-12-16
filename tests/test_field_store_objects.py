"""Whose object a field write puts a held value in
(``syntax._field_store_lines``), and how the value walk follows it:
every reader of the field, the field's own type's code, or the callers
that handed the object (``blast_radius._field_writes``, ``_fill_rows``,
``_same_owner``)."""

import asyncio
import unittest
from unittest import mock

from deepthought.query import blast_radius
from deepthought.analysis.tools.tree_sitter import syntax
from deepthought.query.blast_radius import FILLS_VALUE, _same_owner, _store_kinds


def _stores(language, suffix, code):
    parser = syntax.make_parser(language, suffix)
    content = code.encode()
    tree = parser.parse(content)
    found, stack = {}, [tree.root_node]
    while stack:
        node = stack.pop()
        if (
            node.type in syntax._FUNCTION_NODES
            and node.child_by_field_name("body") is not None
        ):
            name = node.child_by_field_name("name")
            found[name.text.decode() if name else node.type] = (
                syntax._field_store_lines(node, content)
            )
        stack.extend(node.named_children)
    return found


class FieldStoreLinesTests(unittest.TestCase):
    def test_go(self):
        found = _stores(
            "go",
            ".go",
            "package x\n"
            "var cache = map[string]int{}\n"
            "func (t *Task) Set(v int) { t.N = v }\n"
            "func fill(m map[int]*Task, s *S, v int) {\n"
            "  m[1].A = v\n"
            "  x := m[2]\n"
            "  x.B = v\n"
            "  y := &Task{}\n"
            "  y.C = v\n"
            "  var z Task\n"
            "  z.D = v\n"
            '  cache["k"] = v\n'
            "  *s = S{}\n"
            "}\n"
            "func New() *R { n := R{}; n.Store = 1; return &n }\n",
        )
        self.assertEqual(found["Set"], ["3:r"])
        self.assertEqual(
            found["fill"], ["5:p0", "7:p0", "9:l", "11:l", "12:g", "13:p1"]
        )
        self.assertEqual(found["New"], ["15:l"])

    def test_python(self):
        found = _stores(
            "python",
            ".py",
            "G = {}\n"
            "class Svc:\n"
            "    def __init__(self, repo):\n"
            "        self.repo = repo\n"
            "    def put(self, req, v):\n"
            "        req.body = v\n"
            "        d = {}\n"
            "        d['k'] = v\n"
            "        G['x'] = v\n"
            "def f(obj, v):\n"
            "    obj.items[0] = v\n",
        )
        self.assertEqual(found["__init__"], ["4:r"])
        self.assertEqual(found["put"], ["6:p0", "8:l", "9:g"])
        self.assertEqual(found["f"], ["11:p0"])

    def test_typescript(self):
        found = _stores(
            "typescript",
            ".ts",
            "let shared: any = {};\n"
            "class A { x = 1; set(v: number) { this.x = v } }\n"
            "function g(res: any, v: number) {\n"
            "  res.data = v;\n"
            "  const o: any = {};\n"
            "  o.k = v;\n"
            "  shared.k = v;\n"
            "}\n",
        )
        self.assertEqual(found["set"], ["2:r"])
        self.assertEqual(found["g"], ["4:p0", "6:l", "7:g"])

    def test_a_block_name_shadowing_a_parameter_is_its_own_object(self):
        found = _stores(
            "go",
            ".go",
            "package x\n"
            "func (l *L) R(s *S) {\n"
            "  var shares []*Sh\n"
            "  for _, s := range shares {\n"
            '    s.Pw = ""\n'
            "  }\n"
            "  s.X = 1\n"
            "  if true {\n"
            "    s := &S{}\n"
            "    s.Y = 2\n"
            "  }\n"
            "  l.Z = 3\n"
            "}\n",
        )
        self.assertEqual(found["R"], ["5:l", "7:p0", "10:l", "12:r"])
        found = _stores(
            "typescript",
            ".ts",
            "function f(res: any, xs: any[]) {\n"
            "  for (const res of xs) { res.y = 1 }\n"
            "  { let res = {}; res.z = 2 }\n"
            "  res.w = 3\n"
            "}\n",
        )
        self.assertEqual(found["f"], ["2:p1", "3:l", "4:p0"])

    def test_what_a_call_returns_may_be_shared(self):
        found = _stores(
            "go",
            ".go",
            "package x\n"
            "func D(key any, e E) {\n"
            "  q := pending(key)\n"
            "  q.events = append(q.events, e)\n"
            "  m := make(map[string]E)\n"
            '  m["a"] = e\n'
            "}\n",
        )
        self.assertEqual(found["D"], ["4:g", "6:l"])

    def test_loop_names_are_no_stores(self):
        found = _stores(
            "go",
            ".go",
            "package x\nfunc f(xs []int) { for i, x := range xs { _ = i + x } }\n",
        )
        self.assertIsNone(found["f"])


def _write(target, field, line, stores, name="T.F"):
    return {
        "kind": "WRITES_FIELD",
        "target": target,
        "dependent": field,
        "line": line,
        "column": None,
        "lines": None,
        "stores": stores,
        "node": {"name": name},
    }


class FieldWritesTests(unittest.TestCase):
    def run_writes(self, writes, messages=(), called=("w",), builds=None):
        async def rows(tx, query, **params):
            if "pairs" in params:
                return []
            if "INHERITS_FROM" in query:
                return [
                    {"id": i, "files": builds[i]}
                    for i in params["ids"]
                    if builds and i in builds
                ]
            if "DISPATCHES_TO" in query:
                return [{"id": i} for i in params["ids"] if i in called]
            return [{"id": i} for i in params["ids"] if i in messages]

        with mock.patch.object(blast_radius, "_rows", rows):
            return asyncio.run(blast_radius._field_writes(None, writes))

    def test_by_whose_object(self):
        found = self.run_writes(
            [
                (_write("w", "f1", 5, ["5:p0"]), {5}),
                (_write("w", "f2", 6, ["6:r"]), {6}),
                (_write("w", "f3", 7, ["7:l"]), {7}),
                (_write("w", "f4", 8, ["8:g"]), {8}),
                (_write("w", "f5", 9, None), {9}),
            ]
        )
        self.assertEqual(found[("w", "f1")], (None, {"0"}))
        self.assertEqual(found[("w", "f2")], ("own", set()))
        self.assertEqual(found[("w", "f3")], (None, set()))
        self.assertEqual(found[("w", "f4")], ("all", set()))
        self.assertEqual(found[("w", "f5")], ("all", set()))

    def test_code_no_code_calls_hands_its_objects_on_unseen(self):
        found = self.run_writes([(_write("m", "f", 5, ["5:p0"]), {5})], called=())
        self.assertEqual(found[("m", "f")], ("all", {"0"}))

    def test_a_contract_messages_field_reaches_every_reader(self):
        found = self.run_writes([(_write("w", "m", 5, ["5:l"]), {5})], {"m"})
        self.assertEqual(found[("w", "m")], ("all", set()))

    def test_a_field_of_a_class_built_once_reaches_every_reader(self):
        writes = [
            (_write("w", "single", 5, ["5:r"]), {5}),
            (_write("w", "unbuilt", 6, ["6:r"]), {6}),
            (_write("w", "many", 7, ["7:r"]), {7}),
            (_write("w", "tested", 8, ["8:r"]), {8}),
        ]
        found = self.run_writes(
            writes,
            builds={
                "single": ["app/main.ts"],
                "unbuilt": [],
                "many": ["app/a.ts", "app/b.ts"],
                "tested": ["app/a.ts", "tests/test_a.py", "app/a.spec.ts"],
            },
        )
        self.assertEqual(found[("w", "single")], ("all", set()))
        self.assertEqual(found[("w", "unbuilt")], ("all", set()))
        self.assertEqual(found[("w", "many")], ("own", set()))
        self.assertEqual(found[("w", "tested")], ("all", set()))

    def test_store_kinds(self):
        self.assertEqual(_store_kinds(["3:l,p1", "9:g"], 3), {"l", "p1"})
        self.assertIsNone(_store_kinds(["3:l"], 4))
        self.assertIsNone(_store_kinds(None, 4))


class FillRowsTests(unittest.TestCase):
    def test_callers_hold_what_they_handed(self):
        callers = [
            {
                "target": "w",
                "dependent": "c1",
                "line": 20,
                "value_from": ["0:20,p1", "1:15"],
                "evidence": "resolved",
                "node": {"name": "c1"},
            },
            {
                "target": "w",
                "dependent": "c2",
                "line": 30,
                "value_from": ["1:25"],
                "evidence": "resolved",
                "node": {"name": "c2"},
            },
        ]

        async def rows(tx, query, **params):
            return callers

        state = {"filled": {}, "fill_params": {}, "own": {}}
        with mock.patch.object(blast_radius, "_rows", rows):
            found = asyncio.run(blast_radius._fill_rows(None, {"w": {"0"}}, state, {}))
            again = asyncio.run(blast_radius._fill_rows(None, {"w": {"0"}}, state, {}))
        self.assertEqual([r["dependent"] for r in found], ["c1"])
        self.assertEqual(found[0]["type"], FILLS_VALUE)
        self.assertEqual(found[0]["received"], ("1",))
        self.assertEqual(state["filled"]["c1"], {20})
        self.assertEqual(again, [])

    def test_a_local_built_from_parameters_is_another_object(self):
        async def rows(tx, query, **params):
            return [
                {
                    "target": "w",
                    "dependent": "c",
                    "line": 20,
                    "value_from": ["0:12,p1"],
                    "evidence": "resolved",
                    "node": {"name": "c"},
                }
            ]

        state = {"filled": {}, "fill_params": {}, "own": {}}
        with mock.patch.object(blast_radius, "_rows", rows):
            found = asyncio.run(blast_radius._fill_rows(None, {"w": {"0"}}, state, {}))
        self.assertEqual(found[0]["received"], ())
        self.assertEqual(state["filled"]["c"], {12, 20})

    def test_only_the_caller_that_handed_the_value(self):
        async def rows(tx, query, **params):
            return [
                {
                    "target": "w",
                    "dependent": name,
                    "line": 20,
                    "value_from": ["0:20"],
                    "evidence": "resolved",
                    "node": {"name": name},
                }
                for name in ("a", "b")
            ]

        state = {"filled": {}, "fill_params": {}, "own": {}}
        with mock.patch.object(blast_radius, "_rows", rows):
            found = asyncio.run(
                blast_radius._fill_rows(None, {"w": {"0"}}, state, {}, {"w": "b"})
            )
        self.assertEqual([r["dependent"] for r in found], ["b"])


class SameOwnerTests(unittest.TestCase):
    def test_the_fields_own_type(self):
        field = {"name": "Context.Err", "file": "web/context.go"}
        self.assertTrue(
            _same_owner(field, {"name": "Context.Set", "file": "web/handlers.go"})
        )
        self.assertFalse(
            _same_owner(field, {"name": "getUser", "file": "web/handlers.go"})
        )
        self.assertFalse(
            _same_owner(field, {"name": "Context.Set", "file": "api/context.go"})
        )
        py = {"name": "Svc.repo", "file": "app/svc.py"}
        self.assertTrue(_same_owner(py, {"name": "Svc.put", "file": "app/svc.py"}))
        self.assertFalse(_same_owner(py, {"name": "Svc.put", "file": "app/other.py"}))


if __name__ == "__main__":
    unittest.main()


def _store_sources(language, suffix, code):
    parser = syntax.make_parser(language, suffix)
    content = code.encode()
    tree = parser.parse(content)
    found, stack = {}, [tree.root_node]
    while stack:
        node = stack.pop()
        name = node.child_by_field_name("name")
        if (
            node.type in syntax._FUNCTION_NODES
            and node.child_by_field_name("body") is not None
            and name is not None
        ):
            found[name.text.decode()] = syntax._field_store_sources(
                node, content, syntax._value_sources(node, content)
            )
        stack.extend(node.named_children)
    return found


class FieldStoreSourcesTests(unittest.TestCase):
    """Where the value a field store stores comes from, closures included."""

    def test_typescript_store_in_a_callback_takes_what_it_is_called_on(self):
        found = _store_sources(
            "typescript",
            ".ts",
            "class C {\n"
            "  load(): void {\n"
            "    this.src.subscribe((items) => {\n"
            "      const mapped = items.map((i) => i.id);\n"
            "      this.all = [...mapped];\n"
            "    });\n"
            "  }\n"
            "}\n",
        )
        (entry,) = found["load"]
        line, _, tokens = entry.partition(":")
        self.assertEqual(line, "5")
        self.assertIn("3", tokens.split(","))

    def test_javascript(self):
        found = _store_sources(
            "javascript",
            ".js",
            "function fill(o, v) {\n  const w = v + 1;\n  o.x = w;\n}\n",
        )
        self.assertEqual(found["fill"], ["3:2,3,p1"])

    def test_python(self):
        found = _store_sources(
            "python",
            ".py",
            "def load(self, rows):\n"
            "    kept = [r for r in rows]\n"
            "    self.rows = kept\n"
            "    self.count = 0\n",
        )
        self.assertEqual(found["load"], ["3:2,3,p0", "4:4"])

    def test_go(self):
        found = _store_sources(
            "go",
            ".go",
            "package p\n\nfunc (s *S) Load(v int) {\n\tw := v * 2\n\ts.n = w\n}\n",
        )
        self.assertEqual(found["Load"], ["5:4,5,p0"])

    def test_none_without_field_stores(self):
        found = _store_sources("python", ".py", "def f(x):\n    y = x\n    return y\n")
        self.assertIsNone(found["f"])


def _member_copies(language, suffix, code):
    parser = syntax.make_parser(language, suffix)
    content = code.encode()
    found, stack = {}, [parser.parse(content).root_node]
    while stack:
        node = stack.pop()
        name = node.child_by_field_name("name")
        if (
            node.type in syntax._FUNCTION_NODES
            and node.child_by_field_name("body") is not None
            and name is not None
        ):
            found[name.text.decode()] = syntax._member_copies(node, content)
        stack.extend(node.named_children)
    return found


class MemberCopiesTests(unittest.TestCase):
    """Record literals that copy an object's members under their own names."""

    def test_typescript_copy_in_a_callback_with_a_fallback(self):
        found = _member_copies(
            "typescript",
            ".ts",
            "function save(filters: F[]) {\n"
            "  return filters.map((f) => ({\n"
            "    id: f.id,\n"
            "    value: f.value,\n"
            "    sub: f.sub ?? null,\n"
            "    other: g.other,\n"
            "    label: f.name,\n"
            "  }));\n"
            "}\n",
        )
        self.assertEqual(found["save"], ["2-8:id,sub,value"])

    def test_javascript_single_member_is_not_a_copy(self):
        found = _member_copies(
            "javascript", ".js", "function f(a) {\n  return { id: a.id, n: 1 };\n}\n"
        )
        self.assertIsNone(found["f"])

    def test_go_composite_literal(self):
        found = _member_copies(
            "go",
            ".go",
            "package p\n\nfunc toDTO(r Row) DTO {\n"
            "\treturn DTO{\n\t\tName: r.Name,\n\t\tAge:  r.Age,\n\t}\n}\n",
        )
        self.assertEqual(found["toDTO"], ["4-7:Age,Name"])

    def test_python_dict_and_keyword_arguments(self):
        found = _member_copies(
            "python",
            ".py",
            "def dump(u):\n"
            "    a = {'name': u.name, 'email': u.email}\n"
            "    return User(name=u.name, email=u.email or '')\n",
        )
        self.assertEqual(found["dump"], ["2-2:email,name", "3-3:email,name"])
