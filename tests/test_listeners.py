"""Ports programs listen on, from their own listen calls (listeners)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from go_stubs import needs_go
from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.environment import listeners

READY = all(
    importlib.util.find_spec(name)
    for name in ("tree_sitter", "tree_sitter_python", "tree_sitter_typescript")
)

SCRIPT = """import express from "express";
const PORT = 4000;
const app = express();
app.post("/login", (req, res) => res.send("ok"));
app.listen(PORT, () => {});
other.listen(5000);
"""
NOT_A_SERVER = """export function start(stream) { stream.listen(6000); }
"""
PYTHON = """import socket
import uvicorn
from flask import Flask

app = Flask(__name__)
s = socket.socket()
s.bind(("0.0.0.0", 9000))
uvicorn.run("main:app", host="0.0.0.0", port=8001)
app.run(port=port)
"""

# Two Express apps serving the same path, each listening on its own port,
# and a client calling one of them on the loopback host.
APP = """import express from "express";
const app = express();
app.post("/login", (req, res) => res.send("ok"));
app.listen(%d);
"""
GO_APP = """package main

import "net/http"

const address = ":%d"

func main() {
\thttp.HandleFunc("/login", func(w http.ResponseWriter, r *http.Request) {})
\tserver := &http.Server{Addr: address}
\tserver.ListenAndServe()
}
"""
GO_PLAIN = """package main

import "net/http"

func main() {
\thttp.HandleFunc("/login", func(w http.ResponseWriter, r *http.Request) {})
\thttp.ListenAndServe(":%d", nil)
}
"""
CLIENT = """import axios from "axios";
export const login = () => axios.post("http://localhost:4100/login", {});
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ListenSiteTests(unittest.TestCase):
    def parse(self, language, suffix, text):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        content = text.encode()
        return make_parser(language, suffix).parse(content), content

    def test_address_ports(self):
        self.assertEqual(
            [
                listeners.address_port(a)
                for a in (":8080", "0.0.0.0:8000", "[::]:9000", "8080", "host", 0)
            ],
            [8080, 8000, 9000, 8080, None, None],
        )

    def test_script_listen_calls_of_server_modules(self):
        tree, content = self.parse("typescript", ".ts", SCRIPT)
        found = listeners.script_listens("a.ts", tree, content, lambda node: "4000")
        self.assertEqual(sorted(found), [("a.ts", 4000), ("a.ts", 5000)])
        tree, content = self.parse("typescript", ".ts", NOT_A_SERVER)
        self.assertEqual(
            listeners.script_listens("b.ts", tree, content, lambda node: None), []
        )

    def test_a_port_held_in_a_module_constant(self):
        tree, content = self.parse(
            "javascript",
            ".js",
            'const http = require("http");\nconst port = 3002;\n'
            "http.createServer(app).listen(port);\n",
        )
        self.assertEqual(
            listeners.script_listens("c.js", tree, content, lambda node: None),
            [("c.js", 3002)],
        )

    def test_python_listen_calls_with_literal_ports(self):
        tree, content = self.parse("python", ".py", PYTHON)
        self.assertEqual(
            sorted(listeners.python_listens("main.py", tree, content)),
            [("main.py", 8001), ("main.py", 9000)],
        )

    def analyze(self, files):
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            asyncio.run(tool.analyze("r"))
            return tool.last_facts

    @needs_go
    @needs_typescript
    def test_a_go_program_listens_on_its_server_address(self):
        _, routes, requests, _, resolutions = self.analyze(
            {
                "auth/go.mod": "module example.test/auth\n\ngo 1.22\n",
                "auth/main.go": GO_APP % 4100,
                "legacy/go.mod": "module example.test/legacy\n\ngo 1.22\n",
                "legacy/main.go": GO_PLAIN % 4200,
                "web/package.json": '{"dependencies": {"axios": "1"}}',
                "web/api.js": CLIENT,
            }
        )
        by_id = {r.id: r for r in routes}
        ((resolution,),) = [
            (s,) for q, s in zip(requests, resolutions) if "4100" in q.url
        ]
        self.assertEqual(
            (resolution.status, resolution.rule_id, by_id[resolution.route_id].file),
            ("linked", "service-contracts.http-local-port", "auth/main.go"),
        )

    @needs_typescript
    def test_a_loopback_request_reaches_the_program_listening_on_its_port(self):
        files = {
            "auth/package.json": '{"dependencies": {"express": "4"}}',
            "auth/server.js": APP % 4100,
            "legacy/package.json": '{"dependencies": {"express": "4"}}',
            "legacy/server.js": APP % 4200,
            "web/package.json": '{"dependencies": {"axios": "1"}}',
            "web/api.js": CLIENT,
        }
        _, routes, requests, _, resolutions = self.analyze(files)
        by_id = {r.id: r for r in routes}
        ((request, resolution),) = [
            (q, s) for q, s in zip(requests, resolutions) if "4100" in q.url
        ]
        self.assertEqual(
            (
                resolution.status,
                resolution.rule_id,
                by_id[resolution.route_id].file,
            ),
            ("linked", "service-contracts.http-local-port", "auth/server.js"),
        )

    @needs_typescript
    def test_a_port_read_from_the_environment_with_a_fallback(self):
        """``process.env.PORT || N``: the port the deployment running the
        program sets, else the fallback."""
        env_app = APP.replace("app.listen(%d);", "app.listen(process.env.PORT || %d);")
        files = {
            "auth/package.json": '{"dependencies": {"express": "4"}}',
            "auth/server.js": env_app % 4100,
            "legacy/package.json": '{"dependencies": {"express": "4"}}',
            "legacy/server.js": env_app % 4200,
            "billing/package.json": '{"dependencies": {"express": "4"}}',
            "billing/Dockerfile": 'FROM node:20\nCOPY . .\nCMD ["node", "server.js"]\n',
            "billing/server.js": env_app % 4300,
            "docker-compose.yml": (
                "services:\n"
                "  billing:\n"
                "    build: ./billing\n"
                "    environment:\n"
                "      PORT: 4500\n"
            ),
            "web/package.json": '{"dependencies": {"axios": "1"}}',
            "web/api.js": CLIENT
            + 'export const pay = () => axios.post("http://localhost:4500/login", {});\n',
        }
        _, routes, requests, _, resolutions = self.analyze(files)
        by_id = {r.id: r for r in routes}
        found = {
            q.url: (s.status, by_id[s.route_id].file if s.route_id else None)
            for q, s in zip(requests, resolutions)
        }
        self.assertEqual(
            found,
            {
                "http://localhost:4100/login": ("linked", "auth/server.js"),
                "http://localhost:4500/login": ("linked", "billing/server.js"),
            },
        )

    @needs_typescript
    def test_a_python_port_read_from_the_environment(self):
        app = (
            "import os\n"
            "import uvicorn\n"
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            '@app.post("/login")\n'
            "def login():\n"
            "    return {}\n"
            'uvicorn.run(app, port=int(os.getenv("PORT", %d)))\n'
        )
        files = {
            "auth/pyproject.toml": '[project]\nname = "auth"\n',
            "auth/main.py": app % 4100,
            "legacy/pyproject.toml": '[project]\nname = "legacy"\n',
            "legacy/main.py": app % 4200,
            "web/package.json": '{"dependencies": {"axios": "1"}}',
            "web/api.js": CLIENT,
        }
        _, routes, requests, _, resolutions = self.analyze(files)
        by_id = {r.id: r for r in routes}
        ((resolution,),) = [
            (s,) for q, s in zip(requests, resolutions) if "4100" in q.url
        ]
        self.assertEqual(
            (resolution.status, by_id[resolution.route_id].file),
            ("linked", "auth/main.py"),
        )


if __name__ == "__main__":
    unittest.main()
