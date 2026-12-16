"""Express middleware run before a route's handler: the route's own
middleware arguments and its router's use calls written before it."""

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


if __name__ == "__main__":
    unittest.main()
