"""Starlette routes, from the library's documented routing table.

A route is a ``Route(path, endpoint, methods=[...])`` call (from
``starlette.routing``). Without ``methods`` a function endpoint serves GET,
and an ``HTTPEndpoint`` class serves the HTTP methods it defines, one route
each with that method as the handler. ``{name:type}`` is the variable
``{name}``.

A route is under the path of every ``Mount(path, routes=[...] | app=...)``
holding it, through ``Router(routes=...)`` and ``Starlette(routes=...)``
apps, ``Host`` (no path), lists and the names they are bound to (``routes =
[...]``, ``routes.append(...)``, ``routes += [...]``, a function returning
them), within the file and across imports. A route no Mount holds is at the
root.
"""

import re

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.values.folding import Folder, text
from deepthought.analysis.tools.service_contracts.routes.http import (
    HTTP_METHODS,
    PLACEHOLDER,
    join_paths,
)
from deepthought.analysis.tools.service_contracts.model import HttpRoute, Unread
from deepthought.analysis.tools.service_contracts.routes.web import (
    _keyword_arguments,
    _python_imports,
    _python_module_file,
    _python_origin,
    _string_list,
    _walk,
)

_VARIABLE = re.compile(r"\{([^{}:]+):[^{}]+\}")
_DEPTH = 6
# Nodes a route passes through on its way to the table holding it.
_TRANSPARENT = frozenset(
    {
        "list",
        "tuple",
        "list_splat",
        "parenthesized_expression",
        "expression_list",
        "keyword_argument",
        "argument_list",
        "binary_operator",
    }
)
# Where a written name or call hands its routes on: a table, a name bound to
# it (``app = build()``) or a function returning it.
_CARRIERS = _TRANSPARENT | {"return_statement", "assignment", "augmented_assignment"}
# Calls building a list in place: ``routes.append(Route(...))``.
_LIST_METHODS = frozenset({"append", "extend", "insert"})
# The keyword and position of each table call's argument holding routes.
_HOLDS = {
    "Mount": (("routes", 2), ("app", 1)),
    "Host": (("routes", 2), ("app", 1)),
    "Router": (("routes", 0),),
    "Starlette": (("routes", 1),),
}


def _from_starlette(origin):
    return bool(origin) and origin.split(".")[0] == "starlette"


def _kind(call, imports, content):
    """``Route``, ``Mount``, ``Host``, ``Router`` or ``Starlette`` for a call
    of that Starlette class; None otherwise."""
    if call.type != "call":
        return None
    origin = _python_origin(call.child_by_field_name("function"), imports, content)
    if not _from_starlette(origin):
        return None
    last = origin.rpartition(".")[2]
    return last if last == "Route" or last in _HOLDS else None


def _argument(call, content, keyword, position):
    keywords, positional = _keyword_arguments(
        call.child_by_field_name("arguments"), content
    )
    if keyword in keywords:
        return keywords[keyword]
    return positional[position] if len(positional) > position else None


def _scope(node):
    """The function a node is in, or None at module level."""
    current = node.parent
    while current is not None:
        if current.type in ("function_definition", "lambda"):
            return current
        if current.type == "class_definition":
            return None
        current = current.parent
    return None


class _File:
    """One Python file's Starlette tables."""

    def __init__(self, tree, content):
        self.root = tree.root_node
        self.content = content
        self.imports = _python_imports(self.root, content)
        self.active = any(_from_starlette(o) for o in self.imports.values())
        self.folder = Folder("python", self.root, content) if self.active else None
        self._names = None

    def _occurrences(self, name, scope):
        """Identifier nodes naming ``name`` in ``scope`` (module-level names:
        the whole file)."""
        if self._names is None:
            self._names = {}
            for node in _walk(self.root):
                if node.type == "identifier":
                    self._names.setdefault(text(node, self.content), []).append(node)
        return [
            n for n in self._names.get(name, []) if scope is None or _scope(n) == scope
        ]

    def links(self, node, depth=0):
        """[(prefix, holder)] for each table holding ``node``: holder None is
        the root, a name is a module-level list, app or function of this
        file whose holders are elsewhere."""
        if depth > _DEPTH:
            return []
        child, current = node, node.parent
        while current is not None:
            kind = _kind(current, self.imports, self.content)
            if kind in _HOLDS and child.type == "argument_list":
                if not any(
                    _within(child_node, node)
                    for child_node in (
                        _argument(current, self.content, keyword, position)
                        for keyword, position in _HOLDS[kind]
                    )
                    if child_node is not None
                ):
                    return []
                path = ""
                if kind == "Mount":
                    given = _argument(current, self.content, "path", 0)
                    path = self.folder.evaluate(given) if given is not None else ""
                    if PLACEHOLDER in path:
                        return []
                return [
                    (join_paths(outer, path) if path else outer, holder)
                    for outer, holder in self.links(current, depth + 1)
                ]
            if current.type == "call" and child.type == "argument_list":
                function = current.child_by_field_name("function")
                if (
                    function is not None
                    and function.type == "attribute"
                    and text(function.child_by_field_name("attribute"), self.content)
                    in _LIST_METHODS
                ):
                    target = function.child_by_field_name("object")
                    if target is not None and target.type == "identifier":
                        return self._name_links(target, depth)
                return []
            if current.type in ("assignment", "augmented_assignment"):
                left = current.child_by_field_name("left")
                if child == left or left is None or left.type != "identifier":
                    return []
                return self._name_links(left, depth)
            if current.type == "return_statement":
                function = _scope(current)
                if function is None or function.type != "function_definition":
                    return []
                return self._name_links(function.child_by_field_name("name"), depth)
            if current.type not in _TRANSPARENT:
                return []
            child, current = current, current.parent
        return []

    def _name_links(self, name_node, depth):
        """Links of the tables the name ``name_node`` binds is listed in."""
        name = text(name_node, self.content)
        scope = _scope(name_node)
        if name_node.parent is not None and name_node.parent.type == (
            "function_definition"
        ):
            scope = _scope(name_node.parent)
        found = []
        for use in self._occurrences(name, scope):
            if use == name_node:
                continue
            found.extend(self.uses(use, depth + 1))
        if found:
            return found
        return [("", name if scope is None else None)]

    def uses(self, node, depth):
        """Links of a written name or call that sits in a table; [] when it
        sits elsewhere."""
        parent = node.parent
        if parent is not None and parent.type == "call":
            if parent.child_by_field_name("function") != node:
                return []
            node, parent = parent, parent.parent
        if parent is None or parent.type not in _CARRIERS:
            return []
        return self.links(node, depth)

    def module_names(self):
        """{name: (kind, ...)} of module-level functions and classes:
        ("function", node) or ("class", node)."""
        found = {}
        for node in self.root.named_children:
            definition = node
            if node.type == "decorated_definition":
                definition = node.child_by_field_name("definition")
            if definition is None:
                continue
            if definition.type in ("function_definition", "class_definition"):
                name = text(definition.child_by_field_name("name"), self.content)
                found[name] = definition
        return found


def _within(outer, node):
    return outer.start_byte <= node.start_byte and node.end_byte <= outer.end_byte


def _span(definition):
    return (
        definition.start_point.row + 1,
        definition.start_point.column,
        definition.end_point.row + 1,
        definition.end_point.column,
    )


def _endpoint_methods(definition, content):
    """[(METHOD, method definition)] an HTTPEndpoint-style class defines."""
    body = definition.child_by_field_name("body")
    found = []
    for statement in body.named_children if body is not None else ():
        method = statement
        if statement.type == "decorated_definition":
            method = statement.child_by_field_name("definition")
        if method is None or method.type != "function_definition":
            continue
        name = text(method.child_by_field_name("name"), content).upper()
        if name in HTTP_METHODS:
            found.append((name, method))
    return found


def _describe(definition, content):
    """("function", span) or ("class", [(METHOD, span)]) of a definition."""
    if definition.type == "function_definition":
        return ("function", _span(definition))
    return (
        "class",
        [(m, _span(d)) for m, d in _endpoint_methods(definition, content)],
    )


def _nested_definition(node, name, content):
    """The function or class ``name`` defined in a function enclosing
    ``node``, innermost first; None at module level."""
    scope = _scope(node)
    while scope is not None and scope.type == "function_definition":
        body = scope.child_by_field_name("body")
        for statement in body.named_children if body is not None else ():
            definition = statement
            if statement.type == "decorated_definition":
                definition = statement.child_by_field_name("definition")
            if (
                definition is not None
                and definition.type in ("function_definition", "class_definition")
                and text(definition.child_by_field_name("name"), content) == name
            ):
                return definition
        scope = _scope(scope)
    return None


def scan(tree, content, file):
    """What other files need from one file: (imports, holders, endpoints).
    ``holders`` lists (written name, its links) for each imported name a
    table here lists; ``endpoints`` maps module-level function and class
    names to ("function", span) or ("class", [(METHOD, span)])."""
    source = _File(tree, content)
    if not source.active:
        return source.imports, [], {}
    holders = []
    for name in source.imports:
        for use in source._occurrences(name, None):
            links = source.uses(use, 0)
            if links:
                holders.append((name, links))
    for node in _walk(source.root):
        if node.type == "attribute" and node.child_by_field_name("object") is not None:
            head = node.child_by_field_name("object")
            if head.type == "identifier" and text(head, content) in source.imports:
                links = source.uses(node, 0)
                if links:
                    holders.append((text(node, content), links))
    endpoints = {}
    for name, definition in source.module_names().items():
        endpoints[name] = _describe(definition, content)
    return source.imports, holders, endpoints


def _resolve(found, files, file, written):
    """(file, name) a written name or ``module.name`` imported in ``file``
    stands for; None when it is not in the analysed files."""
    imports = found[file][0]
    head, dot, rest = written.partition(".")
    if head not in imports:
        return None
    origin = imports[head] + (dot + rest if dot else "")
    module, _, name = origin.rpartition(".")
    target = _python_module_file(file, module, files)
    return None if target is None else (target, name)


def compose(found):
    """{(file, name): sorted prefixes} of the module-level names tables in
    other files list. ``found`` maps each Python file to its ``scan``."""
    files = set(found)
    parents = {}
    for file, (_, holders, _) in found.items():
        for written, links in holders:
            key = _resolve(found, files, file, written)
            if key is not None:
                parents.setdefault(key, []).extend((file, link) for link in links)

    def full(key, active):
        if key not in parents or key in active:
            return {""}
        prefixes = set()
        for file, (prefix, holder) in parents[key]:
            outer = full((file, holder), active | {key}) if holder is not None else {""}
            prefixes.update(join_paths(o, prefix) if prefix else o for o in outer)
        return prefixes

    return {key: sorted(full(key, frozenset())) for key in parents}


def extract_starlette(tree, content, repository_id, file, definitions, found, prefixes):
    """(routes, unread) of one Python file; ``found`` maps files to their
    ``scan`` and ``prefixes`` is ``compose``'s answer."""
    source = _File(tree, content)
    if not source.active:
        return [], []
    spans = {}
    local = found.get(file, ({}, [], {}))[2]
    files = set(found)
    routes, unread, ordinals = [], [], {}
    for node in _walk(source.root):
        if _kind(node, source.imports, content) != "Route":
            continue
        if not spans:
            spans = {
                (d.file, d.line, d.column, d.end_line, d.end_column): d.id
                for d in definitions
            }
        line = node.start_point.row + 1
        path_node = _argument(node, content, "path", 0)
        path = source.folder.evaluate(path_node) if path_node is not None else None
        if path is None or PLACEHOLDER in path:
            unread.append(Unread(file, line, "route", "path_not_literal"))
            continue
        endpoint_node = _argument(node, content, "endpoint", 1)
        endpoint = None
        if endpoint_node is not None and endpoint_node.type in (
            "identifier",
            "attribute",
        ):
            written = text(endpoint_node, content)
            nested = _nested_definition(node, written, content)
            if nested is not None:
                endpoint = (file, _describe(nested, content))
            elif written in local:
                endpoint = (file, local[written])
            else:
                key = _resolve(found, files, file, written)
                if key is not None and key[1] in found.get(key[0], ({}, [], {}))[2]:
                    endpoint = (key[0], found[key[0]][2][key[1]])
        given = _argument(node, content, "methods", 2)
        handlers = []
        if given is not None:
            listed = _string_list(source.folder, given)
            if not listed or any(m.upper() not in HTTP_METHODS for m in listed):
                unread.append(Unread(file, line, "route", "method_not_literal"))
                continue
            span = endpoint[1][1] if endpoint and endpoint[1][0] == "function" else None
            handlers = [
                (
                    tuple(sorted({m.upper() for m in listed})),
                    spans.get((endpoint[0], *span)) if span else None,
                )
            ]
        elif endpoint is not None and endpoint[1][0] == "class":
            handlers = [
                ((method,), spans.get((endpoint[0], *span)))
                for method, span in endpoint[1][1]
            ]
        else:
            span = endpoint[1][1] if endpoint else None
            handlers = [(("GET",), spans.get((endpoint[0], *span)) if span else None)]
        full = set()
        for prefix, holder in source.links(node):
            outer = prefixes.get((file, holder), [""]) if holder is not None else [""]
            full.update(join_paths(o, prefix, path) for o in outer)
        if not full:
            full = {join_paths(path)}
        for whole in sorted(full):
            whole = _VARIABLE.sub(r"{\1}", whole)
            for methods, handler in handlers:
                route_key = f"{','.join(methods)} {whole}"
                ordinal = ordinals.get(route_key, 0)
                ordinals[route_key] = ordinal + 1
                routes.append(
                    HttpRoute(
                        id=identifier(
                            repository_id, file, route_key, "HttpRoute", ordinal
                        ),
                        file=file,
                        line=line,
                        column=node.start_point.column,
                        handler_id=handler,
                        methods=methods,
                        path=whole,
                        framework="starlette",
                    )
                )
    return routes, unread


def prepare(root, sources):
    """The Starlette route reader for a project, or None when no source
    imports Starlette: the Mounts and apps holding routes are read across
    files first, then each file that declares routes under their paths."""
    found = {
        coverage.file: scan(tree, content, coverage.file)
        for coverage, content, tree in sources
        if b"starlette" in content
    }
    if not found:
        return None
    prefixes = compose(found)

    def read(tree, content, repository_id, file, definitions):
        if file not in found:
            return [], []
        return extract_starlette(
            tree, content, repository_id, file, definitions, found, prefixes
        )

    return read
