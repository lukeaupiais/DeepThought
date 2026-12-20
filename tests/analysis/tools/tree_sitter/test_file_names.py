"""Code that names a repository file by path is linked to that file."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import deepthought.analysis  # noqa: F401  (loads the language plugins)
from deepthought.analysis.tools.tree_sitter import file_names

FILES = {
    "go.mod": "module example.com/app\n",
    "internal/db/migrations.go": (
        'package db\n\nimport "embed"\n\n'
        "//go:embed migrations/*\nvar files embed.FS\n"
    ),
    "internal/db/pg.go": (
        'package db\n\nimport "fmt"\n\n'
        'var steps = []string{"postgres/0001_init", "postgres/0002_more"}\n\n'
        'type Row struct {\n\tID int `db:"id"`\n}\n\n'
        'func main() { fmt.Println("hello.world") }\n'
    ),
    "internal/db/migrations/postgres/0001_init.up.sql": "CREATE TABLE a (id int);\n",
    "internal/db/migrations/postgres/0002_more.up.sql": "ALTER TABLE a ADD b int;\n",
    "app/settings.py": (
        '"""Reads config.json."""\n\n'
        "import json\n\n\n"
        "def load(name):\n"
        '    open("config.json").read()\n'
        '    open(f"{name}.json").read()\n'
        '    return open("../data/seed.csv")\n'
    ),
    "app/config.json": "{}\n",
    "data/seed.csv": "a,b\n",
    "web/src/main.ts": (
        "import { run } from './run';\n"
        "export * from './run';\n"
        "const page = () => import('./views/Home.vue');\n"
        "const icon = `assets/logo.svg`;\n"
        "const url = 'https://example.com/a.js';\n"
    ),
    "web/src/run.ts": "export function run() {}\n",
    "web/src/views/Home.vue": "<template><p/></template>\n",
    "web/src/assets/logo.svg": "<svg/>\n",
}

LANGUAGES = {".go": "go", ".py": "python", ".ts": "typescript"}


class FileNamesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for path, text in FILES.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text)
        coverage = [
            SimpleNamespace(file=path, language=LANGUAGES[suffix], status="analyzed")
            for path in FILES
            if (suffix := Path(path).suffix) in LANGUAGES
        ]
        self.found = file_names.resolve(self.root, coverage)

    def links(self, file):
        return sorted(
            (item.kind, item.text, item.target, item.completed)
            for item in self.found
            if item.file == file
        )

    def test_embed_patterns_name_each_matched_file(self):
        self.assertEqual(
            self.links("internal/db/migrations.go"),
            [
                (
                    "pattern",
                    "migrations/*",
                    "internal/db/migrations/postgres/0001_init.up.sql",
                    False,
                ),
                (
                    "pattern",
                    "migrations/*",
                    "internal/db/migrations/postgres/0002_more.up.sql",
                    False,
                ),
            ],
        )

    def test_names_resolve_in_embedded_folders_with_extensions_added(self):
        self.assertEqual(
            self.links("internal/db/pg.go"),
            [
                (
                    "path",
                    "postgres/0001_init",
                    "internal/db/migrations/postgres/0001_init.up.sql",
                    True,
                ),
                (
                    "path",
                    "postgres/0002_more",
                    "internal/db/migrations/postgres/0002_more.up.sql",
                    True,
                ),
            ],
        )

    def test_python_strings_resolve_from_the_folder_then_upwards(self):
        self.assertEqual(
            self.links("app/settings.py"),
            [
                ("path", "../data/seed.csv", "data/seed.csv", False),
                ("path", "config.json", "app/config.json", False),
            ],
        )

    def test_script_imports_are_left_to_the_import_edges(self):
        self.assertEqual(
            self.links("web/src/main.ts"),
            [
                ("path", "./views/Home.vue", "web/src/views/Home.vue", False),
                ("path", "assets/logo.svg", "web/src/assets/logo.svg", False),
            ],
        )

    def test_lines_are_those_of_the_name(self):
        named = [i for i in self.found if i.text == "config.json"]
        self.assertEqual([(i.line, i.column) for i in named], [(7, 9)])
        embedded = [i for i in self.found if i.kind == "pattern"]
        self.assertEqual({i.line for i in embedded}, {6})


if __name__ == "__main__":
    unittest.main()
