"""Destinations read from the configuration a repository decodes: Go
struct fields through a type decoded from configuration files (by a file
decoder, or a library that reads files itself), valued from the
repository's own configuration documents; and names of string constants
and parameters of wrappers that build a client literal."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.environment.config_documents import (
    ConfigDocuments,
)

from go_stubs import go_mod, go_stub_files, needs_go

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)


class ConfigDocumentsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_nearest_documents_and_case(self):
        self.write(
            "a/config/config.yaml", "kafkaTopics:\n  orders: {topicName: a-orders}\n"
        )
        self.write(
            "b/config.json", '{"KafkaTopics": {"Orders": {"TopicName": "b-orders"}}}'
        )
        self.write("c/settings.toml", "[kafkatopics.orders]\ntopicname = 'c-orders'\n")
        documents = ConfigDocuments(self.root)
        key = "kafkatopics.orders.topicname"
        self.assertEqual(
            [v.value for v in documents.values(key, "a/internal/x.go")], ["a-orders"]
        )
        self.assertEqual(
            [v.file for v in documents.values(key, "b/main.go")], ["b/config.json"]
        )
        # From a file no document is nearer to, every document sets it.
        self.assertEqual(
            sorted(v.value for v in documents.values(key, "pkg/x.go")),
            ["a-orders", "b-orders", "c-orders"],
        )
        self.assertEqual(documents.values("kafkatopics.orders", "a/x.go"), [])

    def test_manifests_and_tool_files_are_not_configuration(self):
        self.write(
            "deploy/app.yaml",
            "apiVersion: v1\nkind: ConfigMap\ndata: {topic: x}\n",
        )
        self.write("package.json", '{"topic": "y"}')
        self.write("docker-compose.yml", "topic: z\n")
        self.write("node_modules/p/config.json", '{"topic": "w"}')
        self.write("api/openapi.yaml", "openapi: 3.0.0\ntopic: v\n")
        self.assertEqual(ConfigDocuments(self.root).values("topic", "main.go"), [])


VIPER_CONFIG = """package config

import "github.com/spf13/viper"

type TopicConfig struct {
\tTopicName  string `mapstructure:"topicName"`
\tPartitions int    `mapstructure:"partitions"`
}

type KafkaTopics struct {
\tOrderCreated TopicConfig `mapstructure:"orderCreated"`
\tOrderPaid    TopicConfig `mapstructure:"orderPaid"`
}

type Config struct {
\tServiceName string      `mapstructure:"serviceName"`
\tKafkaTopics KafkaTopics `mapstructure:"kafkaTopics"`
}

func Load() (*Config, error) {
\tcfg := &Config{}
\tif err := viper.ReadInConfig(); err != nil {
\t\treturn nil, err
\t}
\treturn cfg, viper.Unmarshal(cfg)
}
"""

VIPER_PUBLISH = """package orders

import (
\t"context"

\t"example.com/orders/config"
\t"github.com/segmentio/kafka-go"
)

type service struct {
\tcfg *config.Config
\tw   *kafka.Writer
}

func (s *service) created(ctx context.Context) error {
\treturn s.w.WriteMessages(ctx, kafka.Message{Topic: s.cfg.KafkaTopics.OrderCreated.TopicName})
}

// No configuration document sets it: unread.
func (s *service) named(ctx context.Context) error {
\treturn s.w.WriteMessages(ctx, kafka.Message{Topic: s.cfg.ServiceName})
}

func (s *service) reader(topic string) *kafka.Reader {
\treturn kafka.NewReader(kafka.ReaderConfig{Topic: topic, GroupID: "g"})
}

func (s *service) readers() {
\ts.reader(s.cfg.KafkaTopics.OrderPaid.TopicName)
\ts.reader(refundsTopic)
}
"""

CONSTANTS = """package orders

const refundsTopic = "refunds"
"""

# Clients holding a topic their constructor reads from the configuration,
# in a field written in that one place.
HELD = """package orders

import (
\t"context"

\t"example.com/orders/config"
\t"github.com/IBM/sarama"
)

type producer struct {
\tclient sarama.SyncProducer
\ttopic  string
}

func newProducer(cfg *config.Config, client sarama.SyncProducer) *producer {
\treturn &producer{client: client, topic: cfg.KafkaTopics.OrderCreated.TopicName}
}

func (p *producer) send() {
\tp.client.SendMessage(&sarama.ProducerMessage{Topic: p.topic})
}

type group struct {
\tclient sarama.ConsumerGroup
\ttopic  string
}

func newGroup(cfg *config.Config, client sarama.ConsumerGroup) *group {
\treturn &group{client: client, topic: cfg.KafkaTopics.OrderPaid.TopicName}
}

func (g *group) run(ctx context.Context) {
\tg.client.Consume(ctx, []string{g.topic}, nil)
}
"""

CONFIG_YAML = """serviceName: ""
kafkaTopics:
  orderCreated:
    topicName: order_created
    partitions: 3
  orderPaid:
    topicName: order_paid
"""

FILES = {
    **go_stub_files(),
    "orders/go.mod": go_mod(
        "example.com/orders",
        "github.com/IBM/sarama",
        "github.com/segmentio/kafka-go",
        "github.com/spf13/viper",
    ),
    "orders/config/config.go": VIPER_CONFIG,
    "orders/config/config.yaml": CONFIG_YAML,
    "orders/service.go": VIPER_PUBLISH,
    "orders/constants.go": CONSTANTS,
    "orders/held.go": HELD,
}


def _write(root):
    for name, text in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _edges(output):
    return {
        (
            r.target_match["qualified_name"].split("::")[-1],
            r.type,
            r.properties["line"],
        ): r.properties
        for r in output.relationships
        if r.type in ("PUBLISHES", "CONSUMES")
    }


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoConfigTopicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        _write(Path(cls.directory.name))
        cls.output = asyncio.run(
            ServiceContractTool(Path(cls.directory.name)).analyze("r")
        )

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_topic_from_configuration(self):
        edges = _edges(self.output)
        self.assertEqual(
            sorted(edges),
            [
                ("order_created", "PUBLISHES", 16),
                # Fields their constructors write once from the
                # configuration: a message literal's, and a list's item.
                ("order_created", "PUBLISHES", 20),
                ("order_paid", "CONSUMES", 33),
            ],
        )
        held = edges[("order_paid", "CONSUMES", 33)]
        self.assertEqual(held["config_keys"], ["kafkatopics.orderpaid.topicname"])
        self.assertEqual(held["config_files"], ["orders/config/config.yaml"])
        self.assertEqual(
            edges[("order_created", "PUBLISHES", 20)]["config_keys"],
            ["kafkatopics.ordercreated.topicname"],
        )
        published = edges[("order_created", "PUBLISHES", 16)]
        self.assertEqual(
            published["rule_id"], "service-contracts.config-document-value"
        )
        self.assertEqual(published["evidence_type"], "name_matched")
        self.assertEqual(published["site_rule"], "service-contracts.kafka-go-writer")
        self.assertEqual(
            published["config_keys"], ["kafkatopics.ordercreated.topicname"]
        )
        self.assertEqual(published["config_files"], ["orders/config/config.yaml"])

    def test_unread(self):
        # The field no document sets (an empty one is no topic), and the
        # wrapper's parameter, which only an index of its callers reads.
        self.assertEqual(
            self.output.metadata.custom_metrics["unread"],
            {"consume:destination_not_literal": 1, "publish:empty_topic": 1},
        )


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go and the scip extra",
)
class GoWrapperLiteralTests(unittest.TestCase):
    """A wrapper's parameter given to a client literal takes what its
    callers pass: a configuration value, or a constant of another file."""

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name) / "repo"
        _write(root)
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
        edges = _edges(self.output)
        self.assertEqual(
            sorted(edges),
            [
                ("order_created", "PUBLISHES", 16),
                ("order_created", "PUBLISHES", 20),
                # At the call giving the helper the topic; the helper's
                # own site is sent_line.
                ("order_paid", "CONSUMES", 29),
                ("order_paid", "CONSUMES", 33),
                ("refunds", "CONSUMES", 30),
            ],
        )
        paid = edges[("order_paid", "CONSUMES", 29)]
        self.assertEqual(paid["sent_line"], 25)
        self.assertEqual(paid["config_keys"], ["kafkatopics.orderpaid.topicname"])
        self.assertEqual(paid["argument_from"], ["orders/service.go:29"])
        # A constant the type checker gives is no configuration value.
        refunds = edges[("refunds", "CONSUMES", 30)]
        self.assertNotIn("config_keys", refunds)
        self.assertEqual(refunds["argument_from"], ["orders/service.go:30"])


if __name__ == "__main__":
    unittest.main()
