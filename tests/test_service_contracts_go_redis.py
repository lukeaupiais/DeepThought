"""go-redis pub/sub channels, read from the Go type checker's facts."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis_tools import ServiceContractTool
from go_stubs import go_mod, go_stub_files, needs_go

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

EVENTS = """package events

import (
\t"context"

\t"github.com/redis/go-redis/v9"
)

const Updates = "chan:updates"

func Run(ctx context.Context, rdb *redis.Client, topic string) {
\trdb.Publish(ctx, Updates, "x")
\trdb.Subscribe(ctx, Updates)
\trdb.Subscribe(ctx, topic)
\trdb.PSubscribe(ctx, "chan:*")
\trdb.Publish(ctx, "chan:"+topic, "x")
}
"""

FILES = {
    **go_stub_files(),
    "events/go.mod": go_mod("events", "github.com/redis/go-redis/v9"),
    "events/events.go": EVENTS,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoRedisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        cls.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_channels(self):
        edges = sorted(
            (
                r.target_match["qualified_name"]
                .split("::", 1)[-1]
                .replace("::message-destination::", " "),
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
                ("redis chan:*", "CONSUMES", "go-redis", 15),
                ("redis chan:*", "PUBLISHES", "go-redis", 16),
                ("redis chan:updates", "CONSUMES", "go-redis", 13),
                ("redis chan:updates", "PUBLISHES", "go-redis", 12),
            ],
        )

    def test_unread(self):
        unread = self.output.metadata.custom_metrics["unread"]
        self.assertIsNone(unread.get("consume:channel_pattern"))
        self.assertEqual(unread.get("consume:destination_not_literal"), 1)


if __name__ == "__main__":
    unittest.main()
