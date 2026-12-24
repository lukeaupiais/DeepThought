"""Serves the live pane from the MCP server's own process.

One chat has one MCP server, so one pane: the page the app's browser pane
opens beside the chat shows the steps of that chat and no other. The pane has
its own thread, event loop and database connection, so drawing never holds up
the agent's next call. It listens on the loopback interface only, on the first
free port of a small range, and only reads.

On top of the viewer's endpoints (``viewer.server``) it answers:

- ``GET /api/pane/session?since=N``: the steps so far, each with the nodes of
  the picture it named (``at``) and those its reply reached (``reached``).
  Waits until there is something newer than version ``N``;
- ``GET /api/pane/picture``: the system with the plan on it
  (``pane.picture``).

Set ``DEEPTHOUGHT_PANE=off`` to serve no pane, and ``DEEPTHOUGHT_PANE_PORT``
to choose the first port tried.
"""

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from deepthought.planning.overlay import new_file

from ..changes.live import changed_between, resolve_ref, watched_files
from ..changes.workspaces import repository_name
from ..server import _LOOPBACK, MAX_REQUEST_BYTES, ViewServer, _headers, _json
from .picture import assemble, base_picture, step_id
from .progress import written

FIRST_PORT = 8790
PORTS_TRIED = 40
# How long a page's question waits for news before it is asked again.
WAIT = 20
# How often the working copy is looked at while a page is open.
LOOK_EVERY = 1.5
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


class Pane:
    """What the page shows, read from the session, the graph and the working
    copy. Lives on the pane's own loop."""

    def __init__(self, session, views, workspace=None):
        self.session = session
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
            self._names = {}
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
        steps = self.session.read()["steps"]
        for step in steps[-1:]:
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
        repo, snapshot, _ = await self.where()
        out = []
        for step in read["steps"]:
            shown = {
                k: step[k] for k in ("n", "tool", "title", "state", "started", "ended")
            }
            placed = {"at": [], "reached": []}
            if snapshot is not None:
                placed = await self.placed(step, repo, snapshot)
            out.append(shown | placed)
        return {"version": self.version, "steps": out}

    async def placed(self, step, repo, snapshot):
        """The nodes a step named and the ones its reply reached."""
        base = await self.base(repo, snapshot)
        await self._know(step["subjects"], repo, snapshot, base)
        at, reached = [], []
        for name in step["subjects"]:
            for node in self._names.get(name, ()):
                if node not in at:
                    at.append(node)
        for file, _ in step["places"]:
            node = base["parts"].get(file) or self._names.get(("file", file))
            if node and node not in at and node not in reached:
                reached.append(node)
        return {"at": at, "reached": reached}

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
        """Tick steps off as their code is written, while a page is open."""
        seen = None
        while True:
            await asyncio.sleep(LOOK_EVERY)
            if self.workspace is None or not self.open or self._plan is None:
                continue
            try:
                now = await asyncio.to_thread(watched_files, self.workspace)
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

    async def respond(self, head, body=b""):
        host = _headers(head).get("host", "")
        name = host if host.endswith("]") else host.rsplit(":", 1)[0]
        if name not in _LOOPBACK:
            # Another site's page that resolves its own name to this address.
            return _json(403, {"error": "the pane answers this computer only"})
        parts = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
        url = urlsplit(parts[1]) if len(parts) == 3 else None
        if url is not None and parts[0] == "GET":
            if url.path == "/api/pane/session":
                since = parse_qs(url.query).get("since", ["0"])[0]
                await self.pane.news(int(since) if since.isdigit() else 0)
                return _json(200, await self.pane.steps())
            if url.path == "/api/pane/picture":
                return _json(200, await self.pane.picture())
        return await super().respond(head, body)


class PaneThread:
    """Runs the pane beside the MCP server. ``url`` is None until it listens,
    and stays None when it could not start (the tools work without it)."""

    def __init__(self, session, settings, *, port, workspace=None):
        self.session = session
        self.url = None
        self._settings = settings
        self._port = port
        self._workspace = workspace
        self._pane = None
        self._ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="deepthought-pane", daemon=True
        )

    @property
    def open(self):
        """Whether a page is looking at the pane."""
        return self._pane is not None and self._pane.open

    def start(self, timeout=10):
        self._thread.start()
        self._ready.wait(timeout)
        return self.url

    def _run(self):
        try:
            asyncio.run(self._serve())
        except Exception as error:  # noqa: BLE001 - never stops the tools
            print(f"DeepThought: no live pane: {error}", file=sys.stderr)
        finally:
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
            pane = Pane(self.session, views, self._workspace)
            loop = asyncio.get_running_loop()

            def tell():
                try:
                    loop.call_soon_threadsafe(pane.changed)
                except RuntimeError:
                    pass  # The pane has stopped.

            self.session.listen(tell)
            listener = await _listen(PaneServer(pane).handle, self._port)
            self._pane = pane
            port = listener.sockets[0].getsockname()[1]
            self.url = f"http://localhost:{port}/?live"
            self._ready.set()
            watching = asyncio.ensure_future(pane.watch())
            try:
                async with listener:
                    await listener.serve_forever()
            finally:
                watching.cancel()
        finally:
            await manager.close()


async def _listen(handle, first):
    """Listen on the first free port from ``first``: each open chat has its
    own pane."""
    for port in range(first, min(first + PORTS_TRIED, 65536)):
        try:
            return await asyncio.start_server(
                handle, "127.0.0.1", port, limit=MAX_REQUEST_BYTES
            )
        except OSError:
            continue
    raise OSError(f"no free port from {first} to {first + PORTS_TRIED - 1}")
