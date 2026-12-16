"""Kafka topics of Faust stream processors: the agents that consume them and
the sends that publish to them, as the scip-python index names Faust's API
(service_contracts.faust_streams)."""

import importlib.util
import unittest

from deepthought.analysis.adapters.frameworks.faust import (
    service_contracts as faust_streams,
)
from test_python_jobs import _Index

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

STREAMS = b"""import faust

app = faust.App("orders-svc", broker="kafka://k")
orders = app.topic("orders", value_type=bytes)
audit = app.topic("audit-a", "audit-b")
matched = app.topic(pattern="logs-.*")

@app.agent(orders, sink=[audit])
async def process(stream):
    async for event in stream:
        yield event

@app.agent()
async def notify(stream):
    async for event in stream:
        pass

@app.agent("payments", name="pay")
async def pay(stream):
    pass

@app.agent(matched)
async def logs(stream):
    pass

memory = app.channel()

@app.agent(memory)
async def local(stream):
    pass

counts = app.Table("counts", default=int)
views = app.Table("views", changelog_topic=audit)
"""

WEB = b"""from streams import app, orders, notify

async def handle(event):
    await orders.send(value=event)
    await notify.cast(value=event)
    await app.send("refunds", value=event)
    await app.topic("adhoc").send(value=event)
    await orders.deliver(event)
    await other.send(value=event)
    counts[event] += 1
    views[event] = 1
"""

APP = "scip-python python faust-streaming 0.13.0 `faust.app.base`/App#"
CHANNEL_SEND = (
    "scip-python python faust-streaming 0.13.0 `faust.types.channels`/ChannelT#send()."
)
OWN = "scip-python python workspace 0 streams/{}"


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class FaustStreamTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"streams.py": STREAMS, "web.py": WEB}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        # (file, text, occurrence, offset of the name in the text): symbol.
        references = {
            ("streams.py", "faust.App", 0, 6): APP,
            ("streams.py", "(orders, sink", 0, 1): OWN.format("orders."),
            ("streams.py", "[audit]", 0, 1): OWN.format("audit."),
            ("streams.py", "(matched)", 0, 1): OWN.format("matched."),
            ("web.py", "orders.send", 0, 0): OWN.format("orders."),
            ("web.py", "orders.send", 0, 7): CHANNEL_SEND,
            ("web.py", "notify.cast", 0, 0): OWN.format("notify()."),
            ("web.py", "app.send", 0, 4): APP + "send().",
            ("web.py", "app.topic", 0, 4): APP + "topic().",
            ("web.py", "orders.deliver", 0, 0): OWN.format("orders."),
        }
        for nth in range(3):
            references[("streams.py", "app.topic", nth, 4)] = APP + "topic()."
        for nth in range(5):
            references[("streams.py", "@app.agent", nth, 1)] = OWN.format("app.")
            references[("streams.py", "@app.agent", nth, 5)] = APP + "agent()."
        references[("streams.py", "app.channel", 0, 4)] = APP + "channel()."
        for nth in range(2):
            references[("streams.py", "app.Table", nth, 0)] = OWN.format("app.")
            references[("streams.py", "app.Table", nth, 4)] = APP + "Table()."
        references[("streams.py", "changelog_topic=audit", 0, 16)] = OWN.format(
            "audit."
        )
        references[("web.py", "counts[", 0, 0)] = OWN.format("counts.")
        references[("web.py", "views[", 0, 0)] = OWN.format("views.")
        references[("streams.py", "(memory)", 0, 1)] = OWN.format("memory.")
        definitions = {
            ("streams.py", f"{name} =", 0, 0): OWN.format(name + ".")
            for name in (
                "app",
                "orders",
                "audit",
                "matched",
                "memory",
                "counts",
                "views",
            )
        }
        for name in ("process", "notify", "pay", "logs", "local"):
            definitions[("streams.py", f"def {name}(", 0, 4)] = OWN.format(name + "().")
        self.index = _Index(self.sources, references, definitions)
        self.declared = faust_streams.Declarations()
        for file in self.sources:
            self.declared.read(file, self.trees[file], self.sources[file], self.index)

    def endpoints(self, file):
        found, unread = faust_streams.endpoints(
            file,
            self.trees[file],
            self.sources[file],
            self.index,
            self.declared,
            "r",
            (),
        )
        return (
            [(e.role, e.broker, e.destination, e.line) for e in found],
            [(u.line, u.role, u.reason) for u in unread],
        )

    def test_agents_consume_their_channel_and_publish_to_their_sinks(self):
        found, unread = self.endpoints("streams.py")
        self.assertEqual(
            found,
            [
                ("consume", "kafka", "orders", 9),
                ("publish", "kafka", "audit-a", 8),
                ("publish", "kafka", "audit-b", 8),
                # No channel: Faust's own topic "<app id>-<module>.<function>".
                ("consume", "kafka", "orders-svc-streams.notify", 14),
                # A topic name; the name keyword does not change it.
                ("consume", "kafka", "payments", 19),
            ],
        )
        # A topic pattern names no one topic; an in-memory channel is no
        # topic at all, so the agent on it has no site and nothing unread.
        self.assertEqual(unread, [(23, "consume", "channel_not_read")])

    def test_sends_to_topics_agents_and_app_channels(self):
        found, unread = self.endpoints("web.py")
        self.assertEqual(
            found,
            [
                ("publish", "kafka", "orders", 4),
                ("publish", "kafka", "orders-svc-streams.notify", 5),
                ("publish", "kafka", "refunds", 6),
                ("publish", "kafka", "adhoc", 7),
                # Table writes go to the changelog topic: Faust's own name,
                # or the changelog_topic given.
                ("publish", "kafka", "orders-svc-counts-changelog", 10),
                ("publish", "kafka", "audit-a", 11),
                ("publish", "kafka", "audit-b", 11),
            ],
        )
        self.assertEqual(unread, [])

    def test_an_agent_named_by_keyword_gets_that_topic(self):
        source = STREAMS.replace(b"@app.agent()", b'@app.agent(name="notices")')
        self.sources["streams.py"] = source
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.trees["streams.py"] = make_parser("python", ".py").parse(source)
        references = {
            ("streams.py", "faust.App", 0, 6): APP,
            ("streams.py", "(orders, sink", 0, 1): OWN.format("orders."),
            ("streams.py", "[audit]", 0, 1): OWN.format("audit."),
            ("streams.py", "(matched)", 0, 1): OWN.format("matched."),
        }
        for nth in range(3):
            references[("streams.py", "app.topic", nth, 4)] = APP + "topic()."
        for nth in range(5):
            references[("streams.py", "@app.agent", nth, 1)] = OWN.format("app.")
            references[("streams.py", "@app.agent", nth, 5)] = APP + "agent()."
        definitions = {
            ("streams.py", f"def {name}(", 0, 4): OWN.format(name + "().")
            for name in ("process", "notify", "pay", "logs")
        }
        definitions[("streams.py", "app =", 0, 0)] = OWN.format("app.")
        index = _Index({"streams.py": source}, references, definitions)
        declared = faust_streams.Declarations()
        declared.read("streams.py", self.trees["streams.py"], source, index)
        self.assertEqual(
            declared.agent_topics(OWN.format("notify()."), index),
            ["orders-svc-notices"],
        )


if __name__ == "__main__":
    unittest.main()
