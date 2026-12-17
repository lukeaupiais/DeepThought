"""Requests sent through a repository's own client wrapper: a fetch made by
a function given fetch (``withRetries(fetch)``), a call falling back to
fetch (``(configured || fetch)(url)``), URL objects
(``new URL(path, base)``), helpers with several returns, and request
configs passed on through object spreads and rest patterns."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.values.folding import (
    ALTERNATIVES,
    Folder,
    alternatives_fold,
)
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.tree_sitter.syntax import make_parser
from typescript_ready import needs_typescript

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript")
    and importlib.util.find_spec("tree_sitter_javascript")
)


def _value(content, expression):
    content = content.encode()
    tree = make_parser("typescript", ".ts").parse(content)
    start = content.rindex(expression.encode())
    node = tree.root_node.descendant_for_byte_range(start, start + len(expression))
    while node.end_byte - node.start_byte < len(expression):
        node = node.parent
    return Folder("typescript", tree.root_node, content).evaluate(node)


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class UrlObjectTests(unittest.TestCase):
    def test_parts(self):
        source = (
            "const a = new URL('/api/items', window.location.href);\n"
            "a.search = query;\n"
            "const b = new URL('items/1', 'http://orders:8080/api/');\n"
            "x(a.pathname + a.search, a.href, b.toString(), b.pathname);\n"
        )
        self.assertEqual(
            _value(source, "a.pathname + a.search"), "/api/items?" + PLACEHOLDER
        )
        self.assertEqual(_value(source, "a.href"), "/api/items")
        self.assertEqual(
            _value(source, "b.toString()"), "http://orders:8080/api/items/1"
        )
        self.assertEqual(_value(source, "b.pathname"), "/api/items/1")
        # Not the global URL class.
        self.assertEqual(
            _value("class URL {}\nconst c = new URL('/x');\nx(c.href);\n", "c.href"),
            PLACEHOLDER,
        )


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ReturnedObjectTests(unittest.TestCase):
    def test_destructured_names(self):
        source = (
            "const { url, init: options, path = '/fallback' } = {\n"
            "  url: '/api/items',\n"
            "  init: {},\n"
            "};\n"
            "x(url, path);\n"
        )
        self.assertEqual(_value(source, "url"), "/api/items")
        self.assertEqual(_value(source, "path"), "/fallback")

    def test_an_object_a_method_returns(self):
        source = (
            "class Client {\n"
            "  base = '/api';\n"
            "  async params(path) {\n"
            "    return { url: this.base + path, method: 'GET' };\n"
            "  }\n"
            "  async send() {\n"
            "    const { url: items } = await this.params('/items');\n"
            "    const p = await this.params('/tags');\n"
            "    x(items, p.url);\n"
            "  }\n"
            "}\n"
        )
        self.assertEqual(_value(source, "items"), "/api/items")
        self.assertEqual(_value(source, "p.url"), "/api/tags")
        # A name written again is not fixed by its declaration.
        self.assertEqual(
            _value("let { url } = { url: '/a' };\nurl = other;\nx(url);\n", "url"),
            PLACEHOLDER,
        )


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ReplaceableObjectTests(unittest.TestCase):
    def test_a_function_s_own_object(self):
        source = (
            "function send() {\n"
            "  const p = { url: '/api/items', init: {} };\n"
            "  x(p.url);\n"
            "}\n"
        )
        self.assertEqual(_value(source, "p.url"), "/api/items")

    def test_hooks_may_replace_the_object(self):
        source = (
            "async function send(hooks) {\n"
            "  let p = { url: '/api/items' };\n"
            "  for (const hook of hooks) {\n"
            "    p = (await hook.pre(p)) || p;\n"
            "  }\n"
            "  x(p.url);\n"
            "}\n"
        )
        with alternatives_fold():
            # The written URL, or whatever a hook returns.
            self.assertEqual(
                _value(source, "p.url"), "/api/items" + ALTERNATIVES + PLACEHOLDER
            )
        # Without alternatives, the URL is not known.
        self.assertEqual(_value(source, "p.url"), PLACEHOLDER)
        # Any other write keeps the object unknown.
        self.assertEqual(
            _value(source.replace("|| p;", "|| other;"), "p.url"), PLACEHOLDER
        )


FILES = {
    "web/src/http.ts": (
        "import withRetries from './retry';\n"
        "async function send({ url, method = 'GET' }) {\n"
        "  const retrying = withRetries(fetch, { retries: 3 });\n"
        "  return retrying(url, { method });\n"
        "}\n"
        "async function timed({ timeout, ...rest }) {\n"
        "  return send(rest);\n"
        "}\n"
        "export class Client {\n"
        "  base(endpoint?: string, url?: string) {\n"
        "    if (url) return url;\n"
        "    return `/api/${endpoint}`;\n"
        "  }\n"
        "  request({ endpoint, url, ...config }) {\n"
        "    return timed({ ...config, url: this.base(endpoint, url), timeout: 5 });\n"
        "  }\n"
        "  get(config) {\n"
        "    return this.request({ ...config, method: 'GET' });\n"
        "  }\n"
        "  remove(id: string) {\n"
        "    return this.request({ endpoint: `items/${id}`, method: 'DELETE' });\n"
        "  }\n"
        "  list() {\n"
        "    return this.get({ endpoint: 'items' });\n"
        "  }\n"
        "}\n"
    ),
    "api/src/server.ts": (
        "import express from 'express';\n"
        "const app = express();\n"
        "app.get('/api/items', (req, res) => res.json([]));\n"
        "app.delete('/api/items/:id', (req, res) => res.end());\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class ClientWrapperTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.tool = ServiceContractTool(root)
        asyncio.run(self.tool.analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_requests_link(self):
        _, routes, requests, _, resolutions = self.tool.last_facts
        status = {r.request_id: r for r in resolutions}
        by_id = {r.id: r for r in routes}
        found = sorted(
            (
                q.method,
                q.url.replace(PLACEHOLDER, "{?}"),
                by_id[status[q.id].route_id].path if status[q.id].route_id else None,
            )
            for q in requests
        )
        self.assertEqual(
            found,
            [
                ("DELETE", "/api/items/{?}", "/api/items/{var}"),
                ("GET", "/api/items", "/api/items"),
            ],
        )
        # Calls through a wrapper of fetch carry their own client name.
        self.assertEqual({q.client for q in requests}, {"fetch-wrapper"})


FALLBACK_FILES = {
    "web/src/runtime.ts": (
        "export interface Settings { fetchApi?: typeof fetch }\n"
        "export class Api {\n"
        "  constructor(private settings: Settings) {}\n"
        "  list() {\n"
        "    return (this.settings.fetchApi || fetch)('/api/items', { method: 'GET' });\n"
        "  }\n"
        "  remove(id: string) {\n"
        "    return (this.settings.fetchApi ?? fetch)(`/api/items/${id}`, {\n"
        "      method: 'DELETE',\n"
        "    });\n"
        "  }\n"
        "}\n"
    ),
    "api/src/server.ts": FILES["api/src/server.ts"],
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class FetchFallbackTests(unittest.TestCase):
    def test_a_call_falling_back_to_fetch_is_a_fetch(self):
        # (configured || fetch)(url, init): fetch unless the code is given
        # a function to call in its place, called the same way.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FALLBACK_FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
        _, routes, requests, _, resolutions = tool.last_facts
        status = {r.request_id: r for r in resolutions}
        by_id = {r.id: r for r in routes}
        self.assertEqual(
            sorted(
                (q.method, q.client, by_id[status[q.id].route_id].path)
                for q in requests
            ),
            [
                ("DELETE", "fetch", "/api/items/{var}"),
                ("GET", "fetch", "/api/items"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
