"""Go destinations read from environment variables through configuration
structs: fields an env library sets from the variable its tag names,
fields the module writes once from a read (getEnv(name, fallback)
helpers), and the elements of a topic list."""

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

TAGGED = """package tagged

import (
\t"context"

\t"github.com/caarlos0/env/v11"
\t"github.com/segmentio/kafka-go"
)

type Kafka struct {
\tOrders  string `env:"ORDERS_TOPIC,required"`
\tRefunds string `env:"REFUNDS_TOPIC" envDefault:"refunds"`
}

type Config struct {
\tKafka Kafka `envPrefix:"APP_"`
}

func load() (*Config, error) {
\tcfg := &Config{}
\treturn cfg, env.Parse(cfg)
}

func run(ctx context.Context, cfg *Config, w *kafka.Writer) {
\tw.WriteMessages(ctx, kafka.Message{Topic: cfg.Kafka.Orders})
\tw.WriteMessages(ctx, kafka.Message{Topic: cfg.Kafka.Refunds})
}
"""

HANDWRITTEN = """package handwritten

import (
\t"os"

\t"github.com/segmentio/kafka-go"
)

type Config struct {
\tPaid    string
\tFailed  string
\tLogPath string
}

func getEnv(key, fallback string) string {
\tif v, ok := os.LookupEnv(key); ok {
\t\treturn v
\t}
\treturn fallback
}

func Load() Config {
\treturn Config{
\t\tPaid:    getEnv("PAID_TOPIC", "payment.paid"),
\t\tFailed:  getEnv("FAILED_TOPIC", "payment.failed"),
\t\tLogPath: getEnv("LOG_PATH", "/tmp"),
\t}
}

func reader(cfg Config) *kafka.Reader {
\treturn kafka.NewReader(kafka.ReaderConfig{
\t\tGroupID:     "g",
\t\tGroupTopics: []string{cfg.Paid, cfg.Failed},
\t})
}

func writer(topic string) *kafka.Writer {
\treturn &kafka.Writer{Topic: topic}
}

func writers(cfg Config) {
\twriter(cfg.Paid)
}
"""

COMPOSE = """services:
  tagged:
    build: ./tagged
    environment:
      APP_ORDERS_TOPIC: orders.v2
"""

FILES = {
    **go_stub_files(),
    "tagged/go.mod": go_mod(
        "tagged", "github.com/caarlos0/env/v11", "github.com/segmentio/kafka-go"
    ),
    "tagged/main.go": TAGGED,
    "handwritten/go.mod": go_mod("handwritten", "github.com/segmentio/kafka-go"),
    "handwritten/main.go": HANDWRITTEN,
    "docker-compose.yml": COMPOSE,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoEnvValueTests(unittest.TestCase):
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

    def test_topics(self):
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.type,
                r.source_match["qualified_name"].split("::")[1],
                r.properties["line"],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                # The tag's variable under the struct's prefix, as the
                # Compose service building the module sets it.
                ("orders.v2", "PUBLISHES", "tagged/main.go", 25),
                # A field written once, from a helper's fallback; each
                # element of a topic list.
                ("payment.failed", "CONSUMES", "handwritten/main.go", 31),
                ("payment.paid", "CONSUMES", "handwritten/main.go", 31),
                # The tag's default where nothing sets the variable.
                ("refunds", "PUBLISHES", "tagged/main.go", 26),
            ],
        )

    def test_unread(self):
        # The wrapper's parameter: only an index of its callers reads it.
        self.assertEqual(
            self.output.metadata.custom_metrics["unread"],
            {"publish:destination_not_literal": 1},
        )


if __name__ == "__main__":
    unittest.main()
