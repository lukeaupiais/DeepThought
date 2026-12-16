"""Tornado routes: rule tuples and url() calls whose handler is a repository
class reaching Tornado's RequestHandler, as the scip-python index resolves
them (service_contracts.tornado_routes)."""

import importlib.util
import types
import unittest

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

HANDLERS = b"""import tornado.web
import tornado.websocket

class Base(tornado.web.RequestHandler):
    def get(self):
        pass

class Items(Base):
    def post(self):
        pass

class Item(tornado.web.RequestHandler):
    def get(self, item_id):
        pass

    def delete(self, item_id):
        pass

class Feed(tornado.websocket.WebSocketHandler):
    def open(self):
        pass

class Files(tornado.web.StaticFileHandler):
    pass

class Silent(tornado.web.RequestHandler):
    pass

class NotAHandler:
    def get(self):
        pass
"""

URLS = b"""from tornado.web import url
from handlers import Items, Item, Feed, Files, Silent, NotAHandler

PREFIX = "/api"

rules = [
    (PREFIX + r"/items", Items),
    url(r"/items/([0-9]+)/?", Item, name="item"),
    (r"/feed", Feed),
    (r"/files/(.*)", Files, {"path": "static"}),
    (r"/silent", Silent),
    (r"/plain", NotAHandler),
    ("a", "b"),
    (r"/a|/b", Item),
]
"""

TORNADO = "scip-python python tornado 6.4 `tornado.{}`/{}#"
OWN = "scip-python python workspace 0 handlers/{}#"


class _Index:
    """References and definition sites placed at tokens of the sources."""

    def __init__(self, sources):
        self.sources = sources
        self.at, self.sites = {}, {}

    def _position(self, file, token, nth):
        content = self.sources[file]
        start = -1
        for _ in range(nth + 1):
            start = content.index(token.encode(), start + 1)
        line = content.count(b"\n", 0, start) + 1
        return line, start - (content.rfind(b"\n", 0, start) + 1)

    def refer(self, file, token, symbol, nth=0, offset=0):
        line, column = self._position(file, token, nth)
        self.at.setdefault((file, line, column + offset), []).append(symbol)

    def site(self, file, token, defined, nth=0, offset=0):
        line, column = self._position(file, token, nth)
        self.sites.setdefault((file, line, column + offset), []).append(defined)

    def covers(self, file):
        return file in self.sources

    def symbols(self, file, line, column):
        return tuple(self.at.get((file, line, column), ()))

    def definition_sites(self, file, line, column):
        return tuple(self.sites.get((file, line, column), ()))


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class TornadoRouteTests(unittest.TestCase):
    def test_rules_name_their_handler_methods(self):
        from deepthought.analysis.adapters.frameworks.tornado.service_contracts import (
            tornado_routes,
        )
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {"handlers.py": HANDLERS, "urls.py": URLS}
        parser = make_parser("python", ".py")
        python_sources = [
            (types.SimpleNamespace(file=f), c, parser.parse(c))
            for f, c in sources.items()
        ]
        index = _Index(sources)
        definitions, classes = [], {}
        for number, line in enumerate(HANDLERS.decode().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("class "):
                name = stripped[6:].split("(")[0].split(":")[0]
                current = name
                classes[name] = (number, line.index(name))
                definitions.append(
                    types.SimpleNamespace(
                        id=name,
                        file="handlers.py",
                        line=number,
                        kind="Class",
                        symbol=f"handlers.{name}",
                    )
                )
            elif stripped.startswith("def "):
                method = stripped[4:].split("(")[0]
                definitions.append(
                    types.SimpleNamespace(
                        id=f"{current}.{method}",
                        file="handlers.py",
                        line=number,
                        kind="Method",
                        symbol=f"handlers.{current}.{method}",
                    )
                )
        index.refer(
            "handlers.py",
            "(tornado.web.RequestHandler)",
            TORNADO.format("web", "RequestHandler"),
            0,
            13,
        )
        index.refer(
            "handlers.py",
            "(tornado.web.RequestHandler)",
            TORNADO.format("web", "RequestHandler"),
            1,
            13,
        )
        index.refer(
            "handlers.py",
            "(tornado.web.RequestHandler)",
            TORNADO.format("web", "RequestHandler"),
            2,
            13,
        )
        index.refer(
            "handlers.py",
            "WebSocketHandler)",
            TORNADO.format("websocket", "WebSocketHandler"),
        )
        index.refer(
            "handlers.py",
            "StaticFileHandler)",
            TORNADO.format("web", "StaticFileHandler"),
        )
        index.site("handlers.py", "(Base)", ("handlers.py", *classes["Base"]), 0, 1)
        for name in ("Items", "Item", "Feed", "Files", "Silent", "NotAHandler"):
            index.site(
                "urls.py", f" {name})", ("handlers.py", *classes[name]), 0, 1
            ) if f" {name})".encode() in URLS else None
        index.site("urls.py", "Files,", ("handlers.py", *classes["Files"]), 1)
        index.site("urls.py", " Item,", ("handlers.py", *classes["Item"]), 1, 1)
        index.site("urls.py", " Item)", ("handlers.py", *classes["Item"]), 0, 1)
        index.refer(
            "urls.py", "url(", "scip-python python tornado 6.4 `tornado.web`/url."
        )

        routes, unread = tornado_routes(python_sources, index, definitions, "r")
        self.assertEqual(
            sorted((r.methods[0], r.path, r.handler_id, r.line) for r in routes),
            [
                ("DELETE", "/items/{var}", "Item.delete", 8),
                ("GET", "/api/items", "Base.get", 7),
                ("GET", "/feed", "Feed", 9),
                ("GET", "/files/{var}", "Files", 10),
                ("GET", "/items/{var}", "Item.get", 8),
                ("HEAD", "/files/{var}", "Files", 10),
                ("POST", "/api/items", "Items.post", 7),
            ],
        )
        self.assertTrue(all(r.framework == "tornado" for r in routes))
        # An alternation is no one path.
        self.assertEqual(
            [(u.line, u.reason) for u in unread], [(14, "path_not_literal")]
        )


if __name__ == "__main__":
    unittest.main()
