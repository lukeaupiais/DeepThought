"""Redis pub/sub channels: ioredis calls the TypeScript checker resolves
(service_contracts.redis_pubsub)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

import deepthought
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.core.tools.evidence import get_rule
from typescript_ready import needs_typescript

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript")
    and importlib.util.find_spec("google.protobuf")
)

# The part of ioredis's declarations the code calls.
IOREDIS = """
export default class Redis {
  constructor(url?: string);
  publish(channel: string, message: string): Promise<number>;
  subscribe(...channels: string[]): Promise<unknown>;
  psubscribe(...patterns: string[]): Promise<unknown>;
  lpush(key: string, ...values: string[]): Promise<number>;
  brpop(key: string, timeout: number): Promise<[string, string] | null>;
}
export { Redis };
"""

CHANNELS = """
export const InstanceUpdates = "chan:instance-updates";
export const PrebuildUpdates = "chan:prebuild-updates";
export const HeadlessUpdates = "chan:headless";
"""

PUBLISHER = """
import { Redis } from "ioredis";
import { InstanceUpdates } from "@shop/protocol/lib/channels";

export class Publisher {
  constructor(private readonly redis: Redis) {}

  async instance(update: string) {
    await this.redis.publish(InstanceUpdates, update);
  }
}
"""

SUBSCRIBER = """
import Redis from "ioredis";
import { InstanceUpdates, PrebuildUpdates } from "@shop/protocol/lib/channels";

export class Subscriber {
  private readonly redis = new Redis();

  async start(topic: string) {
    const channels = [InstanceUpdates, PrebuildUpdates];
    for (const chan of channels) {
      await this.redis.subscribe(chan);
    }
    await this.redis.subscribe(topic);
    await this.redis.psubscribe("chan:*");
  }
}
"""

# The index names the client's methods but not the constant (a workspace
# package's built lib/ is not there): the import is followed by syntax. A
# channel with a variable suffix is the family chan:*.
OTHER = """
import { Redis } from "ioredis";
import { HeadlessUpdates } from "@shop/protocol/lib/channels";

export class Other {
  constructor(private readonly redis: Redis) {}
  async headless(update: string) {
    await this.redis.publish(HeadlessUpdates, update);
  }
  async workspace(id: string, update: string) {
    await this.redis.publish(`chan:${id}`, update);
  }
}
"""

# The package's entry point is its unbuilt lib/index.js: the source under
# the tsconfig's one include directory, a barrel whose export * is followed.
BARREL = """
import { Redis } from "ioredis";
import { WorkspaceUpdates } from "@shop/protocol";

export class Barrel {
  constructor(private readonly redis: Redis) {}
  async workspace(update: string) {
    await this.redis.publish(WorkspaceUpdates, update);
  }
}
"""

# The index names nothing here (ioredis was not installed, or the client
# came through a dependency-injection token): the declared type says it.
INJECTED = """
import { inject } from "inversify";
import { Redis } from "ioredis";
import { InstanceUpdates } from "@shop/protocol/lib/channels";

export class Injected {
  @inject(Redis) protected redis: Redis;
  constructor(private readonly other: Other, label: Redis) {}
  async run(update: string) {
    await this.redis.publish(InstanceUpdates, update);
    const limiter = new Limiter({ storeClient: this.redis });
    return this.redis.get("k");
  }
}
"""

# A list used as a queue: the key is the queue a push publishes to and a
# pop consumes from.
QUEUE = """
import { Redis } from "ioredis";

export class Queue {
  constructor(private readonly redis: Redis) {}
  async push(job: string) {
    await this.redis.lpush("jobs", job);
  }
  async next() {
    return this.redis.brpop("jobs", 0);
  }
}
"""

# Not a Redis client: the same call names nothing.
LOOKALIKE = """
class Bus { publish(channel: string, message: string) {} }
new Bus().publish("chan:instance-updates", "x");
"""

TSCONFIG = '{"compilerOptions": {"strict": true, "esModuleInterop": true}}'
FILES = {
    "protocol/package.json": '{"name": "@shop/protocol", "main": "./lib/index.js"}',
    "protocol/tsconfig.json": '{"compilerOptions": {"outDir": "lib"}, "include": ["src"]}',
    "protocol/src/index.ts": 'export * from "./redis";\n',
    "protocol/src/redis.ts": 'export const WorkspaceUpdates = "chan:workspace";\n',
    "server/src/barrel.ts": BARREL,
    "server/src/injected.ts": INJECTED,
    "protocol/lib/channels.ts": CHANNELS,
    "server/package.json": '{"name": "server", "dependencies": '
    '{"ioredis": "5", "@shop/protocol": "workspace:*"}}',
    "server/src/other.ts": OTHER,
    "server/tsconfig.json": TSCONFIG,
    "server/src/publisher.ts": PUBLISHER,
    "server/src/subscriber.ts": SUBSCRIBER,
    "server/src/lookalike.ts": LOOKALIKE,
    "server/src/queue.ts": QUEUE,
}


IOREDIS_SYMBOL = "scip-typescript npm ioredis 5.3.2 `built/Redis.d.ts`/Redis#"
PROTOCOL = "scip-typescript npm @shop/protocol 1.0.0 lib/`channels.ts`/"
# (file, line text, name, symbol, definition, nth occurrence on the line)
OCCURRENCES = [
    ("protocol/lib/channels.ts", "InstanceUpdates =", "InstanceUpdates",
     PROTOCOL + "InstanceUpdates.", True, 0),
    ("protocol/lib/channels.ts", "PrebuildUpdates =", "PrebuildUpdates",
     PROTOCOL + "PrebuildUpdates.", True, 0),
    ("server/src/publisher.ts", ".publish(", "publish",
     IOREDIS_SYMBOL + "publish().", False, 0),
    ("server/src/publisher.ts", ".publish(", "InstanceUpdates",
     PROTOCOL + "InstanceUpdates.", False, 0),
    ("server/src/subscriber.ts", "const channels", "channels", "local 1", True, 0),
    ("server/src/subscriber.ts", "const channels", "InstanceUpdates",
     PROTOCOL + "InstanceUpdates.", False, 0),
    ("server/src/subscriber.ts", "const channels", "PrebuildUpdates",
     PROTOCOL + "PrebuildUpdates.", False, 0),
    ("server/src/subscriber.ts", "for (const chan", "chan", "local 2", True, 0),
    ("server/src/subscriber.ts", "for (const chan", "channels", "local 1", False, 0),
    ("server/src/subscriber.ts", "subscribe(chan)", "subscribe",
     IOREDIS_SYMBOL + "subscribe().", False, 0),
    ("server/src/subscriber.ts", "subscribe(chan)", "chan", "local 2", False, 0),
    ("server/src/subscriber.ts", "async start(", "topic", "local 3", True, 0),
    ("server/src/subscriber.ts", "subscribe(topic)", "subscribe",
     IOREDIS_SYMBOL + "subscribe().", False, 0),
    ("server/src/subscriber.ts", "subscribe(topic)", "topic", "local 3", False, 0),
    ("server/src/subscriber.ts", "psubscribe(", "psubscribe",
     IOREDIS_SYMBOL + "psubscribe().", False, 0),
    ("server/src/other.ts", "publish(HeadlessUpdates", "publish",
     IOREDIS_SYMBOL + "publish().", False, 0),
    ("server/src/other.ts", "publish(`chan", "publish",
     IOREDIS_SYMBOL + "publish().", False, 0),
    ("server/src/barrel.ts", "publish(Workspace", "publish",
     IOREDIS_SYMBOL + "publish().", False, 0),
    ("server/src/queue.ts", ".lpush(", "lpush",
     IOREDIS_SYMBOL + "lpush().", False, 0),
    ("server/src/queue.ts", ".brpop(", "brpop",
     IOREDIS_SYMBOL + "brpop().", False, 0),
    ("server/src/lookalike.ts", ".publish(", "publish",
     "scip-typescript npm server 1 src/`lookalike.ts`/Bus#publish().", False, 0),
]  # fmt: skip


def _index(root, directory):
    """A scip-typescript index of OCCURRENCES."""
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-typescript"
    index.metadata.tool_info.version = "0.4.0"
    documents = {}
    for file, marker, text, symbol, definition, nth in OCCURRENCES:
        lines = (root / file).read_text().split("\n")
        row = next(i for i, line in enumerate(lines) if marker in line)
        column = -1
        for _ in range(nth + 1):
            column = lines[row].index(text, column + 1)
        if file not in documents:
            documents[file] = index.documents.add(relative_path=file)
            documents[file].position_encoding = 2
        documents[file].occurrences.add(
            symbol=symbol,
            range=[row, column, column + len(text)],
            symbol_roles=wire.Definition if definition else 0,
        )
    for file in FILES:
        if file.endswith(".ts") and file not in documents:
            documents[file] = index.documents.add(relative_path=file)
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


@unittest.skipUnless(READY, "tree-sitter grammars or protobuf are not installed")
@needs_typescript
class RedisPubSubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name) / "ws"
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        indexes = [_index(root, cls.directory.name)]
        cls.output = asyncio.run(
            ServiceContractTool(root).analyze("r", scip_indexes=indexes)
        )

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_datastore_uses(self):
        uses = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.properties["method"],
                r.properties["line"],
                r.properties["client"],
            )
            for r in self.output.relationships
            if r.type == "USES_DATASTORE"
        )
        self.assertEqual(
            uses,
            [
                ("server/src/barrel.ts", "publish", 8, "ioredis"),
                ("server/src/injected.ts", "get", 12, "ioredis"),
                ("server/src/injected.ts", "passed", 11, "ioredis"),
                ("server/src/injected.ts", "publish", 10, "ioredis"),
                ("server/src/other.ts", "publish", 8, "ioredis"),
                ("server/src/other.ts", "publish", 11, "ioredis"),
                ("server/src/publisher.ts", "publish", 9, "ioredis"),
                ("server/src/queue.ts", "brpop", 10, "ioredis"),
                ("server/src/queue.ts", "lpush", 7, "ioredis"),
                ("server/src/subscriber.ts", "psubscribe", 14, "ioredis"),
                ("server/src/subscriber.ts", "subscribe", 11, "ioredis"),
                ("server/src/subscriber.ts", "subscribe", 13, "ioredis"),
            ],
        )

    def test_channels(self):
        edges = sorted(
            (
                r.target_match["qualified_name"]
                .split("::", 1)[-1]
                .replace("::message-destination::", " "),
                r.type,
                r.properties["client"],
                r.source_match["qualified_name"].split("::")[1],
                r.properties["line"],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                ("redis chan:*", "CONSUMES", "ioredis", "server/src/subscriber.ts", 14),
                ("redis chan:*", "PUBLISHES", "ioredis", "server/src/other.ts", 11),
                (
                    "redis chan:headless",
                    "PUBLISHES",
                    "ioredis",
                    "server/src/other.ts",
                    8,
                ),
                (
                    "redis chan:instance-updates",
                    "CONSUMES",
                    "ioredis",
                    "server/src/subscriber.ts",
                    11,
                ),
                (
                    "redis chan:instance-updates",
                    "PUBLISHES",
                    "ioredis",
                    "server/src/publisher.ts",
                    9,
                ),
                (
                    "redis chan:instance-updates",
                    "PUBLISHES",
                    "ioredis-declared",
                    "server/src/injected.ts",
                    10,
                ),
                (
                    "redis chan:prebuild-updates",
                    "CONSUMES",
                    "ioredis",
                    "server/src/subscriber.ts",
                    11,
                ),
                (
                    "redis chan:workspace",
                    "PUBLISHES",
                    "ioredis",
                    "server/src/barrel.ts",
                    8,
                ),
                (
                    "redis-list jobs",
                    "CONSUMES",
                    "redis-list",
                    "server/src/queue.ts",
                    10,
                ),
                (
                    "redis-list jobs",
                    "PUBLISHES",
                    "redis-list",
                    "server/src/queue.ts",
                    7,
                ),
            ],
        )

    def test_list_queue_rules(self):
        rules = {
            (r.type, r.properties["rule_id"])
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
            and "redis-list" in r.target_match["qualified_name"]
        }
        self.assertEqual(
            rules,
            {
                ("PUBLISHES", "service-contracts.redis-list-push"),
                ("CONSUMES", "service-contracts.redis-list-pop"),
            },
        )

    def test_unread(self):
        unread = self.output.metadata.custom_metrics["unread"]
        self.assertIsNone(unread.get("consume:channel_pattern"))
        self.assertEqual(unread.get("consume:destination_not_literal"), 1)

    def test_rules(self):
        for rule_id in (
            "service-contracts.ioredis-publish",
            "service-contracts.ioredis-subscribe",
            "service-contracts.node-redis-publish",
            "service-contracts.go-redis-publish",
            "service-contracts.go-redis-subscribe",
        ):
            self.assertEqual(get_rule(rule_id).evidence_type, "pattern_matched")


if __name__ == "__main__":
    unittest.main()
