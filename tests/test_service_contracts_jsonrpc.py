"""JSON-RPC methods: Go jsonrpc2 clients and the TypeScript interfaces a
JSON-RPC proxy serves (service_contracts.jsonrpc)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from go_stubs import go_mod, go_stub_files, needs_go

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from typescript_ready import needs_typescript

READY = all(
    importlib.util.find_spec(name)
    for name in ("tree_sitter", "tree_sitter_go", "tree_sitter_typescript")
)

CLIENT = """package protocol

import (
\t"context"

\t"github.com/sourcegraph/jsonrpc2"
)

const methodGetWorkspace = "getWorkspace"

type API struct{ C jsonrpc2.JSONRPC2 }

func (a *API) GetWorkspace(ctx context.Context, id string) error {
\treturn a.C.Call(ctx, methodGetWorkspace, []interface{}{id}, nil)
}

func (a *API) AdminBlockUser(ctx context.Context) error {
\treturn a.C.Call(ctx, "adminBlockUser", nil, nil)
}

func (a *API) Elsewhere(ctx context.Context, conn *jsonrpc2.Conn) error {
\treturn conn.Notify(ctx, "notServedHere", nil)
}
"""

PROTOCOL = """import { JsonRpcProxy } from "@theia/core/lib/common/messaging/proxy-factory";
import { JsonRpcProxy as Own } from "./proxy";

export interface AdminServer {
    adminBlockUser(): Promise<void>;
}

export interface Server extends AdminServer, Disposable {
    getWorkspace(id: string): Promise<string>;
}

export interface Disposable {
    dispose(): void;
}

export type ServerProxy<S extends Server> = JsonRpcProxy<S>;

export interface Unrelated {
    getWorkspace(id: string): Promise<string>;
}

export interface Local {
    notServedHere(): void;
}

// The repository's own type of that name is not the library's proxy.
export type LocalProxy = Own<Local>;
"""

PROXY = """export type JsonRpcProxy<T> = T & { onDidOpenConnection(): void };
"""


SERVER = """package server

import (
\t"context"

\t"github.com/sourcegraph/jsonrpc2"
)

const methodInitialize = "initialize"

type Handler struct{}

func (h *Handler) Handle(ctx context.Context, conn *jsonrpc2.Conn, req *jsonrpc2.Request) {
\tswitch req.Method {
\tcase methodInitialize, "shutdown":
\t\treturn
\t}
\tif req.Method == "textDocument/hover" {
\t\treturn
\t}
}

type Other struct{ Method string }

func (h *Handler) Elsewhere(o Other) {
\tswitch o.Method {
\tcase "notJsonRpc":
\t}
}
"""

GO_CLIENT = """package client

import (
\t"context"

\t"github.com/sourcegraph/jsonrpc2"
)

func Start(ctx context.Context, conn *jsonrpc2.Conn) error {
\tif err := conn.Call(ctx, "initialize", nil, nil); err != nil {
\t\treturn err
\t}
\treturn conn.Notify(ctx, "textDocument/hover", nil)
}
"""

MESSAGES = """import { RequestType, NotificationType } from "vscode-jsonrpc";

export const StatusRequest = new RequestType<string, string, void>("server/status");

export namespace ReloadNotification {
    export const method: "server/reload" = "server/reload";
    export const type = new NotificationType<void>(method);
}
"""

EXTENSION_SERVER = """import { createConnection } from "vscode-languageserver/node";
import { StatusRequest, ReloadNotification } from "./messages";

const connection = createConnection();

export function listen() {
    connection.onRequest(StatusRequest, () => "ok");
    connection.onNotification(ReloadNotification.type, () => {});
}
"""

EXTENSION_CLIENT = """const { LanguageClient } = require("vscode-languageclient/node");
import { StatusRequest } from "./messages";

const METHOD = "server/" + "ping";

export async function ask(client) {
    await client.sendRequest(StatusRequest, "x");
    await client.sendNotification("server/reload");
    await client.sendRequest(METHOD);
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
@needs_typescript
class JsonRpcTests(unittest.TestCase):
    def test_go_calls_request_the_methods_a_proxied_interface_serves(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {
                **go_stub_files(),
                "protocol/go/go.mod": go_mod(
                    "example.test/protocol",
                    "github.com/sourcegraph/jsonrpc2",
                    depth=2,
                ),
                "protocol/go/service.go": CLIENT,
                "protocol/src/service.ts": PROTOCOL,
                "protocol/src/proxy.ts": PROXY,
            }
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))

        def edges(kind):
            return sorted(
                (
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].rsplit("::", 1)[-1],
                )
                for r in output.relationships
                if r.type == kind and "JsonRpcMethod" in r.target_labels
            )

        self.assertEqual(
            edges("HANDLES"),
            [
                ("AdminServer.adminBlockUser", "adminBlockUser"),
                ("Disposable.dispose", "dispose"),
                ("Server.getWorkspace", "getWorkspace"),
            ],
        )
        self.assertEqual(
            edges("REQUESTS"),
            [
                ("API.AdminBlockUser", "adminBlockUser"),
                ("API.GetWorkspace", "getWorkspace"),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            (
                metrics["jsonrpc_methods_served"],
                metrics["jsonrpc_requests"],
                metrics["jsonrpc_requests_unserved"],
            ),
            (3, 3, 1),
        )

    def _analyze(self, files):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            return asyncio.run(ServiceContractTool(root).analyze("r"))

    @staticmethod
    def _edges(output, kind):
        return sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == kind and "JsonRpcMethod" in r.target_labels
        )

    def test_go_server_dispatch_on_the_request_method_serves_go_clients(self):
        output = self._analyze(
            {
                **go_stub_files(),
                "lsp/go.mod": go_mod(
                    "example.test/lsp", "github.com/sourcegraph/jsonrpc2"
                ),
                "lsp/server/handler.go": SERVER,
                "lsp/client/client.go": GO_CLIENT,
            }
        )
        rule = "service-contracts.jsonrpc-go-handler"
        self.assertEqual(
            self._edges(output, "HANDLES"),
            [
                ("Handler.Handle", "initialize", rule),
                ("Handler.Handle", "shutdown", rule),
                ("Handler.Handle", "textDocument/hover", rule),
            ],
        )
        self.assertEqual(
            [(s, t) for s, t, _ in self._edges(output, "REQUESTS")],
            [("Start", "initialize"), ("Start", "textDocument/hover")],
        )
        self.assertEqual(output.metadata.custom_metrics["jsonrpc_requests_unserved"], 0)

    def test_script_connections_pair_message_types_and_strings(self):
        output = self._analyze(
            {
                "ext/package.json": '{"name": "ext"}',
                "ext/src/messages.ts": MESSAGES,
                "ext/src/server.ts": EXTENSION_SERVER,
                "ext/src/client.ts": EXTENSION_CLIENT,
            }
        )
        rule = "service-contracts.jsonrpc-script-connection"
        self.assertEqual(
            self._edges(output, "HANDLES"),
            [
                ("listen", "server/reload", rule),
                ("listen", "server/status", rule),
            ],
        )
        self.assertEqual(
            self._edges(output, "REQUESTS"),
            [
                ("ask", "server/reload", rule),
                ("ask", "server/status", rule),
            ],
        )
        metrics = output.metadata.custom_metrics
        self.assertEqual(
            (metrics["jsonrpc_requests"], metrics["jsonrpc_requests_unserved"]),
            (3, 1),
        )


if __name__ == "__main__":
    unittest.main()
