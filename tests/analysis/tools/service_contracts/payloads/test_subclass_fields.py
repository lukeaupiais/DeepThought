"""A destination a base class reads from a member it leaves to its
subclasses (an abstract field, a field without an initializer, a member it
never declares): each concrete subclass gives the site the value its own
field declares."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

BASE = """
import { Kafka, Consumer, Producer } from 'kafkajs';

export abstract class BaseConsumer {
  protected abstract readonly topic: string;
  protected consumer: Consumer;

  constructor(kafka: Kafka) {
    this.consumer = kafka.consumer({ groupId: 'g' });
  }

  async start() {
    await this.consumer.subscribe({ topic: this.topic });
  }
}

export class BasePublisher {
  topic: string;
  producer: Producer;

  constructor(kafka: Kafka) {
    this.producer = kafka.producer();
  }

  async publish(value: string) {
    await this.producer.send({ topic: this.topic, messages: [{ value }] });
  }
}

export class LocalPublisher extends BasePublisher {
  topic = 'local.events';
}
"""

SERVICE = """
import { BaseConsumer, BasePublisher } from './base';
import * as base from './base';

const TOPICS = { ORDERS: 'orders.created' } as const;

export class OrdersConsumer extends BaseConsumer {
  protected readonly topic = TOPICS.ORDERS;
}

export abstract class Audited extends BaseConsumer {}

export class AuditConsumer extends Audited {
  protected readonly topic = 'audit.events';
}

export class PaymentsPublisher extends base.BasePublisher {
  topic = 'payments.done';
}

// Set at run time: no value.
export class DynamicPublisher extends BasePublisher {
  constructor(kafka: any, name: string) {
    super(kafka);
    this.topic = name;
  }
}
"""

RABBIT = """
import * as amqp from 'amqplib';

export abstract class BaseSubscriber {
  protected abstract readonly queueName: string;
  protected abstract readonly exchangeName: string;
  protected abstract readonly routingKeys: string[];

  async start(connection: amqp.Connection) {
    const channel = await connection.createChannel();
    await channel.assertQueue(this.queueName);
    for (const key of this.routingKeys) {
      await channel.bindQueue(this.queueName, this.exchangeName, key);
    }
    await channel.consume(this.queueName, () => {});
  }
}

export class EmailSubscriber extends BaseSubscriber {
  protected readonly exchangeName = 'events';
  protected readonly queueName = 'email_queue';
  protected readonly routingKeys = ['payment.success', 'payment.failed'];
}

// A queue a wrapper's callers name.
export async function listen(channel: amqp.Channel, queue: string) {
  await channel.consume(queue, () => {});
}

export async function main(channel: amqp.Channel) {
  await listen(channel, 'audit_queue');
}
"""

FILES = {
    "svc/package.json": '{"name": "svc"}',
    "svc/src/base.ts": BASE,
    "svc/src/service.ts": SERVICE,
    "svc/src/rabbit.ts": RABBIT,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class SubclassFieldTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_sites(self):
        # Each edge starts at the subclass that gives the value.
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.type,
                r.properties["line"],
                tuple(r.properties.get("argument_from", ())),
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
            and "rabbit.ts" not in r.source_match["qualified_name"]
        )
        self.assertEqual(
            edges,
            [
                ("audit.events", "CONSUMES", 13, ("svc/src/service.ts:13",)),
                ("local.events", "PUBLISHES", 30, ("svc/src/base.ts:30",)),
                ("orders.created", "CONSUMES", 7, ("svc/src/service.ts:7",)),
                ("payments.done", "PUBLISHES", 17, ("svc/src/service.ts:17",)),
            ],
        )

    def test_queue_consumers(self):
        # The queue and the bindings each subclass, or each caller, gives.
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.properties["line"],
                tuple(r.properties.get("argument_from", ())),
            )
            for r in self.output.relationships
            if r.type == "CONSUMES" and "rabbit.ts" in r.source_match["qualified_name"]
        )
        self.assertEqual(
            edges,
            [
                ("/audit_queue", 31, ("svc/src/rabbit.ts:31",)),
                ("/email_queue", 19, ("svc/src/rabbit.ts:19",)),
                ("events/payment.failed", 19, ("svc/src/rabbit.ts:19",)),
                ("events/payment.success", 19, ("svc/src/rabbit.ts:19",)),
            ],
        )

    def test_unread(self):
        # DynamicPublisher sets its topic in its constructor.
        self.assertEqual(
            self.output.metadata.custom_metrics["unread"],
            {"publish:destination_not_literal": 1},
        )
