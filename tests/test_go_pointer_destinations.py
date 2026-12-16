"""A Go message literal whose destination field is a pointer given the
address of a wrapper's parameter (confluent-kafka-go's Topic *string) takes
each value the wrapper's callers pass."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

from go_stubs import go_mod, go_stub_files, needs_go

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

PUBLISHER = """package events

import "github.com/confluentinc/confluent-kafka-go/v2/kafka"

type Publisher struct {
\tproducer *kafka.Producer
}

func (p *Publisher) Publish(destination string, data []byte) error {
\treturn p.producer.Produce(&kafka.Message{
\t\tTopicPartition: kafka.TopicPartition{Topic: &destination},
\t\tValue:          data,
\t}, nil)
}
"""

HANDLER = """package events

type Handler struct {
\tpublisher *Publisher
}

func (h *Handler) Paid() error {
\treturn h.publisher.Publish("orders.paid", nil)
}
"""

FILES = {
    **go_stub_files(),
    "events/go.mod": go_mod(
        "example.com/events", "github.com/confluentinc/confluent-kafka-go/v2"
    ),
    "events/publisher.go": PUBLISHER,
    "events/handler.go": HANDLER,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go and the scip extra",
)
class GoPointerDestinationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name) / "repo"
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        _, index = indexers.index_for_analysis(
            root,
            Path(cls.directory.name) / "scip",
            repository_id="r",
            languages=("go",),
            include=None,
            exclude=None,
        )
        cls.output = asyncio.run(
            ServiceContractTool(root).analyze(
                "r", languages=("go",), scip_indexes=index
            )
        )

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_callers_values(self):
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.type,
                r.properties["line"],
                tuple(r.properties.get("argument_from") or ()),
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            # The line of the call giving the helper the destination.
            edges,
            [("orders.paid", "PUBLISHES", 8, ("events/handler.go:8",))],
        )
        self.assertEqual(self.output.metadata.custom_metrics["unread"], {})


if __name__ == "__main__":
    unittest.main()
