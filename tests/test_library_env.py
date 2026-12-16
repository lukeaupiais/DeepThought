"""Environment variables the code an installed Python or JavaScript package's
symbol runs reads (deepthought.analysis.tools.components.library_env), and the
references
that read them through the package (environment_reads.indexed_library_reads)."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from deepthought.analysis.tools.components.library_env import (
    javascript_symbol_env,
    python_symbol_env,
    symbol_key,
    symbol_package,
)
from deepthought.core.models import Reference
from deepthought.analysis.tools.service_contracts.environment.environment_reads import (
    indexed_library_reads,
)

JAVASCRIPT = importlib.util.find_spec("tree_sitter_javascript") is not None


def _write(root, files):
    for name, content in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


class SymbolTests(unittest.TestCase):
    def test_package_and_key_of_a_global_symbol(self):
        symbol = "scip-python python example-client 1.0 `client`/Client#"
        self.assertEqual(symbol_package(symbol), ("python", "example-client"))
        self.assertEqual(
            symbol_key(symbol), ("python", "example-client", "`client`/Client#")
        )
        self.assertEqual(
            symbol_package("scip-typescript npm @scope/lib 2.1.0 `index.d.ts`/f()."),
            ("npm", "@scope/lib"),
        )
        self.assertIsNone(symbol_package("local 3"))


PYTHON_DISTRIBUTION = {
    "example_client-1.0.dist-info/METADATA": (
        "Metadata-Version: 2.1\nName: Example_Client\nVersion: 1.0\n"
    ),
    "example_client-1.0.dist-info/RECORD": (
        "example_client/__init__.py,,\n"
        "example_client/names.py,,\n"
        "example_client/base.py,,\n"
        "example_client/client.py,,\n"
        "example_client/tests/test_client.py,,\n"
    ),
    "example_client/__init__.py": "from example_client.client import *\n",
    "example_client/names.py": 'EMULATOR: str = "CLIENT_EMULATOR_HOST"\n',
    "example_client/base.py": (
        "import os\n"
        "from .names import EMULATOR\n\n"
        "class Base:\n"
        "    def __init__(self):\n"
        "        self.host = os.getenv(EMULATOR)\n"
    ),
    "example_client/client.py": (
        "import os\n"
        "from os import environ\n"
        "from typing import TYPE_CHECKING\n"
        "from .base import Base\n\n"
        "class Client(Base):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        "        self.key = _key()\n\n"
        "    def debug(self):\n"
        '        return os.environ.get("CLIENT_DEBUG")\n\n'
        "def _key():\n"
        '    return environ["CLIENT_KEY"]\n\n'
        "def _connect():\n"
        "    return Client()\n\n"
        "if TYPE_CHECKING:\n"
        "    connect = None\n"
        "else:\n"
        "    connect = (lambda: _connect)()\n"
    ),
    "example_client/tests/test_client.py": (
        'import os\nos.environ["CLIENT_TEST_ONLY"]\n'
    ),
}


class DescriptorTests(unittest.TestCase):
    def test_an_empty_backticked_name_is_read(self):
        from deepthought.analysis.tools.components.library_env import _split

        self.assertEqual(
            _split("`lib/index.d.ts`/``#run()."),
            ("lib/index.d.ts", [("", "#"), ("run", "().")]),
        )


class PythonPackageTests(unittest.TestCase):
    def test_reads_the_symbols_function_reaches_inside_the_distribution(self):
        with tempfile.TemporaryDirectory() as site:
            _write(site, PYTHON_DISTRIBUTION)
            found = python_symbol_env(
                site,
                {
                    "example-client": {
                        "`example_client.client`/Client#",
                        "`example_client.client`/Client#debug().",
                        "`example_client`/connect().",
                        "`example_client.names`/EMULATOR.",
                    },
                    # scip-python files a name it read from a type-checking
                    # stub under the workspace: the installed module that
                    # defines it is read.
                    "workspace": {"`example_client.client`/connect#"},
                },
            )
        constructed = [
            ["CLIENT_EMULATOR_HOST", "example_client/base.py:6", "call"],
            ["CLIENT_KEY", "example_client/client.py:15", "call"],
        ]
        # Constructing the client runs its and its base's __init__, not
        # debug(); connect() is bound at run time to a function calling the
        # constructor; a constant read nowhere reaches nothing.
        self.assertEqual(
            found,
            {
                "example-client": {
                    "`example_client.client`/Client#": constructed,
                    "`example_client.client`/Client#debug().": [
                        ["CLIENT_DEBUG", "example_client/client.py:12", "call"]
                    ],
                    "`example_client`/connect().": constructed,
                },
                "workspace": {"`example_client.client`/connect#": constructed},
            },
        )


@unittest.skipUnless(JAVASCRIPT, "tree-sitter-javascript is not installed")
class JavascriptPackageTests(unittest.TestCase):
    def test_reads_the_symbols_function_reaches_inside_the_package(self):
        with tempfile.TemporaryDirectory() as root:
            _write(
                root,
                {
                    "node_modules/@scope/lib/lib/client.d.ts": (
                        "export declare function connect(): void;\n"
                    ),
                    "node_modules/@scope/lib/lib/client.js": (
                        'const { address } = require("./address");\n'
                        'const tools = require("./tools");\n'
                        "if (process.env.LIB_TRACE) {}\n"
                        "function connect() {\n"
                        "  return address() + tools.port();\n"
                        "}\n"
                        "function unused() {\n"
                        "  return process.env.LIB_UNUSED;\n"
                        "}\n"
                        "exports.connect = connect;\n"
                    ),
                    "node_modules/@scope/lib/lib/address.js": (
                        "exports.address = function () {\n"
                        "  return process.env['LIB_HOST'];\n"
                        "};\n"
                    ),
                    "node_modules/@scope/lib/lib/tools.js": (
                        "exports.port = () => process.env.LIB_PORT;\n"
                        "exports.other = () => process.env.LIB_OTHER;\n"
                    ),
                    "node_modules/@scope/lib/test/client.test.js": (
                        "process.env.LIB_TEST_ONLY;\n"
                    ),
                },
            )
            found = javascript_symbol_env(
                [root], {"@scope/lib": {"`lib/client.d.ts`/connect()."}}
            )
        self.assertEqual(
            found,
            {
                "@scope/lib": {
                    "`lib/client.d.ts`/connect().": [
                        ["LIB_HOST", "@scope/lib/lib/address.js:2", "call"],
                        ["LIB_PORT", "@scope/lib/lib/tools.js:1", "call"],
                        # Read when the file loads, at the import.
                        ["LIB_TRACE", "@scope/lib/lib/client.js:3", "load"],
                    ]
                }
            },
        )


class IndexedLibraryReadTests(unittest.TestCase):
    def test_imports_read_what_loading_reads_and_uses_what_calls_reach(self):
        symbol = "scip-python python example-client 1.0 `example_client`/Client#"
        module = "scip-python python example-client 1.0 `example_client`/"
        other = "scip-python python example-client 1.0 `example_client`/VERSION."
        content = (
            b"from example_client import Client\n"
            b"import example_client\n\n"
            b"def connect():\n"
            b"    return Client(), example_client.VERSION\n"
        )

        def reference(ordinal, native, line, column):
            return Reference(
                f"r{ordinal}", "app/db.py", native, line, column, line, column + 6
            )

        index = SimpleNamespace(
            library_env={
                ("python", "example-client", "`example_client`/Client#"): (
                    ("CLIENT_HOST", "example_client/client.py:7", "call"),
                    ("CLIENT_TRACE", "example_client/__init__.py:2", "load"),
                )
            },
            references=(
                reference(1, symbol, 1, 27),
                reference(2, module, 2, 7),
                reference(3, symbol, 5, 11),
                reference(4, other, 5, 36),
            ),
        )
        reads = indexed_library_reads([(index, "digest")], {"app/db.py": content})
        # The import loads the package's file; the call runs its code.
        self.assertEqual(
            [(r.file, r.line, r.name, r.function, r.via) for r in reads],
            [
                (
                    "app/db.py",
                    1,
                    "CLIENT_TRACE",
                    "library os.environ",
                    "example-client example_client/__init__.py:2",
                ),
                (
                    "app/db.py",
                    5,
                    "CLIENT_HOST",
                    "library os.environ",
                    "example-client example_client/client.py:7",
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
