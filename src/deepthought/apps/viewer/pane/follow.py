"""Keeps the chats of a folder, and which of them did what.

Steps come from two sides. The app reports each step of the agent to the
plugin's hook (``plugin/hooks/follow.py``), which names the app's session, so
the chat is known. A DeepThought server tells which of its tools it was asked
(``pane.share``), and does not know for which chat: the app reports the same
call with the same arguments, and that says it.
"""

import time
from collections import OrderedDict
from pathlib import Path

from .activity import describe, edit_title, reached, written
from .session import Session

# Calls kept to find out which chat made them, and for how long.
CALLS_KEPT = 50
CALL_FRESH = 600
STEPS_KEPT = 400
CHATS_KEPT = 30
# The app tells of a step while it runs, so the news may come a moment late.
LATE = 1.0


def own_tool(name):
    """The DeepThought tool an app's tool name stands for, or None. Apps put
    the server's name in front: ``mcp__deepthought__editPlan``."""
    server, _, tool = (name or "").rpartition("__")
    return tool if tool and "deepthought" in server.lower() else None


class Chats:
    """The chats of a folder. The page shows the one in ``front``: the one the
    person last wrote in."""

    def __init__(self, workspace=None, *, clock=time.monotonic):
        self.workspace = workspace
        self.front = Session()
        self._listeners = []
        self._clock = clock
        self._held = OrderedDict()  # the app's session -> Session
        self._told = set()  # the app's sessions whose agent knows the page
        self._events = OrderedDict()  # tool_use_id -> step, or None once over
        self._began = {}  # tool_use_id of a step going on -> when it began
        self._calls = OrderedDict()  # call -> what a server was asked
        self._reported = []  # (when, tool, arguments, session) the app told
        self._servers = {}  # server -> the session it was last asked in

    def listen(self, callback):
        self._listeners.append(callback)
        for chat in {id(c): c for c in (self.front, *self._held.values())}.values():
            chat.listen(callback)

    def tell_once(self, ident=None):
        """Whether the agent of a chat (the one in front, unless named) is
        still to be told about the page; it counts as told from now on."""
        if ident is None:
            ident = next((k for k, c in self._held.items() if c is self.front), None)
        new = ident not in self._told
        self._told.add(ident)
        return new

    def _chat(self, ident):
        if ident not in self._held:
            if self._held:
                chat = Session()
                for callback in self._listeners:
                    chat.listen(callback)
            else:
                chat = self.front  # What was done before the app said anything.
            self._held[ident] = chat
            while len(self._held) > CHATS_KEPT:
                old = next(k for k, c in self._held.items() if c is not self.front)
                del self._held[old]
        return self._held[ident]

    # ------------------------------------------------------- the servers' side

    def called(self, said):
        """A server was asked for one of its tools, or has answered."""
        held = self._calls.get(said.get("call"))
        if "tool" not in said:
            if held is not None:
                held["chat"].close(
                    held["step"],
                    [(p[0], p[1]) for p in said.get("places") or ()],
                    said.get("plan"),
                    failed=bool(said.get("failed")),
                )
            return
        tool, arguments = said["tool"], said.get("arguments") or {}
        server, now = said.get("server"), self._clock()
        ident = self._servers.get(server)
        for i, (when, name, given, session) in enumerate(self._reported):
            if (name, given) == (tool, _plain(arguments)) and now - when < CALL_FRESH:
                ident = self._servers[server] = session
                del self._reported[i]
                break
        chat = self._held.get(ident, self.front)
        self._calls[said.get("call")] = {
            "when": now,
            "tool": tool,
            "arguments": _plain(arguments),
            "server": server,
            "chat": chat,
            "step": chat.start(tool, arguments),
            "known": False,
        }
        while len(self._calls) > CALLS_KEPT:
            self._calls.popitem(last=False)

    def _own(self, ident, tool, arguments, *, over):
        """The app reports a call to DeepThought made in ``ident``."""
        now, wanted = self._clock(), _plain(arguments)
        chat = self._held[ident]
        for held in reversed(self._calls.values()):
            if (
                held["tool"] == tool
                and held["arguments"] == wanted
                and now - held["when"] < CALL_FRESH
            ):
                self._servers[held["server"]] = ident
                if held["chat"] is not chat and not held["known"]:
                    held["chat"].drop(held["step"])
                    chat.adopt(held["step"])
                    held["chat"] = chat
                held["known"] = True
                return
        if not over:
            self._reported.append((now, tool, wanted, ident))
            del self._reported[:-CALLS_KEPT]

    # ---------------------------------------------------------- the app's side

    def take(self, event, *, claim=False):
        """Follow ``event`` when it is of a chat here; says whether it is.
        With ``claim``, a chat not seen before is taken in."""
        ident = event.get("session_id")
        if not isinstance(ident, str) or not ident:
            return False
        if ident not in self._held and not claim:
            return False
        chat = self._chat(ident)
        if self.workspace is None and Path(event.get("cwd") or "").is_absolute():
            self.workspace = Path(event["cwd"])
        name = event.get("hook_event_name")
        tool = own_tool(event.get("tool_name"))
        if name == "UserPromptSubmit":
            self.front = chat
            chat.ask(str(event.get("prompt") or ""))
        elif name == "Stop":
            chat.rest()
        elif name in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            if tool:
                over = name != "PreToolUse"
                self._own(ident, tool, event.get("tool_input"), over=over)
            else:
                self._step(chat, name, event)
        return True

    def _step(self, chat, name, event):
        if self.workspace is None:
            return
        ident = event.get("tool_use_id") or f"{event.get('tool_name')}"
        cwd = event.get("cwd")
        # A step made by another one (a patch in a command) says it better.
        outer = self._events.pop(event.get("parent_tool_use_id"), None)
        if outer:
            chat.drop(outer)
        step = self._events.get(ident)
        if step is None:
            if ident in self._events and name == "PreToolUse":
                return  # Its end came first.
            described = describe(event.get("tool_input"), cwd, self.workspace)
            if described is None:
                return
            step = chat.begin(event.get("tool_name"), described)
            if name == "PreToolUse":
                self._began[ident] = time.time() - LATE
        self._events[ident] = step
        if name != "PreToolUse":
            files = reached(
                step["kind"], event.get("tool_response"), cwd, self.workspace
            )
            since = self._since(ident, event)
            wrote = (
                written(cwd, self.workspace, since)
                if since and step["kind"] == "run"
                else ()
            )
            if wrote and not (event.get("tool_input") or {}).get("description"):
                step["title"] = edit_title(wrote)
            chat.end(
                step,
                [f for f in files if f not in step["files"]],
                wrote,
                failed=name == "PostToolUseFailure",
            )
            self._events[ident] = None
        while len(self._events) > STEPS_KEPT:
            old, _ = self._events.popitem(last=False)
            self._began.pop(old, None)

    def _since(self, ident, event):
        """When a step that is now over began, or None when nothing says."""
        began, took = self._began.pop(ident, None), event.get("duration_ms")
        if isinstance(took, (int, float)):
            return time.time() - took / 1000 - LATE
        return began

    # ------------------------------------------------ from one server to another

    def dump(self):
        """The chats as plain data."""
        front = next((k for k, c in self._held.items() if c is self.front), None)
        return {
            "front": front,
            "chats": {k: c.dump() for k, c in self._held.items()} or None,
            "alone": self.front.dump() if front is None else None,
            "told": [t for t in self._told if t],
        }

    def load(self, held):
        """Go on with the chats another server kept."""
        for ident, chat in (held.get("chats") or {}).items():
            self._held[ident] = Session.load(chat)
        if held.get("front") in self._held:
            self.front = self._held[held["front"]]
        elif held.get("alone"):
            self.front = Session.load(held["alone"])
        self._told = set(held.get("told") or ())


def _plain(value):
    """Arguments as both sides write them, without what was left out."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value
