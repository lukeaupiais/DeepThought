"""Go AMQP: a queue an app's own helpers declare, bind and consume by
parameter takes each queue the helpers' callers pass, with its bindings."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from go_stubs import go_mod, go_stub_files, needs_go

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

GO = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

BROKER = """package broker

import amqp "github.com/rabbitmq/amqp091-go"

type Consumer struct{ ch *amqp.Channel }

func (c *Consumer) Declare(exchange, queueName, bindingKey string) error {
	q, err := c.ch.QueueDeclare(queueName, true, false, false, false, nil)
	if err != nil {
		return err
	}
	return c.ch.QueueBind(q.Name, bindingKey, exchange, false, nil)
}

func (c *Consumer) listen(queueName string) error {
	_, err := c.ch.Consume(queueName, "", false, false, false, false, nil)
	return err
}

// Consumes the queue it declares, by the declaration's name.
func (c *Consumer) Subscribe(queueName string) error {
	q, err := c.ch.QueueDeclare(queueName, true, false, false, false, nil)
	if err != nil {
		return err
	}
	_, err = c.ch.Consume(q.Name, "", false, false, false, false, nil)
	return err
}

func (c *Consumer) Run() {
	go func() {
		_ = c.listen(AvatarsQueue)
	}()
}
"""

NAMES = """package broker

const (
	UsersExchange = "users"
	AvatarsQueue  = "avatars"
	AvatarsKey    = "avatar.updated"
)
"""

SERVER = """package server

import "shop/broker"

func Start(c *broker.Consumer) {
	_ = c.Declare(broker.UsersExchange, broker.AvatarsQueue, broker.AvatarsKey)
	c.Run()
	_ = c.Subscribe("audit")
}
"""


@unittest.skipUnless(GO, "tree-sitter Go grammar is not installed")
@needs_go
@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go and the scip extra",
)
class GoAmqpWrapperTests(unittest.TestCase):
    def test_a_queue_consumed_through_helpers_takes_what_callers_pass(self):
        files = {
            **go_stub_files(),
            "shop/go.mod": go_mod("shop", "github.com/rabbitmq/amqp091-go"),
            "shop/broker/consumer.go": BROKER,
            "shop/broker/names.go": NAMES,
            "shop/server/server.go": SERVER,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            _, index = indexers.index_for_analysis(
                root,
                Path(directory) / "scip",
                repository_id="r",
                languages=("go",),
                include=None,
                exclude=None,
            )
            output = asyncio.run(
                ServiceContractTool(root).analyze(
                    "r", languages=("go",), scip_indexes=index
                )
            )
        consumed = sorted(
            r.target_match["qualified_name"].split("::")[-1]
            for r in output.relationships
            if r.type == "CONSUMES"
        )
        # The queue by name, and the exchange and key the helper binds it
        # to as Declare's callers give them.
        self.assertEqual(consumed, ["/audit", "/avatars", "users/avatar.updated"])
