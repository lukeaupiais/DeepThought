"""The request body and reply types of Django REST framework views: the
serializer class a view reads a request into and writes its reply from.

DRF's generic views and ViewSets serialize through ``get_serializer()``,
which builds the class ``serializer_class`` names
(https://www.django-rest-framework.org/api-guide/generic-views/#attributes).
The class is read from the view's body, else from the nearest repository
base class that sets it (as Python looks the attribute up); an ``@action``
decorator's ``serializer_class`` keyword wins for that action. A view
class, or a base nearer it, that defines ``get_serializer_class`` picks
the class at run time: it is not read (counted unresolved). The class must
derive, directly or through repository classes, from a class of
``rest_framework.serializers``.

Only the standard actions serialize this way
(https://www.django-rest-framework.org/api-guide/viewsets/#viewset-actions):
``list`` and ``retrieve`` reply with the serializer, ``create``,
``update`` and ``partial_update`` read the request into it and reply with
it, ``destroy`` replies with no body. A route's action is its handler's
method name, or, when the class handles the route (the action is DRF's
own), the one the HTTP method and path give (``GET`` on a path ending in a
placeholder is ``retrieve``, else ``list``; ``POST`` create; ``PUT``
update; ``PATCH`` partial_update). An action the view overrides is read
this way when the override hands on to its base's (``super().list(...)``).

Any other handler method (an override with a body of its own, an
``APIView``'s ``get``/``post``, a custom action) is read from that body
(https://www.django-rest-framework.org/api-guide/serializers/): a
serializer built with the request's data (``S(data=request.data)``,
``S(instance, data=request.data)``) reads the request, and one whose
``.data`` the method returns in a ``rest_framework.response.Response``
replies with it; handed to ``self.get_paginated_response(s.data)``, the
page holds it under ``results``. ``self.get_serializer(...)`` builds the
``serializer_class``. A name counts when the method binds it only to
such calls.

A ``list`` reply is paginated when the view's ``pagination_class`` (or a
base's) names a class, else when the settings' ``REST_FRAMEWORK`` dict
gives ``DEFAULT_PAGINATION_CLASS``; ``pagination_class = None`` turns it
off. DRF's paginators put the page under ``results``
(https://www.django-rest-framework.org/api-guide/pagination/), the
reply's document path.
"""

from deepthought.analysis.tools.service_contracts.contributions import RoutePayloads
from deepthought.analysis.tools.service_contracts.payloads.python_payloads import (
    _Reader,
    _symbols_at,
)
from deepthought.analysis.tools.service_contracts.values.folding import text
from deepthought.core.tools.evidence import EvidenceRule, register_rule

_DEPTH = 8
_SERIALIZERS = ("rest_framework.serializers",)
_READS = {"create", "update", "partial_update"}
_REPLIES = {"list", "retrieve", "create", "update", "partial_update"}
_BY_METHOD = {"POST": "create", "PUT": "update", "PATCH": "partial_update"}
_PAGE = "results"
_settings = {}


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _base_name(base):
    """The name a class base ends with; a subscripted base
    (``ModelViewSet[Tag]``) is the class it subscripts."""
    while base is not None and base.type == "subscript":
        base = base.child_by_field_name("value")
    if base is not None and base.type in ("identifier", "attribute"):
        return base
    return None


def _keywords(call, content):
    arguments = call.child_by_field_name("arguments")
    return {
        text(a.child_by_field_name("name"), content): a.child_by_field_name("value")
        for a in ([] if arguments is None else arguments.named_children)
        if a.type == "keyword_argument"
    }


def _handler_nodes(tree, line):
    """(class node, method node or None) of the view whose class or method
    is declared on ``line``."""
    for node in _walk(tree.root_node):
        if node.type not in ("class_definition", "function_definition"):
            continue
        name = node.child_by_field_name("name")
        if name is None or name.start_point.row + 1 != line:
            continue
        if node.type == "class_definition":
            return node, None
        owner = node.parent
        while owner is not None and owner.type in ("block", "decorated_definition"):
            owner = owner.parent
        if owner is not None and owner.type == "class_definition":
            return owner, node
        return None, None
    return None, None


def _assigned(body, name, content):
    """The value the class body assigns to ``name``, else None."""
    for statement in [] if body is None else body.named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        if assignment.type != "assignment":
            continue
        left = assignment.child_by_field_name("left")
        if left is not None and left.type == "identifier":
            if text(left, content) == name:
                return assignment.child_by_field_name("right")
    return None


def _defines(body, name, content):
    for statement in [] if body is None else body.named_children:
        definition = statement
        if statement.type == "decorated_definition":
            definition = statement.child_by_field_name("definition")
        if definition is not None and definition.type == "function_definition":
            if text(definition.child_by_field_name("name"), content) == name:
                return True
    return False


def _hands_on(method, name, content):
    """Whether a method calls its base's method of the same name
    (``super().list(...)``)."""
    for node in _walk(method):
        if node.type != "call":
            continue
        function = node.child_by_field_name("function")
        if function is None or function.type != "attribute":
            continue
        owner = function.child_by_field_name("object")
        if (
            text(function.child_by_field_name("attribute"), content) == name
            and owner is not None
            and owner.type == "call"
            and text(owner.child_by_field_name("function"), content) == "super"
        ):
            return True
    return False


class _View:
    def __init__(self, references, trees):
        self.reader = _Reader(references, trees)
        self.references = references
        self.trees = trees
        self.serializers = {}

    def lookup(self, file, node, name, picker, depth=0):
        """(file, value node) of the class attribute ``name`` as Python
        finds it from the class ``node``; ("", None) when not set, None when
        a repository base cannot be read or ``picker`` (a method name that
        replaces the attribute) is defined first."""
        content = self.trees[file][0]
        body = node.child_by_field_name("body")
        if picker is not None and _defines(body, picker, content):
            return None
        value = _assigned(body, name, content)
        if value is not None:
            return file, value
        if depth > _DEPTH:
            return None
        bases = node.child_by_field_name("superclasses")
        for base in [] if bases is None else bases.named_children:
            written = _base_name(base)
            if written is None:
                continue
            classes = self.reader.classes(file, written)
            if classes is None:
                return None
            for parent in classes:
                parent_node = self.reader._class_node(parent)
                if parent_node is None:
                    return None
                found = self.lookup(parent.file, parent_node, name, picker, depth + 1)
                if found != ("", None):
                    return found
        return "", None

    def is_serializer(self, definition, depth=0):
        if definition.id in self.serializers:
            return self.serializers[definition.id]
        self.serializers[definition.id] = False  # cycles
        node = self.reader._class_node(definition)
        found = None if node is None else False
        bases = None if node is None else node.child_by_field_name("superclasses")
        for base in [] if bases is None else bases.named_children:
            written = _base_name(base)
            if written is None:
                continue
            symbols = _symbols_at(self.references, definition.file, written)
            if symbols is None:
                found = None
                continue
            if any(module in _SERIALIZERS for module, _ in symbols):
                found = True
                break
            for parent in self.reader.classes(definition.file, written) or ():
                if depth < _DEPTH and self.is_serializer(parent, depth + 1):
                    found = True
            if found:
                break
        self.serializers[definition.id] = found
        return found

    def paginated_by_default(self):
        """Whether the settings' ``REST_FRAMEWORK`` dict gives a
        ``DEFAULT_PAGINATION_CLASS``; None when modules disagree."""
        cached = _settings.get(id(self.trees))
        if cached is not None and cached[0] is self.trees:
            return cached[1]
        found = set()
        for content, tree in self.trees.values():
            if b"DEFAULT_PAGINATION_CLASS" not in content:
                continue
            value = _assigned(tree.root_node, "REST_FRAMEWORK", content)
            if value is None or value.type != "dictionary":
                continue
            for pair in value.named_children:
                key = pair.child_by_field_name("key")
                if pair.type != "pair" or key is None or key.type != "string":
                    continue
                if text(key, content).strip("'\"") == "DEFAULT_PAGINATION_CLASS":
                    given = pair.child_by_field_name("value")
                    found.add(given is not None and given.type == "string")
        result = None if len(found) > 1 else bool(found and found.pop())
        _settings[id(self.trees)] = (self.trees, result)
        return result


def _action(route, method, verb, content):
    """The standard action a route's HTTP method runs, or None."""
    if method is not None:
        name = text(method.child_by_field_name("name"), content)
        return name if name in _REPLIES | {"destroy"} else None
    if verb == "GET":
        last = route.path.rstrip("/").rsplit("/", 1)[-1]
        return "retrieve" if last.startswith("{") else "list"
    return _BY_METHOD.get(verb, "destroy" if verb == "DELETE" else None)


def _decorator_keyword(method, name, content):
    """The value an ``@action(...)`` decorator of ``method`` gives the
    keyword ``name``: (True, value) when given, else (False, None)."""
    decorated = method.parent
    if decorated is None or decorated.type != "decorated_definition":
        return False, None
    for decorator in decorated.named_children:
        if decorator.type != "decorator" or not decorator.named_children:
            continue
        call = decorator.named_children[0]
        if call.type == "call":
            keywords = _keywords(call, content)
            if name in keywords:
                return True, keywords[name]
    return False, None


def _payloads(references, trees, route, definitions):
    handler = definitions.get(route.handler_id)
    if handler is None or handler.file not in trees:
        return [], 0
    file = handler.file
    content, tree = trees[file]
    view_node, method = _handler_nodes(tree, handler.line)
    if view_node is None:
        return [], 0
    actions = {
        a for verb in route.methods if (a := _action(route, method, verb, content))
    }
    if method is not None:
        name = text(method.child_by_field_name("name"), content)
        if name not in actions or not _hands_on(method, name, content):
            # A body of its own: the serializers it builds.
            return _built(_View(references, trees), file, view_node, method), 0
    actions &= _REPLIES
    if not actions:
        return [], 0
    view = _View(references, trees)
    given, value = (
        (False, None)
        if method is None
        else _decorator_keyword(method, "serializer_class", content)
    )
    where = (
        (file, value)
        if given
        else view.lookup(file, view_node, "serializer_class", "get_serializer_class")
    )
    if where is None:
        return [], 1
    where_file, value = where
    if value is None or value.type not in ("identifier", "attribute"):
        return [], 0
    classes = view.reader.classes(where_file, value)
    if classes is None:
        return [], 1
    serializers = [c for c in classes if view.is_serializer(c)]
    found = []
    for serializer in serializers:
        for action in sorted(actions):
            path = None
            if action == "list" and _paginated(view, file, view_node, method, content):
                path = (_PAGE,)
            found.append(("response", serializer, None, None, path))
            if action in _READS:
                found.append(("request", serializer, None, None, None))
    return list(dict.fromkeys(found)), 0


def _built(view, file, view_node, method):
    """The payloads a handler method's own body gives: a serializer built
    with the request's data (``S(data=request.data)``, also with an
    instance first) reads the request; one whose ``.data`` the method
    returns in a ``Response`` replies with it, and one handed to
    ``self.get_paginated_response`` replies under ``results``.
    ``self.get_serializer(...)`` builds the view's ``serializer_class``."""
    content = view.trees[file][0]
    parameters = [
        p
        for p in method.child_by_field_name("parameters").named_children
        if p.type in ("identifier", "typed_parameter", "default_parameter")
    ]
    request = None
    if len(parameters) > 1:
        first = parameters[1]
        if first.type != "identifier":
            first = next(
                (c for c in first.named_children if c.type == "identifier"), None
            )
        request = None if first is None else text(first, content)
    calls, bound, returns = [], {}, []
    stack = [method.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None or node.type in (
            "function_definition",
            "class_definition",
            "lambda",
        ):
            continue
        if node.type == "call":
            calls.append(node)
        elif node.type == "return_statement" and node.named_children:
            returns.append(node.named_children[0])
        elif node.type == "assignment":
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is not None and left.type == "identifier" and right is not None:
                bound.setdefault(text(left, content), []).append(right)
        stack.extend(node.named_children)

    def serializers(call):
        """The serializer classes the call ``call`` builds."""
        if call is None or call.type != "call":
            return ()
        function = call.child_by_field_name("function")
        if function is None:
            return ()
        if (
            function.type == "attribute"
            and text(function.child_by_field_name("object"), content) == "self"
            and text(function.child_by_field_name("attribute"), content)
            == "get_serializer"
        ):
            where = view.lookup(
                file, view_node, "serializer_class", "get_serializer_class"
            )
            if where is None or where[1] is None:
                return ()
            where_file, value = where
            if value.type not in ("identifier", "attribute"):
                return ()
            classes = view.reader.classes(where_file, value) or ()
        elif function.type in ("identifier", "attribute"):
            classes = view.reader.classes(file, function) or ()
        else:
            return ()
        return tuple(c for c in classes if view.is_serializer(c))

    def built(node):
        """The serializer classes the expression ``node`` holds: a call
        building one, or a name the method binds only to such calls."""
        if node is None:
            return ()
        if node.type == "identifier":
            values = bound.get(text(node, content), ())
            found = [serializers(v) for v in values]
            return () if not all(found) else tuple(c for f in found for c in f)
        return serializers(node)

    def data_of(node):
        """The serializers whose ``.data`` the expression ``node`` is."""
        if node is None or node.type != "attribute":
            return ()
        if text(node.child_by_field_name("attribute"), content) != "data":
            return ()
        return built(node.child_by_field_name("object"))

    found = []
    for call in calls:
        keywords = _keywords(call, content)
        given = keywords.get("data")
        if (
            request is not None
            and given is not None
            and given.type == "attribute"
            and text(given, content) == request + ".data"
        ):
            found += [("request", c, None, None, None) for c in serializers(call)]
    for value in returns:
        if value.type != "call":
            continue
        function = value.child_by_field_name("function")
        arguments = value.child_by_field_name("arguments")
        first = next(
            (
                a
                for a in (arguments.named_children if arguments else ())
                if a.type not in ("comment", "keyword_argument")
            ),
            None,
        )
        if function is None or first is None:
            continue
        if (
            function.type == "attribute"
            and text(function.child_by_field_name("object"), content) == "self"
            and text(function.child_by_field_name("attribute"), content)
            == "get_paginated_response"
        ):
            found += [("response", c, None, None, (_PAGE,)) for c in data_of(first)]
            continue
        symbols = _symbols_at(view.references, file, function) or ()
        if ("rest_framework.response", "Response") in symbols:
            found += [("response", c, None, None, None) for c in data_of(first)]
    return list(dict.fromkeys(found))


def _paginated(view, file, view_node, method, content):
    given, value = (
        (False, None)
        if method is None
        else _decorator_keyword(method, "pagination_class", content)
    )
    if not given:
        where = view.lookup(file, view_node, "pagination_class", None)
        if where is None:
            return False
        value = where[1]
        if value is None:
            return bool(view.paginated_by_default())
    return value is not None and value.type != "none"


def nested_fields(references, trees, definition):
    """[(field, line, serializer classes, unresolved)] of a serializer's
    class attributes set to an instance of another serializer of the
    repository (``tags = TagSerializer(many=True)``), which hold that
    serializer's document (a list of them with ``many=True``)."""
    view = _View(references, trees)
    if not view.is_serializer(definition):
        return []
    node = view.reader._class_node(definition)
    content = trees[definition.file][0]
    found = []
    for statement in node.child_by_field_name("body").named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        left = assignment.child_by_field_name("left")
        value = assignment.child_by_field_name("right")
        if (
            assignment.type != "assignment"
            or left is None
            or left.type != "identifier"
            or value is None
            or value.type != "call"
        ):
            continue
        function = value.child_by_field_name("function")
        if function is None or function.type not in ("identifier", "attribute"):
            continue
        classes = view.reader.classes(definition.file, function)
        if classes is None:
            found.append((text(left, content), left.start_point.row + 1, (), 1))
            continue
        serializers = tuple(c for c in classes if view.is_serializer(c))
        if serializers:
            found.append(
                (text(left, content), left.start_point.row + 1, serializers, 0)
            )
    return found


RULES = {
    "request": register_rule(
        EvidenceRule(
            "service-contracts.drf-request-serializer",
            "resolved",
            "A Django REST framework view's create, update or partial_update "
            "action reads the request into this serializer: the class its "
            "serializer_class (or its @action's, or a base view's) names, "
            "or, in a handler's own body, the class it builds with the "
            "request's data (S(data=request.data)); the class derives from "
            "rest_framework.serializers; a scip-python index resolves each "
            "name and base.",
        )
    ),
    "response": register_rule(
        EvidenceRule(
            "service-contracts.drf-response-serializer",
            "resolved",
            "A Django REST framework view's list, retrieve, create, update or "
            "partial_update action replies with this serializer's data "
            "(a paginated list under results): the class its "
            "serializer_class names, or, in a handler's own body, the class "
            "whose .data it returns in a rest_framework Response (or hands "
            "to get_paginated_response); a scip-python index resolves each "
            "name and base.",
        )
    ),
}

# Routes a router generates, and class-based views a URLconf routes
# (``path("x/", View.as_view())``, recorded as Django's).
PAYLOADS = (
    RoutePayloads("django-rest-framework", _payloads, RULES),
    RoutePayloads("django", _payloads, RULES),
)
