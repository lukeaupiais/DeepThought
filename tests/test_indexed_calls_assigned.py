"""A Python call the index leaves unresolved, on a receiver declared with a
base type that lacks the method, reaches the method of the class the
receiver is assigned."""

import unittest

from deepthought.service_contracts.indexed_calls import IndexedCalls
from test_python_jobs import READY

SOURCE = b"""class Base:
    def get(self, key):
        return key


class Store(Base):
    def add(self, stream, data):
        return stream


class Mirror(Store):
    pass


class Other(Base):
    def add(self, stream, data):
        return stream


def make() -> Store | None:
    return Store()


def mirror() -> Mirror:
    return Mirror()


class Manager:
    def __init__(self):
        self.store: Base = None
        self.other: Base = None
        self.copy: Base = None

    def start(self):
        self.store = make()
        self.other = Other()
        self.copy = mirror()

    def send(self):
        self.store.add("events", {})
        self.other.add("audit", {})
        self.copy.add("copies", {})
"""


def _place(token, nth=0):
    start = -1
    for _ in range(nth + 1):
        start = SOURCE.index(token.encode(), start + 1)
    line = SOURCE.count(b"\n", 0, start) + 1
    return "m.py", line, start - (SOURCE.rfind(b"\n", 0, start) + 1)


class _Index:
    """Each name written resolves to its first occurrence (the definition)
    except the ``add`` calls, which the index leaves unresolved."""

    def __init__(self):
        self.defined = {}
        for name, count in (
            ("make", 2),
            ("mirror", 2),
            ("Store", 4),
            ("Mirror", 3),
            ("Other", 2),
            ("Base", 6),
        ):
            first = _place(name)
            for n in range(count):
                self.defined[_place(name, n)] = first
        # ``self.store``, ``self.other``, ``self.copy`` are defined at their
        # first assignment in __init__, after ``self.``.
        for name in ("store", "other", "copy"):
            first = _place(f"self.{name}")
            site = (first[0], first[1], first[2] + len("self."))
            for n in range(3):
                place = _place(f"self.{name}", n)
                self.defined[(place[0], place[1], place[2] + len("self."))] = site

    def definition_sites(self, file, line, column):
        found = self.defined.get((file, line, column))
        return (found,) if found is not None else ()

    def references_to(self, sites):
        return sorted(
            (*place, site)
            for place, site in self.defined.items()
            if site in sites and place != site
        )


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class AssignedReceiverTests(unittest.TestCase):
    def setUp(self):
        from deepthought.syntax import make_parser

        parser = make_parser("python", ".py")
        self.sources = {"m.py": (parser.parse(SOURCE), SOURCE)}
        self.calls = IndexedCalls(_Index(), self.sources, language="python")

    def _method(self, nth):
        tree, _ = self.sources["m.py"]
        _, line, column = _place("def add", nth)
        node = tree.root_node.descendant_for_point_range(
            (line - 1, column), (line - 1, column)
        )
        while node.type != "function_definition":
            node = node.parent
        return node

    def _values(self, nth):
        return [
            (values, call)
            for values, call in self.calls.calls("m.py", self._method(nth))
        ]

    def test_a_returned_class_and_its_subclass_take_their_calls(self):
        events = _place('"events"')[1]
        copies = _place('"copies"')[1]
        self.assertEqual(
            sorted(c for _, c in self._values(0)),
            [f"m.py:{events}", f"m.py:{copies}"],
        )

    def test_a_constructed_class_takes_its_call(self):
        audit = _place('"audit"')[1]
        self.assertEqual([c for _, c in self._values(1)], [f"m.py:{audit}"])


if __name__ == "__main__":
    unittest.main()
