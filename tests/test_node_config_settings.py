"""Destinations read from Node.js configuration packages: node-config's
documents and convict's schema (config_documents.NodeConfig,
ScriptSettings, and the TypeScript compiler's setting facts)."""

import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.environment.config_documents import (
    NodeConfig,
)

from deploy_tools_ready import needs_deploy_tools
from typescript_ready import needs_typescript

READY = all(
    importlib.util.find_spec(name)
    for name in ("tree_sitter", "tree_sitter_javascript", "tree_sitter_typescript")
)


def _write(root, files):
    for name, text in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            text if isinstance(text, str) else json.dumps(text), encoding="utf-8"
        )


def _environment(**set_):
    """resolve(name, fallback) for deployments setting ``set_``."""
    return lambda name, fallback, case_sensitive=True: set_.get(name, fallback)


class NodeConfigTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = self.directory.name
        _write(
            self.root,
            {
                "svc/package.json": {"name": "svc"},
                "svc/config/default.json": {
                    "queues": {"orders": "orders", "audit": "audit", "Mixed": "m"}
                },
                "svc/config/default.yaml": "queues:\n  audit: audit-yaml\n",
                "svc/config/production.json": {"queues": {"orders": "orders-prod"}},
                "svc/config/local.json": {"queues": {"local": "from-local"}},
                "svc/config/custom-environment-variables.json": {
                    "queues": {
                        "orders": "ORDERS_QUEUE",
                        "audit": {"__name": "AUDIT_QUEUE", "__format": "json"},
                    }
                },
                "svc/src/app.js": "",
                "other/package.json": {"name": "other"},
                "other/config/default.json": {"queues": {"orders": "x"}},
                "other/config/development.js": "module.exports = {};",
                "other/src/app.js": "",
            },
        )
        self.config = NodeConfig(self.root)

    def tearDown(self):
        self.directory.cleanup()

    def value(self, key, file="svc/src/app.js", **set_):
        found = self.config.setting(file, key, _environment(**set_))
        return None if found is None else found[0]

    def test_default_where_the_deployment_is_chosen_at_runtime(self):
        self.assertEqual(
            self.config.setting("svc/src/app.js", "queues.orders", _environment()),
            ("orders", "svc/config/default.json"),
        )

    def test_yaml_overrides_json_of_the_same_name(self):
        self.assertEqual(self.value("queues.audit"), "audit-yaml")

    def test_deployment_files_where_the_deployments_name_it(self):
        self.assertEqual(
            self.value("queues.orders", NODE_ENV="production"), "orders-prod"
        )
        self.assertEqual(
            self.value("queues.orders", NODE_CONFIG_ENV="production", NODE_ENV="x"),
            "orders-prod",
        )

    def test_local_file(self):
        self.assertEqual(self.value("queues.local"), "from-local")

    def test_mapped_variable_where_set(self):
        self.assertEqual(
            self.config.setting(
                "svc/src/app.js", "queues.orders", _environment(ORDERS_QUEUE="o2")
            ),
            ("o2", None),
        )
        # A variable read with a format is parsed, not taken as text.
        self.assertEqual(self.value("queues.audit", AUDIT_QUEUE='"a2"'), "audit-yaml")

    def test_node_config_variable(self):
        self.assertEqual(
            self.value("queues.orders", NODE_CONFIG='{"queues": {"orders": "nc"}}'),
            "nc",
        )

    def test_keys_are_case_sensitive(self):
        self.assertEqual(self.value("queues.Mixed"), "m")
        self.assertIsNone(self.value("queues.mixed"))

    def test_unread_format_leaves_settings_unknown(self):
        self.assertEqual(self.value("queues.orders", "other/src/app.js"), "x")
        self.assertIsNone(
            self.value("queues.orders", "other/src/app.js", NODE_ENV="development")
        )

    def test_configuration_directory_variable(self):
        _write(self.root, {"svc/settings/default.json": {"queues": {"orders": "s"}}})
        self.assertEqual(self.value("queues.orders", NODE_CONFIG_DIR="./settings"), "s")
        self.assertIsNone(self.value("queues.orders", NODE_CONFIG_DIR="/etc/app"))


WORKER = """const config = require('config');
const amqp = require('amqplib');

class DataQueue {
  async init() {
    this.channel = await (await amqp.connect('amqp://h')).createChannel();
  }
  send(msg) {
    this.channel.sendToQueue(config.get('queues.data'), Buffer.from(msg));
    this.channel.sendToQueue(config.queues.status, Buffer.from(msg));
    this.channel.sendToQueue(config.get('queues.missing'), Buffer.from(msg));
  }
}
module.exports = DataQueue;
"""

CONVICT = """import convict from "convict";

const config = convict({
  env: { format: ["production", "development"], default: "development", env: "NODE_ENV" },
  rabbitmq: {
    topics: {
      product: { doc: "topic", format: String, default: "product.topic", env: "PRODUCT_TOPIC" },
    },
    queues: {
      confirmation: { format: String, default: "confirmation.queue", env: "CONFIRMATION_QUEUE" },
    },
    routingKeys: {
      stock: { format: String, default: "stock.key" },
    },
  },
});

config.loadFile(`./config/${config.get("env")}.json`);

export default config;
"""

RABBIT = """import amqp from "amqplib";
import config from "./config";

interface RabbitConfig {
  topics: { product: string };
  queues: { confirmation: string };
  routingKeys: { stock: string };
}

export class Rabbit {
  private readonly config: RabbitConfig;
  private channel: any;

  constructor() {
    this.config = config.get("rabbitmq") as RabbitConfig;
  }

  async start() {
    this.channel = await (await amqp.connect("amqp://h")).createChannel();
    const { queues } = this.config;
    await this.channel.consume(queues.confirmation, () => {});
  }

  send(body: Buffer) {
    this.channel.publish(this.config.topics.product, this.config.routingKeys.stock, body);
  }
}
"""

# A convict instance whose file loads a fixed file: its defaults may not
# be the values.
LOADED = """import convict from "convict";

const conf = convict({ queue: { format: String, default: "loaded.queue" } });
conf.loadFile("./config.json");
export default conf;
"""

LOADED_USER = """import amqp from "amqplib";
import conf from "./loaded";

export async function send(body: Buffer) {
  const channel = await (await amqp.connect("amqp://h")).createChannel();
  channel.sendToQueue(conf.get("queue"), body);
}
"""

# A module of the repository named config (through baseUrl) is not the
# package.
LOCAL = """import config from "config";
import amqp from "amqplib";

export async function send(body: Buffer) {
  const channel = await (await amqp.connect("amqp://h")).createChannel();
  channel.sendToQueue(config.get("queues.data"), body);
}
"""

COMPOSE = """services:
  worker:
    build: ./worker
    environment:
      STATUS_QUEUE: status-v2
  api:
    build: ./api
    environment:
      CONFIRMATION_QUEUE: confirmation-v2
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
@needs_deploy_tools
class SettingDestinationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        _write(
            self.root,
            {
                "worker/package.json": {"name": "worker"},
                "worker/config/default.json": {
                    "queues": {"data": "DOC-DATA", "status": "DOC-STATUS"}
                },
                "worker/config/production.json": {"queues": {"data": "PROD-DATA"}},
                "worker/config/custom-environment-variables.json": {
                    "queues": {"status": "STATUS_QUEUE"}
                },
                "worker/src/queue.js": WORKER,
                "api/package.json": {"name": "api"},
                "api/tsconfig.json": {"compilerOptions": {"strict": True}},
                "api/src/config.ts": CONVICT,
                "api/src/rabbit.ts": RABBIT,
                "api/src/loaded.ts": LOADED,
                "api/src/loaded-user.ts": LOADED_USER,
                "local/package.json": {"name": "local"},
                "local/tsconfig.json": {"compilerOptions": {"baseUrl": "src"}},
                "local/config/default.json": {"queues": {"data": "WRONG"}},
                "local/src/config.ts": "export default { get: (k: string) => k };\n",
                "local/src/send.ts": LOCAL,
                "compose.yaml": COMPOSE,
            },
        )
        self.tool = ServiceContractTool(self.root)
        self.output = asyncio.run(self.tool.analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_facts_name_the_package_the_compiler_resolves(self):
        files = [
            "worker/src/queue.js",
            "api/src/rabbit.ts",
            "api/src/loaded-user.ts",
            "local/src/send.ts",
        ]
        facts = ts_facts.collect(self.root, files)
        read = {
            (file, s.package, s.key)
            for file, spans in facts.settings.items()
            for s in spans.values()
        }
        self.assertIn(("worker/src/queue.js", "config", "queues.data"), read)
        self.assertIn(("api/src/rabbit.ts", "convict", "rabbitmq.topics.product"), read)
        self.assertFalse([r for r in read if r[0] == "local/src/send.ts"])
        # A loaded fixed file may change any setting.
        self.assertFalse([r for r in read if r[0] == "api/src/loaded-user.ts"])

    def test_edges(self):
        edges = sorted(
            (
                r.type,
                r.target_match["qualified_name"].split("::")[-1],
                r.properties["file"] if "file" in r.properties else None,
                tuple(r.properties.get("config_keys", ())),
                tuple(r.properties.get("config_files", ())),
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            [e[:2] + e[3:] for e in edges],
            [
                # The deployment sets the variable the schema reads.
                ("CONSUMES", "/confirmation-v2", (), ()),
                # The deployment name is chosen at runtime: the default.
                (
                    "PUBLISHES",
                    "/DOC-DATA",
                    ("queues.data",),
                    ("worker/config/default.json",),
                ),
                # The repository's own config module returns its key: the
                # queue is named by the key, not by the package's documents.
                ("PUBLISHES", "/queues.data", (), ()),
                ("PUBLISHES", "/status-v2", (), ()),
                (
                    "PUBLISHES",
                    "product.topic/stock.key",
                    ("rabbitmq.routingKeys.stock", "rabbitmq.topics.product"),
                    ("api/src/config.ts",),
                ),
            ],
        )
        unread = sorted((u.file, u.line) for u in self.tool.last_messages[1])
        self.assertEqual(
            unread,
            [
                ("api/src/loaded-user.ts", 6),
                ("worker/src/queue.js", 11),
            ],
        )


if __name__ == "__main__":
    unittest.main()
