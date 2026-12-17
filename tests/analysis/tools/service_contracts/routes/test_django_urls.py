"""Django URLconf routes through the scip-python index: path() and
re_path()/url() entries, includes composing prefixes, views of the
repository, and entries that are not read."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.routes.http import regex_path
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

FILES = {
    "site/__init__.py": "",
    "site/urls.py": """from django.urls import include, path
from django.contrib import admin

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include("shop.urls")),
]
""",
    "shop/__init__.py": "",
    "shop/views.py": """def item(request, item_id):
    pass

class Orders:
    pass
""",
    "shop/urls.py": """from django.urls import include, path, re_path
from . import views
from .views import Orders

urlpatterns = [
    path("items/<int:item_id>/", views.item),
    re_path(r"^orders/(?P<order_id>[0-9]+)/?$", Orders.as_view()),
    re_path(r"^a|b$", views.item),
]

nested = [path("<int:pk>/", views.item)]
unmounted = [path("never/", views.item)]
urlpatterns += [path("more/", include(nested))]
""",
}

DJANGO = "scip-python python Django 5.1.0 `django.urls.conf`/"
APP = "scip-python python app 0 "
ITEM = APP + "`shop.views`/item()."
ORDERS = APP + "`shop.views`/Orders#"

# (0-based line, name, nth occurrence on the line, symbol, is definition)
OCCURRENCES = {
    "site/urls.py": [
        (4, "path", 0, DJANGO + "path.", False),
        (5, "path", 0, DJANGO + "path.", False),
        (5, "include", 0, DJANGO + "include().", False),
    ],
    "shop/views.py": [
        (0, "item", 0, ITEM, True),
        (3, "Orders", 0, ORDERS, True),
    ],
    "shop/urls.py": [
        (5, "path", 0, DJANGO + "path.", False),
        (5, "item", 2, ITEM, False),
        (6, "re_path", 0, DJANGO + "re_path.", False),
        (6, "Orders", 0, ORDERS, False),
        (7, "re_path", 0, DJANGO + "re_path.", False),
        (7, "item", 0, ITEM, False),
        (10, "path", 0, DJANGO + "path.", False),
        (10, "item", 0, ITEM, False),
        (11, "path", 0, DJANGO + "path.", False),
        (11, "item", 0, ITEM, False),
        (12, "path", 0, DJANGO + "path.", False),
        (12, "include", 0, DJANGO + "include().", False),
    ],
    "site/__init__.py": [],
    "shop/__init__.py": [],
}


HANDLERS = []


def scip_index(directory, files=FILES, occurrences=OCCURRENCES):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-python"
    index.metadata.tool_info.version = "0.6.8"
    for path, found in occurrences.items():
        document = index.documents.add(relative_path=path)
        lines = files[path].split("\n")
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


def analyze(indexed, files=FILES, occurrences=OCCURRENCES):
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        for path, text in files.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        indexes = [scip_index(scratch, files, occurrences)] if indexed else []
        output = asyncio.run(
            tool.analyze("r", languages={"python"}, scip_indexes=indexes)
        )
        _, routes, _, unread, _ = tool.last_facts
        handlers = sorted(
            (
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "HANDLES"
        )
        from deepthought.analysis.tools.tree_sitter.syntax import (
            extract,
            make_parser,
            parse_source,
        )

        names = {}
        for path, text in files.items():
            tree = parse_source(
                make_parser("python", ".py"), "python", ".py", text.encode()
            )
            for d in extract(tree, text.encode(), "r", path):
                names[d.id] = d.symbol
        HANDLERS[:] = sorted(
            names.get(i, i)
            for i in (
                r.source_match["qualified_name"].rsplit("::", 1)[-1]
                for r in output.relationships
                if r.type == "HANDLES"
            )
        )
        return (
            sorted((r.file, r.methods, r.path) for r in routes),
            sorted((u.file, u.line, u.reason) for u in unread),
            handlers,
        )


CLASS_VIEWS = {
    "cbv/__init__.py": "",
    "cbv/views.py": """from rest_framework import generics
from django.views.generic import TemplateView


class Base:
    def post(self, request):
        pass


class Follow(Base):
    def delete(self, request):
        pass


class Profile(generics.RetrieveUpdateAPIView):
    def retrieve(self, request):
        pass

    def update(self, request):
        pass


class Home(TemplateView):
    pass


class Unknown(Elsewhere):
    def get(self, request):
        pass
""",
    "cbv/urls.py": """from django.urls import path
from .views import Follow, Profile, Home, Unknown

urlpatterns = [
    path("follow/", Follow.as_view()),
    path("profile/", Profile.as_view()),
    path("", Home.as_view()),
    path("unknown/", Unknown.as_view()),
]
""",
}
CBV = APP + "`cbv.views`/"
DRF_GENERIC = (
    "scip-python python djangorestframework 3.15.0 `rest_framework.generics`/"
    "RetrieveUpdateAPIView#"
)
TEMPLATE_VIEW = (
    "scip-python python Django 5.1.0 `django.views.generic.base`/TemplateView#"
)
CLASS_VIEW_OCCURRENCES = {
    "cbv/__init__.py": [],
    "cbv/views.py": [
        (4, "Base", 0, CBV + "Base#", True),
        (9, "Follow", 0, CBV + "Follow#", True),
        (9, "Base", 0, CBV + "Base#", False),
        (14, "Profile", 0, CBV + "Profile#", True),
        (14, "RetrieveUpdateAPIView", 0, DRF_GENERIC, False),
        (22, "Home", 0, CBV + "Home#", True),
        (22, "TemplateView", 0, TEMPLATE_VIEW, False),
        (26, "Unknown", 0, CBV + "Unknown#", True),
    ],
    "cbv/urls.py": [
        (line, name, 0, symbol, False)
        for line, view in ((4, "Follow"), (5, "Profile"), (6, "Home"), (7, "Unknown"))
        for name, symbol in (("path", DJANGO + "path."), (view, CBV + view + "#"))
    ],
}


# A package URLconf that splats the ``urlpatterns`` of its modules, a
# list included by its imported name, and a list rebound after it is
# taken (Django reads each name as bound where it is used).
IMPORTED = {
    "proj/__init__.py": "",
    "proj/urls.py": """from django.urls import include, path
from api.rest import urlpatterns as rest_patterns

urlpatterns = [
    path("api/", include("api.urls")),
    path("rest/", include(rest_patterns)),
]
""",
    "api/__init__.py": "",
    "api/views.py": """def me(request):
    pass
""",
    "api/urls/__init__.py": """from .users import urlpatterns as user_urls

urlpatterns = [*user_urls]
""",
    "api/urls/users.py": """from django.urls import include, path
from api.views import me

urlpatterns = [path("users/me/", me)]
versioned = urlpatterns
urlpatterns = [path("v1/", include(versioned)), *versioned]
""",
    "api/rest.py": """from django.urls import path
from api.views import me

urlpatterns = [path("ping/", me)]
""",
}
ME = APP + "`api.views`/me()."
IMPORTED_OCCURRENCES = {
    "proj/__init__.py": [],
    "proj/urls.py": [
        (1, "urlpatterns", 0, APP + "`api.rest`/urlpatterns.", False),
        (4, "path", 0, DJANGO + "path.", False),
        (4, "include", 0, DJANGO + "include().", False),
        (5, "path", 0, DJANGO + "path.", False),
        (5, "include", 0, DJANGO + "include().", False),
        (5, "rest_patterns", 0, APP + "`api.rest`/urlpatterns.", False),
    ],
    "api/__init__.py": [],
    "api/views.py": [(0, "me", 0, ME, True)],
    "api/urls/__init__.py": [
        (0, "urlpatterns", 0, APP + "`api.urls.users`/urlpatterns.", False),
        (2, "user_urls", 0, APP + "`api.urls.users`/urlpatterns.", False),
    ],
    "api/urls/users.py": [
        (3, "urlpatterns", 0, APP + "`api.urls.users`/urlpatterns.", True),
        (3, "path", 0, DJANGO + "path.", False),
        (3, "me", 1, ME, False),
        (5, "path", 0, DJANGO + "path.", False),
        (5, "include", 0, DJANGO + "include().", False),
    ],
    "api/rest.py": [
        (3, "urlpatterns", 0, APP + "`api.rest`/urlpatterns.", True),
        (3, "path", 0, DJANGO + "path.", False),
        (3, "me", 0, ME, False),
    ],
}


class ClassBasedViewTest(unittest.TestCase):
    def test_each_method_goes_to_its_handler(self):
        routes, _, _ = analyze(True, CLASS_VIEWS, CLASS_VIEW_OCCURRENCES)
        handlers = HANDLERS
        self.assertEqual(
            [(methods, path) for _, methods, path in routes],
            [
                (("*",), "/unknown"),
                (("DELETE",), "/follow"),
                (("GET",), "/"),
                (("GET",), "/profile"),
                (("PATCH", "PUT"), "/profile"),
                (("POST",), "/follow"),
            ],
        )
        # Follow.delete and the post it inherits; Profile's retrieve and the
        # update PATCH calls too; Home's GET is TemplateView's own; Unknown
        # has a base the index does not resolve: the class takes every method.
        self.assertEqual(
            handlers,
            [
                "Base.post",
                "Follow.delete",
                "Home",
                "Profile.retrieve",
                "Profile.update",
                "Unknown",
            ],
        )


class RegexPathTest(unittest.TestCase):
    def test_regexes_read_as_django_reverses_them(self):
        self.assertEqual(regex_path(r"^api/"), "api/")
        self.assertEqual(regex_path(r"^users/(?P<pk>\d+)/?$"), "users/{var}")
        self.assertEqual(regex_path(r"^(?:v1/)?items/(\w+)$"), "items/{var}")
        self.assertIsNone(regex_path(r"^a|b$"))
        self.assertIsNone(regex_path(r"^[ab]$"))


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class DjangoUrlconfTest(unittest.TestCase):
    def test_urlconf_entries_are_routes(self):
        routes, unread, handlers = analyze(indexed=True)
        self.assertEqual(
            routes,
            [
                ("shop/urls.py", ("*",), "/api/v1/items/{var}"),
                ("shop/urls.py", ("*",), "/api/v1/more/{var}"),
                ("shop/urls.py", ("*",), "/api/v1/orders/{var}"),
            ],
        )
        self.assertEqual(
            [u for u in unread if u[0].endswith("urls.py")],
            [
                ("shop/urls.py", 8, "path_not_literal"),
                ("site/urls.py", 5, "view_not_resolved"),
            ],
        )
        self.assertEqual(
            [rule for _, rule in handlers],
            ["service-contracts.django-urlconf-route"] * 3,
        )

    def test_imported_urlconfs_keep_their_include_prefix(self):
        routes, _, _ = analyze(True, IMPORTED, IMPORTED_OCCURRENCES)
        self.assertEqual(
            routes,
            [
                ("api/rest.py", ("*",), "/rest/ping"),
                ("api/urls/users.py", ("*",), "/api/users/me"),
                ("api/urls/users.py", ("*",), "/api/v1/users/me"),
            ],
        )

    def test_without_an_index_none_are_read(self):
        routes, _, _ = analyze(indexed=False)
        self.assertEqual(routes, [])


if __name__ == "__main__":
    unittest.main()


VIEWSETS = {
    "vs/__init__.py": "",
    "vs/views.py": """class Base:
    def post(self, request):
        pass


class Boards(Base):
    def list(self, request):
        pass

    def mark(self, request, pk):
        pass
""",
    "vs/urls.py": """from django.urls import path
from .views import Boards

urlpatterns = [
    path("boards/", Boards.as_view({"get": "list", "post": "post", "patch": "partial_update"})),
    path("boards/<int:pk>/mark/", Boards.as_view(actions={"post": "mark"})),
]
""",
}
VS = APP + "`vs.views`/"
VIEWSET_OCCURRENCES = {
    "vs/__init__.py": [],
    "vs/views.py": [
        (0, "Base", 0, VS + "Base#", True),
        (5, "Boards", 0, VS + "Boards#", True),
        (5, "Base", 0, VS + "Base#", False),
    ],
    "vs/urls.py": [
        (line, name, 0, symbol, False)
        for line in (4, 5)
        for name, symbol in (("path", DJANGO + "path."), ("Boards", VS + "Boards#"))
    ],
}


class ViewSetActionsTest(unittest.TestCase):
    def test_as_view_binds_each_method_to_its_action(self):
        routes, _, _ = analyze(True, VIEWSETS, VIEWSET_OCCURRENCES)
        self.assertEqual(
            [(methods, path) for _, methods, path in routes],
            [
                (("GET",), "/boards"),
                (("PATCH",), "/boards"),
                (("POST",), "/boards"),
                (("POST",), "/boards/{var}/mark"),
            ],
        )
        # The class's own action, one a repository base defines, and one
        # only a library class could define (the class handles it).
        self.assertEqual(
            HANDLERS, ["Base.post", "Boards", "Boards.list", "Boards.mark"]
        )


# The settings name the root URLconf; the API's URLconf is included
# nowhere the code fixes (a module imported by a computed name), and its
# list goes through a helper returning a sorted copy.
MOUNTED = {
    "site/__init__.py": "",
    "site/settings.py": 'ROOT_URLCONF = "site.urls"\n',
    "site/util.py": """def sort_hot(patterns: list) -> list:
    return sorted(patterns, key=lambda pattern: 0)
""",
    "site/views.py": """def home(request):
    pass

def items(request):
    pass
""",
    "site/urls.py": """from django.urls import include, path
from site import views

urlpatterns = [path("", views.home)]
urlpatterns.append(path("shop/", include("site.shop")))
""",
    "site/shop.py": """from django.urls import path
from site import views

urlpatterns = [path("cart/", views.items)]
""",
    "site/api.py": """from django.urls import path
from site import views
from site.util import sort_hot

urlpatterns = sort_hot([path("items/", views.items)])
""",
}
SITE = APP + "`site.views`/"
SORTED = "scip-python python python-stdlib 3.11 builtins/sorted()."
MOUNTED_OCCURRENCES = {
    "site/__init__.py": [],
    "site/settings.py": [],
    "site/util.py": [
        (0, "sort_hot", 0, APP + "`site.util`/sort_hot().", True),
        (1, "sorted", 0, SORTED, False),
    ],
    "site/views.py": [
        (0, "home", 0, SITE + "home().", True),
        (3, "items", 0, SITE + "items().", True),
    ],
    "site/urls.py": [
        (3, "path", 0, DJANGO + "path.", False),
        (3, "home", 0, SITE + "home().", False),
        (4, "path", 0, DJANGO + "path.", False),
        (4, "include", 0, DJANGO + "include().", False),
    ],
    "site/shop.py": [
        (3, "path", 0, DJANGO + "path.", False),
        (3, "items", 0, SITE + "items().", False),
    ],
    "site/api.py": [
        (4, "sort_hot", 0, APP + "`site.util`/sort_hot().", False),
        (4, "path", 0, DJANGO + "path.", False),
        (4, "items", 1, SITE + "items().", False),
    ],
}


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class MountedUrlconfTest(unittest.TestCase):
    def test_only_the_root_urlconf_is_mounted_at_the_root(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            for path, text in MOUNTED.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(text)
            tool = ServiceContractTool(Path(directory))
            asyncio.run(
                tool.analyze(
                    "r",
                    languages={"python"},
                    scip_indexes=[scip_index(scratch, MOUNTED, MOUNTED_OCCURRENCES)],
                )
            )
            _, routes, _, _, _ = tool.last_facts
        self.assertEqual(
            sorted((r.file, r.path, r.base_unknown) for r in routes),
            [
                ("site/api.py", "/items", True),
                # Appended to the root URLconf's list.
                ("site/shop.py", "/shop/cart", False),
                ("site/urls.py", "/", False),
            ],
        )
