"""Saved files read alone and marked before the re-index lands."""

import asyncio
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.engine.orchestrator import analyze_repository
from deepthought.apps.viewer.changes.diff import read_changes
from deepthought.apps.viewer.changes.quick import overlay, read_saved

from .test_live import Store, git, repository, until, watcher

PY = "class Box:\n    def size(self):\n        return 1\n\n\ndef make():\n    return Box()\n"
GO = "package b\n\ntype T struct{}\n\nfunc (t T) Run() int { return 1 }\n"
TS = "export function show(x: number) {\n  return x + 1;\n}\n"


def write(root, files):
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)


class ReadSavedTests(unittest.TestCase):
    def test_reads_equal_a_full_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root, {"a.py": PY, "b/b.go": GO, "web/show.ts": TS})
            sources = {}
            full = analyze_repository(root, repository_id="repo", sources=sources)
            reads = read_saved(root, "repo", ["a.py", "b/b.go", "web/show.ts"])
            self.assertEqual(sorted(reads), ["a.py", "b/b.go", "web/show.ts"])
            for definition in full.definitions:
                name = f"repo::{definition.file}::{definition.symbol}::{definition.id}"
                read = reads[definition.file]["declarations"][name]
                self.assertEqual(read["kind"], definition.kind)
                self.assertEqual(read["line"], definition.line)
                self.assertEqual(
                    read["sha"],
                    sources[definition.file][definition.id]["source_sha256"],
                )
            names = {row["name"]: q for q, row in reads["a.py"]["declarations"].items()}
            self.assertEqual(
                reads["a.py"]["contains"], [(names["Box"], names["Box.size"])]
            )

    def test_gone_and_unread_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root, {"a.py": PY, "notes.txt": "hi"})
            kept = {}
            reads = read_saved(
                root, "repo", [("a.py", (1, 1)), ("notes.txt", (2, 2)), "gone.py"]
            )
            self.assertIsNone(reads["gone.py"])
            self.assertNotIn("notes.txt", reads)
            first = read_saved(root, "repo", [("a.py", (1, 1))], kept=kept)
            (root / "a.py").write_text("x = 1\n")
            # The same stamp reads as before: the file is not parsed again.
            self.assertEqual(
                read_saved(root, "repo", [("a.py", (1, 1))], kept=kept), first
            )
            self.assertNotEqual(
                read_saved(root, "repo", [("a.py", (1, 2))], kept=kept), first
            )


class OverlayTests(unittest.TestCase):
    def test_a_read_file_replaces_its_rows(self):
        old = {"qualified_name": "r::a.py::f::1", "file": "a.py", "sha": "o"}
        other = {"qualified_name": "r::b.go::T.Run::2", "file": "b.go", "sha": "x"}
        new = {"qualified_name": "r::a.py::g::3", "file": "a.py", "sha": "n"}
        files, declarations, contains = overlay(
            "r",
            {"a.py": "1", "b.go": "2", "c.py": "3"},
            {old["qualified_name"]: old, other["qualified_name"]: other},
            [
                ("r::a.py::C::0", "r::a.py::f::1"),
                ("r::b.go::T::5", "r::b.go::T.Run::2"),
            ],
            {
                "a.py": {
                    "sha": "9",
                    "declarations": {new["qualified_name"]: new},
                    "contains": [("r::a.py::C::0", "r::a.py::g::3")],
                },
                "c.py": None,
            },
        )
        self.assertEqual(files, {"a.py": "9", "b.go": "2"})
        self.assertEqual(sorted(declarations), ["r::a.py::g::3", "r::b.go::T.Run::2"])
        self.assertEqual(
            contains,
            [
                ("r::b.go::T::5", "r::b.go::T.Run::2"),
                ("r::a.py::C::0", "r::a.py::g::3"),
            ],
        )


class ReadChangesTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_reads_mark_before_the_index(self):
        """A saved file read alone is marked over the snapshot's rows as a
        re-index of it would mark it."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root, {"a.py": PY})
            sources = {}
            full = analyze_repository(root, repository_id="repo", sources=sources)

            def rows_of(result, found):
                return {
                    "files": [{"path": "a.py", "sha": result.coverage[0].digest}],
                    "declarations": [
                        {
                            "qualified_name": f"repo::{d.file}::{d.symbol}::{d.id}",
                            "name": d.symbol,
                            "kind": d.kind,
                            "file": d.file,
                            "line": d.line,
                            "sha": found[d.file][d.id]["source_sha256"],
                        }
                        for d in result.definitions
                    ],
                }

            snapshots = {"base": rows_of(full, sources), "head": rows_of(full, sources)}

            async def rows(query, repo_url, snapshot, **parameters):
                if (
                    "File {" in query
                    and "Symbol" not in query
                    and "Component" not in query
                ):
                    return snapshots[snapshot]["files"]
                if "source_sha256 AS sha" in query:
                    return [
                        r
                        for r in snapshots[snapshot]["declarations"]
                        if r["file"] in parameters["files"]
                    ]
                return []

            (root / "a.py").write_text(PY.replace("return 1", "return 2"))
            saved = read_saved(root, "repo", ["a.py"])
            view = await read_changes(rows, "repo", "head", "base", saved=saved)
            self.assertEqual(view["read_since"], ["a.py"])
            self.assertEqual(view["files"], [{"path": "a.py", "change": "changed"}])
            changed = [d["name"] for d in view["declarations"]]
            self.assertEqual(changed, ["Box.size"])
            # The class holding the method is marked as holding changes.
            box = next(
                r["qualified_name"]
                for r in snapshots["head"]["declarations"]
                if r["name"] == "Box"
            )
            self.assertEqual(view["marks"][box]["change"], "inside")
            # Without reads, the snapshots alone show nothing changed.
            plain = await read_changes(rows, "repo", "head", "base")
            self.assertEqual(plain["files"], [])
            self.assertNotIn("read_since", plain)


class Slow(Store):
    """A store whose second and later index waits until released."""

    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()
        self.started = 0

    async def index(self, command):
        self.started += 1
        if self.started > 1:
            await self.release.wait()
        return await super().index(command)


class WatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_saves_are_read_while_the_index_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = repository(directory)
            store = Slow()
            live = watcher(root, store)
            task = asyncio.ensure_future(live.run())
            try:
                await until(lambda: live.state == "ready")
                first = live.snapshot_id
                (root / "a.py").write_text("def a():\n    return 2\n")
                await until(lambda: live.state == "indexing")
                await until(lambda: "a.py" in live.reads())
                self.assertEqual(live.status()["read_since"]["files"], ["a.py"])
                # A save while the index runs is read too, and indexed after.
                (root / "c.py").write_text("def c():\n    return 3\n")
                await until(lambda: "c.py" in live.reads())
                self.assertEqual(live.snapshot_id, first)
                self.assertEqual(store.started, 2)
                store.release.set()
                await until(lambda: live.state == "ready" and len(store.indexed) == 3)
                await until(lambda: live.reads() == {})
                self.assertEqual(live.saved, ["c.py"])
                self.assertEqual(live.status()["read_since"]["count"], 0)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
