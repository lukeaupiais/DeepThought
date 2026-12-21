"""Django URLconfs of installed packages: ``include("package.urls")`` of a
module the repository does not hold mounts the URLconf the installed
package ships, read from its source and anchored at the include."""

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
    "site/__init__.py": "",
    "site/urls.py": """from django.urls import include, path

urlpatterns = [
    path("accounts/", include("authkit.urls")),
    path("missing/", include("nowhere.urls")),
]
""",
}

PACKAGE = {
    "authkit/__init__.py": "",
    "authkit/urls.py": """from django.urls import include, path as route
from django.conf import settings
from . import views

urlpatterns = [
    route("login/", views.login, name="kit_login"),
    route("", include("authkit.reset.urls")),
]
if settings.SIGNUP:
    if settings.EMAIL:
        urlpatterns += [route("signup/", views.signup, name="kit_signup")]
urlpatterns.append(route("<int:pk>/", views.profile))
never = [route("never/", views.login)]
""",
    "authkit/reset/__init__.py": "",
    "authkit/reset/urls.py": """from django.conf.urls import url

urlpatterns = [url(r"^reset/(?P<token>[0-9a-f]+)/$", lambda r: None, name="reset")]
""",
}

DJANGO = "scip-python python Django 5.1.0 `django.urls.conf`/"
OCCURRENCES = {
    "site/urls.py": [
        (3, "path", 0, DJANGO + "path.", False),
        (3, "include", 0, DJANGO + "include().", False),
        (4, "path", 0, DJANGO + "path.", False),
        (4, "include", 0, DJANGO + "include().", False),
    ],
    "site/__init__.py": [],
}


def scip_index(directory, files, occurrences):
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


def analyze():
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
        tempfile.TemporaryDirectory() as packages,
    ):
        for path, text in FILES.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        site = Path(packages) / "python-environment" / "site-packages"
        for path, text in PACKAGE.items():
            (site / path).parent.mkdir(parents=True, exist_ok=True)
            (site / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        output = asyncio.run(
            tool.analyze(
                "r",
                languages={"python"},
                scip_indexes=[scip_index(scratch, FILES, OCCURRENCES)],
                packages_directory=packages,
            )
        )
        _, routes, _, unread, _ = tool.last_facts
        nodes = {
            n.properties["qualified_name"]: n.properties
            for n in output.nodes
            if "HttpRoute" in n.labels
        }
        handles = sorted(
            (
                r.source_match["qualified_name"],
                nodes[r.target_match["qualified_name"]]["path"],
            )
            for r in output.relationships
            if r.type == "HANDLES"
        )
        return routes, unread, nodes, handles


@unittest.skipUnless(READY, "tree-sitter Python grammar is not installed")
class DjangoPackageUrlsTest(unittest.TestCase):
    def test_included_package_urlconfs_are_routes_at_the_include(self):
        routes, unread, nodes, handles = analyze()
        self.assertEqual(
            sorted(
                (r.path, r.registered_name, r.package, r.package_file, r.handler_id)
                for r in routes
            ),
            [
                ("/accounts/login", "kit_login", "authkit", "authkit/urls.py:6", None),
                (
                    "/accounts/reset/{var}",
                    "reset",
                    "authkit",
                    "authkit/reset/urls.py:3",
                    None,
                ),
                (
                    "/accounts/signup",
                    "kit_signup",
                    "authkit",
                    "authkit/urls.py:11",
                    None,
                ),
                ("/accounts/{var}", None, "authkit", "authkit/urls.py:12", None),
            ],
        )
        self.assertEqual({r.file for r in routes}, {"site/urls.py"})
        self.assertEqual([s for s, _ in handles], ["r::site/urls.py::file"] * 4)
        properties = next(p for p in nodes.values() if p["path"] == "/accounts/login")
        self.assertEqual(
            (
                properties["plugin_mount"],
                properties["package"],
                properties["package_file"],
            ),
            (True, "authkit", "authkit/urls.py:6"),
        )
        self.assertIn(
            ("site/urls.py", 5, "include_not_resolved"),
            {(u.file, u.line, u.reason) for u in unread},
        )


if __name__ == "__main__":
    unittest.main()
