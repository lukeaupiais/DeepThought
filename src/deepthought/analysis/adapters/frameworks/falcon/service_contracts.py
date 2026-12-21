"""Falcon routes, identified through the scip-python index.

``app.add_route(uri_template, resource, suffix=None)`` on a ``falcon.App``
(``falcon.asgi.App``, the older ``falcon.API``) routes a URI template to a
resource object: each HTTP method goes to the resource's responder
``on_<method>`` (``on_<method>_<suffix>`` with a suffix), its class's own
or a repository base's. Which call is Falcon's ``add_route`` is the index's
answer; the resource is a constructor call of a repository class (written
in the call, or bound once to a name in the same scope), resolved by the
index to its class.

A template's fields (``{id}``, ``{id:int}``, ``{rest:path}``) are
parameters. Falcon has no mounting, so the template is the path.
"""

import re

from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought.analysis.tools.service_contracts.values.folding import Folder, text
from deepthought.analysis.tools.service_contracts.routes.http import (
    PLACEHOLDER,
    join_paths,
)
from deepthought.analysis.tools.service_contracts.model import HttpRoute, Unread
from deepthought.analysis.adapters.frameworks.tornado.service_contracts import (
    _Classes,
    _name_node,
    _positional,
    _symbols,
    _walk,
)

# scip-python names compiled Falcon wheels under the workspace package, so
# the module, not the package, says the method is Falcon's; a module the
# repository itself defines is not.
_ADD_ROUTE = re.compile(
    r"^scip-python python \S+ \S+ `falcon\.(?:asgi\.)?app`/(?:App|API)#"
    r"add_route\(\)\.$"
)
_FIELD = re.compile(r"\{[^{}]+\}")
_HTTP = ("get", "post", "put", "patch", "delete", "head", "options")
_DEPTH = 8


def _responders(classes, cls, suffix, depth=0):
    """{HTTP method: declaration} of a resource class's responders, nearer
    classes first."""
    if depth > _DEPTH:
        return {}
    file, node, _ = cls
    content = classes.sources[file][0]
    names = {
        (f"on_{http}_{suffix}" if suffix else f"on_{http}"): http.upper()
        for http in _HTTP
    }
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
        if method not in names:
            continue
        declared = [
            d
            for d in classes.by_line.get((file, written.start_point.row + 1), ())
            if d.symbol.rpartition(".")[2] == method
        ]
        if len(declared) == 1:
            found[names[method]] = declared[0]
    superclasses = node.child_by_field_name("superclasses")
    for base in superclasses.named_children if superclasses else ():
        name = None if base.type == "keyword_argument" else _name_node(base)
        parent = None if name is None else classes.at(file, name)
        if parent is not None:
            for http, declaration in _responders(
                classes, parent, suffix, depth + 1
            ).items():
                found.setdefault(http, declaration)
    return found


def _bound_call(name_node, content):
    """The call a name is bound to once, by assignment, in the scope (the
    enclosing function, else the module) where it is used."""
    written = text(name_node, content)
    scope = name_node.parent
    while scope is not None and scope.type not in ("function_definition", "module"):
        scope = scope.parent
    if scope is None:
        return None
    values = []
    for node in _walk(scope):
        if node.type != "assignment" or node.start_byte > name_node.start_byte:
            continue
        left = node.child_by_field_name("left")
        if left is not None and left.type == "identifier":
            if text(left, content) == written:
                values.append(node.child_by_field_name("right"))
    if len(values) == 1 and values[0] is not None and values[0].type == "call":
        return values[0]
    return None


def falcon_routes(
    python_sources,
    references,
    definitions,
    repository_id,
    router_of=None,
    packages=None,
):
    """(routes, unread) of Falcon's add_route calls among ``python_sources``
    ((coverage, content, tree) of each file)."""
    if not any(b"falcon" in content for _, content, _ in python_sources):
        return [], []
    classes = _Classes(python_sources, references, definitions)
    routes, unread, ordinals = [], [], {}
    for coverage, content, tree in python_sources:
        file = coverage.file
        if b"add_route" not in content or not references.covers(file):
            continue
        folder = None
        for node in _walk(tree.root_node):
            if node.type != "call":
                continue
            function = node.child_by_field_name("function")
            if function is None or function.type != "attribute":
                continue
            method = function.child_by_field_name("attribute")
            if text(method, content) != "add_route" or not any(
                _ADD_ROUTE.match(s) for s in _symbols(references, file, method)
            ):
                continue
            if any(
                site[0] in classes.sources
                for site in references.definition_sites(
                    file, method.start_point.row + 1, method.start_point.column
                )
                or ()
            ):
                continue
            line = node.start_point.row + 1
            positional = _positional(node)
            arguments = node.child_by_field_name("arguments")
            keywords = {
                text(k.child_by_field_name("name"), content): k.child_by_field_name(
                    "value"
                )
                for k in (arguments.named_children if arguments else ())
                if k.type == "keyword_argument"
            }
            template = positional[0] if positional else keywords.get("uri_template")
            resource = (
                positional[1] if len(positional) > 1 else keywords.get("resource")
            )
            if template is None or resource is None:
                continue
            if folder is None:
                folder = Folder("python", tree.root_node, content)
            uri = folder.evaluate(template)
            if not isinstance(uri, str) or PLACEHOLDER in uri:
                unread.append(Unread(file, line, "route", "path_not_literal"))
                continue
            suffix = None
            if "suffix" in keywords:
                suffix = folder.evaluate(keywords["suffix"])
                if not isinstance(suffix, str) or PLACEHOLDER in suffix:
                    unread.append(Unread(file, line, "route", "view_not_resolved"))
                    continue
            if resource.type == "identifier":
                resource = _bound_call(resource, content) or resource
            cls = None
            if resource.type == "call":
                callee = resource.child_by_field_name("function")
                name = None if callee is None else _name_node(callee)
                cls = None if name is None else classes.at(file, name)
            if cls is None:
                unread.append(Unread(file, line, "route", "view_not_resolved"))
                continue
            responders = _responders(classes, cls, suffix)
            path = join_paths("/" + _FIELD.sub("{var}", uri).lstrip("/"))
            for http, handler in sorted(responders.items()):
                key = f"{http} {path}"
                ordinal = ordinals.get((file, key), 0)
                ordinals[(file, key)] = ordinal + 1
                routes.append(
                    HttpRoute(
                        id=identifier(repository_id, file, key, "HttpRoute", ordinal),
                        file=file,
                        line=line,
                        column=node.start_point.column,
                        handler_id=handler.id,
                        methods=(http,),
                        path=path,
                        framework="falcon",
                    )
                )
    return routes, unread
