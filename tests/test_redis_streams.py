"""Redis streams used as queues (service_contracts.redis_streams): redis-py
calls the scip-python index names, go-redis calls and argument structs from
the Go type checker's facts, and the argument shapes of ioredis and
node-redis."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.brokers import (
    redis_lists,
    redis_streams,
)
from deepthought.analysis.tools.service_contracts.brokers.redis_pubsub import (
    _stream_keys,
)
from go_stubs import go_mod, go_stub_files, needs_go

PYTHON = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
SCRIPT = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)
GO = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

PY_SOURCE = b"""
from redis import Redis

ORDERS = "orders"
r = Redis()

def place(order):
    r.xadd(ORDERS, {"id": order})

def work():
    r.xgroup_create(ORDERS, "billing", id="0", mkstream=True)
    r.xreadgroup("billing", "c1", {ORDERS: ">", "refunds": ">"}, count=10)
    r.xack(name=ORDERS, groupname="billing")
    r.xread(streams={"audit": "$"})

def unread(name):
    r.xadd(name, {})
"""

CLIENT = "scip-python python redis 5.0.1 `redis.commands.core`/StreamCommands#{}()."

GO_STREAMS = """package orders

import (
\t"context"

\t"github.com/redis/go-redis/v9"
)

const Orders = "orders"

func Run(ctx context.Context, rdb *redis.Client, name string) {
\trdb.XAdd(ctx, &redis.XAddArgs{Stream: Orders, Values: map[string]interface{}{"id": 1}})
\trdb.XGroupCreateMkStream(ctx, Orders, "billing", "0")
\trdb.XReadGroup(ctx, &redis.XReadGroupArgs{Group: "billing", Streams: []string{Orders, "refunds", ">", ">"}})
\trdb.XAck(ctx, Orders, "billing", "1-0")
\trdb.XAdd(ctx, &redis.XAddArgs{Stream: name})
}
"""


def _parse(language, suffix, source):
    from deepthought.analysis.tools.tree_sitter.syntax import make_parser, parse_source

    return parse_source(make_parser(language, suffix), language, suffix, source)


class CommandTests(unittest.TestCase):
    def test_go_arguments(self):
        self.assertEqual(redis_streams.go_arguments("XAck"), (("consume", 1),))
        self.assertEqual(
            redis_streams.go_arguments("XGroupCreateMkStream"), (("consume", 1),)
        )
        # XAdd and XReadGroup take an argument struct.
        self.assertEqual(redis_streams.go_arguments("XAdd"), ())
        self.assertEqual(redis_streams.go_arguments("Get"), ())

    def test_node_redis_4_command_map_symbols_name_the_method(self):
        from deepthought.analysis.tools.service_contracts.brokers.redis_pubsub import (
            _REDIS_METHOD,
        )

        found = _REDIS_METHOD.match(
            "scip-typescript npm @redis/client 1.5.8 dist/lib/client/"
            "`commands.d.ts`/_default.typeLiteral10:xAdd."
        )
        self.assertEqual(found.group(1), "@redis/client")
        self.assertEqual(found.group(2) or found.group(3), "xAdd")

    def test_first_half(self):
        self.assertEqual(redis_streams.first_half(["a", "b", ">", ">"]), ["a", "b"])
        self.assertIsNone(redis_streams.first_half(["a", "b", ">"]))


@unittest.skipUnless(PYTHON, "tree-sitter Python grammar is not installed")
class PythonStreamTests(unittest.TestCase):
    def test_python_endpoints(self):
        tree = _parse("python", ".py", PY_SOURCE)
        lines = {
            i + 1: (CLIENT.format(m),)
            for i, text in enumerate(PY_SOURCE.decode().split("\n"))
            for m in ("xadd", "xgroup_create", "xreadgroup", "xack", "xread")
            if f"r.{m}(" in text
        }
        endpoints, unread = redis_lists.python_endpoints(
            "worker.py",
            tree,
            PY_SOURCE,
            lambda file, line, column: lines.get(line, ()),
            "repo",
            [],
        )
        self.assertEqual(
            sorted((e.role, e.destination, e.line) for e in endpoints),
            [
                ("consume", "audit", 14),
                ("consume", "orders", 11),
                ("consume", "orders", 12),
                ("consume", "orders", 13),
                ("consume", "refunds", 12),
                ("publish", "orders", 8),
            ],
        )
        self.assertEqual({e.broker for e in endpoints}, {"redis-stream"})
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(17, "publish", "destination_not_literal")],
        )


@unittest.skipUnless(SCRIPT, "tree-sitter TypeScript grammar is not installed")
class ScriptArgumentTests(unittest.TestCase):
    SOURCE = b"""
r.xreadgroup("GROUP", "billing", "c1", "COUNT", 10, "STREAMS", "orders", "refunds", ">", ">");
r.xgroup("CREATE", "orders", "billing", "$", "MKSTREAM");
r.xgroup("DESTROY", "orders", "billing");
c.xReadGroup(commandOptions({ isolated: true }), "billing", "c1", [{ key: "orders", id: ">" }], { COUNT: 1 });
c.xRead({ key: "audit", id: "$" });
c.xAdd("orders", "*", { id: "1" });
"""

    def keys(self, line, client):
        tree = _parse("typescript", ".ts", self.SOURCE)
        content = self.SOURCE
        statements = tree.root_node.named_children
        call = statements[line].named_children[0]
        method = call.child_by_field_name("function").child_by_field_name("property")
        arguments = [
            a
            for a in call.child_by_field_name("arguments").named_children
            if a.type != "comment"
        ]

        def text(node):
            return content[node.start_byte : node.end_byte].decode()

        def values(node):
            if node is not None and node.type == "string":
                return [text(node)[1:-1]]
            return None

        return [
            (role, _stream_keys(kind, target, values, content))
            for role, kind, target in redis_streams.script_targets(
                text(method), arguments, client, text
            )
        ]

    def test_ioredis_tokens_after_streams(self):
        self.assertEqual(self.keys(0, "ioredis"), [("consume", ["orders", "refunds"])])

    def test_ioredis_group_create_and_others(self):
        self.assertEqual(self.keys(1, "ioredis"), [("consume", ["orders"])])
        self.assertEqual(self.keys(2, "ioredis"), [("consume", [])])

    def test_node_redis_entries_after_command_options(self):
        self.assertEqual(self.keys(3, "node-redis"), [("consume", ["orders"])])
        self.assertEqual(self.keys(4, "node-redis"), [("consume", ["audit"])])
        self.assertEqual(self.keys(5, "node-redis"), [("publish", ["orders"])])


@unittest.skipUnless(GO, "tree-sitter Go grammar is not installed")
@needs_go
class GoStreamTests(unittest.TestCase):
    def test_go_streams(self):
        files = {
            **go_stub_files(),
            "orders/go.mod": go_mod("orders", "github.com/redis/go-redis/v9"),
            "orders/orders.go": GO_STREAMS,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            output = asyncio.run(tool.analyze("r"))
        edges = sorted(
            (
                r.target_match["qualified_name"]
                .split("::", 1)[-1]
                .replace("::message-destination::", " "),
                r.type,
                r.properties["line"],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        add = "service-contracts.redis-stream-add"
        read = "service-contracts.redis-stream-read"
        self.assertEqual(
            edges,
            [
                ("redis-stream orders", "CONSUMES", 13, read),
                ("redis-stream orders", "CONSUMES", 14, read),
                ("redis-stream orders", "CONSUMES", 15, read),
                ("redis-stream orders", "PUBLISHES", 12, add),
                ("redis-stream refunds", "CONSUMES", 14, read),
            ],
        )
        unread = output.metadata.custom_metrics["unread"]
        self.assertEqual(unread.get("publish:destination_not_literal"), 1)


if __name__ == "__main__":
    unittest.main()
