"""Django Ninja routes: decorators of a NinjaAPI and its Routers, the
prefixes add_router mounts a Router at (given, or named by its dotted
path), and path converters. The Django URL the API is included under is
not read, so every route's base is unknown."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

FILES = {
    "shop/api.py": """
from ninja import NinjaAPI
from shop.orders import router as orders

api = NinjaAPI()
api.add_router("/orders/", orders)
api.add_router("/items/", "shop.items.router")

@api.get("/health")
def health(request):
    return {}
""",
    "shop/orders.py": """
from ninja import Router

router = Router()

@router.get("/{int:order_id}")
def show(request, order_id: int):
    pass

@router.post("/")
def create(request):
    pass
""",
    "shop/items.py": """
from ninja import Router

router = Router()

@router.delete("/{item_id}/files/{path:name}")
def remove(request, item_id, name):
    pass
""",
    "plugins/extra.py": """
from ninja import Router

router = Router()

def register(api):
    api.add_router("/extra/", router)

@router.put("/settings")
def settings(request):
    pass
""",
    "other/thing.py": """
class Registry:
    def add_router(self, prefix, router):
        pass

registry = Registry()
registry.add_router("/nothing/", "other.thing.registry")
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class DjangoNinjaTests(unittest.TestCase):
    def test_routes_and_router_prefixes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
        _, routes, _, _, _ = tool.last_facts
        found = sorted(
            (r.file, r.methods, r.path, r.base_unknown, r.handler_id is not None)
            for r in routes
        )
        self.assertEqual(
            found,
            [
                # Mounted on an API the reader does not know (a parameter).
                ("plugins/extra.py", ("PUT",), "/extra/settings", True, True),
                ("shop/api.py", ("GET",), "/health", True, True),
                (
                    "shop/items.py",
                    ("DELETE",),
                    "/items/{item_id}/files/{*rest}",
                    True,
                    True,
                ),
                ("shop/orders.py", ("GET",), "/orders/{order_id}", True, True),
                ("shop/orders.py", ("POST",), "/orders", True, True),
            ],
        )


if __name__ == "__main__":
    unittest.main()
