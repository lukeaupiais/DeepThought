"""Django REST framework views carry the serializer their
``serializer_class`` names: the reply of the standard actions, the request
of create, update and partial_update, a paginated list's page under
``results``. An override that does not hand on to its base's action, a
view that picks its serializer at run time and a class that is no
serializer are not read."""

import asyncio
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

FILES = {
    "shop/__init__.py": "",
    "shop/models.py": """from django.db import models

class Tag(models.Model):
    name = models.CharField(max_length=10)
    color = models.CharField(max_length=7)
    secret = models.CharField(max_length=20)
""",
    "shop/serializers.py": """from rest_framework import serializers
from .models import Tag

class Base(serializers.ModelSerializer):
    pass

class ColorSerializer(serializers.Serializer):
    hex = serializers.CharField()

class TagSerializer(Base):
    name = serializers.CharField()
    shade = ColorSerializer(read_only=True)
    count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Tag
        fields = ("id", "name", "color", "count", "secret", "shade")
        extra_kwargs = {"secret": {"write_only": True}}

class Other:
    pass
""",
    "shop/views.py": """from rest_framework import viewsets
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from .serializers import TagSerializer, Other

class Tags(viewsets.ModelViewSet):
    serializer_class = TagSerializer
    pagination_class = PageNumberPagination

    def retrieve(self, request, pk=None):
        return super().retrieve(request, pk=pk)

class Custom(Tags):
    pagination_class = None

    def list(self, request):
        return []

    def create(self, request):
        return super().create(request)

class Picked(viewsets.ModelViewSet):
    def get_serializer_class(self):
        return TagSerializer

class Plain(viewsets.ReadOnlyModelViewSet):
    serializer_class = Other

class Built(viewsets.ViewSet):
    def list(self, request):  # built list
        page = self.paginate_queryset([])
        listed = TagSerializer(page, many=True)
        return self.get_paginated_response(listed.data)

    def create(self, request):  # built create
        serializer = TagSerializer(data=request.data)
        if serializer.is_valid():
            return Response(serializer.data, status=201)
        return Response(serializer.errors, status=400)
""",
    "shop/urls.py": """from django.urls import include, path
from rest_framework.routers import SimpleRouter
from . import views

router = SimpleRouter()
router.register("tags", views.Tags)
router.register("custom", views.Custom)
router.register("picked", views.Picked)
router.register("plain", views.Plain)
router.register("built", views.Built)

urlpatterns = [path("api/", include(router.urls))]
""",
}

DRF = "scip-python python djangorestframework 3.15.2 "
DJANGO = "scip-python python Django 5.1.0 `django.urls.conf`/"
APP = "scip-python python app 0 "
VIEWS = APP + "`shop.views`/"
SERIALIZERS = APP + "`shop.serializers`/"
ROUTER = APP + "`shop.urls`/router."
REGISTER = DRF + "`rest_framework.routers`/BaseRouter#register()."
RESPONSE = DRF + "`rest_framework.response`/Response#"
MODEL_VIEWSET = DRF + "`rest_framework.viewsets`/ModelViewSet#"

MODELS = APP + "`shop.models`/"

# (file, text of the line, name, symbol, is definition)
OCCURRENCES = [
    ("shop/models.py", "class Tag(", "Tag", MODELS + "Tag#", True),
    ("shop/models.py", "name = ", "name", MODELS + "Tag#name.", True),
    ("shop/models.py", "color = ", "color", MODELS + "Tag#color.", True),
    ("shop/models.py", "secret = ", "secret", MODELS + "Tag#secret.", True),
    ("shop/serializers.py", "model = Tag", "Tag", MODELS + "Tag#", False),
    (
        "shop/serializers.py",
        "name = serializers",
        "name",
        SERIALIZERS + "TagSerializer#name.",
        True,
    ),
    (
        "shop/serializers.py",
        "class ColorSerializer(",
        "ColorSerializer",
        SERIALIZERS + "ColorSerializer#",
        True,
    ),
    (
        "shop/serializers.py",
        "class ColorSerializer(",
        "Serializer",
        DRF + "`rest_framework.serializers`/Serializer#",
        False,
    ),
    (
        "shop/serializers.py",
        "shade = ",
        "shade",
        SERIALIZERS + "TagSerializer#shade.",
        True,
    ),
    (
        "shop/serializers.py",
        "shade = ",
        "ColorSerializer",
        SERIALIZERS + "ColorSerializer#",
        False,
    ),
    (
        "shop/serializers.py",
        "count = serializers",
        "count",
        SERIALIZERS + "TagSerializer#count.",
        True,
    ),
    ("shop/serializers.py", "class Base(", "Base", SERIALIZERS + "Base#", True),
    (
        "shop/serializers.py",
        "class Base(",
        "ModelSerializer",
        DRF + "`rest_framework.serializers`/ModelSerializer#",
        False,
    ),
    (
        "shop/serializers.py",
        "class TagSerializer(",
        "TagSerializer",
        SERIALIZERS + "TagSerializer#",
        True,
    ),
    (
        "shop/serializers.py",
        "class TagSerializer(",
        "Base",
        SERIALIZERS + "Base#",
        False,
    ),
    ("shop/serializers.py", "class Other", "Other", SERIALIZERS + "Other#", True),
    ("shop/views.py", "class Tags(", "Tags", VIEWS + "Tags#", True),
    ("shop/views.py", "class Tags(", "ModelViewSet", MODEL_VIEWSET, False),
    (
        "shop/views.py",
        "serializer_class = TagSerializer",
        "TagSerializer",
        SERIALIZERS + "TagSerializer#",
        False,
    ),
    (
        "shop/views.py",
        "pagination_class = PageNumberPagination",
        "PageNumberPagination",
        DRF + "`rest_framework.pagination`/PageNumberPagination#",
        False,
    ),
    (
        "shop/views.py",
        "def retrieve",
        "retrieve",
        VIEWS + "Tags#retrieve().",
        True,
    ),
    ("shop/views.py", "class Custom(", "Custom", VIEWS + "Custom#", True),
    ("shop/views.py", "class Custom(", "Tags", VIEWS + "Tags#", False),
    ("shop/views.py", "def list", "list", VIEWS + "Custom#list().", True),
    ("shop/views.py", "def create", "create", VIEWS + "Custom#create().", True),
    ("shop/views.py", "class Picked(", "Picked", VIEWS + "Picked#", True),
    ("shop/views.py", "class Picked(", "ModelViewSet", MODEL_VIEWSET, False),
    (
        "shop/views.py",
        "def get_serializer_class",
        "get_serializer_class",
        VIEWS + "Picked#get_serializer_class().",
        True,
    ),
    ("shop/views.py", "class Plain(", "Plain", VIEWS + "Plain#", True),
    (
        "shop/views.py",
        "class Plain(",
        "ReadOnlyModelViewSet",
        DRF + "`rest_framework.viewsets`/ReadOnlyModelViewSet#",
        False,
    ),
    (
        "shop/views.py",
        "serializer_class = Other",
        "Other",
        SERIALIZERS + "Other#",
        False,
    ),
    ("shop/views.py", "class Built(", "Built", VIEWS + "Built#", True),
    (
        "shop/views.py",
        "class Built(",
        "ViewSet",
        DRF + "`rest_framework.viewsets`/ViewSet#",
        False,
    ),
    ("shop/views.py", "# built list", "list", VIEWS + "Built#list().", True),
    ("shop/views.py", "# built create", "create", VIEWS + "Built#create().", True),
    *(
        (
            "shop/views.py",
            marker,
            "TagSerializer",
            SERIALIZERS + "TagSerializer#",
            False,
        )
        for marker in ("listed = ", "serializer = TagSerializer")
    ),
    *(
        ("shop/views.py", marker, "Response", RESPONSE, False)
        for marker in ("import Response", "Response(serializer.data")
    ),
    ("shop/urls.py", "router = ", "router", ROUTER, True),
    (
        "shop/urls.py",
        "router = ",
        "SimpleRouter",
        DRF + "`rest_framework.routers`/SimpleRouter#",
        False,
    ),
    *(
        occurrence
        for view in ("Tags", "Custom", "Picked", "Plain", "Built")
        for occurrence in (
            ("shop/urls.py", f"views.{view})", "router", ROUTER, False),
            ("shop/urls.py", f"views.{view})", "register", REGISTER, False),
            ("shop/urls.py", f"views.{view})", view, VIEWS + f"{view}#", False),
        )
    ),
    ("shop/urls.py", "urlpatterns", "path", DJANGO + "path.", False),
    ("shop/urls.py", "urlpatterns", "include", DJANGO + "include().", False),
    ("shop/urls.py", "urlpatterns", "router", ROUTER, False),
    (
        "shop/urls.py",
        "urlpatterns",
        "urls",
        DRF + "`rest_framework.routers`/BaseRouter#urls().",
        False,
    ),
]


def scip_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-python"
    index.metadata.tool_info.version = "0.6.8"
    documents = {
        path: index.documents.add(relative_path=path)
        for path in FILES
        if path.endswith(".py")
    }
    for path, marker, name, symbol, definition in OCCURRENCES:
        lines = FILES[path].split("\n")
        line = next(i for i, written in enumerate(lines) if marker in written)
        column = re.search(rf"\b{name}\b", lines[line]).start()
        documents[path].occurrences.add(
            symbol=symbol,
            range=[line, column, column + len(name)],
            symbol_roles=wire.Definition if definition else 0,
        )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


def analyze():
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        for path, text in FILES.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        output = asyncio.run(
            tool.analyze("r", languages={"python"}, scip_indexes=[scip_index(scratch)])
        )
        _, routes, _, _, _ = tool.last_facts
        by_id = {r.id: r for r in routes}
        carried, wire, nested = set(), {}, set()
        for relationship in output.relationships:
            p = relationship.properties
            if relationship.type == "CARRIES" and "via_field" in p:
                nested.add(
                    (
                        p["via_field"],
                        relationship.target_match["qualified_name"].split("::")[-2],
                        tuple(p.get("wire_path", ())),
                    )
                )
            if relationship.type != "CARRIES" or "via_field" in p:
                continue
            route = by_id[
                relationship.source_match["qualified_name"].rsplit("::", 1)[1]
            ]
            if "wire_names" in p and not p.get("document_path"):
                files = p.get("wire_files") or [p["wire_file"]] * len(p["wire_names"])
                wire[(route.path, route.methods, p["direction"])] = sorted(
                    zip(p["wire_names"], files, strict=True)
                )
            carried.add(
                (
                    route.path,
                    route.methods,
                    p["direction"],
                    relationship.target_match["qualified_name"].split("::")[-2],
                    tuple(p.get("document_path", ())),
                    p["rule_id"],
                )
            )
        return carried, wire, nested


REPLY = "service-contracts.drf-response-serializer"
BODY = "service-contracts.drf-request-serializer"


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class DrfSerializerTypesTest(unittest.TestCase):
    maxDiff = None

    def test_views_carry_their_serializer(self):
        tag = "TagSerializer"
        self.assertEqual(
            sorted(analyze()[0]),
            sorted(
                [
                    # list (paginated) and create
                    (
                        "/api/tags",
                        ("GET", "POST"),
                        "response",
                        tag,
                        ("results",),
                        REPLY,
                    ),
                    ("/api/tags", ("GET", "POST"), "response", tag, (), REPLY),
                    ("/api/tags", ("GET", "POST"), "request", tag, (), BODY),
                    # retrieve: an override that hands on to its base's
                    ("/api/tags/{var}", ("GET",), "response", tag, (), REPLY),
                    (
                        "/api/tags/{var}",
                        ("PUT", "PATCH", "DELETE"),
                        "response",
                        tag,
                        (),
                        REPLY,
                    ),
                    (
                        "/api/tags/{var}",
                        ("PUT", "PATCH", "DELETE"),
                        "request",
                        tag,
                        (),
                        BODY,
                    ),
                    # Custom: its own list replies with anything; create
                    # hands on; the serializer is the base view's.
                    ("/api/custom", ("POST",), "response", tag, (), REPLY),
                    ("/api/custom", ("POST",), "request", tag, (), BODY),
                    # Built: serializers its own bodies build.
                    ("/api/built", ("GET",), "response", tag, ("results",), REPLY),
                    ("/api/built", ("POST",), "response", tag, (), REPLY),
                    ("/api/built", ("POST",), "request", tag, (), BODY),
                    ("/api/custom/{var}", ("GET",), "response", tag, (), REPLY),
                    (
                        "/api/custom/{var}",
                        ("PUT", "PATCH", "DELETE"),
                        "response",
                        tag,
                        (),
                        REPLY,
                    ),
                    (
                        "/api/custom/{var}",
                        ("PUT", "PATCH", "DELETE"),
                        "request",
                        tag,
                        (),
                        BODY,
                    ),
                ]
            ),
        )

    def test_serializer_fields_travel_under_their_names(self):
        wire = analyze()[1]
        detail = ("/api/tags/{var}", ("PUT", "PATCH", "DELETE"))
        # Declared fields and the model's fields Meta names; a write-only
        # field is not written, a read-only one not read; "id" is no
        # attribute of the model.
        self.assertEqual(
            wire[(*detail, "response")],
            [
                ("color", "shop/models.py"),
                ("count", "shop/serializers.py"),
                ("name", "shop/serializers.py"),
                ("shade", "shop/serializers.py"),
            ],
        )
        self.assertEqual(
            wire[(*detail, "request")],
            [
                ("color", "shop/models.py"),
                ("name", "shop/serializers.py"),
                ("secret", "shop/models.py"),
            ],
        )

    def test_a_nested_serializer_field_holds_that_serializer(self):
        nested = analyze()[2]
        self.assertIn(("TagSerializer.shade", "ColorSerializer", ("shade",)), nested)
        self.assertIn(
            ("TagSerializer.shade", "ColorSerializer", ("results", "shade")), nested
        )


if __name__ == "__main__":
    unittest.main()
