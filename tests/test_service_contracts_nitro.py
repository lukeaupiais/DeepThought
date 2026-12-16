"""Nitro (Nuxt server) routes from the file system, and the requests ofetch
($fetch, useFetch) sends to them."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.adapters.frameworks.nitro.service_contracts import (
    nitro_projects,
    route_of,
)

from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "web/nuxt.config.ts": "export default defineNuxtConfig({})\n",
    "web/server/api/todos/index.get.ts": "export default defineEventHandler(() => [])\n",
    "web/server/api/todos/index.post.ts": "export default defineEventHandler(() => 1)\n",
    "web/server/api/todos/[id].delete.ts": "export default defineEventHandler(() => 1)\n",
    "web/server/api/files/[...path].ts": "export default defineEventHandler(() => 1)\n",
    "web/server/routes/sitemap.xml.ts": "export default defineEventHandler(() => '')\n",
    "web/server/middleware/log.ts": "export default defineEventHandler(() => {})\n",
    "web/app/todos.ts": """export async function load(id: number) {
  await $fetch('/api/todos', { method: 'POST', body: {} })
  await $fetch(`/api/todos/${id}`, { method: 'DELETE' })
  const { data } = await useFetch('/api/todos')
  return $fetch('/todos', { baseURL: '/api' })
}
""",
    "edge/nitro.config.ts": "export default defineNitroConfig({ srcDir: 'server', apiBaseURL: '/v2' })\n",
    "edge/server/api/ping.ts": "export default eventHandler(() => 'pong')\n",
}


class RouteOfTest(unittest.TestCase):
    def test_file_paths_are_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            for path, text in FILES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(text)
            projects = nitro_projects(Path(directory), list(FILES))
        self.assertEqual(projects, {"web/server": "/api", "edge/server": "/v2"})
        self.assertEqual(
            {f: route_of(f, projects) for f in FILES if route_of(f, projects)},
            {
                "web/server/api/todos/index.get.ts": (("GET",), "/api/todos"),
                "web/server/api/todos/index.post.ts": (("POST",), "/api/todos"),
                "web/server/api/todos/[id].delete.ts": (("DELETE",), "/api/todos/{id}"),
                "web/server/api/files/[...path].ts": (("*",), "/api/files/{*path}"),
                "web/server/routes/sitemap.xml.ts": (("*",), "/sitemap.xml"),
                "edge/server/api/ping.ts": (("*",), "/v2/ping"),
            },
        )


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class OfetchRequestTest(unittest.TestCase):
    def test_requests_reach_their_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            for path, text in FILES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(text)
            output = asyncio.run(
                ServiceContractTool(Path(directory)).analyze("r", scip_indexes=[])
            )
        linked = sorted(
            (
                r.properties["request"],
                r.target_match["qualified_name"].split("::")[1],
            )
            for r in output.relationships
            if r.type == "REQUESTS" and "http-route" in r.target_match["qualified_name"]
        )
        self.assertEqual(
            linked,
            [
                ("DELETE /api/todos/{?}", "web/server/api/todos/[id].delete.ts"),
                ("GET /api/todos", "web/server/api/todos/index.get.ts"),
                ("GET /api/todos", "web/server/api/todos/index.get.ts"),
                ("POST /api/todos", "web/server/api/todos/index.post.ts"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
