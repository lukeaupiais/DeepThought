"""Python confluent-kafka, aiokafka and aio-pika publishers and consumers."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.core.tools.evidence import get_rule

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

PUBLISHER = """import aio_pika
from confluent_kafka import Producer
from aiokafka import AIOKafkaProducer


async def main(channel):
    await channel.default_exchange.publish(aio_pika.Message(b"x"), routing_key="tasks")
    logs = await channel.declare_exchange("logs", aio_pika.ExchangeType.TOPIC)
    await logs.publish(aio_pika.Message(b"x"), routing_key="app.error")
    p = Producer({"bootstrap.servers": "k"})
    p.produce("orders", b"x")
    ap = AIOKafkaProducer(bootstrap_servers="k")
    await ap.send_and_wait("audit", b"x")
"""

CONSUMER = """import aio_pika
from confluent_kafka import Consumer
from aiokafka import AIOKafkaConsumer


async def main(channel):
    q = await channel.declare_queue("tasks", durable=True)
    await q.consume(print)
    errors = await channel.declare_queue("errors")
    logs = await channel.declare_exchange("logs", aio_pika.ExchangeType.TOPIC)
    await errors.bind(logs, routing_key="app.error")
    async with errors.iterator() as messages:
        pass
    # The broker names this queue: its binding key (the name) is not known.
    anon = await channel.declare_queue(exclusive=True)
    await anon.bind("logs")
    await anon.consume(print)
    c = Consumer({"group.id": "g"})
    topics = ["orders", "refunds"]
    c.subscribe(topics)
    ac = AIOKafkaConsumer("audit", bootstrap_servers="k")
    # ``*names``: each item of the list is a topic.
    names = ["payments", "invoices"]
    many = AIOKafkaConsumer(*names, bootstrap_servers="k")
"""

# The same method names without the libraries mean nothing.
PLAIN = """async def main(channel, producer):
    await channel.default_exchange.publish(None, routing_key="tasks")
    producer.produce("orders")
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonBrokerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in {
            "producer/app.py": PUBLISHER,
            "consumer/app.py": CONSUMER,
            "plain/app.py": PLAIN,
        }.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_edges(self):
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.type,
                r.properties["client"],
                r.properties["line"],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                ("/errors", "CONSUMES", "aio-pika", 12),
                ("/tasks", "CONSUMES", "aio-pika", 8),
                ("/tasks", "PUBLISHES", "aio-pika", 7),
                ("audit", "CONSUMES", "aiokafka", 21),
                ("audit", "PUBLISHES", "aiokafka", 13),
                ("invoices", "CONSUMES", "aiokafka", 24),
                ("logs/app.error", "CONSUMES", "aio-pika", 12),
                ("logs/app.error", "PUBLISHES", "aio-pika", 9),
                ("orders", "CONSUMES", "confluent-kafka", 20),
                ("orders", "PUBLISHES", "confluent-kafka", 11),
                ("payments", "CONSUMES", "aiokafka", 24),
                ("refunds", "CONSUMES", "confluent-kafka", 20),
            ],
        )

    def test_rules(self):
        for rule_id in (
            "service-contracts.confluent-kafka-produce",
            "service-contracts.confluent-kafka-subscribe",
            "service-contracts.aiokafka-send",
            "service-contracts.aiokafka-consumer",
            "service-contracts.aio-pika-publish",
            "service-contracts.aio-pika-consume",
        ):
            self.assertEqual(get_rule(rule_id).evidence_type, "pattern_matched")


if __name__ == "__main__":
    unittest.main()
