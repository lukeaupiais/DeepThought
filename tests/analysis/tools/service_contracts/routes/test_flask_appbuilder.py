"""Flask-AppBuilder routes through the scip-python index: exposed methods
of view and API classes under the class's route_base (or the default an API
or view gets), inherited from repository bases, ModelRestApi's built-in
routes, and include/exclude route method filters built from constants."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

SOURCE = """from flask_appbuilder import ModelRestApi, BaseApi, BaseView, expose
from app.constants import Methods

class SharedApi(BaseApi):
    @expose("/related/<column>")
    def related(self, column):
        pass
    @expose("/distinct/<column>")
    def distinct(self, column):
        pass

class ChartApi(SharedApi):
    resource_name = "chart"
    include_route_methods = Methods.CRUD | {"related", "export"}
    @expose("/export/", methods=("GET", "POST"))
    def export(self):
        pass

class ItemApi(ModelRestApi):
    exclude_route_methods = {"delete"}
    def get_list(self):
        pass

class Home(BaseView):
    route_base = ""
    @expose("/welcome")
    def welcome(self):
        pass

class Other(BaseView):
    pass

appbuilder.add_api(ChartApi)
"""
CONSTANTS = """class Methods:
    GET = "get"
    INFO = "info"
    CRUD = {GET, INFO}
"""
FILES = {"app/__init__.py": SOURCE, "app/constants.py": CONSTANTS}

MODULE = "scip-python python app 0 `app`/"
CONSTANT = "scip-python python app 0 `app.constants`/"
LIBRARY = "scip-python python Flask-AppBuilder 4.5.0 "
API = LIBRARY + "`flask_appbuilder.api`/"
VIEWS = LIBRARY + "`flask_appbuilder.baseviews`/"

# (0-based line, name, nth occurrence on the line, symbol, is definition)
OCCURRENCES = [
    (3, "SharedApi", 0, MODULE + "SharedApi#", True),
    (3, "BaseApi", 0, API + "BaseApi#", False),
    (4, "expose", 0, API + "expose().", False),
    (7, "expose", 0, API + "expose().", False),
    (11, "ChartApi", 0, MODULE + "ChartApi#", True),
    (11, "SharedApi", 0, MODULE + "SharedApi#", False),
    (13, "Methods", 0, CONSTANT + "Methods#", False),
    (13, "CRUD", 0, CONSTANT + "Methods#CRUD.", False),
    (14, "expose", 0, API + "expose().", False),
    (18, "ItemApi", 0, MODULE + "ItemApi#", True),
    (18, "ModelRestApi", 0, API + "ModelRestApi#", False),
    (23, "Home", 0, MODULE + "Home#", True),
    (23, "BaseView", 0, VIEWS + "BaseView#", False),
    (25, "expose", 0, VIEWS + "expose().", False),
    (29, "Other", 0, MODULE + "Other#", True),
    (29, "BaseView", 0, VIEWS + "BaseView#", False),
    (32, "ChartApi", 0, MODULE + "ChartApi#", False),
]
CONSTANT_OCCURRENCES = [
    (0, "Methods", 0, CONSTANT + "Methods#", True),
    (1, "GET", 0, CONSTANT + "Methods#GET.", True),
    (2, "INFO", 0, CONSTANT + "Methods#INFO.", True),
    (3, "CRUD", 0, CONSTANT + "Methods#CRUD.", True),
    (3, "GET", 0, CONSTANT + "Methods#GET.", False),
    (3, "INFO", 0, CONSTANT + "Methods#INFO.", False),
]


def scip_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-python"
    index.metadata.tool_info.version = "0.6.8"
    for path, text, occurrences in (
        ("app/__init__.py", SOURCE, OCCURRENCES),
        ("app/constants.py", CONSTANTS, CONSTANT_OCCURRENCES),
    ):
        document = index.documents.add(relative_path=path)
        lines = text.split("\n")
        for line, name, nth, symbol, definition in occurrences:
            column = -1
            for _ in range(nth + 1):
                column = lines[line].index(name, column + 1)
            document.occurrences.add(
                symbol=symbol,
                range=[line, column, column + len(name)],
                symbol_roles=wire.Definition if definition else 0,
            )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class AppBuilderRouteTest(unittest.TestCase):
    def test_routes(self):
        self.maxDiff = None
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
        names = {
            d.id: d.symbol
            for d in extract(tree, SOURCE.encode(), "r", "app/__init__.py")
        }
        self.assertEqual(
            sorted(
                (r.methods, r.path, names.get(r.handler_id))
                for r in routes
                if r.framework == "flask-appbuilder"
            ),
            [
                # The base's exposed method under the class (its distinct is
                # left out by include_route_methods; the base itself, only
                # extended, has no routes), ModelRestApi's own routes under
                # the class name but delete (get_list overridden without
                # expose keeps its route), and a view under its route_base.
                (("GET",), "/api/v1/chart/related/{var}", "SharedApi.related"),
                (("GET",), "/api/v1/itemapi", "ItemApi.get_list"),
                (("GET",), "/api/v1/itemapi/_info", "ItemApi"),
                (("GET",), "/api/v1/itemapi/{var}", "ItemApi"),
                (("GET",), "/welcome", "Home.welcome"),
                (("GET", "POST"), "/api/v1/chart/export", "ChartApi.export"),
                (("POST",), "/api/v1/itemapi", "ItemApi"),
                (("PUT",), "/api/v1/itemapi/{var}", "ItemApi"),
            ],
        )
        rules = {
            r.properties["rule_id"] for r in output.relationships if r.type == "HANDLES"
        }
        self.assertIn("service-contracts.flask-appbuilder-route", rules)


if __name__ == "__main__":
    unittest.main()
