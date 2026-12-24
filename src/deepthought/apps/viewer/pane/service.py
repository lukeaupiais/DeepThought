"""Serves the live pane from the MCP server's own process.

The page the app's browser pane opens beside the chat follows the folder the
chat works in: of its chats, the one the person last wrote in (``pane.follow``).
The servers of a folder share one pane (``pane.share``). The pane has
its own thread, event loop and database connection, so drawing never holds up
the agent's next call. It listens on the loopback interface only, on the first
free port of a small range, and only reads.

On top of the viewer's endpoints (``viewer.server``) it answers:

- ``GET /api/pane/session?since=N``: the steps so far, each with the nodes of
  the picture it named (``at``) and those its reply reached (``reached``).
  Waits until there is something newer than version ``N``;
- ``GET /api/pane/picture``: the system with the plan on it
  (``pane.picture``);
- ``POST /api/pane/event``: a step the agent took outside DeepThought, from
  the plugin's hook (``pane.follow``);
- ``POST /api/pane/call``: a call one of the folder's servers was asked;
- ``POST /api/pane/note``: what the hook tells the agent about the map.

Set ``DEEPTHOUGHT_PANE=off`` to serve no pane, and ``DEEPTHOUGHT_PANE_PORT``
to choose the first port tried.
"""

import asyncio
import atexit
import hmac
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from deepthought.planning.overlay import new_file

from ..changes.live import READ_MOST, changed_between, resolve_ref, watched_files
from ..changes.workspaces import repository_name
from ..server import _LOOPBACK, MAX_REQUEST_BYTES, ViewServer, _headers, _json
from .follow import Chats
from .picture import assemble, base_picture, beside, step_id
from .progress import written
from .share import Calls, Place, tell

FIRST_PORT = 8790
PORTS_TRIED = 40
# How long a page's question waits for news before it is asked again.
WAIT = 20
# How often the working copy is looked at while a page is open.
LOOK_EVERY = 1.5
# How often a server looks whether the one serving the pane is gone.
STAND_BY = 1
# A page is taken to be open this long after its last question.
OPEN_FOR = WAIT + 15


def pane_wanted(environ=os.environ):
    return environ.get("DEEPTHOUGHT_PANE", "").strip().lower() not in (
        "off",
        "0",
        "no",
        "false",
    )


def first_port(environ=os.environ):
    given = environ.get("DEEPTHOUGHT_PANE_PORT", "").strip()
    if not given:
        return FIRST_PORT
    if not given.isdigit() or not 0 < int(given) < 65536:
        raise ValueError("DEEPTHOUGHT_PANE_PORT must be a port number")
    return int(given)


def workspace_folder(environ=os.environ, cwd=None):
    """The folder the agent works in: the one the server was given, the one
    the app names, else the one it was started in when that is a Git
    checkout."""
    for name in ("DEEPTHOUGHT_WORKSPACE", "CLAUDE_PROJECT_DIR"):
        folder = environ.get(name)
        if folder and Path(folder).is_dir():
            return Path(folder).resolve()
    here = Path(cwd or os.getcwd()).resolve()
    if any((p / ".git").exists() for p in (here, *here.parents)):
        return here
    return None


# A folder over more parts than this is not a place on the map.
PARTS_OF_A_FOLDER = 6


class Pane:
    """What the page shows, read from the session, the graph and the working
    copy. Lives on the pane's own loop."""

    def __init__(self, chats, views, workspace=None):
        self.chats = chats
        self.views = views
        self.workspace = workspace
        self.asked = 0.0  # when a page last asked for news
        self.version = 1  # grows when anything the page shows changes
        self._news = asyncio.Event()
        self._base = {}  # (repo, snapshot) -> the picture without a plan
        self._plan = None  # (key, export, homes, spans, declared)
        self._reading = asyncio.Lock()
        self._done = set()
        self._written_for = None
        self._names = {}
        self._files = {}  # file -> the nodes it is drawn at

    @property
    def session(self):
        """The chat the page shows."""
        return self.chats.front

    # ------------------------------------------------------------- changes

    def changed(self):
        self.version += 1
        self._news.set()
        self._news = asyncio.Event()

    @property
    def open(self):
        return time.monotonic() - self.asked < OPEN_FOR

    async def news(self, since):
        self.asked = time.monotonic()
        if self.version <= since:
            waiting = self._news
            try:
                await asyncio.wait_for(waiting.wait(), WAIT)
            except asyncio.TimeoutError:
                pass
            self.asked = time.monotonic()

    # ------------------------------------------------------------- reading

    async def where(self):
        """The repository and snapshot in view: what the agent named, else
        the open plan's, else the workspace's own, else the only one."""
        read = self.session.read()
        repo, snapshot, plan = read["repo"], read["snapshot"], read["plan"]
        if plan:
            held = await self.views.plan_home(plan)
            if held:
                return held["repo"], held["snapshot"], plan
        latest = {
            r["repo_url"]: r["snapshot_id"] for r in await self.views.repositories()
        }
        if repo is None and self.workspace is not None:
            name = await asyncio.to_thread(repository_name, self.workspace)
            repo = name if name in latest else None
        if repo is None and len(latest) == 1:
            repo = next(iter(latest))
        if repo is None:
            return None, None, None
        return repo, snapshot or latest.get(repo), None

    async def base(self, repo, snapshot):
        key = (repo, snapshot)
        if key not in self._base:
            boxes, fold = await self.views.drawn_parts(repo, snapshot)
            links, homes = await self.views.contract_uses(repo, snapshot)
            self._base = {key: base_picture(boxes, fold, links, homes)}
            self._names, self._files = {}, {}
        return self._base[key]

    async def plan(self, repo, snapshot, plan):
        """The plan as it stands, read again when it has a new commit."""
        async with self._reading:
            head = (await self.views.plan_home(plan) or {}).get("head")
            key = (repo, snapshot, plan, head)
            if self._plan is None or self._plan[0] != key:
                export = await self.views.plan_export(repo, snapshot, plan)
                nodes = (export.get("layer") or {}).get("nodes") or []
                files = {n.get("file") for n in nodes}
                files |= {p.get("file") for p in export.get("places") or ()}
                homes = await self.views._homes(repo, snapshot, files - {None})
                spans, declared = await self.views.declared_at(
                    repo, snapshot, sorted({n["key"] for n in nodes})
                )
                if self._plan is None or self._plan[0][2] != plan:
                    self._done = set()
                self._plan = (key, export, homes, spans, declared)
                self._written_for = None
            return self._plan

    async def picture(self):
        repo, snapshot, plan = await self.where()
        if repo is None or snapshot is None:
            return {"repo": repo, "snapshot": None, "indexed": False}
        base = await self.base(repo, snapshot)
        export, homes = None, {}
        if plan:
            _, export, homes, _, _ = await self.plan(repo, snapshot, plan)
        looking = set()
        for step in self.session.read()["steps"]:
            placed = await self.placed(step, repo, snapshot)
            looking |= set(placed["at"])
        return {
            "repo": repo,
            "snapshot": snapshot,
            "indexed": True,
            **assemble(base, export, homes, done=self._done, looking=looking),
        }

    async def steps(self):
        read = self.session.read()
        version = self.version
        repo, snapshot, _ = await self.where()
        out, trail, edited = [], {}, read["edited"]

        def left(file, nodes, how):
            for node in nodes:
                held = trail.setdefault(node, {"read": [], "edited": []})[how]
                if file not in held:
                    held.append(file)

        for step in read["steps"]:
            shown = {k: step[k] for k in _SHOWN}
            placed = {"at": [], "reached": [], "words": {}}
            if snapshot is not None:
                placed = await self.placed(step, repo, snapshot)
                base = await self.base(repo, snapshot)
                for file in step["files"]:
                    if step["kind"] == "edit":
                        if step["state"] == "done":
                            edited.add(file)
                            left(file, self._drawn(step, file, base), "edited")
                    else:
                        left(file, self._drawn(step, file, base), "read")
                for node in placed["at"]:
                    trail.setdefault(node, {"read": [], "edited": []})
            out.append(shown | placed)
        if snapshot is not None:
            base = await self.base(repo, snapshot)
            await self._know_files(edited, repo, snapshot, base)
            for file in sorted(edited):
                if file not in base["declares"] or len(self._files[file]) == 1:
                    left(file, self._files[file], "edited")
        return {
            "version": version,
            "asked": read["asked"],
            "waiting": read["waiting"],
            "steps": out,
            "trail": trail,
        }

    async def placed(self, step, repo, snapshot):
        """The nodes a step named and the ones its reply reached."""
        base = await self.base(repo, snapshot)
        await self._know(step["subjects"], repo, snapshot, base)
        files = [*step["files"], *(f for f, line in step["places"] if line is None)]
        await self._know_files(files, repo, snapshot, base)
        at, reached, words = [], [], {}
        for file in step["files"]:
            for node in self._drawn(step, file, base):
                words[node] = file.rpartition("/")[2]
                if node not in at:
                    at.append(node)
        for folder in step["folders"]:
            for node in parts_below(base, folder):
                if node not in at:
                    at.append(node)
        for name in step["subjects"]:
            for node in self._names.get(name, ()):
                if node not in at:
                    at.append(node)
        for file, _ in step["places"]:
            node = base["parts"].get(file) or self._names.get(("file", file))
            for one in (node,) if node else self._files.get(file, ()):
                if one not in at and one not in reached:
                    reached.append(one)
        return {"at": at, "reached": reached, "words": words}

    def _drawn(self, step, file, base):
        """Where a step on ``file`` is drawn. An edit of a file no part holds
        (a schema, a migration) is drawn at the data it names."""
        nodes = self._files.get(file, [])
        if step["kind"] != "edit" or any(
            base["nodes"].get(n, {}).get("group") != "data" for n in nodes
        ):
            return nodes
        names = set(step["names"])
        return [
            n["id"]
            for n in base["nodes"].values()
            if n["group"] == "data" and n["name"] in names
        ]

    async def _know_files(self, files, repo, snapshot, base):
        """Find where each file is drawn: at its part, at the part of its
        folder when the graph has not seen it, or at the tables it declares."""
        new = {f for f in files if f not in self._files}
        if not new:
            return
        homes = await self.views._homes(repo, snapshot, new - base["parts"].keys())
        for file in new:
            node = part_of(base, homes, file)
            declared = base["declares"].get(file, ())
            if node is None and declared:
                self._files[file] = list(declared)
                continue
            node = node or beside(base["parts"], file)
            self._files[file] = [node] if node else []

    async def _know(self, names, repo, snapshot, base):
        """Find where each name is drawn, once per snapshot."""
        new = [n for n in names if n not in self._names]
        if not new:
            return
        found = await self.views.named(repo, snapshot, new)
        homes = await self.views._homes(
            repo, snapshot, {f for files, _ in found.values() for f in files}
        )
        for name in new:
            files, contracts = found.get(name, ((), ()))
            nodes = [base["contracts"][k] for k in contracts if k in base["contracts"]]
            for file in files:
                node = part_of(base, homes, file)
                if node:
                    self._names[("file", file)] = node
                    nodes.append(node)
            self._names[name] = list(dict.fromkeys(nodes))

    # ------------------------------------------------------- the working copy

    async def watch(self):
        """Follow what is written in the folder, whoever writes it, and tick
        steps off as their code is there. A page that opens later sees what
        was written before it."""
        seen = was = None
        while True:
            if self.workspace is None or not (self.open or was is None):
                await asyncio.sleep(LOOK_EVERY)
                continue
            try:
                now = await asyncio.to_thread(watched_files, self.workspace)
                written_now = changed_between(was, now) if was is not None else []
                was = now
                # More at once is a checkout or a pull, not the agent's work.
                if len(written_now) <= READ_MOST:
                    self.session.wrote(written_now)
                await asyncio.sleep(LOOK_EVERY)
                if self._plan is None:
                    continue
                key = self._plan[0]
                if (
                    seen is not None
                    and self._written_for == key
                    and not changed_between(seen, now)
                ):
                    continue
                done = await self._read_written()
                seen, self._written_for = now, key
                if done != self._done:
                    self._done = done
                    self.changed()
            except Exception as error:  # noqa: BLE001 - the page still works
                self._written_for = self._plan[0] if self._plan else None
                print(f"DeepThought pane: {error}", file=sys.stderr)
                await asyncio.sleep(LOOK_EVERY)

    async def _read_written(self):
        key, export, _, spans, declared = self._plan
        steps = {s.get("id"): s for s in export.get("steps") or ()}
        nodes = []
        for n in (export.get("layer") or {}).get("nodes") or ():
            if n.get("role") in ("changed", "added", "deleted"):
                ident = step_id(n.get("reason"))
                step = steps.get(ident) or {}
                path = new_file(step) if n["role"] == "added" else None
                # Code in a new file is written once a line names it; a new
                # file, once it is there.
                whole = path and f"/{path}".endswith(f"/{step.get('name')}")
                nodes.append((ident, {**n, "new_file": path} if whole else n))
        files = {n["file"] for _, n in nodes if n.get("file")}
        if files and not any((self.workspace / f).exists() for f in files):
            return set()  # The plan is about another folder.
        commit = await self.views.commit_of(key[0], key[1])
        diff = await asyncio.to_thread(working_diff, self.workspace, commit)
        return written(nodes, diff, spans, declared)


_SHOWN = ("n", "tool", "kind", "title", "state", "started", "ended")


def parts_below(base, folder):
    """The parts with files in ``folder``, unless it is most of the system."""
    held = {box for f, box in base["parts"].items() if f.startswith(f"{folder}/")}
    return sorted(held) if len(held) <= PARTS_OF_A_FOLDER else []


def part_of(base, homes, file):
    from ..maps.scope import home_component

    if file in base["parts"]:
        return base["parts"][file]
    home = home_component(homes.get(file, []))
    if home is None:
        return None
    return base["fold"].get(home["qualified_name"], home["qualified_name"])


def working_diff(workspace, commit):
    """What the checkout ``workspace`` changes since ``commit``, or since its
    HEAD when it does not hold that commit."""
    from deepthought.planning.edit_check import working_copy_diff

    top = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "--verify", "--quiet", "HEAD"],
        capture_output=True,
        check=False,
    )
    if top.returncode != 0:
        return ""  # Not a Git checkout, or one with no commit yet.
    base = commit and resolve_ref(workspace, commit)
    return working_copy_diff(workspace, base=base or "HEAD")


class PaneServer(ViewServer):
    """The viewer's endpoints and the pane's own, for this computer only."""

    def __init__(self, pane, **kwargs):
        super().__init__(pane.views, **kwargs)
        self.pane = pane
        self._key = self._note = None

    async def respond(self, head, body=b""):
        host = _headers(head).get("host", "")
        name = host if host.endswith("]") else host.rsplit(":", 1)[0]
        if name not in _LOOPBACK:
            # Another site's page that resolves its own name to this address.
            return _json(403, {"error": "the pane answers this computer only"})
        parts = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
        url = urlsplit(parts[1]) if len(parts) == 3 else None
        if url is not None and parts[0] == "POST" and url.path in _WITH_KEY:
            given = _headers(head).get("x-deepthought-key", "")
            if not self._key or not hmac.compare_digest(given, self._key):
                return _json(403, {"error": "this needs the key of the pane's card"})
            try:
                said = json.loads(body)
                if not isinstance(said, dict):
                    raise ValueError("not an object")
            except ValueError:
                return _json(400, {"error": "the body must be a JSON object"})
            return _json(200, self._hear(url.path, said))
        if url is not None and parts[0] == "GET":
            if url.path == "/api/pane/session":
                since = parse_qs(url.query).get("since", ["0"])[0]
                await self.pane.news(int(since) if since.isdigit() else 0)
                return _json(200, await self.pane.steps())
            if url.path == "/api/pane/picture":
                return _json(200, await self.pane.picture())
        return await super().respond(head, body)

    def follow_with(self, key, note):
        """Take events that carry ``key``, and give the agent ``note``."""
        self._key, self._note = key, note

    def _hear(self, path, said):
        chats = self.pane.chats
        if path == "/api/pane/call":
            chats.called(said)
            return {}
        if path == "/api/pane/event":
            event = said.get("event")
            if not isinstance(event, dict):
                return {"taken": False}
            taken = chats.take(event, claim=said.get("claim") is True)
            if self.pane.workspace is None:
                self.pane.workspace = chats.workspace
            return {"taken": taken}
        new = chats.tell_once(str(said.get("session_id") or "") or None)
        return {"note": self._note if new else None}


_WITH_KEY = frozenset(("/api/pane/call", "/api/pane/event", "/api/pane/note"))
# Tells the agent about the page that follows it.
NOTE = (
    "The person can watch your work on a live map at {url}. If this app has a "
    "browser pane you can open, open that address there once, now, then go on "
    "with what they asked; otherwise give them the link. Do not read or click "
    "the page, and do not retry."
)


class PaneThread:
    """Runs the folder's pane beside this MCP server, or stands by while the
    server of another chat does. ``url`` is None until there is a pane, and
    stays None when none could start (the tools work without it)."""

    def __init__(self, settings, *, port, workspace=None):
        self.url = None
        self._place = Place(workspace)
        self.calls = Calls(self._place)
        self._settings = settings
        self._port = port
        self._workspace = workspace
        self._ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="deepthought-pane", daemon=True
        )

    def note(self):
        """What to tell the agent about the page, once in each chat."""
        card = self._place.card()
        return ((card and tell(card, "/api/pane/note", {})) or {}).get("note")

    def start(self, timeout=10):
        self._thread.start()
        self._ready.wait(timeout)
        return self.url

    def _run(self):
        try:
            while not self._place.hold():
                card = self._place.card()
                if card:
                    self.url = _address(card["port"])
                    self._ready.set()
                time.sleep(STAND_BY)
            asyncio.run(self._serve())
        except Exception as error:  # noqa: BLE001 - never stops the tools
            print(f"DeepThought: no live pane: {error}", file=sys.stderr)
        finally:
            self._place.let_go()
            self.url = None
            self._ready.set()

    async def _serve(self):
        from deepthought.storage.graph.connection import Neo4jConnectionManager

        from .reads import PaneViews

        manager = Neo4jConnectionManager(**self._settings)
        driver = await manager.connect()
        try:
            views = PaneViews(
                driver,
                database=self._settings["database"],
                sources={None: self._workspace} if self._workspace else None,
            )
            chats = Chats(self._workspace)
            kept = self._place.kept()
            if kept:
                chats.load(kept)
            pane = Pane(chats, views, self._workspace)
            chats.listen(pane.changed)
            server = PaneServer(pane)
            listener = await _listen(server.handle, self._place.last_port(), self._port)
            port = listener.sockets[0].getsockname()[1]
            self.url = _address(port)
            server.follow_with(self._place.show(port), NOTE.format(url=self.url))
            self._ready.set()
            atexit.register(self._place.take_back)
            beside_it = [
                asyncio.ensure_future(pane.watch()),
                asyncio.ensure_future(self._keep(chats)),
            ]
            try:
                async with listener:
                    await listener.serve_forever()
            finally:
                for task in beside_it:
                    task.cancel()
        finally:
            await manager.close()

    async def _keep(self, chats):
        """Keep the chats for the server that may take over."""
        news = True

        def changed():
            nonlocal news
            news = True

        chats.listen(changed)
        while True:
            try:
                if news:
                    news = False
                    await asyncio.to_thread(self._place.keep, chats.dump())
                else:
                    self._place.still_here()
            except OSError as error:
                print(f"DeepThought pane: {error}", file=sys.stderr)
            await asyncio.sleep(STAND_BY)


def _address(port):
    return f"http://localhost:{port}/?live"


async def _listen(handle, *first):
    """Listen on the first free port: each of ``first`` that is one, then
    those after the last. A folder keeps its address while it can."""
    wanted = [p for p in first if p]
    last = wanted[-1]
    ports = [*wanted[:-1], *range(last, min(last + PORTS_TRIED, 65536))]
    for port in ports:
        try:
            return await asyncio.start_server(
                handle, "127.0.0.1", port, limit=MAX_REQUEST_BYTES
            )
        except OSError:
            continue
    raise OSError(f"no free port from {last} to {last + PORTS_TRIED - 1}")
