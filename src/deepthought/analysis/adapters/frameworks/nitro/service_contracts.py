"""Nitro server routes (Nuxt's server engine), read from the file system.

A Nuxt project is a directory with a ``nuxt.config.{ts,js,mjs,mts}``; its
server directory is ``server`` (or a literal ``serverDir`` the config
sets). A standalone Nitro project has a ``nitro.config.{ts,js,mjs,mts}``
and its sources under a literal ``srcDir``, else the directory itself.
Files under the server directory's ``api`` serve paths under the API base
(a literal ``apiBaseURL``, else ``/api``); files under ``routes`` serve
paths from ``/``.

A file's path is its route: an ``index`` file serves its directory,
``[name]`` is a variable (also inside a segment), ``[...name]`` or
``[...]`` the rest of the path. A ``.get``, ``.post``, ... suffix before
the extension restricts the route to that method; without one it takes
every method. The handler is the module's default export, so the route
belongs to the file.
"""

import re
from pathlib import PurePosixPath

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.routes.http import (
    ANY_METHOD,
    HTTP_METHODS,
)
from deepthought.analysis.tools.service_contracts.model import HttpRoute

_SUFFIXES = (".ts", ".js", ".mjs", ".cjs", ".mts", ".cts", ".tsx", ".jsx")
_NUXT_CONFIGS = (
    "nuxt.config.ts",
    "nuxt.config.js",
    "nuxt.config.mjs",
    "nuxt.config.mts",
)
_NITRO_CONFIGS = (
    "nitro.config.ts",
    "nitro.config.js",
    "nitro.config.mjs",
    "nitro.config.mts",
)
_REST = re.compile(r"\[\.\.\.(\w*)\]")
_VARIABLE = re.compile(r"\[(\w+)\]")


def _option(config, name):
    """A literal string the config gives option ``name``, else None."""
    values = re.findall(rf"\b{name}\s*:\s*(['\"`])([^'\"`$]*)\1", config)
    return values[0][1] if len(values) == 1 else None


def _read(path):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def nitro_projects(root, files):
    """{server directory ("" for the root): API base} of the Nuxt and Nitro
    projects above ``files``."""
    found, seen = {}, set()
    for file in files:
        for directory in PurePosixPath(file).parents:
            key = "" if directory.as_posix() == "." else directory.as_posix()
            if key in seen:
                break
            seen.add(key)
            nuxt = next(
                (root / key / n for n in _NUXT_CONFIGS if (root / key / n).is_file()),
                None,
            )
            nitro = next(
                (root / key / n for n in _NITRO_CONFIGS if (root / key / n).is_file()),
                None,
            )
            if nuxt is None and nitro is None:
                continue
            config = _read(nuxt or nitro)
            if nuxt is not None:
                source = _option(config, "serverDir") or "server"
            else:
                source = _option(config, "srcDir") or ""
            source = source.removeprefix("./").strip("/")
            source = "" if source == "." else source
            server = "/".join(p for p in (key, source) if p)
            found[server] = "/" + (_option(config, "apiBaseURL") or "/api").strip("/")
            break
    return found


def _segment(part):
    part = _REST.sub(lambda m: "{*" + (m.group(1) or "rest") + "}", part)
    return _VARIABLE.sub(lambda m: "{" + m.group(1) + "}", part)


def route_of(file, projects):
    """(methods, path) of the route a Nitro handler file serves, else None."""
    if not file.endswith(_SUFFIXES) or file.endswith(".d.ts"):
        return None
    path = PurePosixPath(file)
    for server, api in sorted(projects.items(), key=lambda p: -len(p[0])):
        if server and not path.is_relative_to(server):
            continue
        relative = path.relative_to(server).parts if server else path.parts
        if len(relative) < 2 or relative[0] not in ("api", "routes"):
            continue
        base = api if relative[0] == "api" else ""
        name = relative[-1]
        for suffix in _SUFFIXES:
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        methods = (ANY_METHOD,)
        stem, dot, verb = name.rpartition(".")
        if dot and verb.upper() in HTTP_METHODS:
            methods, name = (verb.upper(),), stem
        parts = [*relative[1:-1], name]
        if parts[-1] == "index":
            parts.pop()
        return methods, base.rstrip("/") + "/" + "/".join(_segment(p) for p in parts)
    return None


def nitro_route(repository_id, file, found):
    """The HttpRoute of a handler file, from ``route_of``'s answer."""
    methods, path = found
    key = f"{','.join(methods)} {path}"
    return HttpRoute(
        id=identifier(repository_id, file, key, "HttpRoute", 0),
        file=file,
        line=1,
        column=0,
        handler_id=None,
        methods=methods,
        path=path,
        framework="nitro",
    )


def prepare(root, sources):
    """The Nitro route reader for a repository, or None when no source is a
    handler file of a Nuxt or Nitro project."""
    projects = nitro_projects(
        root,
        [
            coverage.file
            for coverage, _, _ in sources
            if "/api/" in coverage.file or "/routes/" in coverage.file
        ],
    )
    if not projects:
        return None

    def read(tree, content, repository_id, file, definitions):
        found = route_of(file, projects)
        if found is None:
            return [], []
        return [nitro_route(repository_id, file, found)], []

    return read
