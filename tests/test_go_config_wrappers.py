"""Go configuration types found through the calls that fill them: an env
library given the type as a type argument (env.ParseAs[Config]()) or with
options naming a prefix, and the module's own functions that hand their
parameter (any, interface{}) or type parameter on to a decoder, read at
each caller's concrete type."""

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

# Addresses from fields caarlos0/env sets, the type given as a type argument
# or with a prefix in its options.
TAGGED = """package tagged

import (
\t"github.com/caarlos0/env/v11"
\t"github.com/redis/go-redis/v9"
)

type Redis struct {
\tAddr string `env:"ADDR" envDefault:"localhost:6379"`
}

type Config struct {
\tRedis Redis `envPrefix:"REDIS_"`
}

type Sessions struct {
\tAddr string `env:"SESSIONS_ADDR"`
}

func load() (*Config, error) {
\tcfg, err := env.ParseAs[Config]()
\treturn &cfg, err
}

func loadSessions() Sessions {
\tvar s Sessions
\t_ = env.ParseWithOptions(&s, env.Options{Prefix: "APP_"})
\treturn s
}

func Clients(cfg *Config, s Sessions) (*redis.Client, *redis.Client) {
\treturn redis.NewClient(&redis.Options{Addr: cfg.Redis.Addr}),
\t\tredis.NewClient(&redis.Options{Addr: s.Addr})
}
"""

# viper and encoding/json reached through the module's own loaders.
WRAPPED = """package wrapped

import (
\t"context"
\t"encoding/json"
\t"io"
\t"os"

\t"github.com/redis/go-redis/v9"
\t"github.com/segmentio/kafka-go"
\t"github.com/spf13/viper"
)

type Kafka struct {
\tTopic string `mapstructure:"topic"`
}

type AppConfig struct {
\tKafka     Kafka  `mapstructure:"kafka"`
\tRedisAddr string `mapstructure:"redis_addr"`
}

type Store struct {
\tAddr string `json:"addr"`
}

type FileConfig struct {
\tStore Store `json:"store"`
}

type Peer struct {
\tAddr string `json:"addr"`
}

type Request struct {
\tPeer Peer `json:"peer"`
}

func Load(path string, cfg interface{}) error {
\tif err := viper.ReadInConfig(); err != nil {
\t\treturn err
\t}
\treturn viper.Unmarshal(&cfg)
}

func MustLoad(cfg any) {
\tif err := Load("config", cfg); err != nil {
\t\tpanic(err)
\t}
}

func ReadJSON[T any](path string) (*T, error) {
\tdata, err := os.ReadFile(path)
\tif err != nil {
\t\treturn nil, err
\t}
\tvar out T
\terr = json.Unmarshal(data, &out)
\treturn &out, err
}

// A section read through an interface's method, under the key its
// caller passes.
type Source interface {
\tScan(key string, to any) error
}

type viperSource struct{ v *viper.Viper }

func (s *viperSource) Scan(key string, to any) error {
\treturn s.v.UnmarshalKey(key, to)
}

var source Source = &viperSource{viper.New()}

func Scan(key string, to any) error {
\treturn source.Scan(key, to)
}

// Keyed by its env tags, as the decoder option says.
type Notify struct {
\tTopic string `env:"NOTIFY_TOPIC"`
}

func LoadNotify(n any) error {
\treturn viper.Unmarshal(n, func(c *viper.DecoderConfig) { c.TagName = "env" })
}

type Audit struct {
\tTopic string `mapstructure:"topic"`
}

// Decodes a request body, not a file: not configuration.
func Bind(body io.Reader, v any) error {
\treturn json.NewDecoder(body).Decode(v)
}

func Run(ctx context.Context, w *kafka.Writer, body io.Reader) string {
\tcfg := &AppConfig{}
\tMustLoad(cfg)
\tw.WriteMessages(ctx, kafka.Message{Topic: cfg.Kafka.Topic})
\tredis.NewClient(&redis.Options{Addr: cfg.RedisAddr})
\tvar audit Audit
\t_ = Scan("audit", &audit)
\tw.WriteMessages(ctx, kafka.Message{Topic: audit.Topic})
\tvar notify Notify
\t_ = LoadNotify(&notify)
\tw.WriteMessages(ctx, kafka.Message{Topic: notify.Topic})
\tf, _ := ReadJSON[FileConfig]("store.json")
\tvar r Request
\t_ = Bind(body, &r)
\treturn f.Store.Addr + r.Peer.Addr
}
"""

FILES = {
    **go_stub_files(),
    "tagged/go.mod": go_mod(
        "tagged", "github.com/caarlos0/env/v11", "github.com/redis/go-redis/v9"
    ),
    "tagged/main.go": TAGGED,
    "wrapped/go.mod": go_mod(
        "wrapped",
        "github.com/spf13/viper",
        "github.com/segmentio/kafka-go",
        "github.com/redis/go-redis/v9",
    ),
    "wrapped/main.go": WRAPPED,
    "wrapped/config.yaml": "kafka:\n  topic: orders.created\naudit:\n  topic: audit.events\nnotify_topic: notify.sent\n",
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoConfigWrapperTests(unittest.TestCase):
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

    def test_env_addresses(self):
        addresses = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.properties["line"],
                r.properties["rule_id"],
                r.properties.get("default"),
            )
            for r in self.output.relationships
            if r.type == "ADDRESSED_BY"
            and r.properties["file_path"] == "tagged/main.go"
        )
        # The variables alone: no file is decoded into these structs, so
        # their field chains key no configuration file.
        self.assertEqual(
            addresses,
            [
                (
                    "APP_SESSIONS_ADDR",
                    33,
                    "service-contracts.datastore-address-env",
                    None,
                ),
                (
                    "REDIS_ADDR",
                    32,
                    "service-contracts.datastore-address-env",
                    "localhost:6379",
                ),
            ],
        )

    def test_wrapped_viper_value(self):
        # The topics fold to config.yaml's values through MustLoad -> Load
        # -> viper.Unmarshal, through Scan -> Source.Scan ->
        # viperSource.Scan -> viper.UnmarshalKey under the key "audit", and
        # by the env tag a decoder option names.
        edges = sorted(
            (r.target_match["qualified_name"].split("::")[-1], r.type)
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                ("audit.events", "PUBLISHES"),
                ("notify.sent", "PUBLISHES"),
                ("orders.created", "PUBLISHES"),
            ],
        )

    def test_wrapped_address(self):
        # The one field, keyed as viper keys it through the wrappers.
        addresses = [
            (r.target_match["qualified_name"], r.properties["line"])
            for r in self.output.relationships
            if r.type == "ADDRESSED_BY"
            and r.properties["file_path"] == "wrapped/main.go"
        ]
        self.assertEqual(addresses, [("r::config-key::redis_addr", 102)])

    def test_wrapped_json_reads(self):
        reads = sorted(
            (r.target_match["qualified_name"], r.properties["line"])
            for r in self.output.relationships
            if r.type == "READS_CONFIG"
        )
        # The generic loader's type argument; the request body is not read.
        self.assertEqual(reads, [("r::config-key::store.addr", 112)])


if __name__ == "__main__":
    unittest.main()
