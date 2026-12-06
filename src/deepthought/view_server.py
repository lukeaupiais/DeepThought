"""A small local HTTP server for the system viewer.

``deepthought-graph view`` serves the built viewer app and read-only JSON
endpoints over ``SystemViews``:

- ``GET /api/repositories``: each repository's latest complete snapshot;
- ``GET /api/view/services?repo=&snapshot=``: the service map;
- ``GET /api/evidence?repo=&snapshot=&kind=&from=&to=``: one line's evidence;
- ``GET /api/view/inside?repo=&snapshot=&component=[&path=][&symbol=][&line=]``:
  one component, folder, file or declaration from the inside, or with
  ``line`` the stored links behind one of its lines;
- ``GET /api/view/architecture?repo=&snapshot=[&area=][&group_by=]``: the
  drawn architecture, its areas or the boxes of one area, grouped by owner,
  namespace, compose_profile, folder or links;
- ``GET /api/open?repo=&snapshot=&path=&line=``: the view that line opens;
- ``GET /api/locate?repo=&snapshot=&path=[&line=]``: the component, file and
  top-level declaration that a file and line are drawn in;
- ``GET /api/lens?repo=&snapshot=&path=&line=``: the Lens for the code at
  a file and line (flow and coupling through contracts), and
  ``GET /api/lens/impact`` with the same query, what depends on it, and
  ``GET /api/lens/path`` with the same query, the request path from it;
- ``GET /api/view/data?repo=&snapshot=[&line=]``: the data-flow view (which
  components write, read, publish, consume, serve and call each contract),
  or with ``line`` the stored links behind one of its lines;
- ``GET /api/view/field?repo=&snapshot=&field=[&line=]``: the path of one
  field or column (where its value is copied and stored, and which
  components write and read each place), or with ``line`` the stored links
  behind one of its lines;
- ``GET /api/plans[?repo=]`` and ``GET /api/plan?repo=&snapshot=&plan=``:
  the plans in the directory given with ``--plans`` (with ``repo``, also the
  plans kept in the graph for it, named ``graph:PLAN_ID``), and one checked
  against a snapshot. ``plan=`` on a view draws that plan's places on it.

It listens on the loopback interface only, answers GET and HEAD, and uses no
web framework, so it adds no dependency to the package. The database password
stays in this process; the browser only ever sees views.
"""

import asyncio
import json
import mimetypes
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

# Where the built viewer app is put (web/ builds into it; not in git).
APP_DIR = Path(__file__).with_name("view_app")
MAX_REQUEST_BYTES = 16384

_MISSING_APP = (
    "<!doctype html><meta charset=utf-8><title>DeepThought viewer</title>"
    "<p>The viewer app is not built. Run <code>npm ci && npm run build</code> "
    "in the repository's <code>web/</code> folder, or pass <code>--app</code>. "
    "The JSON endpoints under <code>/api/</code> work without it.</p>"
)


class ViewServer:
    def __init__(self, views, *, app_dir=APP_DIR):
        self.views = views
        self.app_dir = Path(app_dir).resolve()

    async def handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            writer.close()
            return
        try:
            status, headers, body = await self.respond(head)
        except Exception as error:  # A failed read is the client's answer.
            status, headers, body = _json(500, {"error": str(error)})
        reason = {
            200: "OK",
            400: "Bad Request",
            404: "Not Found",
            405: "Method Not Allowed",
            500: "Internal Server Error",
        }[status]
        lines = [f"HTTP/1.1 {status} {reason}"]
        headers = {
            **headers,
            "Content-Length": str(len(body)),
            "Connection": "close",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        }
        lines += [f"{key}: {value}" for key, value in headers.items()]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        if not head.startswith(b"HEAD "):
            writer.write(body)
        try:
            await writer.drain()
        finally:
            writer.close()

    async def respond(self, head):
        request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        parts = request_line.split(" ")
        if len(parts) != 3:
            return _json(400, {"error": "malformed request"})
        method, target, _ = parts
        if method not in ("GET", "HEAD"):
            return _json(405, {"error": "only GET and HEAD are served"})
        url = urlsplit(target)
        query = {
            k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()
        }
        path = unquote(url.path)
        try:
            if path == "/api/repositories":
                return _json(200, {"repositories": await self.views.repositories()})
            if path == "/api/view/services":
                return _json(
                    200,
                    await self.views.service_map(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        **_plan(query),
                    ),
                )
            if path == "/api/view/data":
                return _json(
                    200,
                    await self.views.data_map(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        line=query.get("line") or None,
                    ),
                )
            if path == "/api/view/field":
                return _json(
                    200,
                    await self.views.field_path(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        _required(query, "field"),
                        line=query.get("line") or None,
                    ),
                )
            if path == "/api/plans":
                plans = self.views.plans()
                if query.get("repo"):
                    plans = plans + await self.views.graph_plans(query["repo"])
                return _json(200, {"plans": plans})
            if path == "/api/plan":
                return _json(
                    200,
                    await self.views.plan(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        _required(query, "plan"),
                    ),
                )
            if path == "/api/evidence":
                return _json(
                    200,
                    await self.views.line_evidence(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        _required(query, "kind"),
                        _required(query, "from"),
                        _required(query, "to"),
                    ),
                )
            if path in ("/api/lens", "/api/lens/impact", "/api/lens/path"):
                line = _required(query, "line")
                if not line.isdigit() or int(line) < 1:
                    raise ValueError("line must be a positive number")
                read = {
                    "/api/lens": self.views.lens,
                    "/api/lens/impact": self.views.lens_impact,
                    "/api/lens/path": self.views.request_path,
                }[path]
                return _json(
                    200,
                    await read(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        _required(query, "path"),
                        int(line),
                    ),
                )
            if path == "/api/locate":
                line = query.get("line")
                if line is not None and not line.isdigit():
                    raise ValueError("line must be a positive number")
                return _json(
                    200,
                    await self.views.locate(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        _required(query, "path"),
                        int(line) if line else None,
                    ),
                )
            if path == "/api/view/architecture":
                return _json(
                    200,
                    await self.views.architecture(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        area=query.get("area") or None,
                        group_by=query.get("group_by") or None,
                        **_plan(query),
                    ),
                )
            if path == "/api/open":
                line = _required(query, "line")
                if not line.isdigit() or int(line) < 1:
                    raise ValueError("line must be a positive number")
                return _json(
                    200,
                    await self.views.open_at(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        _required(query, "path"),
                        int(line),
                        group_by=query.get("group_by") or None,
                    ),
                )
            if path == "/api/view/inside":
                return _json(
                    200,
                    await self.views.inside(
                        _required(query, "repo"),
                        _required(query, "snapshot"),
                        _required(query, "component"),
                        path=query.get("path"),
                        symbol=query.get("symbol") or None,
                        line=query.get("line") or None,
                        **_plan(query),
                    ),
                )
        except ValueError as error:
            return _json(400, {"error": str(error)})
        if path.startswith("/api/"):
            return _json(404, {"error": "no such endpoint"})
        return self.static(path)

    def static(self, path):
        if not (self.app_dir / "index.html").is_file():
            return (
                200,
                {"Content-Type": "text/html; charset=utf-8"},
                _MISSING_APP.encode(),
            )
        relative = path.lstrip("/") or "index.html"
        file = (self.app_dir / relative).resolve()
        if not file.is_relative_to(self.app_dir) or not file.is_file():
            # The app routes in the browser: unknown paths get its page.
            file = self.app_dir / "index.html"
        kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind in ("application/javascript",):
            kind += "; charset=utf-8"
        return 200, {"Content-Type": kind}, file.read_bytes()


def _plan(query):
    """The plan to draw on a view, when the request names one."""
    return {"plan": query["plan"]} if query.get("plan") else {}


def _required(query, name):
    value = query.get(name)
    if not value:
        raise ValueError(f"query parameter {name!r} is required")
    return value


def _json(status, payload):
    body = json.dumps(payload, sort_keys=True, default=str).encode()
    return status, {"Content-Type": "application/json"}, body


async def serve(views, *, host="127.0.0.1", port=8765, app_dir=APP_DIR, ready=None):
    """Serve until cancelled. ``ready`` is called with the bound URL."""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("the viewer serves the loopback interface only")
    server = ViewServer(views, app_dir=app_dir)
    listener = await asyncio.start_server(
        server.handle, host, port, limit=MAX_REQUEST_BYTES
    )
    bound = listener.sockets[0].getsockname()
    url = f"http://{'[' + bound[0] + ']' if ':' in bound[0] else bound[0]}:{bound[1]}/"
    if ready is not None:
        ready(url)
    async with listener:
        await listener.serve_forever()
