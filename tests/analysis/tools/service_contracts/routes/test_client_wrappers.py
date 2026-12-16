"""Requests a browser's own HTTP client wrapper sends: the URL and method
are folded through the wrapper's own code to the calls that give them.

- A base URL the constructor sets once (``this.baseUrl = options.baseUrl
  || "/api"``), for a class only its own module constructs.
- A transport called through a wrapper call or a conditional
  (``(again ? retry(send) : send)(url, init)``).
- Options normalised in the body (``opts = opts || {}``) and handed on
  without some keys (``const { headers, ...rest } = opts``).
- Methods written as class fields holding a function (``post = (path) =>
  ...``), called on an instance from another module (through the index).
"""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

CLIENT = """import retry from 'fetch-retry'
class Client {
  baseUrl: string
  constructor(options: { baseUrl?: string } = {}) {
    this.baseUrl = options.baseUrl || '/api'
  }
  async request(path: string, method: string, again = true) {
    const send: typeof fetch = (input, init) => fetch(input, init)
    const response = await (again ? retry(send) : send)(this.baseUrl + path, { method })
    return response.json()
  }
  listOrders() {
    return this.request('/orders', 'GET')
  }
  removeOrder(id: string) {
    return this.request(`/orders/${id}`, 'DELETE')
  }
}
export const client = new Client()
"""

# The same client built with a base the module passes in, and by another
# module: the base is not known.
EXPORTED = CLIENT.replace("class Client", "export class Client").replace(
    "new Client()", "new Client({ baseUrl: '/v2' })"
)

HELPER = """export async function fetchURL(url, opts) {
  opts = opts || {}
  opts.headers = opts.headers || {}
  const { headers, ...rest } = opts
  return fetch(`/api${url}`, { headers: { accept: 'json', ...headers }, ...rest })
}
export function saveUser(id) {
  return fetchURL(`/users/${id}`, { method: 'PUT', headers: { x: '1' } })
}
export function users() {
  return fetchURL('/users')
}
export function dropUser(id) {
  return fetchURL(`/users/${id}`, { headers: {}, method: 'DELETE' })
}
"""


def analyze(files, languages=None, scip_indexes=()):
    with tempfile.TemporaryDirectory() as directory:
        for path, text in files.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        asyncio.run(
            tool.analyze("r", languages=languages, scip_indexes=list(scip_indexes))
        )
        _, _, found, _, _ = tool.last_facts
        return sorted(
            (q.file, q.line, q.method, q.url.replace(PLACEHOLDER, "{?}")) for q in found
        )


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class ClientWrapperTest(unittest.TestCase):
    maxDiff = None

    def test_constructor_base_and_retry_wrapper(self):
        found = analyze(
            {"web/package.json": '{"name": "web"}', "web/client.ts": CLIENT}
        )
        self.assertIn(("web/client.ts", 8, "GET", "/api/orders"), found)
        self.assertIn(("web/client.ts", 8, "DELETE", "/api/orders/{?}"), found)

    def test_base_of_an_exported_class_is_not_known(self):
        found = analyze(
            {"web/package.json": '{"name": "web"}', "web/client.ts": EXPORTED}
        )
        self.assertNotIn(("web/client.ts", 8, "GET", "/api/orders"), found)
        self.assertNotIn(("web/client.ts", 8, "GET", "/v2/orders"), found)

    def test_options_filled_in_and_spread_without_some_keys(self):
        found = analyze({"web/package.json": '{"name": "web"}', "web/api.js": HELPER})
        self.assertEqual(
            [f for f in found if f[0] == "web/api.js"],
            [
                ("web/api.js", 5, "DELETE", "/api/users/{?}"),
                ("web/api.js", 5, "GET", "/api/users"),
                ("web/api.js", 5, "PUT", "/api/users/{?}"),
            ],
        )

    def test_a_key_the_helper_writes_is_not_the_callers(self):
        written = HELPER.replace(
            "opts.headers = opts.headers || {}", "opts.method = 'POST'"
        )
        found = analyze({"web/package.json": '{"name": "web"}', "web/api.js": written})
        self.assertNotIn(("web/api.js", 5, "PUT", "/api/users/{?}"), found)


REEXPORTED = {
    "api/package.json": '{"name": "api"}',
    "api/routes/users/users.js": """import { Router } from 'express'
const router = Router()
router.get('/list', (req, res) => res.json([]))
export default router
""",
    "api/routes/users/index.js": "export { default } from './users'\n",
    "api/routes/index.js": "export { default as users } from './users'\n",
    "api/app.js": """import express from 'express'
import users from './routes/users'
import { users as again } from './routes'
const app = express()
app.use('/api/users', users)
app.use('/v2/users', again)
""",
}


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class ReexportedRouterTest(unittest.TestCase):
    def test_a_router_mounted_through_a_re_export(self):
        with tempfile.TemporaryDirectory() as directory:
            for path, text in REEXPORTED.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(text)
            tool = ServiceContractTool(Path(directory))
            asyncio.run(tool.analyze("r"))
            _, routes, _, _, _ = tool.last_facts
        self.assertEqual(
            sorted(r.path for r in routes), ["/api/users/list", "/v2/users/list"]
        )


FIELD_CLIENT = """class ApiClient {
  baseUrl = '/api'
  fetch = async (path: string, method: string) => {
    const response = await fetch(this.baseUrl + path, { method })
    return response.json()
  }
  post = (path: string, data?: unknown) => this.fetch(path, 'POST')
}
export const client = new ApiClient()
"""

FIELD_CALLER = """import { client } from './client'
export function update() {
  return client.post('/documents.update', {})
}
"""

OWN = "scip-typescript npm r 1.0.0 "
POST = OWN + "`client.ts`/ApiClient#post."
DEFINITION = 1
FIELD_FILES = {"client.ts": FIELD_CLIENT, "caller.ts": FIELD_CALLER}
FIELD_OCCURRENCES = {
    "client.ts": [(6, "post", 0, POST, DEFINITION)],
    "caller.ts": [(2, "post", 0, POST, 0)],
}


def scip_index(directory, files, occurrences):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-typescript"
    index.metadata.tool_info.version = "0.6.2"
    for path, found in occurrences.items():
        document = index.documents.add(relative_path=path)
        lines = files[path].split("\n")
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


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class FieldMethodTest(unittest.TestCase):
    def test_a_field_holding_a_function_is_called_as_a_method(self):
        with tempfile.TemporaryDirectory() as scratch:
            index = scip_index(scratch, FIELD_FILES, FIELD_OCCURRENCES)
            found = analyze(FIELD_FILES, {"typescript"}, [index])
        self.assertIn(("client.ts", 4, "POST", "/api/documents.update"), found)


CONTEXT_FILES = {
    "contexts/auth.tsx": """import { createContext, useCallback, useContext } from 'react'
export type AuthValue = {
  apiCall: (url: string, options?: RequestInit) => Promise<unknown>
}
export const AuthContext = createContext<AuthValue>({ apiCall: async () => undefined })
export const useAuth = () => useContext(AuthContext)
export function useProvided(token: string): AuthValue {
  const apiCall = useCallback(async (url: string, options: RequestInit = {}) => {
    const response = await fetch(`/api${url}`, { ...options, headers: { token } })
    return response.json()
  }, [token])
  return { apiCall }
}
""",
    "pages/save.ts": """import { useAuth } from '../contexts/auth'
export function useSave() {
  const { apiCall } = useAuth()
  return () => apiCall('/organization', { method: 'PUT' })
}
""",
}
MEMBER = (
    "scip-typescript npm r 1.0.0 contexts/`auth.tsx`/AuthValue#typeLiteral0:apiCall."
)
CONTEXT_OCCURRENCES = {
    "contexts/auth.tsx": [
        (2, "apiCall", 0, MEMBER, DEFINITION),
        (4, "apiCall", 0, MEMBER, 0),
        (7, "apiCall", 0, "local 1", DEFINITION),
        (11, "apiCall", 0, MEMBER, 0),
        (11, "apiCall", 0, "local 1", 0),
    ],
    "pages/save.ts": [
        (2, "apiCall", 0, "local 2", DEFINITION),
        (2, "apiCall", 0, MEMBER, 0),
        (3, "apiCall", 0, "local 2", 0),
    ],
}


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class ProvidedFunctionTest(unittest.TestCase):
    def test_a_function_a_hook_makes_and_hands_out(self):
        # The function is made inside a function, wrapped by a callback
        # wrapper, and handed out as an object's property; the page calls
        # the property it reads back.
        with tempfile.TemporaryDirectory() as scratch:
            index = scip_index(scratch, CONTEXT_FILES, CONTEXT_OCCURRENCES)
            found = analyze(CONTEXT_FILES, {"typescript"}, [index])
        self.assertIn(("contexts/auth.tsx", 9, "PUT", "/api/organization"), found)


HOOK_FILES = {
    "hooks/useApi.ts": """export function useApi() {
  const getUrl = (url: string) => `/api${url}`
  return {
    get: async (url: string, query = '') => fetch(query ? `${getUrl(url)}?${query}` : getUrl(url)),
    post: async (url: string, body: object) => fetch(getUrl(url), { method: 'POST', body: JSON.stringify(body) }),
  }
}
""",
    "hooks/useSegments.ts": """import { useApi } from './useApi'
export function useSegments(id: string) {
  const { get, post } = useApi()
  return {
    list: () => get(`/websites/${id}/segments`),
    add: (data: object) => post(`/websites/${id}/segments`, data),
  }
}
""",
}
GET = "scip-typescript npm r 1.0.0 hooks/`useApi.ts`/get0:"
POST = "scip-typescript npm r 1.0.0 hooks/`useApi.ts`/post0:"
HOOK_OCCURRENCES = {
    "hooks/useApi.ts": [
        (1, "getUrl", 0, "local 1", DEFINITION),
        (3, "get", 0, GET, DEFINITION),
        (3, "getUrl", 0, "local 1", 0),
        (3, "getUrl", 1, "local 1", 0),
        (4, "post", 0, POST, DEFINITION),
        (4, "getUrl", 0, "local 1", 0),
    ],
    "hooks/useSegments.ts": [
        (2, "get", 0, "local 2", DEFINITION),
        (2, "get", 0, GET, 0),
        (2, "post", 0, "local 3", DEFINITION),
        (2, "post", 0, POST, 0),
        (4, "get", 0, "local 2", 0),
        (5, "post", 0, "local 3", 0),
    ],
}


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class ReturnedClientTest(unittest.TestCase):
    def test_methods_of_an_object_a_hook_returns(self):
        # The hook returns an object literal whose members send the
        # requests through a URL helper the hook declares; the caller
        # destructures the members and calls them. The query the read
        # adds only when given one leaves the path the same.
        with tempfile.TemporaryDirectory() as scratch:
            index = scip_index(scratch, HOOK_FILES, HOOK_OCCURRENCES)
            found = analyze(HOOK_FILES, {"typescript"}, [index])
        self.assertIn(
            ("hooks/useApi.ts", 4, "GET", "/api/websites/{?}/segments"), found
        )
        self.assertIn(
            ("hooks/useApi.ts", 5, "POST", "/api/websites/{?}/segments"), found
        )


if __name__ == "__main__":
    unittest.main()
