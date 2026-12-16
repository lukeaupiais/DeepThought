"""Routes a router class of the code registers for its callers: a computed
method call on a router held in an instance field (``this.app[verb](path,
handler)``), its method and path folded through the class's own methods
and the calls of them, including calls whose method a value chooses on an
instance of the class (``this.router[verb](...)``)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.values.folding import (
    ITEMS,
    Folder,
    lists_fold,
)
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.tree_sitter.syntax import make_parser
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "src/router.ts": """import { Hono } from 'hono'
export class Router {
  protected inner: Hono
  constructor(readonly base: string) {
    this.inner = new Hono()
  }
  protected method(method: string, subpath: string, ...action: any[]) {
    const path = `/${subpath}`.replace('//', '/')
    ;(this.inner[method.toLowerCase() as 'get'] as any)(path, ...action)
    return this
  }
  get(subpath: string, ...action: any[]) { return this.method('GET', subpath, ...action) }
  post(subpath: string, ...action: any[]) { return this.method('POST', subpath, ...action) }
  use(child: Router) {
    this.inner.route(child.base, child.inner)
    return this
  }
}
""",
    "src/api.ts": """import { Router } from './router'
export class APIClass {
  router: Router
  constructor(path: string) {
    this.router = new Router(path)
  }
  private method(method: string, subpath: string, action: any) {
    this.addRoute([subpath], {}, { [method.toLowerCase()]: { action } } as any)
  }
  addRoute(subpaths: any, options: any, endpoints?: Record<string, any>) {
    if (endpoints === undefined) {
      endpoints = options
      options = {}
    }
    const operations = endpoints
    if (!Array.isArray(subpaths)) {
      subpaths = [subpaths]
    }
    subpaths.forEach((route) => {
      Object.keys(operations).forEach((verb) => {
        this.router[verb.toLowerCase() as 'get' | 'post'](`/${route}`.replaceAll('//', '/'), operations[verb].action)
      })
    })
  }
  get(subpath: string, action: any) { return this.method('GET', subpath, action) }
  post(subpath: string, action: any) { return this.method('POST', subpath, action) }
}
export const v1 = new APIClass('/v1')
""",
    "src/channels.ts": """import { v1 } from './api'
v1.post('channels.create', create)
v1.get('channels.list', list)
function create(c) {}
function list(c) {}
""",
}

HONO = "scip-typescript npm hono 4.6.0 dist/types/"
NEW = HONO + "`hono.d.ts`/Hono#`<constructor>`()."
ROUTE = HONO + "`hono-base.d.ts`/Hono#route()."
OWN = "scip-typescript npm r 1.0.0 src/"
ROUTER = OWN + "`router.ts`/Router#"
API = OWN + "`api.ts`/APIClass#"
DEFINITION = 1

# (0-based line, name, nth occurrence on the line, symbol, roles)
OCCURRENCES = {
    "src/router.ts": [
        (1, "Router", 0, ROUTER, DEFINITION),
        (2, "inner", 0, ROUTER + "inner.", DEFINITION),
        (4, "inner", 0, ROUTER + "inner.", 0),
        (4, "Hono", 0, NEW, 0),
        (6, "method", 0, ROUTER + "method().", DEFINITION),
        (8, "inner", 0, ROUTER + "inner.", 0),
        (11, "get", 0, ROUTER + "get().", DEFINITION),
        (11, "method", 0, ROUTER + "method().", 0),
        (12, "post", 0, ROUTER + "post().", DEFINITION),
        (12, "method", 0, ROUTER + "method().", 0),
        (14, "inner", 0, ROUTER + "inner.", 0),
        (14, "route", 0, ROUTE, 0),
    ],
    "src/api.ts": [
        (0, "Router", 0, ROUTER, 0),
        (1, "APIClass", 0, API, DEFINITION),
        (2, "router", 0, API + "router.", DEFINITION),
        (2, "Router", 0, ROUTER, 0),
        (4, "router", 0, API + "router.", 0),
        (4, "Router", 0, ROUTER, 0),
        (6, "method", 0, API + "method().", DEFINITION),
        (7, "addRoute", 0, API + "addRoute().", 0),
        (9, "addRoute", 0, API + "addRoute().", DEFINITION),
        (20, "router", 0, API + "router.", 0),
        (24, "get", 0, API + "get().", DEFINITION),
        (24, "method", 0, API + "method().", 0),
        (25, "post", 0, API + "post().", DEFINITION),
        (25, "method", 0, API + "method().", 0),
        (27, "APIClass", 0, API, 0),
    ],
    "src/channels.ts": [
        (1, "post", 0, API + "post().", 0),
        (2, "get", 0, API + "get().", 0),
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
        for line, name, nth, symbol, roles in found:
            column = -1
            for _ in range(nth + 1):
                column = lines[line].index(name, column + 1)
            document.occurrences.add(
                symbol=symbol,
                range=[line, column, column + len(name)],
                symbol_roles=roles,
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
        _, found, _, _, _ = tool.last_facts
        return sorted(
            (r.file, r.line, m, r.path, r.base_unknown)
            for r in found
            for m in r.methods
        )


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class RouterClassRouteTest(unittest.TestCase):
    def test_routes_of_each_call(self):
        # Each call of the API class gives its route: the method its own
        # method name chooses, the path it passes. The router is a field
        # its class mounts under each instance's base, which is not read.
        self.assertEqual(
            routes(),
            [
                ("src/router.ts", 9, "GET", "/channels.list", True),
                ("src/router.ts", 9, "POST", "/channels.create", True),
            ],
        )


def _value(content, expression, lists=False):
    content = content.encode()
    tree = make_parser("typescript", ".ts").parse(content)
    start = content.rindex(expression.encode())
    node = tree.root_node.descendant_for_byte_range(start, start + len(expression))
    while node.end_byte - node.start_byte < len(expression):
        node = node.parent
    folder = Folder("typescript", tree.root_node, content)
    if not lists:
        return folder.evaluate(node)
    with lists_fold():
        return folder.evaluate(node)


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
class FoldingTest(unittest.TestCase):
    def test_string_replacements(self):
        self.assertEqual(
            _value("'//a//b'.replace('//', '/')", "'//a//b'.replace('//', '/')"),
            "/a//b",
        )
        self.assertEqual(
            _value("'//a//b'.replaceAll('//', '/')", "'//a//b'.replaceAll('//', '/')"),
            "/a/b",
        )
        # Unknown text may hold the pattern.
        self.assertEqual(
            _value("`/${p}`.replace('//', '/')", "`/${p}`.replace('//', '/')"),
            PLACEHOLDER,
        )

    def test_regex_replacements(self):
        # A JavaScript regex literal: the first match, or every one with g.
        self.assertEqual(
            _value("'//a//b'.replace(/\\/+/, '/')", "'//a//b'.replace(/\\/+/, '/')"),
            "/a//b",
        )
        self.assertEqual(
            _value("'//a//b'.replace(/\\/+/g, '/')", "'//a//b'.replace(/\\/+/g, '/')"),
            "/a/b",
        )
        self.assertEqual(
            _value("'/A/b'.replace(/a/i, 'c')", "'/A/b'.replace(/a/i, 'c')"), "/c/b"
        )
        # \d is ASCII in JavaScript: a non-ASCII digit stays.
        self.assertEqual(
            _value(
                "'\u0663/1'.replace(/\\d/g, 'n')", "'\u0663/1'.replace(/\\d/g, 'n')"
            ),
            "\u0663/n",
        )
        # replaceAll without g throws; $ patterns and named groups are not
        # read.
        for written in (
            "'//a'.replaceAll(/\\/+/, '/')",
            "'//a'.replace(/(\\/+)/, '$1')",
            "'//a'.replace(/(?<s>\\/+)/, '/')",
            "'a b'.replace(/\\s/, '-')",
        ):
            self.assertIn(_value(written, written), (None, PLACEHOLDER))

    def test_object_keys(self):
        self.assertEqual(
            _value(
                "const o = { get: 1, 'post': 2 }\nObject.keys(o)",
                "Object.keys(o)",
                True,
            ),
            ITEMS.join(["get", "post"]),
        )
        self.assertEqual(
            _value(
                "const k = 'put'\nconst o = { [k]: 1 }\nObject.keys(o)",
                "Object.keys(o)",
                True,
            ),
            "put",
        )
        # A key not known: the object may hold any key.
        self.assertEqual(
            _value("const o = { [k]: 1 }\nObject.keys(o)", "Object.keys(o)", True),
            PLACEHOLDER,
        )


if __name__ == "__main__":
    unittest.main()
