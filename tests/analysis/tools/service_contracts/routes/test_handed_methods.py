"""Requests sent through a helper that is handed the client method to call
(``request.safe(api.post, url, data)`` whose body calls ``call(url,
data)``): the call of the helper is read as the handed method called with
what the helper passes it, and the address folds through callers as
usual."""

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

CLIENT = """
import axios from "axios";

const api = axios.create({ baseURL: "/api" });

const request = {
  async safe(call, url, data) {
    try {
      return await call(url, data);
    } catch (e) {
      return null;
    }
  },
};

function send(call, url) {
  return call(url).then((r) => r.data);
}

export function saveItem(id, body) {
  return request.safe(api.put, `/items/${id}`, body);
}

export function addItem(body) {
  return request.safe(api.post, "/items", body);
}

function remove(url) {
  return request.safe(api.delete, url, undefined);
}

export const removeItem = (id) => remove(`/items/${id}`);

export const listItems = () => send(api.get, "/items");

// The helper calls something else than the function it is handed.
const other = {
  run(call, url) {
    return fetch(url);
  },
};
export const ignored = () => other.run(api.patch, "/items");
"""

SERVER = """
const express = require("express");
const app = express();
app.get("/api/items", (req, res) => res.json([]));
app.post("/api/items", (req, res) => res.json({}));
app.put("/api/items/:id", (req, res) => res.json({}));
app.delete("/api/items/:id", (req, res) => res.json({}));
app.listen(3000);
"""

FILES = {
    "web/package.json": '{"name": "web", "dependencies": {"axios": "1.7.9"}}',
    "web/src/client.js": CLIENT,
    "server/package.json": '{"name": "server", "dependencies": {"express": "4.21.2"}}',
    "server/app.js": SERVER,
}


@needs_typescript
@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class HandedMethodTests(unittest.TestCase):
    def test_helper_calls_read_as_the_handed_method(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, body in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        found = sorted(
            r.properties["request"]
            for r in output.relationships
            if r.type == "REQUESTS"
        )
        self.assertEqual(
            found,
            [
                "DELETE /api/items/{?}",
                "GET /api/items",
                "POST /api/items",
                "PUT /api/items/{?}",
            ],
        )


if __name__ == "__main__":
    unittest.main()
