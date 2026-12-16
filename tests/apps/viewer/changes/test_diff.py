"""Marks for what changed between two snapshots (changes.diff)."""

import asyncio
import json
import tempfile
import unittest

from deepthought.apps.viewer.changes.diff import (
    CONTAINS,
    DECLARATIONS,
    FILES,
    HOMES,
    assemble_changes,
    read_changes,
)
from deepthought.apps.viewer.server import ViewServer


def decl(name, file, sha, line=1, kind="Function"):
    return {"name": name, "kind": kind, "file": file, "line": line, "sha": sha}


class AssembleTests(unittest.TestCase):
    def changes(self):
        return assemble_changes(
            "repo",
            "head",
            "base",
            {
                "base": {"svc/a.go": "1", "svc/old.go": "2", "web/x.ts": "3"},
                "head": {"svc/a.go": "1b", "svc/new.go": "4", "web/x.ts": "3"},
            },
            {
                "base": {
                    "a::T": decl("T", "svc/a.go", "t1", kind="Struct"),
                    "a::T.get": decl("T.get", "svc/a.go", "g1", 3, "Method"),
                    "a::T.put": decl("T.put", "svc/a.go", "p1", 9, "Method"),
                    "a::gone": decl("gone", "svc/a.go", "x"),
                    "old::f": decl("f", "svc/old.go", "f"),
                },
                "head": {
                    "a::T": decl("T", "svc/a.go", "t2", kind="Struct"),
                    "a::T.get": decl("T.get", "svc/a.go", "g2", 3, "Method"),
                    "a::T.put": decl("T.put", "svc/a.go", "p1", 9, "Method"),
                    "new::h": decl("h", "svc/new.go", "h"),
                },
            },
            [("a::T", "a::T.get"), ("a::T", "a::T.put")],
            {
                "svc/a.go": ["svc-component", "svc-deploy"],
                "svc/old.go": ["svc-component"],
                "svc/new.go": ["svc-component"],
            },
        )

    def test_files_and_declarations(self):
        view = self.changes()
        self.assertEqual(
            view["files"],
            [
                {"path": "svc/a.go", "change": "changed"},
                {"path": "svc/new.go", "change": "added"},
                {"path": "svc/old.go", "change": "removed"},
            ],
        )
        # The struct around the changed method holds the change; it is
        # not counted again. A file removed takes its declarations with it.
        self.assertEqual(
            [(d["name"], d["change"]) for d in view["declarations"]],
            [
                ("T.get", "changed"),
                ("gone", "removed"),
                ("h", "added"),
                ("f", "removed"),
            ],
        )
        self.assertEqual(view["summary"], {"files": 3, "declarations": 4})

    def test_marks_follow_box_ids(self):
        marks = self.changes()["marks"]
        self.assertEqual(marks["a::T.get"]["words"], "changed")
        self.assertEqual(
            marks["a::T"],
            {"change": "inside", "words": "get", "files": 0, "declarations": 1},
        )
        self.assertNotIn("a::T.put", marks)
        self.assertEqual(marks["svc/new.go"]["words"], "new file")
        self.assertEqual(marks["svc/old.go"]["words"], "file removed")
        self.assertEqual(marks["svc/a.go"]["words"], "get · −1 removed")
        self.assertEqual(marks["svc"]["change"], "inside")
        self.assertEqual(marks["svc-component"]["files"], 3)
        self.assertEqual(marks["svc-component"]["words"], "get, h · −2 removed")
        self.assertEqual(marks["svc-deploy"]["files"], 1)
        # Nothing changed in web: no mark.
        self.assertNotIn("web/x.ts", marks)
        self.assertNotIn("web", marks)

    def test_reads_only_changed_files(self):
        asked = []

        async def rows(query, repo, snapshot, **parameters):
            asked.append((query, snapshot, parameters.get("files")))
            if query == FILES:
                return [
                    {"path": "a.py", "sha": snapshot},
                    {"path": "b.py", "sha": "same"},
                ]
            if query == DECLARATIONS:
                return [{"qualified_name": "a::f", **decl("f", "a.py", snapshot)}]
            if query == HOMES:
                return [{"path": "a.py", "component": "c"}]
            self.assertEqual(query, CONTAINS)
            return []

        view = asyncio.run(read_changes(rows, "repo", "head", "base"))
        self.assertEqual(view["marks"]["c"]["words"], "f")
        self.assertTrue(
            all(files == ["a.py"] for _, _, files in asked if files is not None)
        )


class FakeViews:
    async def changes(self, repo, snapshot, base):
        return {"changes": [repo, snapshot, base]}


class ServerTests(unittest.TestCase):
    def test_endpoint(self):
        server = ViewServer(FakeViews(), app_dir=tempfile.gettempdir())

        def get(target):
            status, _, body = asyncio.run(
                server.respond(f"GET {target} HTTP/1.1\r\n\r\n".encode())
            )
            return status, json.loads(body)

        self.assertEqual(
            get("/api/view/changes?repo=r&snapshot=h&base=b"),
            (200, {"changes": ["r", "h", "b"]}),
        )
        self.assertEqual(get("/api/view/changes?repo=r&snapshot=h")[0], 400)


if __name__ == "__main__":
    unittest.main()
