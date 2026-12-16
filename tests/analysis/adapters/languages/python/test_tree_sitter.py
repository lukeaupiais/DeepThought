"""Python field writes the index does not record."""

import unittest

from deepthought.analysis.adapters.languages.python.tree_sitter import ANY, scan
from deepthought.analysis.tools.tree_sitter.syntax import make_parser


def scanned(*sources):
    types, fields = set(), set()
    for source in sources:
        scan("m.py", make_parser("python", "").parse(source), types, fields)
    return types, fields


class PythonFieldWritesTests(unittest.TestCase):
    def test_values_names_and_public_fields(self):
        types, fields = scanned(
            b"""class Server:
    hooks: list
    _never: list
    _empty = None
    _set = []

    def __init__(self, opts):
        self._on_close = None
        self._on_open = opts.on_open
        self._count += 1
        self.a, self._b = 1, 2
        setattr(self, "_named", 1)


def make():
    return Server(on_error=print)
"""
        )
        self.assertEqual(types, set())
        self.assertEqual(
            fields,
            {"hooks", "_set", "_on_open", "_count", "a", "_b", "_named"},
        )

    def test_constructors_the_class_does_not_define(self):
        types, _ = scanned(
            b"""@dataclass
class Opts:
    _x: int


class Plain:
    _x: int


class Kept(Base):
    def __init__(self, x):
        self._x = x


class Point(NamedTuple):
    _x: int


class Old(object):
    _x: int


class Model(Base):
    def __init__(self, **data):
        super().__init__(**data)
"""
        )
        self.assertEqual(types, {"Opts", "Point", "Model"})

    def test_fields_set_without_a_name(self):
        for source in (
            b"setattr(o, name, 1)\n",
            b"o.__dict__.update(d)\n",
            b"vars(o).update(d)\n",
            b"vars(o)[k] = 1\n",
            b"log(vars(o))\n",
        ):
            with self.subTest(source=source):
                self.assertIn(ANY, scanned(source)[0])
        for source in (
            b"for k in vars(o):\n    pass\n",
            b"x = {**o.__dict__}\n",
            b"v = vars(o).get(k)\n",
            b"v = vars(o)[k]\n",
        ):
            with self.subTest(source=source):
                self.assertNotIn(ANY, scanned(source)[0])


if __name__ == "__main__":
    unittest.main()
