"""Go router paths the program reads at startup: a configuration key of a
type the repository decodes its configuration file into, or an
environment variable, as a whole path argument or one operand of a
concatenation. They take the values the configuration documents nearest
the file and the deployments running it give; a value nothing gives stays
an unknown base."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis_tools import ServiceContractTool

from go_stubs import go_mod, go_stub_files, needs_go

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


if __name__ == "__main__":
    unittest.main()
