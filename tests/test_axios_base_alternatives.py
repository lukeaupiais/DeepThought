"""An axios instance whose base URL reads a variable a dotenv file sets,
with a fallback in the code, where no deployment runs the code: the base
is each of the two texts, so each request is one per base (the fallback
one linking to the server's route)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.routes.web import axios_url
from deepthought.analysis.tools.service_contracts.values.folding import ALTERNATIVES
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "web/package.json": "{}",
    "web/.env.production": "VITE_API_URL=https://api.example.com\n",
    "web/src/api.ts": (
        "import axios from 'axios';\n"
        "const api = axios.create({ baseURL: import.meta.env.VITE_API_URL || '/api' });\n"
        "export const items = () => api.get('/items');\n"
    ),
    "server/package.json": "{}",
    "server/src/app.ts": (
        "import express from 'express';\n"
        "const app = express();\n"
        "app.get('/api/items', (req, res) => res.json([]));\n"
    ),
}


class AxiosUrlTests(unittest.TestCase):
    def test_each_base_and_url(self):
        self.assertEqual(
            axios_url(f"/api{ALTERNATIVES}http://h/v1/", f"/a{ALTERNATIVES}//cdn/x"),
            ALTERNATIVES.join(["/api/a", "http://cdn/x", "http://h/v1/a"]),
        )
        self.assertEqual(axios_url("/api", "/a"), "/api/a")


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class AxiosBaseAlternativeTests(unittest.TestCase):
    def test_each_base_is_a_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
            _, _, requests, _, resolutions = tool.last_facts
        status = {r.request_id: r for r in resolutions}
        self.assertEqual(
            sorted((q.url, status[q.id].status) for q in requests),
            [
                ("/api/items", "linked"),
                ("https://api.example.com/items", "unresolved"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
