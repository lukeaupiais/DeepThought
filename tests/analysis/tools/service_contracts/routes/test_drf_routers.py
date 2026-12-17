"""Django REST framework router routes through the scip-python index: the
routes SimpleRouter generates for each registered ViewSet's actions, read
from its class and the DRF classes among its bases, under the URLconf
pattern that includes ``router.urls`` (also of a router another module
defines), beside a function view imported under another name."""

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
    "shop/__init__.py": "",
    "shop/views.py": """from rest_framework import mixins, viewsets
from rest_framework.decorators import action

class Logged(object):
    pass
class Base(Logged, viewsets.GenericViewSet, mixins.ListModelMixin):
    pass

class Tags(Base):
    pass

class Items(viewsets.ModelViewSet):
    def retrieve(self, request, pk=None):
        pass

    @action(detail=True, methods=["post"], url_path="upload-image")
    def upload(self, request, pk=None):
        pass

class Odd(Unknown):
    pass

def health(request):
    pass

class Typed(mixins.ListModelMixin, viewsets.GenericViewSet[int]):
    pass
""",
    "shop/routes.py": """from rest_framework.routers import SimpleRouter
from . import views

extra = SimpleRouter()
extra.register("extras", views.Tags)
extra.register("typed", views.Typed)
""",
    "shop/urls.py": """from django.urls import include, path
from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter()
router.register("tags", views.Tags)
router.register("items", views.Items)
router.register("odd", views.Odd)

urlpatterns = [path("api/", include(router.urls))]
from . import routes as api_routes
from .views import health as health_view
urlpatterns += [path("v2/", include(api_routes.extra.urls)), path("up", health_view)]
from . import api
urlpatterns += [path("v3/", include(api.loop.urls))]
""",
    # Each installed app's URL module, imported by a computed name, lists
    # (prefix, viewset, basename) tuples the loop registers.
    "shop/api.py": """from importlib import import_module
from django.apps import apps
from rest_framework.routers import SimpleRouter

loop = SimpleRouter()
for app in apps.get_app_configs():
    try:
        module = import_module(f"{app.name}.urls")
    except ModuleNotFoundError:
        continue
    entries: list = module.api_urlpatterns
    for entry in entries:
        loop.register(*entry)
""",
    "shop/orders/__init__.py": "",
    "shop/orders/urls.py": """from shop import views

api_urlpatterns = [
    ("orders", views.Tags),
    ("all-items", views.Items, "all-items"),
]
""",
}

DRF = "scip-python python djangorestframework 3.15.2 "
DJANGO = "scip-python python Django 5.1.0 `django.urls.conf`/"
APP = "scip-python python app 0 "
OBJECT = "scip-python python python-stdlib 3.11 builtins/object#"
VIEWS = APP + "`shop.views`/"
ROUTER = APP + "`shop.urls`/router."
EXTRA = APP + "`shop.routes`/extra."
LOOP = APP + "`shop.api`/loop."
IMPORT_MODULE = "scip-python python python-stdlib 3.11 importlib/import_module()."
REGISTER = DRF + "`rest_framework.routers`/BaseRouter#register()."
URLS = DRF + "`rest_framework.routers`/BaseRouter#urls()."

# (0-based line, name, nth occurrence on the line, symbol, is definition)
OCCURRENCES = {
    "shop/views.py": [
        (3, "Logged", 0, VIEWS + "Logged#", True),
        (3, "object", 0, OBJECT, False),
        (5, "Logged", 0, VIEWS + "Logged#", False),
        (5, "Base", 0, VIEWS + "Base#", True),
        (
            5,
            "GenericViewSet",
            0,
            DRF + "`rest_framework.viewsets`/GenericViewSet#",
            False,
        ),
        (
            5,
            "ListModelMixin",
            0,
            DRF + "`rest_framework.mixins`/ListModelMixin#",
            False,
        ),
        (8, "Tags", 0, VIEWS + "Tags#", True),
        (8, "Base", 0, VIEWS + "Base#", False),
        (11, "Items", 0, VIEWS + "Items#", True),
        (11, "ModelViewSet", 0, DRF + "`rest_framework.viewsets`/ModelViewSet#", False),
        (15, "action", 0, DRF + "`rest_framework.decorators`/action().", False),
        (19, "Odd", 0, VIEWS + "Odd#", True),
        (22, "health", 0, VIEWS + "health().", True),
        # A generic base subscripted with a type argument.
        (25, "Typed", 0, VIEWS + "Typed#", True),
        (
            25,
            "ListModelMixin",
            0,
            DRF + "`rest_framework.mixins`/ListModelMixin#",
            False,
        ),
        (
            25,
            "GenericViewSet",
            0,
            DRF + "`rest_framework.viewsets`/GenericViewSet#",
            False,
        ),
    ],
    "shop/routes.py": [
        (3, "extra", 0, EXTRA, True),
        (3, "SimpleRouter", 0, DRF + "`rest_framework.routers`/SimpleRouter#", False),
        (4, "extra", 0, EXTRA, False),
        (4, "register", 0, REGISTER, False),
        (4, "Tags", 0, VIEWS + "Tags#", False),
        (5, "extra", 0, EXTRA, False),
        (5, "register", 0, REGISTER, False),
        (5, "Typed", 0, VIEWS + "Typed#", False),
    ],
    "shop/urls.py": [
        (4, "router", 0, ROUTER, True),
        (4, "DefaultRouter", 0, DRF + "`rest_framework.routers`/DefaultRouter#", False),
        (5, "router", 0, ROUTER, False),
        (
            5,
            "register",
            0,
            DRF + "`rest_framework.routers`/BaseRouter#register().",
            False,
        ),
        (5, "Tags", 0, VIEWS + "Tags#", False),
        (6, "router", 0, ROUTER, False),
        (
            6,
            "register",
            0,
            DRF + "`rest_framework.routers`/BaseRouter#register().",
            False,
        ),
        (6, "Items", 0, VIEWS + "Items#", False),
        (7, "router", 0, ROUTER, False),
        (
            7,
            "register",
            0,
            DRF + "`rest_framework.routers`/BaseRouter#register().",
            False,
        ),
        (7, "Odd", 0, VIEWS + "Odd#", False),
        (9, "path", 0, DJANGO + "path.", False),
        (9, "include", 0, DJANGO + "include().", False),
        (9, "router", 0, ROUTER, False),
        (9, "urls", 0, DRF + "`rest_framework.routers`/BaseRouter#urls().", False),
        # A router of another module, and a view imported under another name.
        (11, "health", 0, VIEWS + "health().", False),
        (12, "path", 0, DJANGO + "path.", False),
        (12, "include", 0, DJANGO + "include().", False),
        (12, "extra", 0, EXTRA, False),
        (12, "urls", 0, URLS, False),
        (12, "path", 1, DJANGO + "path.", False),
        (12, "health_view", 0, VIEWS + "health().", False),
        (14, "path", 0, DJANGO + "path.", False),
        (14, "include", 0, DJANGO + "include().", False),
        (14, "loop", 0, LOOP, False),
        (14, "urls", 0, URLS, False),
    ],
    "shop/api.py": [
        (4, "loop", 0, LOOP, True),
        (4, "SimpleRouter", 0, DRF + "`rest_framework.routers`/SimpleRouter#", False),
        (7, "import_module", 0, IMPORT_MODULE, False),
        (12, "loop", 0, LOOP, False),
        (12, "register", 0, REGISTER, False),
    ],
    "shop/orders/urls.py": [
        (3, "Tags", 0, VIEWS + "Tags#", False),
        (4, "Items", 0, VIEWS + "Items#", False),
    ],
    "shop/orders/__init__.py": [],
    "shop/__init__.py": [],
}


def scip_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-python"
    index.metadata.tool_info.version = "0.6.8"
    for path, found in OCCURRENCES.items():
        document = index.documents.add(relative_path=path)
        lines = FILES[path].split("\n")
        for line, name, nth, symbol, definition in found:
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


def analyze(indexed):
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        for path, text in FILES.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        indexes = [scip_index(scratch)] if indexed else []
        output = asyncio.run(
            tool.analyze("r", languages={"python"}, scip_indexes=indexes)
        )
        result, routes, _, unread, _ = tool.last_facts
        names = {d.id: d.symbol.rpartition(".")[2] for d in result.definitions}
        rules = {
            r.properties["rule_id"] for r in output.relationships if r.type == "HANDLES"
        }
        return (
            sorted(
                (r.path, r.methods, names.get(r.handler_id))
                for r in routes
                if r.framework in ("django", "django-rest-framework")
            ),
            sorted((u.file, u.line, u.reason) for u in unread if u.kind == "route"),
            rules,
        )


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class DrfRouterTest(unittest.TestCase):
    def test_registered_viewsets_have_the_routes_of_their_actions(self):
        routes, unread, rules = analyze(indexed=True)
        self.assertEqual(
            routes,
            [
                ("/api/items", ("GET", "POST"), "Items"),
                ("/api/items/{var}", ("GET",), "retrieve"),
                ("/api/items/{var}", ("PUT", "PATCH", "DELETE"), "Items"),
                ("/api/items/{var}/upload-image", ("POST",), "upload"),
                ("/api/tags", ("GET",), "Tags"),
                # A function view imported under another name.
                ("/up", ("*",), "health"),
                # A router another module defines.
                ("/v2/extras", ("GET",), "Tags"),
                ("/v2/typed", ("GET",), "Typed"),
                # Registered in a loop from each app's URL module.
                ("/v3/all-items", ("GET", "POST"), "Items"),
                ("/v3/all-items/{var}", ("GET",), "retrieve"),
                ("/v3/all-items/{var}", ("PUT", "PATCH", "DELETE"), "Items"),
                ("/v3/all-items/{var}/upload-image", ("POST",), "upload"),
                ("/v3/orders", ("GET",), "Tags"),
            ],
        )
        self.assertIn(("shop/urls.py", 8, "viewset_base_not_resolved"), unread)
        self.assertEqual(
            rules,
            {
                "service-contracts.drf-router-route",
                "service-contracts.django-urlconf-route",
            },
        )

    def test_without_an_index_none_are_read(self):
        routes, _, _ = analyze(indexed=False)
        self.assertEqual(routes, [])


if __name__ == "__main__":
    unittest.main()
