"""Flask routes registered in code through the scip-python index:
add_url_rule with a view function or a MethodView class, and Flask-RESTX
resources on a Namespace added to an Api made with a Blueprint."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

SOURCE = """from flask import Flask, Blueprint
from flask.views import MethodView
from flask_restx import Api, Namespace, Resource

app = Flask(__name__)
bp = Blueprint("api", __name__, url_prefix="/api")
api = Api(bp, prefix="/v1")
ns = Namespace("users")


class Items(MethodView):
    def get(self):
        pass

    def post(self):
        pass


def health():
    pass


@ns.route("/<int:id>")
class User(Resource):
    def get(self, id):
        pass


api.add_namespace(ns)
app.add_url_rule("/items", view_func=Items.as_view("items"))
app.add_url_rule("/health", "health", health, methods=["GET", "HEAD"])
app.register_blueprint(bp)
from app.views import status as ping
app.add_url_rule("/status", "status", ping)
"""
VIEWS = "def status():\n    pass\n"
FILES = {"app/__init__.py": SOURCE, "app/views.py": VIEWS}

MODULE = "scip-python python app 0 `app`/"
RESTX = "scip-python python flask-restx 1.3.0 "
API = RESTX + "`flask_restx.api`/Api#"
NAMESPACE = RESTX + "`flask_restx.namespace`/Namespace#"
URL_RULE = (
    "scip-python python Flask 3.0.0 `flask.sansio.scaffold`/Scaffold#add_url_rule()."
)

STATUS = "scip-python python app 0 `app.views`/status()."

# (0-based line, name, nth occurrence on the line, symbol, is definition)
OCCURRENCES = [
    (4, "app", 0, MODULE + "app.", True),
    (5, "bp", 0, MODULE + "bp.", True),
    (6, "api", 0, MODULE + "api.", True),
    (6, "Api", 0, API, False),
    (6, "bp", 0, MODULE + "bp.", False),
    (7, "ns", 0, MODULE + "ns.", True),
    (7, "Namespace", 0, NAMESPACE, False),
    (10, "Items", 0, MODULE + "Items#", True),
    (18, "health", 0, MODULE + "health().", True),
    (22, "ns", 0, MODULE + "ns.", False),
    (22, "route", 0, NAMESPACE + "route().", False),
    (23, "User", 0, MODULE + "User#", True),
    (28, "api", 0, MODULE + "api.", False),
    (28, "add_namespace", 0, API + "add_namespace().", False),
    (28, "ns", 0, MODULE + "ns.", False),
    (29, "app", 0, MODULE + "app.", False),
    (29, "add_url_rule", 0, URL_RULE, False),
    (29, "Items", 0, MODULE + "Items#", False),
    (30, "app", 0, MODULE + "app.", False),
    (30, "add_url_rule", 0, URL_RULE, False),
    (30, "health", 2, MODULE + "health().", False),
    (31, "app", 0, MODULE + "app.", False),
    (31, "bp", 0, MODULE + "bp.", False),
    # A view function imported under another name.
    (32, "status", 0, STATUS, False),
    (33, "app", 0, MODULE + "app.", False),
    (33, "add_url_rule", 0, URL_RULE, False),
    (33, "ping", 0, STATUS, False),
]


def scip_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-python"
    index.metadata.tool_info.version = "0.6.8"
    document = index.documents.add(relative_path="app/__init__.py")
    lines = SOURCE.split("\n")
    for line, name, nth, symbol, definition in OCCURRENCES:
        column = -1
        for _ in range(nth + 1):
            column = lines[line].index(name, column + 1)
        document.occurrences.add(
            symbol=symbol,
            range=[line, column, column + len(name)],
            symbol_roles=wire.Definition if definition else 0,
        )
    views = index.documents.add(relative_path="app/views.py")
    views.occurrences.add(symbol=STATUS, range=[0, 4, 10], symbol_roles=wire.Definition)
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class FlaskViewTest(unittest.TestCase):
    def test_views_registered_in_code(self):
        from deepthought.analysis.tools.tree_sitter.syntax import (
            extract,
            make_parser,
            parse_source,
        )

        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            for path, text in FILES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(text)
            tool = ServiceContractTool(Path(directory))
            output = asyncio.run(
                tool.analyze(
                    "r", languages={"python"}, scip_indexes=[scip_index(scratch)]
                )
            )
        routes = tool.last_facts[1]
        tree = parse_source(
            make_parser("python", ".py"), "python", ".py", SOURCE.encode()
        )
        views = parse_source(
            make_parser("python", ".py"), "python", ".py", VIEWS.encode()
        )
        names = {
            d.id: d.symbol
            for d in extract(tree, SOURCE.encode(), "r", "app/__init__.py")
            + extract(views, VIEWS.encode(), "r", "app/views.py")
        }
        self.assertEqual(
            sorted(
                (r.framework, r.methods, r.path, names.get(r.handler_id))
                for r in routes
                if r.framework != "flask"
            ),
            [
                ("flask-restx", ("GET",), "/api/v1/users/{var}", "User.get"),
                ("flask-url-rule", ("GET",), "/items", "Items.get"),
                # A view function imported under another name.
                ("flask-url-rule", ("GET",), "/status", "status"),
                ("flask-url-rule", ("GET", "HEAD"), "/health", "health"),
                ("flask-url-rule", ("POST",), "/items", "Items.post"),
            ],
        )
        rules = {
            r.properties["rule_id"] for r in output.relationships if r.type == "HANDLES"
        }
        self.assertEqual(
            rules,
            {
                "service-contracts.flask-add-url-rule",
                "service-contracts.flask-restx-resource",
            },
        )


if __name__ == "__main__":
    unittest.main()
