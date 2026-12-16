"""Litestar routes: handler decorators, Controller paths and the Routers
listing handlers and controllers across modules."""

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
    "app/users.py": """
from litestar import Controller, get, post, route

class UserController(Controller):
    path = "/users"

    @get("/{user_id:int}")
    async def one(self, user_id: int) -> dict:
        return {}

    @post()
    async def create(self) -> dict:
        return {}

    @route(["/bulk", "/batch"], http_method=["PUT", "patch"])
    async def bulk(self) -> None:
        pass
""",
    "app/health.py": """
from litestar.handlers import get

@get(path="/health")
async def health() -> str:
    return "ok"
""",
    # A Controller reached through a third-party base: its handler
    # methods make it one.
    "app/teams.py": """
from litestar import delete
from securelib import SecureController

class TeamMembers(SecureController):
    path = "/teams/{team_id:uuid}/members"

    @delete("/{member_id:str}")
    async def remove(self, team_id, member_id) -> None:
        pass
""",
    "app/main.py": """
from litestar import Litestar, Router
from app.users import UserController
from app import health

api = Router(path="/api/v1", route_handlers=[UserController])
app = Litestar(route_handlers=[api, health.health])
""",
    # Not Litestar: a decorator of the same name from elsewhere.
    "app/other.py": """
from mylib import get

@get("/not-a-route")
def other():
    pass
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class LitestarRouteTests(unittest.TestCase):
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
            if r.framework == "litestar"
        )
        self.assertEqual(
            found,
            [
                ("app/health.py", ("GET",), "/health", "health"),
                (
                    "app/teams.py",
                    ("DELETE",),
                    "/teams/{team_id}/members/{member_id}",
                    "remove",
                ),
                ("app/users.py", ("GET",), "/api/v1/users/{user_id}", "one"),
                ("app/users.py", ("PATCH", "PUT"), "/api/v1/users/batch", "bulk"),
                ("app/users.py", ("PATCH", "PUT"), "/api/v1/users/bulk", "bulk"),
                ("app/users.py", ("POST",), "/api/v1/users", "create"),
            ],
        )
        self.assertEqual({r.framework for r in routes}, {"litestar"})
        rules = {
            r.properties["rule_id"] for r in output.relationships if r.type == "HANDLES"
        }
        self.assertEqual(rules, {"service-contracts.litestar-route"})


if __name__ == "__main__":
    unittest.main()
