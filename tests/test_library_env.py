"""Environment variables installed Python and JavaScript packages read in
their own code (deepthought.library_env), and the references that read them
through the package (environment_reads.indexed_library_reads)."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from deepthought.library_env import (
    javascript_package_env,
    python_package_env,
    symbol_package,
)
from deepthought.models import Reference
from deepthought.service_contracts.environment_reads import indexed_library_reads


def _write(root, files):
    for name, content in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


class SymbolPackageTests(unittest.TestCase):
    def test_manager_and_package_of_a_global_symbol(self):
        self.assertEqual(
            symbol_package("scip-python python example-client 1.0 `client`/Client#"),
            ("python", "example-client"),
        )
        self.assertEqual(
            symbol_package("scip-typescript npm @scope/lib 2.1.0 `index.d.ts`/f()."),
            ("npm", "@scope/lib"),
        )
        self.assertIsNone(symbol_package("local 3"))


class PythonPackageTests(unittest.TestCase):
    def test_reads_by_literal_and_by_the_distributions_constant(self):
        with tempfile.TemporaryDirectory() as site:
            _write(
                site,
                {
                    "example_client-1.0.dist-info/METADATA": (
                        "Metadata-Version: 2.1\nName: Example_Client\nVersion: 1.0\n"
                    ),
                    "example_client-1.0.dist-info/RECORD": (
                        "example_client/__init__.py,,\n"
                        "example_client/names.py,,\n"
                        "example_client/client.py,,\n"
                        "example_client/tests/test_client.py,,\n"
                    ),
                    "example_client/__init__.py": "",
                    "example_client/names.py": 'EMULATOR = "CLIENT_EMULATOR_HOST"\n',
                    "example_client/client.py": (
                        "import os\nfrom os import environ\n"
                        "from .names import EMULATOR\n\n"
                        "class Client:\n"
                        "    def __init__(self):\n"
                        "        self.host = os.getenv(EMULATOR)\n"
                        '        self.key = environ["CLIENT_KEY"]\n'
                        '        self.debug = os.environ.get("CLIENT_DEBUG")\n'
                    ),
                    "example_client/tests/test_client.py": (
                        'import os\nos.environ["CLIENT_TEST_ONLY"]\n'
                    ),
                },
            )
            found = python_package_env(site, {"example-client", "other"})
        self.assertEqual(
            found,
            {
                "example-client": [
                    ["CLIENT_DEBUG", "example_client/client.py:9"],
                    ["CLIENT_EMULATOR_HOST", "example_client/client.py:7"],
                    ["CLIENT_KEY", "example_client/client.py:8"],
                ]
            },
        )


class JavascriptPackageTests(unittest.TestCase):
    def test_process_env_reads_of_a_named_package(self):
        with tempfile.TemporaryDirectory() as root:
            _write(
                root,
                {
                    "node_modules/@scope/lib/lib/client.js": (
                        "const host = process.env.LIB_HOST;\n"
                        "const key = process.env['LIB_KEY'];\n"
                    ),
                    "node_modules/@scope/lib/test/client.test.js": (
                        "process.env.LIB_TEST_ONLY;\n"
                    ),
                    "node_modules/@scope/lib/node_modules/dep/index.js": (
                        "process.env.DEP_ONLY;\n"
                    ),
                    "node_modules/unnamed/index.js": "process.env.UNNAMED;\n",
                },
            )
            found = javascript_package_env([root], {"@scope/lib", "absent"})
        self.assertEqual(
            found,
            {
                "@scope/lib": [
                    ["LIB_HOST", "@scope/lib/lib/client.js:1"],
                    ["LIB_KEY", "@scope/lib/lib/client.js:2"],
                ]
            },
        )


class IndexedLibraryReadTests(unittest.TestCase):
    def test_references_outside_import_lines_read_through_the_package(self):
        symbol = "scip-python python example-client 1.0 `example_client`/Client#"
        module = "scip-python python example-client 1.0 `example_client`/"
        content = (
            b"from example_client import Client\n"
            b"import example_client\n\n"
            b"def connect():\n"
            b"    return Client()\n"
        )

        def reference(ordinal, native, line, column):
            return Reference(
                f"r{ordinal}", "app/db.py", native, line, column, line, column + 6
            )

        index = SimpleNamespace(
            library_env={
                ("python", "example-client"): (
                    ("CLIENT_HOST", "example_client/client.py:7"),
                )
            },
            references=(
                reference(1, symbol, 1, 27),
                reference(2, module, 2, 7),
                reference(3, symbol, 5, 11),
            ),
        )
        reads = indexed_library_reads([(index, "digest")], {"app/db.py": content})
        self.assertEqual(
            [(r.file, r.line, r.name, r.function, r.via) for r in reads],
            [
                (
                    "app/db.py",
                    5,
                    "CLIENT_HOST",
                    "library os.environ",
                    "example-client example_client/client.py:7",
                )
            ],
        )

    def test_reads_count_in_the_folder_of_the_symbols_file_and_below(self):
        def symbol(path):
            return f"scip-typescript npm web 1.0 `{path}`/Link#"

        index = SimpleNamespace(
            library_env={
                ("npm", "web"): (
                    ("WEB_BUILD_MODE", "web/dist/build/static-info.js:3"),
                    ("WEB_ORIGIN", "web/dist/client/link.js:9"),
                    ("WEB_ORIGIN", "web/dist/client/router/index.js:2"),
                )
            },
            references=(
                Reference(
                    "r1", "app/page.ts", symbol("dist/client/link.d.ts"), 3, 4, 3, 8
                ),
                Reference("r2", "app/page.ts", symbol("index.d.ts"), 4, 4, 4, 8),
            ),
        )
        content = b"// page\n\nconst a = Link;\nconst b = Link;\n"
        reads = indexed_library_reads([(index, "digest")], {"app/page.ts": content})
        self.assertEqual(
            [(r.line, r.name, r.function, r.via) for r in reads],
            [
                (
                    3,
                    "WEB_ORIGIN",
                    "library process.env",
                    "web web/dist/client/link.js:9",
                ),
                (
                    4,
                    "WEB_BUILD_MODE",
                    "library process.env",
                    "web web/dist/build/static-info.js:3",
                ),
                (
                    4,
                    "WEB_ORIGIN",
                    "library process.env",
                    "web web/dist/client/link.js:9",
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
