"""Hono routes registered as route objects with @hono/zod-openapi:
``app.openapi(route, handler)`` takes the method and path of the object
``createRoute({method, path, ...})`` made, in place or in another module,
and an app mounted under a prefix with unknown text keeps the paths that
follow it."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "src/routes.ts": """import { createRoute } from '@hono/zod-openapi'
export const getUser = createRoute({ method: 'get', path: '/users/{id}' })
export const listUsers = createRoute({ method: 'get', path: '/users' })
""",
    "src/users.ts": """import { OpenAPIHono, createRoute } from '@hono/zod-openapi'
import * as routes from './routes'
import { listUsers } from './routes'
const app = new OpenAPIHono()
app.openapi(routes.getUser, show)
app.openapi(listUsers, list)
app.openapi(createRoute({ method: 'delete', path: '/users/{id}' }), remove)
app.openapi(pick(), show)
export default app
function show(c) {}
function list(c) {}
function remove(c) {}
""",
    "src/index.ts": """import { OpenAPIHono } from '@hono/zod-openapi'
import users from './users'
const app = new OpenAPIHono()
app.route(`/v${process.env.VERSION}/api`, users)
""",
}

PACKAGE = "scip-typescript npm @hono/zod-openapi 1.2.2 dist/`index.d.ts`/"
NEW = PACKAGE + "OpenAPIHono#`<constructor>`()."
OPENAPI = PACKAGE + "OpenAPIHono#openapi."
CREATE = PACKAGE + "createRoute."
LOCAL = "scip-typescript npm app 1.0.0 src/`routes.ts`/"

# (0-based line, name, nth occurrence on the line, symbol, is a definition)
OCCURRENCES = {
    "src/routes.ts": [
        (1, "getUser", 0, LOCAL + "getUser.", True),
        (1, "createRoute", 0, CREATE, False),
        (2, "listUsers", 0, LOCAL + "listUsers.", True),
        (2, "createRoute", 0, CREATE, False),
    ],
    "src/users.ts": [
        (3, "OpenAPIHono", 0, NEW, False),
        (4, "openapi", 0, OPENAPI, False),
        (4, "getUser", 0, LOCAL + "getUser.", False),
        (5, "openapi", 0, OPENAPI, False),
        (5, "listUsers", 0, LOCAL + "listUsers.", False),
        (6, "openapi", 0, OPENAPI, False),
        (6, "createRoute", 0, CREATE, False),
        (7, "openapi", 0, OPENAPI, False),
    ],
    "src/index.ts": [
        (2, "OpenAPIHono", 0, NEW, False),
        (3, "route", 0, PACKAGE + "OpenAPIHono#route().", False),
    ],
}


def scip_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-typescript"
    index.metadata.tool_info.version = "0.6.2"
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
                symbol_roles=1 if definition else 0,
            )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(
        path, repository_id="r", default_position_encoding="utf-16"
    ), "sha256:test"


def routes():
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        for path, text in FILES.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        asyncio.run(
            tool.analyze(
                "r", languages={"typescript"}, scip_indexes=[scip_index(scratch)]
            )
        )
        result, found, _, unread, _ = tool.last_facts
        names = {d.id: d.symbol.rpartition(".")[2] for d in result.definitions}
        return (
            sorted(
                (m, r.path, r.base_unknown, names.get(r.handler_id))
                for r in found
                if r.framework == "hono"
                for m in r.methods
            ),
            sorted((u.file, u.line, u.reason) for u in unread if u.kind == "route"),
        )


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class HonoOpenapiRouteTest(unittest.TestCase):
    def test_route_objects_give_method_and_path(self):
        found, unread = routes()
        self.assertEqual(
            found,
            [
                ("DELETE", "/api/users/{id}", True, "remove"),
                ("GET", "/api/users", True, "list"),
                ("GET", "/api/users/{id}", True, "show"),
            ],
        )
        self.assertIn(("src/users.ts", 8, "route_object"), unread)


if __name__ == "__main__":
    unittest.main()
