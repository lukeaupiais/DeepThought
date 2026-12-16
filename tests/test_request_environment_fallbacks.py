"""A request URL built from an environment variable read with a fallback
(``import.meta.env.VITE_API_URL || "/api"``) takes the fallback where no
deployment sets the variable, as messaging destinations do."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "web/package.json": "{}",
    "web/src/api.ts": (
        "import axios from 'axios';\n"
        "const api = axios.create({ baseURL: import.meta.env.VITE_API_URL || '/api' });\n"
        "export const items = () => api.get('/items');\n"
        "export const raw = () => api.get(`${import.meta.env.VITE_RAW}/raw`);\n"
    ),
    # An instance exported from its own module, used in another.
    "web/src/client.ts": (
        "import axios from 'axios';\n"
        "export default axios.create({ baseURL: import.meta.env.VITE_API_URL || '/api' });\n"
    ),
    "web/src/users.ts": (
        "import client from './client';\n"
        "export const users = () => client.get('/users/me');\n"
    ),
    # The read kept in a configuration object, the fallback given where
    # the object's member is read.
    "web/src/env.ts": "export const ENV = { API: import.meta.env.VITE_API_URL };\n",
    "web/src/orders.ts": (
        "import axios from 'axios';\n"
        "import { ENV } from './env';\n"
        "const api = axios.create({ baseURL: ENV.API || '/api' });\n"
        "export const orders = () => api.get('/orders');\n"
    ),
    "server/package.json": "{}",
    "server/src/app.ts": (
        "import express from 'express';\n"
        "const app = express();\n"
        "app.get('/api/items', (req, res) => res.json([]));\n"
        "app.get('/api/users/me', (req, res) => res.json({}));\n"
        "app.get('/api/orders', (req, res) => res.json([]));\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class RequestEnvironmentFallbackTests(unittest.TestCase):
    def test_fallback_base_links_the_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
            _, routes, requests, _, resolutions = tool.last_facts
        found = sorted(
            (q.file, q.line, q.url.replace(PLACEHOLDER, "{?}")) for q in requests
        )
        # A read without a fallback stays unknown.
        self.assertEqual(
            found,
            [
                ("web/src/api.ts", 3, "/api/items"),
                ("web/src/api.ts", 4, "/api/{?}/raw"),
                ("web/src/orders.ts", 4, "/api/orders"),
                ("web/src/users.ts", 2, "/api/users/me"),
            ],
        )
        status = {r.request_id: r for r in resolutions}
        linked = sorted(
            (q.file, q.line, status[q.id].rule_id)
            for q in requests
            if status[q.id].route_id
        )
        self.assertEqual(
            linked,
            [
                ("web/src/api.ts", 3, "service-contracts.http-path"),
                ("web/src/orders.ts", 4, "service-contracts.http-path"),
                ("web/src/users.ts", 2, "service-contracts.http-path"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
