"""Requests to the path a web framework's URL builder gives from a route's
name (Django's ``reverse``, Starlette's ``url_path_for``) reach the route
registered under that name, and the requests test clients send (Django's,
SuperTest, Go's httptest) reach the route of their path."""

import asyncio
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.model import HttpRequest, HttpRoute
from deepthought.analysis.tools.service_contracts.tool import (
    ServiceContractTool,
    _named_route_requests,
)
from deepthought.analysis.tools.service_contracts.values.folding import (
    PLACEHOLDER,
    ROUTE_NAME,
)

from .test_django_urls import READY, scip_index

DJANGO = "scip-python python Django 5.1.0 "
URLS = DJANGO + "`django.urls.conf`/"
APP = "scip-python python app 0 "

DJANGO_FILES = {
    "site/__init__.py": "",
    "site/urls.py": """from django.urls import include, path

urlpatterns = [
    path("api/", include("shop.urls")),
]
""",
    "shop/__init__.py": "",
    "shop/views.py": """def item(request, item_id):
    pass
""",
    "shop/urls.py": """from django.urls import path
from . import views

app_name = "shop"

urlpatterns = [
    path("items/<int:item_id>/", views.item, name="item"),
]
""",
    "shop/tests.py": """from django.test import TestCase
from django.urls import reverse


class ItemTests(TestCase):
    def test_item(self):
        self.client.get(reverse("shop:item", args=[1]))

    def test_written(self):
        self.client.post("/api/items/2/")

    def test_unknown_name(self):
        self.client.get(reverse("other"))
""",
}

ITEM = APP + "`shop.views`/item()."
GET = DJANGO + "`django.test.client`/Client#get()."
POST = DJANGO + "`django.test.client`/Client#post()."
REVERSE = DJANGO + "`django.urls.base`/reverse()."

DJANGO_OCCURRENCES = {
    "site/urls.py": [
        (3, "path", 0, URLS + "path.", False),
        (3, "include", 0, URLS + "include().", False),
    ],
    "shop/views.py": [(0, "item", 0, ITEM, True)],
    "shop/urls.py": [
        (6, "path", 0, URLS + "path.", False),
        (6, "item", 2, ITEM, False),
    ],
    "shop/tests.py": [
        (6, "get", 0, GET, False),
        (6, "reverse", 0, REVERSE, False),
        (9, "post", 0, POST, False),
        (12, "get", 0, GET, False),
        (12, "reverse", 0, REVERSE, False),
    ],
    "site/__init__.py": [],
    "shop/__init__.py": [],
}

STARLETTE = "scip-python python starlette 0.19.1 "
FASTAPI_FILES = {
    "api.py": """from fastapi import APIRouter

router = APIRouter()


@router.get("/articles/{slug}", name="articles:get-article")
def get_article(slug: str):
    pass
""",
    "test_api.py": """from httpx import AsyncClient


async def test_article(app, client: AsyncClient):
    await client.get(app.url_path_for("articles:get-article", slug="a"))
""",
}

FASTAPI_OCCURRENCES = {
    "api.py": [
        (
            0,
            "APIRouter",
            0,
            "scip-python python fastapi 0.1 `fastapi.routing`/APIRouter#",
            False,
        ),
        (
            2,
            "APIRouter",
            0,
            "scip-python python fastapi 0.1 `fastapi.routing`/APIRouter#",
            False,
        ),
    ],
    "test_api.py": [
        (
            4,
            "get",
            0,
            "scip-python python httpx 0.23.0 `httpx._client`/AsyncClient#get().",
            False,
        ),
        (
            4,
            "url_path_for",
            0,
            STARLETTE + "`starlette.applications`/Starlette#url_path_for().",
            False,
        ),
    ],
}


def requested(files, occurrences):
    """(file, line, route path) of the requests linked to a route, and the
    (file, line, url) of every request read."""
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        for path, text in files.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        asyncio.run(
            tool.analyze(
                "r",
                languages={"python"},
                scip_indexes=[scip_index(scratch, files, occurrences)],
            )
        )
        _, routes, requests, _, resolutions = tool.last_facts
        paths = {r.id: r.path for r in routes}
        sites = {r.id: (r.file, r.line) for r in requests}
        linked = sorted(
            (*sites[r.request_id], paths[r.route_id])
            for r in resolutions
            if r.status == "linked"
        )
        return linked, sorted((r.file, r.line, r.url) for r in requests)


def _route(path, name):
    return HttpRoute(
        id=path,
        file="a.py",
        line=1,
        column=0,
        handler_id=None,
        methods=("GET",),
        path=path,
        framework="django",
        registered_name=name,
    )


def _request(url):
    return HttpRequest(
        id=url,
        file="t.py",
        line=1,
        column=0,
        caller_id=None,
        method="GET",
        url=url,
        client="django-test-client",
    )


class NamedRouteRequestTests(unittest.TestCase):
    def test_a_name_registered_once_gives_its_path(self):
        routes = [_route("/items/{item_id}", "shop:item")]
        (request,) = _named_route_requests(
            routes, [_request(ROUTE_NAME + "shop:item" + ROUTE_NAME + "?x=1")]
        )
        self.assertEqual(request.url, "/items/{item_id}?x=1")

    def test_a_name_on_two_paths_or_none_is_unknown(self):
        routes = [_route("/a", "dup"), _route("/b", "dup")]
        found = _named_route_requests(
            routes,
            [
                _request(ROUTE_NAME + "dup" + ROUTE_NAME),
                _request(ROUTE_NAME + "missing" + ROUTE_NAME),
                _request("/written"),
            ],
        )
        self.assertEqual([r.url for r in found], [PLACEHOLDER, PLACEHOLDER, "/written"])


@unittest.skipUnless(READY, "tree-sitter Python grammar not installed")
class RouteNameTests(unittest.TestCase):
    def test_django_reverse_and_test_client_reach_the_named_route(self):
        linked, requests = requested(DJANGO_FILES, DJANGO_OCCURRENCES)
        self.assertEqual(
            linked,
            [
                ("shop/tests.py", 7, "/api/items/{var}"),
                ("shop/tests.py", 10, "/api/items/{var}"),
            ],
        )
        # A name no route is registered under stays unknown.
        self.assertIn(("shop/tests.py", 13, PLACEHOLDER), requests)

    def test_starlette_url_path_for_reaches_the_named_route(self):
        linked, _ = requested(FASTAPI_FILES, FASTAPI_OCCURRENCES)
        self.assertEqual(linked, [("test_api.py", 5, "/articles/{slug}")])


if __name__ == "__main__":
    unittest.main()


GO_FILES = {
    "go.mod": "module example.com/app\n\ngo 1.22\n",
    "main.go": """package main

import "net/http"

func main() {
	http.HandleFunc("GET /items/{id}", getItem)
}

func getItem(w http.ResponseWriter, r *http.Request) {}
""",
    "main_test.go": """package main

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestGetItem(t *testing.T) {
	r := httptest.NewRequest(http.MethodGet, "/items/7", nil)
	w := httptest.NewRecorder()
	http.DefaultServeMux.ServeHTTP(w, r)
}
""",
}

SUPERTEST = "scip-typescript npm @types/supertest 2.0.16 `index.d.ts`/"
AGENT = "scip-typescript npm @types/supertest 7.2.0 lib/`agent.d.ts`/TestAgent#"
SCRIPT_FILES = {
    "package.json": '{"name": "app", "dependencies": {"express": "4"}}',
    "src/app.ts": """import express from 'express';

export const app = express();
app.get('/users/:id', (req, res) => res.json({}));
app.post('/users', (req, res) => res.json({}));
""",
    "test/users.spec.ts": """import request from 'supertest';
import { app } from '../src/app';

it('reads a user', () => request(app).get('/users/1').expect(200));
it('adds a user', () => request(app).post('/users').send({}));
""",
}
SCRIPT_OCCURRENCES = {
    "src/app.ts": [],
    "test/users.spec.ts": [
        # Earlier types: only the function the methods are called on.
        (3, "request", 0, SUPERTEST + "supertest().", False),
        # Later types: the agent's method itself.
        (4, "post", 0, AGENT + "post().", False),
    ],
}


def linked_requests(files, occurrences, languages, client):
    """(file, line, method, route path) of the requests of ``client``
    linked to a route."""
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        for path, text in files.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        indexes = [scip_index(scratch, files, occurrences)] if occurrences else []
        asyncio.run(tool.analyze("r", languages=languages, scip_indexes=indexes))
        _, routes, requests, _, resolutions = tool.last_facts
        paths = {r.id: r.path for r in routes}
        sites = {r.id: r for r in requests}
        return sorted(
            (
                sites[r.request_id].file,
                sites[r.request_id].line,
                sites[r.request_id].method,
                paths[r.route_id],
            )
            for r in resolutions
            if r.status == "linked" and sites[r.request_id].client == client
        )


@unittest.skipUnless(READY, "tree-sitter Python grammar not installed")
class TestClientTests(unittest.TestCase):
    def test_go_httptest_request_reaches_the_route(self):
        self.assertEqual(
            linked_requests(GO_FILES, None, {"go"}, "go-httptest"),
            [("main_test.go", 10, "GET", "/items/{id}")],
        )

    def test_supertest_requests_reach_the_routes(self):
        self.assertEqual(
            linked_requests(
                SCRIPT_FILES, SCRIPT_OCCURRENCES, {"typescript"}, "supertest"
            ),
            [
                ("test/users.spec.ts", 4, "GET", "/users/{var}"),
                ("test/users.spec.ts", 5, "POST", "/users"),
            ],
        )
