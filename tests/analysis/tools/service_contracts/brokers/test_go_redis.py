"""go-redis pub/sub channels, read from the Go type checker's facts."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from go_stubs import go_mod, go_stub_files, needs_go

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

EVENTS = """package events

import (
\t"context"

\t"github.com/redis/go-redis/v9"
)

const Updates = "chan:updates"

func Run(ctx context.Context, rdb *redis.Client, topic string) {
\trdb.Publish(ctx, Updates, "x")
\trdb.Subscribe(ctx, Updates)
\trdb.Subscribe(ctx, topic)
\trdb.PSubscribe(ctx, "chan:*")
\trdb.Publish(ctx, "chan:"+topic, "x")
}
"""

STORE = """package events

import "github.com/redis/go-redis/v9"

type Store struct{ rdb *redis.Client }
"""

# Uses the client through a field, without importing go-redis.
CACHE = """package events

import "context"

func (s *Store) Lookup(ctx context.Context) string {
\tvalue, _ := s.rdb.Get(ctx, "k").Result()
\treturn value
}
"""

# Clients built from a configuration field and an environment variable.
CLIENTS = """package events

import (
\t"os"

\t"github.com/redis/go-redis/v9"
)

type RedisConfig struct {
\tAddress string `json:"address"`
}

type Config struct {
\tRedis RedisConfig `json:"redis"`
}

func Clients(cfg *Config) (*redis.Client, *redis.Client) {
\tfromConfig := redis.NewClient(&redis.Options{Addr: cfg.Redis.Address})
\tfromEnv := redis.NewClient(&redis.Options{Addr: os.Getenv("REDIS_ADDR")})
\treturn fromConfig, fromEnv
}

// One tagged field of a configuration struct.
type CacheConfig struct {
\tSingleHostAddress string `json:"singleHostAddr"`
}

func Cache(cfg *CacheConfig) *redis.Client {
\topts := &redis.Options{Addr: cfg.SingleHostAddress}
\treturn redis.NewClient(opts)
}
"""

# The configuration is decoded from a file's contents; a struct decoded
# only from a request body is not configuration, whatever its name.
LOAD = """package events

import (
\t"bytes"
\t"encoding/json"
\t"io"
\t"os"

\t"github.com/redis/go-redis/v9"
)

type Settings struct {
\tMain  Config      `json:"main"`
\tCache CacheConfig `json:"cache"`
}

func Load(path string) (*Settings, error) {
\tdata, err := os.ReadFile(path)
\tif err != nil {
\t\treturn nil, err
\t}
\tvar s Settings
\terr = json.NewDecoder(bytes.NewReader(data)).Decode(&s)
\treturn &s, err
}

type PeerConfig struct {
\tAddress string `json:"peerAddr"`
}

func Peer(body io.Reader) *redis.Client {
\tvar cfg PeerConfig
\t_ = json.NewDecoder(body).Decode(&cfg)
\treturn redis.NewClient(&redis.Options{Addr: cfg.Address})
}
"""

FILES = {
    **go_stub_files(),
    "events/load.go": LOAD,
    "events/clients.go": CLIENTS,
    "events/go.mod": go_mod("events", "github.com/redis/go-redis/v9"),
    "events/events.go": EVENTS,
    "events/store.go": STORE,
    "events/cache.go": CACHE,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoRedisTests(unittest.TestCase):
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

    def test_channels(self):
        edges = sorted(
            (
                r.target_match["qualified_name"]
                .split("::", 1)[-1]
                .replace("::message-destination::", " "),
                r.type,
                r.properties["client"],
                r.properties["line"],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                ("redis chan:*", "CONSUMES", "go-redis", 15),
                ("redis chan:*", "PUBLISHES", "go-redis", 16),
                ("redis chan:updates", "CONSUMES", "go-redis", 13),
                ("redis chan:updates", "PUBLISHES", "go-redis", 12),
            ],
        )

    def test_datastore_uses(self):
        uses = sorted(
            (
                r.source_match["qualified_name"].split("::")[2].rsplit(".", 1)[-1],
                r.target_match["qualified_name"],
                r.properties["method"],
                r.properties["line"],
                r.properties["evidence_type"],
            )
            for r in self.output.relationships
            if r.type == "USES_DATASTORE"
        )
        self.assertEqual(
            [(name, method, line) for name, _, method, line, _ in uses],
            [
                ("Lookup", "Get", 6),
                ("Run", "PSubscribe", 15),
                ("Run", "Publish", 12),
                ("Run", "Publish", 16),
                ("Run", "Subscribe", 13),
                ("Run", "Subscribe", 14),
            ],
        )
        self.assertEqual({u[1] for u in uses}, {"r::datastore::redis"})
        self.assertEqual({u[4] for u in uses}, {"resolved"})
        (store,) = [n for n in self.output.nodes if "Datastore" in n.labels]
        self.assertEqual(store.properties["name"], "redis")

    def test_datastore_addresses(self):
        addresses = sorted(
            (
                r.source_match["qualified_name"],
                r.target_labels,
                r.target_match["qualified_name"],
                r.properties["line"],
                r.properties["evidence_type"],
            )
            for r in self.output.relationships
            if r.type == "ADDRESSED_BY"
        )
        self.assertEqual(
            addresses,
            [
                (
                    "r::datastore::redis",
                    ["ConfigKey"],
                    "r::config-key::redis.address",
                    18,
                    "name_matched",
                ),
                (
                    "r::datastore::redis",
                    ["ConfigKey"],
                    "r::config-key::singlehostaddr",
                    29,
                    "name_matched",
                ),
                (
                    "r::datastore::redis",
                    ["EnvironmentVariable"],
                    "r::environment-variable::REDIS_ADDR",
                    19,
                    "resolved",
                ),
            ],
        )

    def test_config_reads(self):
        reads = sorted(
            (
                r.source_match["qualified_name"].split("::")[2].rsplit(".", 1)[-1],
                r.target_match["qualified_name"],
                r.properties["line"],
                r.properties["rule_id"],
            )
            for r in self.output.relationships
            if r.type == "READS_CONFIG"
        )
        self.assertEqual(
            reads,
            [
                (
                    "Cache",
                    "r::config-key::singlehostaddr",
                    29,
                    "service-contracts.config-read-go",
                ),
                (
                    "Clients",
                    "r::config-key::redis.address",
                    18,
                    "service-contracts.config-read-go",
                ),
            ],
        )

    def test_unread(self):
        unread = self.output.metadata.custom_metrics["unread"]
        self.assertIsNone(unread.get("consume:channel_pattern"))
        self.assertEqual(unread.get("consume:destination_not_literal"), 1)


if __name__ == "__main__":
    unittest.main()
