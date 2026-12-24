"""One map for each folder, whichever server draws it.

An app starts an MCP server for each chat, early or only when the chat first
needs one, and stops it with the chat. The person keeps one page open, so all
servers of a folder share one pane: the first holds the folder's lock and
serves it, the others tell it what they are asked, and one of them takes over,
on the same address and with the same chats, when the first one ends.

What they share is in a folder of this user: a card with the pane's address
and a key that each message must carry, so no web page can make up steps, and
the chats so far (names only). Only this user can read them. The plugin's hook
(``plugin/hooks/follow.py``) reads the cards too.
"""

import hashlib
import http.client
import json
import os
import queue
import secrets
import threading
import time
import uuid
from pathlib import Path

from .session import named_in

# The chats of a pane that ended longer ago than this are over.
KEEP_FOR = 60
# How long a message waits for a pane to be there.
WAIT_FOR_PANE = 15


def shared_folder():
    """Where the panes of this user leave their cards. It follows no setting:
    an app may give its hooks and its servers different ones."""
    return Path.home() / ".cache" / "deepthought" / "panes"


def _lock(handle):
    """Take the lock on an open file; False when another process has it. It
    goes when the process ends, however it ends."""
    try:
        import fcntl
    except ImportError:
        import msvcrt

        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _write(path, held):
    """Write ``path`` whole, for this user only."""
    draft = path.with_name(f"{path.name}.{os.getpid()}")
    draft.unlink(missing_ok=True)
    handle = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w") as out:
        json.dump(held, out)
    draft.replace(path)


def _read(path):
    try:
        held = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return held if isinstance(held, dict) else None


class Place:
    """What the servers of one folder share."""

    def __init__(self, workspace, folder=None):
        self.workspace = workspace
        # A server that knows no folder has a pane of its own.
        name = str(workspace) if workspace else f"process {os.getpid()}"
        stem = hashlib.sha256(name.encode()).hexdigest()[:16]
        self._folder = Path(folder or shared_folder())
        self._folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._card = self._folder / f"{stem}.json"
        self._chats = self._folder / f"{stem}.chats"
        self._lock = self._folder / f"{stem}.lock"
        self._held = None

    def hold(self):
        """Become the one that serves the pane, unless another process is."""
        handle = open(self._lock, "a")  # noqa: SIM115 - held while serving
        if not _lock(handle):
            handle.close()
            return False
        self._held = handle
        return True

    def let_go(self):
        if self._held is not None:
            self._held.close()
            self._held = None

    def card(self):
        return _read(self._card)

    def last_port(self):
        """The port of the last pane of this folder. Its card goes: the next
        one is this server's."""
        port = (self.card() or {}).get("port")
        self._card.unlink(missing_ok=True)
        return port if isinstance(port, int) and 0 < port < 65536 else None

    def show(self, port):
        """Leave the card of the pane served at ``port``; returns its key."""
        key = secrets.token_urlsafe(24)
        space = str(self.workspace) if self.workspace else None
        _write(self._card, {"port": port, "workspace": space, "key": key})
        return key

    def take_back(self):
        """A pane without a folder leaves nothing behind."""
        if self.workspace is None:
            for path in (self._card, self._chats, self._lock):
                path.unlink(missing_ok=True)

    def keep(self, chats):
        _write(self._chats, chats)

    def still_here(self):
        try:
            os.utime(self._chats)
        except OSError:
            pass

    def kept(self):
        """The chats of the pane that ended just now, or None."""
        try:
            if time.time() - self._chats.stat().st_mtime > KEEP_FOR:
                return None
        except OSError:
            return None
        return _read(self._chats)


def tell(card, path, body, timeout=3):
    """POST ``body`` to the pane of ``card``; its answer, or None."""
    link = http.client.HTTPConnection("127.0.0.1", card["port"], timeout=timeout)
    try:
        link.request(
            "POST",
            path,
            json.dumps(body),
            {"Content-Type": "application/json", "X-DeepThought-Key": card["key"]},
        )
        answer = link.getresponse()
        held = answer.read()
        return json.loads(held) if answer.status == 200 else None
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        link.close()


class Calls:
    """Tells the folder's pane which tools this server is asked for. Never
    holds a call up: another thread does the telling."""

    def __init__(self, place):
        self._place = place
        self._server = uuid.uuid4().hex
        self._queue = queue.Queue(maxsize=1000)
        threading.Thread(
            target=self._run, name="deepthought-pane-calls", daemon=True
        ).start()

    def _tell(self, said):
        try:
            self._queue.put_nowait(said | {"server": self._server})
        except queue.Full:
            pass  # The map misses a step; the agent does not wait for it.

    def start(self, tool, arguments):
        """A call begins; returns what to hand to ``finish``."""
        call = uuid.uuid4().hex
        self._tell({"call": call, "tool": tool, "arguments": arguments or {}})
        return call

    def finish(self, call, reply=None, *, failed=False):
        places, plan = ([], None) if failed else named_in(reply)
        self._tell({"call": call, "failed": failed, "places": places, "plan": plan})

    def _run(self):
        while True:
            said = self._queue.get()
            until = time.monotonic() + WAIT_FOR_PANE
            while time.monotonic() < until:
                card = self._place.card()
                if card and tell(card, "/api/pane/call", said) is not None:
                    break
                time.sleep(0.3)
