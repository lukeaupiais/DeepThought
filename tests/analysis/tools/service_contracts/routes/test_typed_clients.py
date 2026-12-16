"""HTTP client calls on client objects made elsewhere (a parameter, an
imported instance), identified by the request method the SCIP index
resolves the called name to."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_python")
    and importlib.util.find_spec("tree_sitter_javascript")
)

FILES = {
    "app/__init__.py": "",
    "app/sync.py": """import httpx

async def push(client: httpx.AsyncClient, cache):
    await client.post("/v1/items", json={})
    cache.get("/not-a-request")
""",
    "web/api.js": """export function load(http, store) {
  http.get("/api/orders")
  store.get("/not-a-request")
}
""",
    # An openapi-fetch client a factory of another package makes.
    "web/me.js": """import { api } from "./client"
export const me = () => api.GET("/v1/users/{id}", { params: { path: { id: 1 } } })
""",
    # PocketBase's SDK client: send(path, options), GET without a method.
    "web/info.js": """import { pb } from "./api"
export const info = () => pb.send("/api/app/info", {})
export const save = (body) => pb.send("/api/app/settings", { method: "PATCH", body })
""",
}

HTTPX = "scip-python python httpx 0.27.0 `httpx._client`/AsyncClient#post()."
# What scip-typescript writes for a method axios declares on its class.
AXIOS = "scip-typescript npm axios 1.20.0 `index.d.ts`/Axios#get()."
OPENAPI_FETCH = "scip-typescript npm openapi-fetch 0.13.4 dist/`index.d.ts`/Client#GET."
POCKETBASE = (
    "scip-typescript npm pocketbase 0.26.2 dist/`pocketbase.es.d.mts`/Client#send()."
)

# (0-based line, name, nth occurrence on the line, symbol)
OCCURRENCES = {
    "python": {"app/sync.py": [(3, "post", 0, HTTPX)], "app/__init__.py": []},
    "javascript": {
        "web/api.js": [(1, "get", 0, AXIOS)],
        "web/me.js": [(1, "GET", 0, OPENAPI_FETCH)],
        "web/info.js": [(1, "send", 0, POCKETBASE), (2, "send", 0, POCKETBASE)],
    },
}


def scip_index(directory, language):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = (
        "scip-python" if language == "python" else "scip-typescript"
    )
    index.metadata.tool_info.version = "0.6.8" if language == "python" else "0.6.2"
    for path, found in OCCURRENCES[language].items():
        document = index.documents.add(relative_path=path)
        lines = FILES[path].split("\n")
        for line, name, nth, symbol in found:
            column = -1
            for _ in range(nth + 1):
                column = lines[line].index(name, column + 1)
            document.occurrences.add(
                symbol=symbol, range=[line, column, column + len(name)]
            )
    path = Path(directory) / f"{language}.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(
        path, repository_id="r", default_position_encoding="utf-8"
    ), "sha256:test"


def requests(indexed):
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        for path, text in FILES.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        indexes = (
            [scip_index(scratch, "python"), scip_index(scratch, "javascript")]
            if indexed
            else []
        )
        asyncio.run(
            tool.analyze("r", languages={"python", "javascript"}, scip_indexes=indexes)
        )
        _, _, found, _, _ = tool.last_facts
        return sorted((r.file, r.method, r.url, r.client) for r in found)


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class TypedClientTest(unittest.TestCase):
    def test_client_objects_are_known_by_the_method_the_index_resolves(self):
        self.assertEqual(
            requests(indexed=True),
            [
                ("app/sync.py", "POST", "/v1/items", "httpx"),
                ("web/api.js", "GET", "/api/orders", "axios"),
                ("web/info.js", "GET", "/api/app/info", "pocketbase"),
                ("web/info.js", "PATCH", "/api/app/settings", "pocketbase"),
                ("web/me.js", "GET", "/v1/users/\x00", "openapi-fetch"),
            ],
        )

    def test_without_an_index_none_are_read(self):
        self.assertEqual(requests(indexed=False), [])


if __name__ == "__main__":
    unittest.main()
