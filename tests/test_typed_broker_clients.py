"""Broker clients a Python receiver is declared with: the index resolves
the call to the library's class (an attribute holding the client, or a
parameter annotated with it), or to a Protocol of the repository whose one
implementation outside the tests is the library's class."""

import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.scip.proto import scip_pb2
from deepthought.analysis.tools.scip.ingest import ingest_scip
from deepthought.analysis.tools.scip.calls import ScipReferences
from deepthought.analysis.tools.service_contracts.brokers.messaging import (
    _class_key,
    _routed,
    extract_messaging,
)

PYTHON = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
PRODUCE = "scip-python python confluent-kafka 2.6.0 `confluent_kafka.cimpl`/Producer#"
SINK = "scip-python python app 0 `app.sink`/Sink#"
FAKE = "scip-python python app 0 `app.fake`/FakeSink#"


class ClassKeyTests(unittest.TestCase):
    def test_a_class_is_keyed_by_its_package_and_name(self):
        self.assertEqual(_class_key(PRODUCE), "confluent_kafka.Producer")
        self.assertEqual(_class_key(PRODUCE + "produce()."), "confluent_kafka.Producer")
        self.assertEqual(_class_key(SINK), "app.Sink")

    def test_other_symbols_have_no_key(self):
        self.assertIsNone(_class_key("local 3"))
        self.assertIsNone(_class_key("scip-python python app 0 `app.sink`/send()."))


SOURCE = b"""class Publisher:
    def __init__(self, producer):
        self._producer = producer

    def send(self, value):
        self._producer.produce("orders", value=value)
        self._other.produce("ignored", value=value)
"""


@unittest.skipUnless(PYTHON, "tree-sitter-python is not installed")
class TypedClientTests(unittest.TestCase):
    def endpoints(self, symbols):
        import tree_sitter
        import tree_sitter_python

        parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_python.language()))
        tree = parser.parse(SOURCE)

        def symbols_at(node):
            return symbols.get((node.start_point.row + 1, node.start_point.column))

        endpoints, _ = extract_messaging(
            tree,
            SOURCE,
            "repo",
            "app/publisher.py",
            (),
            "python",
            symbols_at=symbols_at,
        )
        return sorted((e.role, e.destination, e.client) for e in endpoints)

    def test_a_call_resolved_to_the_library_class_is_a_client_call(self):
        found = self.endpoints({(6, 23): (PRODUCE + "produce().",)})
        self.assertEqual(found, [("publish", "orders", "confluent-kafka")])

    def test_a_call_resolved_to_a_repository_class_is_not(self):
        self.assertEqual(self.endpoints({(6, 23): (SINK + "produce().",)}), [])


def _index(path, implementers):
    index = scip_pb2.Index()
    index.metadata.tool_info.name = "scip-python"
    index.metadata.tool_info.version = "0.6.8"
    sink = index.documents.add(relative_path="app/sink.py", language="python")
    sink.occurrences.add(
        symbol=SINK, range=[0, 6, 10], symbol_roles=scip_pb2.Definition
    )
    sink.symbols.add(symbol=SINK)
    use = index.documents.add(relative_path="app/use.py", language="python")
    use.occurrences.add(symbol=SINK + "produce().", range=[1, 9, 16])
    for file, symbol in implementers:
        document = index.documents.add(relative_path=file, language="python")
        document.occurrences.add(
            symbol=symbol, range=[0, 6, 14], symbol_roles=scip_pb2.Definition
        )
        info = document.symbols.add(symbol=symbol)
        info.relationships.add(symbol=SINK, is_implementation=True)
    external = index.external_symbols.add(symbol=PRODUCE)
    external.relationships.add(symbol=SINK, is_implementation=True)
    path.write_bytes(index.SerializeToString())


class InstalledImplementationTests(unittest.TestCase):
    def symbols(self, implementers, tests=()):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app").mkdir()
            (root / "app/sink.py").write_text("class Sink: ...\n")
            (root / "app/use.py").write_text("def f(sink):\n    sink.produce('t')\n")
            for file, _ in implementers:
                (root / file).parent.mkdir(parents=True, exist_ok=True)
                (root / file).write_text("class FakeSink: ...\n")
            _index(root / "index.scip", implementers)
            result = ingest_scip(root / "index.scip", repository_id="r")
            references = ScipReferences(result, [(result, "r")], root, tests=tests)
            return references.symbols("app/use.py", 2, 9)

    def test_a_protocol_call_reaches_its_one_installed_implementation(self):
        self.assertIn(PRODUCE + "produce().", self.symbols([]))

    def test_a_repository_implementation_keeps_it_unresolved(self):
        found = self.symbols([("app/fake.py", FAKE)])
        self.assertNotIn(PRODUCE + "produce().", found)

    def test_a_test_implementation_does_not(self):
        found = self.symbols([("tests/fake.py", FAKE)], tests=["tests/fake.py"])
        self.assertIn(PRODUCE + "produce().", found)


TS_SOURCE = b"""export abstract class Base {
  constructor(private producer: Producer, private channel: Channel) {}
  async publish(data: string) {
    await this.producer.send({ topic: "orders", messages: [] });
    await this.channel.publish("billing", "invoice.paid", data);
    await this.other.send({ topic: "ignored", messages: [] });
  }
}

export async function listen(consumer: Consumer) {
  await consumer.subscribe({ topic: "payments" });
}
"""
KAFKAJS = "scip-typescript npm kafkajs 2.2.4 types/`index.d.ts`/"
AMQPLIB = "scip-typescript npm @types/amqplib 0.10.5 `index.d.ts`/"


@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript"),
    "tree-sitter-typescript is not installed",
)
class TypedScriptClientTests(unittest.TestCase):
    """A kafkajs or amqplib call whose method the index resolves to the
    library's client type, on a receiver the file binds no client to."""

    def endpoints(self, symbols):
        import tree_sitter
        import tree_sitter_typescript

        parser = tree_sitter.Parser(
            tree_sitter.Language(tree_sitter_typescript.language_typescript())
        )
        tree = parser.parse(TS_SOURCE)

        def symbols_at(node):
            return symbols.get((node.start_point.row + 1, node.start_point.column))

        endpoints, _ = extract_messaging(
            tree,
            TS_SOURCE,
            "repo",
            "src/base.ts",
            (),
            "typescript",
            symbols_at=symbols_at,
        )
        return sorted((e.role, e.destination, e.client, e.found_by) for e in endpoints)

    def test_calls_resolved_to_the_library_types_are_client_calls(self):
        found = self.endpoints(
            {
                (4, 24): (KAFKAJS + "Sender#typeLiteral21:send().",),
                (5, 23): (AMQPLIB + "Channel#publish().",),
                (11, 17): (KAFKAJS + "Consumer#typeLiteral3:subscribe().",),
            }
        )
        self.assertEqual(
            found,
            [
                ("consume", "payments", "kafkajs", "symbol"),
                ("publish", "billing/invoice.paid", "amqplib", "symbol"),
                ("publish", "orders", "kafkajs", "symbol"),
            ],
        )

    def test_a_method_of_another_type_is_not_a_client_call(self):
        found = self.endpoints(
            {
                (4, 24): ("scip-typescript npm shop 1.0.0 src/`bus.ts`/Bus#send().",),
                (11, 17): (KAFKAJS + "Admin#typeLiteral1:subscribe().",),
            }
        )
        self.assertEqual(found, [])

    def test_the_method_must_be_the_one_called(self):
        found = self.endpoints(
            {(4, 24): (KAFKAJS + "Sender#typeLiteral21:sendBatch().",)}
        )
        self.assertEqual(found, [])


class RoutedTests(unittest.TestCase):
    def test_each_key_keeps_its_exchange(self):
        from deepthought.analysis.tools.service_contracts.values.folding import (
            ALTERNATIVES,
            ITEMS,
        )

        self.assertEqual(_routed("jobs", "run"), "jobs/run")
        self.assertEqual(
            _routed("jobs", "high" + ALTERNATIVES + "low"),
            "jobs/high" + ALTERNATIVES + "jobs/low",
        )
        self.assertEqual(_routed("a" + ITEMS + "b", "k"), "a/k" + ITEMS + "b/k")
        self.assertEqual(_routed("", "q1" + ITEMS + "q2"), "/q1" + ITEMS + "/q2")

    @unittest.skipUnless(
        importlib.util.find_spec("tree_sitter")
        and importlib.util.find_spec("tree_sitter_typescript"),
        "tree-sitter-typescript is not installed",
    )
    def test_a_conditional_routing_key_publishes_each_on_the_exchange(self):
        import tree_sitter
        import tree_sitter_typescript

        source = b"""const EXCHANGE = "jobs";
export function send(channel: Channel, high: boolean) {
  const key = high ? "run.high" : "run.low";
  channel.publish(EXCHANGE, key, Buffer.from(""));
}
"""
        parser = tree_sitter.Parser(
            tree_sitter.Language(tree_sitter_typescript.language_typescript())
        )
        symbols = {(4, 10): (AMQPLIB + "Channel#publish().",)}
        endpoints, _ = extract_messaging(
            parser.parse(source),
            source,
            "repo",
            "src/send.ts",
            (),
            "typescript",
            symbols_at=lambda node: symbols.get(
                (node.start_point.row + 1, node.start_point.column)
            ),
        )
        self.assertEqual(
            sorted(e.destination for e in endpoints), ["jobs/run.high", "jobs/run.low"]
        )


if __name__ == "__main__":
    unittest.main()
