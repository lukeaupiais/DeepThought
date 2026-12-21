"""Tornado routes, identified through the scip-python index.

A Tornado application is given a list of rules: a tuple ``(pattern,
handler_class[, kwargs[, name]])``, or ``tornado.web.url(pattern,
handler_class, ...)`` (``URLSpec``). The list is often built in one module
and passed to ``Application`` in another, so a rule is read where it is
written: a tuple or ``url`` call whose handler is a repository class the
index resolves, and whose class reaches Tornado's ``RequestHandler`` (or
``WebSocketHandler``) through its bases, as the index names them. A
tuple whose second element is not such a class is no rule.

The pattern is a regular expression Tornado anchors at both ends; it is
read as Django's ``re_path`` patterns are
(``service_contracts.http.regex_path``): each group is a parameter, an
optional part is left out. Each HTTP method goes to the handler's method
of that name (``get``, ``post``, ...), its own or a repository base's,
nearer classes first; a class extending Tornado's ``StaticFileHandler``,
``RedirectHandler`` or ``WebSocketHandler`` also answers the methods
those answer (GET, and HEAD for static files). Tornado has no mounting,
so the pattern is the path.
"""

import re

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.values.folding import Folder, text
from deepthought.analysis.tools.service_contracts.routes.http import (
    PLACEHOLDER,
    join_paths,
    regex_path,
)
from deepthought.analysis.tools.service_contracts.model import HttpRoute, Unread

# A class of Tornado's that handles requests: group 1 is the class.
_TORNADO = re.compile(
    r"^scip-python python tornado \S+ `tornado\.(?:web|websocket)`/(\w+)#$"
)
_HANDLERS = frozenset({"RequestHandler", "WebSocketHandler"})
# Tornado's own request handlers a repository class may extend, and the
# methods they answer (a subclass's own methods still win).
_LIBRARY_VERBS = {
    "StaticFileHandler": ("GET", "HEAD"),
    "RedirectHandler": ("GET",),
    "WebSocketHandler": ("GET",),
}
_URL = re.compile(
    r"^scip-python python tornado \S+ `tornado\.(?:web|routing)`/"
    r"(?:url|URLSpec)(?:#|\(\)\.|\.)$"
)
_HTTP = ("get", "post", "put", "patch", "delete", "head", "options")
_DEPTH = 8


def _walk(node):
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _name_node(node):
    if node.type == "attribute":
        return node.child_by_field_name("attribute")
    return node if node.type == "identifier" else None


def _symbols(references, file, node):
    return (
        references.symbols(file, node.start_point.row + 1, node.start_point.column)
        or ()
    )


def _positional(node):
    """The positional elements of a tuple, or of a call's arguments."""
    if node.type == "call":
        arguments = node.child_by_field_name("arguments")
        node = arguments if arguments is not None else node
    return [
        c
        for c in node.named_children
        if c.type not in ("keyword_argument", "comment", "list_splat")
    ]


class _Classes:
    """Repository classes as the index defines them, with their bases."""

    def __init__(self, python_sources, references, definitions):
        self.references = references
        self.sources = {c.file: (content, tree) for c, content, tree in python_sources}
        self.by_line = {}
        for d in definitions:
            self.by_line.setdefault((d.file, d.line), []).append(d)
        self._nodes = {}
        self._classes = {}
        self._handlers = {}

    def at(self, file, node):
        """(file, class node, declaration) of the repository class a name
        refers to, else None."""
        for defined, line, column in (
            self.references.definition_sites(
                file, node.start_point.row + 1, node.start_point.column
            )
            or ()
        ):
            found = self._class(defined, line, column)
            if found is not None:
                return found
        return None

    def _class(self, file, line, column):
        key = (file, line, column)
        if key in self._nodes:
            return self._nodes[key]
        found = None
        node = self._classes_of(file).get((line, column))
        if node is not None:
            content = self.sources[file][0]
            written = text(node.child_by_field_name("name"), content)
            declared = [
                d
                for d in self.by_line.get((file, line), ())
                if d.kind == "Class" and d.symbol.rpartition(".")[2] == written
            ]
            if len(declared) == 1:
                found = (file, node, declared[0])
        self._nodes[key] = found
        return found

    def _classes_of(self, file):
        """{(line, column) of its name: class node} of one file, read once."""
        if file not in self._classes:
            classes = self._classes[file] = {}
            if file in self.sources:
                for node in _walk(self.sources[file][1].root_node):
                    if node.type != "class_definition":
                        continue
                    name = node.child_by_field_name("name")
                    if name is not None:
                        at = (name.start_point.row + 1, name.start_point.column)
                        classes.setdefault(at, node)
        return self._classes[file]

    def handlers(self, cls, depth=0):
        """{HTTP method: declaration, or None for the class} of a request
        handler class, or None when no base reaches Tornado's handlers.
        Methods of nearer classes win, as in the MRO; Tornado's static file,
        redirect and WebSocket handlers answer their methods themselves."""
        file, node, declaration = cls
        key = declaration.id
        if key in self._handlers:
            return self._handlers[key]
        self._handlers[key] = None  # a cycle reaches nothing
        if depth > _DEPTH:
            return None
        content = self.sources[file][0]
        verbs, reaches = {}, False
        body = node.child_by_field_name("body")
        for statement in body.named_children if body else ():
            definition = statement
            if statement.type == "decorated_definition":
                definition = statement.child_by_field_name("definition")
            if definition is None or definition.type != "function_definition":
                continue
            written = definition.child_by_field_name("name")
            method = text(written, content)
            if method not in _HTTP:
                continue
            found = [
                d
                for d in self.by_line.get((file, written.start_point.row + 1), ())
                if d.symbol.rpartition(".")[2] == method
            ]
            if len(found) == 1:
                verbs[method.upper()] = found[0]
        superclasses = node.child_by_field_name("superclasses")
        for base in superclasses.named_children if superclasses else ():
            if base.type in ("keyword_argument", "comment"):
                continue
            name = _name_node(base)
            if name is None:
                continue
            library = [
                m.group(1)
                for s in _symbols(self.references, file, name)
                if (m := _TORNADO.match(s))
            ]
            if any(c in _HANDLERS or c in _LIBRARY_VERBS for c in library):
                reaches = True
                for c in library:
                    for http in _LIBRARY_VERBS.get(c, ()):
                        verbs.setdefault(http, None)
                continue
            parent = self.at(file, name)
            inherited = None if parent is None else self.handlers(parent, depth + 1)
            if inherited is None:
                continue
            reaches = True
            for http, handler in inherited.items():
                if verbs.get(http) is None:
                    verbs[http] = handler
        found = verbs if reaches else None
        self._handlers[key] = found
        return found


def tornado_routes(
    python_sources,
    references,
    definitions,
    repository_id,
    router_of=None,
    packages=None,
):
    """(routes, unread) of the Tornado rules among ``python_sources``
    ((coverage, content, tree) of each file), through the ``references`` of
    the SCIP indexes."""
    if not any(b"tornado" in content for _, content, _ in python_sources):
        return [], []
    classes = _Classes(python_sources, references, definitions)
    routes, unread, ordinals = [], [], {}
    for coverage, content, tree in python_sources:
        file = coverage.file
        if not references.covers(file):
            continue
        folder = None
        for node in _walk(tree.root_node):
            if node.type == "tuple":
                rule = True
            elif node.type == "call":
                function = node.child_by_field_name("function")
                name = None if function is None else _name_node(function)
                rule = name is not None and any(
                    _URL.match(s) for s in _symbols(references, file, name)
                )
            else:
                continue
            if not rule:
                continue
            elements = _positional(node)
            if len(elements) < 2 or elements[0].type not in (
                "string",
                "concatenated_string",
                "identifier",
                "attribute",
                "binary_operator",
            ):
                continue
            target = _name_node(elements[1])
            cls = None if target is None else classes.at(file, target)
            found = None if cls is None else classes.handlers(cls)
            if found is None:
                continue
            verbs = found
            line = node.start_point.row + 1
            if folder is None:
                folder = Folder("python", tree.root_node, content)
            pattern = folder.evaluate(elements[0])
            path = None
            if isinstance(pattern, str) and PLACEHOLDER not in pattern:
                path = regex_path(pattern)
            if path is None:
                unread.append(Unread(file, line, "route", "path_not_literal"))
                continue
            full = join_paths("/" + path.lstrip("/"))
            handlers = dict(verbs)
            if not handlers:
                # A handler with no method of its own answers 405 to all.
                continue
            for http, handler in sorted(handlers.items()):
                handler_id = (handler or cls[2]).id
                key = f"{http} {full}"
                ordinal = ordinals.get((file, key), 0)
                ordinals[(file, key)] = ordinal + 1
                routes.append(
                    HttpRoute(
                        id=identifier(repository_id, file, key, "HttpRoute", ordinal),
                        file=file,
                        line=line,
                        column=node.start_point.column,
                        handler_id=handler_id,
                        methods=(http,),
                        path=full,
                        framework="tornado",
                    )
                )
    return routes, unread
