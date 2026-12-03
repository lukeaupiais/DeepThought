"""JSON-RPC methods: Go jsonrpc2 clients and the TypeScript interfaces a
JSON-RPC proxy serves (service_contracts.jsonrpc)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from go_stubs import go_mod, go_stub_files, needs_go

from deepthought.analysis_tools import ServiceContractTool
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


if __name__ == "__main__":
    unittest.main()
