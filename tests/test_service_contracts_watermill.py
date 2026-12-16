"""Go Watermill topics, read from go/types facts: Pub/Sub publishes and
subscriptions, and message.Router handlers."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

from go_stubs import go_mod, go_stub_files, needs_go

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

WATERMILL = "github.com/ThreeDotsLabs/watermill"
KAFKA = "github.com/ThreeDotsLabs/watermill-kafka/v3"

PRODUCER = """package producer

import (
\t"context"

\t"github.com/ThreeDotsLabs/watermill-kafka/v3/pkg/kafka"
\t"github.com/ThreeDotsLabs/watermill/components/cqrs"
\t"github.com/ThreeDotsLabs/watermill/message"
)

const Posts = "posts_published"

func publish(p message.Publisher, k *kafka.Publisher, bus *cqrs.EventBus) {
\tp.Publish(Posts, message.NewMessage("1", nil))
\tk.Publish("audit", message.NewMessage("2", nil))
\t// A CQRS bus names no topic: its argument is the event.
\tbus.Publish(context.Background(), "posts_published")
}
"""

CONSUMER = """package consumer

import (
\t"context"

\t"github.com/ThreeDotsLabs/watermill/message"
)

func count(msg *message.Message) ([]*message.Message, error) { return nil, nil }
func feed(msg *message.Message) error                         { return nil }

func route(r *message.Router, s message.Subscriber, p message.Publisher) {
\tr.AddHandler("counter", "posts_published", s, "posts_count", p, count)
\tr.AddConsumerHandler("feed", "posts_published", s, feed)
\tr.AddNoPublisherHandler("audit", "audit", s, feed)
\ts.Subscribe(context.Background(), "posts_count")
}
"""

# Same method names without Watermill mean nothing.
PLAIN = """package plain

type bus struct{}

func (b *bus) Publish(topic string, v ...any) error { return nil }

func run(b *bus) {
\tb.Publish("posts_published")
}
"""

FILES = {
    **go_stub_files(),
    "producer/go.mod": go_mod("producer", WATERMILL, KAFKA),
    "producer/main.go": PRODUCER,
    "consumer/go.mod": go_mod("consumer", WATERMILL),
    "consumer/main.go": CONSUMER,
    "plain/go.mod": "module plain\n",
    "plain/main.go": PLAIN,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class WatermillTests(unittest.TestCase):
    def test_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::", 1)[-1],
                r.type,
                r.properties["client"],
                r.source_match["qualified_name"].split("::")[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                (
                    "watermill::message-destination::audit",
                    "CONSUMES",
                    "watermill",
                    "consumer/main.go",
                    15,
                ),
                (
                    "watermill::message-destination::audit",
                    "PUBLISHES",
                    "watermill",
                    "producer/main.go",
                    15,
                ),
                (
                    "watermill::message-destination::posts_count",
                    "CONSUMES",
                    "watermill",
                    "consumer/main.go",
                    16,
                ),
                (
                    "watermill::message-destination::posts_count",
                    "PUBLISHES",
                    "watermill",
                    "consumer/main.go",
                    13,
                ),
                (
                    "watermill::message-destination::posts_published",
                    "CONSUMES",
                    "watermill",
                    "consumer/main.go",
                    13,
                ),
                (
                    "watermill::message-destination::posts_published",
                    "CONSUMES",
                    "watermill",
                    "consumer/main.go",
                    14,
                ),
                (
                    "watermill::message-destination::posts_published",
                    "PUBLISHES",
                    "watermill",
                    "producer/main.go",
                    14,
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
