"""Dapr pub/sub through its Python, JavaScript and Go SDKs: a topic is
"<pub/sub component>/<topic>" on the broker dapr."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from go_stubs import go_mod, go_stub_files, needs_go
from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = all(
    importlib.util.find_spec(name)
    for name in (
        "tree_sitter",
        "tree_sitter_python",
        "tree_sitter_javascript",
        "tree_sitter_go",
    )
)

PYTHON_PUBLISHER = """import os
from dapr.clients import DaprClient

PUBSUB = 'orderpubsub'

with DaprClient() as client:
    client.publish_event(pubsub_name=PUBSUB, topic_name='orders', data='{}')

other = DaprClient()
other.publish_events(PUBSUB, 'audit', data=[])
"""

PYTHON_SUBSCRIBERS = """from dapr.ext.fastapi import DaprApp
from dapr.ext.grpc import App
from fastapi import FastAPI

dapr_app = DaprApp(FastAPI())
app = App()


@dapr_app.subscribe(pubsub='orderpubsub', topic='orders')
def orders(event):
    pass


@app.subscribe(pubsub_name='orderpubsub', topic='audit')
def audit(event):
    pass
"""

# Same method names without Dapr mean nothing.
PYTHON_PLAIN = """class Bus:
    def publish_event(self, pubsub_name, topic_name): ...

bus = Bus()
bus.publish_event('orderpubsub', 'orders')
"""

JS_PUBLISHER = """import { DaprClient } from "@dapr/dapr";

const client = new DaprClient();
const topic = "orders";

export async function send(order) {
  await client.pubsub.publish("orderpubsub", topic, order);
}
"""

JS_SUBSCRIBER = """const { DaprServer } = require("@dapr/dapr");

const server = new DaprServer();
server.pubsub.subscribe("orderpubsub", "audit", async (data) => data);
"""

GO_PUBLISHER = """package main

import (
\t"context"

\tdapr "github.com/dapr/go-sdk/client"
)

const pubsub = "orderpubsub"

func main() {
\tclient, _ := dapr.NewClient()
\tclient.PublishEvent(context.Background(), pubsub, "audit", []byte("{}"))
}
"""

GO_SUBSCRIBER = """package main

import (
\t"context"

\t"github.com/dapr/go-sdk/client"
\t"github.com/dapr/go-sdk/service/common"
)

var sub = &common.Subscription{
\tPubsubName: "orderpubsub",
\tTopic:      "orders",
\tRoute:      "/orders",
}

func handle(ctx context.Context, e *common.TopicEvent) (bool, error) { return false, nil }

func main(s common.Service) {
\ts.AddTopicEventHandler(sub, handle)
\t_ = client.SubscriptionOptions{PubsubName: "orderpubsub", Topic: "audit"}
}
"""

DAPR = "github.com/dapr/go-sdk"

FILES = {
    **go_stub_files(),
    "py/publisher.py": PYTHON_PUBLISHER,
    "py/subscribers.py": PYTHON_SUBSCRIBERS,
    "py/plain.py": PYTHON_PLAIN,
    "js/publisher.js": JS_PUBLISHER,
    "js/subscriber.js": JS_SUBSCRIBER,
    "gopub/go.mod": go_mod("gopub", DAPR),
    "gopub/main.go": GO_PUBLISHER,
    "gosub/go.mod": go_mod("gosub", DAPR),
    "gosub/main.go": GO_SUBSCRIBER,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
@needs_typescript
class DaprTests(unittest.TestCase):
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
                r.source_match["qualified_name"].split("::")[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        audit = "dapr::message-destination::orderpubsub/audit"
        orders = "dapr::message-destination::orderpubsub/orders"
        self.assertEqual(
            edges,
            [
                (audit, "CONSUMES", "gosub/main.go", 20),
                (audit, "CONSUMES", "js/subscriber.js", 4),
                (audit, "CONSUMES", "py/subscribers.py", 14),
                (audit, "PUBLISHES", "gopub/main.go", 13),
                (audit, "PUBLISHES", "py/publisher.py", 10),
                (orders, "CONSUMES", "gosub/main.go", 10),
                (orders, "CONSUMES", "py/subscribers.py", 9),
                (orders, "PUBLISHES", "js/publisher.js", 7),
                (orders, "PUBLISHES", "py/publisher.py", 7),
            ],
        )


if __name__ == "__main__":
    unittest.main()
