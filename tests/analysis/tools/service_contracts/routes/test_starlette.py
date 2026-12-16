"""Starlette routes: Route tables, HTTPEndpoint classes and the Mounts,
Routers and apps holding them across modules."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

FILES = {
    "app/endpoints.py": """
from starlette.endpoints import HTTPEndpoint

class Item(HTTPEndpoint):
    async def get(self, request):
        pass

    async def put(self, request):
        pass

async def health(request):
    pass
""",
    "app/api.py": """
from starlette.routing import Route, Mount
from app.endpoints import Item

async def list_users(request):
    pass

async def create_user(request):
    pass

routes = [
    Route("/users", list_users),
    Route("/users", create_user, methods=["POST"]),
    Mount("/items", routes=[Route("/{item_id:int}", Item)]),
]

def admin_routes():
    found = []
    found.append(Route("/stats", list_users, methods=["GET", "post"]))
    return found
""",
    "app/main.py": """
from starlette.applications import Starlette
from starlette.routing import Mount, Route, Router
from app import api
from app.endpoints import health

admin = Router(routes=api.admin_routes())


def build():
    async def ready(request):
        pass

    return Router(routes=[Route("/ready", ready)])


probes = build()

app = Starlette(
    routes=[
        Route("/health", endpoint=health),
        Mount("/api/v1", routes=api.routes),
        Mount("/admin", app=admin),
        Mount("/probes", app=probes),
    ]
)
""",
    # Not Starlette: a Route class from elsewhere.
    "app/other.py": """
from mylib import Route

Route("/not-a-route", print)
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class StarletteRouteTests(unittest.TestCase):
    def test_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            output = asyncio.run(tool.analyze("r"))
        result, routes, _, _, _ = tool.last_facts
        names = {d.id: d.symbol.rpartition(".")[2] for d in result.definitions}
        found = sorted(
            (r.file, r.methods, r.path, names.get(r.handler_id))
            for r in routes
            if r.framework == "starlette"
        )
        self.assertEqual(
            found,
            [
                ("app/api.py", ("GET",), "/api/v1/items/{item_id}", "get"),
                ("app/api.py", ("GET",), "/api/v1/users", "list_users"),
                ("app/api.py", ("GET", "POST"), "/admin/stats", "list_users"),
                ("app/api.py", ("POST",), "/api/v1/users", "create_user"),
                ("app/api.py", ("PUT",), "/api/v1/items/{item_id}", "put"),
                ("app/main.py", ("GET",), "/health", "health"),
                ("app/main.py", ("GET",), "/probes/ready", "ready"),
            ],
        )
        self.assertEqual({r.framework for r in routes}, {"starlette"})
        rules = {
            r.properties["rule_id"] for r in output.relationships if r.type == "HANDLES"
        }
        self.assertEqual(rules, {"service-contracts.starlette-route"})


if __name__ == "__main__":
    unittest.main()
