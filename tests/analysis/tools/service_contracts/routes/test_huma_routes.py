"""Huma operations, as the Go type checker gives them: the Operation literal
a registration passes (directly or through a module wrapper), the verb
helpers, and the prefix of the router group an adapter mounts the API on."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from go_stubs import STUBS, go_mod, go_stub_files, needs_go

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

HUMA = "github.com/danielgtaylor/huma/v2"
STUBS[HUMA] = {
    "huma.go": """package huma

import "context"

type Config struct{ Title string }
type Operation struct {
\tOperationID string
\tMethod      string
\tPath        string
\tTags        []string
}
type API interface{ OpenAPI() any }

func DefaultConfig(title, version string) Config { return Config{Title: title} }
func Register[I, O any](api API, op Operation, handler func(context.Context, *I) (*O, error)) {}
func Get[I, O any](api API, path string, handler func(context.Context, *I) (*O, error)) {}
func Post[I, O any](api API, path string, handler func(context.Context, *I) (*O, error)) {}
""",
    "adapters/humaecho/humaecho.go": """package humaecho

import (
\t"github.com/danielgtaylor/huma/v2"
\t"github.com/labstack/echo/v4"
)

func NewWithGroup(r *echo.Echo, g *echo.Group, config huma.Config) huma.API { return nil }
""",
}

MAIN = """package main

import (
\t"context"
\t"net/http"

\t"github.com/danielgtaylor/huma/v2"
\t"github.com/danielgtaylor/huma/v2/adapters/humaecho"
\t"github.com/labstack/echo/v4"
)

type In struct{}
type Out struct{}

func listTags(ctx context.Context, in *In) (*Out, error)   { return nil, nil }
func createUser(ctx context.Context, in *In) (*Out, error) { return nil, nil }

// A module wrapper: its own call passes the operation on as a parameter.
func Register[I, O any](api huma.API, op huma.Operation, handler func(context.Context, *I) (*O, error)) {
\thuma.Register(api, op, handler)
}

func routes(api huma.API) {
\thuma.Get(api, "/tags", listTags)
\thuma.Register(api, huma.Operation{OperationID: "create-user", Method: http.MethodPost, Path: "/users"}, createUser)
\tRegister(api, huma.Operation{
\t\tOperationID: "delete-user",
\t\tMethod:      http.MethodDelete,
\t\tPath:        "/users/{id}",
\t}, func(ctx context.Context, in *In) (*Out, error) { return nil, nil })
}

func main() {
\te := echo.New()
\tg := e.Group("/api")
\tapi := humaecho.NewWithGroup(e, g, huma.DefaultConfig("x", "1"))
\troutes(api)
}
"""

FILES = {
    **go_stub_files(),
    "app/go.mod": go_mod("example.com/app", HUMA, "github.com/labstack/echo/v4"),
    "app/main.go": MAIN,
}


@unittest.skipUnless(READY, "tree-sitter-go is not installed")
@needs_go
class HumaRouteTests(unittest.TestCase):
    def test_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
            routes = tool.last_facts[1]
        self.assertEqual(
            sorted(
                (
                    r.file,
                    r.line,
                    r.methods,
                    r.path,
                    r.framework,
                    r.handler_id is not None,
                )
                for r in routes
            ),
            [
                ("app/main.go", 24, ("GET",), "/api/tags", "huma", True),
                ("app/main.go", 25, ("POST",), "/api/users", "huma", True),
                # A func literal handler is no declaration of its own.
                ("app/main.go", 26, ("DELETE",), "/api/users/{id}", "huma", False),
            ],
        )


if __name__ == "__main__":
    unittest.main()
