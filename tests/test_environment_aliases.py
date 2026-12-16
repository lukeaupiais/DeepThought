"""Environment reads through a name bound to os.environ, in its own module
and in a module importing it (environment_reads.python_environment_aliases)."""

import importlib.util
import unittest

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

CONFIG = b"""import os
from os import getenv as lookup

settings = os.environ
read = lookup
twice = os.environ
twice = {}

HOST = settings.get("HOST", "localhost")
"""

API = b"""from app.config import settings, read, twice
from . import config

PREFIX = settings.get("API_PREFIX", "/api")
PORT = settings["PORT"]
NAME = read("NAME")
OTHER = twice.get("NOT_READ")
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class EnvironmentAliasTests(unittest.TestCase):
    def test_reads_through_an_alias_here_and_where_it_is_imported(self):
        from deepthought.analysis.tools.service_contracts.environment import (
            environment_reads as er,
        )
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        parser = make_parser("python", ".py")
        files = {"app/config.py": CONFIG, "app/api.py": API}
        trees = {f: parser.parse(c) for f, c in files.items()}
        aliases = er.python_environment_aliases(
            (f, trees[f], c) for f, c in files.items()
        )
        self.assertEqual(
            aliases,
            {"app/config.py": {"settings": "os.environ", "read": "os.getenv"}},
        )
        found = {
            f: sorted(r.name for r in er.python_reads(f, trees[f], c, [], aliases))
            for f, c in files.items()
        }
        self.assertEqual(
            found,
            {"app/config.py": ["HOST"], "app/api.py": ["API_PREFIX", "NAME", "PORT"]},
        )


if __name__ == "__main__":
    unittest.main()
