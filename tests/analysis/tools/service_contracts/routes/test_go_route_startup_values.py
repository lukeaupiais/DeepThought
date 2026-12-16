"""Go router paths the program reads at startup: a configuration key of a
type the repository decodes its configuration file into, or an
environment variable, as a whole path argument or one operand of a
concatenation or of path.Join, also of a type a dependency's own loader
decodes the configuration into. They take the values the configuration documents nearest
the file and the deployments running it give; a value nothing gives stays
an unknown base."""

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

APP = """package main

import (
\t"os"

\t"github.com/caarlos0/env/v11"
\t"github.com/gin-gonic/gin"
\t"github.com/spf13/viper"
)

type System struct {
\tPrefix string `mapstructure:"prefix"`
\tName   string `mapstructure:"name"`
\tEmpty  string `mapstructure:"empty"`
}

type Config struct {
\tSystem System `mapstructure:"system"`
}

var Global Config

type Server struct {
\tBase string `env:"BASE_PATH" envDefault:"/base"`
}

func load() {
\t_ = viper.ReadInConfig()
\t_ = viper.Unmarshal(&Global)
}

func handle(c *gin.Context) {}

func main() {
\tload()
\tsrv, _ := env.ParseAs[Server]()
\tr := gin.New()
\tv1 := r.Group(Global.System.Prefix)
\tv1.GET("/items", handle)
\tadmin := r.Group("/" + Global.System.Name + "/x")
\tadmin.GET("/users", handle)
\tr.GET(Global.System.Prefix+"/health", handle)
\tr.Group(Global.System.Empty).GET("/root", handle)
\tr.Group(srv.Base).GET("/ping", handle)
\tr.Group(os.Getenv("ROOT_PATH")).GET("/thing", handle)
}
"""

# Configuration a dependency's loader decodes (confkit's Parse hands the
# value to viper), and prefixes built by path.Join.
FRAMEWORK = """package main

import (
\t"os"
\t"path"

\t"github.com/acme/confkit"
\t"github.com/gin-gonic/gin"
)

type UI struct {
\tBase string `mapstructure:"base"`
}

type All struct {
\tUI *UI `mapstructure:"ui"`
}

func handle(c *gin.Context) {}

func load() *All {
\tc := &All{}
\tconfig, _ := confkit.Open("configs/config.yaml")
\t_ = config.Parse(&c)
\treturn c
}

func routes(r *gin.Engine, ui *UI, name string) {
\tr.Group(ui.Base + "/api").GET("/items", handle)
\tr.GET(path.Join(ui.Base, "static", "app.js"), handle)
\tr.GET(path.Join("/docs", name), handle)
}

func main() {
\tc := load()
\troutes(gin.New(), c.UI, os.Args[0])
}
"""

FILES = {
    **go_stub_files(),
    "app/go.mod": go_mod(
        "app",
        "github.com/caarlos0/env/v11",
        "github.com/gin-gonic/gin",
        "github.com/spf13/viper",
    ),
    "app/main.go": APP,
    "app/config.yaml": 'system:\n  prefix: /v1\n  name: admin\n  empty: ""\n',
    "framework/go.mod": go_mod(
        "framework",
        "github.com/acme/confkit",
        "github.com/gin-gonic/gin",
        "github.com/spf13/viper",
    ),
    "framework/main.go": FRAMEWORK,
    "framework/configs/config.yaml": "ui:\n  base: /shop\n",
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoRouteStartupValueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        cls.tool = ServiceContractTool(root)
        asyncio.run(cls.tool.analyze("r"))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_paths_take_startup_values(self):
        _, routes, _, _, _ = self.tool.last_facts
        found = sorted(
            (r.line, r.methods, r.path, r.base_unknown)
            for r in routes
            if r.file == "app/main.go"
        )
        self.assertEqual(
            found,
            [
                # The configuration file's prefix.
                (39, ("GET",), "/v1/items", False),
                # One operand of a concatenation.
                (41, ("GET",), "/admin/x/users", False),
                (42, ("GET",), "/v1/health", False),
                # A key the file sets empty: the root.
                (43, ("GET",), "/root", False),
                # No deployment sets the variable: the code's default.
                (44, ("GET",), "/base/ping", False),
                # Nothing gives the variable a value: an unknown base.
                (45, ("GET",), "/thing", True),
            ],
        )

    def test_dependency_loader_and_joined_paths(self):
        _, routes, _, unread, _ = self.tool.last_facts
        found = sorted(
            (r.line, r.path, r.base_unknown)
            for r in routes
            if r.file == "framework/main.go"
        )
        self.assertEqual(
            found,
            [
                # The type confkit's Parse decodes: the document's value.
                (29, "/shop/api/items", False),
                # path.Join with the configuration value.
                (30, "/shop/static/app.js", False),
            ],
        )
        # An element not known after a known one: the path is not literal.
        self.assertEqual(
            [(u.line, u.reason) for u in unread if u.file == "framework/main.go"],
            [(31, "path_not_literal")],
        )


if __name__ == "__main__":
    unittest.main()
