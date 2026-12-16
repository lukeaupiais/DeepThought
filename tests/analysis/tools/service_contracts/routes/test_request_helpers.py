"""Requests sent through helpers held in a module-level object literal
(``const requests = { get: url => client.get(base + url) }``): each call
of ``requests.get(...)`` gives the request, in the helper's own module and
where the object is imported. superagent-promise wraps superagent."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_javascript"
)

FILES = {
    "web/src/agent.js": (
        "import superagentPromise from 'superagent-promise';\n"
        "import _superagent from 'superagent';\n"
        "const superagent = superagentPromise(_superagent, global.Promise);\n"
        "const API_ROOT = 'http://api:3000/api';\n"
        "export const requests = {\n"
        "  del: url => superagent.del(`${API_ROOT}${url}`),\n"
        "  get: url => superagent.get(`${API_ROOT}${url}`),\n"
        "  post(url, body) { return superagent.post(`${API_ROOT}${url}`, body); },\n"
        "};\n"
        "export const Articles = {\n"
        "  get: slug => requests.get(`/articles/${slug}`),\n"
        "  del: slug => requests.del(`/articles/${slug}`),\n"
        "  create: article => requests.post('/articles', { article }),\n"
        "};\n"
        "function other() {\n"
        "  const requests = { get: () => null };\n"
        "  return requests.get('/shadowed');\n"
        "}\n"
    ),
    # Two levels of helpers: the path a page passes reaches fetch through
    # get(path) and send({ method, path }).
    "site/api.js": (
        "const base = 'http://api:4000';\n"
        "async function send({ method, path, data }) {\n"
        "  const opts = { method, headers: {} };\n"
        "  return fetch(`${base}/${path}`, opts);\n"
        "}\n"
        "export function get(path) { return send({ method: 'GET', path }); }\n"
        "export function del(path) { return send({ method: 'DELETE', path }); }\n"
    ),
    "site/page.js": (
        "import * as api from './api.js';\n"
        "export const load = (slug) => api.get(`articles/${slug}`);\n"
        "export const remove = () => api.del('session');\n"
    ),
    # A class's request helpers held in fields as arrow functions, one
    # awaited with type arguments (``await this.send<T>(url)``, which
    # tree-sitter reads as a call of ``await this.send``).
    "client/src/client.ts": (
        "export default class Client {\n"
        "  url = 'http://api:5000';\n"
        "  getChannelRoute(id: string) { return `${this.url}/api/channels/${id}`; }\n"
        "  patchChannel = (id: string) => {\n"
        "    return this.doFetch<object>(`${this.getChannelRoute(id)}/patch`, "
        "{method: 'put'});\n"
        "  };\n"
        "  protected doFetch = async <T>(url: string, options: RequestInit): "
        "Promise<T> => {\n"
        "    const {data} = await this.doFetchWithResponse<T>(url, options);\n"
        "    return data;\n"
        "  };\n"
        "  private doFetchWithResponse = async <T>(url: string, "
        "options: RequestInit): Promise<{data: T}> => {\n"
        "    const response = await fetch(url, options);\n"
        "    return {data: await response.json()};\n"
        "  };\n"
        "}\n"
    ),
    # Options handed through a method that copies them into a new object
    # (``fetch(url, this.withHeaders(options))``), and an options object
    # bound to a name before the call passes it.
    "client/src/spread.ts": (
        "export default class Api {\n"
        "  base = 'http://api:6000';\n"
        "  withHeaders(options: RequestInit) {\n"
        "    const copied = {...options};\n"
        "    copied.headers = {accept: 'json'};\n"
        "    return {...copied, credentials: 'include'};\n"
        "  }\n"
        "  removeItem = (id: string) => this.send(`${this.base}/items/${id}`, "
        "{method: 'delete'});\n"
        "  upload = (id: string) => {\n"
        "    const request = {method: 'post', body: id};\n"
        "    return this.send(`${this.base}/files`, request);\n"
        "  };\n"
        "  list = () => this.send(`${this.base}/items`, {});\n"
        "  patchItem = (id: string) => this.fresh(`${this.base}/items/${id}`, "
        "{method: 'patch'});\n"
        "  private fresh = (url: string, options: RequestInit) => "
        "fetch(url, {...options, cache: 'no-store'});\n"
        "  private send = async (url: string, options: RequestInit) => {\n"
        "    const response = await fetch(url, this.withHeaders(options));\n"
        "    return response.json();\n"
        "  };\n"
        "}\n"
    ),
    "web/src/tags.js": (
        "import { requests as r } from './agent';\n"
        "export const tags = () => r.get('/tags');\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class ObjectMemberHelperTests(unittest.TestCase):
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

    def test_requests(self):
        _, _, requests, _, _ = self.tool.last_facts
        found = sorted(
            {
                (q.client, q.method, q.url.replace(PLACEHOLDER, "{?}"))
                for q in requests
                if q.client == "superagent"
            }
        )
        self.assertEqual(
            found,
            [
                # superagent names DELETE ``del``.
                ("superagent", "DELETE", "http://api:3000/api/articles/{?}"),
                ("superagent", "GET", "http://api:3000/api/articles/{?}"),
                # Imported under another name.
                ("superagent", "GET", "http://api:3000/api/tags"),
                # A method of the object literal.
                ("superagent", "POST", "http://api:3000/api/articles"),
            ],
        )

    def test_requests_through_two_levels_of_helpers(self):
        _, _, requests, _, _ = self.tool.last_facts
        found = sorted(
            (q.method, q.url.replace(PLACEHOLDER, "{?}"), q.argument_from)
            for q in requests
            if q.client == "fetch" and q.file.startswith("site/")
        )
        self.assertEqual(
            found,
            [
                ("DELETE", "http://api:4000/session", ("site/page.js:3",)),
                ("GET", "http://api:4000/articles/{?}", ("site/page.js:2",)),
            ],
        )

    def test_requests_through_class_field_helpers(self):
        _, _, requests, _, _ = self.tool.last_facts
        found = sorted(
            (q.method, q.url.replace(PLACEHOLDER, "{?}"), q.argument_from)
            for q in requests
            if q.client == "fetch" and q.file == "client/src/client.ts"
        )
        self.assertEqual(
            found,
            [
                (
                    "PUT",
                    "http://api:5000/api/channels/{?}/patch",
                    ("client/src/client.ts:5",),
                )
            ],
        )

    def test_methods_through_copied_options(self):
        _, _, requests, _, _ = self.tool.last_facts
        found = sorted(
            (q.method, q.url.replace(PLACEHOLDER, "{?}"))
            for q in requests
            if q.client == "fetch" and q.file == "client/src/spread.ts"
        )
        self.assertEqual(
            found,
            [
                ("DELETE", "http://api:6000/items/{?}"),
                # The options passed set no method.
                ("GET", "http://api:6000/items"),
                # Options spread into the literal fetch gets.
                ("PATCH", "http://api:6000/items/{?}"),
                ("POST", "http://api:6000/files"),
            ],
        )

    def test_calls_are_named(self):
        _, _, requests, _, _ = self.tool.last_facts
        calls = {
            q.url.replace(PLACEHOLDER, "{?}"): q.argument_from
            for q in requests
            if q.method == "GET" and q.client == "superagent"
        }
        self.assertEqual(
            calls["http://api:3000/api/articles/{?}"], ("web/src/agent.js:11",)
        )
        self.assertEqual(calls["http://api:3000/api/tags"], ("web/src/tags.js:2",))


if __name__ == "__main__":
    unittest.main()
