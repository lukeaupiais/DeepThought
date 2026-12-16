"""Litestar routes, from the library's documented handler API.

A route handler is a function decorated with Litestar's ``get``, ``post``,
``put``, ``patch``, ``delete``, ``head`` or ``route(path, http_method=...)``
(imported from ``litestar`` or ``litestar.handlers``). Its path is the
decorator's first argument or ``path`` keyword: a string, a list of them
(one route each), or none (``/``). A method of
a Controller (any class holding handler methods, since Litestar reads them
only there) is under the class's ``path`` attribute.

Handlers and controllers are registered by listing them in
``Router(path=..., route_handlers=[...])`` or ``Litestar(route_handlers=[...])``;
a Router listed in another Router is under that Router's path in turn.
Listed names resolve within the file and through its imports. A handler or
controller no Router lists is read at the root, where ``Litestar(...)``
puts it. ``{name:type}`` is a path variable.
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

_VERBS = {"get": "GET", "post": "POST", "put": "PUT", "patch": "PATCH"}
_VERBS.update({"delete": "DELETE", "head": "HEAD"})
_KINDS = frozenset({*_VERBS, "route"})
# {name:type} is the variable {name}.
_VARIABLE = re.compile(r"\{([^{}:]+):[^{}]+\}")


def _from_litestar(origin):
    return bool(origin) and origin.split(".")[0] == "litestar"


def _handler_kind(origin):
    """``get``, ..., ``route`` for one of Litestar's handler decorators."""
    if not _from_litestar(origin):
        return None
    last = origin.rpartition(".")[2]
    return last if last in _KINDS else None


def registrations(tree, content):
    """(registrations, imports) of one Python file: for each
    ``Router(path=..., route_handlers=[...])`` or ``Litestar(route_handlers=
    [...])`` call, (name the Router is bound to or None, its path, the
    written names it lists)."""
    root = tree.root_node
    imports = _python_imports(root, content)
    if not any(_from_litestar(origin) for origin in imports.values()):
        return [], imports
    folder = Folder("python", root, content)
    found = []
    for node in _walk(root):
        if node.type != "call":
            continue
        origin = _python_origin(node.child_by_field_name("function"), imports, content)
        if not _from_litestar(origin) or origin.rpartition(".")[2] not in (
            "Router",
            "Litestar",
        ):
            continue
        keywords, positional = _keyword_arguments(
            node.child_by_field_name("arguments"), content
        )
        path = ""
        if origin.endswith("Router"):
            path_node = keywords.get("path", positional[0] if positional else None)
            path = folder.evaluate(path_node) if path_node is not None else ""
        listed = keywords.get("route_handlers")
        if listed is None and origin.endswith("Router") and len(positional) > 1:
            listed = positional[1]
        if listed is None or listed.type not in ("list", "tuple"):
            continue
        names = [
            text(item, content)
            for item in listed.named_children
            if item.type in ("identifier", "attribute")
        ]
        holder = None
        parent = node.parent
        if parent is not None and parent.type == "assignment":
            left = parent.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                holder = text(left, content)
        found.append((holder, path, names))
    return found, imports


def compose(found):
    """{(file, name): sorted prefixes} of the handlers, controllers and
    Routers each registration lists, joined through the Routers listing
    them. ``found`` maps each Python file to its ``registrations``."""
    files = set(found)

    def resolve(file, written, depth=0):
        if depth > 4:
            return None
        imports = found[file][1]
        head, dot, rest = written.partition(".")
        if not dot:
            if written not in imports:
                return file, written
            origin = imports[written]
        elif head in imports:
            origin = imports[head] + "." + rest
        else:
            return None
        module, _, name = origin.rpartition(".")
        target = _python_module_file(file, module, files)
        if target is None:
            return None
        if name in found[target][1]:
            return resolve(target, name, depth + 1)
        return target, name

    parents = {}
    for file, (listing, _) in found.items():
        for holder, path, names in listing:
            for written in names:
                target = resolve(file, written)
                if target is not None:
                    parents.setdefault(target, []).append((file, holder, path))

    def full(key, active):
        if key not in parents or key in active:
            return {""}
        prefixes = set()
        for file, holder, path in parents[key]:
            outer = full((file, holder), active | {key}) if holder is not None else {""}
            prefixes.update(join_paths(o, path) if path else o for o in outer)
        return prefixes

    return {key: sorted(full(key, frozenset())) for key in parents}


def _controller_path(definition, content, folder):
    """The ``path`` of the class a handler method belongs to; None for a
    function that is no method. Litestar reads handler methods only inside a
    ``Controller``, so a class holding one is a Controller whatever base it
    reaches ``Controller`` through (a project or third-party subclass)."""
    body = definition.parent
    if body is not None and body.type == "decorated_definition":
        body = body.parent
    if body is None or body.type != "block":
        return None
    owner = body.parent
    if owner is None or owner.type != "class_definition":
        return None
    path = "/"
    for statement in body.named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        if assignment.type != "assignment":
            continue
        left = assignment.child_by_field_name("left")
        if left is not None and text(left, content) == "path":
            path = folder.evaluate(assignment.child_by_field_name("right"))
    return owner, path


def extract_litestar(tree, content, repository_id, file, definitions, prefixes):
    """(routes, unread) of one Python file; ``prefixes`` is ``compose``'s
    answer."""
    root = tree.root_node
    imports = _python_imports(root, content)
    if not any(_from_litestar(origin) for origin in imports.values()):
        return [], []
    folder = Folder("python", root, content)
    spans = {
        (d.line, d.column, d.end_line, d.end_column): d.id
        for d in definitions
        if d.file == file
    }
    routes, unread, ordinals = [], [], {}
    for node in _walk(root):
        if node.type != "decorated_definition":
            continue
        definition = node.child_by_field_name("definition")
        if definition is None or definition.type != "function_definition":
            continue
        for decorator in node.named_children:
            if decorator.type != "decorator" or not decorator.named_children:
                continue
            call = decorator.named_children[0]
            if call.type != "call":
                continue
            kind = _handler_kind(
                _python_origin(call.child_by_field_name("function"), imports, content)
            )
            if kind is None:
                continue
            line = call.start_point.row + 1
            keywords, positional = _keyword_arguments(
                call.child_by_field_name("arguments"), content
            )
            if kind == "route":
                given = keywords.get("http_method")
                listed = (
                    [folder.evaluate(given)]
                    if given is not None and given.type == "string"
                    else _string_list(folder, given)
                )
                if not listed or any(m.upper() not in HTTP_METHODS for m in listed):
                    unread.append(Unread(file, line, "route", "method_not_literal"))
                    continue
                methods = sorted({m.upper() for m in listed})
            else:
                methods = [_VERBS[kind]]
            path_node = positional[0] if positional else keywords.get("path")
            if path_node is None:
                paths = ["/"]
            elif path_node.type in ("list", "tuple"):
                paths = _string_list(folder, path_node)
            else:
                paths = [folder.evaluate(path_node)]
            if not paths or any(PLACEHOLDER in p for p in paths):
                unread.append(Unread(file, line, "route", "path_not_literal"))
                continue
            controller = _controller_path(definition, content, folder)
            if controller is not None:
                owner, base = controller
                key = (file, text(owner.child_by_field_name("name"), content))
            else:
                base = ""
                key = (file, text(definition.child_by_field_name("name"), content))
            if PLACEHOLDER in base:
                unread.append(Unread(file, line, "route", "path_not_literal"))
                continue
            handler = spans.get(
                (
                    definition.start_point.row + 1,
                    definition.start_point.column,
                    definition.end_point.row + 1,
                    definition.end_point.column,
                )
            )
            for prefix in prefixes.get(key, [""]):
                for path in paths:
                    full = _VARIABLE.sub(r"{\1}", join_paths(prefix, base, path))
                    route_key = f"{','.join(methods)} {full}"
                    ordinal = ordinals.get(route_key, 0)
                    ordinals[route_key] = ordinal + 1
                    routes.append(
                        HttpRoute(
                            id=identifier(
                                repository_id, file, route_key, "HttpRoute", ordinal
                            ),
                            file=file,
                            line=line,
                            column=call.start_point.column,
                            handler_id=handler,
                            methods=tuple(methods),
                            path=full,
                            framework="litestar",
                        )
                    )
    return routes, unread


def prepare(root, sources):
    """The Litestar route reader for a project, or None when no source
    imports Litestar: the routers and apps listing handlers are read
    across files first, then each file's handlers under their prefixes."""
    found = {
        coverage.file: registrations(tree, content)
        for coverage, content, tree in sources
        if b"litestar" in content
    }
    if not found:
        return None
    prefixes = compose(found)

    def read(tree, content, repository_id, file, definitions):
        return extract_litestar(
            tree, content, repository_id, file, definitions, prefixes
        )

    return read
