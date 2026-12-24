"""The live pane's server: its own endpoints, for this computer only."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from deepthought.apps.viewer.pane.follow import Chats
from deepthought.apps.viewer.pane.service import (
    Pane,
    PaneServer,
    _listen,
    first_port,
    pane_wanted,
    workspace_folder,
)


class Views:
    """One repository of two parts sharing a table; no plan."""

    async def repositories(self):
        return [{"repo_url": "r", "snapshot_id": "s1"}]

    async def drawn_parts(self, repo, snapshot):
        return {n: {"id": n, "name": n} for n in ("a", "b")}, {}

    async def contract_uses(self, repo, snapshot):
        homes = {f"{n}/m.x": [{"qualified_name": n}] for n in ("a", "b")}
        table = {"id": "k::orders", "name": "orders", "kind": "DbTable"}
        links = [
            {"type": t, "source": {"file": f}, "contract": table}
            for t, f in (
                ("WRITES", "a/m.x"),
                ("READS", "b/m.x"),
                ("DECLARES", "db/schema.x"),
            )
        ]
        return links, homes

    async def named(self, repo, snapshot, names):
        return {n: (set(), {"k::orders"} if n == "orders" else set()) for n in names}

    async def _homes(self, repo, snapshot, files):
        return {}


def request(path, host="localhost:8790", method="GET", key=None):
    more = f"X-DeepThought-Key: {key}\r\n" if key else ""
    return f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n{more}\r\n".encode()


class PaneServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chats = Chats(Path("/work"))
        self.session = self.chats.front
        self.pane = Pane(self.chats, Views())
        self.chats.listen(self.pane.changed)
        self.server = PaneServer(self.pane)
        self.server.follow_with("the-key", "open it")

    async def post(self, path, said, key="the-key"):
        head = request(path, method="POST", key=key)
        status, _, body = await self.server.respond(head, json.dumps(said).encode())
        return status, json.loads(body)

    def did(self, kind, files, names=()):
        step = self.session.begin(
            "t", dict(title="t", kind=kind, files=files, folders=[], names=list(names))
        )
        self.session.end(step)

    async def get(self, path, **more):
        status, _, body = await self.server.respond(request(path, **more))
        return status, json.loads(body)

    async def test_the_picture_and_the_steps_name_the_same_nodes(self):
        _, picture = await self.get("/api/pane/picture")
        ids = {n["id"] for n in picture["nodes"]}
        step = self.session.start("getBlastRadius", {"subject": "orders"})
        self.session.close(step, [("b/m.x", 4)])
        _, session = await self.get("/api/pane/session?since=0")
        self.assertEqual(session["steps"][0]["at"], ["k::orders"])
        self.assertEqual(session["steps"][0]["reached"], ["b"])
        self.assertLessEqual({"k::orders", "b"}, ids)

    async def test_steps_outside_deepthought_leave_a_trail(self):
        self.did("read", ["a/m.x"])
        self.did("edit", ["b/new.x"])
        _, session = await self.get("/api/pane/session?since=0")
        self.assertEqual(session["steps"][0]["words"], {"a": "m.x"})
        self.assertEqual(session["trail"]["a"], {"read": ["a/m.x"], "edited": []})
        self.assertEqual(session["trail"]["b"]["edited"], ["b/new.x"])

    async def test_a_schema_is_drawn_at_the_tables_it_or_the_edit_names(self):
        self.did("read", ["db/schema.x"])
        self.did("edit", ["db/2.x"], ["ALTER", "orders"])
        self.did("edit", ["db/3.x"], ["other"])
        _, session = await self.get("/api/pane/session?since=0")
        at = [s["at"] for s in session["steps"]]
        self.assertEqual(at, [["k::orders"], ["k::orders"], []])
        self.assertEqual(session["trail"]["k::orders"]["edited"], ["db/2.x"])

    async def test_only_the_hook_may_tell_steps(self):
        stop = {"event": {"hook_event_name": "Stop", "session_id": "s"}, "claim": True}
        for key in (None, "wrong"):
            status, _ = await self.post("/api/pane/event", stop, key=key)
            self.assertEqual(status, 403)
        self.assertFalse(self.session.read()["waiting"])
        self.assertEqual(
            await self.post("/api/pane/event", stop), (200, {"taken": True})
        )
        self.assertTrue(self.session.read()["waiting"])

    async def test_the_agent_is_told_about_the_page_once(self):
        ask = {"session_id": "s"}
        _, first = await self.post("/api/pane/note", ask)
        _, second = await self.post("/api/pane/note", ask)
        self.assertEqual((first.get("note"), second), ("open it", {"note": None}))

    async def test_a_page_waits_for_news(self):
        waiting = asyncio.ensure_future(
            self.get(f"/api/pane/session?since={self.pane.version}")
        )
        await asyncio.sleep(0.05)
        self.assertFalse(waiting.done())
        self.assertTrue(self.pane.open)
        self.session.start("checkPlan", {})
        _, session = await asyncio.wait_for(waiting, 2)
        self.assertEqual(len(session["steps"]), 1)

    async def test_another_name_for_this_address_is_refused(self):
        status, _ = await self.get("/api/pane/picture", host="evil.example:8790")
        self.assertEqual(status, 403)

    async def test_each_chat_gets_the_next_free_port(self):
        one = await _listen(self.server.handle, None, 18790)
        two = await _listen(self.server.handle, one.sockets[0].getsockname()[1])
        ports = [s.sockets[0].getsockname()[1] for s in (one, two)]
        one.close()
        two.close()
        self.assertGreater(ports[1], ports[0])


class SettingsTests(unittest.TestCase):
    def test_the_pane_can_be_turned_off_and_moved(self):
        self.assertTrue(pane_wanted({}))
        self.assertFalse(pane_wanted({"DEEPTHOUGHT_PANE": "off"}))
        self.assertEqual(first_port({"DEEPTHOUGHT_PANE_PORT": "9000"}), 9000)
        with self.assertRaises(ValueError):
            first_port({"DEEPTHOUGHT_PANE_PORT": "x"})

    def test_the_workspace_is_the_one_given_else_the_checkout_started_in(self):
        with tempfile.TemporaryDirectory() as folder:
            here = Path(folder).resolve()
            self.assertIsNone(workspace_folder({}, cwd=here))
            (here / ".git").mkdir()
            self.assertEqual(workspace_folder({}, cwd=here), here)
            (here / "in").mkdir()
            given = {"CLAUDE_PROJECT_DIR": str(here / "in")}
            self.assertEqual(workspace_folder(given, cwd=here), here / "in")
