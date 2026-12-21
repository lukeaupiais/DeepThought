"""Express middleware run before a route's handler: the route's own
middleware arguments and its router's use calls written before it."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts import tool as service_contracts_tool
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_javascript"
)

APP = """
const express = require('express');
const router = express.Router();

function auth(req, res, next) { next(); }
function requireRole(role) { return auth; }
function open(req, res) { res.send('ok'); }
function list(req, res) { res.json([]); }
function remove(req, res) { res.send(''); }

router.get('/open', open);
router.use(auth);
router.get('/items', list);
router.delete(
  '/items/:id',
  requireRole('admin'),
  remove,
);
router.use('/admin', requireRole('admin'));
module.exports = router;
"""


@unittest.skipUnless(READY, "tree-sitter-javascript is not installed")
class ExpressMiddlewareTests(unittest.TestCase):
    @needs_typescript
    def test_middleware_on_handles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text("{}")
            (root / "app.js").write_text(APP)
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        found = sorted(
            (
                r.properties["line"],
                r.source_match["qualified_name"].split("::")[2],
                tuple(m.split("::")[2] for m in r.properties.get("middleware", ())),
            )
            for r in output.relationships
            if r.type == "HANDLES"
        )
        self.assertEqual(
            found,
            [
                # Registered before the use call: not behind it.
                (11, "open", ()),
                (13, "list", ("auth",)),
                # Its own middleware argument (a factory call) and the use.
                (14, "remove", ("requireRole", "auth")),
            ],
        )

    @needs_typescript
    def test_registration_span_on_handles(self):
        # A handler written as a function literal after middleware on later
        # lines: HANDLES keeps the registering call's last line, so the
        # literal (on line 4) is known to be this route's handler.
        source = (
            "const router = require('express').Router();\n"
            "router.get(\n"
            "  '/feed', check,\n"
            "  (req, res) => {\n"
            "    res.json([]);\n"
            "  });\n"
            "router.get('/one', (req, res) => res.json({}));\n"
            "module.exports = router;\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text("{}")
            (root / "app.js").write_text(source)
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        found = sorted(
            (r.properties["line"], r.properties.get("end_line"))
            for r in output.relationships
            if r.type == "HANDLES"
        )
        # One line: no span kept.
        self.assertEqual(found, [(2, 6), (7, None)])

    @needs_typescript
    def test_middleware_applied_where_routers_are_mounted(self):
        # app.js applies middleware to routers it mounts: ahead of the
        # router in the mounting use call, in a use with no path written
        # before the mount, and in a use whose path the mount is under.
        # A use under another path, or written after the mount, does not
        # apply; a router-level use with a path applies to its own routes
        # under that path only.
        files = {
            "package.json": "{}",
            "middleware.js": (
                "function auth(req, res, next) { next(); }\n"
                "function admin(req, res, next) { next(); }\n"
                "function limit(req, res, next) { next(); }\n"
                "function other(req, res, next) { next(); }\n"
                "function late(req, res, next) { next(); }\n"
                "function secret(req, res, next) { next(); }\n"
                "module.exports = { auth, admin, limit, other, late, secret };\n"
            ),
            "users.js": (
                "const express = require('express');\n"
                "const { secret } = require('./middleware');\n"
                "const router = express.Router();\n"
                "function list(req, res) { res.json([]); }\n"
                "function hidden(req, res) { res.json([]); }\n"
                "router.use('/hidden', secret);\n"
                "router.get('/', list);\n"
                "router.get('/hidden/x', hidden);\n"
                "module.exports = router;\n"
            ),
            "settings.js": (
                "const express = require('express');\n"
                "const router = express.Router();\n"
                "function show(req, res) { res.json({}); }\n"
                "router.get('/', show);\n"
                "module.exports = router;\n"
            ),
            "app.js": (
                "const express = require('express');\n"
                "const m = require('./middleware');\n"
                "const users = require('./users');\n"
                "const settings = require('./settings');\n"
                "const app = express();\n"
                "app.use(m.auth);\n"
                "app.use('/api', m.limit);\n"
                "app.use('/web', m.other);\n"
                "app.use('/api/users', users);\n"
                "app.use('/api/settings', m.admin, settings);\n"
                "app.use(m.late);\n"
                "app.listen(3000);\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in files.items():
                (root / name).write_text(text)
            tool = ServiceContractTool(root)
            # The names as written, before an index resolves them (this
            # test runs without one).
            with mock.patch.object(
                service_contracts_tool,
                "_indexed_handlers",
                lambda routes, *args, **kwargs: routes,
            ):
                asyncio.run(tool.analyze("r"))
            _, routes, _, _, _ = tool.last_facts
        found = sorted(
            (r.path, tuple((w[2], *w[5:6]) for w in r.middleware_written))
            for r in routes
        )
        self.assertEqual(
            found,
            [
                (
                    "/api/settings",
                    (("auth", "app.js"), ("limit", "app.js"), ("admin", "app.js")),
                ),
                ("/api/users", (("auth", "app.js"), ("limit", "app.js"))),
                (
                    "/api/users/hidden/x",
                    (("auth", "app.js"), ("limit", "app.js"), ("secret",)),
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
