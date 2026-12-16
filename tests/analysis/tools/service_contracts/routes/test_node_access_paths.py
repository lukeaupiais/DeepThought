"""Node messaging clients a file uses but does not make: kafkajs and amqplib
calls found by Jelly's access-path patterns (js_callgraph.pattern_matches)."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.adapters.languages.typescript import callgraph as js_callgraph
from deepthought.analysis.tools.service_contracts.brokers.messaging import (
    _NEST_CLIENT_METHOD,
)
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.core.tools.evidence import get_rule

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_javascript")
    and importlib.util.find_spec("tree_sitter_typescript")
)


def _jelly():
    try:
        return js_callgraph.locate_jelly()
    except js_callgraph.JellyUnavailable:
        return None


CLIENT = """const { Kafka } = require('kafkajs');
const amqp = require('amqplib');

const Redis = require('ioredis');
const { createClient } = require('redis');
const { Client } = require('@stomp/stompjs');

const kafka = new Kafka({ clientId: 'shop', brokers: ['kafka:9092'] });

module.exports.cache = new Redis();
module.exports.redis = createClient();
module.exports.stomp = new Client({ brokerURL: 'ws://broker/ws' });

module.exports.kafka = kafka;
module.exports.TOPIC = 'orders';
module.exports.channel = async () => {
  const connection = await amqp.connect('amqp://rabbitmq');
  return connection.createChannel();
};
"""

SERVICE = """import { kafka, channel, TOPIC, cache, redis, stomp } from './client';

const producer = kafka.producer();
const consumer = kafka.consumer({ groupId: 'billing' });

export async function run() {
  await producer.send({ topic: TOPIC, messages: [] });
  await consumer.subscribe({ topics: ['payments'] });
  const ch = await channel();
  ch.publish('events', 'order.created', Buffer.from('x'));
  await ch.consume('invoices', () => {});
  await cache.publish('prices', 'x');
  const subscriber = redis.duplicate();
  await subscriber.subscribe('stock', () => {});
  stomp.publish({ destination: '/topic/orders' });
  stomp.subscribe('/queue/replies', () => {});
  // Not clients: objects of the file's own with the same methods.
  const outbox = { send: (message: object) => message };
  outbox.send({ topic: 'drafts' });
  const bus = { publish: (name: string, value: string) => name + value };
  bus.publish('local', 'x');
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@unittest.skipUnless(_jelly(), "the pinned Jelly is not installed")
@needs_typescript
class AccessPathClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        files = {
            "shop/package.json": '{"name": "shop"}',
            "shop/src/client.js": CLIENT,
            "shop/src/service.ts": SERVICE,
        }
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        cls.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_sites(self):
        edges = sorted(
            (
                r.target_match["qualified_name"]
                .split("::", 1)[-1]
                .replace("::message-destination::", " "),
                r.type,
                r.properties["rule_id"],
                r.properties["line"],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                (
                    "amqp /invoices",
                    "CONSUMES",
                    "service-contracts.amqplib-consume-access-path",
                    11,
                ),
                (
                    "amqp events/order.created",
                    "PUBLISHES",
                    "service-contracts.amqplib-publish-access-path",
                    10,
                ),
                (
                    "kafka orders",
                    "PUBLISHES",
                    "service-contracts.kafkajs-send-access-path",
                    7,
                ),
                (
                    "kafka payments",
                    "CONSUMES",
                    "service-contracts.kafkajs-subscribe-access-path",
                    8,
                ),
                (
                    "redis prices",
                    "PUBLISHES",
                    "service-contracts.ioredis-publish-access-path",
                    12,
                ),
                (
                    "redis stock",
                    "CONSUMES",
                    "service-contracts.node-redis-subscribe-access-path",
                    14,
                ),
                (
                    "stomp /queue/replies",
                    "CONSUMES",
                    "service-contracts.stompjs-subscribe-access-path",
                    16,
                ),
                (
                    "stomp /topic/orders",
                    "PUBLISHES",
                    "service-contracts.stompjs-send-access-path",
                    15,
                ),
            ],
        )
        self.assertNotIn("jelly_patterns_failed", self.output.metadata.custom_metrics)

    def test_rules(self):
        for rule_id in (
            "service-contracts.kafkajs-send-access-path",
            "service-contracts.kafkajs-subscribe-access-path",
            "service-contracts.amqplib-publish-access-path",
            "service-contracts.amqplib-consume-access-path",
            "service-contracts.ioredis-publish-access-path",
            "service-contracts.node-redis-subscribe-access-path",
            "service-contracts.stompjs-send-access-path",
            "service-contracts.stompjs-subscribe-access-path",
            "service-contracts.rx-stomp-watch-access-path",
            "service-contracts.nestjs-client-send-symbol",
        ):
            self.assertEqual(get_rule(rule_id).evidence_type, "pattern_matched")


SERVER = """const express = require('express');
const routes = require('./routes');

const app = express();
routes(app);
app.listen(3000);
"""

ROUTES = """const users = require('./users');

module.exports = function (app) {
  app.get('/users/:id', users.show);
  app.post('/users', users.create);
  app.route('/articles/:id').put(users.show).delete(users.show);
  // A setting read, not a route: no handler.
  app.get('env');
};
"""

USERS = """exports.show = function show(req, res) {};
exports.create = function create(req, res) {};
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@unittest.skipUnless(_jelly(), "the pinned Jelly is not installed")
@needs_typescript
class AccessPathRouteTests(unittest.TestCase):
    def test_routes_on_an_app_passed_to_a_module(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in {
                "web/package.json": '{"name": "web"}',
                "web/server.js": SERVER,
                "web/routes.js": ROUTES,
                "web/users.js": USERS,
            }.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
        _, routes, _, _, _ = tool.last_facts
        self.assertEqual(
            sorted((r.line, r.methods, r.path, r.found_by) for r in routes),
            [
                (4, ("GET",), "/users/{var}", "access-path"),
                (5, ("POST",), "/users", "access-path"),
                (6, ("DELETE",), "/articles/{var}", "access-path"),
                (6, ("PUT",), "/articles/{var}", "access-path"),
            ],
        )
        self.assertEqual(
            get_rule("service-contracts.express-route-access-path").evidence_type,
            "pattern_matched",
        )


class NestClientSymbolTests(unittest.TestCase):
    def test_client_methods(self):
        # scip-typescript's symbols for a client's send and emit, and for
        # a method of another type with the same name.
        prefix = "scip-typescript npm @nestjs/microservices 12.2.0 client/"
        for symbol, matched in (
            (prefix + "`client-proxy.d.ts`/ClientProxy#send().", True),
            (prefix + "`client-kafka.d.ts`/ClientKafka#emit().", True),
            (prefix + "`client-proxy.d.ts`/ClientProxy#connect().", False),
            ("scip-typescript npm shop 1.0.0 src/`bus.ts`/Bus#send().", False),
        ):
            self.assertEqual(bool(_NEST_CLIENT_METHOD.match(symbol)), matched, symbol)


if __name__ == "__main__":
    unittest.main()
