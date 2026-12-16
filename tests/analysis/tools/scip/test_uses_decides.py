"""Whether a branch tests a field or module value read (``_Decides``)."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.scip.uses import _Decides, _stronger

# file: (source, {(line, column of the field's name): decides})
CASES = {
    "a.py": (
        "def show(item, user):\n"
        "    if not user.is_superuser and item.owner_id != user.id:\n"
        "        raise PermissionError()\n"
        "    if item.note is None:\n"
        "        log(item)\n"
        "    return item.price\n",
        {
            (2, 16): "answer:stops",
            (2, 38): "answer:stops",
            (4, 12): "failure",
            (6, 16): None,
        },
    ),
    "a.go": (
        "package a\n\n"
        "func Show(h *Hour) error {\n"
        "\tok := h.open\n"
        "\tif !ok {\n"
        "\t\treturn ErrClosed\n"
        "\t}\n"
        "\treturn h.name\n"
        "}\n",
        {(4, 9): "answer:stops", (8, 10): None},
    ),
    "a.ts": (
        "export function show(item: Item, user: User) {\n"
        "  const price = item.owner.id === user.id ? item.price : 0;\n"
        "  if (item.tags.length > 0) { tag(item); }\n"
        "  return price;\n"
        "}\n",
        {(2, 21): "answer", (3, 11): "answer", (2, 54): None},
    ),
}


class DecidesTests(unittest.TestCase):
    def test_branches_on_values_read(self):
        with tempfile.TemporaryDirectory() as root:
            for name, (source, _) in CASES.items():
                Path(root, name).write_text(source)
            decides = _Decides(Path(root))
            for name, (_, expected) in CASES.items():
                for (line, column), want in expected.items():
                    with self.subTest(file=name, line=line, column=column):
                        self.assertEqual(decides(name, line, column), want)

    def test_the_strongest_site_is_kept(self):
        self.assertEqual(_stronger("answer", "failure:stops"), "failure:stops")
        self.assertEqual(_stronger("answer:stops", None), "answer:stops")
        self.assertEqual(_stronger(None, "failure"), "failure")


if __name__ == "__main__":
    unittest.main()
