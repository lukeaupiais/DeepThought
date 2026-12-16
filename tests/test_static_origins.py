"""A request with no host sent from a page a server serves as a static file
goes to that server (the origin the page came from), not to another server
or a gateway that serves the same path."""

import asyncio
import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from typescript_ready import needs_typescript

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript")
    and importlib.util.find_spec("tree_sitter_python")
    and importlib.util.find_spec("tree_sitter_go")
)

FILES = {
    # An Express server serving its public folder, and its page.
    "questions/package.json": "{}",
    "questions/server.js": (
        "const express = require('express');\n"
        "const path = require('path');\n"
        "const app = express();\n"
        "app.use(express.static(path.join(__dirname, 'public')));\n"
        "app.get('/api/topics', (req, res) => res.json([]));\n"
        "app.listen(3001);\n"
    ),
    "questions/public/script.js": (
        "export const topics = () => fetch('/api/topics');\n"
    ),
    # A FastAPI app mounting StaticFiles, and its page.
    "api/pyproject.toml": "[project]\nname = 'api'\n",
    "api/main.py": (
        "import os\n"
        "from fastapi import FastAPI\n"
        "from fastapi.staticfiles import StaticFiles\n"
        "app = FastAPI()\n"
        "@app.get('/items')\n"
        "def items():\n"
        "    return []\n"
        "app.mount('/static', StaticFiles(directory=os.path.join("
        "os.path.dirname(__file__), 'static')))\n"
    ),
    "api/static/app.js": "export const items = () => fetch('/items');\n",
    # A Go server serving ./web from its module directory, and its page.
    "pinger/go.mod": "module example.com/pinger\n\ngo 1.22\n",
    "pinger/main.go": (
        "package main\n\n"
        'import "net/http"\n\n'
        "func main() {\n"
        '\thttp.Handle("/", http.FileServer(http.Dir("./web")))\n'
        '\thttp.HandleFunc("/ping", func(w http.ResponseWriter, r *http.Request) {})\n'
        '\thttp.ListenAndServe(":8080", nil)\n'
        "}\n"
    ),
    "pinger/web/app.js": "export const ping = () => fetch('/ping');\n",
    # Another server serving the same paths.
    "other/package.json": "{}",
    "other/app.js": (
        "const express = require('express');\n"
        "const app = express();\n"
        "app.get('/api/topics', (req, res) => res.json([]));\n"
        "app.get('/items', (req, res) => res.json([]));\n"
        "app.get('/ping', (req, res) => res.json({}));\n"
        "app.listen(3002);\n"
    ),
}


def _write(root):
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class StaticOriginTests(unittest.TestCase):
    def test_pages_call_the_server_serving_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root)
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[1],
                r.properties["rule_id"],
                r.target_match["qualified_name"].split("::")[1],
            )
            for r in output.relationships
            if r.type == "REQUESTS"
        )
        rule = "service-contracts.http-static-origin"
        self.assertEqual(
            edges,
            [
                ("api/static/app.js", rule, "api/main.py"),
                ("pinger/web/app.js", rule, "pinger/main.go"),
                ("questions/public/script.js", rule, "questions/server.js"),
            ],
        )

    def test_without_the_folder_the_path_is_ambiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root)
            # The server serves a folder that does not exist: no origin.
            shutil.move(root / "questions" / "public", root / "questions" / "pages")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
            _, _, requests, _, resolutions = tool.last_facts
        status = {r.request_id: r for r in resolutions}
        found = {q.file: status[q.id].status for q in requests}
        self.assertEqual(found["questions/pages/script.js"], "ambiguous")


if __name__ == "__main__":
    unittest.main()
