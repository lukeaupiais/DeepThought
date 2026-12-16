"""NATS subjects (service_contracts.nats): nats.go calls and Msg literals
from the Go type checker's facts, nats-py calls the scip-python index names,
the variable-token family, and wildcard subscriptions."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.brokers import nats
from deepthought.analysis.tools.service_contracts.brokers.messaging import (
    MessageEndpoint,
)
from go_stubs import go_mod, go_stub_files, needs_go

PYTHON = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
GO = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

ORDERS = """package orders

import (
\t"context"

\t"github.com/nats-io/nats.go"
)

const Created = "orders.created"

func Run(ctx context.Context, nc *nats.Conn, id string) {
\tnc.Publish(Created, nil)
\tnc.PublishMsg(&nats.Msg{Subject: "orders.paid"})
\tnc.RequestWithContext(ctx, "billing.quote", nil)
\tjs, _ := nc.JetStream()
\tjs.Publish("orders."+id, nil)
}
"""

BILLING = """package billing

import "github.com/nats-io/nats.go"

func Run(nc *nats.Conn) {
\tnc.QueueSubscribe("orders.created", "billing", func(m *nats.Msg) {})
\tnc.Subscribe("billing.quote", func(m *nats.Msg) {})
\tnc.Subscribe("orders.>", func(m *nats.Msg) {})
}
"""

CONSUMERS = """package consumers

import (
\t"context"

\t"github.com/nats-io/nats.go"
\t"github.com/nats-io/nats.go/jetstream"
)

func Durable(ctx context.Context, js jetstream.JetStream) {
\tjs.CreateOrUpdateConsumer(ctx, "ORDERS", jetstream.ConsumerConfig{
\t\tDurable:       "billing",
\t\tFilterSubject: "orders.created",
\t})
\tjs.OrderedConsumer(ctx, "ORDERS", jetstream.OrderedConsumerConfig{
\t\tFilterSubjects: []string{"orders.paid", "orders.refunded"},
\t})
\t_ = nats.ConsumerConfig{FilterSubject: "orders.>"}
\t_ = jetstream.ConsumerConfig{Durable: "all"}
}

"""

LOCAL = """package local

import "github.com/nats-io/nats.go"

func Run(nc *nats.Conn) {
\tpublish := func(subject string) { nc.Publish(subject, nil) }
\tpublish("orders.audited")
\tpublish("orders.archived")
}
"""

SEARCH = """package search

import (
\t"github.com/nats-io/nats.go"
\t"github.com/nats-io/nats.go/micro"
)

const Prefix = "search"

func Serve(nc *nats.Conn, h micro.HandlerFunc) {
\tsvc, _ := micro.AddService(nc, micro.Config{
\t\tName:     "search",
\t\tEndpoint: &micro.EndpointConfig{Subject: "search.ping", Handler: h},
\t})
\tsvc.AddEndpoint("status", h)
\tsvc.AddEndpoint("query", h, micro.WithEndpointSubject("search.query"))
\tdocs := svc.AddGroup(Prefix).AddGroup("docs")
\tdocs.AddEndpoint("get", h)
\tsvc.AddGroup("admin").AddEndpoint("reset", h, micro.WithEndpointSubject("all.reset"))
}

func Client(nc *nats.Conn) {
\tnc.Publish("search.docs.get", nil)
}

type server struct{ svc micro.Service }

func (s *server) Admin(h micro.HandlerFunc) {
\ts.svc.AddEndpoint("health", h)
\tg := s.svc.AddGroup(Prefix)
\tg.AddEndpoint("purge", h)
}

func Nested(g micro.Group, h micro.HandlerFunc) {
\tg.AddEndpoint("unknown", h)
}
"""

QUEUES = """package queues

import (
\t"context"

\t"github.com/nats-io/nats.go/jetstream"
)

func queue(ctx context.Context, js jetstream.JetStream, subject string) {
\tjs.CreateOrUpdateConsumer(ctx, "ORDERS", jetstream.ConsumerConfig{
\t\tFilterSubjects: []string{subject},
\t})
}

func Run(ctx context.Context, js jetstream.JetStream) {
\tqueue(ctx, js, "orders.shipped")
}
"""

PY_SOURCE = b"""
import nats

PAID = "orders.paid"

async def run(nc, js, order_id):
    await nc.publish(PAID, b"x")
    await nc.subscribe(subject="orders.created", queue="billing")
    await js.publish(f"orders.{order_id}.shipped", b"x")
    await nc.request(order_id, b"x")
"""

PY_CLIENT = "scip-python python nats-py 2.9.0 `nats.aio.client`/Client#{}()."


class SubjectTests(unittest.TestCase):
    def test_wildcards_match_as_the_server_delivers(self):
        self.assertTrue(nats.matches("orders.*", "orders.created"))
        self.assertFalse(nats.matches("orders.*", "orders.a.b"))
        self.assertTrue(nats.matches("orders.>", "orders.a.b"))
        self.assertFalse(nats.matches("orders.>", "orders"))
        self.assertFalse(nats.matches("orders.created", "orders.paid"))

    def test_go_arguments(self):
        self.assertEqual(nats.go_argument(nats.GO_CORE, "Publish"), ("publish", 0))
        self.assertEqual(
            nats.go_argument(nats.GO_CORE, "RequestWithContext"), ("publish", 1)
        )
        self.assertEqual(nats.go_argument(nats.GO_JETSTREAM, "Publish"), ("publish", 1))
        self.assertIsNone(nats.go_argument("example.com/other", "Publish"))

    def test_expand_wildcards(self):
        def endpoint(role, destination):
            return MessageEndpoint(
                id=f"{role}:{destination}",
                file="f",
                line=1,
                column=0,
                declaration_id=None,
                role=role,
                broker="nats",
                destination=destination,
                client="nats.go",
            )

        expanded = nats.expand_wildcards(
            [
                endpoint("publish", "orders.created"),
                endpoint("publish", "orders.*"),
                endpoint("consume", "orders.>"),
            ]
        )
        self.assertEqual(
            sorted((e.role, e.destination) for e in expanded),
            [
                ("consume", "orders.>"),
                ("consume", "orders.created"),
                ("publish", "orders.*"),
                ("publish", "orders.created"),
            ],
        )


@unittest.skipUnless(PYTHON, "tree-sitter Python grammar is not installed")
class PythonNatsTests(unittest.TestCase):
    def test_python_endpoints(self):
        from deepthought.analysis.tools.tree_sitter.syntax import (
            make_parser,
            parse_source,
        )

        tree = parse_source(make_parser("python", ".py"), "python", ".py", PY_SOURCE)
        lines = {
            i + 1: (PY_CLIENT.format(m),)
            for i, text in enumerate(PY_SOURCE.decode().split("\n"))
            for m in ("publish", "subscribe", "request")
            if f".{m}(" in text
        }
        endpoints, unread = nats.python_endpoints(
            "worker.py",
            tree,
            PY_SOURCE,
            lambda file, line, column: lines.get(line, ()),
            "repo",
            [],
        )
        self.assertEqual(
            sorted((e.role, e.destination, e.line) for e in endpoints),
            [
                ("consume", "orders.created", 8),
                ("publish", "orders.*.shipped", 9),
                ("publish", "orders.paid", 7),
            ],
        )
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(10, "publish", "destination_not_literal")],
        )


@unittest.skipUnless(GO, "tree-sitter Go grammar is not installed")
@needs_go
class GoNatsTests(unittest.TestCase):
    def test_go_subjects(self):
        files = {
            **go_stub_files(),
            "shop/go.mod": go_mod("shop", "github.com/nats-io/nats.go"),
            "shop/orders/orders.go": ORDERS,
            "shop/billing/billing.go": BILLING,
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
                r.target_match["qualified_name"]
                .split("::", 1)[-1]
                .replace("::message-destination::", " "),
                r.type,
                r.source_match["qualified_name"].split("::")[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        orders, billing = "shop/orders/orders.go", "shop/billing/billing.go"
        self.assertEqual(
            edges,
            [
                ("nats billing.quote", "CONSUMES", billing, 7),
                ("nats billing.quote", "PUBLISHES", orders, 14),
                ("nats orders.*", "PUBLISHES", orders, 16),
                ("nats orders.>", "CONSUMES", billing, 8),
                ("nats orders.created", "CONSUMES", billing, 6),
                ("nats orders.created", "CONSUMES", billing, 8),
                ("nats orders.created", "PUBLISHES", orders, 12),
                ("nats orders.paid", "CONSUMES", billing, 8),
                ("nats orders.paid", "PUBLISHES", orders, 13),
            ],
        )
        rules = {
            r.properties["rule_id"]
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        }
        self.assertEqual(
            rules,
            {
                "service-contracts.nats-go-publish",
                "service-contracts.nats-go-subscribe",
            },
        )

    def test_consumer_config_filters(self):
        """A JetStream consumer configuration consumes the subjects it
        filters on; a configuration without a filter is not a consume."""
        files = {
            **go_stub_files(),
            "shop/go.mod": go_mod("shop", "github.com/nats-io/nats.go"),
            "shop/consumers/consumers.go": CONSUMERS,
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
                r.target_match["qualified_name"]
                .split("::", 1)[-1]
                .replace("::message-destination::", " "),
                r.type,
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                ("nats orders.>", "CONSUMES", 18),
                ("nats orders.created", "CONSUMES", 11),
                ("nats orders.paid", "CONSUMES", 15),
                ("nats orders.refunded", "CONSUMES", 15),
            ],
        )

    def test_micro_endpoints(self):
        """An endpoint of a micro service consumes its subject: its name,
        or the subject its options give, under its groups' prefixes; a
        service's own endpoints have none, however the service is reached."""
        files = {
            **go_stub_files(),
            "shop/go.mod": go_mod("shop", "github.com/nats-io/nats.go"),
            "shop/search/search.go": SEARCH,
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
                r.target_match["qualified_name"]
                .split("::", 1)[-1]
                .replace("::message-destination::", " "),
                r.type,
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                ("nats admin.all.reset", "CONSUMES", 19),
                ("nats health", "CONSUMES", 29),
                ("nats search.docs.get", "CONSUMES", 18),
                ("nats search.docs.get", "PUBLISHES", 23),
                ("nats search.ping", "CONSUMES", 13),
                ("nats search.purge", "CONSUMES", 31),
                ("nats search.query", "CONSUMES", 16),
                ("nats status", "CONSUMES", 15),
            ],
        )
        # A group given as a parameter has prefixes the file does not show.
        self.assertEqual(
            output.metadata.custom_metrics["unread"], {"consume:group_not_followed": 1}
        )


@unittest.skipUnless(GO, "tree-sitter Go grammar is not installed")
@needs_go
@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-go"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-go and the scip extra",
)
class GoConsumerWrapperTests(unittest.TestCase):
    def test_filter_subjects_a_wrapper_is_given(self):
        """Subjects a wrapper puts in a consumer configuration, or a
        function literal publishes to, take what its callers pass, at the
        line of the call that gives them."""
        files = {
            **go_stub_files(),
            "shop/go.mod": go_mod("shop", "github.com/nats-io/nats.go"),
            "shop/queues/queues.go": QUEUES,
            "shop/local/local.go": LOCAL,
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
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.type,
                r.properties["line"],
                tuple(r.properties.get("argument_from") or ()),
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                # A function literal bound in its function takes what the
                # calls of its name there pass.
                ("orders.archived", "PUBLISHES", 8, ("shop/local/local.go:8",)),
                ("orders.audited", "PUBLISHES", 7, ("shop/local/local.go:7",)),
                ("orders.shipped", "CONSUMES", 16, ("shop/queues/queues.go:16",)),
            ],
        )


if __name__ == "__main__":
    unittest.main()
