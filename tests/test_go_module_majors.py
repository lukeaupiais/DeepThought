"""A Go module's later major version (``/vN`` at the end of its path) is
the same library: models written for one major apply to the next."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.values.go_modules import (
    family,
    imported,
    nearest,
)
from go_stubs import go_mod, needs_go, stub_directory

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

ECHO_V5 = "github.com/labstack/echo/v5"

# Echo 5 passes the handler a *Context struct where 4 passed an interface.
STUB = """package echo

type Context struct{}

func (c *Context) Bind(i any) error { return nil }

type HandlerFunc func(*Context) error
type MiddlewareFunc func(HandlerFunc) HandlerFunc
type RouteInfo struct{}
type Echo struct{}
type Group struct{}

func New() *Echo { return &Echo{} }
func (e *Echo) Group(prefix string, m ...MiddlewareFunc) *Group { return &Group{} }
func (e *Echo) GET(path string, h HandlerFunc, m ...MiddlewareFunc) RouteInfo {
\treturn RouteInfo{}
}
func (g *Group) POST(path string, h HandlerFunc, m ...MiddlewareFunc) RouteInfo {
\treturn RouteInfo{}
}
"""

MAIN = """package main

import "github.com/labstack/echo/v5"

type Task struct{ Title string }

func List(c *echo.Context) error { return nil }

func Create(c *echo.Context) error {
\tvar t Task
\treturn c.Bind(&t)
}

func main() {
\te := echo.New()
\tapi := e.Group("/api/v1")
\te.GET("/health", List)
\tapi.POST("/tasks", Create)
}
"""


class FamilyTests(unittest.TestCase):
    def test_family(self):
        self.assertEqual(
            family("github.com/labstack/echo/v5"), ("github.com/labstack/echo", 5)
        )
        self.assertEqual(
            family("github.com/labstack/echo"), ("github.com/labstack/echo", 1)
        )
        # v0 and v1 are never in a path; "v1" here is a package name.
        self.assertEqual(family("example.com/api/v1"), ("example.com/api/v1", 1))

    def test_nearest(self):
        known = ("a.com/x", "a.com/x/v4", "b.com/y/v2", "b.com/y/v3")
        self.assertEqual(nearest(known, "a.com/x/v4"), "a.com/x/v4")
        self.assertEqual(nearest(known, "a.com/x/v5"), "a.com/x/v4")
        self.assertEqual(nearest(known, "a.com/x/v3"), "a.com/x")
        self.assertEqual(nearest(known, "b.com/y/v9"), "b.com/y/v3")
        self.assertIsNone(nearest(known, "a.com/xy/v2"))
        self.assertIsNone(nearest(known, "a.com/x/sub"))

    def test_imported(self):
        known = ("a.com/x/v4",)
        self.assertTrue(imported(b'import "a.com/x/v5"', known))
        self.assertTrue(imported(b'import "a.com/x"', known))
        self.assertFalse(imported(b'import "a.com/xy"', known))


@unittest.skipUnless(READY, "tree-sitter-go is not installed")
@needs_go
class EchoMajorTests(unittest.TestCase):
    def test_echo_v5_routes_and_payloads(self):
        files = {
            f"{stub_directory(ECHO_V5)}/go.mod": f"module {ECHO_V5}\n\ngo 1.22\n",
            f"{stub_directory(ECHO_V5)}/echo.go": STUB,
            "web/go.mod": go_mod("example.com/web", ECHO_V5),
            "web/main.go": MAIN,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            output = asyncio.run(tool.analyze("r"))
        result, routes, _, _, _ = tool.last_facts
        names = {d.id: d.symbol.rpartition(".")[2] for d in result.definitions}
        self.assertEqual(
            sorted(
                (r.line, r.framework, r.methods, r.path, names.get(r.handler_id))
                for r in routes
            ),
            [
                (17, "echo", ("GET",), "/health", "List"),
                (18, "echo", ("POST",), "/api/v1/tasks", "Create"),
            ],
        )
        self.assertEqual(
            [
                (
                    r.target_match["qualified_name"].split("::")[2],
                    r.properties["direction"],
                )
                for r in output.relationships
                if r.type == "CARRIES"
            ],
            [("Task", "request")],
        )


if __name__ == "__main__":
    unittest.main()
