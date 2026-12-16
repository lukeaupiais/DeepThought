"""SvelteKit endpoints, read from the file system.

A SvelteKit project is a directory whose package.json depends on
``@sveltejs/kit``. Its endpoints are ``src/routes/**/+server.{js,ts}``
files: the directories are the route, without groups (``(name)``); the
methods are the HTTP verbs the module exports, and an exported ``fallback``
handles every other method.

``[name]`` and ``[name=matcher]`` are route variables, also inside a
segment (``[id].json``); ``[...rest]`` matches the rest of the path, and an
optional ``[[name]]`` gives the route with and without that segment. A
literal ``paths.base`` in ``svelte.config.{js,mjs,cjs,ts}`` prefixes every
route.
"""

import itertools
import json
import re
from pathlib import PurePosixPath

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.routes.http import ANY_METHOD
from deepthought.analysis.tools.service_contracts.model import HttpRoute
from deepthought.analysis.adapters.frameworks.nextjs.service_contracts import _exports

_VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
_ENDPOINT = re.compile(r"^src/routes/(?:(.*)/)?\+server\.(?:js|ts|mjs|cjs)$")
_CONFIGS = (
    "svelte.config.js",
    "svelte.config.mjs",
    "svelte.config.cjs",
    "svelte.config.ts",
)
_OPTIONAL = re.compile(r"\[\[([^\[\]=]+)(?:=[^\[\]]+)?\]\]")
_REST = re.compile(r"\[\.\.\.([^\[\]=]+)(?:=[^\[\]]+)?\]")
_VARIABLE = re.compile(r"\[([^\[\]=.]+)(?:=[^\[\]]+)?\]")


def sveltekit_projects(root, files):
    """{project directory ("" for the root): base path} of the SvelteKit
    projects above ``files``."""
    found = {}
    seen = set()
    for file in files:
        for directory in PurePosixPath(file).parents:
            key = "" if directory.as_posix() == "." else directory.as_posix()
            if key in seen:
                break
            seen.add(key)
            manifest = root / directory / "package.json"
            if not manifest.is_file():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                break
            listed = {}
            for field in ("dependencies", "devDependencies"):
                if isinstance(data, dict) and isinstance(data.get(field), dict):
                    listed.update(data[field])
            if "@sveltejs/kit" in listed:
                found[key] = _base_path(root / directory)
            break
    return found


def _base_path(directory):
    """A literal ``paths.base`` the project's SvelteKit config sets, else ""."""
    for name in _CONFIGS:
        path = directory / name
        if not path.is_file():
            continue
        try:
            config = path.read_text(encoding="utf-8")
        except OSError:
            return ""
        values = re.findall(
            r"\bpaths\s*:\s*\{[^{}]*?\bbase\s*:\s*(['\"`])([^'\"`$]*)\1", config
        )
        return values[0][1] if len(values) == 1 else ""
    return ""


def _variants(part):
    """The route segments one directory name stands for ("" for none)."""
    optional = _OPTIONAL.fullmatch(part)
    if optional:
        return ["{" + optional.group(1) + "}", ""]
    rest = _REST.fullmatch(part)
    if rest:
        return ["{*" + rest.group(1) + "}"]
    written = _OPTIONAL.sub(lambda m: "{" + m.group(1) + "}", part)
    written = _REST.sub(lambda m: "{" + m.group(1) + "}", written)
    return [_VARIABLE.sub(lambda m: "{" + m.group(1) + "}", written)]


def endpoint_paths(file, projects):
    """The route paths a SvelteKit ``+server`` file serves, else None."""
    path = PurePosixPath(file)
    for project, base in sorted(projects.items(), key=lambda p: -len(p[0])):
        if project and not path.is_relative_to(project):
            continue
        relative = path.relative_to(project).as_posix() if project else file
        match = _ENDPOINT.match(relative)
        if not match:
            continue
        parts = [
            p
            for p in (match.group(1) or "").split("/")
            if p and not (p.startswith("(") and p.endswith(")"))
        ]
        paths = set()
        for chosen in itertools.product(*map(_variants, parts)):
            paths.add(base + "/" + "/".join(p for p in chosen if p))
        return sorted(paths)
    return None


def extract_sveltekit(tree, content, repository_id, file, definitions, paths):
    """The routes of one ``+server`` file; ``paths`` is ``endpoint_paths``'s
    answer for it."""
    names, _ = _exports(tree.root_node, content)
    own = {}
    for definition in definitions:
        if definition.file == file:
            own.setdefault(definition.symbol.rpartition(".")[2], []).append(definition)

    def handler(name):
        found = own.get(name, [])
        return found[0].id if len(found) == 1 else None

    listed = [((verb,), handler(names[verb])) for verb in _VERBS if verb in names]
    if "fallback" in names:
        listed.append(((ANY_METHOD,), handler(names["fallback"])))
    routes = []
    for path in paths:
        for methods, handler_id in listed:
            key = f"{','.join(methods)} {path}"
            routes.append(
                HttpRoute(
                    id=identifier(repository_id, file, key, "HttpRoute", 0),
                    file=file,
                    line=1,
                    column=0,
                    handler_id=handler_id,
                    methods=methods,
                    path=path,
                    framework="sveltekit",
                )
            )
    return routes


def prepare(root, sources):
    """The SvelteKit endpoint reader for a repository, or None when no
    ``+server`` file is in a SvelteKit project."""
    projects = sveltekit_projects(
        root,
        [coverage.file for coverage, _, _ in sources if "+server." in coverage.file],
    )
    if not projects:
        return None

    def read(tree, content, repository_id, file, definitions):
        paths = endpoint_paths(file, projects)
        if not paths:
            return [], []
        return extract_sveltekit(
            tree, content, repository_id, file, definitions, paths
        ), []

    return read
