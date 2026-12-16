"""Connect and nice-grpc clients in TypeScript, named by their descriptors."""

import asyncio
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.adapters.frameworks.connect.clients import (
    CONNECT_CALL,
    CONNECT_IMPL,
    NEST_CALL,
    NEST_CONTROLLER,
    NEST_METHOD,
)
from deepthought.analysis.tools.data_contracts.tables import satisfies, workspace_links
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.core.tools.evidence import get_rule

READY = all(
    importlib.util.find_spec(m)
    for m in ("tree_sitter", "tree_sitter_typescript", "grpc_tools")
)

PROTO_A = """\
syntax = "proto3";
package a.v1;
message R {}
service Users { rpc Find (R) returns (R); }
service Usage { rpc GetBalance (R) returns (R); }
"""

# The same simple name in another package: only the descriptor's full name
# tells the two apart.
PROTO_B = """\
syntax = "proto3";
package b.v1;
message R {}
service Users { rpc Find (R) returns (R); rpc Remove (R) returns (R); }
"""

CONNECT_A = """\
import { MethodKind } from "@bufbuild/protobuf";
export const Users = {
  typeName: "a.v1.Users",
  methods: { find: { name: "Find", kind: MethodKind.Unary } },
} as const;
"""

CONNECT_B = CONNECT_A.replace("a.v1.Users", "b.v1.Users")

TS_PROTO = """\
export type UsageServiceDefinition = typeof UsageServiceDefinition;
export const UsageServiceDefinition = {
  name: "Usage",
  fullName: "a.v1.Usage",
  methods: { getBalance: { name: "GetBalance" } },
} as const;
export interface UsageServiceClient<CallOptionsExt = {}> {
  getBalance(request: {}): Promise<{}>;
}
export interface UsageServiceImplementation<CallContextExt = {}> {
  getBalance(request: {}): Promise<{}>;
}
"""

SERVICE = """\
import { createPromiseClient, PromiseClient } from "@connectrpc/connect";
import { Users } from "@acme/api/lib/a/v1/users_connect";
import { Users as OtherUsers } from "@acme/api/lib/b/v1/users_connect";

const transport = {};

function createServiceClient<T>(type: T, options?: {}): PromiseClient<T> {
  return new Proxy(createPromiseClient(type, transport), {});
}

export const usersClient = createPromiseClient(Users, transport);
export const otherClient = createServiceClient(OtherUsers);
"""

PAGE = """\
import { usersClient, otherClient } from "../service";

export async function load() {
  await usersClient.find({});
  await otherClient.remove({});
}
"""

SERVER = """\
import { createClient } from "nice-grpc";
import { UsageServiceClient, UsageServiceDefinition } from "@acme/api/lib/usage.pb";
import { Users } from "@acme/api/lib/a/v1/users_connect";
import { PromiseClient } from "@connectrpc/connect";

export class Billing {
  constructor(private readonly usage: UsageServiceClient, private users: PromiseClient<typeof Users>) {}

  async run() {
    await this.usage.getBalance({});
    await this.users.find({});
    await createClient(UsageServiceDefinition, channel).getBalance({});
  }
}
"""

CONNECT_SERVER = """\
import { ServiceImpl } from "@connectrpc/connect";
import { Users } from "@acme/api/lib/b/v1/users_connect";

export class UsersAPI implements ServiceImpl<typeof Users> {
  async find(req: {}) { return {}; }
  async remove(req: {}) { return {}; }
  async helper() {}
}
"""

NICE_SERVER = """\
import { UsageServiceImplementation } from "@acme/api/lib/usage.pb";

export class UsageImpl implements Partial<UsageServiceImplementation> {
  async getBalance(req: {}) { return {}; }
}
"""

# grpc-js through grpc-tools' typings: server.addService(UsageService, impl).
GRPC_JS_SERVER = """\
import { IUsageServer } from "@acme/api/lib/usage_grpc_pb";
import { Server as HttpServer } from "http";

export class LegacyUsage implements IUsageServer {
  getBalance(call: {}, callback: {}) {}
}

// Not a service of the protos.
export class Web implements HttpServer {
  listen() {}
}
"""

# A proto without a package: ts-proto's fullName is the bare service name.
PROTO_BARE = """\
syntax = "proto3";
message W {}
service Dispatcher { rpc Register (W) returns (W); rpc Listen (W) returns (stream W); }
"""

TS_PROTO_BARE = """\
export type DispatcherDefinition = typeof DispatcherDefinition;
export const DispatcherDefinition = {
  name: 'Dispatcher',
  fullName: 'Dispatcher',
  methods: { register: { name: 'Register' }, listen: { name: 'Listen' } },
} as const;
export interface DispatcherClient<CallOptionsExt = {}> {
  register(request: {}): Promise<{}>;
}
"""

# The generated module behind a barrel index; a function declared to
# return the client type; fields whose declared types hold the client,
# whatever is assigned to them.
WORKER = """\
import { DispatcherClient as PbDispatcherClient, DispatcherDefinition } from "./protoc/dispatcher";

export function createDispatcherRpc(channel: {}): PbDispatcherClient {
  return build(DispatcherDefinition, channel);
}

export class Worker {
  client: PbDispatcherClient;

  constructor(channel: {}) {
    this.client = createDispatcherRpc(channel);
  }

  async start() {
    await this.client.register({});
  }
}

export class Listener {
  client: PbDispatcherClient;

  constructor(worker: Worker) {
    this.client = worker.client;
  }

  async run() {
    await this.client.listen({});
  }
}

export class Pool {
  constructor(private readonly worker: Worker) {}

  async run() {
    await this.worker.client.listen({});
  }
}
"""

# A test double serves nothing.
FAKE = CONNECT_SERVER.replace("UsersAPI", "FakeUsers")

FILES = {
    "package.json": json.dumps({"private": True, "workspaces": ["packages/*"]}),
    "a/v1/users.proto": PROTO_A,
    "b/v1/users.proto": PROTO_B,
    "packages/api/package.json": json.dumps(
        {
            "name": "@acme/api",
            "version": "1.2.0",
            "main": "./lib/index.js",
            "exports": {"./lib/*": {"types": "./lib/*.d.ts"}},
        }
    ),
    "packages/api/tsconfig.json": json.dumps(
        {"compilerOptions": {"rootDir": "src", "outDir": "lib"}}
    ),
    "packages/api/src/a/v1/users_connect.ts": CONNECT_A,
    "packages/api/src/b/v1/users_connect.ts": CONNECT_B,
    "packages/api/src/usage.pb.ts": TS_PROTO,
    "dispatcher.proto": PROTO_BARE,
    "packages/server/src/protoc/dispatcher/dispatcher.ts": TS_PROTO_BARE,
    "packages/server/src/protoc/dispatcher/index.ts": "export * from './dispatcher';\n",
    "packages/server/src/worker.ts": WORKER,
    "packages/web/package.json": json.dumps(
        {"name": "web", "dependencies": {"@acme/api": "^1.0.0"}}
    ),
    "packages/web/src/service.ts": SERVICE,
    "packages/web/src/pages/page.tsx": PAGE,
    "packages/server/package.json": json.dumps(
        {"name": "server", "dependencies": {"@acme/api": "1.2.0"}}
    ),
    "packages/server/src/billing.ts": SERVER,
    "packages/server/src/users-api.ts": CONNECT_SERVER,
    "packages/server/src/usage-impl.ts": NICE_SERVER,
    "packages/server/src/legacy-usage.ts": GRPC_JS_SERVER,
    "packages/server/src/users-api.spec.ts": FAKE,
}


class WorkspaceLinkTests(unittest.TestCase):
    def test_ranges(self):
        self.assertTrue(satisfies("^1.0.0", "1.2.0"))
        self.assertFalse(satisfies("^2.0.0", "1.2.0"))
        self.assertTrue(satisfies("~1.2.0", "1.2.5"))
        self.assertFalse(satisfies("~1.2.0", "1.3.0"))
        self.assertTrue(satisfies("0.1.5", "0.1.5"))
        self.assertFalse(satisfies("^0.1.5", "0.2.0"))
        self.assertIsNone(satisfies(">=1 <2", "1.2.0"))

    def test_members(self):
        manifests = [
            (p, t.encode()) for p, t in FILES.items() if p.endswith("package.json")
        ]
        self.assertEqual(workspace_links(manifests), {"packages/api": "1.2.0"})


@unittest.skipUnless(READY, "tree-sitter grammars or grpcio-tools are missing")
@needs_typescript
class ConnectClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            cls.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def test_requests(self):
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].rpartition("::")[2],
                r.properties["line"],
                r.properties["rule_id"],
            )
            for r in self.output.relationships
            if r.type == "REQUESTS" and r.target_labels == ["GrpcMethod", "Contract"]
        )
        self.assertEqual(
            edges,
            [
                (
                    "packages/server/src/billing.ts",
                    "a.v1.Usage/GetBalance",
                    10,
                    CONNECT_CALL,
                ),
                (
                    "packages/server/src/billing.ts",
                    "a.v1.Usage/GetBalance",
                    12,
                    CONNECT_CALL,
                ),
                ("packages/server/src/billing.ts", "a.v1.Users/Find", 11, CONNECT_CALL),
                (
                    "packages/server/src/worker.ts",
                    "Dispatcher/Listen",
                    27,
                    CONNECT_CALL,
                ),
                (
                    "packages/server/src/worker.ts",
                    "Dispatcher/Listen",
                    35,
                    CONNECT_CALL,
                ),
                (
                    "packages/server/src/worker.ts",
                    "Dispatcher/Register",
                    15,
                    CONNECT_CALL,
                ),
                ("packages/web/src/pages/page.tsx", "a.v1.Users/Find", 4, CONNECT_CALL),
                (
                    "packages/web/src/pages/page.tsx",
                    "b.v1.Users/Remove",
                    5,
                    CONNECT_CALL,
                ),
            ],
        )
        self.assertEqual(get_rule(CONNECT_CALL).evidence_type, "pattern_matched")

    def test_handlers(self):
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.target_match["qualified_name"].rpartition("::")[2],
                r.properties["rule_id"],
            )
            for r in self.output.relationships
            if r.type == "HANDLES" and r.target_labels == ["GrpcMethod", "Contract"]
        )
        self.assertEqual(
            edges,
            [
                (
                    "LegacyUsage.getBalance",
                    "a.v1.Usage/GetBalance",
                    "service-contracts.grpc-js-server-interface",
                ),
                ("UsageImpl.getBalance", "a.v1.Usage/GetBalance", CONNECT_IMPL),
                ("UsersAPI.find", "b.v1.Users/Find", CONNECT_IMPL),
                ("UsersAPI.remove", "b.v1.Users/Remove", CONNECT_IMPL),
            ],
        )


GRPC_JS_PROTO = """\
syntax = "proto3";
package shop.v1;
message C {}
service CartService { rpc GetCart (C) returns (C); rpc EmptyCart (C) returns (C); }
"""

# ts-proto's grpc-js output (outputServices=grpc-js): the client class is
# made by makeGenericClientConstructor with the service's full name, and an
# interface of the same name types it.
GRPC_JS_GENERATED = """\
import { Client, makeGenericClientConstructor } from "@grpc/grpc-js";

export const CartServiceService = {
  getCart: { path: "/shop.v1.CartService/GetCart", requestStream: false },
  emptyCart: { path: "/shop.v1.CartService/EmptyCart", requestStream: false },
} as const;

export interface CartServiceClient extends Client {
  getCart(request: {}, callback: Function): void;
}

export const CartServiceClient = makeGenericClientConstructor(
  CartServiceService,
  "shop.v1.CartService",
) as unknown as { new (address: string, credentials: unknown): CartServiceClient };
"""

GRPC_JS_GATEWAY = """\
import { ChannelCredentials } from "@grpc/grpc-js";
import { CartServiceClient } from "../protos/shop";

const client = new CartServiceClient("", ChannelCredentials.createInsecure());

export class Checkout {
  constructor(private readonly cart: CartServiceClient) {}

  run() {
    client.getCart({}, () => {});
    this.cart.emptyCart({}, () => {});
  }
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars or grpcio-tools are missing")
@needs_typescript
class GrpcJsClientTests(unittest.TestCase):
    def test_requests(self):
        files = {
            "package.json": json.dumps({"name": "shop", "private": True}),
            "shop.proto": GRPC_JS_PROTO,
            "src/protos/shop.ts": GRPC_JS_GENERATED,
            "src/gateways/cart.ts": GRPC_JS_GATEWAY,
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
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].rpartition("::")[2],
                r.properties["line"],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "REQUESTS" and r.target_labels == ["GrpcMethod", "Contract"]
        )
        self.assertEqual(
            edges,
            [
                (
                    "src/gateways/cart.ts",
                    "shop.v1.CartService/EmptyCart",
                    11,
                    CONNECT_CALL,
                ),
                (
                    "src/gateways/cart.ts",
                    "shop.v1.CartService/GetCart",
                    10,
                    CONNECT_CALL,
                ),
            ],
        )


NEST_PROTO = """\
syntax = "proto3";
package heroes.v1;
message H {}
service HeroService {
  rpc FindOne (H) returns (H);
  rpc AddOne (H) returns (H);
  rpc Watch (stream H) returns (stream H);
}
service Villains { rpc findAll (H) returns (H); rpc Count (H) returns (H); }
"""

# ts-proto's nestJs=true output: the service's name as a constant, and a
# class decorator that applies GrpcMethod to the rpcs' methods.
NEST_GENERATED = """\
import { GrpcMethod, GrpcStreamMethod } from "@nestjs/microservices";

export const HERO_SERVICE_NAME = "HeroService";

export function HeroServiceControllerMethods() {
  return function (constructor: Function) {
    const grpcMethods: string[] = ["findOne", "addOne"];
    for (const method of grpcMethods) {
      const descriptor: any = Reflect.getOwnPropertyDescriptor(constructor.prototype, method);
      GrpcMethod("HeroService", method)(constructor.prototype[method], method, descriptor);
    }
    const grpcStreamMethods: string[] = ["watch"];
    for (const method of grpcStreamMethods) {
      const descriptor: any = Reflect.getOwnPropertyDescriptor(constructor.prototype, method);
      GrpcStreamMethod("HeroService", method)(constructor.prototype[method], method, descriptor);
    }
  };
}
"""

NEST_HEROES = """\
import { Controller } from "@nestjs/common";
import { HeroServiceControllerMethods } from "./gen/heroes";

@Controller()
@HeroServiceControllerMethods()
export class HeroesController {
  findOne(request: {}) { return {}; }
  addOne(request: {}) { return {}; }
  watch(request: {}) { return {}; }
  helper() {}
}
"""

# The service defaults to the class's name and the rpc to the method's
# name capitalized: findAll routes "FindAll", which Villains lacks.
NEST_VILLAINS = """\
import { GrpcMethod as Rpc } from "@nestjs/microservices";

export class Villains {
  @Rpc()
  count(request: {}) { return {}; }

  @Rpc("Villains", "findAll")
  list(request: {}) { return {}; }

  @Rpc()
  findAll(request: {}) { return {}; }
}
"""

NEST_GATEWAY = """\
import { ClientGrpc } from "@nestjs/microservices";
import { HERO_SERVICE_NAME } from "./gen/heroes";

export class Gateway {
  private heroes: any;
  private villains: any;

  constructor(private readonly client: ClientGrpc) {}

  onModuleInit() {
    this.heroes = this.client.getService(HERO_SERVICE_NAME);
    this.villains = this.client.getService<any>("Villains");
  }

  run() {
    this.heroes.findOne({});
    this.villains.findAll({});
    this.villains.count({});
    this.client.getService("HeroService").addOne({});
  }
}
"""

# getService of something other than NestJS's client.
NEST_OTHER = """\
export function lookup(container: any) {
  container.getService("Villains").count({});
}
"""

NEST_FILES = {
    "package.json": json.dumps({"name": "heroes", "private": True}),
    "heroes.proto": NEST_PROTO,
    "src/gen/heroes.ts": NEST_GENERATED,
    "src/heroes.controller.ts": NEST_HEROES,
    "src/villains.controller.ts": NEST_VILLAINS,
    "src/gateway.ts": NEST_GATEWAY,
    "src/other.ts": NEST_OTHER,
}


@unittest.skipUnless(READY, "tree-sitter grammars or grpcio-tools are missing")
@needs_typescript
class NestGrpcTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in NEST_FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            cls.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def edges(self, kind, index):
        return sorted(
            (
                r.source_match["qualified_name"].split("::")[index],
                r.target_match["qualified_name"].rpartition("::")[2],
                r.properties["rule_id"],
            )
            for r in self.output.relationships
            if r.type == kind and r.target_labels == ["GrpcMethod", "Contract"]
        )

    def test_clients(self):
        self.assertEqual(
            [(f, m, r) for f, m, r in self.edges("REQUESTS", 1)],
            [
                ("src/gateway.ts", "heroes.v1.HeroService/AddOne", NEST_CALL),
                ("src/gateway.ts", "heroes.v1.HeroService/FindOne", NEST_CALL),
                ("src/gateway.ts", "heroes.v1.Villains/Count", NEST_CALL),
                ("src/gateway.ts", "heroes.v1.Villains/findAll", NEST_CALL),
            ],
        )
        self.assertEqual(get_rule(NEST_CALL).evidence_type, "pattern_matched")

    def test_controllers(self):
        self.assertEqual(
            self.edges("HANDLES", 2),
            [
                (
                    "HeroesController.addOne",
                    "heroes.v1.HeroService/AddOne",
                    NEST_CONTROLLER,
                ),
                (
                    "HeroesController.findOne",
                    "heroes.v1.HeroService/FindOne",
                    NEST_CONTROLLER,
                ),
                (
                    "HeroesController.watch",
                    "heroes.v1.HeroService/Watch",
                    NEST_CONTROLLER,
                ),
                ("Villains.count", "heroes.v1.Villains/Count", NEST_METHOD),
                ("Villains.list", "heroes.v1.Villains/findAll", NEST_METHOD),
            ],
        )


# protoc-gen-es v2 descriptors, built from the protos and not committed; the
# same simple service name in two versions of the API.
ES_PROTOS = {
    "proto/acme/session/v2/session_service.proto": """\
syntax = "proto3";
package acme.session.v2;
message R {}
service SessionService { rpc ListSessions (R) returns (R); }
""",
    "proto/acme/session/v2beta/session_service.proto": """\
syntax = "proto3";
package acme.session.v2beta;
message R {}
service SessionService { rpc ListSessions (R) returns (R); }
""",
}

ES_CLIENT_PACKAGE = {
    "packages/client/src/helpers.ts": """\
import type { DescService } from "@bufbuild/protobuf";
import { createClient, Transport } from "@connectrpc/connect";

export function createClientFor<T extends DescService>(service: T) {
  return (transport: Transport) => createClient(service, transport);
}
""",
    "packages/client/src/v2.ts": """\
import { SessionService } from "@acme/proto/acme/session/v2/session_service_pb.js";
import { createClientFor } from "./helpers";

export const createSessionServiceClient = createClientFor(SessionService);
""",
    "web/src/grpc.service.ts": """\
import { createSessionServiceClient } from "../../packages/client/src/v2";

export class GrpcService {
  public session!: ReturnType<typeof createSessionServiceClient>;

  start(transport: any) {
    this.session = createSessionServiceClient(transport);
  }
}
""",
    "web/src/session.service.ts": """\
import { GrpcService } from "./grpc.service";

export class SessionService {
  constructor(private readonly grpcService: GrpcService) {}

  list() {
    return this.grpcService.session.listSessions({});
  }
}
""",
    "web/src/direct.ts": """\
import { createSessionServiceClient } from "../../packages/client/src/v2";

export function listing(transport: any) {
  const client = createSessionServiceClient(transport);
  return client.listSessions({});
}
""",
}


@unittest.skipUnless(READY, "tree-sitter grammars or grpcio-tools are missing")
@needs_typescript
class GeneratedDescriptorTests(unittest.TestCase):
    """A descriptor module built from the protos, not committed, and a
    client made through a function that returns the client factory."""

    def test_requests_through_uncommitted_descriptors_and_makers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in {**ES_PROTOS, **ES_CLIENT_PACKAGE}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].rpartition("::")[2],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "REQUESTS" and r.target_labels == ["GrpcMethod", "Contract"]
        )
        self.assertEqual(
            edges,
            [
                (
                    "web/src/direct.ts",
                    "acme.session.v2.SessionService/ListSessions",
                    CONNECT_CALL,
                ),
                (
                    "web/src/session.service.ts",
                    "acme.session.v2.SessionService/ListSessions",
                    CONNECT_CALL,
                ),
            ],
        )

    def test_requests_through_an_unbuilt_workspace_package(self):
        # The client package is imported by name, and its package.json
        # points at a bundle that was never built: the import resolves to
        # the entry's source.
        files = dict(ES_CLIENT_PACKAGE)
        files["packages/client/package.json"] = """\
{
  "name": "@acme/client",
  "exports": {
    "./v2": {"types": "./dist/v2.d.ts", "import": "./dist/v2.js"}
  }
}
"""
        for name in ("web/src/grpc.service.ts", "web/src/direct.ts"):
            files[name] = files[name].replace(
                '"../../packages/client/src/v2"', '"@acme/client/v2"'
            )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in {**ES_PROTOS, **files}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        self.assertEqual(
            sorted(
                r.source_match["qualified_name"].split("::")[1]
                for r in output.relationships
                if r.type == "REQUESTS"
                and r.target_labels == ["GrpcMethod", "Contract"]
            ),
            ["web/src/direct.ts", "web/src/session.service.ts"],
        )


if __name__ == "__main__":
    unittest.main()


class ConnectGoRegistrationTests(unittest.TestCase):
    """protoc-gen-connect-go's xconnect.NewXHandler(impl, ...), read from
    the syntax where the generated package is not committed."""

    def registrations(self, code):
        from deepthought.analysis.tools.service_contracts.rpc.grpc import (
            go_registrations,
        )
        from deepthought.analysis.tools.tree_sitter import syntax

        content = code.encode()
        tree = syntax.make_parser("go", ".go").parse(content)
        return go_registrations(tree, content)

    def test_handler_of_a_connect_package(self):
        found = self.registrations(
            "package session\n\n"
            'import "example.test/pkg/session/v2/sessionconnect"\n\n'
            "type Server struct{}\n\n"
            "func (s *Server) Register() {\n"
            "\tsessionconnect.NewSessionServiceHandler(s)\n"
            "}\n"
        )
        self.assertEqual(
            found,
            [
                (
                    "SessionService",
                    "Server",
                    "service-contracts.connect-go-handler",
                    8,
                    "example.test/pkg/session/v2/sessionconnect",
                )
            ],
        )

    def test_other_packages_and_unqualified_calls_are_not(self):
        found = self.registrations(
            "package x\n\n"
            'import "net/http"\n\n'
            "func f(s *S) {\n\thttp.NewFooHandler(s)\n\tNewBarHandler(s)\n}\n"
        )
        self.assertEqual(found, [])


class ConnectGoPackageTests(unittest.TestCase):
    """Which of several same-named services a connect package serves."""

    def test_the_proto_directory_the_package_path_ends_in(self):
        from types import SimpleNamespace

        from deepthought.analysis.tools.service_contracts.rpc.grpc import (
            ProtoIndex,
            _service_of_package,
        )

        index = ProtoIndex(
            [
                SimpleNamespace(
                    service=f"acme.session.{v}.SessionService",
                    method="ListSessions",
                    file=f"proto/acme/session/{v}/session_service.proto",
                    line=1,
                )
                for v in ("v2", "v2beta")
            ]
        )
        self.assertEqual(
            _service_of_package(
                index,
                "SessionService",
                "example.test/pkg/grpc/session/v2/sessionconnect",
            ),
            "acme.session.v2.SessionService",
        )
        self.assertIsNone(
            _service_of_package(index, "SessionService", "example.test/x/xconnect")
        )
        self.assertIsNone(_service_of_package(index, "SessionService", None))
