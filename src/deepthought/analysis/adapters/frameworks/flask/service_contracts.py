"""Flask routes registered in code rather than by a decorator on a
function, identified through the scip-python index.

``add_url_rule(rule, endpoint, view_func, methods=...)`` of a Flask app or
Blueprint (the receiver the index resolves to one, with its composed
prefixes) declares a route to ``view_func``: a function of the repository,
or ``View.as_view(name)`` naming a class. Flask-RESTful, Flask-RESTX and
Flask-RESTPlus declare resources: ``api.add_resource(Resource, *urls)`` and
``@api.route(*urls)`` on a class, where ``api`` is an ``Api`` or a
``Namespace``, each call the index resolves to the library's method.

A class view handles the HTTP methods named by its methods ``get``,
``post``, ... (its own or a repository base's, as ``MethodView`` and
``Resource`` dispatch), one route per handler method. A class with none of
those (a plain ``View`` with ``dispatch_request``) handles the ``methods``
given to ``add_url_rule``, else its ``methods`` attribute, else ``GET``.
Bases the index does not resolve to the repository are the library's
(``MethodView``, ``Resource``) and add no handler.

Prefixes, joined in order: the app or Blueprint the ``Api`` is made with
(``Api(bp)`` or ``api.init_app(bp)``; Blueprint prefixes as composed for
decorator routes), the ``Api``'s ``prefix``, and for a Namespace its path
(``Namespace(name, path=...)``, by default ``/name``, or the ``path``
given to ``api.add_namespace(ns, path=...)``). A part the code does not
fix leaves the route's base unknown.
"""

import re

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.values.folding import (
    Folder,
    name_at,
    text,
)
from deepthought.analysis.tools.service_contracts.routes.http import (
    PLACEHOLDER,
    join_paths,
)
from deepthought.analysis.tools.service_contracts.model import HttpRoute, Unread

_FLASK_METHOD = re.compile(
    r"^scip-python python [Ff]lask \S+ `flask[\w.]*`/\w+#add_url_rule\(\)\.$"
)
_REST_METHOD = re.compile(
    r"^scip-python python (?:[Ff]lask-RESTful|flask-restful|flask-restx|"
    r"flask-restplus) \S+ `(flask_restful|flask_restx|flask_restplus)[\w.]*`/"
    r"(Api|Namespace)#(add_resource|route|add_namespace|init_app)\(\)\.$"
)
_REST_CLASS = re.compile(
    r"^scip-python python (?:[Ff]lask-RESTful|flask-restful|flask-restx|"
    r"flask-restplus) \S+ `(flask_restful|flask_restx|flask_restplus)[\w.]*`/"
    r"(Api|Namespace)#(?:__init__\(\)\.)?$"
)
_FRAMEWORKS = {
    "flask_restful": "flask-restful",
    "flask_restx": "flask-restx",
    "flask_restplus": "flask-restx",
}
_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
_DEPTH = 8


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    positional, keywords = [], {}
    for child in arguments.named_children if arguments else ():
        if child.type == "keyword_argument":
            name = child.child_by_field_name("name")
            if name is not None:
                keywords[name.text.decode()] = child.child_by_field_name("value")
        elif child.type in ("list_splat", "dictionary_splat"):
            positional.append(None)
        elif child.type != "comment":
            positional.append(child)
    return positional, keywords


def _name_node(node):
    if node is not None and node.type == "attribute":
        node = node.child_by_field_name("attribute")
    return node if node is not None and node.type == "identifier" else None


class _Reader:
    def __init__(self, python_sources, references, definitions, router_of):
        self.references = references
        self.router_of = router_of
        self.sources = {c.file: (content, tree) for c, content, tree in python_sources}
        self.folders = {}
        self.by_site = {}
        self.by_line = {}
        for d in definitions:
            self.by_site.setdefault(
                (d.file, d.line, d.symbol.rpartition(".")[2]), []
            ).append(d)
            self.by_line.setdefault((d.file, d.line), []).append(d)
        self.unread = []
        # (file, line, column) of an Api or Namespace binding -> calls on it.
        self.namespaces_added = {}
        self.apps_given = {}

    def folder(self, file):
        if file not in self.folders:
            content, tree = self.sources[file]
            self.folders[file] = Folder("python", tree.root_node, content)
        return self.folders[file]

    def symbols(self, file, node):
        return self.references.symbols(
            file, node.start_point.row + 1, node.start_point.column
        )

    def site(self, file, node):
        for found in (
            self.references.definition_sites(
                file, node.start_point.row + 1, node.start_point.column
            )
            or ()
        ):
            return (found[0], found[1], found[2])
        return None

    def literal(self, file, node):
        if node is None:
            return None
        value = self.folder(file).evaluate(node)
        return None if PLACEHOLDER in value else value

    def declaration(self, file, node):
        """The repository declaration the name ``node`` is defined as."""
        name = _name_node(node)
        site = None if name is None else self.site(file, name)
        if site is None:
            return None
        # The name the definition is declared under, which an import may
        # bind to another (``from views import index as home``).
        declared = site[0] in self.sources and name_at(
            self.sources[site[0]][0], site[1], site[2]
        )
        found = self.by_site.get(
            (site[0], site[1], declared or text(name, self.sources[file][0])), ()
        )
        return found[0] if len(found) == 1 else None

    def class_node(self, declaration):
        if declaration.file not in self.sources:
            return None
        content, tree = self.sources[declaration.file]
        name = declaration.symbol.rpartition(".")[2]
        for node in _walk(tree.root_node):
            if node.type == "class_definition":
                written = node.child_by_field_name("name")
                if (
                    written is not None
                    and written.start_point.row + 1 == declaration.line
                    and text(written, content) == name
                ):
                    return node
        return None

    def handlers(self, declaration, depth=0):
        """{HTTP method: declaration} of the methods named after an HTTP
        method of a class and its repository bases (nearer classes win)."""
        node = self.class_node(declaration)
        if node is None or depth > _DEPTH:
            return {}
        file = declaration.file
        content = self.sources[file][0]
        found = {}
        body = node.child_by_field_name("body")
        for statement in body.named_children if body else ():
            definition = statement
            if statement.type == "decorated_definition":
                definition = statement.child_by_field_name("definition")
            if definition is None or definition.type != "function_definition":
                continue
            written = definition.child_by_field_name("name")
            method = text(written, content)
            if method not in _HTTP_METHODS:
                continue
            matches = [
                d
                for d in self.by_line.get((file, written.start_point.row + 1), ())
                if d.symbol.endswith("." + method)
            ]
            if len(matches) == 1:
                found[method.upper()] = matches[0]
        superclasses = node.child_by_field_name("superclasses")
        for base in superclasses.named_children if superclasses else ():
            parent = self.declaration(file, base)
            if parent is None or parent.kind != "Class":
                continue
            for http, handler in self.handlers(parent, depth + 1).items():
                found.setdefault(http, handler)
        return found

    def class_methods_attribute(self, declaration):
        """The ``methods = [...]`` a class body sets, else None."""
        node = self.class_node(declaration)
        if node is None:
            return None
        body = node.child_by_field_name("body")
        for statement in body.named_children if body else ():
            if statement.type != "expression_statement" or not statement.named_children:
                continue
            assignment = statement.named_children[0]
            left = assignment.child_by_field_name("left")
            if (
                assignment.type == "assignment"
                and left is not None
                and text(left, self.sources[declaration.file][0]) == "methods"
            ):
                return _methods(
                    self, declaration.file, assignment.child_by_field_name("right")
                )
        return None


def _methods(reader, file, node):
    if node is None or node.type not in ("list", "tuple", "set"):
        return None
    values = [reader.literal(file, c) for c in node.named_children]
    if not values or any(v is None for v in values):
        return None
    return tuple(sorted({v.upper() for v in values}))


def flask_view_routes(
    python_sources,
    references,
    definitions,
    repository_id,
    router_of=None,
    packages=None,
):
    """(routes, unread) of the Flask view registrations among
    ``python_sources`` ((coverage, content, tree) of each file), through the
    ``references`` of the scip-python indexes. ``router_of(file, name)`` is
    the (framework, prefixes) of a Flask app or Blueprint a receiver names."""
    reader = _Reader(python_sources, references, definitions, router_of)
    registrations, bindings, aliases = [], {}, {}
    for coverage, content, tree in python_sources:
        file = coverage.file
        if not references.covers(file) or not (
            b"add_url_rule" in content
            or b"flask_rest" in content
            or b"add_resource" in content
            or b".route(" in content
        ):
            continue
        for node in _walk(tree.root_node):
            if node.type == "assignment":
                right = node.child_by_field_name("right")
                left = node.child_by_field_name("left")
                if (
                    left is not None
                    and left.type == "identifier"
                    and right is not None
                    and right.type == "call"
                ):
                    name = _name_node(right.child_by_field_name("function"))
                    key = (file, left.start_point.row + 1, left.start_point.column)
                    for symbol in [] if name is None else reader.symbols(file, name):
                        match = _REST_CLASS.match(symbol)
                        if match:
                            bindings[key] = (match.group(1), match.group(2), right)
                elif (
                    left is not None
                    and left.type == "identifier"
                    and right is not None
                    and _name_node(right) is not None
                ):
                    # ``api = UserDto.api``: the value another name holds.
                    key = (file, left.start_point.row + 1, left.start_point.column)
                    aliases[key] = (file, _name_node(right))
                continue
            if node.type != "call":
                continue
            function = node.child_by_field_name("function")
            if function is None or function.type != "attribute":
                continue
            method = function.child_by_field_name("attribute")
            receiver = function.child_by_field_name("object")
            for symbol in reader.symbols(file, method):
                if _FLASK_METHOD.match(symbol):
                    registrations.append(("url_rule", file, node, receiver, None))
                    break
                match = _REST_METHOD.match(symbol)
                if match:
                    registrations.append(
                        (match.group(3), file, node, receiver, match.group(1))
                    )
                    break

    def canonical(site):
        """The Api or Namespace binding a name's site holds, through names
        bound to other names (``api = UserDto.api``)."""
        for _ in range(_DEPTH):
            if site is None or site not in aliases:
                break
            site = reader.site(*aliases[site])
        return site

    # Namespaces added to an Api, and the app or Blueprint an Api is given.
    for kind, file, call, receiver, _ in registrations:
        if kind not in ("add_namespace", "init_app"):
            continue
        positional, keywords = _arguments(call)
        first = positional[0] if positional else keywords.get("ns", keywords.get("app"))
        api = (
            None
            if receiver.type != "identifier"
            else canonical(reader.site(file, receiver))
        )
        if api is None or first is None:
            continue
        if kind == "add_namespace":
            site = (
                None
                if first.type != "identifier"
                else canonical(reader.site(file, first))
            )
            if site is not None:
                path = keywords.get("path")
                reader.namespaces_added.setdefault(site, []).append(
                    (
                        api,
                        None if path is None else reader.literal(file, path),
                        path is not None,
                    )
                )
        else:
            reader.apps_given.setdefault(api, []).append((file, first))

    def app_prefixes(file, node):
        if node is None:
            return None
        if node.type == "identifier":
            found = router_of(file, node)
            if found is not None and found[0] == "flask":
                return list(found[1])
        return None

    def api_prefixes(site, active=frozenset()):
        """Prefixes of the Api or Namespace bound at ``site``; None when a
        part is not known."""
        site = canonical(site)
        if site is None or site in active or site not in bindings:
            return None
        _, kind, call = bindings[site]
        file = site[0]
        positional, keywords = _arguments(call)
        if kind == "Api":
            given = positional[0] if positional else keywords.get("app")
            apps = []
            if given is not None:
                apps.append((file, given))
            apps.extend(reader.apps_given.get(site, ()))
            outer = set()
            for app_file, app in apps:
                found = app_prefixes(app_file, app)
                if found is None:
                    return None
                outer.update(found)
            if not outer:
                return None
            own = keywords.get("prefix")
            prefix = "" if own is None else reader.literal(file, own)
            if prefix is None:
                return None
            return sorted(o.rstrip("/") + prefix for o in outer)
        # A Namespace: its own path, or the path it is added with.
        name = positional[0] if positional else keywords.get("name")
        path = keywords.get("path")
        own = reader.literal(file, path) if path is not None else None
        if path is None:
            written = reader.literal(file, name) if name is not None else None
            own = None if written is None else ("/" + written if written else "")
        found = set()
        for api, added, given in reader.namespaces_added.get(site, ()):
            outer = api_prefixes(api, active | {site})
            path_of = added if given else own
            if outer is None or path_of is None:
                return None
            found.update(o.rstrip("/") + path_of.rstrip("/") for o in outer)
        return sorted(found) if found else None

    routes, ordinals = [], {}

    def add(file, call, handler, methods, prefixes, path, framework):
        if prefixes is None:
            prefixes, base_unknown = [""], True
        else:
            base_unknown = False
        for prefix in prefixes:
            full = re.sub(r"<path:[^>]*>", "{*rest}", prefix.rstrip("/") + path)
            full = join_paths("/" + re.sub(r"<[^>]*>", "{var}", full).lstrip("/"))
            key = f"{','.join(methods)} {full}"
            ordinal = ordinals.get((file, key), 0)
            ordinals[(file, key)] = ordinal + 1
            routes.append(
                HttpRoute(
                    id=identifier(repository_id, file, key, "HttpRoute", ordinal),
                    file=file,
                    line=call.start_point.row + 1,
                    column=call.start_point.column,
                    handler_id=handler.id,
                    methods=methods,
                    path=full,
                    framework=framework,
                    base_unknown=base_unknown,
                    base_written=base_unknown,
                )
            )

    def add_class(file, call, view, paths, prefixes, framework, given=None):
        handlers = reader.handlers(view)
        if not handlers:
            methods = given or reader.class_methods_attribute(view) or ("GET",)
            for path in paths:
                add(file, call, view, methods, prefixes, path, framework)
            return
        by_handler = {}
        for http, handler in sorted(handlers.items()):
            by_handler.setdefault(handler.id, (handler, []))[1].append(http)
        for handler, verbs in by_handler.values():
            for path in paths:
                add(file, call, handler, tuple(verbs), prefixes, path, framework)

    for kind, file, call, receiver, library in registrations:
        line = call.start_point.row + 1
        positional, keywords = _arguments(call)
        if kind == "url_rule":
            found = router_of(file, receiver) if receiver.type == "identifier" else None
            if found is None or found[0] != "flask":
                continue
            rule = positional[0] if positional else keywords.get("rule")
            view = positional[2] if len(positional) > 2 else keywords.get("view_func")
            path = reader.literal(file, rule) if rule is not None else None
            if path is None:
                reader.unread.append(Unread(file, line, "route", "path_not_literal"))
                continue
            if view is None:
                continue  # an endpoint whose view is given elsewhere
            listed = keywords.get("methods")
            methods = None if listed is None else _methods(reader, file, listed)
            if listed is not None and methods is None:
                reader.unread.append(Unread(file, line, "route", "method_not_literal"))
                continue
            as_view = (
                view.type == "call"
                and view.child_by_field_name("function") is not None
                and view.child_by_field_name("function").type == "attribute"
                and text(
                    view.child_by_field_name("function").child_by_field_name(
                        "attribute"
                    ),
                    reader.sources[file][0],
                )
                == "as_view"
            )
            target = (
                view.child_by_field_name("function").child_by_field_name("object")
                if as_view
                else view
            )
            declaration = reader.declaration(file, target)
            if declaration is None:
                reader.unread.append(Unread(file, line, "route", "view_not_resolved"))
                continue
            if declaration.kind == "Class":
                add_class(
                    file,
                    call,
                    declaration,
                    [path],
                    list(found[1]),
                    "flask-url-rule",
                    methods,
                )
            else:
                add(
                    file,
                    call,
                    declaration,
                    methods or ("GET",),
                    list(found[1]),
                    path,
                    "flask-url-rule",
                )
            continue
        framework = _FRAMEWORKS[library]
        site = None if receiver.type != "identifier" else reader.site(file, receiver)
        prefixes = None if site is None else api_prefixes(site)
        if kind == "add_resource":
            resource = positional[0] if positional else keywords.get("resource")
            urls = positional[1:]
            declaration = (
                None if resource is None else reader.declaration(file, resource)
            )
        elif kind == "route":
            decorator = call.parent
            decorated = None if decorator is None else decorator.parent
            definition = (
                decorated.child_by_field_name("definition")
                if decorated is not None and decorated.type == "decorated_definition"
                else None
            )
            if definition is None or definition.type != "class_definition":
                continue
            urls = positional
            written = definition.child_by_field_name("name")
            matches = [
                d
                for d in reader.by_line.get((file, written.start_point.row + 1), ())
                if d.kind == "Class"
            ]
            declaration = matches[0] if len(matches) == 1 else None
        else:
            continue
        if declaration is None or declaration.kind != "Class":
            reader.unread.append(Unread(file, line, "route", "view_not_resolved"))
            continue
        paths = [reader.literal(file, u) if u is not None else None for u in urls]
        if not paths or any(p is None for p in paths):
            reader.unread.append(Unread(file, line, "route", "path_not_literal"))
            continue
        add_class(file, call, declaration, paths, prefixes, framework)
    return routes, reader.unread
