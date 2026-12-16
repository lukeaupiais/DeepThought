"""go-zero's go-queue Kafka client (kq): NewPusher(brokers, topic)
publishes, MustNewQueue(conf, handler) consumes conf's Topic, both read
from the go-zero configuration documents (conf.MustLoad)."""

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

MODULES = ("github.com/zeromicro/go-zero", "github.com/zeromicro/go-queue")

PAYMENT_CONFIG = """package config

import "github.com/zeromicro/go-queue/kq"

type Config struct {
\tName         string
\tKqPusherConf kq.KqConf
}
"""

PAYMENT_MAIN = """package main

import (
\t"context"

\t"example.com/shop/payment/config"
\t"github.com/zeromicro/go-queue/kq"
\t"github.com/zeromicro/go-zero/core/conf"
)

func main() {
\tvar c config.Config
\tconf.MustLoad("etc/payment.yaml", &c)
\tpusher := kq.NewPusher(c.KqPusherConf.Brokers, c.KqPusherConf.Topic)
\tpusher.Push(context.Background(), "paid")
\tkq.NewPusher(c.KqPusherConf.Brokers, "audit-log")
}
"""

PAYMENT_YAML = """Name: payment
KqPusherConf:
  Brokers:
    - kafka:9092
  Topic: payment-paid
"""

ORDER_CONFIG = """package config

import "github.com/zeromicro/go-queue/kq"

type Config struct {
\tName            string
\tPaidConsumer    kq.KqConf
\tUnsetConsumer   kq.KqConf
}
"""

ORDER_MAIN = """package main

import (
\t"context"

\t"example.com/shop/order/config"
\t"github.com/zeromicro/go-queue/kq"
\t"github.com/zeromicro/go-zero/core/conf"
)

type handler struct{}

func (handler) Consume(ctx context.Context, key, value string) error { return nil }

type service struct{ c config.Config }

func main() {
\tvar c config.Config
\tconf.MustLoad("etc/order.yaml", &c)
\tkq.MustNewQueue(c.PaidConsumer, handler{})
\ts := service{c}
\ts.start()
}

func (s service) start() {
\tkq.NewQueue(s.c.PaidConsumer, handler{})
\t// No document sets it.
\tkq.MustNewQueue(s.c.UnsetConsumer, handler{})
\t// Not read from the configuration.
\tkq.MustNewQueue(kq.KqConf{Brokers: []string{"k"}}, handler{})
}
"""

ORDER_YAML = """Name: order
PaidConsumer:
  Name: PaidConsumer
  Brokers:
    - kafka:9092
  Group: order
  Topic: payment-paid
"""

FILES = {
    **go_stub_files(),
    "shop/go.mod": go_mod("example.com/shop", *MODULES),
    "shop/payment/config/config.go": PAYMENT_CONFIG,
    "shop/payment/main.go": PAYMENT_MAIN,
    "shop/payment/etc/payment.yaml": PAYMENT_YAML,
    "shop/order/config/config.go": ORDER_CONFIG,
    "shop/order/main.go": ORDER_MAIN,
    "shop/order/etc/order.yaml": ORDER_YAML,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        tool = ServiceContractTool(root)
        cls.output = asyncio.run(tool.analyze("r", languages=("go",)))
        cls.endpoints = tool.last_messages[0]

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    maxDiff = None

    def test_sites(self):
        self.assertEqual(
            sorted(
                (e.file, e.line, e.role, e.broker, e.destination, e.client)
                for e in self.endpoints
            ),
            [
                (
                    "shop/order/main.go",
                    20,
                    "consume",
                    "kafka",
                    "payment-paid",
                    "go-queue",
                ),
                (
                    "shop/order/main.go",
                    26,
                    "consume",
                    "kafka",
                    "payment-paid",
                    "go-queue",
                ),
                (
                    "shop/payment/main.go",
                    14,
                    "publish",
                    "kafka",
                    "payment-paid",
                    "go-queue",
                ),
                (
                    "shop/payment/main.go",
                    16,
                    "publish",
                    "kafka",
                    "audit-log",
                    "go-queue",
                ),
            ],
        )

    def test_pusher_and_queues_link(self):
        edges = {
            (r.type, r.target_match["qualified_name"].split("::")[-1])
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        }
        self.assertIn(("PUBLISHES", "payment-paid"), edges)
        self.assertIn(("CONSUMES", "payment-paid"), edges)

    def test_unread(self):
        self.assertEqual(
            self.output.metadata.custom_metrics["unread"],
            {"consume:destination_not_literal": 2},
        )


if __name__ == "__main__":
    unittest.main()
