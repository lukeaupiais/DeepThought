"""Message destinations of FastStream services on each broker it supports,
as the scip-python index names FastStream's API
(service_contracts.faststream_brokers)."""

import importlib.util
import unittest

from deepthought.analysis.adapters.frameworks.faststream import (
    service_contracts as faststream_brokers,
)
from test_python_jobs import _Index

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

APP = b"""from faststream.kafka import KafkaBroker, KafkaRouter
from faststream.rabbit import RabbitBroker, RabbitQueue, RabbitExchange

kafka = KafkaBroker()
router = KafkaRouter("svc.")
rabbit = RabbitBroker()
orders = RabbitQueue("orders", durable=True)
events = RabbitExchange("events")
alerts = kafka.publisher("alerts")

@router.subscriber("in")
@router.publisher("out")
async def handle(msg):
    return msg

@rabbit.subscriber(orders, events)
async def on_order(msg):
    pass

@rabbit.subscriber("plain")
async def on_plain(msg):
    pass

@kafka.subscriber(pattern="logs.*")
async def on_logs(msg):
    pass

fan = RabbitExchange("fan", type=ExchangeType.FANOUT)

@rabbit.subscriber("audit", fan)
async def on_audit(msg):
    pass
"""

SEND = b"""from app import kafka, rabbit, alerts, orders, fan
from faststream.redis import RedisBroker

redis = RedisBroker()

async def send(msg):
    await kafka.publish(msg, "in")
    await kafka.publish(msg, topic="svc.in")
    await rabbit.publish(msg, queue=orders)
    await rabbit.publish(msg, exchange="events", routing_key="orders")
    await alerts.publish(msg)
    await redis.publish(msg, list="jobs")
    await redis.publish(msg, "news")
    await other.publish(msg, "nowhere")
    await rabbit.publish(msg, exchange=fan, routing_key="ignored")
"""

VERSION = "scip-python python faststream 0.5.35 "
KAFKA = VERSION + "`faststream.kafka.broker.registrator`/KafkaRegistrator#{}()."
RABBIT = VERSION + "`faststream.rabbit.broker.registrator`/RabbitRegistrator#{}()."
REDIS = VERSION + "`faststream.redis.broker.broker`/RedisBroker#{}()."
PUBLISHER = VERSION + "`faststream.kafka.publisher.usecase`/DefaultPublisher#publish()."
OWN = "scip-python python workspace 0 app/{}."


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class FastStreamTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"app.py": APP, "send.py": SEND}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        # (file, text, occurrence, offset of the name in the text): symbol.
        references = {
            ("app.py", 'KafkaRouter("svc', 0, 0): VERSION
            + "`faststream.kafka.router`/KafkaRouter#",
            ("app.py", "RabbitQueue(", 0, 0): VERSION
            + "`faststream.rabbit.schemas.queue`/RabbitQueue#",
            ("app.py", "RabbitExchange(", 0, 0): VERSION
            + "`faststream.rabbit.schemas.exchange`/RabbitExchange#",
            ("app.py", "RabbitExchange(", 1, 0): VERSION
            + "`faststream.rabbit.schemas.exchange`/RabbitExchange#",
            ("app.py", '@rabbit.subscriber("audit"', 0, 8): RABBIT.format("subscriber"),
            ("app.py", '"audit", fan', 0, 9): OWN.format("fan"),
            ("send.py", "rabbit.publish(msg, exchange=fan", 0, 7): RABBIT.format(
                "publish"
            ),
            ("send.py", "exchange=fan", 0, 9): OWN.format("fan"),
            ("app.py", "kafka.publisher(", 0, 6): KAFKA.format("publisher"),
            ("app.py", "@router.subscriber", 0, 1): OWN.format("router"),
            ("app.py", "@router.subscriber", 0, 8): KAFKA.format("subscriber"),
            ("app.py", "@router.publisher", 0, 1): OWN.format("router"),
            ("app.py", "@router.publisher", 0, 8): KAFKA.format("publisher"),
            ("app.py", "@rabbit.subscriber(orders", 0, 8): RABBIT.format("subscriber"),
            ("app.py", "(orders, events)", 0, 1): OWN.format("orders"),
            ("app.py", "(orders, events)", 0, 9): OWN.format("events"),
            ("app.py", '@rabbit.subscriber("plain")', 0, 8): RABBIT.format(
                "subscriber"
            ),
            ("app.py", "@kafka.subscriber(pattern", 0, 7): KAFKA.format("subscriber"),
            ("send.py", 'kafka.publish(msg, "in")', 0, 6): KAFKA.format("publish"),
            ("send.py", "kafka.publish(msg, topic", 0, 6): KAFKA.format("publish"),
            ("send.py", "rabbit.publish(msg, queue", 0, 7): RABBIT.format("publish"),
            ("send.py", "queue=orders", 0, 6): OWN.format("orders"),
            ("send.py", "rabbit.publish(msg, exchange", 0, 7): RABBIT.format("publish"),
            ("send.py", "alerts.publish", 0, 0): OWN.format("alerts"),
            ("send.py", "alerts.publish", 0, 7): PUBLISHER,
            ("send.py", "redis.publish(msg, list", 0, 6): REDIS.format("publish"),
            ("send.py", 'redis.publish(msg, "news")', 0, 6): REDIS.format("publish"),
        }
        definitions = {
            ("app.py", f"{name} =", 0, 0): OWN.format(name)
            for name in ("router", "orders", "events", "alerts", "fan")
        }
        self.index = _Index(self.sources, references, definitions)
        self.declared = faststream_brokers.Declarations()
        for file in self.sources:
            self.declared.read(file, self.trees[file], self.sources[file], self.index)

    def endpoints(self, file):
        found, unread = faststream_brokers.endpoints(
            file,
            self.trees[file],
            self.sources[file],
            self.index,
            self.declared,
            "r",
            (),
        )
        return (
            [(e.role, e.broker, e.destination, e.line) for e in found],
            [(u.line, u.role, u.reason) for u in unread],
        )

    def test_subscribers_and_publisher_decorators(self):
        found, unread = self.endpoints("app.py")
        self.assertEqual(
            found,
            [
                # The router's prefix prefixes the topics it names.
                ("consume", "kafka", "svc.in", 13),
                ("publish", "kafka", "svc.out", 13),
                # A queue receives the default exchange keyed with its name
                # and the exchange it is bound to, keyed with its name too.
                ("consume", "amqp", "/orders", 17),
                ("consume", "amqp", "events/orders", 17),
                ("consume", "amqp", "/plain", 21),
                ("consume", "amqp", "/audit", 31),
                ("consume", "amqp", "fan/", 31),
            ],
        )
        # A topic pattern names no one topic.
        self.assertEqual(unread, [(25, "consume", "destination_not_read")])

    def test_a_fanout_exchange_meets_its_publishes_whatever_the_key(self):
        consumed, _ = self.endpoints("app.py")
        published, _ = self.endpoints("send.py")
        self.assertIn(("consume", "amqp", "/audit", 31), consumed)
        self.assertIn(("consume", "amqp", "fan/", 31), consumed)
        self.assertIn(("publish", "amqp", "fan/", 15), published)

    def test_sends_name_their_destination(self):
        found, unread = self.endpoints("send.py")
        self.assertEqual(
            found,
            [
                ("publish", "kafka", "in", 7),
                ("publish", "kafka", "svc.in", 8),
                ("publish", "amqp", "/orders", 9),
                ("publish", "amqp", "events/orders", 10),
                # A publisher object sends where it was made to.
                ("publish", "kafka", "alerts", 11),
                ("publish", "redis-list", "jobs", 12),
                ("publish", "redis", "news", 13),
                ("publish", "amqp", "fan/", 15),
            ],
        )
        self.assertEqual(unread, [])


if __name__ == "__main__":
    unittest.main()
