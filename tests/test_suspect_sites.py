"""Places that look like a link no reader made (SuspectSite): path-shaped
strings handed to calls, names handed to method calls of several names in
several files, the whole environment read at once; and the answers that
list those naming what they reach."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.query import suspects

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


if __name__ == "__main__":
    unittest.main()
