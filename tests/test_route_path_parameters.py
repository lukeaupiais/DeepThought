"""Route paths a function takes as parameters: each call of the function
gives its own path, and a call leaving a parameter out gives its default."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from typescript_ready import needs_typescript

PYTHON = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)
JAVASCRIPT = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_javascript"
)

PY_APP = """\
from fastapi import FastAPI


def create_app(health_path="/health", prefix="/api"):
    app = FastAPI()

    @app.get(health_path)
    def health():
        pass

    @app.get(prefix + "/items")
    def items():
        pass

    return app


main = create_app(prefix="/v1")
other = create_app("/live")
"""

_FUNCTION = "scip-python python app 0 `app.main`/create_app()."
# (0-based line, name, symbol, is definition)
PY_OCCURRENCES = [
    (3, "create_app", _FUNCTION, True),
    (17, "create_app", _FUNCTION, False),
    (18, "create_app", _FUNCTION, False),
]

JS_ROUTES = """\
const express = require('express');
const app = express();

function crud(base) {
  app.get(base, list);
  app.post(base + '/:id', save);
}

function list() {}
function save() {}

crud('/users');
crud('/teams');
"""


def scip_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-python"
    index.metadata.tool_info.version = "0.6.8"
    document = index.documents.add(relative_path="app/main.py")
    lines = PY_APP.split("\n")
    for line, name, symbol, definition in PY_OCCURRENCES:
        column = lines[line].index(name)
        document.occurrences.add(
            symbol=symbol,
            range=[line, column, column + len(name)],
            symbol_roles=wire.Definition if definition else 0,
        )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


def _routes(tool):
    return sorted((r.methods, r.path, r.line) for r in tool.last_facts[1])


class RoutePathParameterTests(unittest.TestCase):
    @unittest.skipUnless(PYTHON, "tree-sitter Python grammar is not installed")
    def test_python_paths_from_callers_and_defaults(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            (Path(directory) / "app").mkdir()
            (Path(directory) / "app" / "__init__.py").write_text("")
            (Path(directory) / "app" / "main.py").write_text(PY_APP)
            tool = ServiceContractTool(Path(directory))
            asyncio.run(
                tool.analyze(
                    "r", languages={"python"}, scip_indexes=[scip_index(scratch)]
                )
            )
        self.assertEqual(
            _routes(tool),
            [
                (("GET",), "/api/items", 11),
                (("GET",), "/health", 7),
                (("GET",), "/live", 7),
                (("GET",), "/v1/items", 11),
            ],
        )

    @unittest.skipUnless(JAVASCRIPT, "tree-sitter JavaScript grammar is not installed")
    @needs_typescript
    def test_javascript_paths_from_callers(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "server.js").write_text(JS_ROUTES)
            tool = ServiceContractTool(Path(directory))
            asyncio.run(tool.analyze("r", languages={"javascript"}))
        self.assertEqual(
            _routes(tool),
            [
                (("GET",), "/teams", 5),
                (("GET",), "/users", 5),
                (("POST",), "/teams/{var}", 6),
                (("POST",), "/users/{var}", 6),
            ],
        )


if __name__ == "__main__":
    unittest.main()
