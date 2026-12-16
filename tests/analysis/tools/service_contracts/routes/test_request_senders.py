"""A request a shared helper makes (``fetch(url)`` inside ``doFetch``) is
sent by each function whose call gives the helper the URL: REQUESTS goes
from those, with the helper as ``sent_through``, so a route reaches only
its own callers rather than every caller of the helper."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_javascript"
)

FILES = {
    "client/src/client.ts": (
        "export default class Client {\n"
        "  getChannelRoute(id: string) { return `/api/channels/${id}`; }\n"
        "  getChannel = (id: string) => {\n"
        "    return this.doFetch<object>(this.getChannelRoute(id), {method: 'get'});\n"
        "  };\n"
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
    "server/app.js": (
        "const express = require('express');\n"
        "const app = express();\n"
        "app.get('/api/channels/:id', (req, res) => res.send('c'));\n"
        "app.put('/api/channels/:id/patch', (req, res) => res.send('p'));\n"
        "module.exports = app;\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class RequestSenderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_each_request_comes_from_the_function_giving_its_url(self):
        found = sorted(
            (
                r.target_match["qualified_name"].rpartition("::")[2],
                r.source_match["qualified_name"].split("::")[2],
                r.properties.get("sent_through", "").split("::")[2:3],
            )
            for r in self.output.relationships
            if r.type == "REQUESTS"
        )
        # The line is the sender's call; the helper's fetch is sent_line.
        lines = sorted(
            (r.properties["line"], r.properties.get("sent_line"))
            for r in self.output.relationships
            if r.type == "REQUESTS"
        )
        self.assertEqual(lines, [(4, 14), (7, 14)])
        self.assertEqual(
            [(sender, through) for _, sender, through in found],
            [
                ("Client.getChannel", ["Client.doFetchWithResponse"]),
                ("Client.patchChannel", ["Client.doFetchWithResponse"]),
            ],
        )


if __name__ == "__main__":
    unittest.main()
