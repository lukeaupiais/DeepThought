"""Requests to routes declared under a base the source does not fix: the
request's leading literal segments may stand for that base."""

import itertools
import unittest

from deepthought.service_contracts.http import PLACEHOLDER
from deepthought.service_contracts.model import HttpRequest, HttpRoute
from deepthought.service_contracts.resolve import (
    HTTP_PATH,
    HTTP_UNKNOWN_BASE,
    resolve_requests,
)


_LINES = itertools.count(1)


def _route(
    identifier,
    path,
    base_unknown=True,
    methods=("GET",),
    written=True,
    handler=None,
    line=None,
):
    # Each route its own declaration and handler unless a test says so.
    return HttpRoute(
        identifier,
        "app.py",
        next(_LINES) if line is None else line,
        0,
        handler or "h." + identifier,
        methods,
        path,
        "fastapi",
        base_unknown=base_unknown,
        base_written=base_unknown and written,
    )


def _request(identifier, url, method="GET"):
    return HttpRequest(identifier, "c.ts", 1, 0, None, method, url, "fetch")


class UnknownBaseRequestTests(unittest.TestCase):
    def test_resolution(self):
        routes = [
            _route("items", "/items/{id}"),
            _route("users", "/users/"),
            _route("me", "/users/me"),
            _route("any", "/{id}"),
            _route("exact", "/api/v1/users/", base_unknown=False),
            _route("a", "/x/y"),
            _route("b", "/y"),
            _route("dup1", "/dup"),
            _route("dup2", "/dup"),
            # An ASP.NET builder parameter: the base may be empty.
            _route("builder", "/orders", written=False),
        ]
        requests = [
            _request("prefixed", "/api/v1/items/7"),
            _request("variable-tail", PLACEHOLDER + "/api/v1/items/" + PLACEHOLDER),
            # A whole-path match always wins.
            _request("exact", "/api/v1/users/"),
            _request("specific", "/api/v1/users/me"),
            # The skipped prefix must be literal.
            _request("unknown-prefix", "/" + PLACEHOLDER + "/items/7"),
            # /x/y after skipping /a wins over /y after skipping /a/x.
            _request("shortest", "/a/x/y"),
            # Two routes fit after the same skip.
            _request("two", "/api/dup"),
            # Only routes with a literal segment take part: /{id} would fit.
            _request("nothing", "/api/v1/unknown"),
            _request("builder", "/api/orders"),
            # A literal host names another server.
            _request("host", "https://api.github.com/x/items/3"),
            # The method still has to fit.
            _request("method", "/api/v1/items/7", "DELETE"),
        ]
        found = {r.request_id: r for r in resolve_requests(routes, requests)}

        def shown(key):
            r = found[key]
            return (r.status, r.route_id or r.candidates, r.rule_id)

        self.assertEqual(shown("prefixed"), ("linked", "items", HTTP_UNKNOWN_BASE))
        self.assertEqual(shown("variable-tail"), ("linked", "items", HTTP_UNKNOWN_BASE))
        self.assertEqual(shown("exact"), ("linked", "exact", HTTP_PATH))
        self.assertEqual(shown("specific"), ("linked", "me", HTTP_UNKNOWN_BASE))
        self.assertEqual(found["unknown-prefix"].status, "unresolved")
        self.assertEqual(shown("shortest"), ("linked", "a", HTTP_UNKNOWN_BASE))
        self.assertEqual(shown("two"), ("ambiguous", ("dup1", "dup2"), None))
        self.assertEqual(found["nothing"].status, "unresolved")
        self.assertEqual(found["method"].status, "unresolved")
        self.assertEqual(found["builder"].status, "unresolved")
        self.assertEqual(found["host"].status, "unresolved")


class OneEndpointTests(unittest.TestCase):
    def test_routes_tied_on_one_handler_are_one_endpoint(self):
        routes = [
            # One registration reached through two routers whose prefixes
            # spell the same path (one of them read as an unknown base).
            _route("posts-known", "/api/posts", False, ("POST",), line=7),
            _route("posts-unknown", "/api/posts", True, ("POST",), line=7),
            # One handler registered on two routers.
            _route("get-main", "/api/c/{id}", False, handler="getChannel"),
            _route("get-local", "/api/c/{id}", False, handler="getChannel"),
            # Different handlers on one path stay tied.
            _route("delete-main", "/api/c/{id}", False, ("DELETE",)),
            _route("delete-local", "/api/c/{id}", False, ("DELETE",)),
        ]
        requests = [
            _request("create", PLACEHOLDER + "/api/posts", "POST"),
            _request("get", PLACEHOLDER + "/api/c/" + PLACEHOLDER),
            _request("delete", PLACEHOLDER + "/api/c/" + PLACEHOLDER, "DELETE"),
        ]
        found = {r.request_id: r for r in resolve_requests(routes, requests)}
        self.assertEqual(
            {k: (r.status, r.route_id or r.candidates) for k, r in found.items()},
            {
                # The fully known path is chosen.
                "create": ("linked", "posts-known"),
                # The first declared.
                "get": ("linked", "get-main"),
                "delete": ("ambiguous", ("delete-local", "delete-main")),
            },
        )


class PathOnlyRequestTests(unittest.TestCase):
    def test_a_route_with_no_literal_segment_is_no_path_only_candidate(self):
        routes = [
            _route("token", "/{token}", base_unknown=False),
            _route("shared", "/{token}/{shared}", base_unknown=False),
            _route("root", "/", base_unknown=False),
            _route("health", "/health", base_unknown=False),
        ]
        requests = [
            # Nothing names a server and no route fixes text of this path.
            _request("webdav", "/originals"),
            _request("two", "/originals/x.txt"),
            _request("root", "/"),
            # A route with a literal segment still links by path.
            _request("health", "/health"),
        ]
        found = {r.request_id: r for r in resolve_requests(routes, requests)}
        self.assertEqual(
            {k: (r.status, r.route_id, r.rule_id) for k, r in found.items()},
            {
                "webdav": ("unresolved", None, None),
                "two": ("unresolved", None, None),
                "root": ("unresolved", None, None),
                "health": ("linked", "health", HTTP_PATH),
            },
        )


if __name__ == "__main__":
    unittest.main()
