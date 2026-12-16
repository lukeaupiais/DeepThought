"""Go gRPC and Connect servers read from the Go type checker's facts: the
registered value's static type, wherever its package and constructor are."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from go_stubs import go_mod, needs_go, stub_directory

from deepthought.analysis.tools.service_contracts.rpc.grpc import (
    GO_CONNECT_HANDLER,
    GO_REGISTER_TYPED,
    GO_SERVER_IMPLEMENTER,
    GO_TYPED_CLIENT_RULE,
)
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

PROTO = """syntax = "proto3";
package shop.v1;
option go_package = "example.test/gen/pb";

message Req {}
message Res {}

service CartService {
  rpc Add(Req) returns (Res);
  rpc Get(Req) returns (Res);
}

service UserService {
  rpc Find(Req) returns (Res);
}
"""

# What protoc-gen-go-grpc and protoc-gen-connect-go generate, cut down.
GEN = {
    "go.mod": "module example.test/gen\n\ngo 1.22\n",
    "pb/cart_grpc.pb.go": """package pb

import "context"

type Req struct{}
type Res struct{}

type CartServiceServer interface {
\tAdd(context.Context, *Req) (*Res, error)
\tGet(context.Context, *Req) (*Res, error)
}

type Registrar interface{}

// protoc-gen-go-grpc writes each rpc's wire name into the client's package.
const (
\tCartService_Add_FullMethodName = "/shop.v1.CartService/Add"
\tCartService_Get_FullMethodName = "/shop.v1.CartService/Get"
)

type CartServiceClient interface {
\tAdd(ctx context.Context, in *Req) (*Res, error)
\tGet(ctx context.Context, in *Req) (*Res, error)
}

func NewCartServiceClient(cc any) CartServiceClient { return nil }

func RegisterCartServiceServer(s Registrar, srv CartServiceServer) {}
""",
    "pb/pbconnect/user.connect.go": """package pbconnect

import (
\t"context"

\t"example.test/gen/pb"
)

type UserServiceHandler interface {
\tFind(context.Context, *pb.Req) (*pb.Res, error)
}

type UnimplementedUserServiceHandler struct{}

func (UnimplementedUserServiceHandler) Find(context.Context, *pb.Req) (*pb.Res, error) {
\treturn nil, nil
}

func NewUserServiceHandler(svc UserServiceHandler, opts ...any) (string, any) {
\treturn "/shop.v1.UserService/", nil
}
""",
}

IMPL = """package impl

import (
\t"context"

\t"example.test/gen/pb"
\t"example.test/gen/pb/pbconnect"
)

type Cart struct{ base }

type base struct{}

func (base) Get(context.Context, *pb.Req) (*pb.Res, error) { return nil, nil }

func (c *Cart) Add(context.Context, *pb.Req) (*pb.Res, error) { return nil, nil }

func NewCart(name string) (*Cart, error) { return &Cart{}, nil }

type Users struct{}

func (*Users) Find(context.Context, *pb.Req) (*pb.Res, error) { return nil, nil }

func NewUsers() pb.CartServiceServer { return nil }

// UsersAPI is what the server holds: the handler and a start method.
type UsersAPI interface {
\tpbconnect.UserServiceHandler
\tStart() error
}

type UsersV2 struct{ pbconnect.UnimplementedUserServiceHandler }

func (UsersV2) Find(context.Context, *pb.Req) (*pb.Res, error) { return nil, nil }

func (UsersV2) Start() error { return nil }
"""

MAIN = """package main

import (
\t"example.test/gen/pb"
\t"example.test/gen/pb/pbconnect"
\t"example.test/server/impl"
)

type server struct{ users impl.UsersAPI }

func (s *server) serve() {
\tpbconnect.NewUserServiceHandler(s.users)
}

func main() {
\tcart, err := impl.NewCart("x")
\tif err != nil {
\t\treturn
\t}
\tpb.RegisterCartServiceServer(nil, cart)
\tpbconnect.NewUserServiceHandler(&impl.Users{})
\tpb.RegisterCartServiceServer(nil, impl.NewUsers())
}
"""

# A client held in a struct field and passed as a parameter: only the
# type checker knows these calls are on the generated client.
CLIENT = """package client

import (
\t"context"

\t"example.test/gen/pb"
)

type Checkout struct{ cart pb.CartServiceClient }

func New(cc any) *Checkout { return &Checkout{cart: pb.NewCartServiceClient(cc)} }

func (c *Checkout) Fill(ctx context.Context) {
\tc.cart.Add(ctx, &pb.Req{})
}

func Peek(ctx context.Context, cart pb.CartServiceClient) {
\tcart.Get(ctx, nil)
}
"""

# A type that only shares the generated client's name, in a package that is
# not the go_package of shop.proto: its calls are not rpcs.
LOOKALIKE = """package legacy

import "context"

type CartServiceClient struct{}

func (CartServiceClient) Add(ctx context.Context) {}

func Use(ctx context.Context, c CartServiceClient) {
\tc.Add(ctx)
}
"""

FILES = {
    "server/client/client.go": CLIENT,
    "server/legacy/legacy.go": LOOKALIKE,
    "proto/shop.proto": PROTO,
    **{f"{stub_directory('example.test/gen')}/{k}": v for k, v in GEN.items()},
    "server/go.mod": go_mod("example.test/server", "example.test/gen"),
    "server/impl/impl.go": IMPL,
    "server/main.go": MAIN,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoTypedServerTests(unittest.TestCase):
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

    def test_handlers_of_the_registered_types(self):
        handles = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].rpartition("::")[2],
                r.properties["rule_id"],
            )
            for r in self.output.relationships
            if r.type == "HANDLES"
        )
        # A method promoted from an embedded type serves too. A value
        # whose static type is an interface is served by the module's types
        # that implement it (UsersV2, not Users, which lacks Start); Cart,
        # which implements CartServiceServer, serves under the typed rule
        # alone.
        self.assertEqual(
            handles,
            [
                ("Cart.Add", "shop.v1.CartService/Add", GO_REGISTER_TYPED),
                ("Users.Find", "shop.v1.UserService/Find", GO_CONNECT_HANDLER),
                ("UsersV2.Find", "shop.v1.UserService/Find", GO_SERVER_IMPLEMENTER),
                ("base.Get", "shop.v1.CartService/Get", GO_REGISTER_TYPED),
            ],
        )
        self.assertIsNone(
            self.output.metadata.custom_metrics["unread"].get(
                "grpc_server:implementation_interface"
            )
        )

    def test_calls_on_the_generated_client_type(self):
        requests = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].rpartition("::")[2],
                r.properties["line"],
                r.properties["rule_id"],
            )
            for r in self.output.relationships
            if r.type == "REQUESTS"
        )
        self.assertEqual(
            requests,
            [
                ("Checkout.Fill", "shop.v1.CartService/Add", 14, GO_TYPED_CLIENT_RULE),
                ("Peek", "shop.v1.CartService/Get", 18, GO_TYPED_CLIENT_RULE),
            ],
        )


if __name__ == "__main__":
    unittest.main()
