"""MQTT topics: publishes and subscriptions of each language's clients,
decided by type facts, linked by topic with + and # wildcards."""

import asyncio
import dataclasses
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.brokers import mqtt_topics
from go_stubs import go_mod, go_stub_files, needs_go
from test_python_jobs import READY, _Index

PAHO = "scip-python python paho-mqtt 2.1.0 `paho.mqtt.client`/Client#"
MQTT_JS = "scip-typescript npm mqtt 5.10.1 build/lib/`client.d.ts`/MqttClient#"


def _sites(found):
    return sorted((e.role, e.destination, e.client, e.line) for e in found)


class MatchTests(unittest.TestCase):
    def test_filters(self):
        self.assertTrue(mqtt_topics.matches("room/+/cmd", "room/1/cmd"))
        self.assertTrue(mqtt_topics.matches("user/#", "user"))
        self.assertTrue(mqtt_topics.matches("user/#", "user/a/b"))
        self.assertFalse(mqtt_topics.matches("room/+", "room/1/cmd"))
        self.assertFalse(mqtt_topics.matches("#", "$SYS/broker"))
        # A published family's variable level needs a wildcard.
        self.assertTrue(mqtt_topics.matches("user/#", "user/+"))
        self.assertFalse(mqtt_topics.matches("user/1", "user/+"))
        self.assertEqual(mqtt_topics.filter_of("$share/workers/jobs/+"), "jobs/+")

    def test_expand_wildcards(self):
        @dataclasses.dataclass
        class Endpoint:
            id: str
            role: str
            broker: str
            destination: str

        found = mqtt_topics.expand_wildcards(
            [
                Endpoint("p1", "publish", "mqtt", "room/1/cmd"),
                Endpoint("p2", "publish", "mqtt", "user/+"),
                Endpoint("c1", "consume", "mqtt", "room/+/cmd"),
                Endpoint("c2", "consume", "mqtt", "user/#"),
                Endpoint("n1", "publish", "nats", "room/2/cmd"),
            ]
        )
        self.assertEqual(
            sorted((e.id, e.destination) for e in found if e.role == "consume"),
            [
                ("c1", "room/+/cmd"),
                ("c1:room/1/cmd", "room/1/cmd"),
                ("c2", "user/#"),
                ("c2:user/+", "user/+"),
            ],
        )


PYTHON = b"""import paho.mqtt.client as mqtt

TOPIC = "sensors/temperature"


class Bridge:
    def __init__(self):
        self.client = mqtt.Client()
        self.client.on_connect = self.on_connect

    def on_connect(self, client, userdata, flags, reason_code, properties):
        client.subscribe([("alerts/+", 1), ("$share/g/commands/#", 0)])

    def send(self, device):
        self.client.publish(TOPIC, "21.5")
        self.client.publish(f"devices/{device}/state", "on")

    def topic(self, kind):
        return f"site/{self.site}/{kind}"

    def rooted(self, kind):
        return f"{self.root}/{kind}"

    def report(self):
        self.client.publish(self.topic(kind="status"), "ok")
        self.client.publish(self.rooted("status"), "ok")


def unrelated(queue):
    queue.publish("not/mqtt")
"""

SCRIPT = b"""import mqtt from "mqtt";

const client = mqtt.connect("mqtt://broker");
client.subscribe({ "room/+/cmd": 1, "user/#": 0 });
client.publish(`room/${id}/cmd`, "go");
client.subscribe(["a/b", "c/d"]);
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ClientTests(unittest.TestCase):
    def test_python(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        references = {
            ("m.py", "on_connect = self", 0, 0): PAHO + "on_connect().",
            ("m.py", "on_connect\n", 0, 0): "scip-python python workspace 0 "
            "`m`/Bridge#on_connect().",
            ("m.py", "publish(TOPIC", 0, 0): PAHO + "publish().",
            ("m.py", 'publish(f"', 0, 0): PAHO + "publish().",
            ("m.py", "publish(self.topic", 0, 0): PAHO + "publish().",
            ("m.py", "publish(self.rooted", 0, 0): PAHO + "publish().",
        }
        definitions = {
            ("m.py", "on_connect(self", 0, 0): "scip-python python workspace 0 "
            "`m`/Bridge#on_connect().",
        }
        index = _Index({"m.py": PYTHON}, references, definitions)
        tree = make_parser("python", ".py").parse(PYTHON)
        found, unread = mqtt_topics.endpoints(
            "m.py", "python", tree, PYTHON, index, "r", ()
        )
        self.assertEqual(
            _sites(found),
            [
                ("consume", "alerts/+", "paho-mqtt", 12),
                ("consume", "commands/#", "paho-mqtt", 12),
                ("publish", "devices/+/state", "paho-mqtt", 16),
                ("publish", "sensors/temperature", "paho-mqtt", 15),
                # A method of the class returning one expression, with the
                # call's argument for its parameter.
                ("publish", "site/+/status", "paho-mqtt", 25),
            ],
        )
        # A variable first level may span several levels: no family.
        self.assertEqual(
            [(u.line, u.reason) for u in unread], [(26, "destination_not_literal")]
        )

    def test_script(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        references = {
            ("c.ts", "subscribe({", 0, 0): MQTT_JS + "subscribe().",
            ("c.ts", "publish(", 0, 0): MQTT_JS + "publish().",
            ("c.ts", "subscribe([", 0, 0): MQTT_JS + "subscribe().",
        }
        index = _Index({"c.ts": SCRIPT}, references, {})
        tree = make_parser("typescript", ".ts").parse(SCRIPT)
        found, _ = mqtt_topics.endpoints(
            "c.ts", "typescript", tree, SCRIPT, index, "r", ()
        )
        self.assertEqual(
            _sites(found),
            [
                ("consume", "a/b", "mqtt.js", 6),
                ("consume", "c/d", "mqtt.js", 6),
                ("consume", "room/+/cmd", "mqtt.js", 4),
                ("consume", "user/#", "mqtt.js", 4),
                ("publish", "room/+/cmd", "mqtt.js", 5),
            ],
        )


GO_V3 = """package bridge

import mqtt "github.com/eclipse/paho.mqtt.golang"

const state = "devices/lamp/state"

func run(c mqtt.Client) {
\tc.Publish(state, 0, false, "on")
\tc.Subscribe("devices/+/state", 0, nil)
}
"""

GO_V5 = """package bridge5

import (
\t"context"

\t"github.com/eclipse/paho.golang/paho"
)

func run(ctx context.Context, c *paho.Client) {
\tc.Publish(ctx, &paho.Publish{Topic: "alerts/fire"})
\tc.Subscribe(ctx, &paho.Subscribe{Subscriptions: []paho.SubscribeOptions{{Topic: "alerts/#"}}})
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoTests(unittest.TestCase):
    def test_edges(self):
        files = {
            **go_stub_files(),
            "v3/go.mod": go_mod("v3", "github.com/eclipse/paho.mqtt.golang"),
            "v3/bridge.go": GO_V3,
            "v5/go.mod": go_mod("v5", "github.com/eclipse/paho.golang"),
            "v5/bridge.go": GO_V5,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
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
                ("alerts/#", "CONSUMES", "paho.golang", "v5/bridge.go", 11),
                ("alerts/fire", "CONSUMES", "paho.golang", "v5/bridge.go", 11),
                ("alerts/fire", "PUBLISHES", "paho.golang", "v5/bridge.go", 10),
                ("devices/+/state", "CONSUMES", "paho.mqtt.golang", "v3/bridge.go", 9),
                (
                    "devices/lamp/state",
                    "CONSUMES",
                    "paho.mqtt.golang",
                    "v3/bridge.go",
                    9,
                ),
                (
                    "devices/lamp/state",
                    "PUBLISHES",
                    "paho.mqtt.golang",
                    "v3/bridge.go",
                    8,
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
