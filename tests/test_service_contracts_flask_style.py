"""Quart and Sanic routes: frameworks that keep Flask's API (an app and
Blueprints with a url_prefix, route decorators, ``<name>`` variables)."""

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
    "quartapp/views.py": """
from quart import Blueprint

notes = Blueprint("notes", __name__, url_prefix="/ignored")

@notes.route("/<int:note_id>")
async def note(note_id):
    pass

@notes.route("/", methods=["POST", "PUT"])
async def save():
    pass
""",
    "quartapp/app.py": """
from quart import Quart
from views import notes

app = Quart(__name__)
app.register_blueprint(notes, url_prefix="/notes")

@app.get("/health")
async def health():
    pass
""",
    "sanicapp/users.py": """
from sanic import Blueprint

users = Blueprint("users", url_prefix="/users")

@users.get("/<user_id:int>")
async def user(request, user_id):
    pass

@users.route("/files/<rest:path>")
async def files(request, rest):
    pass
""",
    "sanicapp/server.py": """
from sanic import Sanic
from users import users

app = Sanic("api")
app.blueprint(users, url_prefix="/v1/users")

@app.delete("/session")
async def logout(request):
    pass
""",
}


@unittest.skipUnless(READY, "tree-sitter-python is not installed")
class FlaskStyleFrameworkTests(unittest.TestCase):
    def test_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            output = asyncio.run(tool.analyze("r"))
        _, routes, _, _, _ = tool.last_facts
        found = sorted((r.framework, r.file, r.methods, r.path) for r in routes)
        self.assertEqual(
            found,
            [
                ("quart", "quartapp/app.py", ("GET",), "/health"),
                # The url_prefix given at registration replaces the
                # Blueprint's own, as in Flask.
                ("quart", "quartapp/views.py", ("GET",), "/notes/{var}"),
                ("quart", "quartapp/views.py", ("POST", "PUT"), "/notes"),
                ("sanic", "sanicapp/server.py", ("DELETE",), "/session"),
                ("sanic", "sanicapp/users.py", ("GET",), "/v1/users/files/{*rest}"),
                ("sanic", "sanicapp/users.py", ("GET",), "/v1/users/{var}"),
            ],
        )
        rules = {
            r.properties["rule_id"] for r in output.relationships if r.type == "HANDLES"
        }
        self.assertEqual(
            rules, {"service-contracts.quart-route", "service-contracts.sanic-route"}
        )


if __name__ == "__main__":
    unittest.main()
