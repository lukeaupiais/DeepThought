"""Go routes registered through the module's own functions: a route group
type wrapping a router, a helper registering a handler under each of
several paths. The function is known by what it passes its parameters to,
not by its name."""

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

WRAPPER = """package api

import (
	"net/http"

	"github.com/gin-gonic/gin"
)

type group struct {
	grp    *gin.RouterGroup
	policy string
}

func wrap(grp *gin.RouterGroup, policy string) *group {
	return &group{grp: grp, policy: policy}
}

func (a *group) With(policy string) *group {
	return &group{grp: a.grp, policy: policy}
}

func (a *group) handle(method, rel string, handlers ...gin.HandlerFunc) gin.IRoutes {
	return a.grp.Handle(method, rel, handlers...)
}

func (a *group) GET(rel string, h ...gin.HandlerFunc) gin.IRoutes {
	return a.handle(http.MethodGet, rel, h...)
}

func (a *group) DELETE(rel string, h ...gin.HandlerFunc) gin.IRoutes {
	return a.handle(http.MethodDelete, rel, h...)
}

func route(grp *gin.RouterGroup, method, rel string, handlers ...gin.HandlerFunc) {
	grp.Handle(method, rel, handlers...)
}

func every(grp *gin.RouterGroup, h gin.HandlerFunc, paths ...string) {
	for _, path := range paths {
		grp.Any(path, h)
	}
}

func notify(topic string, fn func()) {}

func Routes(r *gin.Engine) {
	v1 := r.Group("/v1")
	orders := wrap(v1.Group("/orders"), "read")
	orders.GET("/:id", auth(), Show)
	admin := orders.With("admin")
	admin.DELETE("/:id", auth(), Remove)
	route(v1, http.MethodPost, "/carts", Show)
	every(v1, Show, "/files", "/files/")
	notify("/not-a-route", func() {})
}

func auth() gin.HandlerFunc { return nil }

func Show(c *gin.Context) {}

func Remove(c *gin.Context) {}
"""


@unittest.skipUnless(READY, "tree-sitter-go is not installed")
@needs_go
class RouteHelperTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        files = {
            **go_stub_files(),
            "orders/go.mod": go_mod("example.com/orders", "github.com/gin-gonic/gin"),
            "orders/api/routes.go": WRAPPER,
        }
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.tool = ServiceContractTool(root)
        self.output = asyncio.run(self.tool.analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_routes_are_read_where_the_helper_is_called(self):
        result, routes, _, unread, _ = self.tool.last_facts
        names = {d.id: d.symbol.rpartition(".")[2] for d in result.definitions}
        found = sorted(
            (r.line, r.methods, r.path, r.base_unknown, names.get(r.handler_id))
            for r in routes
        )
        self.assertEqual(
            found,
            [
                # The wrapper's GET fixes the method; the group it holds was
                # made from v1.Group("/orders").
                (49, ("GET",), "/v1/orders/{id}", False, "Show"),
                # With copies the group of the value it is called on.
                (51, ("DELETE",), "/v1/orders/{id}", False, "Remove"),
                (52, ("POST",), "/v1/carts", False, "Show"),
                # One route per path the helper loops over ("/files/" is
                # kept as "/files").
                (53, ("*",), "/v1/files", False, "Show"),
                (53, ("*",), "/v1/files", False, "Show"),
            ],
        )
        # The router calls inside the helpers are read where they are
        # called, not reported as unreadable.
        self.assertEqual([u for u in unread if u.kind == "route"], [])

    def test_route_middleware_comes_from_the_call(self):
        found = sorted(
            (
                r.properties["line"],
                tuple(m.split("::")[2] for m in r.properties.get("middleware", ())),
            )
            for r in self.output.relationships
            if r.type == "HANDLES"
        )
        self.assertEqual(
            found,
            [(49, ("auth",)), (51, ("auth",)), (52, ()), (53, ()), (53, ())],
        )


if __name__ == "__main__":
    unittest.main()


OPTIONAL_ROUTER = """package api

import (
	"net/http"

	"github.com/go-chi/chi/v5"
)

type Options struct {
	BaseRouter chi.Router
}

func Handler(h http.HandlerFunc, options Options) http.Handler {
	r := options.BaseRouter
	if r == nil {
		r = chi.NewRouter()
	}
	r.Group(func(r chi.Router) {
		r.Get("/trainings", h)
	})
	return r
}
"""


@unittest.skipUnless(READY, "tree-sitter-go is not installed")
@needs_go
class OptionalRouterTests(unittest.TestCase):
    def test_a_router_given_or_made_keeps_one_route(self):
        # The router is the caller's (prefix unknown) or a new one (no
        # prefix): one registration, one endpoint, read with the known base.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {
                **go_stub_files(),
                "svc/go.mod": go_mod("example.com/svc", "github.com/go-chi/chi/v5"),
                "svc/api/routes.go": OPTIONAL_ROUTER,
            }
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
        _, routes, _, _, _ = tool.last_facts
        self.assertEqual(
            [(r.methods, r.path, r.base_unknown) for r in routes],
            [(("GET",), "/trainings", False)],
        )
