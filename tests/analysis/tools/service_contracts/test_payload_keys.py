"""The keys of the literal a published message is built from (``PayloadKeys``)."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.brokers.messaging import PayloadKeys

FILES = {
    "a.py": (
        "def announce(item_id):\n"
        '    producer.send("price-changed", json.dumps({"id": item_id, "price": 3}).encode())\n'
        "def plain(x):\n"
        '    producer.send("t", value={"id": x}, headers=[("a", b"1")])\n'
        "def unknown(x):\n"
        '    producer.send("t", value={**x, "id": 1})\n'
    ),
    "a.ts": (
        "export async function go(id: string) {\n"
        "  await producer.send({ topic: 'x', messages: [{ value: JSON.stringify({ id, price: 2 }) }] });\n"
        "  channel.publish('ex', 'k', Buffer.from(JSON.stringify({ orderId: id })), { persistent: true });\n"
        "  client.emit('created', { id, 'total-price': 3 });\n"
        "  client.emit('spread', { ...rest });\n"
        "  client.emit('built', event);\n"
        "}\n"
    ),
    "b.py": (
        "with DaprClient() as client:\n"
        "    for i in range(1, 10):\n"
        "        order = {'orderId': i}\n"
        "        client.publish_event(topic_name='orders', data=json.dumps(order))\n"
    ),
    "b.js": (
        "async function main() {\n"
        "  const order = { orderId: 1 };\n"
        "  await client.pubsub.publish(pubSubName, pubSubTopic, order);\n"
        "}\n"
    ),
    "b.go": (
        "package a\n\n"
        "func main() {\n"
        '\torder := map[string]any{"orderId": 1}\n'
        "\torder = other()\n"
        '\tclient.PublishEvent(ctx, "p", "t", order)\n'
        "}\n"
    ),
    "a.go": (
        "package a\n\n"
        "func Go(id string) {\n"
        '\tch.Publish("ex", "k", false, false, amqp.Publishing{Body: mustJSON(map[string]string{"orderId": id})})\n'
        "\tw.WriteMessages(ctx, kafka.Message{Key: []byte(id), Value: body})\n"
        "}\n"
    ),
}

# (file, line, column of the call): keys
EXPECTED = {
    ("a.py", 2, 4): ["id", "price"],
    ("a.py", 4, 4): ["id"],
    ("a.py", 6, 4): None,
    ("a.ts", 2, 8): ["id", "price"],
    ("a.ts", 3, 2): ["orderId"],
    ("a.ts", 4, 2): ["id", "total-price"],
    ("a.ts", 5, 2): None,
    ("a.ts", 6, 2): None,
    ("b.py", 4, 8): ["orderId"],
    ("b.js", 3, 8): ["orderId"],
    # The last assignment before the call is not a literal.
    ("b.go", 6, 1): None,
    ("a.go", 4, 1): ["orderId"],
    ("a.go", 5, 1): None,
}


class PayloadKeysTests(unittest.TestCase):
    def test_keys_of_the_literal_a_message_is_built_from(self):
        with tempfile.TemporaryDirectory() as root:
            for name, source in FILES.items():
                Path(root, name).write_text(source)
            keys = PayloadKeys(Path(root))
            for (name, line, column), want in EXPECTED.items():
                with self.subTest(file=name, line=line):
                    self.assertEqual(keys(name, line, column), want)


if __name__ == "__main__":
    unittest.main()
