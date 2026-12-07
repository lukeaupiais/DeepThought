"""Ports programs listen on, from their own listen calls (listeners)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from go_stubs import needs_go
from typescript_ready import needs_typescript

from deepthought.service_contracts import listeners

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
        from deepthought.syntax import make_parser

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
        from deepthought.analysis_tools import ServiceContractTool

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


if __name__ == "__main__":
    unittest.main()
