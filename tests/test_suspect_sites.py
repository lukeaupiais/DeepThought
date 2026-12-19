"""Places that look like a link no reader made (SuspectSite): path-shaped
strings handed to calls, names handed to method calls of several names in
several files, the whole environment read at once; and the answers that
list those naming what they reach; literal lists that name routes or
settings (Listing), and the answers naming a list that leaves out a route or
setting whose siblings it names."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts import listings as found
from deepthought.analysis.tools.service_contracts import suspects as suspect_sites
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.query import suspects

from go_stubs import needs_go

READY = all(
    importlib.util.find_spec(name)
    for name in (
        "tree_sitter",
        "tree_sitter_python",
        "tree_sitter_go",
        "tree_sitter_javascript",
    )
)

FILES = {
    "web/client.js": """const api = makeClient();
export function load(id) {
  return api.get(`/api/items/${id}`);
}
export function watch(socket) {
  socket.emit("item-added", 1);
}
for (const key in process.env) { console.log(key); }
""",
    "server/events.js": """export function listen(io) {
  io.on("item-added", () => {});
}
export function title(t) {
  return t.label("item-added", "x");
}
""",
    "tools/env.py": """import os

def settings():
    return {k: v for k, v in os.environ.items() if k.startswith("APP_")}

def one():
    return os.environ.get("APP_ONE")

def fetch(session):
    return session.get("/v1/users/me")
""",
    "cmd/main.go": """package main

import "os"

func main() {
    for _, kv := range os.Environ() {
        println(kv)
    }
    send("/internal/reload")
}
""",
}


def suspect_rows(files):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        output = asyncio.run(ServiceContractTool(root).analyze("r"))
    found = sorted(
        (
            n.properties["kind"],
            n.properties["file_path"],
            n.properties["line"],
            n.properties["text"],
        )
        for n in output.nodes
        if "SuspectSite" in n.labels
    )
    edges = [r for r in output.relationships if r.type == "HAS_SUSPECT_SITE"]
    return found, edges, output.metadata.custom_metrics["suspect_sites"]


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class SuspectSiteTest(unittest.TestCase):
    def test_link_shaped_places_no_reader_linked(self):
        found, edges, counts = suspect_rows(FILES)
        self.assertIn(("path", "web/client.js", 3, "/api/items/{}"), found)
        self.assertIn(("path", "tools/env.py", 10, "/v1/users/me"), found)
        self.assertIn(("path", "cmd/main.go", 9, "/internal/reload"), found)
        # One name handed to calls of two names in two files.
        self.assertIn(("shared_key", "web/client.js", 6, "item-added"), found)
        self.assertIn(("shared_key", "server/events.js", 2, "item-added"), found)
        self.assertIn(("shared_key", "server/events.js", 5, "item-added"), found)
        self.assertIn(("environment_whole", "tools/env.py", 4, "os.environ"), found)
        self.assertIn(("environment_whole", "cmd/main.go", 6, "os.Environ()"), found)
        self.assertIn(("environment_whole", "web/client.js", 8, "process.env"), found)
        # A setting read by its name is linked, not suspect.
        self.assertFalse(any(text == "APP_ONE" for _, _, _, text in found))
        self.assertEqual(len(edges), len(found))
        self.assertEqual(sum(counts.values()), len(found))

    def test_a_name_used_in_one_file_only_is_not_suspect(self):
        found, _, _ = suspect_rows(
            {"a.js": 'x.on("only-here"); x.emit("only-here");\n'}
        )
        self.assertEqual([f for f in found if f[0] == "shared_key"], [])

    def test_two_numbered_files_taking_one_number(self):
        found, edges, _ = suspect_rows(
            {
                "db/migrations/0001_init.up.sql": "create table a (id int);\n",
                "db/migrations/0001_init.down.sql": "drop table a;\n",
                "db/migrations/0002_users.up.sql": "create table u (id int);\n",
                "db/migrations/0003_items.up.sql": "create table i (id int);\n",
                "db/migrations/0003_tags.up.sql": "create table t (id int);\n",
                "db/migrations/migrate.go": "package migrations\n",
            }
        )
        numbered = [f for f in found if f[0] == "sequence_number"]
        self.assertEqual(
            [(f[1], f[3]) for f in numbered],
            [
                (
                    "db/migrations/0003_items.up.sql",
                    "number 3 also taken by 0003_tags.up.sql",
                ),
                (
                    "db/migrations/0003_tags.up.sql",
                    "number 3 also taken by 0003_items.up.sql",
                ),
            ],
        )
        sources = {
            e.source_match["qualified_name"]
            for e in edges
            if e.target_match["qualified_name"].endswith("sequence_number")
        }
        self.assertEqual(
            sources,
            {
                "r::db/migrations/0003_items.up.sql::file",
                "r::db/migrations/0003_tags.up.sql::file",
            },
        )


class SequenceCollisionTest(unittest.TestCase):
    def test_only_folders_numbered_in_order(self):
        found = suspect_sites.sequence_collisions(
            [
                # The halves of one step share its number.
                "m/000606_keys.up.sql",
                "m/000606_keys.down.sql",
                "m/000606_projects.up.sql",
                "m/000607_more.up.sql",
                "m/000608_last.up.sql",
                # A folder with a few numbered files among others is no
                # sequence.
                "docs/1_intro.md",
                "docs/1_setup.md",
                "docs/2_use.md",
                "docs/3_api.md",
                "docs/index.md",
                "docs/faq.md",
                "docs/about.md",
            ]
        )
        self.assertEqual(
            sorted((s.file, s.text) for s in found),
            [
                (
                    "m/000606_keys.down.sql",
                    "number 606 also taken by 000606_projects.up.sql",
                ),
                (
                    "m/000606_keys.up.sql",
                    "number 606 also taken by 000606_projects.up.sql",
                ),
                (
                    "m/000606_projects.up.sql",
                    "number 606 also taken by 000606_keys.down.sql, 000606_keys.up.sql",
                ),
            ],
        )


class PathShapeTest(unittest.TestCase):
    def test_a_long_text_that_is_not_a_path_is_turned_down_at_once(self):
        import time

        from deepthought.analysis.tools.service_contracts.suspects import _is_path

        started = time.monotonic()
        self.assertFalse(
            _is_path("/instance/service-accounts/default/identity?audience=%s")
        )
        self.assertFalse(_is_path("/" + "a" * 60 + "?"))
        self.assertLess(time.monotonic() - started, 1)
        for path in ("/a", "/a/b/", "/items/{id}", "https://x.io/api/v1/items"):
            self.assertTrue(_is_path(path), path)
        for text in ("/", "//a", "/a//b"):
            self.assertFalse(_is_path(text), text)


class PathMatchTest(unittest.TestCase):
    def test_segments(self):
        self.assertEqual(suspects.segments("/api/items/{id}"), ("api", "items", "*"))
        self.assertEqual(suspects.segments("/api/items/:id/"), ("api", "items", "*"))
        self.assertEqual(
            suspects.segments("https://host:8080/api/items/{}?q=1"),
            ("api", "items", "*"),
        )

    def test_matches(self):
        route = suspects.segments("/api/items/{id}")
        self.assertTrue(
            suspects.path_matches(route, suspects.segments("/api/items/{}"))
        )
        # A base address joined in front elsewhere.
        self.assertTrue(suspects.path_matches(route, suspects.segments("/items/{}")))
        self.assertFalse(suspects.path_matches(route, suspects.segments("/{}")))
        self.assertFalse(suspects.path_matches(route, suspects.segments("/users/{}")))

    def test_partly_written_segments_and_closer_routes(self):
        values = suspects.segments("/api/sites/{siteId}/data/values")
        self.assertEqual(
            suspects.segments("/sites/{}/goals{}"), ("sites", "*", "goals*")
        )
        self.assertFalse(
            suspects.path_matches(values, suspects.segments("/sites/{}/goals{}"))
        )
        # Only a route's variable segments take any written text: a
        # written-out name in a variable's place is no match on its own.
        self.assertFalse(
            suspects.path_matches(values, suspects.segments("/sites/{}/{}"))
        )
        other = suspects.segments("/api/sites/{siteId}/values")
        written = suspects.segments("/sites/{}/values")
        self.assertGreater(
            suspects.path_score(other, written), suspects.path_score(values, written)
        )


class LookHereTest(unittest.TestCase):
    def test_lists_suspects_naming_what_is_reached(self):
        async def rows(tx, query, **parameters):
            if query == suspects._REACHED:
                return [
                    {
                        "labels": ["HttpRoute"],
                        "path": "GET /api/items/{id}",
                        "name": None,
                    },
                    {
                        "labels": ["MessageDestination"],
                        "path": "x",
                        "name": "item-added",
                    },
                ]
            if query == suspects._FILES:
                return [{"file": "web/client.js"}]
            if query == suspects._ROUTES:
                return [{"path": "GET /api/items/{id}"}, {"path": "GET /api/items/new"}]
            return [
                {"kind": "path", "text": "/api/items/{}", "file": "a.js", "line": 3},
                {"kind": "path", "text": "/users", "file": "b.js", "line": 4},
                # Names another route more closely.
                {"kind": "path", "text": "/api/items/new", "file": "d.js", "line": 5},
                {"kind": "shared_key", "text": "item-added", "file": "c.js", "line": 2},
            ]

        found, more = asyncio.run(suspects.look_here(None, ["1"], "r", "s", rows=rows))
        self.assertEqual(more, 0)
        self.assertEqual(
            [(r["file"], r["line"]) for r in found], [("a.js", 3), ("c.js", 2)]
        )
        lines = suspects.lines(found, more)
        self.assertTrue(lines[0].startswith("a.js:3 writes '/api/items/{}'"))

    def test_lists_a_reached_file_taking_another_files_number(self):
        async def rows(tx, query, **parameters):
            if query == suspects._REACHED:
                return []
            if query == suspects._FILES:
                return [{"file": "m/0003_items.up.sql"}]
            if query == suspects._MATCHING:
                self.assertEqual(parameters["files"], ["m/0003_items.up.sql"])
                return [
                    {
                        "kind": "sequence_number",
                        "text": "number 3 also taken by 0003_tags.up.sql",
                        "file": "m/0003_items.up.sql",
                        "line": 1,
                    }
                ]
            return []

        found, more = asyncio.run(suspects.look_here(None, ["1"], "r", "s", rows=rows))
        lines = suspects.lines(found, more)
        self.assertEqual(len(lines), 1)
        self.assertIn("number 3 also taken by 0003_tags.up.sql", lines[0])


LISTING_FILES = {
    "web/server.js": """const express = require("express");
const app = express();
app.get("/api/v1/client/:id", (req, res) => res.send("a"));
app.post("/api/v1/client/:id/responses", (req, res) => res.send("b"));
app.get("/api/v3/hooks/:token", (req, res) => res.send("c"));
app.get("/health", (req, res) => res.send("ok"));
const PUBLIC = {
  API: [/^\\/api\\/v[12]\\/client\\//],
  COMMON: [/^\\/health$/, "/static/"],
};
const COLORS = ["red", "green", "blue"];
const key = process.env.APP_KEY;
const url = process.env.APP_URL;
const debug = process.env.APP_DEBUG;
const PASSED = ["APP_KEY", "APP_URL"];
module.exports = { PUBLIC, COLORS, PASSED };
""",
    "svc/main.py": """import os
from fastapi import FastAPI
app = FastAPI()

@app.get("/items/{item_id}")
def item(item_id: int):
    return {}

@app.get("/items")
def items():
    return []

OPEN = ("/items", "/docs")
WORDS = ["/not", "a", "list", "of", "paths"]
""",
    "cmd/main.go": """package main

import (
    "net/http"
    "os"
)

func main() {
    http.HandleFunc("/v1/users", nil)
    http.HandleFunc("/v1/users/me", nil)
    _ = os.Getenv("GO_HOST")
    _ = os.Getenv("GO_PORT")
    passed := map[string]bool{"GO_HOST": true, "GO_PORT": true}
    skip := []string{"/v1/users/", "/metrics"}
    _, _ = passed, skip
}
""",
}


def listing_rows(files):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        output = asyncio.run(ServiceContractTool(root).analyze("r"))
    nodes = {
        n.properties["qualified_name"]: n.properties
        for n in output.nodes
        if "Listing" in n.labels
    }
    targets = {
        n.properties["qualified_name"]: n.properties.get("path")
        or n.properties.get("name")
        for n in output.nodes
        if "HttpRoute" in n.labels or "EnvironmentVariable" in n.labels
    }
    listed = {}
    for r in output.relationships:
        if r.type == "LISTS":
            p = nodes[r.source_match["qualified_name"]]
            listed.setdefault((p["kind"], p["file_path"], p["line"]), set()).add(
                targets[r.target_match["qualified_name"]]
            )
    holders = [r for r in output.relationships if r.type == "HAS_LISTING"]
    return listed, holders, output.metadata.custom_metrics["listings"]


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ListingTest(unittest.TestCase):
    def test_lists_naming_routes_and_settings(self):
        listed, holders, counts = listing_rows(LISTING_FILES)
        # Nested lists of patterns read as one list; a pattern names the
        # routes it matches.
        self.assertEqual(
            listed[("route", "web/server.js", 7)],
            {"/api/v1/client/{var}", "/api/v1/client/{var}/responses", "/health"},
        )
        self.assertEqual(
            listed[("environment", "web/server.js", 15)], {"APP_KEY", "APP_URL"}
        )
        self.assertEqual(listed[("route", "svc/main.py", 13)], {"/items"})
        # A prefix names the routes under it; map keys name settings.
        self.assertEqual(
            listed[("route", "cmd/main.go", 14)], {"/v1/users", "/v1/users/me"}
        )
        self.assertEqual(
            listed[("environment", "cmd/main.go", 13)], {"GO_HOST", "GO_PORT"}
        )
        # A list of other strings is no listing.
        self.assertNotIn(("route", "svc/main.py", 14), listed)
        self.assertEqual(len(holders), len(listed))
        self.assertEqual(sum(counts.values()), len(listed))

    @needs_go
    def test_configuration_keys_are_no_settings_list(self):
        # The keys a decoded file sets are configuration keys, not
        # environment variables: a list of the same words lists neither.
        listed, holders, _ = listing_rows(
            {
                "go.mod": "module example.com/lt\n\ngo 1.22\n",
                "main.go": """package main

import (
\t"encoding/json"
\t"fmt"
\t"os"
)

type Config struct {
\tPath string `json:"path"`
\tName string `json:"name"`
}

var fields = []string{"path", "name"}

func main() {
\tdata, _ := os.ReadFile("config.json")
\tvar c Config
\t_ = json.Unmarshal(data, &c)
\tfmt.Println(c.Path, c.Name, fields)
}
""",
            }
        )
        self.assertEqual((listed, holders), ({}, []))


class EntryTest(unittest.TestCase):
    def test_paths_prefixes_globs_and_patterns(self):
        route = found._segments("/api/items/{id}")
        self.assertTrue(found._matches_path("/api/items/{id}", route))
        self.assertTrue(found._matches_path("/api/items/:x", route))
        self.assertTrue(found._matches_path("/api/", route))
        self.assertTrue(found._matches_path("/api/*", route))
        self.assertTrue(found._matches_path("/api/**", route))
        self.assertFalse(found._matches_path("/api", route))
        self.assertFalse(found._matches_path("/users/", route))
        test = found._route_entry(r"^\/api\/items\/[^/]+$", True)
        self.assertTrue(test(route))
        self.assertIsNone(found._route_entry("red", True))
        self.assertIsNone(found._route_entry("(", True))


class BelongsInTest(unittest.TestCase):
    def test_names_lists_that_leave_out_what_is_reached(self):
        async def rows(tx, query, **parameters):
            if query == suspects._LIST_REACHED:
                return [
                    {"id": "r", "route": True, "name": "/api/v3/hooks/{t}"},
                    {"id": "v", "route": False, "name": "APP_DEBUG"},
                ]
            if query == suspects._PACKAGE_LISTS:
                return [
                    {
                        "file": "pnpm-workspace.yaml",
                        "subject": "workers/socket",
                        "siblings": ["workers/observer"],
                    }
                ]
            if query == suspects._ROUTE_LISTINGS:
                return [
                    {
                        "file": "web/server.js",
                        "line": 7,
                        "members": [
                            {
                                "id": "a",
                                "path": "/api/v1/client/{id}",
                                "service": None,
                                "entry": r"^\/api\/v[12]\/client\/",
                            },
                            {
                                "id": "b",
                                "path": "/health",
                                "service": None,
                                "entry": None,
                            },
                            # Another service's route is no sibling.
                            {
                                "id": "c",
                                "path": "/api/v2/other",
                                "service": "billing",
                                "entry": None,
                            },
                        ],
                    },
                    # A list already naming the route leaves nothing out.
                    {
                        "file": "web/other.js",
                        "line": 3,
                        "members": [
                            {
                                "id": "r",
                                "path": "/api/v3/hooks/{t}",
                                "service": None,
                                "entry": None,
                            },
                            {
                                "id": "a",
                                "path": "/api/v1/client/{id}",
                                "service": None,
                                "entry": None,
                            },
                        ],
                    },
                ]
            return [
                {
                    "file": "web/server.js",
                    "line": 15,
                    "siblings": ["APP_KEY", "APP_URL"],
                    "entries": [],
                }
            ]

        out, more = asyncio.run(suspects.belongs_in(None, ["1"], "r", "s", rows=rows))
        self.assertEqual(more, 0)
        # A package beside the changed one that its workspace leaves out.
        self.assertEqual(out[0]["subject"], "workers/socket")
        # Only routes that share the first path segment are siblings.
        self.assertEqual(out[1]["siblings"], ["/api/v1/client/{id}"])
        self.assertEqual(out[1]["entries"], [r"^\/api\/v[12]\/client\/"])
        self.assertEqual(len(out), 3)
        self.assertEqual(out[2]["siblings"], ["APP_KEY", "APP_URL"])
        text = suspects.belongs_in_lines(out, more)
        self.assertEqual(
            text[0],
            "pnpm-workspace.yaml:1 lists workers/observer but not workers/socket: "
            "decide whether it belongs there",
        )
        self.assertIn("web/server.js:7 lists /api/v1/client/{id} but not", text[1])
        self.assertIn("but not APP_DEBUG", text[2])


class WorkspaceMemberTest(unittest.TestCase):
    def test_packages_left_out_beside_listed_siblings(self):
        from deepthought.analysis.tools.components import workspaces

        files = {
            "pnpm-workspace.yaml": "packages:\n  - 'apps/*'\n  - '!**/test/**'\n"
            "  - 'workers/observer'\n  - 'workers/resolver'\n",
            "package.json": '{"workspaces": ["libs/*"]}',
            "Cargo.toml": '[workspace]\nmembers = ["crates/a"]\nexclude = ["crates/b"]\n',
            "go.work": "go 1.22\n\nuse (\n\t./svc/one\n\t// ./svc/old\n)\n",
        }
        packages = [
            ("apps/web", "node_package"),
            ("apps/web/test/fixture", "node_package"),
            ("workers/observer", "node_package"),
            ("workers/resolver", "node_package"),
            ("workers/socket", "node_package"),
            ("examples/demo", "node_package"),
            ("crates/a", "cargo_package"),
            ("crates/b", "cargo_package"),
            ("crates/c", "cargo_package"),
            ("svc/one", "go_module"),
            ("svc/two", "go_module"),
        ]
        found = sorted(
            (x.workspace, x.root, x.siblings)
            for x in workspaces.left_out(files, packages)
        )
        self.assertEqual(
            found,
            [
                ("Cargo.toml", "crates/c", ("crates/a",)),
                ("go.work", "svc/two", ("svc/one",)),
                (
                    "pnpm-workspace.yaml",
                    "workers/socket",
                    ("workers/observer", "workers/resolver"),
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
