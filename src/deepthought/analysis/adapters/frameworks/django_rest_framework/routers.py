"""Django REST framework router routes, identified through the scip-python
index.

A router is a value the index resolves ``register`` calls on to DRF's
``BaseRouter.register`` (``rest_framework.routers``). Each registration of
a ViewSet yields the routes ``SimpleRouter`` generates for the actions the
ViewSet has: ``{prefix}/`` (``GET`` list, ``POST`` create) and
``{prefix}/{lookup}/`` (``GET`` retrieve, ``PUT`` update, ``PATCH``
partial_update, ``DELETE`` destroy), plus one route per ``@action`` method
(``detail`` placing it under the lookup, ``methods`` defaulting to
``GET``, ``url_path`` to the method name). A route is generated only when
the ViewSet has one of its actions, as DRF's ``get_method_map`` does.

The ViewSet's actions are read from its class: methods it or a repository
base class defines, and the actions of DRF's own ViewSet and mixin classes
among its bases (``ModelViewSet``, ``ListModelMixin``, ...), as the index
resolves each base; Python's ``object`` adds none. A ViewSet with a base the index resolves to neither is
not read (``viewset_base_not_resolved``): its actions are not known.

A registration that spreads a loop variable (``router.register(*entry)``)
registers each (prefix, viewset, basename) tuple of the list the loop
walks: a list a module binds at its top level, the module being one the
index resolves or one an ``import_module`` call imports by a computed name
(``import_module(f"{app.name}.urls")``), which may be any repository
module whose dotted name fits.

The routes join the patterns of the URLconf entries that include
``router.urls``. ``trailing_slash=False`` given to the router's
constructor drops the trailing slash. DefaultRouter's API root view and
format suffix patterns are DRF's own views and are not read.
"""

import re

from deepthought.analysis.tools.service_contracts.values.folding import Folder, text
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER

_REGISTER = re.compile(
    r"^scip-python python djangorestframework \S+ `rest_framework\.routers`/"
    r"\w*Router#register\(\)\.$"
)
_URLS = re.compile(
    r"^scip-python python djangorestframework \S+ `rest_framework\.routers`/"
    r"\w*Router#urls\(\)\.$"
)
_CONSTRUCTOR = re.compile(
    r"^scip-python python djangorestframework \S+ `rest_framework\.routers`/"
    r"\w*Router#(?:__init__\(\)\.)?$"
)
_ACTION = re.compile(
    r"^scip-python python djangorestframework \S+ `rest_framework\.decorators`/"
    r"action\(\)\.$"
)
_LIBRARY_CLASS = re.compile(
    r"^scip-python python djangorestframework \S+ "
    r"`rest_framework\.(?:viewsets|mixins|generics|views)`/(\w+)#$"
)

# Python's ``object``, the root of every class: it has no actions or
# handlers.
_OBJECT = re.compile(r"^scip-python python python-stdlib \S+ builtins/object#$")

_ALL = frozenset(("list", "create", "retrieve", "update", "partial_update", "destroy"))
# Actions of DRF's own classes. Classes with none (GenericViewSet,
# ViewSet, ViewSetMixin, GenericAPIView, APIView) add nothing.
_LIBRARY_ACTIONS = {
    "ModelViewSet": _ALL,
    "ReadOnlyModelViewSet": frozenset(("list", "retrieve")),
    "ListModelMixin": frozenset(("list",)),
    "CreateModelMixin": frozenset(("create",)),
    "RetrieveModelMixin": frozenset(("retrieve",)),
    "UpdateModelMixin": frozenset(("update", "partial_update")),
    "DestroyModelMixin": frozenset(("destroy",)),
    "GenericViewSet": frozenset(),
    "ViewSet": frozenset(),
    "ViewSetMixin": frozenset(),
    "GenericAPIView": frozenset(),
    "APIView": frozenset(),
}
# SimpleRouter.routes: (detail, {HTTP method: action}).
_ROUTES = (
    (False, (("GET", "list"), ("POST", "create"))),
    (
        True,
        (
            ("GET", "retrieve"),
            ("PUT", "update"),
            ("PATCH", "partial_update"),
            ("DELETE", "destroy"),
        ),
    ),
)
_DEPTH = 8
# Class-based views (``View.as_view()``) dispatch a request to the method
# named after its HTTP method. DRF's generic views define those handlers
# to call an action, which a subclass overrides: {HTTP method: action}.
_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options", "trace")
_RETRIEVE = (("GET", "retrieve"),)
_UPDATE = (("PUT", "update"), ("PATCH", "partial_update"))
_DESTROY = (("DELETE", "destroy"),)
_GENERIC_VIEWS = {
    "CreateAPIView": (("POST", "create"),),
    "ListAPIView": (("GET", "list"),),
    "RetrieveAPIView": _RETRIEVE,
    "DestroyAPIView": _DESTROY,
    "UpdateAPIView": _UPDATE,
    "ListCreateAPIView": (("GET", "list"), ("POST", "create")),
    "RetrieveUpdateAPIView": _RETRIEVE + _UPDATE,
    "RetrieveDestroyAPIView": _RETRIEVE + _DESTROY,
    "RetrieveUpdateDestroyAPIView": _RETRIEVE + _UPDATE + _DESTROY,
    "APIView": (),
    "GenericAPIView": (),
}
_DRF_VIEW = re.compile(
    r"^scip-python python djangorestframework \S+ "
    r"`rest_framework\.(?:generics|views|mixins)`/(\w+)#$"
)
# Django's own views and mixins: the HTTP methods their handlers take
# ("*": every method, RedirectView).
_DJANGO_VIEW = re.compile(
    r"^scip-python python [Dd]jango \S+ "
    r"`django\.(?:views\.generic(?:\.\w+)?|contrib\.auth\.mixins)`/(\w+)#$"
)
_GET, _FORM = ("GET",), ("GET", "POST")
_DJANGO_VIEWS = {
    "View": (),
    "TemplateView": _GET,
    "RedirectView": ("*",),
    "ListView": _GET,
    "BaseListView": _GET,
    "DetailView": _GET,
    "BaseDetailView": _GET,
    "FormView": _FORM,
    "BaseFormView": _FORM,
    "ProcessFormView": ("GET", "POST", "PUT"),
    "CreateView": _FORM,
    "BaseCreateView": _FORM,
    "UpdateView": _FORM,
    "BaseUpdateView": _FORM,
    "DeleteView": ("GET", "POST", "DELETE"),
    "BaseDeleteView": ("GET", "POST", "DELETE"),
    "ArchiveIndexView": _GET,
    "YearArchiveView": _GET,
    "MonthArchiveView": _GET,
    "WeekArchiveView": _GET,
    "DayArchiveView": _GET,
    "TodayArchiveView": _GET,
    "DateDetailView": _GET,
    "ContextMixin": (),
    "TemplateResponseMixin": (),
    "LoginRequiredMixin": (),
    "PermissionRequiredMixin": (),
    "UserPassesTestMixin": (),
    "AccessMixin": (),
}


def _symbols(references, file, node):
    return references.symbols(file, node.start_point.row + 1, node.start_point.column)


def _name_node(node):
    """The name a call's function or a base expression ends with."""
    if node is None:
        return None
    if node.type == "attribute":
        node = node.child_by_field_name("attribute")
    return node if node is not None and node.type == "identifier" else None


def _base_name_node(base):
    """The name a class base ends with. A subscripted base
    (``ModelViewSet[Tag]``) is the generic class it subscripts."""
    while base is not None and base.type == "subscript":
        base = base.child_by_field_name("value")
    return _name_node(base)


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    positional, keywords = [], {}
    for child in arguments.named_children if arguments else ():
        if child.type == "keyword_argument":
            name = child.child_by_field_name("name")
            value = child.child_by_field_name("value")
            if name is not None:
                keywords[name.text.decode()] = value
        elif child.type != "comment":
            positional.append(child)
    return positional, keywords


# The standard library's importlib.import_module, as scip-python names it.
_IMPORT_MODULE = re.compile(
    r"^scip-python python python-stdlib \S+ importlib/import_module\(\)\.$"
)


def _loop_iterable(node, name, content):
    """What the innermost for loop around ``node`` binding ``name``
    walks, or None."""
    loop = node.parent
    while loop is not None:
        if loop.type == "for_statement":
            left = loop.child_by_field_name("left")
            if (
                left is not None
                and left.type == "identifier"
                and text(left, content) == name
            ):
                return loop.child_by_field_name("right")
        loop = loop.parent
    return None


def _bound_before(node, name, content):
    """The value ``name`` was last assigned before ``node`` in the blocks
    around it, also inside the statements before it (``try:`` bodies), as
    in ``urls: list = module.patterns``; None when none is."""
    holder = node.parent
    while holder is not None:
        if holder.type in ("block", "module"):
            value = None
            for statement in holder.named_children:
                if statement.start_byte >= node.start_byte:
                    break
                for assignment in _assignments(statement):
                    left = assignment.child_by_field_name("left")
                    if (
                        left is not None
                        and left.type == "identifier"
                        and text(left, content) == name
                        and assignment.end_byte <= node.start_byte
                    ):
                        value = assignment.child_by_field_name("right")
            if value is not None:
                return value
        holder = holder.parent
    return None


def _assignments(statement):
    """The assignments in ``statement``, in order, outside the functions
    and classes it defines."""
    stack = [statement]
    while stack:
        current = stack.pop()
        if current.type in ("function_definition", "class_definition", "lambda"):
            continue
        if current.type == "assignment":
            yield current
        stack.extend(reversed(current.named_children))


def _top_level_bindings(tree, name, content):
    """The values a module binds ``name`` to at its top level."""
    for statement in tree.root_node.named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        left = assignment.child_by_field_name("left")
        if (
            assignment.type == "assignment"
            and left is not None
            and left.type == "identifier"
            and text(left, content) == name
        ):
            value = assignment.child_by_field_name("right")
            if value is not None:
                yield value


def _module_fits(file, fits):
    """Whether a dotted name of the Python ``file`` (its path from the
    repository root or from any folder below it) matches ``fits``."""
    if not file.endswith(".py"):
        return False
    parts = file[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return any(fits.fullmatch(".".join(parts[i:])) for i in range(len(parts)))


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


class DrfRouters:
    """The routers of the repository's Python sources and their
    registrations; ``routes_of(file, attribute)`` the route entries of a
    ``router.urls`` expression."""

    def __init__(self, python_sources, references, by_site, regex_path):
        self.references = references
        self.by_site = by_site
        self.by_line = {}
        for (file, line, _), declarations in by_site.items():
            self.by_line.setdefault((file, line), []).extend(declarations)
        self.regex_path = regex_path
        self.sources = {}
        self.folders = {}
        self.classes = {}
        self.unread = []
        # Router value by its definition site: trailing slash and the
        # (file, register call) of each registration.
        self.trailing = {}
        self.registrations = {}
        for coverage, content, tree in python_sources:
            file = coverage.file
            self.sources[file] = (content, tree)
            if b"register" not in content and b"Router" not in content:
                continue
            if not references.covers(file):
                continue
            for node in _walk(tree.root_node):
                if node.type == "assignment":
                    self._constructor(file, node)
                elif node.type == "call":
                    self._registration(file, node)

    def _site(self, file, node):
        """The definition site of the name ``node``, as the index gives it."""
        sites = self.references.definition_sites(
            file, node.start_point.row + 1, node.start_point.column
        )
        for site in sites or ():
            return (site[0], site[1], site[2])
        return None

    def _constructor(self, file, assignment):
        left = assignment.child_by_field_name("left")
        right = assignment.child_by_field_name("right")
        if left is None or left.type != "identifier" or right is None:
            return
        if right.type != "call":
            return
        name = _name_node(right.child_by_field_name("function"))
        if name is None or not any(
            _CONSTRUCTOR.match(s) for s in _symbols(self.references, file, name)
        ):
            return
        _, keywords = _arguments(right)
        slash = keywords.get("trailing_slash")
        trailing = "" if slash is not None and slash.type == "false" else "/"
        self.trailing[(file, left.start_point.row + 1, left.start_point.column)] = (
            trailing
        )

    def _registration(self, file, call):
        function = call.child_by_field_name("function")
        if function is None or function.type != "attribute":
            return
        name = function.child_by_field_name("attribute")
        receiver = function.child_by_field_name("object")
        if name is None or receiver is None or receiver.type != "identifier":
            return
        if not any(_REGISTER.match(s) for s in _symbols(self.references, file, name)):
            return
        site = self._site(file, receiver)
        if site is not None:
            self.registrations.setdefault(site, []).append((file, call))

    def is_urls(self, file, node):
        """Whether ``node`` is a ``router.urls`` expression of a DRF
        router, by the index."""
        return (
            node.type == "attribute"
            and node.child_by_field_name("attribute") is not None
            and self.references.covers(file)
            and any(
                _URLS.match(s)
                for s in _symbols(
                    self.references, file, node.child_by_field_name("attribute")
                )
            )
        )

    def routes_of(self, file, node):
        """(path, view declaration, register call, methods, file of the
        call) of each route the router ``node.urls`` generates."""
        receiver = node.child_by_field_name("object")
        if receiver is not None and receiver.type == "attribute":
            # A router another module defines (``routes.router.urls``).
            receiver = receiver.child_by_field_name("attribute")
        if receiver is None or receiver.type != "identifier":
            return []
        site = self._site(file, receiver)
        if site is None:
            return []
        trailing = self.trailing.get(site, "/")
        found = []
        for call_file, call in self.registrations.get(site, ()):
            found.extend(self._registered(call_file, call, trailing))
        return found

    def _folder(self, file):
        if file not in self.folders:
            content, tree = self.sources[file]
            self.folders[file] = Folder("python", tree.root_node, content)
        return self.folders[file]

    def _literal(self, file, node):
        if node is None or node.type != "string":
            return None
        value = self._folder(file).evaluate(node)
        return None if PLACEHOLDER in value else value

    def _registered(self, file, call, trailing):
        positional, keywords = _arguments(call)
        if positional and positional[0].type == "list_splat":
            # ``router.register(*entry)`` in a loop over a list of
            # (prefix, viewset, basename) tuples: each tuple registers.
            found = []
            for entry_file, entry in self._spread(file, call, positional[0]):
                found.extend(
                    self._registered_routes(
                        entry_file,
                        entry,
                        [c for c in entry.named_children if c.type != "comment"],
                        {},
                        trailing,
                    )
                )
            return found
        return self._registered_routes(file, call, positional, keywords, trailing)

    def _spread(self, file, call, splat):
        """(file, tuple) of each entry the loop variable spread into
        ``call`` (``*entry``) takes: the loop walks a list a module binds
        at its top level (``for entry in urls.api_urlpatterns``, or a name
        bound to that), and the module is a repository module or one
        imported by a computed name (``import_module(f"{app}.urls")``),
        which may be any repository module whose dotted name fits."""
        name = splat.named_children[0] if splat.named_children else None
        if name is None or name.type != "identifier":
            return []
        content, _ = self.sources[file]
        iterable = _loop_iterable(call, text(name, content), content)
        if iterable is not None and iterable.type == "identifier":
            iterable = _bound_before(iterable, text(iterable, content), content)
        if iterable is None or iterable.type != "attribute":
            return []
        holder = iterable.child_by_field_name("object")
        attribute = text(iterable.child_by_field_name("attribute"), content)
        if holder is None or holder.type != "identifier":
            return []
        found = []
        for module in self._modules(file, holder):
            content, tree = self.sources[module]
            for value in _top_level_bindings(tree, attribute, content):
                if value.type == "list":
                    found.extend(
                        (module, element)
                        for element in value.named_children
                        if element.type == "tuple"
                    )
        return found

    def _modules(self, file, holder):
        """The repository modules the name ``holder`` stands for: the one
        the index resolves it to, else those an ``import_module`` call it
        is bound to may import."""
        content, _ = self.sources[file]
        sites = self.references.definition_sites(
            file, holder.start_point.row + 1, holder.start_point.column
        )
        modules = sorted(
            {site[0] for site in sites or () if site[0] != file} & set(self.sources)
        )
        if modules:
            return modules
        value = _bound_before(holder, text(holder, content), content)
        if value is None or value.type != "call":
            return []
        function = _name_node(value.child_by_field_name("function"))
        if function is None or not any(
            _IMPORT_MODULE.match(s) for s in _symbols(self.references, file, function)
        ):
            return []
        positional, _ = _arguments(value)
        if not positional:
            return []
        name = self._folder(file).evaluate(positional[0])
        if not name.replace(PLACEHOLDER, ""):
            return []
        fits = re.compile(
            r"[\w.]+".join(re.escape(part) for part in name.split(PLACEHOLDER))
        )
        return [m for m in sorted(self.sources) if _module_fits(m, fits)]

    def _registered_routes(self, file, call, positional, keywords, trailing):
        prefix_node = positional[0] if positional else keywords.get("prefix")
        viewset_node = positional[1] if len(positional) > 1 else keywords.get("viewset")
        line = call.start_point.row + 1
        prefix = self._literal(file, prefix_node)
        prefix = None if prefix is None else self.regex_path(prefix)
        if prefix is None:
            self.unread.append((file, line, "path_not_literal"))
            return []
        name = _name_node(viewset_node)
        site = None if name is None else self._site(file, name)
        viewset = None if site is None else self._class(site)
        if viewset is None:
            self.unread.append((file, line, "view_not_resolved"))
            return []
        actions = self._actions(viewset, 0)
        if actions is None:
            self.unread.append((file, line, "viewset_base_not_resolved"))
            return []
        methods, extra = actions
        class_declaration = viewset[2]
        prefix = prefix.strip("/")
        found = []
        for detail, mapping in _ROUTES:
            path = prefix + ("/{var}" if detail else "") + trailing
            by_handler = {}
            for http, action in mapping:
                if action in methods:
                    handler = methods[action] or class_declaration
                    by_handler.setdefault(handler.id, (handler, []))[1].append(http)
            for handler, verbs in by_handler.values():
                found.append((path, handler, call, tuple(verbs), file))
        for detail, url_path, verbs, handler in extra:
            handler = handler or class_declaration
            path = prefix + ("/{var}" if detail else "") + "/" + url_path + trailing
            found.append((path, handler, call, verbs, file))
        return found

    def _class(self, site):
        """(file, class node, declaration) of the repository class whose
        name is defined at ``site``."""
        file, line, column = site
        if file not in self.sources:
            return None
        key = (file, line, column)
        if key not in self.classes:
            content, tree = self.sources[file]
            found = None
            for node in _walk(tree.root_node):
                if node.type != "class_definition":
                    continue
                name = node.child_by_field_name("name")
                if (
                    name is not None
                    and name.start_point.row + 1 == line
                    and name.start_point.column == column
                ):
                    declarations = self.by_site.get(
                        (file, line, text(name, content)), ()
                    )
                    if len(declarations) == 1:
                        found = (file, node, declarations[0])
                    break
            self.classes[key] = found
        return self.classes[key]

    def _actions(self, viewset, depth):
        """({action: declaration or None}, [(detail, url path, methods,
        declaration)]) of a ViewSet class, or None when a base is not
        known. Methods of the class win over its bases', as in the MRO."""
        if depth > _DEPTH:
            return None
        file, node, _ = viewset
        content = self.sources[file][0]
        methods, extra = {}, []
        superclasses = node.child_by_field_name("superclasses")
        for base in superclasses.named_children if superclasses else ():
            if base.type in ("keyword_argument", "comment"):
                continue
            name = _base_name_node(base)
            if name is None:
                return None
            symbols = _symbols(self.references, file, name)
            if any(_OBJECT.match(s) for s in symbols):
                continue
            library = None
            for symbol in symbols:
                match = _LIBRARY_CLASS.match(symbol)
                if match and match.group(1) in _LIBRARY_ACTIONS:
                    library = _LIBRARY_ACTIONS[match.group(1)]
            if library is not None:
                for action in library:
                    methods.setdefault(action, None)
                continue
            site = self._site(file, name)
            parent = None if site is None else self._class(site)
            if parent is None:
                return None
            inherited = self._actions(parent, depth + 1)
            if inherited is None:
                return None
            for action, declaration in inherited[0].items():
                if methods.get(action) is None:
                    methods[action] = declaration
            extra.extend(inherited[1])
        body = node.child_by_field_name("body")
        own_extra = []
        for statement in body.named_children if body else ():
            decorators = []
            definition = statement
            if statement.type == "decorated_definition":
                decorators = [
                    c for c in statement.named_children if c.type == "decorator"
                ]
                definition = statement.child_by_field_name("definition")
            if definition is None or definition.type != "function_definition":
                continue
            name = definition.child_by_field_name("name")
            method = text(name, content)
            found = [
                d
                for d in self.by_line.get((file, name.start_point.row + 1), ())
                if d.symbol == method or d.symbol.endswith("." + method)
            ]
            declaration = found[0] if len(found) == 1 else None
            action = self._action(file, decorators, method)
            if action is not None:
                detail, url_path, verbs = action
                own_extra.append((detail, url_path, verbs, declaration))
            elif method in _ALL and declaration is not None:
                methods[method] = declaration
        overridden = {(d, p) for d, p, _, _ in own_extra}
        extra = [e for e in extra if (e[0], e[1]) not in overridden] + own_extra
        return methods, extra

    def view_actions(self, declaration, mapping):
        """{HTTP method: handler declaration, or None for the class} of a
        ViewSet given ``as_view({"get": "list", ...})``: DRF binds each
        HTTP method to the class's method named by the action. The method
        is the class's own or a repository base's, nearer first; an action
        only a DRF class defines is handled by the class. None when the
        class is not found."""
        view = self._view_class(declaration)
        if view is None:
            return None
        named = self._named_methods(view, 0)
        return {http: named.get(action) for http, action in mapping.items()}

    def _named_methods(self, view, depth):
        """{method name: declaration} of a class and its repository bases,
        the class's own first; bases outside the repository add none."""
        if depth > _DEPTH:
            return {}
        file, node, _ = view
        content = self.sources[file][0]
        named = {}
        body = node.child_by_field_name("body")
        for statement in body.named_children if body else ():
            definition = statement
            if statement.type == "decorated_definition":
                definition = statement.child_by_field_name("definition")
            if definition is None or definition.type != "function_definition":
                continue
            written = definition.child_by_field_name("name")
            method = text(written, content)
            found = [
                d
                for d in self.by_line.get((file, written.start_point.row + 1), ())
                if d.symbol == method or d.symbol.endswith("." + method)
            ]
            if len(found) == 1:
                named[method] = found[0]
        superclasses = node.child_by_field_name("superclasses")
        for base in superclasses.named_children if superclasses else ():
            if base.type in ("keyword_argument", "comment"):
                continue
            name = _base_name_node(base)
            site = None if name is None else self._site(file, name)
            parent = None if site is None else self._class(site)
            if parent is None:
                continue
            for method, found in self._named_methods(parent, depth + 1).items():
                named.setdefault(method, found)
        return named

    def _view_class(self, declaration):
        """The class node (as ``_class`` gives it) a view declaration
        names, or None."""
        file = declaration.file
        if file not in self.sources:
            return None
        content, tree = self.sources[file]
        name = declaration.symbol.rpartition(".")[2]
        for node in _walk(tree.root_node):
            if node.type != "class_definition":
                continue
            written = node.child_by_field_name("name")
            if written is not None and written.start_point.row + 1 == declaration.line:
                if text(written, content) != name:
                    return None
                return self._class(
                    (file, written.start_point.row + 1, written.start_point.column)
                )
        return None

    def view_methods(self, declaration):
        """{HTTP method: handler declaration, or None for the class} of a
        class-based view, or None when the class or one of its bases is not
        known. Methods named after an HTTP method handle it; DRF's generic
        views add their methods, handled by the class's action of that name;
        Django's generic views add theirs. Classes nearer the view win, as
        in the MRO."""
        view = self._view_class(declaration)
        if view is None:
            return None
        found = self._view_methods(view, 0)
        if found is None:
            return None
        verbs, actions, generic = found
        handlers = dict(verbs)
        for http, action in generic:
            # DRF's partial_update calls update with partial=True.
            handler = actions.get(action)
            if handler is None and action == "partial_update":
                handler = actions.get("update")
            handlers.setdefault(http, handler)
        return handlers

    def _view_methods(self, view, depth):
        """({HTTP method: declaration or None}, {action: declaration},
        ((HTTP method, action), ...)) of a view class, or None."""
        if depth > _DEPTH:
            return None
        file, node, _ = view
        content = self.sources[file][0]
        verbs, actions, generic = {}, {}, ()
        body = node.child_by_field_name("body")
        for statement in body.named_children if body else ():
            definition = statement
            if statement.type == "decorated_definition":
                definition = statement.child_by_field_name("definition")
            if definition is None or definition.type != "function_definition":
                continue
            written = definition.child_by_field_name("name")
            method = text(written, content)
            found = [
                d
                for d in self.by_line.get((file, written.start_point.row + 1), ())
                if d.symbol == method or d.symbol.endswith("." + method)
            ]
            if len(found) != 1:
                continue
            if method in _HTTP_METHODS:
                verbs[method.upper()] = found[0]
            else:
                actions[method] = found[0]
        superclasses = node.child_by_field_name("superclasses")
        for base in superclasses.named_children if superclasses else ():
            if base.type in ("keyword_argument", "comment"):
                continue
            name = _base_name_node(base)
            if name is None:
                return None
            symbols = _symbols(self.references, file, name)
            if any(_OBJECT.match(s) for s in symbols):
                continue
            library = None
            for symbol in symbols:
                match = _DRF_VIEW.match(symbol)
                if match and match.group(1) in _GENERIC_VIEWS:
                    library = ("drf", _GENERIC_VIEWS[match.group(1)])
                elif match and match.group(1) in _LIBRARY_ACTIONS:
                    library = ("drf", ())  # a mixin: actions, no handlers
                match = _DJANGO_VIEW.match(symbol)
                if match and match.group(1) in _DJANGO_VIEWS:
                    library = ("django", _DJANGO_VIEWS[match.group(1)])
            if library is not None:
                kind, given = library
                if kind == "drf":
                    generic = generic + tuple(
                        g for g in given if g[0] not in {h for h, _ in generic}
                    )
                else:
                    for http in given:
                        verbs.setdefault(http, None)
                continue
            site = self._site(file, name)
            parent = None if site is None else self._class(site)
            if parent is None:
                return None
            inherited = self._view_methods(parent, depth + 1)
            if inherited is None:
                return None
            for http, handler in inherited[0].items():
                if verbs.get(http) is None:
                    verbs[http] = handler
            for action, handler in inherited[1].items():
                actions.setdefault(action, handler)
            generic = generic + tuple(
                g for g in inherited[2] if g[0] not in {h for h, _ in generic}
            )
        return verbs, actions, generic

    def _action(self, file, decorators, method):
        """(detail, url path, methods) of an ``@action`` decorator."""
        for decorator in decorators:
            call = decorator.named_children[0] if decorator.named_children else None
            if call is None or call.type != "call":
                continue
            name = _name_node(call.child_by_field_name("function"))
            if name is None or not any(
                _ACTION.match(s) for s in _symbols(self.references, file, name)
            ):
                continue
            _, keywords = _arguments(call)
            detail = keywords.get("detail")
            if detail is None or detail.type not in ("true", "false"):
                return None
            url_path = keywords.get("url_path")
            path = method if url_path is None else self._literal(file, url_path)
            path = None if path is None else self.regex_path(path)
            verbs = ("GET",)
            given = keywords.get("methods")
            if given is not None:
                if given.type not in ("list", "tuple"):
                    return None
                values = [self._literal(file, v) for v in given.named_children]
                if not values or None in values:
                    return None
                verbs = tuple(sorted({v.upper() for v in values}))
            if path is None:
                return None
            return detail.type == "true", path.strip("/"), verbs
        return None
