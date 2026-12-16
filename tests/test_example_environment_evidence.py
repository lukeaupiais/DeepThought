"""A request whose URL holds a value only an example dotenv file sets
(``.env.example``) names that file and variable and takes the example
environment rule, keeping its own rule as ``site_rule``; a value a dotenv
file in use sets is named without changing the rule."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    # A deployment that leaves the variable unset: the example file gives it.
    "compose.yml": "services:\n  web:\n    build: ./web\n",
    "web/package.json": "{}",
    "web/.env.example": "VITE_API_URL=http://localhost:3000/api\n",
    "web/src/load.ts": (
        "export const items = () => fetch(`${import.meta.env.VITE_API_URL}/items`);\n"
    ),
    # An exported client whose base the importing module uses.
    "web/src/client.ts": (
        "import axios from 'axios';\n"
        "export default axios.create({ baseURL: import.meta.env.VITE_API_URL });\n"
    ),
    "web/src/users.ts": (
        "import client from './client';\n"
        "export const users = () => client.get('/users/me');\n"
    ),
    "admin/package.json": "{}",
    "admin/.env": "API=http://localhost:3000/api\n",
    "admin/.env.example": "API=http://example:1/api\n",
    "admin/src/load.ts": (
        "export const load = () => fetch(`${process.env.API}/items`);\n"
    ),
    "server/package.json": "{}",
    "server/src/app.ts": (
        "import express from 'express';\n"
        "const app = express();\n"
        "app.get('/api/items', (req, res) => res.json([]));\n"
        "app.get('/api/users/me', (req, res) => res.json({}));\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class ExampleEnvironmentEvidenceTests(unittest.TestCase):
    def test_example_values_are_labelled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        edges = sorted(
            (
                r.properties["request"],
                r.properties["rule_id"],
                r.properties.get("site_rule"),
                tuple(r.properties.get("environment_from", ())),
            )
            for r in output.relationships
            if r.type == "REQUESTS"
        )
        example = ("web/.env.example VITE_API_URL",)
        self.assertEqual(
            edges,
            [
                (
                    "GET http://localhost:3000/api/items",
                    "service-contracts.example-environment-value",
                    "service-contracts.http-path",
                    example,
                ),
                (
                    "GET http://localhost:3000/api/items",
                    "service-contracts.http-path",
                    None,
                    ("admin/.env API",),
                ),
                (
                    "GET http://localhost:3000/api/users/me",
                    "service-contracts.example-environment-value",
                    "service-contracts.http-path",
                    example,
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
