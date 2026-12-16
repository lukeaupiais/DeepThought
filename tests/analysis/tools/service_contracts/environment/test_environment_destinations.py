"""Message destinations read from an environment variable: the value the
deployments running the code set, else the code's own fallback."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deploy_tools_ready import needs_deploy_tools
from go_stubs import go_mod, go_stub_files, needs_go
from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.environment.environment_reads import (
    environment_value,
)
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = all(
    importlib.util.find_spec(name)
    for name in ("tree_sitter", "tree_sitter_python", "tree_sitter_javascript")
)
GO_READY = READY and importlib.util.find_spec("tree_sitter_go")

PRODUCER = """import os
from kafka import KafkaProducer

TOPIC = os.getenv("ORDERS_TOPIC", "orders")
producer = KafkaProducer()


def send():
    producer.send(TOPIC, b"x")
    producer.send(os.environ.get("AUDIT_TOPIC", default="audit"), b"x")
    # No fallback and nothing sets it: not known.
    producer.send(os.environ["UNSET_TOPIC"], b"x")
"""

CONSUMER = """const { Kafka } = require("kafkajs");

const kafka = new Kafka({ brokers: ["k:9092"] });
const consumer = kafka.consumer({ groupId: "billing" });
const topic = process.env.ORDERS_TOPIC || "orders";

async function run() {
  await consumer.subscribe({ topic });
  await consumer.subscribe({ topic: process.env.REFUNDS_TOPIC ?? "refunds" });
}
"""

# The deployment sets REFUNDS_TOPIC for the consumer only.
COMPOSE = """services:
  producer:
    build: ./producer
  consumer:
    build: ./consumer
    environment:
      REFUNDS_TOPIC: refunds-v2
"""


class EnvironmentValueTests(unittest.TestCase):
    class Unit:
        def __init__(self, **environment):
            self.environment = environment

        def env(self, name):
            return self.environment.get(name, "")

    def test_fallback_without_units(self):
        self.assertEqual(environment_value("T", "orders", []), "orders")
        self.assertEqual(environment_value("T", None, []), PLACEHOLDER)

    def test_units_set_the_value(self):
        units = [self.Unit(T="a"), self.Unit(T="a")]
        self.assertEqual(environment_value("T", "orders", units), "a")

    def test_units_disagree(self):
        units = [self.Unit(T="a"), self.Unit()]
        self.assertEqual(environment_value("T", "orders", units), PLACEHOLDER)
        self.assertEqual(
            environment_value("T", "a", units), "a"
        )  # the fallback is what they set

    def test_value_not_literal(self):
        units = [self.Unit(T=None)]
        self.assertEqual(environment_value("T", "orders", units), PLACEHOLDER)


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
@needs_deploy_tools
class EnvironmentDestinationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        files = {
            "producer/app.py": PRODUCER,
            "consumer/index.js": CONSUMER,
            "compose.yaml": COMPOSE,
        }
        for name, text in files.items():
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
                r.properties["line"],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                ("audit", "PUBLISHES", 10),
                ("orders", "CONSUMES", 8),
                ("orders", "PUBLISHES", 9),
                # The consumer's deployment names its topic.
                ("refunds-v2", "CONSUMES", 9),
            ],
        )


# A config module: a getter and a const reading the environment, and a
# getter returning a fixed text.
CONFIG = """function getTopic() {
  return process.env.ORDERS_TOPIC || "orders";
}
export const AUDIT = process.env.AUDIT_TOPIC ?? "audit";
export const shipped = () => "shipped";
export { getTopic };
"""

SERVICE = """import { Kafka } from "kafkajs";
import { getTopic, AUDIT, shipped } from "./config";

const producer = new Kafka({ brokers: [] }).producer();

export async function send() {
  await producer.send({ topic: getTopic(), messages: [] });
  await producer.send({ topic: AUDIT, messages: [] });
  await producer.send({ topic: shipped(), messages: [] });
}
"""

SERVICE_COMPOSE = """services:
  app:
    build: ./app
    environment:
      AUDIT_TOPIC: audit-v2
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
@needs_deploy_tools
class ConfigModuleDestinationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        files = {
            "app/config.ts": CONFIG,
            "app/service.ts": SERVICE,
            "compose.yaml": SERVICE_COMPOSE,
        }
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_edges(self):
        edges = sorted(
            (r.target_match["qualified_name"].split("::")[-1], r.properties["line"])
            for r in self.output.relationships
            if r.type == "PUBLISHES"
        )
        # The getter's fallback, the deployment's value of the const's
        # variable, and the getter's fixed text.
        self.assertEqual(edges, [("audit-v2", 8), ("orders", 7), ("shipped", 9)])


GO_PRODUCER = """package checkout

import (
\t"os"

\t"github.com/IBM/sarama"
)

var Topic = topic()

func topic() string {
\tif t := os.Getenv("ORDERS_TOPIC"); t != "" {
\t\treturn t
\t}
\treturn "orders"
}

func audit() string {
\treturn os.Getenv("AUDIT_TOPIC")
}

// Two variables: not one value.
func either() string {
\tif os.Getenv("A") != "" {
\t\treturn os.Getenv("A")
\t}
\treturn os.Getenv("B")
}

func publish(p sarama.SyncProducer) {
\tp.SendMessage(&sarama.ProducerMessage{Topic: Topic})
\tp.SendMessage(&sarama.ProducerMessage{Topic: audit()})
\tp.SendMessage(&sarama.ProducerMessage{Topic: either()})
\tp.SendMessage(&sarama.ProducerMessage{Topic: os.Getenv("SHIPPED_TOPIC")})
}
"""

GO_COMPOSE = """services:
  checkout:
    build: ./checkout
    environment:
      AUDIT_TOPIC: audit
"""


@unittest.skipUnless(GO_READY, "tree-sitter grammars are not installed")
@needs_go
@needs_deploy_tools
class GoEnvironmentDestinationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        files = {
            **go_stub_files(),
            "checkout/go.mod": go_mod("checkout", "github.com/IBM/sarama"),
            "checkout/main.go": GO_PRODUCER,
            "compose.yaml": GO_COMPOSE,
        }
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_edges(self):
        edges = sorted(
            (r.target_match["qualified_name"].split("::")[-1], r.properties["line"])
            for r in self.output.relationships
            if r.type == "PUBLISHES"
        )
        # Topic is the function's fallback (nothing sets ORDERS_TOPIC);
        # audit() the deployment's value; either() and SHIPPED_TOPIC are
        # not known.
        self.assertEqual(edges, [("audit", 32), ("orders", 31)])


if __name__ == "__main__":
    unittest.main()
