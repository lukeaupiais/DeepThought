"""Flask-AppBuilder routes, from the library's documented view and API
classes, identified through the scip-python index.

A view or API is a repository class with a base the index resolves to one
of Flask-AppBuilder's classes, directly or through repository bases. Each
method decorated with the library's ``expose(url, methods)`` (its own or a
repository base's, nearer classes winning as in the MRO) is a route under
the class's ``route_base``: the attribute when the class or a repository
base sets it, else, for an API (a class of ``flask_appbuilder.api``)
``/api/<version>/<resource_name>`` (``version`` defaulting to ``v1``,
``resource_name`` to the class name, lowercased), and for a view
``/<class name>``, lowercased, as ``create_blueprint`` makes them. The
library's ``ModelRestApi`` adds its own CRUD routes (``info``, ``get``,
``get_list``, ``post``, ``put``, ``delete``), unless the class overrides
the method. ``include_route_methods`` and ``exclude_route_methods`` (sets
of method names) filter them all when they are literal.

The classes read are the ones the application can register: classes no
repository class extends, and classes passed as the argument of a method
call (``appbuilder.add_api(ItemApi)``); a base class only extended is
the library's pattern for sharing routes and has no blueprint of its own.
A ``<converter:name>`` is a path variable.
"""

import re

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.adapters.frameworks.flask.service_contracts import (
    _Reader,
    _arguments,
    _name_node,
    _walk,
)
from deepthought.analysis.tools.service_contracts.values.folding import text
from deepthought.analysis.tools.service_contracts.routes.http import join_paths
from deepthought.analysis.tools.service_contracts.model import HttpRoute, Unread

_LIBRARY = (
    r"^scip-python python [Ff]lask-[Aa]pp[Bb]uilder \S+ `flask_appbuilder[\w.]*`/"
)
_EXPOSE = re.compile(_LIBRARY + r"(?:expose|expose_api)\(\)\.$")
_LIBRARY_CLASS = re.compile(
    r"^scip-python python [Ff]lask-[Aa]pp[Bb]uilder \S+ `(flask_appbuilder[\w.]*)`/(\w+)#$"
)
# ModelRestApi's own routes: method name -> (url, HTTP method).
_MODEL_REST_API = {
    "info": ("/_info", "GET"),
    "get": ("/<int:pk>", "GET"),
    "get_list": ("/", "GET"),
    "post": ("/", "POST"),
    "put": ("/<pk>", "PUT"),
    "delete": ("/<pk>", "DELETE"),
}
# The library modules whose classes leave route_base and resource_name to
# the defaults create_blueprint gives, except the views that set route_base
# themselves. A class of another library module (the security APIs, the
# chart views) may set them: a class built on one is read only when it sets
# route_base itself.
_DEFAULT_MODULES = frozenset(
    ("flask_appbuilder.api", "flask_appbuilder.baseviews", "flask_appbuilder.views")
)
_LIBRARY_ROUTE_BASES = {"IndexView": "", "UtilView": ""}
_DEPTH = 8
_ATTRIBUTES = (
    "route_base",
    "resource_name",
    "version",
    "include_route_methods",
    "exclude_route_methods",
)


class _Classes:
    def __init__(self, reader):
        self.reader = reader
        self.found = {}

    def node(self, declaration):
        return self.reader.class_node(declaration)

    def read(self, declaration, depth=0):
        """(library kind or None, {method: (url, methods, declaration)},
        {attribute: (file, value node)}, library built-in route names) of a
        class and its repository bases; kind is "api", "view", or None when
        no base reaches the library."""
        key = declaration.id
        if key in self.found:
            return self.found[key]
        self.found[key] = (None, {}, {}, set())
        node = self.node(declaration)
        if node is None or depth > _DEPTH:
            return self.found[key]
        reader, file = self.reader, declaration.file
        content = reader.sources[file][0]
        kind, exposed, attributes, builtins = None, {}, {}, set()
        superclasses = node.child_by_field_name("superclasses")
        for base in superclasses.named_children if superclasses else ():
            if base.type in ("keyword_argument", "comment"):
                continue
            name = _name_node(base)
            if name is None:
                continue
            library = None
            for symbol in reader.symbols(file, name):
                match = _LIBRARY_CLASS.match(symbol)
                if match:
                    library = match
            if library is not None:
                module, cls = library.group(1), library.group(2)
                found = "api" if module == "flask_appbuilder.api" else "view"
                if module not in _DEFAULT_MODULES:
                    found = "unknown"
                kind = kind or found
                if cls in _LIBRARY_ROUTE_BASES and module in _DEFAULT_MODULES:
                    attributes.setdefault("route_base", (None, cls))
                if library.group(2) == "ModelRestApi":
                    builtins.update(_MODEL_REST_API)
                continue
            parent = reader.declaration(file, base)
            if parent is None or parent.kind != "Class":
                continue
            inherited = self.read(parent, depth + 1)
            kind = kind or inherited[0]
            for method, value in inherited[1].items():
                exposed.setdefault(method, value)
            for attribute, value in inherited[2].items():
                attributes.setdefault(attribute, value)
            builtins.update(inherited[3])
        body = node.child_by_field_name("body")
        own_exposed, own_attributes = {}, {}
        for statement in body.named_children if body else ():
            if statement.type == "expression_statement" and statement.named_children:
                assignment = statement.named_children[0]
                left = assignment.child_by_field_name("left")
                if assignment.type == "assignment" and left is not None:
                    written = text(left, content)
                    if written in _ATTRIBUTES:
                        own_attributes[written] = (
                            file,
                            assignment.child_by_field_name("right"),
                        )
                continue
            decorators = []
            definition = statement
            if statement.type == "decorated_definition":
                decorators = [
                    c for c in statement.named_children if c.type == "decorator"
                ]
                definition = statement.child_by_field_name("definition")
            if definition is None or definition.type != "function_definition":
                continue
            written = definition.child_by_field_name("name")
            method = text(written, content)
            matches = [
                d
                for d in reader.by_line.get((file, written.start_point.row + 1), ())
                if d.symbol.endswith("." + method)
            ]
            handler = matches[0] if len(matches) == 1 else None
            urls = []
            for decorator in decorators:
                call = decorator.named_children[0] if decorator.named_children else None
                if call is None or call.type != "call":
                    continue
                name = _name_node(call.child_by_field_name("function"))
                if name is None or not any(
                    _EXPOSE.match(s) for s in reader.symbols(file, name)
                ):
                    continue
                urls.append((file, call))
            if urls:
                own_exposed[method] = (urls, handler)
            elif method in builtins:
                # Overridden without expose: the library's route serves it.
                own_exposed[method] = (None, handler)
        exposed.update(own_exposed)
        attributes.update(own_attributes)
        self.found[key] = (kind, exposed, attributes, builtins)
        return self.found[key]


def _assigned(reader, file, node):
    """(file, value) the name ``node`` (or an attribute's last name) is
    assigned at its definition, per the index (``RouteMethod.GET``, a
    constant of another module or of a class); None when not one."""
    name = _name_node(node)
    site = None if name is None else reader.site(file, name)
    if site is None or site[0] not in reader.sources:
        return None
    tree = reader.sources[site[0]][1]
    point = (site[1] - 1, site[2])
    found = tree.root_node.named_descendant_for_point_range(point, point)
    assignment = found.parent if found is not None else None
    if (
        assignment is None
        or assignment.type != "assignment"
        or assignment.child_by_field_name("left") != found
    ):
        return None
    return site[0], assignment.child_by_field_name("right")


def _name(reader, file, node, depth=0):
    """A literal string, or a name assigned one, else None."""
    if node is None or depth > _DEPTH:
        return None
    value = reader.literal(file, node)
    if value is not None or node.type not in ("identifier", "attribute"):
        return value
    found = _assigned(reader, file, node)
    return None if found is None else _name(reader, *found, depth + 1)


def _names(reader, file, node, depth=0):
    """The method names a literal set, list or tuple holds, a name assigned
    one, or a union of them (``a | {...}``); None when not all are
    known."""
    if node is None or depth > _DEPTH:
        return None
    if node.type in ("identifier", "attribute"):
        found = _assigned(reader, file, node)
        return None if found is None else _names(reader, *found, depth + 1)
    if node.type == "binary_operator":
        left = _names(reader, file, node.child_by_field_name("left"), depth + 1)
        right = _names(reader, file, node.child_by_field_name("right"), depth + 1)
        if left is None or right is None:
            return None
        return left | right
    if node.type == "call" and text(
        node.child_by_field_name("function"), reader.sources[file][0]
    ) in ("set", "frozenset"):
        positional, _ = _arguments(node)
        return _names(reader, file, positional[0], depth + 1) if positional else set()
    if node.type not in ("set", "list", "tuple"):
        return None
    values = [
        _name(reader, file, c, depth + 1)
        for c in node.named_children
        if c.type != "comment"
    ]
    if any(v is None for v in values):
        return None
    return set(values)


def _url_methods(reader, file, call):
    """(url, methods) an ``expose`` call gives; None when not literal."""
    positional, keywords = _arguments(call)
    url_node = positional[0] if positional else keywords.get("url")
    url = "/" if url_node is None else reader.literal(file, url_node)
    listed = positional[1] if len(positional) > 1 else keywords.get("methods")
    methods = {"GET"} if listed is None else _names(reader, file, listed)
    if url is None or methods is None:
        return None
    return url, tuple(sorted(m.upper() for m in methods))


def appbuilder_routes(
    python_sources,
    references,
    definitions,
    repository_id,
    router_of=None,
    packages=None,
):
    """(routes, unread) of the Flask-AppBuilder views and APIs among
    ``python_sources`` ((coverage, content, tree) of each file)."""
    reader = _Reader(python_sources, references, definitions, None)
    classes = _Classes(reader)
    candidates, extended, passed = [], set(), set()
    for coverage, content, tree in python_sources:
        file = coverage.file
        if not references.covers(file):
            continue
        for node in _walk(tree.root_node):
            if node.type == "call":
                function = node.child_by_field_name("function")
                if function is None or function.type != "attribute":
                    continue
                positional, _ = _arguments(node)
                if positional and positional[0] is not None:
                    found = reader.declaration(file, positional[0])
                    if found is not None:
                        passed.add(found.id)
                continue
            if node.type != "class_definition":
                continue
            written = node.child_by_field_name("name")
            matches = [
                d
                for d in reader.by_line.get((file, written.start_point.row + 1), ())
                if d.kind == "Class"
                and d.symbol.rpartition(".")[2] == text(written, content)
            ]
            if len(matches) != 1:
                continue
            candidates.append(matches[0])
            superclasses = node.child_by_field_name("superclasses")
            for base in superclasses.named_children if superclasses else ():
                parent = reader.declaration(file, base)
                if parent is not None:
                    extended.add(parent.id)
    routes, ordinals = [], {}
    for declaration in candidates:
        if declaration.id in extended and declaration.id not in passed:
            continue
        kind, exposed, attributes, builtins = classes.read(declaration)
        if kind is None:
            continue
        file = declaration.file
        line = declaration.line
        name = declaration.symbol.rpartition(".")[2]

        def attribute(key, default=None):
            if key not in attributes:
                return default
            where, value = attributes[key]
            if where is None:
                # A library class's own route_base.
                return _LIBRARY_ROUTE_BASES[value]
            if value is None or value.type == "none":
                return default
            return reader.literal(where, value)

        if "route_base" in attributes and attribute("route_base") is not None:
            base = attribute("route_base")
        elif "route_base" in attributes and attributes["route_base"][1].type != "none":
            reader.unread.append(Unread(file, line, "route", "path_not_literal"))
            continue
        elif kind == "unknown":
            # Built on another library class (a model, a form, a security
            # view): one that exposes methods of its own may get its
            # route_base from that class.
            if any(urls for urls, _ in exposed.values()):
                reader.unread.append(Unread(file, line, "route", "base_not_known"))
            continue
        elif kind == "api":
            version = attribute("version", "v1")
            resource = attribute("resource_name", name.lower())
            if version is None or resource is None:
                reader.unread.append(Unread(file, line, "route", "path_not_literal"))
                continue
            base = f"/api/{version}/{resource.lower()}"
        else:
            base = "/" + name.lower()
        include = exclude = None
        if "include_route_methods" in attributes:
            where, value = attributes["include_route_methods"]
            include = None if value.type == "none" else _names(reader, where, value)
        if "exclude_route_methods" in attributes:
            where, value = attributes["exclude_route_methods"]
            exclude = _names(reader, where, value)
        entries = []
        for method in sorted(builtins):
            if method not in exposed or exposed[method][0] is None:
                handler = exposed.get(method, (None, None))[1] or declaration
                url, verb = _MODEL_REST_API[method]
                entries.append((method, url, (verb,), handler, file, None))
        for method, (urls, handler) in sorted(exposed.items()):
            for where, call in urls or ():
                found = _url_methods(reader, where, call)
                if found is None:
                    reader.unread.append(
                        Unread(
                            where, call.start_point.row + 1, "route", "path_not_literal"
                        )
                    )
                    continue
                entries.append(
                    (method, found[0], found[1], handler or declaration, where, call)
                )
        for method, url, verbs, handler, where, call in entries:
            if include is not None and method not in include:
                continue
            if exclude is not None and method in exclude:
                continue
            # Flask joins a blueprint's prefix and a rule with one slash.
            path = base.rstrip("/") + "/" + url.lstrip("/") if url else base
            path = re.sub(r"<path:[^>]*>", "{*rest}", path)
            path = join_paths("/" + re.sub(r"<[^>]*>", "{var}", path).lstrip("/"))
            key = f"{','.join(verbs)} {path}"
            ordinal = ordinals.get((file, key), 0)
            ordinals[(file, key)] = ordinal + 1
            routes.append(
                HttpRoute(
                    id=identifier(repository_id, file, key, "HttpRoute", ordinal),
                    file=file,
                    line=line if call is None else call.start_point.row + 1,
                    column=0 if call is None else call.start_point.column,
                    handler_id=handler.id,
                    methods=verbs,
                    path=path,
                    framework="flask-appbuilder",
                )
            )
    return routes, reader.unread
