"""Opening a host's workspace: its repository name, the allowed roots, the first index."""

import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from deepthought.apps.viewer.changes.workspaces import Workspaces, repository_name
from deepthought.apps.viewer.server import ViewServer


def git(root, *arguments):
    subprocess.run(
        ["git", "-C", str(root), *arguments],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "PATH": "/usr/bin:/bin:/usr/local/bin",
        },
    )


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()

    def tearDown(self):
        self.tmp.cleanup()

    def test_every_worktree_of_a_repository_is_named_after_its_main_checkout(self):
        main = self.root / "shop"
        main.mkdir()
        git(main, "init", "-q")
        (main / "a.py").write_text("x = 1\n")
        git(main, "add", "a.py")
        git(main, "commit", "-q", "-m", "one")
        git(main, "worktree", "add", "-q", str(self.root / "review-7"))
        (main / "sub").mkdir()
        plain = self.root / "notes"
        plain.mkdir()
        self.assertEqual(repository_name(main), "shop")
        self.assertEqual(repository_name(self.root / "review-7"), "shop")
        self.assertEqual(repository_name(main / "sub"), "shop")
        self.assertEqual(repository_name(plain), "notes")

    def workspaces(self, indexed=(), fail=None):
        self.ran = []
        self.sources = {}
        done = list(indexed)

        async def repositories():
            return done

        async def index(command):
            self.ran.append(command)
            if fail:
                raise ValueError(fail)
            done.append(command[command.index("--repository-id") + 1])
            return {"snapshot_id": "s1"}

        return Workspaces(
            [self.root],
            repositories=repositories,
            sources=self.sources,
            index=index,
            name=lambda folder: folder.name,
        )

    def test_an_indexed_workspace_is_ready_and_its_source_is_read(self):
        (self.root / "shop").mkdir()
        spaces = self.workspaces(indexed=["shop"])
        opened = asyncio.run(spaces.open(str(self.root / "shop")))
        self.assertEqual(opened, {"repo": "shop", "state": "ready", "error": None})
        self.assertEqual(self.ran, [])
        self.assertEqual(self.sources, {"shop": self.root / "shop"})

    def test_a_new_workspace_is_indexed_once(self):
        (self.root / "erp").mkdir()
        spaces = self.workspaces()

        async def asks():
            first = await spaces.open(str(self.root / "erp"))
            second = await spaces.open(str(self.root / "erp"))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            return first, second, await spaces.open(str(self.root / "erp"))

        first, second, third = asyncio.run(asks())
        self.assertEqual((first["state"], third["state"]), ("indexing", "ready"))
        self.assertIn(second["state"], ("indexing", "ready"))
        self.assertEqual(len(self.ran), 1)
        self.assertIn(str(self.root / "erp"), self.ran[0])

    def test_a_failed_index_says_why_and_runs_again_only_when_asked(self):
        (self.root / "erp").mkdir()
        spaces = self.workspaces(fail="no languages found")

        async def asks():
            await spaces.open(str(self.root / "erp"))
            await asyncio.sleep(0)
            failed = await spaces.open(str(self.root / "erp"))
            again = await spaces.open(str(self.root / "erp"))
            retried = await spaces.open(str(self.root / "erp"), retry=True)
            return failed, again, retried

        failed, again, retried = asyncio.run(asks())
        self.assertEqual(
            (failed["state"], failed["error"]), ("failed", "no languages found")
        )
        self.assertEqual(again["state"], "failed")
        self.assertEqual(retried["state"], "indexing")
        self.assertEqual(len(self.ran), 2)

    def test_folders_outside_the_roots_are_refused(self):
        spaces = self.workspaces()
        with self.assertRaises(PermissionError):
            asyncio.run(spaces.open("/"))
        with self.assertRaises(PermissionError):
            asyncio.run(spaces.open(str(self.root / ".." / "elsewhere")))
        with self.assertRaises(ValueError):
            asyncio.run(spaces.open(str(self.root / "missing")))
        with self.assertRaises(PermissionError):
            Workspaces([], repositories=None, sources={}).folder(str(self.root))

    def test_the_route_answers_with_the_workspace(self):
        (self.root / "shop").mkdir()
        server = ViewServer(object(), workspaces=self.workspaces(indexed=["shop"]))
        path = str(self.root / "shop")
        status, _, body = asyncio.run(
            server.respond(f"GET /api/workspace?path={path} HTTP/1.1".encode())
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["workspace"]["repo"], "shop")
        status, _, _ = asyncio.run(
            server.respond(b"GET /api/workspace?path=/ HTTP/1.1")
        )
        self.assertEqual(status, 403)
        status, _, _ = asyncio.run(
            ViewServer(object()).respond(
                f"GET /api/workspace?path={path} HTTP/1.1".encode()
            )
        )
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
