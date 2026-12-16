"""ts-rest server routes: each handler takes its method and path from the
contract the server implements."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_javascript")
    and importlib.util.find_spec("tree_sitter_typescript")
)

FILES = {
    "package.json": "{}",
    "src/admin.ts": """import { initContract } from '@ts-rest/core';
const c = initContract();
export default c.router({ list: { method: 'GET', path: '/admin/users' } });
""",
    "src/contract.ts": """import { initContract } from '@ts-rest/core';
import admin from './admin';
const c = initContract();
const posts = c.router({ get: { method: 'GET', path: '/posts/:id' }, create: { method: 'POST', path: '/posts' } }, { pathPrefix: '/v1' });
export const contract = c.router({ posts, admin, health: { method: 'GET', path: '/health' } });
""",
    "src/server.ts": """import { initServer } from '@ts-rest/express';
import { contract } from './contract';
const s = initServer();
export const router = s.router(contract, {
  posts: { get: async () => ({ status: 200, body: {} }), create: { middleware: [], handler: async () => ({ status: 201, body: {} }) } },
  health: async () => ({ status: 200, body: {} }),
});
""",
    "src/next.ts": """import { createNextHandler } from '@ts-rest/serverless/next';
import admin from './admin';
export const handler = createNextHandler(admin, { list: async () => ({ status: 200, body: [] }) }, {});
""",
    # Endpoints mounted on a router that the app mounts under /api.
    "src/app.ts": """import express from 'express';
import { createExpressEndpoints } from '@ts-rest/express';
import { contract } from './contract';
import { router } from './server';
const app = express();
const api = express.Router();
createExpressEndpoints(contract.posts, router, api);
app.use('/api', api);
""",
    "src/other.ts": """import { contract } from './contract';
import { makeKit } from 'kit';
const k = makeKit();
export const other = k.router(contract, { health: async () => 1 });
""",
}

CORE = "scip-typescript npm @ts-rest/core 3.52.1 src/lib/`dsl.ts`/ContractInstance#router()."
OCCURRENCES = {
    "src/admin.ts": [(2, "router", CORE, False)],
    "src/contract.ts": [
        (1, "admin", "local 0", True),
        (3, "posts", "scip-typescript npm r 1.0.0 src/`contract.ts`/posts.", True),
        (3, "router", CORE, False),
        (
            4,
            "contract",
            "scip-typescript npm r 1.0.0 src/`contract.ts`/contract.",
            True,
        ),
        (4, "router", CORE, False),
        (4, "posts", "scip-typescript npm r 1.0.0 src/`contract.ts`/posts.", False),
        (4, "admin,", "local 0", False),
    ],
    "src/server.ts": [
        (
            1,
            "contract",
            "scip-typescript npm r 1.0.0 src/`contract.ts`/contract.",
            False,
        ),
        (
            3,
            "router(",
            "scip-typescript npm @ts-rest/express 3.52.1 src/lib/`ts-rest-express.ts`/router0:",
            False,
        ),
        (
            3,
            "contract,",
            "scip-typescript npm r 1.0.0 src/`contract.ts`/contract.",
            False,
        ),
    ],
    "src/next.ts": [
        (
            2,
            "createNextHandler",
            "scip-typescript npm @ts-rest/serverless 3.51.0 src/lib/handlers/`ts-rest-next.d.ts`/createNextHandler.",
            False,
        ),
        (2, "admin", "local 0", False),
    ],
    "src/app.ts": [
        (
            6,
            "createExpressEndpoints",
            "scip-typescript npm @ts-rest/express 3.52.1 src/lib/`ts-rest-express.ts`/createExpressEndpoints().",
            False,
        ),
        (
            6,
            "contract.",
            "scip-typescript npm r 1.0.0 src/`contract.ts`/contract.",
            False,
        ),
    ],
    "src/other.ts": [
        (
            0,
            "contract",
            "scip-typescript npm r 1.0.0 src/`contract.ts`/contract.",
            False,
        ),
        (
            3,
            "router",
            "scip-typescript npm kit 1.0.0 `index.d.ts`/Kit#router().",
            False,
        ),
        (
            3,
            "contract,",
            "scip-typescript npm r 1.0.0 src/`contract.ts`/contract.",
            False,
        ),
    ],
}


def ts_rest_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-typescript"
    index.metadata.tool_info.version = "0.6.2"
    for path, occurrences in OCCURRENCES.items():
        document = index.documents.add(relative_path=path)
        lines = FILES[path].split("\n")
        for line, name, symbol, defines in occurrences:
            column = lines[line].index(name)
            width = len(name.rstrip(",(."))
            document.occurrences.add(
                symbol=symbol,
                range=[line, column, column + width],
                symbol_roles=1 if defines else 0,
            )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(
        path, repository_id="r", default_position_encoding="utf-16"
    ), "sha256:test"


@unittest.skipUnless(READY, "tree-sitter JavaScript/TypeScript is not installed")
@needs_typescript
class TsRestTests(unittest.TestCase):
    def routes(self, indexed):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            root = Path(directory)
            for name, text in FILES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            indexes = [ts_rest_index(scratch)] if indexed else []
            asyncio.run(
                tool.analyze("r", languages={"typescript"}, scip_indexes=indexes)
            )
            _, routes, _, _, _ = tool.last_facts
            return sorted((r.file, r.line, " ".join(r.methods), r.path) for r in routes)

    def test_each_handler_takes_its_contract_route(self):
        self.assertEqual(
            self.routes(indexed=True),
            [
                ("src/next.ts", 3, "GET", "/admin/users"),
                # The posts contract is mounted under the router at /api.
                ("src/server.ts", 5, "GET", "/api/v1/posts/{var}"),
                ("src/server.ts", 5, "POST", "/api/v1/posts"),
                ("src/server.ts", 6, "GET", "/health"),
            ],
        )

    def test_without_an_index_no_route_is_read(self):
        self.assertEqual(self.routes(indexed=False), [])


if __name__ == "__main__":
    unittest.main()
