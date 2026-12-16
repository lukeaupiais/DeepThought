"""Python route prefixes composed across files from router mounts."""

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
    # FastAPI: app -> api_router (relative module import) -> items router.
    "shop/app/main.py": """
from fastapi import FastAPI
from app.api.router import api_router

app = FastAPI()
app.include_router(api_router, prefix="/shop")
""",
    "shop/app/__init__.py": "",
    "shop/app/api/__init__.py": "",
    "shop/app/api/router.py": """
from fastapi import APIRouter
from .routes import items
from .routes.admin import router as admin_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(items.router)
api_router.include_router(admin_router, prefix="/admin")
api_router.include_router(admin_router, prefix="/staff")
""",
    "shop/app/api/routes/__init__.py": "",
    "shop/app/api/routes/items.py": """
from fastapi import APIRouter

router = APIRouter(prefix="/items")

@router.get("/{item_id}")
def item(item_id):
    pass
""",
    "shop/app/api/routes/admin.py": """
from fastapi import APIRouter

router = APIRouter()

@router.delete("/cache")
def clear():
    pass
""",
    # Re-exported through a package __init__; never mounted router keeps
    # its own prefix.
    "shop/app/api/extra/__init__.py": "from .stats import router\n",
    "shop/app/api/extra/stats.py": """
from fastapi import APIRouter

router = APIRouter(prefix="/stats")
orphan = APIRouter(prefix="/orphan")

@router.get("")
def stats():
    pass

@orphan.get("/x")
def x():
    pass
""",
    "shop/app/extra_mount.py": """
from app.main import app
from app.api import extra

app.include_router(extra.router, prefix="/more")
""",
    # Flask: url_prefix at registration replaces the blueprint's own; nested
    # blueprints join the parent's prefix.
    "web/views.py": """
from flask import Blueprint

orders = Blueprint("orders", __name__, url_prefix="/ignored")
lines = Blueprint("lines", __name__, url_prefix="/lines")

@orders.route("/<int:order_id>")
def order(order_id):
    pass

@lines.get("/<int:line_id>")
def line(line_id):
    pass

orders.register_blueprint(lines)
""",
    "web/app.py": """
from flask import Flask
from views import orders

def create_app():
    app = Flask(__name__)
    app.register_blueprint(orders, url_prefix="/orders")
    return app
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class PythonMountTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.tool = ServiceContractTool(root)
        asyncio.run(self.tool.analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_routes(self):
        _, routes, _, _, _ = self.tool.last_facts
        found = sorted(
            (r.file.rpartition("/")[2], " ".join(r.methods), r.path) for r in routes
        )
        self.assertEqual(
            found,
            [
                # Mounted twice: one route per mount.
                ("admin.py", "DELETE", "/shop/api/v1/admin/cache"),
                ("admin.py", "DELETE", "/shop/api/v1/staff/cache"),
                ("items.py", "GET", "/shop/api/v1/items/{item_id}"),
                ("stats.py", "GET", "/more/stats"),
                ("stats.py", "GET", "/orphan/x"),
                ("views.py", "GET", "/orders/lines/{var}"),
                ("views.py", "GET", "/orders/{var}"),
            ],
        )


if __name__ == "__main__":
    unittest.main()


SETTINGS_PREFIX = {
    # The full-stack-fastapi-template layout: the API prefix is a setting.
    "backend/app/main.py": """
from fastapi import FastAPI
from app.api.main import api_router
from app.core.config import settings

app = FastAPI()
app.include_router(api_router, prefix=settings.API_V1_STR)
""",
    "backend/app/__init__.py": "",
    "backend/app/api/__init__.py": "",
    "backend/app/api/main.py": """
from fastapi import APIRouter

api_router = APIRouter()

@api_router.get("/items/{id}")
def item(id: int):
    pass
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class UnknownPrefixTests(unittest.TestCase):
    def test_a_prefix_the_code_does_not_fix_keeps_the_route(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in SETTINGS_PREFIX.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
        _, routes, _, _, _ = tool.last_facts
        self.assertEqual(
            [(r.path, r.base_unknown) for r in routes], [("/items/{id}", True)]
        )


ENVIRONMENT_PREFIX = {
    "app/config.py": "import os\n\nsettings = os.environ\n",
    "app/routes.py": """
from fastapi import APIRouter

router = APIRouter()

@router.get("/{id}")
def item(id: int):
    pass
""",
    "app/main.py": """
from fastapi import FastAPI
from app.config import settings
from app.routes import router

app = FastAPI()
app.include_router(router, prefix=settings.get("ITEMS_PREFIX", "/items"))
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class EnvironmentPrefixTests(unittest.TestCase):
    def test_a_prefix_read_from_the_environment_takes_its_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in ENVIRONMENT_PREFIX.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
        _, routes, _, _, _ = tool.last_facts
        self.assertEqual([r.path for r in routes], ["/items/{id}"])


LOOPED = {
    # Routers mounted in a loop over a package's modules: through a helper
    # returning them (pkgutil.iter_modules + importlib), and inline.
    "svc/app/__init__.py": "",
    "svc/app/load.py": """
import importlib
import pkgutil


def load_submodules(parent):
    found = []
    for _, name, _ in pkgutil.iter_modules(parent.__path__):
        found.append(importlib.import_module(f"{parent.__name__}.{name}"))
    return found
""",
    "svc/app/main.py": """
import importlib
import pkgutil
from fastapi import APIRouter, FastAPI
from app import endpoints, admin
from app.load import load_submodules

app = FastAPI()
api = APIRouter()
modules = load_submodules(endpoints)
for module in modules:
    api.include_router(module.router)
app.include_router(api, prefix="/api/v1")

for _, name, _ in pkgutil.iter_modules(admin.__path__):
    loaded = importlib.import_module(f"app.admin.{name}")
    app.include_router(loaded.router, prefix="/admin")
""",
    "svc/app/endpoints/__init__.py": "",
    "svc/app/endpoints/account.py": """
from fastapi import APIRouter

router = APIRouter(prefix="/account")

@router.get("/{id}")
def account(id):
    pass
""",
    "svc/app/endpoints/drink.py": """
from fastapi import APIRouter

router = APIRouter(prefix="/drink")

@router.post("/")
def drink():
    pass
""",
    "svc/app/admin/__init__.py": "",
    "svc/app/admin/users.py": """
from fastapi import APIRouter

router = APIRouter()

@router.get("/users")
def users():
    pass
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class LoopedModuleMountTests(unittest.TestCase):
    def test_each_listed_module_mounts_its_router(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in LOOPED.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
        _, routes, _, _, _ = tool.last_facts
        self.assertEqual(
            sorted((" ".join(r.methods), r.path) for r in routes),
            [
                ("GET", "/admin/users"),
                ("GET", "/api/v1/account/{id}"),
                ("POST", "/api/v1/drink"),
            ],
        )
