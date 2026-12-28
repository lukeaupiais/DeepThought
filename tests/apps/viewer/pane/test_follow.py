"""Which pane an app's event goes to, and what it becomes there."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from deepthought.apps.viewer.pane.follow import Chats
from deepthought.apps.viewer.pane.session import request_title
from deepthought.apps.viewer.pane.share import Calls, Place

HOOK = Path(__file__).parents[4] / "plugin" / "hooks" / "follow.py"


def event(name, session="one", **more):
    return {"hook_event_name": name, "session_id": session, "cwd": "/", **more}


class ChatsTests(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.here = Path(held.name).resolve()
        (self.here / "a.go").write_text("x")
        self.chats = Chats(self.here)

    def tool(self, name, ident, session="one", **more):
        return event(
            name,
            session,
            tool_name="Bash",
            tool_use_id=ident,
            cwd=str(self.here),
            **more,
        )

    def steps(self):
        return [(s["title"], s["state"]) for s in self.chats.front.read()["steps"]]

    def test_a_turn_from_the_request_to_the_end(self):
        take = self.chats.take
        self.assertFalse(take(event("UserPromptSubmit", prompt="Fix it")))
        self.assertTrue(take(event("UserPromptSubmit", prompt="Fix it"), claim=True))
        look = {"tool_input": {"command": "cat a.go"}}
        self.assertTrue(take(self.tool("PreToolUse", "1", **look)))
        self.assertEqual(self.steps(), [("Reads a.go", "running")])
        take(self.tool("PostToolUse", "1", **look))
        take(self.tool("PreToolUse", "2", **look))
        self.assertEqual(self.chats.front.read()["asked"], "Fix it")
        take(event("Stop"))
        self.assertEqual({s for _, s in self.steps()}, {"done"})
        self.assertTrue(self.chats.front.read()["waiting"])

    def test_a_command_that_writes_files_is_an_edit_of_them(self):
        subprocess.run(["git", "init", "-q"], cwd=self.here, check=True)
        os.utime(self.here / "a.go", (1000, 1000))
        given = {"tool_input": {"command": "python make.py a.go"}}
        self.chats.take(self.tool("PreToolUse", "1", **given), claim=True)
        self.assertEqual(self.steps(), [("Runs python make.py a.go"[:40], "running")])
        (self.here / "b.go").write_text("x")
        self.chats.take(self.tool("PostToolUse", "1", **given))
        (step,) = self.chats.front.read()["steps"]
        self.assertEqual((step["title"], step["kind"]), ("Edits b.go", "edit"))
        self.assertEqual((step["files"], step["places"]), (["b.go"], [("a.go", None)]))
        # One that wrote nothing stays what it was.
        os.utime(self.here / "b.go", (1000, 1000))
        for name in ("PreToolUse", "PostToolUse"):
            self.chats.take(self.tool(name, "2", **given))
        self.assertEqual(self.chats.front.read()["steps"][-1]["kind"], "run")

    def test_an_app_step_with_nothing_to_say_is_left_out(self):
        for name in ("PreToolUse", "PostToolUse"):
            taken = self.chats.take(self.tool(name, "1", tool_input={}), claim=True)
            self.assertTrue(taken)
        self.assertEqual(self.steps(), [])

    def test_an_end_that_comes_before_its_start_is_one_step(self):
        look = {"tool_input": {"command": "cat a.go"}}
        self.chats.take(self.tool("PostToolUse", "1", **look), claim=True)
        self.chats.take(self.tool("PreToolUse", "1", **look))
        self.assertEqual(self.steps(), [("Reads a.go", "done")])

    def test_a_step_inside_another_takes_its_place(self):
        patch = "*** Begin Patch\n*** Update File: a.go\n*** End Patch"
        given = {"tool_input": {"command": patch}}
        self.chats.take(self.tool("PreToolUse", "1", **given), claim=True)
        for name in ("PreToolUse", "PostToolUse"):
            self.chats.take(self.tool(name, "2", parent_tool_use_id="1", **given))
        self.assertEqual(self.steps(), [("Edits a.go", "done")])

    def test_the_chats_of_a_folder_are_kept_apart(self):
        take = self.chats.take
        look = {"tool_input": {"command": "cat a.go"}}
        take(event("UserPromptSubmit", prompt="First"), claim=True)
        second = event("UserPromptSubmit", "two", prompt="Second")
        self.assertFalse(take(second))
        self.assertTrue(take(second, claim=True))
        take(self.tool("PreToolUse", "1", **look))
        self.assertEqual(self.chats.front.read()["asked"], "Second")
        self.assertEqual(self.steps(), [])
        take(event("UserPromptSubmit", prompt="Back"))
        self.assertEqual(self.steps(), [("Reads a.go", "running")])

    def called(self, call, plan, server="s"):
        said = {"tool": "checkPlan", "arguments": {"plan": plan, "report": None}}
        self.chats.called({"call": call, "server": server, **said})
        return dict(tool_name="mcp__deepthought__checkPlan", tool_input={"plan": plan})

    def test_a_call_goes_to_the_chat_the_app_says_made_it(self):
        take = self.chats.take
        take(event("UserPromptSubmit", prompt="x"), claim=True)
        take(event("UserPromptSubmit", "two", prompt="y"), claim=True)
        call = self.called("c1", "p")
        take(event("PostToolUse", "one", **call))
        self.assertEqual(self.steps(), [])
        self.chats.called({"call": "c1", "places": [["a.go", 1]], "plan": None})
        self.called("c2", "q")  # Of the same server, so of the same chat.
        self.assertEqual(self.steps(), [])
        take(event("UserPromptSubmit", prompt="z"))
        self.assertEqual(
            self.steps(), [("Checks the plan", "done"), ("Checks the plan", "running")]
        )

    def test_the_app_may_report_a_call_before_the_server_does(self):
        take = self.chats.take
        take(event("UserPromptSubmit", prompt="x"), claim=True)
        take(event("UserPromptSubmit", "two", prompt="y"), claim=True)
        call = {"tool_name": "mcp__deepthought__checkPlan", "tool_input": {"plan": "p"}}
        take(event("PreToolUse", **call))
        self.called("c1", "p")
        self.assertEqual(self.steps(), [])
        take(event("PostToolUse", **call))
        take(event("UserPromptSubmit", prompt="z"))
        self.assertEqual(len(self.steps()), 1)

    def test_another_server_goes_on_with_the_chats(self):
        take = self.chats.take
        take(event("UserPromptSubmit", prompt="x"), claim=True)
        take(self.tool("PreToolUse", "1", tool_input={"command": "cat a.go"}))
        take(event("Stop", "two"), claim=True)
        self.chats.tell_once("one")
        after = Chats(self.here)
        after.load(json.loads(json.dumps(self.chats.dump())))
        self.assertTrue(after.take(event("Stop", "two")))
        self.assertFalse(after.tell_once())
        read = after.front.read()
        self.assertEqual(read["asked"], "x")
        self.assertEqual([s["state"] for s in read["steps"]], ["done"])

    def test_the_request_is_the_persons_own_words(self):
        said = (
            "# Context from the editor\n- a.ts\n## My request:\nMake it  fast\nplease"
        )
        self.assertEqual(request_title(said), "Make it fast")
        self.assertEqual(request_title("<note>x</note>\nGo on"), "Go on")
        self.assertIsNone(request_title(""))


class HookTests(unittest.TestCase):
    """The plugin's script, run as an app runs it."""

    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.home = Path(held.name).resolve()
        self.cards = self.home / ".cache" / "deepthought" / "panes"

    def run_hook(self, said, *arguments):
        return subprocess.run(
            [sys.executable, "-I", str(HOOK), *arguments],
            input=json.dumps(said),
            env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def pane(self, workspace, answer):
        heard = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                key = self.headers["X-DeepThought-Key"]
                heard.append((self.path, body, key))
                reply = json.dumps(answer(self.path, body)).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(reply)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        place = Place(Path(workspace), folder=self.cards)
        key = place.show(server.server_address[1])
        for path in self.cards.glob("*.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        return heard, place, key

    def test_an_event_reaches_the_pane_of_its_folder_only(self):
        heard, _, key = self.pane("/work/a", lambda _, b: {"taken": b["claim"]})
        elsewhere, _, _ = self.pane("/work/b", lambda *_: {"taken": True})
        done = self.run_hook(event("Stop") | {"cwd": "/work/a/in"})
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertEqual([b["claim"] for _, b, _ in heard], [False, True])
        self.assertEqual({k for _, _, k in heard}, {key})
        self.assertEqual(elsewhere, [])

    def test_the_agent_is_told_about_the_page(self):
        self.pane("/work/a", lambda *_: {"note": "open it"})
        said = event("UserPromptSubmit") | {"cwd": "/work/a"}
        out = json.loads(self.run_hook(said, "--note").stdout)
        self.assertEqual(out["hookSpecificOutput"]["additionalContext"], "open it")

    def test_with_no_pane_or_a_broken_event_it_ends_quietly(self):
        for said in (event("Stop"), [], {}):
            done = self.run_hook(said)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def test_a_server_tells_the_folders_pane_its_calls(self):
        heard, place, _ = self.pane("/work/a", lambda *_: {})
        calls = Calls(place)
        calls.finish(calls.start("checkPlan", {"plan": "p"}), "a/b.go:3")
        until = time.monotonic() + 5
        while len(heard) < 2 and time.monotonic() < until:
            time.sleep(0.01)
        (_, start, _), (path, end, _) = heard
        self.assertEqual((path, start["tool"]), ("/api/pane/call", "checkPlan"))
        self.assertEqual((end["call"], end["places"]), (start["call"], [["a/b.go", 3]]))


class PlaceTests(unittest.TestCase):
    def test_one_server_holds_a_folder_and_the_next_goes_on_from_it(self):
        with tempfile.TemporaryDirectory() as folder:
            one, two = (Place(Path("/work/a"), folder=folder) for _ in range(2))
            self.assertTrue(one.hold())
            self.assertFalse(two.hold())
            self.assertTrue(Place(Path("/work/b"), folder=folder).hold())
            one.show(8791)
            one.keep({"front": "x"})
            self.assertEqual(two.card()["port"], 8791)
            one.let_go()
            self.assertTrue(two.hold())
            self.assertEqual((two.last_port(), two.kept()), (8791, {"front": "x"}))
            self.assertIsNone(two.card())
            two.let_go()

    def test_chats_of_long_ago_are_over(self):
        with tempfile.TemporaryDirectory() as folder:
            place = Place(Path("/work/a"), folder=folder)
            self.assertIsNone(place.kept())
            place.keep({"front": "x"})
            for path in Path(folder).glob("*.chats"):
                os.utime(path, (1, 1))
            self.assertIsNone(place.kept())
