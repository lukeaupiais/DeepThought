"""aiohttp server routes: RouteTableDef decorators, app.router.add_*,
route definitions given to app.add_routes, and add_subapp prefixes."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis_tools import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

FILES = {
    "svc/views.py": """
from aiohttp import web

routes = web.RouteTableDef()

@routes.get("/items/{item_id:\\\\d+}")
async def item(request):
    pass

@routes.route("PATCH", "/items/{item_id}")
async def patch(request):
    pass

@routes.view("/carts")
class Carts(web.View):
    pass
""",
    "svc/admin.py": """
from aiohttp import web

async def stats(request):
    pass

def make_admin():
    admin = web.Application()
    admin.router.add_get("/stats", stats)
    admin.router.add_route("*", "/any", stats)
    return admin
""",
    "svc/app.py": """
from aiohttp import web
from aiohttp.web import post
from views import routes

async def health(request):
    pass

async def login(request):
    pass

app = web.Application()
app.add_routes(routes)
app.add_routes([web.get("/health", health), post("/login", login)])
admin = web.Application()
admin.router.add_delete("/cache", health)
app.add_subapp("/admin/", admin)
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class AiohttpRouteTests(unittest.TestCase):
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
            (r.file, r.methods, r.path, names.get(r.handler_id)) for r in routes
        )
        self.assertEqual(
            found,
            [
                # A sub-application a function builds and returns is not
                # followed to a mount: its routes have no prefix.
                ("svc/admin.py", ("*",), "/any", "stats"),
                ("svc/admin.py", ("GET",), "/stats", "stats"),
                ("svc/app.py", ("DELETE",), "/admin/cache", "health"),
                ("svc/app.py", ("GET",), "/health", "health"),
                ("svc/app.py", ("POST",), "/login", "login"),
                ("svc/views.py", ("*",), "/carts", "Carts"),
                ("svc/views.py", ("GET",), "/items/{item_id}", "item"),
                ("svc/views.py", ("PATCH",), "/items/{item_id}", "patch"),
            ],
        )
        rules = {
            r.properties["rule_id"] for r in output.relationships if r.type == "HANDLES"
        }
        self.assertEqual(rules, {"service-contracts.aiohttp-route"})


if __name__ == "__main__":
    unittest.main()
