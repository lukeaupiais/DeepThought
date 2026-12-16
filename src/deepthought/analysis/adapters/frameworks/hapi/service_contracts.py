"""hapi routes.

A hapi project is a directory whose package.json depends on ``@hapi/hapi``
or ``hapi``. In its JavaScript and TypeScript files, ``x.route(config)``
with an object literal holding ``path`` (or a list of them) declares a
route: ``method`` is a verb, ``'*'`` or a list; the handler is ``handler``,
``options.handler`` or ``config.handler`` (a named function of the file
handles the route; an inline function or one from elsewhere leaves the
route to the file). Path parameters ``{id}`` and ``{id?}`` are variables,
``{rest*}`` the rest of the path.

A plugin registered with a route prefix prefixes the routes of its file:
an object literal holding ``plugin`` (a relative module path, or a name
bound to ``require`` of one) and ``routes: {prefix}`` (directly, as
``server.register`` and glue manifests take it, or under ``options``),
resolved from the declaring file's directory or its project's.
"""

import json
import posixpath
import re
from pathlib import PurePosixPath

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.values.folding import Folder, text
from deepthought.analysis.tools.service_contracts.routes.http import (
    ANY_METHOD,
    HTTP_METHODS,
    PLACEHOLDER,
)
from deepthought.analysis.tools.service_contracts.model import HttpRoute, Unread

_PACKAGES = ("@hapi/hapi", "hapi")
_SUFFIXES = ("", ".js", ".ts", ".mjs", ".cjs", "/index.js", "/index.ts")


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _object(node, content):
    found = {}
    if node is None or node.type != "object":
        return found
    for pair in node.named_children:
        if pair.type == "pair":
            key = text(pair.child_by_field_name("key"), content).strip("'\"`")
            found[key] = pair.child_by_field_name("value")
    return found


def hapi_projects(root, files):
    """Directories ("" for the root) of the packages depending on hapi
    above ``files``."""
    found, seen = set(), {}
    for file in files:
        for directory in PurePosixPath(file).parents:
            key = "" if directory.as_posix() == "." else directory.as_posix()
            if key in seen:
                break
            manifest = root / key / "package.json"
            if not manifest.is_file():
                seen[key] = None
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            listed = {}
            for field in ("dependencies", "devDependencies", "peerDependencies"):
                if isinstance(data, dict) and isinstance(data.get(field), dict):
                    listed.update(data[field])
            seen[key] = key if any(p in listed for p in _PACKAGES) else None
            if seen[key] is not None:
                found.add(key)
            break
    return found


def project_of(file, projects):
    for project in sorted(projects, key=len, reverse=True):
        if not project or file.startswith(project + "/"):
            return project
    return None


def _module_file(written, file, project, files):
    if not written.startswith("."):
        return None
    for base in (posixpath.dirname(file), project):
        path = posixpath.normpath(posixpath.join(base, written))
        for suffix in _SUFFIXES:
            if path + suffix in files:
                return path + suffix
    return None


def plugin_prefixes(sources, projects, files):
    """{plugin file: prefixes} of the plugins registered with a route
    prefix, from ``sources`` ((file, content, tree))."""
    found = {}
    for file, content, tree in sources:
        if b"prefix" not in content:
            continue
        project = project_of(file, projects)
        folder = Folder("typescript", tree.root_node, content)
        required = {}
        for node in _walk(tree.root_node):
            if node.type != "variable_declarator":
                continue
            name, value = (
                node.child_by_field_name("name"),
                node.child_by_field_name("value"),
            )
            if (
                name is not None
                and name.type == "identifier"
                and value is not None
                and value.type == "call_expression"
                and text(value.child_by_field_name("function"), content) == "require"
            ):
                arguments = value.child_by_field_name("arguments").named_children
                if arguments and arguments[0].type == "string":
                    required[text(name, content)] = text(arguments[0], content)[1:-1]
        for node in _walk(tree.root_node):
            if node.type != "object":
                continue
            entry = _object(node, content)
            if "plugin" not in entry:
                continue
            routes = _object(entry.get("routes"), content) or _object(
                _object(entry.get("options"), content).get("routes"), content
            )
            if "prefix" not in routes:
                continue
            plugin = entry["plugin"]
            written = None
            if plugin.type == "string":
                written = text(plugin, content)[1:-1]
            elif plugin.type == "identifier":
                written = required.get(text(plugin, content))
            target = (
                None if written is None else _module_file(written, file, project, files)
            )
            prefix = folder.evaluate(routes["prefix"])
            if target is not None and PLACEHOLDER not in prefix:
                found.setdefault(target, set()).add(prefix.rstrip("/"))
    return {k: sorted(v) for k, v in found.items()}


def _path(written):
    written = re.sub(r"\{(\w+)\*\d*\}", lambda m: "{*" + m.group(1) + "}", written)
    return re.sub(r"\{(\w+)\?\}", lambda m: "{" + m.group(1) + "}", written)


def extract_hapi(tree, content, repository_id, file, definitions, prefixes):
    """(routes, unread) of the ``route`` calls of one file of a hapi
    project; ``prefixes`` are its plugin prefixes ([""] for none)."""
    folder = Folder("typescript", tree.root_node, content)
    named = {}
    for d in definitions:
        if d.file == file:
            named.setdefault(d.symbol, []).append(d)
    routes, unread, ordinals = [], [], {}
    for node in _walk(tree.root_node):
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        if function is None or function.type != "member_expression":
            continue
        if text(function.child_by_field_name("property"), content) != "route":
            continue
        arguments = [
            a
            for a in node.child_by_field_name("arguments").named_children
            if a.type != "comment"
        ]
        if len(arguments) != 1:
            continue
        configs = (
            [c for c in arguments[0].named_children if c.type != "comment"]
            if arguments[0].type == "array"
            else [arguments[0]]
        )
        for config in configs:
            entry = _object(config, content)
            if "path" not in entry:
                continue
            line = config.start_point.row + 1
            path = folder.evaluate(entry["path"])
            method = entry.get("method")
            values = (
                [folder.evaluate(v) for v in method.named_children]
                if method is not None and method.type == "array"
                else [folder.evaluate(method)]
                if method is not None
                else []
            )
            methods = tuple(sorted({v.upper() for v in values}))
            if "*" in methods:
                methods = (ANY_METHOD,)
            if (
                PLACEHOLDER in path
                or not methods
                or any(m != ANY_METHOD and m not in HTTP_METHODS for m in methods)
            ):
                unread.append(Unread(file, line, "route", "path_not_literal"))
                continue
            handler = entry.get("handler")
            for outer in ("options", "config"):
                handler = handler or _object(entry.get(outer), content).get("handler")
            found = None
            if handler is not None and handler.type == "identifier":
                matches = named.get(text(handler, content), ())
                found = matches[0] if len(matches) == 1 else None
            for prefix in prefixes:
                full = _path(prefix + path if path != "/" or not prefix else prefix)
                full = full or "/"
                key = f"{','.join(methods)} {full}"
                ordinal = ordinals.get(key, 0)
                ordinals[key] = ordinal + 1
                routes.append(
                    HttpRoute(
                        id=identifier(repository_id, file, key, "HttpRoute", ordinal),
                        file=file,
                        line=line,
                        column=config.start_point.column,
                        handler_id=None if found is None else found.id,
                        methods=methods,
                        path=full,
                        framework="hapi",
                    )
                )
    return routes, unread


def prepare(root, sources):
    """The hapi route reader for a repository, or None when no source is in
    a hapi project: the route prefixes plugins are registered with are
    read across files first, then each file's route configs."""
    files = [coverage.file for coverage, _, _ in sources]
    projects = hapi_projects(root, files)
    if not projects:
        return None
    prefixes = plugin_prefixes(
        [
            (coverage.file, content, tree)
            for coverage, content, tree in sources
            if project_of(coverage.file, projects) is not None
        ],
        projects,
        set(files),
    )

    def read(tree, content, repository_id, file, definitions):
        if b".route(" not in content or project_of(file, projects) is None:
            return [], []
        return extract_hapi(
            tree, content, repository_id, file, definitions, prefixes.get(file, [""])
        )

    return read
