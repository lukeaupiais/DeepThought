"""The live viewer: re-index on save, a base to compare with, drafts forgotten."""

import asyncio
import hashlib
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from deepthought.apps.viewer.changes.live import (
    LiveWorkspace,
    changed_between,
    changed_since,
    index_command,
    resolve_ref,
    watched_files,
)
from deepthought.apps.viewer.server import ViewServer


def git(root, *arguments):
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            *arguments,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def repository(root):
    root = Path(root)
    (root / "a.py").write_text("def a():\n    return 1\n")
    (root / "b.go").write_text("package b\n")
    (root / ".gitignore").write_text("build/\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


class Store:
    """Fake snapshots: a snapshot is the digest of the files indexed; a
    clean checkout links its commit."""

    def __init__(self):
        self.commits = {}
        self.dropped = []
        self.replaced = []
        self.indexed = []
        self.changed_only = []
        # Snapshots plans were made on.
        self.planned = set()

    async def index(self, command):
        workspace = Path(command[4])
        self.indexed.append((workspace, "--previous-artifact" in command))
        self.changed_only.append("--changed-only" in command)
        if "--write-artifact" in command:
            Path(command[command.index("--write-artifact") + 1]).write_text("{}")
        files = watched_files(workspace)
        digest = hashlib.sha256()
        for name in sorted(files):
            digest.update(name.encode() + b"\0" + (workspace / name).read_bytes())
        snapshot = digest.hexdigest()
        commit = git(workspace, "rev-parse", "HEAD")
        # A snapshot made partly from an earlier index is linked to no commit.
        clean = not git(workspace, "status", "--porcelain") and (
            "--changed-only" not in command
        )
        self.commits.setdefault(snapshot, [])
        if clean and commit not in self.commits[snapshot]:
            self.commits[snapshot].append(commit)
        report = {
            "snapshot_id": snapshot,
            "source_revision": {"linked": clean, "commit": commit},
        }
        if "--record-keys" in command:
            Path(command[command.index("--record-keys") + 1]).write_text("{}")
        if "--replace-snapshot" in command:
            # The earlier snapshot is changed into this one: it is gone.
            old = command[command.index("--replace-snapshot") + 1]
            if old != snapshot:
                self.replaced.append(old)
                self.commits.pop(old, None)
                report["replaced"] = old
        return report

    async def drop(self, snapshot):
        self.dropped.append(snapshot)
        self.commits.pop(snapshot, None)

    async def linked(self, snapshot):
        return self.commits.get(snapshot)

    async def snapshot_of(self, commit):
        return next((s for s, c in self.commits.items() if commit in c), None)

    async def held(self, snapshot):
        return snapshot in self.planned


def watcher(root, store):
    return LiveWorkspace(
        root,
        "repo",
        index=store.index,
        drop=store.drop,
        commits=store.linked,
        snapshot_of=store.snapshot_of,
        held=store.held,
        interval=0.05,
        settle=0.05,
    )


async def until(check, seconds=10):
    for _ in range(int(seconds / 0.05)):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


class FileTests(unittest.TestCase):
    def test_git_files_leave_ignored_out(self):
        with tempfile.TemporaryDirectory() as directory:
            root = repository(directory)
            (root / "build").mkdir()
            (root / "build" / "out.js").write_text("x")
            (root / "new.ts").write_text("x")
            self.assertEqual(
                sorted(watched_files(root)), [".gitignore", "a.py", "b.go", "new.ts"]
            )
            self.assertEqual(
                changed_since(root, git(root, "rev-parse", "HEAD")), ["new.ts"]
            )

    def test_plain_folder_skips_dot_folders(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".cache").mkdir()
            (root / ".cache" / "x").write_text("x")
            (root / "src").mkdir()
            (root / "src" / "m.py").write_text("x")
            before = watched_files(root)
            self.assertEqual(list(before), ["src/m.py"])
            (root / "src" / "m.py").write_text("longer")
            (root / "n.py").write_text("x")
            self.assertEqual(
                changed_between(before, watched_files(root)), ["n.py", "src/m.py"]
            )

    def test_refs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = repository(directory)
            self.assertEqual(resolve_ref(root, "HEAD"), git(root, "rev-parse", "HEAD"))
            self.assertIsNone(resolve_ref(root, "--all"))
            self.assertIsNone(resolve_ref(root, "nope"))
            command = index_command(
                root, "repo", previous=root / "none.json", write=root / "w.json"
            )
            self.assertNotIn("--previous-artifact", command)
            self.assertEqual(command[-2:], ["--write-artifact", str(root / "w.json")])
            (root / "kept.json").write_text("x" * 70)
            command = index_command(
                root,
                "repo",
                previous=root / "kept.json",
                keys=root / "keys.json",
                replace="s1",
            )
            # The watcher's own artifact is read whatever its size.
            at = command.index("--max-artifact-bytes")
            self.assertEqual(command[at + 1], "70")
            # No keys kept yet: nothing to change in place.
            self.assertNotIn("--replace-snapshot", command)
            (root / "keys.json").write_text("{}")
            command = index_command(root, "repo", keys=root / "keys.json", replace="s1")
            self.assertEqual(
                command[-4:],
                ["--record-keys", str(root / "keys.json"), "--replace-snapshot", "s1"],
            )


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_save_reindexes_and_forgets_drafts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = repository(directory)
            store = Store()
            live = watcher(root, store)
            task = asyncio.ensure_future(live.run())
            try:
                await until(lambda: live.state == "ready")
                head = git(root, "rev-parse", "HEAD")
                clean = live.snapshot_id
                # A clean checkout is its commit: the base is the live index.
                self.assertEqual(
                    live.base,
                    {
                        "ref": "HEAD",
                        "commit": head,
                        "snapshot_id": clean,
                        "state": "ready",
                        "error": None,
                    },
                )
                self.assertEqual(live.status()["changed_files"], [])
                (root / "a.py").write_text("def a():\n    return 2\n")
                await until(lambda: live.version == 2 and live.state == "ready")
                first = live.snapshot_id
                self.assertEqual(live.saved, ["a.py"])
                self.assertEqual(live.status()["changed_files"], ["a.py"])
                # The kept analysis is passed on from the second run, and
                # a save indexes the files it changed; the first run, which
                # links the clean checkout, is whole.
                self.assertTrue(store.indexed[-1][1])
                self.assertEqual(store.changed_only[:2], [False, True])
                # The clean checkout is the base: it is never changed in place.
                self.assertEqual(store.replaced, [])
                (root / "c.py").write_text("x = 1\n")
                await until(lambda: live.version == 3 and live.state == "ready")
                # The earlier draft was changed into the new one in place;
                # the base stays.
                self.assertEqual(store.replaced, [first])
                self.assertEqual(store.dropped, [])
                self.assertEqual(live.status()["written"], "in place")
                # A draft a plan was made on is kept: written in full beside it.
                store.planned.add(live.snapshot_id)
                kept = live.snapshot_id
                (root / "c.py").write_text("x = 2\n")
                await until(lambda: live.version == 4 and live.state == "ready")
                self.assertEqual(store.replaced, [first])
                self.assertNotIn(kept, store.dropped)
                self.assertEqual(live.status()["written"], "in full")
                self.assertEqual(live.status()["changed_files"], ["a.py", "c.py"])
                # Committing moves a HEAD base, and the live index links it.
                git(root, "add", "-A")
                git(root, "commit", "-qm", "next")
                await until(
                    lambda: (
                        live.base["commit"] == git(root, "rev-parse", "HEAD")
                        and live.base["state"] == "ready"
                    )
                )
                self.assertEqual(live.base["snapshot_id"], live.snapshot_id)
                self.assertFalse(store.changed_only[-1])
                self.assertNotIn(clean, store.dropped)
            finally:
                task.cancel()

    async def test_compare_with_a_branch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = repository(directory)
            git(root, "checkout", "-qb", "side")
            (root / "b.go").write_text("package b\n\nfunc B() {}\n")
            git(root, "commit", "-qam", "side")
            git(root, "checkout", "-q", "-")
            store = Store()
            live = watcher(root, store)
            task = asyncio.ensure_future(live.run())
            try:
                await until(lambda: live.state == "ready")
                with self.assertRaises(ValueError):
                    await live.compare_with("nope")
                status = await live.compare_with("side")
                self.assertEqual(status["base"]["ref"], "side")
                self.assertEqual(status["base"]["state"], "indexing")
                await until(lambda: live.base["state"] == "ready")
                # Indexed from a temporary worktree that is gone again.
                self.assertNotEqual(store.indexed[-1][0], root)
                self.assertFalse(store.indexed[-1][0].exists())
                self.assertEqual(live.status()["changed_files"], ["b.go"])
                self.assertNotIn("worktree", git(root, "worktree", "list"))
            finally:
                task.cancel()


class PlanReviewTests(unittest.IsolatedAsyncioTestCase):
    """On the live picture a plan is reviewed against the edits since the base."""

    async def test_edits_since_the_base(self):
        from deepthought.apps.viewer.maps.system import SystemViews

        with tempfile.TemporaryDirectory() as directory:
            root = repository(directory)
            first = git(root, "rev-parse", "HEAD")
            (root / "b.go").write_text("package b\n\nfunc B() {}\n")
            git(root, "commit", "-qam", "second")
            (root / "a.py").write_text("def a():\n    return 2\n")
            (root / "new.py").write_text("x = 1\n")
            views = SystemViews(None)
            self.assertIsNone(await views._live_edits("repo", "live"))

            class Live:
                repo_url = "repo"
                snapshot_id = "live"
                workspace = root
                base = {
                    "ref": "HEAD",
                    "commit": git(root, "rev-parse", "HEAD"),
                    "snapshot_id": "base",
                    "state": "ready",
                    "error": None,
                }

            views.live = Live()
            edits = await views._live_edits("repo", "live")
            self.assertEqual(edits["snapshot_id"], "base")
            self.assertIn("+++ b/a.py", edits["diff"])
            self.assertIn("+++ b/new.py", edits["diff"])
            self.assertNotIn("b.go", edits["diff"])
            # A branch or commit base: the edits since that commit.
            Live.base = {**Live.base, "ref": "first", "commit": first}
            self.assertIn(
                "+++ b/b.go", (await views._live_edits("repo", "live"))["diff"]
            )
            # Another snapshot, or a base still indexing: no review.
            self.assertIsNone(await views._live_edits("repo", "older"))
            Live.base = {**Live.base, "state": "indexing"}
            self.assertIsNone(await views._live_edits("repo", "live"))


class GraphPlanTests(unittest.IsolatedAsyncioTestCase):
    """On the live picture a graph plan is checked against each save."""

    async def test_checked_once_per_live_snapshot(self):
        from unittest import mock

        from deepthought.apps.viewer.maps.system import SystemViews
        from deepthought.planning import loop as plan_loop

        views = SystemViews(None)
        views._plan_service = object()
        key = ("repo", "live-1", "graph:p", "draft", "c-1")
        views._checked[key] = ({"snapshot": "made-on"}, None, [])
        calls = []

        async def conform(service, plan, after, branch):
            calls.append((plan, after, branch))
            return {"changes": [], "summary": "0 of 0"}

        with mock.patch.object(plan_loop, "conform_plan", conform):
            # Off the live picture: no check.
            self.assertIsNone(await views._live_conformance(key, "p"))

            class Live:
                repo_url = "repo"
                snapshot_id = "live-1"

            views.live = Live()
            out = await views._live_conformance(key, "p")
            self.assertEqual(out["reviewed_against"]["plan_snapshot"], "made-on")
            await views._live_conformance(key, "p")
            self.assertEqual(calls, [("p", "live-1", "draft")])
            # The next save is checked again; the older check is let go.
            Live.snapshot_id = "live-2"
            later = ("repo", "live-2", "graph:p", "draft", "c-1")
            views._checked[later] = ({"snapshot": "made-on"}, None, [])
            await views._live_conformance(later, "p")
            self.assertEqual(calls[-1], ("p", "live-2", "draft"))
            self.assertEqual(list(views._conformed), [later])
            # A plan made on the live snapshot itself has nothing to check.
            views._checked[later] = ({"snapshot": "live-2"}, None, [])
            views._conformed.clear()
            self.assertIsNone(await views._live_conformance(later, "p"))


class FakeViews:
    async def repositories(self):
        return [
            {"repo_url": "repo", "snapshot_id": "newer-base"},
            {"repo_url": "other", "snapshot_id": "o"},
        ]


class FakeLive:
    repo_url = "repo"
    snapshot_id = "live"

    def status(self):
        return {"snapshot_id": self.snapshot_id}

    async def compare_with(self, ref):
        if ref != "main":
            raise ValueError("no commit named it")
        return {"base": {"ref": ref}}


class ServerTests(unittest.TestCase):
    def get(self, target, live=None):
        server = ViewServer(FakeViews(), app_dir=tempfile.gettempdir(), live=live)
        status, _, body = asyncio.run(
            server.respond(f"GET {target} HTTP/1.1\r\n\r\n".encode())
        )
        return status, json.loads(body)

    def test_without_live(self):
        self.assertEqual(self.get("/api/live"), (200, {"live": None}))
        self.assertEqual(self.get("/api/live/compare?ref=main")[0], 404)
        self.assertEqual(
            self.get("/api/repositories")[1]["repositories"][0]["snapshot_id"],
            "newer-base",
        )

    def test_live(self):
        live = FakeLive()
        self.assertEqual(
            self.get("/api/live", live), (200, {"live": {"snapshot_id": "live"}})
        )
        repositories = self.get("/api/repositories", live)[1]["repositories"]
        self.assertEqual(
            repositories[0], {"repo_url": "repo", "snapshot_id": "live", "live": True}
        )
        self.assertEqual(repositories[1]["snapshot_id"], "o")
        self.assertEqual(
            self.get("/api/live/compare?ref=main", live),
            (200, {"live": {"base": {"ref": "main"}}}),
        )
        self.assertEqual(self.get("/api/live/compare?ref=x", live)[0], 400)
        self.assertEqual(self.get("/api/live/compare", live)[0], 400)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(
    importlib.util.find_spec("neo4j") and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "needs a Neo4j server",
)
class DropTests(unittest.IsolatedAsyncioTestCase):
    async def test_drop_deletes_one_complete_snapshot(self):
        from test_components import DEPENDENCIES, write

        from deepthought.analysis.engine.write_coordinator import WriteCoordinator
        from deepthought.analysis.tools.components.tool import ComponentsTool
        from deepthought.storage.graph import Neo4jConnectionManager, setup_schema
        from deepthought.storage.graph.writer import GraphWriter

        manager = Neo4jConnectionManager(
            os.environ["DEEPTHOUGHT_NEO4J_URI"],
            os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
            os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
            database=os.environ.get("DEEPTHOUGHT_NEO4J_DATABASE", "neo4j"),
        )
        await manager.connect()
        self.addAsyncCleanup(manager.close)
        await setup_schema(manager.driver, database=manager.database)
        repo = "live-" + uuid4().hex
        with tempfile.TemporaryDirectory() as directory:
            write(directory, DEPENDENCIES)
            output = await ComponentsTool(directory).analyze(repo)
        coordinator = WriteCoordinator(manager.driver, database=manager.database)
        for snapshot in ("one", "two"):
            written = await coordinator.write_outputs(
                [output], repo, snapshot_id=snapshot
            )
            self.assertTrue(written.success, written.errors)

        async def count(snapshot):
            async with manager.driver.session(database=manager.database) as session:
                result = await session.run(
                    "MATCH (n {repo_url:$repo,snapshot_id:$snapshot}) "
                    "RETURN count(n) AS n",
                    repo=repo,
                    snapshot=snapshot,
                )
                return (await result.single())["n"]

        writer = GraphWriter(manager.driver, database=manager.database)
        self.assertTrue(await count("one"))
        self.assertTrue(await writer.drop(repo, "one"))
        self.assertEqual(await count("one"), 0)
        self.assertFalse(await writer.drop(repo, "one"))
        self.assertTrue(await count("two"))
        # A live snapshot a plan was made on is kept.
        from deepthought.apps.viewer.changes.live import for_store

        live = for_store(manager.driver, manager.database, tempfile.gettempdir(), repo)
        async with manager.driver.session(database=manager.database) as session:
            await session.run(
                "CREATE (:Layer {repo_url:$repo, base:'two', layer_id:$id})",
                repo=repo,
                id="layer-" + repo,
            )
        self.addAsyncCleanup(self._drop_layer, manager, repo)
        self.assertTrue(await live._held("two"))
        self.assertFalse(await live._held("one"))
        self.assertTrue(await writer.drop(repo, "two"))

    async def _drop_layer(self, manager, repo):
        async with manager.driver.session(database=manager.database) as session:
            await session.run("MATCH (l:Layer {repo_url:$repo}) DELETE l", repo=repo)
