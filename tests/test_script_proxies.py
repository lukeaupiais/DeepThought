"""Gateway routes a JavaScript or TypeScript server builds in code with
http-proxy-middleware, and requests reaching a service through them."""

from dataclasses import replace
import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.routes.gateways import GatewayRoute
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.model import HttpRequest, HttpRoute
from deepthought.analysis.tools.service_contracts.resolve import resolve_requests

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

V3 = "scip-typescript npm http-proxy-middleware 3.0.5 dist/`factory.d.ts`/createProxyMiddleware()."
V2 = "scip-typescript npm http-proxy-middleware 2.0.6 dist/`index.d.ts`/createProxyMiddleware()."
APP_USE = (
    "scip-typescript npm @types/express-serve-static-core 4.19.7 "
    "`index.d.ts`/Application#use."
)
ROUTER_USE = (
    "scip-typescript npm @types/express-serve-static-core 4.19.7 "
    "`index.d.ts`/Router#use."
)

GATEWAY = """import express from "express";
import { createProxyMiddleware } from "http-proxy-middleware";
import billing from "./billing";
const app = express();
const usersTarget = process.env.USERS_URL || "http://users:5001";
app.use("/api/users", createProxyMiddleware({ target: usersTarget, pathRewrite: { "^/api/users": "" } }));
app.use("/api/notes", createProxyMiddleware({ target: "http://notes:5000/notes", pathRewrite: (path) => path.replace(/^\\/api\\/notes/, "") }));
app.use("/api/files", createProxyMiddleware({ target: process.env.FILES_URL, pathRewrite: (path) => "/files" + path }));
app.use("/api/billing", billing);
app.use("/api/odd", createProxyMiddleware({ target: "http://odd:1", pathRewrite: (path) => path.split("/").pop() }));
const router = express.Router();
router.use("/x", createProxyMiddleware({ target: "http://x:1" }));
const loose = createProxyMiddleware({ target: "http://loose:1" });
"""
BILLING = """import { createProxyMiddleware } from "http-proxy-middleware";
const billing = [check, createProxyMiddleware({ target: "http://billing:7000", pathRewrite: (path, req) => req.originalUrl })];
export default billing;
"""
LEGACY = """import { createProxyMiddleware } from "http-proxy-middleware";
app.use(createProxyMiddleware(["/api/v1", "/health"], { target: "http://legacy:9000", pathRewrite: { "^/api/v1": "/v1" } }));
"""

NEST_USE = (
    "scip-typescript npm @nestjs/common 11.1.6 "
    "interfaces/`nest-application.interface.d.ts`/INestApplication#use()."
)
# Route tables a loop mounts from: entries of an object (imported), an array
# of objects (its rewrite keyed per element), and a table built at run time.
TABLES = """import { createProxyMiddleware } from "http-proxy-middleware";
import { SERVICES } from "./services";
const ROUTES = [
  { path: "/api/orders", target: "http://orders:3006" },
  { path: "/api/carts", target: "http://carts:3005" },
];
async function bootstrap(app, names) {
  Object.entries(SERVICES).forEach(([path, target]) => {
    app.use(path, createProxyMiddleware({ target, pathRewrite: (rest) => rest }));
  });
  ROUTES.forEach((route) => app.use(route.path, createProxyMiddleware({ target: route.target, pathRewrite: { [`^${route.path}`]: "/v1" /* per element */ } })));
  names.forEach((name) => app.use(name, createProxyMiddleware({ target: "http://x:1" })));
}
"""
SERVICES = """export const SERVICES = {
  "/api/users": "http://users:3002",
  "/api/menus": process.env.MENU_URL || "http://menus:3004",
} as const;
"""


class _Index:
    """``symbols(file, line, column)`` from the names written on a line:
    each occurrence of ``name`` on ``line`` is given ``symbol``."""

    def __init__(self, sources, names):
        self.at = {}
        for file, (_, content) in sources.items():
            lines = content.decode().split("\n")
            for number, line in enumerate(lines, 1):
                for name, symbol in names.get(file, ()):
                    start = 0
                    while (column := line.find(name + "(", start)) >= 0:
                        # The symbol is the last name's: ``use`` of ``a.use``.
                        last = column + name.rfind(".") + 1
                        self.at[(file, number, last)] = (symbol,)
                        start = column + 1

    def symbols(self, file, line, column):
        return self.at.get((file, line, column), ())

    def covers(self, file):
        return True


def _sources(files):
    from deepthought.analysis.tools.tree_sitter.syntax import make_parser

    found = {}
    for file, text in files.items():
        content = text.encode()
        found[file] = (make_parser("typescript", ".ts").parse(content), content)
    return found


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class ProxyRouteTests(unittest.TestCase):
    def read(self, files, names):
        from deepthought.analysis.tools.service_contracts.routes.script_proxies import (
            ProxyRoutes,
        )

        sources = _sources(files)

        def resolve(file, specifier):
            name = specifier.lstrip("./") + ".ts"
            return name if name in sources else None

        routes, unread = ProxyRoutes(
            sources, _Index(sources, names), None, resolve
        ).read()
        return (
            sorted(
                (
                    r.file,
                    r.line,
                    "/" + "/".join(r.prefix),
                    r.target,
                    "/" + "/".join(r.replacement),
                )
                for r in routes
            ),
            sorted((u.file, u.line, u.reason) for u in unread),
        )

    def test_mounted_proxies_forward_under_their_mount(self):
        routes, unread = self.read(
            {"gateway.ts": GATEWAY, "billing.ts": BILLING},
            {
                "gateway.ts": [
                    ("createProxyMiddleware", V3),
                    ("use", APP_USE),
                    ("router.use", ROUTER_USE),
                ],
                "billing.ts": [("createProxyMiddleware", V3)],
            },
        )
        self.assertEqual(
            routes,
            [
                # The whole original URL, mount included.
                ("billing.ts", 2, "/api/billing", "billing", "/api/billing"),
                # From version 3 the rewrite gets the path after the mount,
                # so a rule naming the mount only applies below it again.
                # A target an environment variable may set names no host.
                ("gateway.ts", 6, "/api/users", None, "/"),
                ("gateway.ts", 6, "/api/users/api/users", None, "/"),
                # The target's own path comes first.
                ("gateway.ts", 7, "/api/notes", "notes", "/notes"),
                ("gateway.ts", 7, "/api/notes/api/notes", "notes", "/notes"),
                # A literal put before the path after the mount; the host is
                # an environment variable's.
                ("gateway.ts", 8, "/api/files", None, "/files"),
            ],
        )
        self.assertEqual(
            unread,
            [
                ("gateway.ts", 10, "proxy_not_read"),
                ("gateway.ts", 12, "proxy_mount_unknown"),
                ("gateway.ts", 13, "proxy_not_mounted"),
            ],
        )

    def test_proxies_mounted_in_a_loop_over_a_route_table(self):
        routes, unread = self.read(
            {"gateway.ts": TABLES, "services.ts": SERVICES},
            {"gateway.ts": [("createProxyMiddleware", V3), ("app.use", NEST_USE)]},
        )
        self.assertEqual(
            routes,
            [
                # One per element of the table, each with its own target (a
                # variable's names no host).
                ("gateway.ts", 9, "/api/menus", None, "/"),
                ("gateway.ts", 9, "/api/users", "users", "/"),
                # From version 3 the rewrite is given the path under the
                # mount, so the key folded per element matches only below it.
                ("gateway.ts", 11, "/api/carts", "carts", "/"),
                ("gateway.ts", 11, "/api/carts/api/carts", "carts", "/v1"),
                ("gateway.ts", 11, "/api/orders", "orders", "/"),
                ("gateway.ts", 11, "/api/orders/api/orders", "orders", "/v1"),
            ],
        )
        # A table only known at run time: the mount is not known.
        self.assertEqual(unread, [("gateway.ts", 12, "proxy_mount_unknown")])

    def test_before_version_3_the_whole_path_is_filtered_and_rewritten(self):
        routes, unread = self.read(
            {"legacy.ts": LEGACY},
            {"legacy.ts": [("createProxyMiddleware", V2), ("use", APP_USE)]},
        )
        self.assertEqual(
            routes,
            [
                ("legacy.ts", 2, "/api/v1", "legacy", "/v1"),
                ("legacy.ts", 2, "/health", "legacy", "/health"),
            ],
        )
        self.assertEqual(unread, [])

    def test_without_the_library_nothing_is_read(self):
        routes, unread = self.read(
            {"gateway.ts": GATEWAY, "billing.ts": BILLING},
            {"gateway.ts": [("use", APP_USE)]},
        )
        self.assertEqual((routes, unread), ([], []))


FASTIFY = """const fastify = require("fastify")()
const proxy = require("@fastify/http-proxy")
const USERS = "/api/users"
fastify.register(proxy, { upstream: "http://users:3001/ignored", prefix: USERS, rewritePrefix: "/users" })
fastify.register(require("@fastify/http-proxy"), { upstream: process.env.ORDERS_URL, prefix: "/api/orders", httpMethods: ["GET", "post"] })
fastify.register(async (api) => {
  api.register(proxy, { upstream: "http://notes:3002", prefix: "/notes" })
}, { prefix: "/v2" })
fastify.register(proxy, { upstream: "http://odd:1", prefix: "/odd", preRewrite: (url) => url })
fastify.register(proxy, { upstream: "http://tenant:1", prefix: "/:tenant/avatar" })
fastify.register(proxy, options)
"""

EXPRESS = """const express = require("express");
const proxy = require("express-http-proxy");
const app = express();
const AUTH = process.env.AUTH_URL;
const options = (name) => ({ timeout: 5000 });
app.use("/users", proxy("http://users:8001/ignored"));
app.use("/api/auth", proxy(AUTH, { proxyReqPathResolver: (req) => `/api/auth${req.url}` }));
app.use("/api/user/login", proxy(AUTH, { ...shared, proxyReqPathResolver: () => "/api/auth/login" }));
app.use("/api/orders", proxy("orders:8002", options("orders")));
app.use("/api/whole", proxy("whole:1", { proxyReqPathResolver(req) { const p = req.originalUrl; log(p); return p; } }));
app.use("/api/odd", proxy("odd:1", { ...shared }));
app.use("/api/kept", proxy("kept:1", { filter: (req) => req.method === "GET" }));
app.use("/api/fn", proxy(() => "http://fn:1"));
"""


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class ExpressProxyTests(unittest.TestCase):
    def test_mounted_proxies_forward_the_path_after_the_mount(self):
        from deepthought.analysis.tools.service_contracts.routes.script_proxies import (
            ProxyRoutes,
        )

        sources = _sources({"gateway.js": EXPRESS})
        routes, unread = ProxyRoutes(
            sources, _Index(sources, {"gateway.js": [("use", APP_USE)]})
        ).read()
        self.assertEqual(
            sorted(
                (
                    r.line,
                    "/" + "/".join(r.prefix),
                    r.target,
                    "/" + "/".join(r.replacement),
                    r.max_rest,
                )
                for r in routes
            ),
            [
                # The host's own path is not sent.
                (6, "/users", "users", "/", None),
                (7, "/api/auth", None, "/api/auth", None),
                # One literal path: only the mount itself goes there.
                (8, "/api/user/login", None, "/api/auth/login", 0),
                # Options a module function returns; a host without scheme.
                (9, "/api/orders", "orders", "/", None),
                (10, "/api/whole", "whole", "/api/whole", None),
                # A host picked in code names no service; the path is known.
                (13, "/api/fn", None, "/", None),
            ],
        )
        self.assertEqual(
            sorted((u.line, u.reason) for u in unread),
            [(11, "proxy_not_read"), (12, "proxy_not_read")],
        )


@unittest.skipUnless(READY, "tree-sitter TypeScript is not installed")
class FastifyProxyTests(unittest.TestCase):
    def test_registered_proxies_forward_with_the_prefix_replaced(self):
        from types import SimpleNamespace

        from deepthought.analysis.adapters.frameworks.fastify.plugins import (
            FastifyPlugins,
        )
        from deepthought.analysis.tools.service_contracts.routes.script_proxies import (
            ProxyRoutes,
        )

        sources = _sources({"gateway.js": FASTIFY})
        index = _Index(sources, {})
        fastify = FastifyPlugins(
            [
                (SimpleNamespace(file=f, language="javascript"), content, tree)
                for f, (tree, content) in sources.items()
            ],
            index,
            lambda file, specifier, files: None,
        )
        routes, unread = ProxyRoutes(sources, index, None, None, fastify).read()
        self.assertEqual(
            sorted(
                (
                    r.line,
                    "/" + "/".join(r.prefix),
                    r.target,
                    "/" + "/".join(r.replacement),
                    r.methods,
                )
                for r in routes
            ),
            [
                # The upstream's own path is not sent.
                (4, "/api/users", "users", "/users", ()),
                # An upstream an environment variable sets names no host.
                (5, "/api/orders", None, "/", ("GET", "POST")),
                # Under the prefix of the plugin registering it.
                (7, "/v2/notes", "notes", "/", ()),
            ],
        )
        self.assertEqual(
            sorted((u.line, u.reason) for u in unread),
            [(9, "proxy_not_read"), (10, "proxy_not_read"), (11, "proxy_not_read")],
        )


def _route(identifier, path, service):
    return HttpRoute(
        id=identifier,
        file=f"{service}/app.ts",
        line=1,
        column=0,
        handler_id="h." + identifier,
        methods=("GET",),
        path=path,
        framework="express",
        service=service,
    )


def _request(identifier, url):
    return HttpRequest(
        id=identifier,
        file="web/api.ts",
        line=1,
        column=0,
        caller_id=None,
        method="GET",
        url=url,
        client="fetch",
    )


class GatewayPortTests(unittest.TestCase):
    def test_a_loopback_request_no_route_serves_goes_through_a_gateway(self):
        routes = [_route("login", "/login", "users"), _route("own", "/api/own", "web")]
        gateways = [
            GatewayRoute(
                "gw.ts", 3, "http-proxy-middleware", ("api", "users"), (), "users"
            )
        ]
        found = resolve_requests(
            routes,
            [
                _request("via", "http://localhost:8080/api/users/login"),
                # A route serving the whole path is the request's own.
                _request("own", "http://localhost:8080/api/own"),
                _request("none", "http://localhost:8080/api/other"),
                # An outside host is not forwarded.
                _request("out", "https://api.example.com/api/users/login"),
            ],
            gateways,
        )
        self.assertEqual(
            [(r.request_id, r.status, r.route_id, r.gateway) for r in found],
            [
                ("via", "linked", "login", "gw.ts:3"),
                ("own", "linked", "own", None),
                ("none", "unresolved", None, None),
                ("out", "unresolved", None, None),
            ],
        )

    def test_a_gateway_forwarding_to_a_local_port_reaches_the_program_there(self):
        # Both programs serve /profile; the gateway sends /user to the one
        # listening on 3001 and /captain to the one on 3002.
        routes = [
            _route("user", "/profile", "users"),
            _route("captain", "/profile", "captains"),
        ]
        gateways = [
            GatewayRoute(
                "gw.js", 5, "express-http-proxy", ("user",), (), "localhost", port=3001
            ),
            GatewayRoute(
                "gw.js",
                7,
                "express-http-proxy",
                ("captain",),
                (),
                "localhost",
                port=3002,
            ),
        ]
        found = resolve_requests(
            routes,
            [
                _request("u", PLACEHOLDER + "/user/profile"),
                _request("c", PLACEHOLDER + "/captain/profile"),
            ],
            gateways,
            ports={3001: ["users"], 3002: ["captains"]},
        )
        self.assertEqual(
            [(r.request_id, r.status, r.route_id, r.gateway) for r in found],
            [("u", "linked", "user", "gw.js:5"), ("c", "linked", "captain", "gw.js:7")],
        )

    def test_a_request_to_the_gateway_service_goes_through_its_gateway(self):
        # The request names the gateway's own service, whose only route is
        # /health: its gateway route forwards /api/users on.
        routes = [
            _route("health", "/health", "gateway"),
            _route("login", "/login", "users"),
        ]
        gateways = [
            GatewayRoute(
                "gateway/app.ts", 9, "express-http-proxy", ("api", "users"), (), "users"
            )
        ]
        request = HttpRequest(
            id="r",
            file="web/api.ts",
            line=1,
            column=0,
            caller_id=None,
            method="GET",
            url="http://gateway:3000/api/users/login",
            client="fetch",
        )
        found = resolve_requests(
            routes,
            [request, replace(request, id="none", url="http://gateway:3000/other")],
            gateways,
            project=lambda file: file.split("/")[0],
        )
        self.assertEqual(
            [(r.request_id, r.status, r.route_id, r.gateway) for r in found],
            [
                ("r", "linked", "login", "gateway/app.ts:9"),
                ("none", "unresolved", None, None),
            ],
        )


if __name__ == "__main__":
    unittest.main()
