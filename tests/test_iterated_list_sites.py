"""A messaging site whose destination is a callback's or a comprehension's
element over a list of names is a site for each name."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_javascript"
)

CONSUMER = """
import amqp from "amqplib";

export async function start() {
  const connection = await amqp.connect("amqp://localhost");
  const queues = ["orders", "payments"];
  queues.forEach(async (queue) => {
    const channel = await connection.createChannel();
    await channel.assertQueue(queue);
    channel.consume(queue, (msg) => channel.ack(msg));
  });
}
"""

PRODUCER = """
import amqp from "amqplib";

export async function send() {
  const connection = await amqp.connect("amqp://localhost");
  const channel = await connection.createChannel();
  channel.sendToQueue("payments", Buffer.from("{}"));
}
"""

PYTHON = """
import pika

connection = pika.BlockingConnection()
channel = connection.channel()
tags = [channel.basic_consume(queue=q, on_message_callback=print) for q in ["mail", "sms"]]
"""


def _write(root, files):
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class IteratedListSiteTests(unittest.TestCase):
    def test_each_item_is_a_site(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                {
                    "worker/package.json": '{"dependencies": {"amqplib": "*"}}',
                    "worker/consumer.js": CONSUMER,
                    "api/package.json": '{"dependencies": {"amqplib": "*"}}',
                    "api/producer.js": PRODUCER,
                    "notify/requirements.txt": "pika\n",
                    "notify/main.py": PYTHON,
                },
            )
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
            sites, unread = tool.last_messages
        self.assertEqual(
            sorted((e.file, e.role, e.destination) for e in sites),
            [
                ("api/producer.js", "publish", "/payments"),
                ("notify/main.py", "consume", "/mail"),
                ("notify/main.py", "consume", "/sms"),
                ("worker/consumer.js", "consume", "/orders"),
                ("worker/consumer.js", "consume", "/payments"),
            ],
        )
        self.assertEqual(unread, [])


if __name__ == "__main__":
    unittest.main()
