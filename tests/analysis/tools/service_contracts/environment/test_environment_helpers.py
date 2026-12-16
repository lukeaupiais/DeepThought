"""Environment variables read through helpers that take the name as a
parameter (READS_ENV ``via``): Python helpers whose calls the SCIP index
resolves, JavaScript/TypeScript helpers whose calls the module's imports
give."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = all(
    importlib.util.find_spec(name)
    for name in (
        "tree_sitter",
        "tree_sitter_python",
        "tree_sitter_javascript",
        "tree_sitter_typescript",
    )
)

PYTHON = {
    "config/env.py": """import os

def env(name, default=None):
    return os.environ.get(name, default)

def required(key):
    return env(key)

class Settings:
    def value(self, name):
        return os.getenv(name)

def renamed(name):
    name = "X_" + name
    return os.getenv(name)
""",
    "app/main.py": """from config.env import env, required, Settings, renamed

DB = env("DATABASE_URL")

def start(settings: Settings):
    settings.value(name="REDIS_URL")
    required("API_KEY")
    renamed("NOT_PASSED_ON")
    env(*["NOT_KNOWN"])
from config.ports import port
PORT = port("APP_PORT")
""",
    # Overloads: the index defines the name at the first stub and records
    # the implementation's name as a mention of it.
    "config/ports.py": """import os
from typing import overload

@overload
def port(name: str) -> int: ...

@overload
def port(name: str, default: int) -> int: ...

def port(name, default=0):
    return int(os.environ[name])
""",
}

ENV = "scip-python python app 0 `config.env`/env()."
REQUIRED = "scip-python python app 0 `config.env`/required()."
VALUE = "scip-python python app 0 `config.env`/Settings#value()."
RENAMED = "scip-python python app 0 `config.env`/renamed()."
PORT = "scip-python python app 0 `config.ports`/port()."

# (0-based line, name, nth occurrence on the line, symbol, is definition)
OCCURRENCES = {
    "config/env.py": [
        (2, "env", 0, ENV, True),
        (5, "required", 0, REQUIRED, True),
        (6, "env", 0, ENV, False),
        (9, "value", 0, VALUE, True),
        (12, "renamed", 0, RENAMED, True),
    ],
    "app/main.py": [
        (0, "env", 0, ENV, False),
        (0, "required", 0, REQUIRED, False),
        (0, "renamed", 0, RENAMED, False),
        (2, "env", 0, ENV, False),
        (5, "value", 0, VALUE, False),
        (6, "required", 0, REQUIRED, False),
        (7, "renamed", 0, RENAMED, False),
        (8, "env", 0, ENV, False),
        (9, "port", 0, PORT, False),
        (10, "port", 0, PORT, False),
    ],
    "config/ports.py": [
        (4, "port", 0, PORT, True),
        (7, "port", 0, PORT, False),
        (9, "port", 0, PORT, False),
    ],
}

SCRIPTS = {
    "web/package.json": '{"name": "web"}\n',
    "web/env.ts": """export function env(name: string): string | undefined {
  return process.env[name];
}
""",
    "web/app.ts": """import { env } from "./env";

export const api = env("API_BASE");
""",
}


def scip_index(directory):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-python"
    index.metadata.tool_info.version = "0.6.8"
    for path, found in OCCURRENCES.items():
        document = index.documents.add(relative_path=path)
        lines = PYTHON[path].split("\n")
        for line, name, nth, symbol, definition in found:
            column = -1
            for _ in range(nth + 1):
                column = lines[line].index(name, column + 1)
            document.occurrences.add(
                symbol=symbol,
                range=[line, column, column + len(name)],
                symbol_roles=wire.Definition if definition else 0,
            )
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


def reads(files, indexed=False):
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        root = Path(directory)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        indexes = [scip_index(scratch)] if indexed else []
        output = asyncio.run(
            ServiceContractTool(root).analyze("r", scip_indexes=indexes)
        )
    return sorted(
        (
            r.target_match["qualified_name"].rsplit("::", 1)[-1],
            r.properties["file_path"],
            r.properties["line"],
            r.properties["function"],
            r.properties.get("via"),
        )
        for r in output.relationships
        if r.type == "READS_ENV"
    )


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonHelperTests(unittest.TestCase):
    def test_calls_the_index_resolves(self):
        self.assertEqual(
            reads(PYTHON, indexed=True),
            [
                # A helper of a helper; a keyword argument to a method.
                ("API_KEY", "app/main.py", 7, "os.environ.get", "required"),
                # Through the implementation of an overloaded helper.
                ("APP_PORT", "app/main.py", 11, "os.environ", "port"),
                ("DATABASE_URL", "app/main.py", 3, "os.environ.get", "env"),
                ("REDIS_URL", "app/main.py", 6, "os.getenv", "value"),
            ],
        )

    def test_no_index_no_calls(self):
        self.assertEqual(reads(PYTHON), [])


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class ScriptHelperTests(unittest.TestCase):
    def test_imported_helper(self):
        self.assertEqual(
            reads(SCRIPTS),
            [("API_BASE", "web/app.ts", 3, "process.env", "env")],
        )


if __name__ == "__main__":
    unittest.main()
