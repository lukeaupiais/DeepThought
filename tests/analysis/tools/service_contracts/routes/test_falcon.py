"""Falcon routes: add_route calls the scip-python index resolves to Falcon's
App, routing a URI template to a repository resource's responders
(service_contracts.falcon_routes)."""

import types
import unittest

from analysis.tools.service_contracts.routes.test_tornado import READY, _Index

RESOURCES = b"""class Base:
    def on_options(self, req, resp):
        pass

class Things(Base):
    def on_get(self, req, resp):
        pass

    def on_post_bulk(self, req, resp):
        pass

class Thing:
    def on_get(self, req, resp, thing_id):
        pass

    def on_delete(self, req, resp, thing_id):
        pass
"""

APP = b"""import falcon
from resources import Things, Thing

app = falcon.App()
app.add_route("/things", Things())
app.add_route("/things/bulk", Things(), suffix="bulk")
thing = Thing()
app.add_route("/things/{thing_id:int}", thing)
for path in paths:
    app.add_route(path, Thing())
other.add_route("/not-falcon", Thing())
"""

ADD_ROUTE = "scip-python python workspace 0 `falcon.app`/App#add_route()."


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class FalconRouteTests(unittest.TestCase):
    def test_add_route_names_the_resource_responders(self):
        from deepthought.analysis.adapters.frameworks.falcon.service_contracts import (
            falcon_routes,
        )
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {"resources.py": RESOURCES, "app.py": APP}
        parser = make_parser("python", ".py")
        python_sources = [
            (types.SimpleNamespace(file=f), c, parser.parse(c))
            for f, c in sources.items()
        ]
        index = _Index(sources)
        definitions, classes, current = [], {}, None
        for number, line in enumerate(RESOURCES.decode().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("class "):
                current = stripped[6:].split("(")[0].split(":")[0]
                classes[current] = (number, line.index(current))
                definitions.append(
                    types.SimpleNamespace(
                        id=current,
                        file="resources.py",
                        line=number,
                        kind="Class",
                        symbol=f"resources.{current}",
                    )
                )
            elif stripped.startswith("def "):
                method = stripped[4:].split("(")[0]
                definitions.append(
                    types.SimpleNamespace(
                        id=f"{current}.{method}",
                        file="resources.py",
                        line=number,
                        kind="Method",
                        symbol=f"resources.{current}.{method}",
                    )
                )
        index.site("resources.py", "(Base)", ("resources.py", *classes["Base"]), 0, 1)
        for nth in range(4):
            index.refer("app.py", "app.add_route", ADD_ROUTE, nth, 4)
        index.site("app.py", "Things()", ("resources.py", *classes["Things"]), 0)
        index.site("app.py", "Things()", ("resources.py", *classes["Things"]), 1)
        index.site("app.py", "Thing()", ("resources.py", *classes["Thing"]), 0)
        index.site("app.py", "Thing()", ("resources.py", *classes["Thing"]), 1)
        index.site("app.py", "Thing()", ("resources.py", *classes["Thing"]), 2)

        routes, unread = falcon_routes(python_sources, index, definitions, "r")
        self.assertEqual(
            sorted((r.methods[0], r.path, r.handler_id, r.line) for r in routes),
            [
                ("DELETE", "/things/{var}", "Thing.on_delete", 8),
                ("GET", "/things", "Things.on_get", 5),
                ("GET", "/things/{var}", "Thing.on_get", 8),
                ("OPTIONS", "/things", "Base.on_options", 5),
                ("POST", "/things/bulk", "Things.on_post_bulk", 6),
            ],
        )
        self.assertTrue(all(r.framework == "falcon" for r in routes))
        self.assertEqual(
            [(u.line, u.reason) for u in unread], [(10, "path_not_literal")]
        )


if __name__ == "__main__":
    unittest.main()
