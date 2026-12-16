"""Go routers a module writes itself: a type serving HTTP whose method
callers pass an HTTP method and a path, and a registry keeping routes as
records it hands to such a router later, grouped by func literals that add
a prefix, called through interfaces. Known by what the code does with the
values, not by any name."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from go_stubs import go_mod, needs_go

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

WEB = """package web

import "net/http"

type Handler any

type Router struct {
	routes map[string]map[string][]Handler
	prefix string
	use    []Handler
}

func New() *Router {
	return &Router{routes: map[string]map[string][]Handler{}}
}

func (r *Router) Handle(method string, pattern string, handlers []Handler) {
	if r.routes[method] == nil {
		r.routes[method] = map[string][]Handler{}
	}
	r.routes[method][r.prefix+pattern] = append(r.use, handlers...)
}

func (r *Router) Get(pattern string, h ...Handler) { r.Handle("GET", pattern, h) }

// A group setting the router's prefix while its callback registers routes.
func (r *Router) Group(pattern string, fn func(), h ...Handler) {
	previous, used := r.prefix, r.use
	r.prefix += pattern
	r.use = append(r.use, h...)
	fn()
	r.prefix, r.use = previous, used
}

func (r *Router) ServeHTTP(w http.ResponseWriter, req *http.Request) {}

// A guard another package holds in a variable a factory made.
var Signed = Guard(true)

func Guard(on bool) Handler { return nil }
"""

ROUTING = """package routing

import (
	"net/http"
	"path"

	"example.com/shop/web"
)

type Router interface {
	Handle(method, pattern string, handlers []web.Handler)
}

type Registry interface {
	Get(string, ...web.Handler)
	Post(string, ...web.Handler)
	Group(string, func(Registry), ...web.Handler)
	Register(Router)
}

type entry struct {
	method   string
	pattern  string
	handlers []web.Handler
}

type registry struct {
	prefix  string
	extra   []web.Handler
	entries []entry
	groups  []*registry
}

func NewRegistry() Registry { return &registry{prefix: ""} }

func (rr *registry) Group(pattern string, fn func(Registry), handlers ...web.Handler) {
	group := &registry{prefix: rr.prefix + pattern, extra: append(rr.extra, handlers...)}
	fn(group)
	rr.groups = append(rr.groups, group)
}

func (rr *registry) add(pattern, method string, handlers ...web.Handler) {
	h := make([]web.Handler, 0)
	h = append(h, rr.extra...)
	h = append(h, handlers...)
	full := path.Join(rr.prefix, pattern)
	rr.entries = append(rr.entries, entry{method: method, pattern: full, handlers: h})
}

func (rr *registry) Get(pattern string, handlers ...web.Handler) {
	rr.add(pattern, http.MethodGet, handlers...)
}

func (rr *registry) Post(pattern string, handlers ...web.Handler) {
	rr.add(pattern, http.MethodPost, handlers...)
}

func (rr *registry) Register(router Router) {
	for _, e := range rr.entries {
		router.Handle(e.method, e.pattern, e.handlers)
	}
	for _, g := range rr.groups {
		g.Register(router)
	}
}
"""

API = """package api

import (
	"net/http"

	"example.com/shop/routing"
	"example.com/shop/web"
)

type Server struct {
	reg routing.Registry
}

func (s *Server) Routes() {
	r := s.reg
	r.Get("/login", Login)
	r.Group("/api", func(api routing.Registry) {
		api.Get("/orders/:id", Show)
		api.Group("/admin", func(admin routing.Registry) {
			admin.Post("/orders", Auth, Create)
		}, Auth)
	})
}

func Main() {
	mux := web.New()
	s := &Server{reg: routing.NewRegistry()}
	s.Routes()
	s.reg.Register(mux)
	mux.Get("/health", Health)
	mux.Handle("SET", "not a route", nil)
	signed := web.Signed
	authorize := Allow(2)
	mux.Get("/me", signed, authorize("read"), Login)
	mux.Get("/made", Wrap(Made()))
	mux.Get("/guarded", Wrap(Guarded(Show, "denied")))
	mux.Get("/kb", Require(FromParam("id"), 2), Show)
	mux.Group("/v2", func() {
		mux.Get("/items", Create)
		mux.Group("/deep", func() {
			mux.Get("/x", Show)
		}, Auth)
	}, signed)
	_ = http.ListenAndServe(":80", mux)
}

func Auth(w http.ResponseWriter, r *http.Request)   {}
func Login(w http.ResponseWriter, r *http.Request)  {}
func Show(w http.ResponseWriter, r *http.Request)   {}
func Create(w http.ResponseWriter, r *http.Request) {}
func Health(w http.ResponseWriter, r *http.Request) {}

// A guard made by calling a function a factory returned.
func Allow(level int) func(string) web.Handler {
	return func(string) web.Handler { return Health }
}

type Plain func(w http.ResponseWriter, r *http.Request)

// A wrapper around a handler a factory makes, or around one another
// wrapper is given.
func Wrap(h Plain) web.Handler { return h }

func Made() Plain { return Health }

func Guarded(h Plain, message string) Plain { return h }

// A middleware factory taking a func-typed setting: the setting is not
// what the middleware runs around.
type Resolver func(r *http.Request) string

func FromParam(name string) Resolver { return nil }

func Require(resolve Resolver, level int) Plain { return Health }
"""


@unittest.skipUnless(READY, "tree-sitter-go is not installed")
@needs_go
class OwnRouterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        files = {
            "shop/go.mod": go_mod("example.com/shop"),
            "shop/web/router.go": WEB,
            "shop/routing/registry.go": ROUTING,
            "shop/api/routes.go": API,
        }
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.tool = ServiceContractTool(root)
        self.output = asyncio.run(self.tool.analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_routes_are_read_where_they_are_written(self):
        result, routes, _, unread, _ = self.tool.last_facts
        names = {d.id: d.symbol.rpartition(".")[2] for d in result.definitions}
        found = sorted(
            (r.file, r.line, r.methods, r.path, r.base_unknown, names.get(r.handler_id))
            for r in routes
        )
        api = "shop/api/routes.go"
        self.assertEqual(
            found,
            [
                # The registry the server is given is not followed: an
                # unknown base before each path.
                (api, 16, ("GET",), "/login", True, "Login"),
                # A group's func literal gets the group's prefix.
                (api, 18, ("GET",), "/api/orders/{id}", True, "Show"),
                (api, 20, ("POST",), "/api/admin/orders", True, "Create"),
                # The router type's own method, its prefix not known.
                (api, 30, ("GET",), "/health", True, "Health"),
                (api, 34, ("GET",), "/me", True, "Login"),
                # The factory a wrapper is given the handler of; the one
                # function a wrapper inside the wrapper is given.
                (api, 35, ("GET",), "/made", True, "Made"),
                (api, 36, ("GET",), "/guarded", True, "Show"),
                (api, 37, ("GET",), "/kb", True, "Show"),
                # Groups setting the router's prefix while their callbacks
                # register routes on it.
                (api, 39, ("GET",), "/v2/items", True, "Create"),
                (api, 41, ("GET",), "/v2/deep/x", True, "Show"),
            ],
        )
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
            [
                (16, ()),
                (18, ()),
                (20, ("Auth",)),
                (30, ()),
                # Guards held in variables written once: the factory
                # that made each.
                (34, ("Allow", "Guard")),
                (35, ()),
                (36, ()),
                (37, ()),
                # Middleware the groups around the route set on the router.
                (39, ("Guard",)),
                (41, ("Auth", "Guard")),
            ],
        )


if __name__ == "__main__":
    unittest.main()
