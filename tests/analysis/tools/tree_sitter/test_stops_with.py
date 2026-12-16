"""The statement a branch on a call's value stops by (``result_use.tested``)."""

import unittest

from deepthought.analysis.tools.tree_sitter.result_use import _tree, tested

CASES = [
    (
        "a.py",
        "def read_item(session, id):\n"
        "    item = session.get(Item, id)\n"
        "    if not item:\n"
        '        raise HTTPException(status_code=404, detail="Item not found")\n'
        "    return item\n",
        "session.get",
        (
            "answer:stops",
            'raise HTTPException(status_code=404, detail="Item not found")',
        ),
    ),
    (
        "a.go",
        "package a\n\n"
        "func (s server) get(id string) (*Item, error) {\n"
        "\titem, err := s.store.Load(id)\n"
        "\tif err != nil {\n"
        "\t\treturn nil, status.Error(codes.NotFound, err.Error())\n"
        "\t}\n"
        "\treturn item, nil\n"
        "}\n",
        "s.store.Load",
        ("failure:stops", "return nil, status.Error(codes.NotFound, err.Error())"),
    ),
    (
        "a.ts",
        "export async function show(req, res) {\n"
        "  if (!(await allowed(req.user))) {\n"
        "    return res.status(403).json({ error: 'forbidden' });\n"
        "  }\n"
        "  res.json(await load(req.params.id));\n"
        "}\n",
        "allowed",
        ("answer:stops", "return res.status(403).json({ error: 'forbidden' });"),
    ),
    (
        "b.py",
        "def total(items):\n    if count(items) > 3:\n        log(items)\n    return 1\n",
        "count",
        ("answer", None),
    ),
]


def _call(tree, content, callee):
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in ("call", "call_expression"):
            function = node.child_by_field_name("function")
            if function is not None and function.text == callee.encode():
                return node
        stack.extend(node.children)
    raise AssertionError(callee)


class StopsWithTests(unittest.TestCase):
    def test_the_statement_a_stopping_branch_leaves_by(self):
        for path, source, callee, want in CASES:
            with self.subTest(path=path):
                tree, content = _tree(path, source)
                node = _call(tree, content, callee)
                self.assertEqual(tested(node, content, go=path.endswith(".go")), want)


if __name__ == "__main__":
    unittest.main()


class BareReturnTests(unittest.TestCase):
    def test_a_bare_return_names_the_answer_written_before_it(self):
        source = (
            "package a\n\n"
            "func (h server) create(w http.ResponseWriter, r *http.Request) {\n"
            "\tif err := decode(r); err != nil {\n"
            '\t\thttperr.BadRequest("invalid", err, w, r)\n'
            "\t\treturn\n"
            "\t}\n"
            "}\n"
        )
        tree, content = _tree("a.go", source)
        node = _call(tree, content, "decode")
        self.assertEqual(
            tested(node, content, go=True),
            ("failure:stops", 'httperr.BadRequest("invalid", err, w, r); return'),
        )
