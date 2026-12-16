"""Calls through an interface or base class method reach the one method of
the code the index records as implementing it."""

import unittest

from deepthought.analysis.tools.service_contracts.values.indexed_calls import (
    IndexedCalls,
)
from test_python_jobs import READY

SOURCE = b"""interface Connection {
  publish(topic: string): void;
}

class Broker implements Connection {
  publish(topic: string) {}
}

class Device {
  constructor(private connection: Connection) {}

  start() {
    this.connection.publish("rooms/status");
  }

  async stop() {
    await this.connection.publish<string>("rooms/offline");
  }
}
"""

OTHER = b"""class Other implements Connection {
  publish(topic: string) {}
}
"""


def _place(content, token, nth=0):
    start = -1
    for _ in range(nth + 1):
        start = content.index(token.encode(), start + 1)
    line = content.count(b"\n", 0, start) + 1
    return line, start - (content.rfind(b"\n", 0, start) + 1)


class _Index:
    """The interface method's site at the call; its implementations."""

    def __init__(self, implementations):
        self.calls = {("c.ts", *_place(SOURCE, "publish", n)) for n in (2, 3)}
        self.implementations = implementations

    def definition_sites(self, file, line, column):
        if (file, line, column) in self.calls:
            return (("c.ts", *_place(SOURCE, "publish", 0)),)
        return ()

    def implementation_sites(self, file, line, column):
        if (file, line, column) in self.calls:
            return tuple(sorted(self.implementations))
        return ()

    def references_to(self, sites):
        return ()


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ImplementationCallTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        parser = make_parser("typescript", ".ts")
        self.sources = {
            "c.ts": (parser.parse(SOURCE), SOURCE),
            "other.ts": (parser.parse(OTHER), OTHER),
            "c.test.ts": (parser.parse(OTHER), OTHER),
        }
        self.broker = ("c.ts", *_place(SOURCE, "publish", 1))

    def _method(self, file, nth):
        tree, content = self.sources[file]
        line, column = _place(content, "publish", nth)
        node = tree.root_node.descendant_for_point_range(
            (line - 1, column), (line - 1, column)
        )
        while node.type != "method_definition":
            node = node.parent
        return node

    def _calls(self, implementations):
        calls = IndexedCalls(
            _Index(implementations),
            self.sources,
            tests=["c.test.ts"],
            language="typescript",
        )
        return calls.calls("c.ts", self._method("c.ts", 1))

    def test_the_only_implementation_takes_the_call(self):
        line = _place(SOURCE, "publish", 2)[0]
        # The grammar reads ``await x.publish<T>(...)`` as a call of
        # ``await x.publish``: still a call of publish.
        awaited = _place(SOURCE, "publish", 3)[0]
        self.assertEqual(
            sorted(self._calls([self.broker]), key=lambda found: found[1]),
            [
                ({0: "rooms/status"}, f"c.ts:{line}"),
                ({0: "rooms/offline"}, f"c.ts:{awaited}"),
            ],
        )

    def test_a_test_double_leaves_it_the_only_one(self):
        fake = ("c.test.ts", *_place(OTHER, "publish"))
        self.assertEqual(len(self._calls([self.broker, fake])), 2)

    def test_two_implementations_leave_the_call_to_neither(self):
        other = ("other.ts", *_place(OTHER, "publish"))
        self.assertEqual(self._calls([self.broker, other]), [])


if __name__ == "__main__":
    unittest.main()
