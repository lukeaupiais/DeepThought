"""Requests to routes declared under a base the source does not fix: the
request's leading literal segments may stand for that base."""

import dataclasses
import itertools
import unittest

from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.model import HttpRequest, HttpRoute
from deepthought.analysis.tools.service_contracts.resolve import (
    HTTP_PATH,
    HTTP_REQUEST_BASE,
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

    def test_a_handler_known_only_as_the_declaration_around_stays_tied(self):
        # Two versions of a path whose handlers the reader anchored to the
        # function registering both: one handler id, but not one handler.
        routes = [
            _route("v1", "/api/items", False, handler="MapApi"),
            _route("v2", "/api/items", False, handler="MapApi"),
        ]
        found = resolve_requests(routes, [_request("list", "/api/items")], handlers={})
        self.assertEqual(
            [(r.status, r.candidates) for r in found], [("ambiguous", ("v1", "v2"))]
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


class RequestBaseTests(unittest.TestCase):
    def test_a_request_under_its_own_unknown_base(self):
        def route(identifier, path, file="server/app.py", methods=("GET",)):
            # Each route its own declaration and handler.
            return HttpRoute(
                identifier,
                file,
                next(_LINES),
                0,
                "h." + identifier,
                methods,
                path,
                "fastapi",
            )

        def request(identifier, url, file="web/api.ts"):
            return HttpRequest(identifier, file, 1, 0, None, "GET", url, "fetch")

        routes = [
            route("version", "/api/voice/config"),
            route("latest", "/api/latest"),
            route("item", "/api/v1/items/{id}"),
            route("reset", "/api/wf/{id}/reset"),
            route("x-reset", "/api/wf/{id}/x/reset"),
            route("login", "/api/auth/login/{kind}"),
            route("admin-login", "/api/admin/auth/login/{kind}"),
            route("own", "/web/health/live", file="web/server.ts"),
        ]
        requests = [
            request("version", PLACEHOLDER + "/voice/config"),
            # One literal segment fits an outside API as well.
            request("latest", PLACEHOLDER + "/latest"),
            # Any number of segments may stand for the base.
            request("item", PLACEHOLDER + "/v1/items/" + PLACEHOLDER),
            # Literal text of the path never stands for a route variable.
            request("literal", PLACEHOLDER + "/rag/" + PLACEHOLDER + "/reset"),
            # The path's first segment must be a literal of the route.
            request("open", PLACEHOLDER + "/" + PLACEHOLDER + "/x/reset"),
            # Two routes fit with different numbers of segments skipped.
            request("login", PLACEHOLDER + "/auth/login/" + PLACEHOLDER),
            # The request's own program, or an outside API, may be the base.
            request("own", PLACEHOLDER + "/health/live"),
            request("unknown-project", PLACEHOLDER + "/voice/config", file="x.ts"),
            # A relative path names no unknown base.
            request("relative", "/voice/config"),
        ]
        projects = {"server": "server", "web": "web"}
        found = {
            r.request_id: (r.status, r.route_id or r.candidates, r.rule_id)
            for r in resolve_requests(
                routes,
                requests,
                project=lambda file: projects.get(file.partition("/")[0]),
            )
        }
        self.assertEqual(
            found,
            {
                "version": ("linked", "version", HTTP_REQUEST_BASE),
                "latest": ("unresolved", (), None),
                "item": ("linked", "item", HTTP_REQUEST_BASE),
                "literal": ("unresolved", (), None),
                "open": ("unresolved", (), None),
                "login": ("ambiguous", ("admin-login", "login"), None),
                "own": ("unresolved", (), None),
                "unknown-project": ("unresolved", (), None),
                "relative": ("unresolved", (), None),
            },
        )


class BothBasesUnknownTests(unittest.TestCase):
    def test_a_request_and_a_route_under_unknown_bases(self):
        routes = [
            _route("avatar", "/avatar/{name}"),
            _route("tasks", "/tasks/{id}"),
            _route("projects", "/projects"),
            _route("labels", "/labels"),
        ]

        def request(identifier, url, line, method="GET"):
            return HttpRequest(
                identifier, "c.go", line, 0, None, method, url, "net/http"
            )

        requests = [
            # One literal segment fits an outside API as well.
            request("avatar", PLACEHOLDER + "/avatar/" + PLACEHOLDER, 1),
            # A send site whose requests mostly reach routes of the repository.
            request("client-task", PLACEHOLDER + "/api/v2/tasks/" + PLACEHOLDER, 2),
            request("client-labels", PLACEHOLDER + "/api/v2/labels", 2),
            request("client-other", PLACEHOLDER + "/api/v2/other", 2),
            # A send site whose requests mostly reach no route: an outside API.
            request("outside-task", PLACEHOLDER + "/task/tasks/" + PLACEHOLDER, 3),
            request("outside-asset", PLACEHOLDER + "/asset/" + PLACEHOLDER, 3),
            request("outside-workspace", PLACEHOLDER + "/workspace", 3),
        ]
        found = {
            r.request_id: (r.status, r.route_id, r.reason)
            for r in resolve_requests(routes, requests)
        }
        self.assertEqual(found["avatar"], ("unresolved", None, "bases_unknown"))
        self.assertEqual(found["client-task"], ("linked", "tasks", None))
        self.assertEqual(found["client-labels"], ("linked", "labels", None))
        self.assertEqual(found["outside-task"], ("unresolved", None, "site_unserved"))

    def test_a_request_of_the_routes_own_project_links_on_its_path(self):
        # A test of the server calls the server under test.
        routes = [
            dataclasses.replace(_route(i, path), file="server/web/routes.go")
            for i, path in (("hooks", "/hooks/{id}"), ("avatar", "/avatar/{n}"))
        ]
        requests = [
            HttpRequest(
                "own",
                "server/web/hook_test.go",
                1,
                0,
                None,
                "GET",
                PLACEHOLDER + "/hooks/" + PLACEHOLDER,
                "net/http",
                test_source=True,
            ),
            HttpRequest(
                "other",
                "client/api.go",
                1,
                0,
                None,
                "GET",
                PLACEHOLDER + "/avatar/" + PLACEHOLDER,
                "net/http",
            ),
        ]
        found = {
            r.request_id: (r.status, r.route_id, r.reason)
            for r in resolve_requests(
                routes, requests, project=lambda file: file.split("/")[0]
            )
        }
        self.assertEqual(found["own"], ("linked", "hooks", None))
        # Another project's request still needs two literal segments.
        self.assertEqual(found["other"], ("unresolved", None, "bases_unknown"))

    def test_a_relative_path_ending_a_route_under_a_known_base(self):
        routes = [
            _route("info", "/info"),
            _route("mcp-info", "/api/v2/mcp/info", base_unknown=False),
            _route("users", "/users"),
        ]
        requests = [
            # /mcp/info is the end of /api/v2/mcp/info: /mcp is no base.
            _request("mcp", "/mcp/info"),
            _request("users", "/api/users"),
        ]
        found = {
            r.request_id: (r.status, r.route_id, r.rule_id)
            for r in resolve_requests(routes, requests)
        }
        self.assertEqual(found["mcp"], ("unresolved", None, None))
        self.assertEqual(found["users"], ("linked", "users", HTTP_UNKNOWN_BASE))


if __name__ == "__main__":
    unittest.main()
