"""Go destinations read from environment variables through configuration
structs: fields an env library sets from the variable its tag names,
fields the module writes once from a read (getEnv(name, fallback)
helpers), the elements of a topic list, fields a constructor sets from
its parameter (with a SCIP index of the constructor's callers), through
chains of constructors, and lists methods return."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

from deploy_tools_ready import needs_deploy_tools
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
@needs_deploy_tools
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


BUS_SERVER = """package bus

import "github.com/nats-io/nats.go"

type Server struct {
\tconn    *nats.Conn
\tsubject string
}

func New(conn *nats.Conn, subject string) *Server {
\treturn &Server{conn: conn, subject: subject}
}

func (s *Server) Start() {
\ts.conn.Subscribe(s.subject, func(m *nats.Msg) {})
}

func Publish(conn *nats.Conn, subject string) {
\tconn.Publish(subject, nil)
}

// The closure reads the parameter of the function around it.
func Watch(conn *nats.Conn, subject string) {
\tgo func() {
\t\tconn.Subscribe(subject, func(m *nats.Msg) {})
\t}()
}
"""

BUS_MAIN = """package bus

import (
\t"strings"

\t"github.com/caarlos0/env/v11"
\t"github.com/nats-io/nats.go"
)

type Config struct {
\tSubject string `env:"BUS_SUBJECT"`
\tTopics  string `env:"BUS_TOPICS" envDefault:"bus.audit,bus.billing"`
}

func Run() {
\tcfg := Config{}
\tenv.Parse(&cfg)
\tconn, _ := nats.Connect("nats://nats:4222")
\tNew(conn, cfg.Subject).Start()
\tPublish(conn, "bus.events")
\ttopics := strings.Split(cfg.Topics, ",")
\tNewConsumer(topics).Start()
\tWatch(conn, "bus.watch")
\tFan([]string{"bus.fan.a", "bus.fan.b"})
\tReadWith(ReadOptions{Topic: "bus.options.a"})
\tReadWith(ReadOptions{Topic: "bus.options.b"})
\tConsumeFrom(nil, "bus.partitions")
}
"""

BUS_OPTIONS = """package bus

import "github.com/segmentio/kafka-go"

type ReadOptions struct {
\tTopic string
}

// A field of a struct parameter: what the caller's literal sets.
func ReadWith(o ReadOptions) {
\tkafka.NewReader(kafka.ReaderConfig{Topic: o.Topic})
}
"""

BUS_FAN = """package bus

import "github.com/segmentio/kafka-go"

// A reader for each topic, each in a closure called with the loop's item.
func Fan(topics []string) {
\tfor _, topic := range topics {
\t\tgo func(t string) {
\t\t\tkafka.NewReader(kafka.ReaderConfig{Topic: t})
\t\t}(topic)
\t}
}
"""

BUS_PARTITIONS = """package bus

import "github.com/IBM/sarama"

type holder interface{ Consumer() sarama.Consumer }

// A call on another call's result starts where that call starts.
func ConsumeFrom(h holder, topic string) {
\th.Consumer().ConsumePartition(topic, 0, sarama.OffsetNewest)
}
"""

BUS_CONSUMER = """package bus

import "github.com/confluentinc/confluent-kafka-go/v2/kafka"

type Consumer struct {
\tconsumer *kafka.Consumer
\ttopics   []string
}

func NewConsumer(topics []string) *Consumer {
\treturn &Consumer{nil, topics}
}

func (c *Consumer) Start() {
\tc.consumer.SubscribeTopics(c.topics, nil)
}
"""

# The integration-test container built from the same directory runs the
# tests, not the service: its (empty) environment does not hide the
# service's value.
BUS_COMPOSE = """services:
  bus:
    build: ./bus
    environment:
      BUS_SUBJECT: bus.rpc
  bus-tests:
    build:
      context: ./bus
      dockerfile: Dockerfile.test
"""

BUS_FILES = {
    **go_stub_files(),
    "bus/go.mod": go_mod(
        "example.com/bus",
        "github.com/IBM/sarama",
        "github.com/caarlos0/env/v11",
        "github.com/confluentinc/confluent-kafka-go/v2",
        "github.com/nats-io/nats.go",
        "github.com/segmentio/kafka-go",
    ),
    "bus/consumer.go": BUS_CONSUMER,
    "bus/fan.go": BUS_FAN,
    "bus/options.go": BUS_OPTIONS,
    "bus/partitions.go": BUS_PARTITIONS,
    "bus/server.go": BUS_SERVER,
    "bus/main.go": BUS_MAIN,
    "bus/Dockerfile": 'FROM scratch\nCMD ["/bus"]\n',
    "bus/Dockerfile.test": 'FROM golang\nCMD ["go", "test", "-v", "./..."]\n',
    "docker-compose.yml": BUS_COMPOSE,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
@needs_deploy_tools
@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go and the scip extra",
)
class GoConstructorFieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name) / "repo"
        for name, text in BUS_FILES.items():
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

    def test_subjects(self):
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
            edges,
            [
                # A list split from a variable's default, through the field
                # NewConsumer's unkeyed literal sets: a site for each topic.
                ("bus.audit", "CONSUMES", 22, ("bus/main.go:22",)),
                ("bus.billing", "CONSUMES", 22, ("bus/main.go:22",)),
                # A wrapper's parameter: the literal its caller passes.
                ("bus.events", "PUBLISHES", 20, ("bus/main.go:20",)),
                # A loop's items, through a closure called with each.
                ("bus.fan.a", "CONSUMES", 24, ("bus/main.go:24",)),
                ("bus.fan.b", "CONSUMES", 24, ("bus/main.go:24",)),
                # A field of a struct parameter that more than one literal
                # sets: each caller's.
                ("bus.options.a", "CONSUMES", 25, ("bus/main.go:25",)),
                ("bus.options.b", "CONSUMES", 26, ("bus/main.go:26",)),
                # A sarama partition consumer's wrapper: its caller's literal.
                ("bus.partitions", "CONSUMES", 27, ("bus/main.go:27",)),
                # The field New sets from its parameter: the variable the
                # caller passes, as the service's container sets it.
                ("bus.rpc", "CONSUMES", 19, ("bus/main.go:19",)),
                # A closure's site: the parameter of the function around it.
                ("bus.watch", "CONSUMES", 23, ("bus/main.go:23",)),
            ],
        )


CHAIN_CONNECTION = """package rpc

import "github.com/streadway/amqp"

type Connection struct {
\tExchange string
\tChannel  *amqp.Channel
}

func NewConnection(exchange string) *Connection {
\treturn &Connection{Exchange: exchange}
}

func (c *Connection) Listen() {
\tc.Channel.ExchangeDeclare(c.Exchange, "fanout", false, false, false, false, nil)
\tq, _ := c.Channel.QueueDeclare("", false, false, true, false, nil)
\tc.Channel.QueueBind(q.Name, "", c.Exchange, false, nil)
\tc.Channel.Consume(q.Name, "", false, false, false, false, nil)
}
"""

CHAIN_SERVER = """package rpc

type Server struct {
\texchange string
\tconn     *Connection
}

func NewServer(url, exchange string) *Server {
\treturn &Server{exchange: exchange}
}
"""

# Another file than the constructor setting the field it reads.
CHAIN_START = """package rpc

func (s *Server) Start() {
\ts.conn = NewConnection(s.exchange)
\ts.conn.Listen()
}
"""

CHAIN_TOPICS = """package rpc

import (
\t"context"

\t"github.com/segmentio/kafka-go"
)

type Group struct {
\tBrokers []string
}

func (g *Group) reader(topics []string) *kafka.Reader {
\treturn kafka.NewReader(kafka.ReaderConfig{Brokers: g.Brokers, GroupTopics: topics})
}

func (g *Group) Consume(ctx context.Context, topics []string) {
\tg.reader(topics)
}

type worker struct {
\tcreated string
\tdeleted string
\tlisted  []string
}

func newWorker(created, deleted string) *worker {
\treturn &worker{created: created, deleted: deleted, listed: []string{"audit.v1", "audit.v2"}}
}

func (w *worker) topics() []string {
\treturn []string{w.created, w.deleted, "orders.archived"}
}

func (w *worker) audits() []string {
\treturn w.listed
}

func (w *worker) run(g *Group) {
\tctx := context.Background()
\tg.Consume(ctx, w.topics())
\tg.Consume(ctx, w.audits())
}
"""

CHAIN_MAIN = """package rpc

import (
\t"context"

\t"github.com/caarlos0/env/v11"
\t"github.com/segmentio/kafka-go"
)

type Config struct {
\tExchange string `env:"RPC_EXCHANGE"`
\tCreated  string `env:"CREATED_TOPIC"`
}

func Run() {
\tcfg := Config{}
\tenv.Parse(&cfg)
\tNewServer("amqp://rabbit", cfg.Exchange).Start()
\tw := newWorker(cfg.Created, "orders.deleted")
\tw.run(&Group{})
\tout := &kafka.Writer{Topic: "orders.started"}
\tout.WriteMessages(context.Background(), kafka.Message{})
}
"""

CHAIN_COMPOSE = """services:
  rpc:
    build: ./rpc
    environment:
      RPC_EXCHANGE: rpc.server
      CREATED_TOPIC: orders.created
"""

CHAIN_FILES = {
    **go_stub_files(),
    "rpc/go.mod": go_mod(
        "example.com/rpc",
        "github.com/caarlos0/env/v11",
        "github.com/segmentio/kafka-go",
        "github.com/streadway/amqp",
    ),
    "rpc/connection.go": CHAIN_CONNECTION,
    "rpc/server.go": CHAIN_SERVER,
    "rpc/start.go": CHAIN_START,
    "rpc/topics.go": CHAIN_TOPICS,
    "rpc/main.go": CHAIN_MAIN,
    "rpc/Dockerfile": 'FROM scratch\nCMD ["/rpc"]\n',
    "docker-compose.yml": CHAIN_COMPOSE,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
@needs_deploy_tools
@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go and the scip extra",
)
class GoValueChainTests(unittest.TestCase):
    """Values reaching a site through chains of constructor fields and
    through methods returning a list."""

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name) / "repo"
        for name, text in CHAIN_FILES.items():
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

    def test_destinations(self):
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
            edges,
            [
                # A list field the constructor sets to a literal, returned
                # by an accessor.
                ("audit.v1", "CONSUMES", 42, ("rpc/topics.go:42",)),
                ("audit.v2", "CONSUMES", 42, ("rpc/topics.go:42",)),
                # An accessor's list literal, through two wrappers' list
                # parameters; its fields fold through their constructor.
                ("orders.archived", "CONSUMES", 19, ("rpc/main.go:19",)),
                ("orders.created", "CONSUMES", 19, ("rpc/main.go:19",)),
                ("orders.deleted", "CONSUMES", 19, ("rpc/main.go:19",)),
                ("orders.started", "PUBLISHES", 21, ()),
                # The bound exchange: a field one constructor sets from a
                # field another sets from what its caller passes.
                ("rpc.server/", "CONSUMES", 18, ("rpc/main.go:18",)),
            ],
        )

    def test_unread(self):
        # The queue the broker names.
        self.assertEqual(
            self.output.metadata.custom_metrics["unread"],
            {"consume:destination_not_literal": 1},
        )


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class LaterMajorTests(unittest.TestCase):
    def test_a_major_no_model_names_takes_the_nearest_ones(self):
        # caarlos0/env v12 is modelled as the latest major the loader table
        # names (v11): the tag's default is the topic.
        from go_stubs import STUBS, stub_directory

        later = "github.com/caarlos0/env/v12"
        files = {
            **go_stub_files(),
            **{
                f"{stub_directory(later)}/{name}": text
                for name, text in STUBS["github.com/caarlos0/env/v11"].items()
            },
            f"{stub_directory(later)}/go.mod": f"module {later}\n\ngo 1.22\n",
            "tagged/go.mod": go_mod("tagged", later, "github.com/segmentio/kafka-go"),
            "tagged/main.go": TAGGED.replace("caarlos0/env/v11", "caarlos0/env/v12"),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        self.assertIn(
            ("refunds", "PUBLISHES", 26),
            {
                (
                    r.target_match["qualified_name"].split("::")[-1],
                    r.type,
                    r.properties["line"],
                )
                for r in output.relationships
                if r.type == "PUBLISHES"
            },
        )


if __name__ == "__main__":
    unittest.main()
