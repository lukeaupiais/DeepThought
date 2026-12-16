"""Express route prefixes composed across files from ``use`` mounts."""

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
    "api/package.json": "{}",
    # CommonJS: app -> /office router required inline and through a name.
    "api/app.js": """
const express = require('express');
const users = require('./routes/users');
const VERSION = '/v2';

const app = express();
app.use(express.json());
app.use('/office', require('./routes/office'));
app.use(['/users', '/people'], auth, users);
app.use(`${process.env.BASE}/health`, require('./routes/health'));
app.use(VERSION, require('./routes/office'));

app.get('/', (req, res) => res.send('ok'));
""",
    "api/routes/office.js": """
const express = require('express');
const router = express.Router();

router.get('/getAll', (req, res) => res.json([]));
module.exports = router;
""",
    "api/routes/users.js": """
const express = require('express');
const router = express.Router();

router.get('/:id', (req, res) => res.json({}));
module.exports = router;
""",
    "api/routes/health.js": """
const { Router: makeRouter } = require('express');
const router = makeRouter();

router.get('/live', (req, res) => res.send('up'));
module.exports = router;
""",
    # ES modules in TypeScript: nested routers, a named export, an
    # unmounted router.
    "web/package.json": "{}",
    "web/src/index.ts": """
import express, { Router } from 'express';
import chat from './routes/chat';
import { orders } from './routes/orders';

const app = express();
const main = Router();
main.use('/chat', chat);
main.use('/orders/', orders);
app.use('/api/v1', main);
""",
    "web/src/routes/chat.ts": """
import { Router } from 'express';

const router = Router();
router.post('/send', (req, res) => res.end());
export default router;
""",
    "web/src/routes/orders.ts": """
import { Router } from 'express';

export const orders = Router();
orders.get('/:id', (req, res) => res.end());
""",
    "web/src/routes/unused.ts": """
import { Router } from 'express';

const router = Router();
router.get('/alone', (req, res) => res.end());
export default router;
""",
}


@unittest.skipUnless(READY, "tree-sitter JavaScript/TypeScript is not installed")
@needs_typescript
class ExpressMountTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.tool = ServiceContractTool(root)
        asyncio.run(self.tool.analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_routes(self):
        _, routes, _, _, _ = self.tool.last_facts
        found = sorted(
            (r.file.rpartition("/")[2], " ".join(r.methods), r.path, r.base_unknown)
            for r in routes
        )
        self.assertEqual(
            found,
            [
                ("app.js", "GET", "/", False),
                ("chat.ts", "POST", "/api/v1/chat/send", False),
                # Mounted at a path that is not literal: matched as if the
                # mount added no segments.
                ("health.js", "GET", "/health/live", True),
                ("office.js", "GET", "/office/getAll", False),
                # A name bound to a path.
                ("office.js", "GET", "/v2/getAll", False),
                ("orders.ts", "GET", "/api/v1/orders/{var}", False),
                ("unused.ts", "GET", "/alone", False),
                # Mounted at each path of an array.
                ("users.js", "GET", "/people/{var}", False),
                ("users.js", "GET", "/users/{var}", False),
            ],
        )


# Controllers that build a router in each getter, mounted by a server class
# through its injected fields (``app.use(prefix, this.controller.router)``).
CONTROLLERS = {
    "package.json": "{}",
    "src/controller.ts": """import * as express from 'express';
export class Analytics {
    get router(): express.Router {
        const router = express.Router();
        router.post('/track', (req, res) => res.end());
        return router;
    }
    get admin(): express.Router {
        const router = express.Router();
        router.get('/stats', (req, res) => res.end());
        return router;
    }
}
""",
    "src/paths.ts": """export const ADMIN_PREFIX = "/admin";
""",
    "src/server.ts": """import express from 'express';
import { Analytics } from './controller';
import { ADMIN_PREFIX } from './paths';
export class Server {
    constructor(private readonly analytics: Analytics) {}
    start() {
        const app = express();
        app.use('/_analytics', this.analytics.router);
        app.use(ADMIN_PREFIX, this.analytics.admin);
    }
}
""",
}
GETTER = "scip-typescript npm r 1.0.0 src/`controller.ts`/Analytics#"
# (0-based line, name, symbol, whether the occurrence defines it)
CONTROLLER_OCCURRENCES = {
    "src/controller.ts": [
        (2, "router", GETTER + "router.", True),
        (7, "admin", GETTER + "admin.", True),
    ],
    "src/server.ts": [
        (7, "router", GETTER + "router.", False),
        (8, "admin", GETTER + "admin.", False),
    ],
}


def controller_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-typescript"
    index.metadata.tool_info.version = "0.6.2"
    for path in ("src/controller.ts", "src/paths.ts", "src/server.ts"):
        document = index.documents.add(relative_path=path)
        lines = CONTROLLERS[path].split("\n")
        for line, name, symbol, defines in CONTROLLER_OCCURRENCES.get(path, ()):
            column = lines[line].index(name)
            document.occurrences.add(
                symbol=symbol,
                range=[line, column, column + len(name)],
                symbol_roles=1 if defines else 0,
            )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(
        path, repository_id="r", default_position_encoding="utf-16"
    ), "sha256:test"


@unittest.skipUnless(READY, "tree-sitter JavaScript/TypeScript is not installed")
@needs_typescript
class GetterMountTests(unittest.TestCase):
    def routes(self, indexed):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            root = Path(directory)
            for name, text in CONTROLLERS.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            indexes = [controller_index(scratch)] if indexed else []
            asyncio.run(
                tool.analyze("r", languages={"typescript"}, scip_indexes=indexes)
            )
            _, routes, _, _, _ = tool.last_facts
            return sorted((" ".join(r.methods), r.path) for r in routes)

    def test_a_getter_router_takes_the_path_its_field_is_mounted_at(self):
        self.assertEqual(
            self.routes(indexed=True),
            [("GET", "/admin/stats"), ("POST", "/_analytics/track")],
        )

    def test_without_an_index_each_getter_router_stays_unmounted(self):
        self.assertEqual(
            self.routes(indexed=False), [("GET", "/stats"), ("POST", "/track")]
        )


# Functions that build and return a router, mounted where they are called
# (``app.use(prefix, makeRouter())``).
FACTORIES = {
    "package.json": "{}",
    "src/version.ts": """import { Router } from 'express';
export function createVersionRouter(): Router {
    const router = Router();
    router.get('/', (req, res) => res.end());
    return router;
}
""",
    "src/items.ts": """import express from 'express';
export const makeItems = (db: unknown) => {
    const router = express.Router();
    router.post('/:id/sync', (req, res) => res.end());
    return router;
};
""",
    "src/server.ts": """import express from 'express';
import { createVersionRouter } from './version';
import { makeItems } from './items';
const app = express();
app.use('/api/version', createVersionRouter());
app.use('/api/items', auth(), makeItems(1));
function auth() { return (req, res, next) => next(); }
""",
}
FACTORY_OCCURRENCES = {
    "src/version.ts": [
        (
            1,
            "createVersionRouter",
            "scip-typescript npm r 1.0.0 src/`version.ts`/createVersionRouter().",
            True,
        ),
    ],
    "src/items.ts": [
        (1, "makeItems", "scip-typescript npm r 1.0.0 src/`items.ts`/makeItems.", True),
    ],
    "src/server.ts": [
        (
            4,
            "createVersionRouter",
            "scip-typescript npm r 1.0.0 src/`version.ts`/createVersionRouter().",
            False,
        ),
        (
            5,
            "makeItems",
            "scip-typescript npm r 1.0.0 src/`items.ts`/makeItems.",
            False,
        ),
        (5, "auth", "scip-typescript npm r 1.0.0 src/`server.ts`/auth().", False),
        (6, "auth", "scip-typescript npm r 1.0.0 src/`server.ts`/auth().", True),
    ],
}


def factory_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-typescript"
    index.metadata.tool_info.version = "0.6.2"
    for path in ("src/version.ts", "src/items.ts", "src/server.ts"):
        document = index.documents.add(relative_path=path)
        lines = FACTORIES[path].split("\n")
        for line, name, symbol, defines in FACTORY_OCCURRENCES[path]:
            column = lines[line].index(name)
            document.occurrences.add(
                symbol=symbol,
                range=[line, column, column + len(name)],
                symbol_roles=1 if defines else 0,
            )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(
        path, repository_id="r", default_position_encoding="utf-16"
    ), "sha256:test"


@unittest.skipUnless(READY, "tree-sitter JavaScript/TypeScript is not installed")
@needs_typescript
class FactoryMountTests(unittest.TestCase):
    def routes(self, indexed):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            root = Path(directory)
            for name, text in FACTORIES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            indexes = [factory_index(scratch)] if indexed else []
            asyncio.run(
                tool.analyze("r", languages={"typescript"}, scip_indexes=indexes)
            )
            _, routes, _, _, _ = tool.last_facts
            return sorted((" ".join(r.methods), r.path) for r in routes)

    def test_a_returned_router_takes_the_path_its_call_is_mounted_at(self):
        self.assertEqual(
            self.routes(indexed=True),
            [("GET", "/api/version"), ("POST", "/api/items/{var}/sync")],
        )

    def test_without_an_index_an_imported_factory_is_found_by_its_export(self):
        self.assertEqual(
            self.routes(indexed=False),
            [("GET", "/api/version"), ("POST", "/api/items/{var}/sync")],
        )


PASSED = {
    "package.json": "{}",
    "src/users.ts": """import { Router } from 'express';
export function registerUsers(router: Router) {
    router.get('/users', (req, res) => res.end());
}
""",
    "src/api.ts": """import { Router } from 'express';
import { registerUsers } from './users';
export default () => {
    const router = Router();
    registerUsers(router);
    registerHealth(router);
    router.get('/ping', (req, res) => res.end());
    return router;
};
function registerHealth(r: Router) {
    r.get('/health', (req, res) => res.end());
}
""",
    # The mount path is a member of the object a module exports as its
    # default.
    "src/config.ts": """export default {
    port: Number(process.env.PORT),
    api: { prefix: '/api' },
};
""",
    "src/server.ts": """import express from 'express';
import api from './api';
import config from './config';
const app = express();
app.use(config.api.prefix, api());
""",
}
PASSED_OCCURRENCES = {
    "src/users.ts": [
        (
            1,
            "registerUsers",
            "scip-typescript npm r 1.0.0 src/`users.ts`/registerUsers().",
            True,
        ),
    ],
    "src/api.ts": [
        (
            4,
            "registerUsers",
            "scip-typescript npm r 1.0.0 src/`users.ts`/registerUsers().",
            False,
        ),
        (
            5,
            "registerHealth",
            "scip-typescript npm r 1.0.0 src/`api.ts`/registerHealth().",
            False,
        ),
        (
            9,
            "registerHealth",
            "scip-typescript npm r 1.0.0 src/`api.ts`/registerHealth().",
            True,
        ),
    ],
    "src/config.ts": [],
    "src/server.ts": [],
}


def passed_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-typescript"
    index.metadata.tool_info.version = "0.6.2"
    for path, occurrences in PASSED_OCCURRENCES.items():
        document = index.documents.add(relative_path=path)
        lines = PASSED[path].split("\n")
        for line, name, symbol, defines in occurrences:
            column = lines[line].index(name)
            document.occurrences.add(
                symbol=symbol,
                range=[line, column, column + len(name)],
                symbol_roles=1 if defines else 0,
            )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(
        path, repository_id="r", default_position_encoding="utf-16"
    ), "sha256:test"


@unittest.skipUnless(READY, "tree-sitter JavaScript/TypeScript is not installed")
@needs_typescript
class PassedRouterTests(unittest.TestCase):
    def routes(self, indexed):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            root = Path(directory)
            for name, text in PASSED.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            tool = ServiceContractTool(root)
            indexes = [passed_index(scratch)] if indexed else []
            asyncio.run(
                tool.analyze("r", languages={"typescript"}, scip_indexes=indexes)
            )
            _, routes, _, _, _ = tool.last_facts
            return sorted((" ".join(r.methods), r.path) for r in routes)

    def test_a_router_passed_to_a_function_keeps_its_mount_there(self):
        # The default export is a function with no name: the module's
        # export, not a definition, gives the router it returns.
        self.assertEqual(
            self.routes(indexed=True),
            [("GET", "/api/health"), ("GET", "/api/ping"), ("GET", "/api/users")],
        )

    def test_without_an_index_only_imported_functions_are_followed(self):
        # The imports name the module export; a local function needs the
        # index to say which declaration the call reaches.
        self.assertEqual(
            self.routes(indexed=False),
            [("GET", "/api/ping"), ("GET", "/api/users"), ("GET", "/health")],
        )


if __name__ == "__main__":
    unittest.main()
