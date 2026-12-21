"""HTTP routes and requests in Python, JavaScript/TypeScript and Go sources.

Servers: Flask and FastAPI route decorators, Express routes, and Go
``net/http``/gorilla ``HandleFunc``/``Handle``. Clients: Python ``requests``
and ``httpx`` module calls, their ``Session``/``Client`` objects and
``aiohttp`` sessions, Locust ``client``, JavaScript ``fetch``, ``axios``,
``request``, AngularJS ``$http``, Angular ``HttpClient`` and
``httpResource``, WebSocket and SockJS handshakes, and
Go ``net/http``. A framework or client object is recognised
through the file's own imports and bindings, or, for a Python route
decorator whose router another module defines, through the router the
scip-python index resolves the receiver name to; URLs are folded by
``folding.Folder``.
"""

from collections import Counter, defaultdict
import re

from deepthought.analysis.engine.reuse.file_facts import file_fact
from deepthought.core.definition_files import in_file
from deepthought.analysis.tools.tree_sitter.syntax import decorated_members, identifier
from deepthought.analysis.tools.tree_sitter.tree_memo import per_tree
from ..values.folding import (
    ALTERNATIVES,
    ITEMS,
    MISSING,
    Folder,
    alternatives,
    alternatives_fold,
    environment_from,
    lists_fold,
    environment_sources,
    text,
)
from ..contributions import client_methods, script_client_methods
from .script_replies import reply_payloads, request_payloads
from .http import ANY_METHOD, HTTP_METHODS, PLACEHOLDER, join_paths
from . import openapi_specs
from ..model import HttpRequest, HttpRoute, Unread
from ..values.script_constants import fold_through_calls, script_callee
from ..brokers.stomp_clients import stomp_names, value_kind

_VERBS = {m.lower(): m for m in HTTP_METHODS}
_PY_FRAMEWORKS = {
    ("flask", "Flask"): "flask",
    ("flask", "Blueprint"): "flask",
    ("fastapi", "FastAPI"): "fastapi",
    ("fastapi", "APIRouter"): "fastapi",
    # Quart and Sanic keep Flask's API: an app and Blueprints with a
    # url_prefix, route decorators (``route`` defaulting to GET, and one per
    # verb) and ``<name>`` path variables.
    ("quart", "Quart"): "quart",
    ("quart", "Blueprint"): "quart",
    ("sanic", "Sanic"): "sanic",
    ("sanic", "Blueprint"): "sanic",
    # aiohttp's server: an Application, and a RouteTableDef whose decorators
    # (``@routes.get(path)``) declare routes.
    ("aiohttp.web", "Application"): "aiohttp",
    ("aiohttp.web", "RouteTableDef"): "aiohttp",
    # Django Ninja: a NinjaAPI and its Routers, whose decorators
    # (``@router.get(path)``) declare routes; add_router(prefix, router)
    # mounts a Router, given or named by its dotted path.
    ("ninja", "NinjaAPI"): "ninja",
    ("ninja", "Router"): "ninja",
}
# aiohttp route registrations: ``app.router.add_get(path, handler)`` and
# the route definitions ``web.get(path, handler)`` given to
# ``app.add_routes([...])``; ``route`` takes the method first, ``view`` a
# class-based view of any method.
_AIOHTTP_ADD = {"add_" + verb: verb for verb in ("route", "view", *_VERBS)}
_AIOHTTP_DEFINITIONS = {
    f"aiohttp.web.{verb}": verb for verb in ("route", "view", *_VERBS)
}
# Frameworks that read routes, prefixes and path variables as Flask does.
_FLASK_STYLE = frozenset({"flask", "quart", "sanic"})
_PY_PREFIX = {"Blueprint": "url_prefix", "APIRouter": "prefix"}
# The classes of _PY_FRAMEWORKS by the scip-python symbols of their methods,
# for routers made by a subclass or a factory (``APIRouter =
# make_router_class(...)``) that the type checker still types as one.
_PY_TYPED_CLASSES = (
    (re.compile(r"`fastapi\.routing`/APIRouter#"), ("fastapi", "APIRouter")),
    (re.compile(r"`fastapi\.applications`/FastAPI#"), ("fastapi", "FastAPI")),
    (
        re.compile(r"`flask\.(?:sansio\.)?blueprints`/Blueprint#"),
        ("flask", "Blueprint"),
    ),
    (re.compile(r"`flask\.(?:sansio\.)?app`/Flask#"), ("flask", "Flask")),
)


def typed_python_routers(tree, content, symbols):
    """{name: (module, constructor) of _PY_FRAMEWORKS} for each name of the
    file whose attributes (``router.get``, ``router.include_router``) the
    scip-python index resolves, through ``symbols(line, column)``, to the
    methods of exactly one router class: the type checker's answer for a
    router whose constructor this reader does not know (a subclass, or a
    class a function returns)."""
    found = defaultdict(set)
    for node in _walk(tree.root_node):
        if node.type != "attribute":
            continue
        owner = node.child_by_field_name("object")
        name = node.child_by_field_name("attribute")
        if owner is None or name is None or owner.type != "identifier":
            continue
        for symbol in symbols(name.start_point.row + 1, name.start_point.column):
            for pattern, kind in _PY_TYPED_CLASSES:
                if pattern.search(symbol):
                    found[text(owner, content)].add(kind)
    return {name: kinds.pop() for name, kinds in found.items() if len(kinds) == 1}


_PY_CLIENTS = ("requests", "httpx")
# Client objects whose methods send requests: their client name, and the
# keyword that sets a base URL. httpx appends the request path to the base
# path; aiohttp joins it as a relative reference (RFC 3986).
_PY_SESSIONS = {
    "requests.Session": ("requests", None),
    "requests.sessions.Session": ("requests", None),
    "httpx.Client": ("httpx", "base_url"),
    "httpx.AsyncClient": ("httpx", "base_url"),
    "aiohttp.ClientSession": ("aiohttp", "base_url"),
}
_URL_SCHEME = re.compile(r"(?i)^[a-z][a-z0-9+.-]*://")
_GO_METHODS = {f"http.Method{m.capitalize()}": m for m in HTTP_METHODS}


def _string_list(folder, node):
    """Strings of a list/tuple/array literal, or None if any is not fixed."""
    if node is None or node.type not in ("list", "tuple", "array"):
        return None
    values = [folder.evaluate(c) for c in node.named_children]
    if any(PLACEHOLDER in v for v in values):
        return None
    return values


def _route_name(folder, node):
    """The name a route is registered under, when the code fixes it."""
    if node is None:
        return None
    value = folder.evaluate(node)
    if not value or PLACEHOLDER in value:
        return None
    return value


def _keyword_arguments(arguments, content):
    found, positional = {}, []
    for child in arguments.named_children:
        if child.type == "keyword_argument":
            found[text(child.child_by_field_name("name"), content)] = (
                child.child_by_field_name("value")
            )
        elif child.type not in ("comment",):
            positional.append(child)
    return found, positional


def written_name(node, content, called=False):
    """(line, UTF-8 byte column, name, start byte, end byte) of the name a
    handler or middleware
    argument is written as: ``create`` or the member of ``users.create``,
    and with ``called`` the function a call names (a middleware factory,
    ``auth("admin")``); None for anything else (a function written in
    place)."""
    if called and node.type == "call_expression":
        node = node.child_by_field_name("function")
    if node is not None and node.type == "member_expression":
        node = node.child_by_field_name("property")
    if node is None or node.type not in ("identifier", "property_identifier"):
        return None
    return (
        node.start_point.row + 1,
        node.start_point.column,
        text(node, content),
        node.start_byte,
        node.end_byte,
    )


class _Context:
    def __init__(
        self, tree, content, repository_id, file, definitions, language, externals=None
    ):
        self.root = tree.root_node
        self.content = content
        self.repository_id = repository_id
        self.file = file
        self.language = language
        self.folder = Folder(language, self.root, content, externals)
        self.calls_of = None
        self.python_router_of = None
        self.script_route_of = None
        self.script_router_value = None
        self.script_mount = None
        self.mounted_fields = None
        self.fastify_route_of = None
        # ``ts_rest.TsRest.routes(file, call)``: the routes a ts-rest
        # server's router(contract, implementation) call implements.
        self.ts_rest_routes = None
        self.route_object = None
        self.client_of = None
        self.script_base_of = None
        # Python and Express: {router name: full prefixes} of the file's
        # mounted routers.
        self.mounts = {}
        # What the apps and routers a router is mounted on run before its
        # routes (``_mount_middleware``), by router name.
        self.mount_middleware = {}
        # {(function, parameter): {(framework, prefixes)}} of the file.
        self.parameter_routers = {}
        # Python: {name: (module, constructor)} of routers the index types
        # (``typed_python_routers``).
        self.typed_routers = {}
        file_definitions = in_file(definitions, file)
        self.spans = {
            (d.line, d.column, d.end_line, d.end_column): d for d in file_definitions
        }
        self.enclosing = sorted(
            (
                ((d.line, d.column), (d.end_line, d.end_column), d.id)
                for d in file_definitions
            ),
            reverse=True,
        )
        self.by_name = {}
        for d in file_definitions:
            self.by_name.setdefault(d.symbol, []).append(d)
        self.routes, self.requests, self.unread = [], [], []
        self._ordinals = {}

    def make_id(self, kind, key):
        ordinal = self._ordinals.get((kind, key), 0)
        self._ordinals[(kind, key)] = ordinal + 1
        return identifier(self.repository_id, self.file, key, kind, ordinal)

    def caller(self, node):
        start = (node.start_point.row + 1, node.start_point.column)
        end = (node.end_point.row + 1, node.end_point.column)
        return next((i for s, e, i in self.enclosing if s <= start and end <= e), None)

    def definition_of(self, node):
        key = (
            node.start_point.row + 1,
            node.start_point.column,
            node.end_point.row + 1,
            node.end_point.column,
        )
        found = self.spans.get(key)
        return None if found is None else found.id

    def named_function(self, name):
        found = self.by_name.get(name, [])
        return found[0].id if len(found) == 1 else None

    def route(
        self,
        node,
        methods,
        path,
        framework,
        handler_id,
        base_unknown=False,
        payloads=(),
        receiver_indexed=False,
        middleware=(),
        handler_node=None,
        found_by=None,
        name=None,
    ):
        """``middleware`` holds the ids of declarations in the file and the
        (line, column, name) of names it does not declare (``written_name``);
        ``handler_node`` is the handler argument, whose written name is kept
        when ``handler_id`` is None."""
        line = node.start_point.row + 1
        if PLACEHOLDER in path:
            self.unread.append(Unread(self.file, line, "route", "path_not_literal"))
            return
        full = join_paths(path)
        if not payloads and handler_node is not None:
            # An inline handler reading its request body from the request
            # object, and sending its reply through the reply object, its
            # router library gives it.
            payloads = request_payloads(
                handler_node, framework, self.content
            ) + reply_payloads(handler_node, framework, self.content)
        site = (line, node.start_point.column, tuple(sorted(set(methods))), full)
        same = next(
            (
                i
                for i, r in enumerate(self.routes)
                if (r.line, r.column, r.methods, r.path) == site
                and r.handler_id == handler_id
                and r.base_unknown != bool(base_unknown)
            ),
            None,
        )
        if same is not None:
            # One registration read with several router prefixes, one of them
            # unknown (a router taken from options, else a new one): the
            # unknown base is matched as adding no segments, so the known
            # reading covers it and the endpoint keeps one node.
            if not base_unknown:
                del self.routes[same]
            else:
                return
        self.routes.append(
            HttpRoute(
                id=self.make_id("HttpRoute", f"{','.join(methods)} {full}"),
                file=self.file,
                line=line,
                column=node.start_point.column,
                end_line=node.end_point.row + 1,
                handler_id=handler_id,
                methods=tuple(sorted(set(methods))),
                path=full,
                framework=framework,
                base_unknown=base_unknown,
                # Every unknown base read here is text written before the
                # path (``_unknown_base``).
                base_written=base_unknown,
                payloads=tuple(payloads),
                receiver_indexed=receiver_indexed,
                found_by=found_by,
                middleware=tuple(m for m in middleware if isinstance(m, str)),
                handler_written=(
                    written_name(handler_node, self.content)
                    if handler_id is None and handler_node is not None
                    else None
                ),
                middleware_written=tuple(
                    m for m in middleware if not isinstance(m, str)
                ),
                registered_name=name,
            )
        )

    def request(
        self, node, method, url, client, argument_from=(), environment=(), choices=1
    ):
        line = node.start_point.row + 1
        self.requests.append(
            HttpRequest(
                id=self.make_id("HttpRequest", f"{client} {line}"),
                file=self.file,
                line=line,
                column=node.start_point.column,
                caller_id=self.caller(node),
                method=method,
                url=url,
                client=client,
                argument_from=tuple(argument_from),
                environment_from=environment_from(url, environment),
                alternatives=choices,
            )
        )

    def paths(self, node):
        """The texts a route's path argument ``node`` has: when it is built
        from parameters of the function around the registration, each text
        the calls of that function give (``self.calls_of``; a call leaving a
        parameter out gives its default), else its one text."""
        found = [
            value
            for value, _ in fold_through_calls(
                self.folder, lambda folder: folder.evaluate(node), self.calls_of
            )
        ]
        known = [value for value in found if PLACEHOLDER not in value]
        return known or found[:1]

    def request_folded(self, node, compute, client):
        """Add the requests ``compute(folder)`` gives as (method, URL). A
        request whose method or URL is built from parameters of the
        module-level function around the site takes, instead, each one that
        calls of the function give (``self.calls_of``)."""
        with alternatives_fold(), environment_sources() as environment:
            found = fold_through_calls(
                self.folder,
                compute,
                self.calls_of,
                lambda value: value[0] is None or PLACEHOLDER in value[1],
            )
        seen = set()
        made = []
        for (method, url), calls in found:
            # A URL that is one of several texts (a conditional, a variable
            # written in a branch) is a request for each.
            methods = alternatives(method) if method is not None else [None]
            for verb in methods:
                for each in alternatives(url):
                    # Texts differing only after ``?`` or ``#`` reach one
                    # resource.
                    resource = re.split(r"[?#]", each, maxsplit=1)[0]
                    if (verb, resource, tuple(calls)) in seen:
                        continue
                    seen.add((verb, resource, tuple(calls)))
                    made.append((verb, each, tuple(calls)))
        # How many texts the same calls give the site: each is one of them.
        given = Counter(calls for _, _, calls in made)
        for verb, each, calls in made:
            self.request(
                node, verb, each, client, calls, environment, choices=given[calls]
            )


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _unknown_base(path):
    """A route path that starts with unknown text (a base path variable).
    A path segment written right after it (``webPath + "api/users"``, the
    base ending with its own ``/``) starts the path, as a request's does
    (``http.request_target``)."""
    if path.startswith(PLACEHOLDER):
        rest = path.lstrip(PLACEHOLDER)
        if rest.startswith("/"):
            return rest, True
        if re.match(r"[A-Za-z0-9_]", rest):
            return "/" + rest, True
    return path, False


def _python_path(path, framework):
    """Flask ``<id>``/``<int:id>`` and FastAPI ``{rest:path}`` in route
    template form; a Flask ``<path:rest>`` converter matches several segments."""
    if framework in _FLASK_STYLE:
        # Flask's <path:rest>, Sanic's <rest:path>: several segments.
        path = re.sub(r"<path:[^>]*>|<[^>:]*:path>", "{*rest}", path)
        return re.sub(r"<[^>]*>", "{var}", path)
    if framework == "aiohttp":
        # aiohttp's {name:regex}: a variable.
        return re.sub(r"\{([^{}:]+):[^{}]+\}", r"{\1}", path)
    if framework == "ninja":
        # Django Ninja's {converter:name}; a path converter takes several
        # segments.
        path = re.sub(r"\{path:[^{}]*\}", "{*rest}", path)
        return re.sub(r"\{[^{}:]+:([^{}]+)\}", r"{\1}", path)
    return re.sub(r"\{[^{}:]*:path\}", "{*rest}", path)


def _aiohttp_route(context, kind, positional, keywords):
    """(methods, path node, handler node or None) of an aiohttp route
    registration of ``kind`` (a verb, ``route`` or ``view``); None, with an
    unread entry for a method that is not literal, when not readable."""
    if kind == "route":
        method_node = positional[0] if positional else keywords.get("method")
        path_node = positional[1] if len(positional) > 1 else keywords.get("path")
        handler = positional[2] if len(positional) > 2 else keywords.get("handler")
        if method_node is None or path_node is None:
            return None
        method = context.folder.evaluate(method_node).upper()
        if method == "*":
            methods = [ANY_METHOD]
        elif method in HTTP_METHODS:
            methods = [method]
        else:
            context.unread.append(
                Unread(
                    context.file,
                    method_node.start_point.row + 1,
                    "route",
                    "method_not_literal",
                )
            )
            return None
    else:
        path_node = positional[0] if positional else keywords.get("path")
        handler = positional[1] if len(positional) > 1 else keywords.get("handler")
        if path_node is None:
            return None
        methods = [ANY_METHOD] if kind == "view" else [_VERBS[kind]]
    return methods, path_node, handler


def _ts_rest_routes(context, implemented):
    """Routes of a ts-rest implementation (``ts_rest.TsRest.routes``), under
    each prefix its contract route is mounted at: each
    member handling a contract route, handled by the member's own
    declaration (the index defines ``key:`` members), the named function, or
    the declaration around it."""
    content = context.content
    for member, value, method, path, prefixes in implemented:
        key = (
            member
            if member.type == "shorthand_property_identifier"
            else member.child_by_field_name("key") or member.child_by_field_name("name")
        )
        handler = None
        if value.type in ("identifier", "shorthand_property_identifier"):
            handler = context.named_function(text(value, content))
        if handler is None and key is not None:
            handler = context.definition_of(key)
        for prefix in prefixes:
            context.route(
                member,
                [method],
                _express_path(prefix.rstrip("/") + path),
                "ts-rest",
                handler,
                receiver_indexed=True,
                handler_node=value,
            )


def _express_path(path):
    """Express ``:id`` (optionally ``:id?``, ``:id(\\d+)``, or Hono's
    ``:id{[0-9]+}``) as ``{id}``."""
    return re.sub(
        r"(?<=/):[A-Za-z0-9_]+(?:\([^)]*\)|\{(?:[^{}]|\{[^{}]*\})*\})?\??",
        "{var}",
        path,
    )


# -- Python -----------------------------------------------------------------


@file_fact
def _python_imports(root, content):
    """local name -> dotted origin, for import and from-import statements."""
    names = {}
    for node in _walk(root):
        if node.type == "import_statement":
            for child in node.named_children:
                if child.type == "dotted_name":
                    names[text(child, content).split(".")[0]] = text(
                        child, content
                    ).split(".")[0]
                elif child.type == "aliased_import":
                    names[text(child.child_by_field_name("alias"), content)] = text(
                        child.child_by_field_name("name"), content
                    )
        elif node.type == "import_from_statement":
            module = text(node.child_by_field_name("module_name"), content)
            # ``from . import x`` names ``.x``, not ``..x``.
            joint = "" if module.strip(".") == "" else "."
            for child in node.children_by_field_name("name"):
                if child.type == "dotted_name":
                    names[text(child, content)] = (
                        f"{module}{joint}{text(child, content)}"
                    )
                elif child.type == "aliased_import":
                    names[text(child.child_by_field_name("alias"), content)] = (
                        f"{module}{joint}"
                        f"{text(child.child_by_field_name('name'), content)}"
                    )
    return names


def _python_origin(function, imports, content):
    """The dotted origin a callee names through the file's imports."""
    written = text(function, content)
    head, _, rest = written.partition(".")
    origin = imports.get(head)
    if origin is None:
        return None
    return origin + ("." + rest if rest else "")


# The standard library's ways of listing a package's modules
# (``pkgutil.iter_modules(pkg.__path__)``: its direct modules;
# ``walk_packages``: those of its subpackages too) and of importing one by
# its dotted name.
_MODULE_LISTINGS = {"pkgutil.iter_modules": False, "pkgutil.walk_packages": True}
_MODULE_IMPORT = "importlib.import_module"


def _module_listing(call, imports, content):
    """(name of the package whose ``__path__`` a ``pkgutil`` listing call
    reads, whether it recurses), or None."""
    if call is None or call.type != "call":
        return None
    origin = _python_origin(call.child_by_field_name("function"), imports, content)
    if origin not in _MODULE_LISTINGS:
        return None
    _, positional = _keyword_arguments(call.child_by_field_name("arguments"), content)
    path = positional[0] if positional else None
    if (
        path is None
        or path.type != "attribute"
        or text(path.child_by_field_name("attribute"), content) != "__path__"
        or path.child_by_field_name("object").type != "identifier"
    ):
        return None
    return text(path.child_by_field_name("object"), content), _MODULE_LISTINGS[origin]


def _imports_listed_modules(loop, imports, content):
    """The ``pkgutil`` listing a for loop iterates, when its body imports
    the listed modules (``importlib.import_module``): (package name,
    recursive), or None."""
    listing = _module_listing(loop.child_by_field_name("right"), imports, content)
    if listing is None:
        return None
    for node in _walk(loop.child_by_field_name("body")):
        if (
            node.type == "call"
            and _python_origin(node.child_by_field_name("function"), imports, content)
            == _MODULE_IMPORT
        ):
            return listing
    return None


def python_module_lister(function, content, imports):
    """(index of the parameter, recursive) when a module-level function
    returns the modules of the package that parameter holds: it loops over
    ``pkgutil.iter_modules(param.__path__)`` (or ``walk_packages``),
    importing each listed module, and returns a value. None otherwise."""
    parameters = _python_parameters(function, content)
    listed, returns = None, False
    for node in _walk(function.child_by_field_name("body")):
        if node.type == "for_statement" and listed is None:
            listed = _imports_listed_modules(node, imports, content)
        elif node.type == "return_statement" and node.named_children:
            returns = True
    if listed is None or not returns or listed[0] not in parameters:
        return None
    return parameters.index(listed[0]), listed[1]


def python_module_listers(trees, found):
    """``lister(file, callee)`` for ``compose_python_prefixes``: the
    ``python_module_lister`` of the module-level function ``callee`` (a
    local name, else a dotted origin) names from ``file``. ``trees`` maps
    each Python file to (tree, content), ``found`` to its
    ``python_routers`` result."""
    files = set(trees)

    def lister(file, callee):
        module, _, name = callee.rpartition(".")
        target = file if not module else _python_module_file(file, module, files)
        if target not in trees:
            return None
        tree, content = trees[target]
        function = _module_functions(tree.root_node, content).get(name)
        if function is None:
            return None
        imports = found[target][2] if target in found else {}
        return python_module_lister(function, content, imports)

    return lister


def _looped_modules(name, at, content, imports, bound):
    """What a name used at ``at`` holds when a for loop around it binds it
    to each module of a package: ("package", package origin, recursive)
    when the loop lists the package itself and imports each module into
    the name; ("call", callee origin, argument origin) when the loop walks
    what a function returns for a package (``for m in load(pkg)``, or a
    name bound once to that call); None otherwise."""
    loop = at.parent
    while loop is not None and loop.type != "for_statement":
        loop = loop.parent
    while loop is not None:
        left = loop.child_by_field_name("left")
        if (
            left is not None
            and left.type == "identifier"
            and text(left, content) == name
        ):
            iterable = loop.child_by_field_name("right")
            if iterable is not None and iterable.type == "identifier":
                values = bound.get(text(iterable, content), [])
                iterable = values[0] if len(values) == 1 else None
            if iterable is None or iterable.type != "call":
                return None
            _, positional = _keyword_arguments(
                iterable.child_by_field_name("arguments"), content
            )
            callee = _python_origin(
                iterable.child_by_field_name("function"), imports, content
            )
            if (
                callee is None
                and iterable.child_by_field_name("function").type == "identifier"
            ):
                callee = text(iterable.child_by_field_name("function"), content)
            package = positional[0] if len(positional) == 1 else None
            if callee is None or package is None or package.type != "identifier":
                return None
            origin = imports.get(text(package, content))
            return None if origin is None else ("call", callee, origin)
        listing = _imports_listed_modules(loop, imports, content)
        if listing is not None and any(
            text(v, content).startswith(("importlib.", "import_module"))
            for v in bound.get(name, [])
            if v is not None
        ):
            origin = imports.get(listing[0])
            return None if origin is None else ("package", origin, listing[1])
        loop = loop.parent
        while loop is not None and loop.type != "for_statement":
            loop = loop.parent
    return None


# Mounting one router in another: (framework, keyword giving the prefix).
_PY_MOUNTS = {
    "include_router": ("fastapi", "prefix"),
    "register_blueprint": ("flask", "url_prefix"),
    # Sanic: app.blueprint(bp, url_prefix=...).
    "blueprint": ("sanic", "url_prefix"),
    # aiohttp: app.add_routes(route_table), app.add_subapp(prefix, subapp).
    "add_routes": ("aiohttp", None),
    "add_subapp": ("aiohttp", 0),
    # Django Ninja: api.add_router(prefix, router).
    "add_router": ("ninja", 0),
}


def python_routers(tree, content, typed=None):
    """Routers of one Python file and the routers it mounts, for composing
    route prefixes across files (``compose_python_prefixes``).

    Returns (routers, mounts, imports). ``routers`` maps each name bound
    exactly once in the file to a Flask/FastAPI application, ``Blueprint``
    or ``APIRouter`` to (framework, its own prefix). ``mounts`` lists
    (parent name, child, prefix or None) for each
    ``parent.include_router(child, prefix=...)`` and
    ``parent.register_blueprint(child, url_prefix=...)`` whose parent is a
    name and whose child is a name or ``name.attribute``; the child is the
    dotted origin through the file's imports, or the local name. A child
    ``module.attribute`` whose ``module`` a for loop binds to each module of
    a package is a tuple (``_looped_modules``, then the attribute), which
    ``compose_python_prefixes`` expands to each module's attribute. ``imports``
    maps the file's imported names to their origins. ``typed``
    (``typed_python_routers``) gives the class of a router whose
    constructor is not one of _PY_FRAMEWORKS."""
    root = tree.root_node
    folder = Folder("python", root, content)
    imports = _python_imports(root, content)
    bound, routers, mounts = {}, {}, []
    for node in _walk(root):
        if node.type == "assignment":
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                bound.setdefault(text(left, content), []).append(
                    node.child_by_field_name("right")
                )
    for node in _walk(root):
        if node.type == "call":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if function is None or function.type != "attribute" or arguments is None:
                continue
            mount = _PY_MOUNTS.get(
                text(function.child_by_field_name("attribute"), content)
            )
            parent = function.child_by_field_name("object")
            if mount is None or parent.type != "identifier":
                continue
            keywords, positional = _keyword_arguments(arguments, content)
            child = (
                positional[0]
                if positional
                else keywords.get("router", keywords.get("blueprint"))
            )
            prefix = keywords.get(mount[1])
            if mount[1] == 0:
                # aiohttp's add_subapp(prefix, subapp).
                child = positional[1] if len(positional) > 1 else None
                prefix = positional[0] if positional else None
            if child is not None and child.type == "string" and mount[0] == "ninja":
                # A router named by its dotted path, which Django Ninja imports.
                dotted = folder.evaluate(child)
                if re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)+", dotted):
                    mounts.append(
                        (
                            text(parent, content),
                            dotted,
                            None if prefix is None else folder.evaluate(prefix),
                        )
                    )
                continue
            if child is None or child.type not in ("identifier", "attribute"):
                continue
            written = text(child, content)
            head, dot, rest = written.partition(".")
            if dot and head not in imports:
                looped = _looped_modules(head, node, content, imports, bound)
                if looped is not None and "." not in rest:
                    # Each module the loop walks mounts its own ``rest``.
                    mounts.append(
                        (
                            text(parent, content),
                            (*looped, rest),
                            None if prefix is None else folder.evaluate(prefix),
                        )
                    )
                continue
            origin = imports[head] + dot + rest if head in imports else written
            mounts.append(
                (
                    text(parent, content),
                    origin,
                    None if prefix is None else folder.evaluate(prefix),
                )
            )
    for name, values in bound.items():
        value = values[0]
        if len(values) != 1 or value is None or value.type != "call":
            continue
        origin = _python_origin(value.child_by_field_name("function"), imports, content)
        module, _, constructor = (origin or "").rpartition(".")
        if (module, constructor) not in _PY_FRAMEWORKS and typed and name in typed:
            module, constructor = typed[name]
        framework = _PY_FRAMEWORKS.get((module, constructor))
        if framework is None:
            continue
        keywords, _ = _keyword_arguments(
            value.child_by_field_name("arguments"), content
        )
        own = ""
        if _PY_PREFIX.get(constructor) in keywords:
            own = folder.evaluate(keywords[_PY_PREFIX[constructor]])
        if (module, constructor) == ("ninja", "NinjaAPI"):
            # Served under the Django URLconf path that includes api.urls,
            # which is not followed: the base is unknown.
            own = PLACEHOLDER
        routers[name] = (framework, own)
    return routers, mounts, imports


def _fastapi_payloads(function, keywords):
    """(direction, start, end, None) of what a FastAPI path operation
    writes for its payloads: each parameter of the handler ``function``
    (``request``, the parameter's span; which of them is the body is decided
    where the names resolve, ``python_payloads``) and its response, the
    decorator's ``response_model`` or else the return annotation."""
    found = []
    parameters = function.child_by_field_name("parameters")
    for parameter in [] if parameters is None else parameters.named_children:
        if parameter.type in ("typed_parameter", "typed_default_parameter"):
            found.append(("request", parameter.start_byte, parameter.end_byte, None))
    model = keywords.get("response_model")
    if model is None:
        model = function.child_by_field_name("return_type")
    if model is not None and model.type != "none":
        found.append(("response", model.start_byte, model.end_byte, None))
    return tuple(found)


def _python_module_file(file, module, files):
    """The analysed file a dotted ``module`` imported from ``file`` names:
    relative to the file's package for leading dots, else under the nearest
    enclosing directory that holds it."""
    dots = len(module) - len(module.lstrip("."))
    parts = [p for p in module[dots:].split(".") if p]
    directory = file.rpartition("/")[0]
    if dots:
        for _ in range(dots - 1):
            if not directory:
                return None
            directory = directory.rpartition("/")[0]
        bases = [directory]
    else:
        bases = []
        while True:
            bases.append(directory)
            if not directory:
                break
            directory = directory.rpartition("/")[0]
    for base in bases:
        path = "/".join(([base] if base else []) + parts)
        for candidate in (path + "/__init__.py", path + ".py"):
            if candidate in files:
                return candidate
    return None


_UNKNOWN_BASE = ("", "")


def _package_modules(file, package, files, recursive):
    """The dotted names of the modules of ``package`` (imported from
    ``file``) among ``files``, as ``pkgutil`` lists them: its direct
    modules and subpackages, or with ``recursive`` every module below."""
    init = _python_module_file(file, package, files)
    if init is None or not init.endswith("/__init__.py"):
        return []
    directory = init[: -len("/__init__.py")]
    names = set()
    for candidate in files:
        if not candidate.startswith(directory + "/") or not candidate.endswith(".py"):
            continue
        parts = candidate[len(directory) + 1 : -len(".py")].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
            if not parts:
                continue
        elif "__init__" in parts:
            continue
        if not recursive and len(parts) > 1:
            continue
        if (
            len(parts) > 1
            and directory + "/" + "/".join(parts[:-1]) + "/__init__.py" not in files
        ):
            continue  # not inside a package pkgutil walks
        names.add(package + "." + ".".join(parts))
    return sorted(names)


def compose_python_prefixes(found, lister=None):
    """Full route prefixes of mounted Python routers.

    ``found`` maps each Python file to its ``python_routers`` result;
    ``lister(file, callee)`` tells whether a function a file calls returns
    the modules of the package given to it (``python_module_lister``), for
    routers mounted in a loop over those modules. Returns
    {(file, router name): sorted full prefixes} for each router mounted in
    another: FastAPI joins the parent's prefix, the ``include_router`` prefix
    and the router's own; Flask joins the parent's prefix and the
    ``register_blueprint`` ``url_prefix``, which replaces the blueprint's own.
    A mount whose parent is not a known router counts as mounted at the root.
    Routers that are never mounted are left out, and keep their own prefix."""
    files = set(found)

    def resolve(file, origin, depth=0):
        """(file, name) of the router a child origin names, following one
        re-export per step."""
        if depth > 4:
            return None
        if "." not in origin.lstrip(".") and not origin.startswith("."):
            return (file, origin) if origin in found[file][0] else None
        dots = len(origin) - len(origin.lstrip("."))
        parts = origin[dots:].split(".")
        module, name = "." * dots + ".".join(parts[:-1]), parts[-1]
        target = _python_module_file(file, module, files)
        if target is None:
            return None
        routers, _, imports = found[target]
        if name in routers:
            return (target, name)
        if name in imports:
            return resolve(target, imports[name], depth + 1)
        return None

    def expand(file, origin):
        """The child origins a mount names: for a mount in a loop over a
        package's modules, the attribute of each of its modules."""
        if not isinstance(origin, tuple):
            return [origin]
        if origin[0] == "call":
            _, callee, package, attribute = origin
            listed = None if lister is None else lister(file, callee)
            if listed is None or listed[0] != 0:
                return []
            recursive = listed[1]
        else:
            _, package, recursive, attribute = origin
        return [
            f"{module}.{attribute}"
            for module in _package_modules(file, package, files, recursive)
        ]

    parents = {}
    for file, (routers, mounts, _) in found.items():
        for parent, written, prefix in mounts:
            for origin in expand(file, written):
                child = resolve(file, origin)
                if child is None:
                    continue
                framework = found[child[0]][0][child[1]][0]
                key = (file, parent) if parent in routers else None
                if key is None and framework == "ninja":
                    # A Ninja API this reader does not know (a subclass, a
                    # parameter) is served under a Django URL it does not follow.
                    key = _UNKNOWN_BASE
                parents.setdefault(child, []).append((key, framework, prefix))

    def full(key, active):
        own = found[key[0]][0][key[1]][1]
        if key not in parents or key in active:
            return {own}
        prefixes = set()
        for parent, framework, prefix in parents[key]:
            if parent is _UNKNOWN_BASE:
                outer = {PLACEHOLDER}
            else:
                outer = full(parent, active | {key}) if parent is not None else {""}
            if framework in _FLASK_STYLE:
                tail = own if prefix is None else prefix
            else:
                tail = (prefix or "") + own
            prefixes.update(o.rstrip("/") + tail for o in outer)
        return prefixes

    return {key: sorted(full(key, frozenset())) for key in parents}


def _python_parameters(function, content):
    """The names of a Python function's parameters, in order (``*args``,
    ``**kwargs`` and the bare ``*`` left out)."""
    names = []
    parameters = function.child_by_field_name("parameters")
    for parameter in parameters.named_children if parameters is not None else ():
        if parameter.type == "identifier":
            names.append(text(parameter, content))
        elif parameter.type in ("default_parameter", "typed_default_parameter"):
            names.append(text(parameter.child_by_field_name("name"), content))
        elif parameter.type == "typed_parameter":
            first = parameter.named_children[0] if parameter.named_children else None
            if first is not None and first.type == "identifier":
                names.append(text(first, content))
    return names


def _module_functions(root, content):
    """{name: function node} of the module-level functions of a file."""
    found = {}
    for node in root.named_children:
        if node.type == "decorated_definition":
            node = node.child_by_field_name("definition")
        if node is not None and node.type == "function_definition":
            found[text(node.child_by_field_name("name"), content)] = node
    return found


def _enclosing_function(node):
    """The module-level function around ``node``, or None."""
    current, function = node.parent, None
    while current is not None:
        if current.type == "function_definition":
            function = current
        elif current.type == "class_definition":
            function = None if current.parent is None else function
        current = current.parent
    if function is None:
        return None
    holder = function.parent
    if holder is not None and holder.type == "decorated_definition":
        holder = holder.parent
    return function if holder is not None and holder.type == "module" else None


def python_router_parameters(trees, found, routers, rounds=3):
    """The routers each parameter of a module-level function holds: those
    the calls of the function pass it (``setup_routes(app)`` with ``app =
    web.Application()``), in the function's module or one importing it,
    followed through ``rounds`` functions passing a parameter on.

    ``trees`` maps each Python file to (tree, content), ``found`` to its
    ``python_routers`` result, ``routers`` maps (file, name) to (framework,
    prefixes). Returns {(file, function, parameter): {(framework,
    prefixes)}}."""
    files = set(trees)
    functions = {
        file: _module_functions(tree.root_node, content)
        for file, (tree, content) in trees.items()
    }

    def callee(file, function, content):
        imports = found[file][2]
        written = text(function, content)
        if function.type == "identifier":
            if written in functions[file] and written not in imports:
                return file, written
            origin = imports.get(written)
            if origin is None or "." not in origin.lstrip("."):
                return None
            module, _, name = origin.rpartition(".")
        elif function.type == "attribute":
            head, _, name = written.rpartition(".")
            if "." in head or head not in imports:
                return None
            module = imports[head]
        else:
            return None
        target = _python_module_file(file, module, files)
        return (target, name) if target is not None else None

    def constructed(file, argument, content, folder):
        """(framework, prefixes) of a router the name is bound to in its own
        scope (``app = web.Application()`` in the calling function)."""
        bound = folder.binding(argument)
        if bound is None or bound[1] is None or bound[1].type != "call":
            return None
        value = bound[1]
        origin = _python_origin(
            value.child_by_field_name("function"), found[file][2], content
        )
        module, _, constructor = (origin or "").rpartition(".")
        framework = _PY_FRAMEWORKS.get((module, constructor))
        if framework is None:
            return None
        keywords, _ = _keyword_arguments(
            value.child_by_field_name("arguments"), content
        )
        own = ""
        if _PY_PREFIX.get(constructor) in keywords:
            own = folder.evaluate(keywords[_PY_PREFIX[constructor]])
        return framework, (own,)

    folders = {
        file: Folder("python", tree.root_node, content)
        for file, (tree, content) in trees.items()
    }
    held = {}
    for _ in range(rounds):
        before = {k: frozenset(v) for k, v in held.items()}
        for file, (tree, content) in trees.items():
            for call in _walk(tree.root_node):
                if call.type != "call":
                    continue
                target = callee(file, call.child_by_field_name("function"), content)
                if target is None or target[1] not in functions.get(target[0], {}):
                    continue
                names = _python_parameters(
                    functions[target[0]][target[1]], trees[target[0]][1]
                )
                keywords, positional = _keyword_arguments(
                    call.child_by_field_name("arguments"), content
                )
                given = [
                    (names[i], a) for i, a in enumerate(positional) if i < len(names)
                ] + [(k, a) for k, a in keywords.items() if k in names]
                for parameter, argument in given:
                    if argument.type != "identifier":
                        continue
                    name = text(argument, content)
                    values = set()
                    made = constructed(file, argument, content, folders[file])
                    if (file, name) in routers and made is not None:
                        # Bound once in the file: its mounts are known.
                        framework, prefixes = routers[(file, name)]
                        values.add((framework, tuple(prefixes)))
                    elif made is not None:
                        values.add(made)
                    else:
                        around = _enclosing_function(argument)
                        if around is not None:
                            values = held.get(
                                (
                                    file,
                                    text(around.child_by_field_name("name"), content),
                                    name,
                                ),
                                set(),
                            )
                    if values:
                        held.setdefault((*target, parameter), set()).update(values)
        if before == {k: frozenset(v) for k, v in held.items()}:
            break
    return held


def extract_python(context):
    content, root = context.content, context.root
    imports = _python_imports(root, content)

    def app_of(owner):
        """(framework, prefix) when ``owner`` names a Flask/FastAPI app or
        router bound once in its scope."""
        if owner.type != "identifier":
            return None
        found = context.folder.binding(owner)
        if found is None and context.parameter_routers:
            # A parameter holding the routers the calls of its function pass.
            around = _enclosing_function(owner)
            if around is not None:
                held = context.parameter_routers.get(
                    (
                        text(around.child_by_field_name("name"), content),
                        text(owner, content),
                    ),
                    (),
                )
                if len({framework for framework, _ in held}) == 1:
                    return (
                        next(iter(held))[0],
                        sorted({p for _, prefixes in held for p in prefixes}),
                    )
            return None
        if found is None or found[1].type != "call":
            return None
        value = found[1]
        origin = _python_origin(value.child_by_field_name("function"), imports, content)
        module, _, constructor = (origin or "").rpartition(".")
        typed = context.typed_routers.get(text(owner, content))
        if (module, constructor) not in _PY_FRAMEWORKS and typed is not None:
            module, constructor = typed
        framework = _PY_FRAMEWORKS.get((module, constructor))
        if framework is None:
            return None
        keywords, _ = _keyword_arguments(
            value.child_by_field_name("arguments"), content
        )
        mounted = context.mounts.get(text(owner, content))
        if mounted is not None:
            return framework, mounted
        prefix = ""
        if _PY_PREFIX.get(constructor) in keywords:
            prefix = context.folder.evaluate(keywords[_PY_PREFIX[constructor]])
        if (module, constructor) == ("ninja", "NinjaAPI"):
            # Served under the Django URL that includes api.urls.
            prefix = PLACEHOLDER
        return framework, [prefix]

    def session(value):
        """(client, base URL: "" for none, else text) when ``value`` makes a
        client object, else None."""
        if value is None or value.type != "call":
            return None
        origin = _python_origin(value.child_by_field_name("function"), imports, content)
        found = _PY_SESSIONS.get(origin or "")
        if found is None:
            return None
        client, keyword = found
        base = ""
        if keyword is not None:
            keywords, _ = _keyword_arguments(
                value.child_by_field_name("arguments"), content
            )
            if keyword in keywords:
                base = context.folder.evaluate(keywords[keyword])
        return client, base

    # self.NAME assigned exactly once in a class, to a client object.
    members = {}
    for node in _walk(root):
        if node.type != "assignment":
            continue
        left = node.child_by_field_name("left")
        if left is None or left.type != "attribute":
            continue
        written = text(left, content)
        if not written.startswith("self."):
            continue
        owner = node.parent
        while owner is not None and owner.type != "class_definition":
            owner = owner.parent
        if owner is not None:
            members.setdefault((owner.id, written), []).append(
                node.child_by_field_name("right")
            )

    def receiver(owner_node):
        """(client, base) of the client object ``owner_node`` names: a name
        bound once to one, the target of an enclosing ``with ... as name``,
        or ``self.NAME`` set once in the class to one; else None."""
        written = text(owner_node, content)
        if owner_node.type == "identifier":
            ancestor = owner_node.parent
            while ancestor is not None:
                if ancestor.type == "with_statement":
                    for item in _walk(ancestor):
                        value = item.child_by_field_name("value")
                        if (
                            item.type == "with_item"
                            and value is not None
                            and value.type == "as_pattern"
                        ):
                            alias = value.child_by_field_name("alias")
                            if alias is not None and text(alias, content) == written:
                                return session(value.named_children[0])
                if ancestor.type in ("function_definition", "class_definition"):
                    break
                ancestor = ancestor.parent
            found = context.folder.binding(owner_node)
            return session(found[1]) if found is not None else None
        if owner_node.type == "attribute" and written.startswith("self."):
            owner = owner_node.parent
            while owner is not None and owner.type != "class_definition":
                owner = owner.parent
            assigned = members.get((owner.id, written)) if owner else None
            if assigned and len(assigned) == 1:
                return session(assigned[0])
        return None

    def joined(client, base, url):
        """``url`` sent from a ``client`` object with base URL ``base``. An
        absolute URL, or a base that is not a literal absolute URL, leaves
        ``url`` as written."""
        if not _URL_SCHEME.match(base) or _URL_SCHEME.match(url):
            return url
        if client == "httpx":
            return base.rstrip("/") + "/" + url.lstrip("/") if url else base
        match = _URL_SCHEME.match(base)
        origin = base[: match.end()] + base[match.end() :].partition("/")[0]
        if url.startswith("/"):
            return origin + url
        return (
            base.rpartition("/")[0] + "/" + url
            if "/" in base[match.end() :]
            else origin + "/" + url
        )

    def aiohttp_route(node, kind, positional, keywords, prefixes):
        read = _aiohttp_route(context, kind, positional, keywords)
        if read is None:
            return
        methods, path_node, handler_node = read
        handler = None
        if handler_node is not None and handler_node.type == "identifier":
            handler = context.named_function(text(handler_node, content))
        for prefix in prefixes:
            for written in context.paths(path_node):
                path, base_unknown = _unknown_base(
                    _python_path(prefix + written, "aiohttp")
                )
                context.route(node, methods, path, "aiohttp", handler, base_unknown)

    def aiohttp_routes(node, verb, owner_node, keywords, positional):
        """Read ``app.router.add_*(...)`` and ``app.add_routes([...])`` of an
        aiohttp Application; whether the call was one."""
        if verb in _AIOHTTP_ADD and owner_node.type == "identifier":
            # router = app.router, then router.add_get(...)
            bound = context.folder.binding(owner_node)
            if bound is not None and bound[1] is not None:
                owner_node = bound[1]
        if (
            verb in _AIOHTTP_ADD
            and owner_node.type == "attribute"
            and text(owner_node.child_by_field_name("attribute"), content) == "router"
        ):
            app = app_of(owner_node.child_by_field_name("object"))
            if app is None or app[0] != "aiohttp":
                return False
            aiohttp_route(node, _AIOHTTP_ADD[verb], positional, keywords, app[1])
            return True
        if verb != "add_routes" or not positional or positional[0].type != "list":
            return False
        app = app_of(owner_node)
        if app is None or app[0] != "aiohttp":
            return False
        for item in positional[0].named_children:
            if item.type != "call":
                continue
            origin = _python_origin(
                item.child_by_field_name("function"), imports, content
            )
            kind = _AIOHTTP_DEFINITIONS.get(origin or "")
            if kind is None:
                continue
            given, listed = _keyword_arguments(
                item.child_by_field_name("arguments"), content
            )
            aiohttp_route(item, kind, listed, given, app[1])
        return True

    locust = any(origin.split(".")[0] == "locust" for origin in imports.values())
    for node in _walk(root):
        if node.type == "decorated_definition":
            definition = node.child_by_field_name("definition")
            handler = context.definition_of(definition)
            for decorator in node.named_children:
                if decorator.type != "decorator" or not decorator.named_children:
                    continue
                call = decorator.named_children[0]
                if call.type != "call":
                    continue
                function = call.child_by_field_name("function")
                if function.type != "attribute":
                    continue
                verb = text(function.child_by_field_name("attribute"), content)
                owner_node = function.child_by_field_name("object")
                app = app_of(owner_node)
                indexed = False
                if app is None and context.python_router_of is not None:
                    # A router another module defines, which the index
                    # resolves the name to (``from app.api import bp``).
                    app = context.python_router_of(context.file, owner_node)
                    indexed = app is not None
                if app is None:
                    continue
                framework, prefixes = app
                keywords, positional = _keyword_arguments(
                    call.child_by_field_name("arguments"), content
                )
                path_node = (
                    positional[0]
                    if positional
                    else keywords.get("path", keywords.get("rule"))
                )
                if framework == "aiohttp" and verb in ("route", "view"):
                    # @routes.route(method, path), @routes.view(path)
                    read = _aiohttp_route(context, verb, positional, keywords)
                    if read is None:
                        continue
                    methods, path_node, _ = read
                elif verb in _VERBS:
                    methods = [_VERBS[verb]]
                elif verb in ("route", "api_route"):
                    listed = keywords.get("methods")
                    if listed is None:
                        methods = ["GET"] if framework in _FLASK_STYLE else [ANY_METHOD]
                    else:
                        methods = _string_list(context.folder, listed)
                        if methods is None or any(
                            m.upper() not in HTTP_METHODS for m in methods
                        ):
                            context.unread.append(
                                Unread(
                                    context.file,
                                    call.start_point.row + 1,
                                    "route",
                                    "method_not_literal",
                                )
                            )
                            continue
                        methods = [m.upper() for m in methods]
                else:
                    continue
                payloads = (
                    _fastapi_payloads(definition, keywords)
                    if framework == "fastapi"
                    else ()
                )
                written = context.paths(path_node)
                route_name = _route_name(context.folder, keywords.get("name"))
                for prefix in prefixes:
                    for declared in written:
                        path = _python_path(prefix + declared, framework)
                        # A prefix the code does not fix (a setting) leaves
                        # the route, with its base marked unknown.
                        path, base_unknown = _unknown_base(path)
                        context.route(
                            call,
                            methods,
                            path,
                            framework,
                            handler,
                            base_unknown,
                            payloads=payloads,
                            receiver_indexed=indexed,
                            name=route_name,
                        )
        elif node.type == "call":
            function = node.child_by_field_name("function")
            if function.type != "attribute":
                continue
            verb = text(function.child_by_field_name("attribute"), content)
            owner_node = function.child_by_field_name("object")
            owner = text(owner_node, content)
            arguments = node.child_by_field_name("arguments")
            if arguments is None or arguments.type != "argument_list":
                continue
            keywords, positional = _keyword_arguments(arguments, content)
            if aiohttp_routes(node, verb, owner_node, keywords, positional):
                continue
            client, base = None, ""
            if imports.get(owner) in _PY_CLIENTS:
                client = imports[owner]
            elif (
                locust and owner.endswith(".client") and owner_node.type == "attribute"
            ):
                client = "locust"
            elif verb in _VERBS or verb == "request":
                found = receiver(owner_node)
                if found is not None:
                    client, base = found
                elif context.client_of is not None:
                    # A client object made elsewhere (a parameter, a fixture,
                    # an imported session) whose method the index resolves:
                    # its base URL is not known here.
                    client = context.client_of(
                        context.file, function.child_by_field_name("attribute")
                    )
            if client is None:
                continue
            method_node = None
            if verb in _VERBS:
                url_node = positional[0] if positional else keywords.get("url")
            elif verb == "request":
                method_node = positional[0] if positional else keywords.get("method")
                url_node = positional[1] if len(positional) > 1 else keywords.get("url")
            else:
                continue
            if url_node is None:
                continue

            def compute(folder, verb=verb, method_node=method_node, url_node=url_node):
                if verb in _VERBS:
                    method = _VERBS[verb]
                else:
                    method = folder.evaluate(method_node).upper()
                    method = method if method in HTTP_METHODS else None
                return method, joined(client, base, folder.evaluate(url_node))

            context.request_folded(node, compute, client)


# -- JavaScript / TypeScript ------------------------------------------------


def _method(folder, node, default="GET"):
    """The HTTP method a node names, ``default`` without one, None when it
    is not one fixed method."""
    if node is None:
        return default
    method = folder.evaluate(node).upper()
    return method if method in HTTP_METHODS else None


def _fetch_method(folder, method, default, init):
    """fetch's method: the options literal's ``method``, else the ``method``
    of the object the options fold to: a parameter given an object literal
    by the helper's caller (``fetch(url, options)``), or an object built
    from one through spreads and methods returning it
    (``fetch(url, {...options, signal})``,
    ``fetch(url, this.withHeaders(options))``); GET when it has none, None
    when a part of it is not known."""
    if method is not None or init is None:
        return _method(folder, method, default)
    given = folder.object_field(init, "method")
    if given is MISSING:
        return "GET"
    if not isinstance(given, str) or PLACEHOLDER in given:
        return None
    given = given.upper()
    return given if given in HTTP_METHODS else None


_ORVAL_HEADER = re.compile(rb"^ \* Generated by orval\b", re.MULTILINE)
_HEY_API_HEADER = re.compile(
    rb"^// This file is auto-generated by @hey-api/openapi-ts\b", re.MULTILINE
)


# ofetch's function as Nuxt and Nitro make it global (auto-imported), and
# the composables Nuxt builds on it; ofetch's own exports.
_OFETCH_GLOBALS = frozenset({"$fetch", "$fetch.raw", "useFetch", "useLazyFetch"})
_OFETCH_IMPORTS = frozenset({"ofetch.ofetch", "ofetch.$fetch"})


def _ofetch_url(folder, base, url):
    """``url`` under a literal ``baseURL`` option, as ofetch joins them."""
    if base is None or re.match(r"(?i)^[a-z][a-z0-9+.-]*://", url):
        return url
    prefix = folder.evaluate(base)
    if PLACEHOLDER in prefix:
        return PLACEHOLDER + "/" + url.lstrip("/")
    return prefix.rstrip("/") + "/" + url.lstrip("/") if url else prefix


def _browser_url(url):
    """A relative URL in browser code, read against the site root ("api/x"
    is "/api/x"): the page is assumed to be served at the root."""
    if url and url[0] not in "/" + PLACEHOLDER and not re.match(r"(?i)^[a-z]+:", url):
        return "/" + url
    return url


# Functions whose bodies run apart from the enclosing one.
_NESTED_FUNCTIONS = (
    "function_declaration",
    "function_expression",
    "function",
    "arrow_function",
    "method_definition",
    "class_declaration",
)


def _helper_function(folder, content, callee):
    """The function a call's callee names in this module: a function bound
    once to a name, or a method or function-valued property of an object
    literal bound once to a name (``request.safe``); None otherwise."""
    if callee is None:
        return None
    if callee.type == "identifier":
        bound = folder.binding(callee)
        value = bound[1] if bound is not None else None
        if bound is None:
            # A function declared once at the module's top level.
            name = text(callee, content)
            declared = [
                c
                for c in folder.root.named_children
                if (c.child_by_field_name("declaration") or c).type
                == "function_declaration"
                and text(
                    (c.child_by_field_name("declaration") or c).child_by_field_name(
                        "name"
                    ),
                    content,
                )
                == name
            ]
            if len(declared) == 1:
                value = declared[0].child_by_field_name("declaration") or declared[0]
        if value is not None and value.type in (
            "function_declaration",
            "arrow_function",
            "function_expression",
            "function",
        ):
            return value
        return None
    if callee.type != "member_expression":
        return None
    owner = callee.child_by_field_name("object")
    key = text(callee.child_by_field_name("property"), content)
    bound = folder.binding(owner) if owner.type == "identifier" else None
    literal = bound[1] if bound is not None else None
    while literal is not None and literal.type in (
        "as_expression",
        "satisfies_expression",
    ):
        literal = literal.named_children[0]
    if literal is None or literal.type != "object":
        return None
    for member in literal.named_children:
        if (
            member.type == "method_definition"
            and text(member.child_by_field_name("name"), content) == key
        ):
            return member
        if (
            member.type == "pair"
            and text(member.child_by_field_name("key"), content) == key
        ):
            value = member.child_by_field_name("value")
            if value is not None and value.type in (
                "arrow_function",
                "function_expression",
                "function",
            ):
                return value
    return None


def _handed_call(folder, content, callee, positional):
    """(function, arguments) a call of a module's helper amounts to when the
    helper's one call of a function-valued parameter passes it only the
    helper's own parameters (``safe(funcCall, url, data)`` calling
    ``funcCall(url, data)``): the function the call hands it, named
    (``axiosInstance.post``), and the call's arguments at those positions.
    None otherwise."""
    helper = _helper_function(folder, content, callee)
    if helper is None:
        return None
    listed = helper.child_by_field_name("parameters")
    names = []
    for parameter in listed.named_children if listed is not None else ():
        if parameter.type == "comment":
            continue
        pattern = parameter.child_by_field_name("pattern") or parameter
        names.append(text(pattern, content) if pattern.type == "identifier" else None)
    calls, stack = [], [helper.child_by_field_name("body")]
    while stack:
        current = stack.pop()
        if current is None:
            continue
        if current.type in _NESTED_FUNCTIONS:
            continue
        stack.extend(current.named_children)
        if current.type != "call_expression":
            continue
        called = script_callee(current)
        if called is not None and called.type == "identifier":
            name = text(called, content)
            if name in names and names.count(name) == 1:
                calls.append((current, names.index(name)))
    if len(calls) != 1:
        return None
    call, index = calls[0]
    if index >= len(positional) or positional[index].type not in (
        "member_expression",
        "identifier",
    ):
        return None
    given = call.child_by_field_name("arguments")
    arguments = []
    for argument in given.named_children if given is not None else ():
        if argument.type == "comment":
            continue
        name = text(argument, content) if argument.type == "identifier" else None
        if name is None or names.count(name) != 1:
            return None
        at = names.index(name)
        if at == index or at >= len(positional):
            return None
        arguments.append(positional[at])
    return positional[index], arguments


def _client_verb(module, verb):
    """The HTTP method of ``module.verb(url, ...)`` for an HTTP client module:
    superagent also names DELETE ``del``."""
    if module == "superagent" and verb == "del":
        return "DELETE"
    return _VERBS.get(verb)


def _computed_verb(value, module=None, router=False):
    """The HTTP methods (joined by ALTERNATIVES) a client or router method
    name chosen by a value names (``axios[method]``, with ``method`` folded
    to "post", or to "get" or "delete" in a loop over both); "all" is any
    method on a router. None when a part of the value is not known or names no HTTP
    method."""
    names = [
        name
        for each in alternatives(value)
        for name in (each.split(ITEMS) if isinstance(each, str) else [each])
    ]
    verbs = []
    for name in names:
        if not isinstance(name, str) or PLACEHOLDER in name:
            return None
        verb = ANY_METHOD if router and name == "all" else _client_verb(module, name)
        if verb is None:
            return None
        verbs.append(verb)
    return ALTERNATIVES.join(dict.fromkeys(verbs)) if verbs else None


def _method_name(folder, node):
    """The method names a computed member's index folds to: one text, or
    several (ALTERNATIVES or ITEMS) where it is a conditional or a loop's
    element (``for (const verb of ["get", "post"]) app[verb](...)``)."""
    with alternatives_fold(), lists_fold():
        value = folder.evaluate(node)
    return value if isinstance(value, str) else PLACEHOLDER


# A receiver whose named calls resolve to several router libraries.
_SEVERAL_ROUTERS = object()


def _receiver_key(context, owner):
    """What names the receiver ``owner`` of a method call: its binding's
    router key for a name; for a member chain, its text with the key of the
    name it starts from (``api.v1``), or, from ``this``, the class
    (``this.router``); None for any other receiver."""
    if owner.type == "identifier":
        return router_key(context.folder, owner, context.content)
    start = owner
    while start.type == "member_expression":
        start = start.child_by_field_name("object")
    written = text(owner, context.content)
    if start.type == "identifier":
        return (written, router_key(context.folder, start, context.content))
    if start.type == "this":
        cls = context.folder.enclosing_class(owner)
        return (written, cls.start_byte) if cls is not None else None
    return None


def _js_modules(root, content):
    """local name -> module, for require() bindings and import statements."""
    # Every reader of a script file asks for its modules: read them once.
    return dict(
        per_tree(
            content,
            ("js_modules", root.type, root.start_byte, root.end_byte),
            lambda: _read_js_modules(root, content),
        )
    )


def _read_js_modules(root, content):
    names = {}
    for node in _walk(root):
        if node.type == "variable_declarator":
            name, value = (
                node.child_by_field_name("name"),
                node.child_by_field_name("value"),
            )
            if (
                name is not None
                and name.type in ("identifier", "object_pattern")
                and value is not None
                and value.type == "call_expression"
                and text(value.child_by_field_name("function"), content) == "require"
            ):
                arguments = value.child_by_field_name("arguments").named_children
                if not arguments or arguments[0].type != "string":
                    continue
                module = text(arguments[0], content)[1:-1]
                if name.type == "identifier":
                    names[text(name, content)] = module
                    continue
                # const { Router, json: parse } = require('express')
                for item in name.named_children:
                    if item.type == "shorthand_property_identifier_pattern":
                        names[text(item, content)] = f"{module}.{text(item, content)}"
                    elif item.type == "pair_pattern":
                        key = item.child_by_field_name("key")
                        local = item.child_by_field_name("value")
                        if local is not None and local.type == "identifier":
                            names[text(local, content)] = (
                                f"{module}.{text(key, content)}"
                            )
        elif node.type == "import_statement":
            source = node.child_by_field_name("source")
            module = text(source, content)[1:-1] if source is not None else None
            for clause in node.named_children:
                if clause.type != "import_clause":
                    continue
                for item in clause.named_children:
                    if item.type == "identifier":
                        names[text(item, content)] = module
                    elif item.type == "namespace_import":
                        names[text(item.named_children[-1], content)] = module
                    elif item.type == "named_imports":
                        for spec in item.named_children:
                            # Comments may sit between the braces.
                            if spec.type != "import_specifier":
                                continue
                            alias = spec.child_by_field_name(
                                "alias"
                            ) or spec.child_by_field_name("name")
                            names[text(alias, content)] = (
                                f"{module}.{text(spec.child_by_field_name('name'), content)}"
                            )
    return names


def _js_object(node, content):
    """{key: value node} of an object literal; a shorthand property's value
    is its own node."""
    found = {}
    if node is None or node.type != "object":
        return found
    for pair in node.named_children:
        if pair.type == "pair":
            key = pair.child_by_field_name("key")
            name = text(key, content).strip("'\"")
            found[name] = pair.child_by_field_name("value")
        elif pair.type == "shorthand_property_identifier":
            # {topic} is {topic: topic}: the node folds as the name.
            found[text(pair, content)] = pair
    return found


# Global constructor -> (client, modules that export it under any local
# name); a name not imported is the browser's global.
_WEBSOCKET_CLIENTS = {
    "WebSocket": ("websocket", ("ws", "ws.WebSocket", "isomorphic-ws")),
    "SockJS": ("sockjs", ("sockjs-client",)),
    # Server-sent events: the browser's EventSource (a GET of the stream),
    # also from the eventsource package for Node and event-source-polyfill.
    "EventSource": (
        "eventsource",
        (
            "eventsource",
            "eventsource.EventSource",
            "event-source-polyfill.EventSourcePolyfill",
            "event-source-polyfill.NativeEventSource",
        ),
    ),
}
# fetchEventSource(url, init): a fetch whose init may set the method.
_FETCH_EVENT_SOURCE = "@microsoft/fetch-event-source.fetchEventSource"


def _websocket_client(node, modules, content):
    """The client a ``new WebSocket(url)``, ``new SockJS(url)`` (or
    ``SockJS(url)``, which SockJS allows) or ``new EventSource(url)`` opens,
    or None: the constructor is the global or imported from its module."""
    if node.type == "call_expression":
        constructor = node.child_by_field_name("function")
        if constructor is None or text(constructor, content) not in (
            "SockJS",
            *(n for n, m in modules.items() if m == "sockjs-client"),
        ):
            return None
    else:
        constructor = node.child_by_field_name("constructor")
    if constructor is None or constructor.type != "identifier":
        return None
    written = text(constructor, content)
    if written in modules:
        return next(
            (
                c
                for c, sources in _WEBSOCKET_CLIENTS.values()
                if modules[written] in sources
            ),
            None,
        )
    return _WEBSOCKET_CLIENTS.get(written, (None,))[0]


# A browser page load: assigning a URL to the page's location (or its
# href), or location.assign/replace(url) and window.open(url), makes the
# browser GET that URL, as a link followed does. Only the browser's own
# globals count: a root name the file imports or binds is something else.
_NAVIGATION_HOLDERS = frozenset(
    f"{root}{tail}"
    for root in ("location", "window.location", "document.location")
    for tail in ("", ".href")
)
_NAVIGATION_CALLS = frozenset(
    {"window.open"}
    | {
        f"{root}.{verb}"
        for root in ("location", "window.location", "document.location")
        for verb in ("assign", "replace")
    }
)


def _browser_global(node, modules, folder, content):
    """Whether the leftmost name of member expression ``node`` is a
    browser global: not imported, and bound nowhere in the file's scope."""
    while node is not None and node.type == "member_expression":
        node = node.child_by_field_name("object")
    if node is None or node.type != "identifier":
        return False
    return (
        text(node, content) not in modules
        and folder.binding(node) is None
        and folder.parameter(node) is None
    )


def _navigation_url(node, modules, folder, content):
    """The URL node a page load ``node`` goes to (``location.href = u``,
    ``window.open(u)``, ``location.assign(u)``), or None."""
    if node.type == "assignment_expression":
        target = node.child_by_field_name("left")
        if (
            target is not None
            and text(target, content) in _NAVIGATION_HOLDERS
            and _browser_global(target, modules, folder, content)
        ):
            return node.child_by_field_name("right")
        return None
    if node.type != "call_expression":
        return None
    function = node.child_by_field_name("function")
    if (
        function is None
        or function.type != "member_expression"
        or text(function, content) not in _NAVIGATION_CALLS
        or not _browser_global(function, modules, folder, content)
    ):
        return None
    arguments = node.child_by_field_name("arguments")
    positional = [
        c
        for c in (arguments.named_children if arguments is not None else ())
        if c.type != "comment"
    ]
    # window.open("") opens a blank page and loads nothing.
    if not positional or text(positional[0], content) in ('""', "''", "``"):
        return None
    return positional[0]


_ANGULAR_HTTP = "@angular/common/http"
_ANGULAR_VERBS = ("get", "post", "put", "delete", "patch", "head", "options")
_ANGULAR_RESOURCES = ("", "text", "blob", "arrayBuffer")


def _client_types(modules):
    """Local names a file's imports give Angular's ``HttpClient``."""
    return {n for n, m in modules.items() if m == _ANGULAR_HTTP + ".HttpClient"}


def _angular_client(context, receiver, modules):
    """``receiver`` is an Angular ``HttpClient``: ``this.NAME`` for a field
    set to ``inject(HttpClient)`` or typed ``HttpClient`` (declared in the
    class or a base class, in this file or another: ``_injected_member``),
    or a constructor parameter property typed ``HttpClient``; or a name
    bound once to
    ``inject(HttpClient)``. ``HttpClient`` and ``inject`` are imported from
    their Angular modules."""
    content, folder = context.content, context.folder
    types = _client_types(modules)
    injects = {n for n, m in modules.items() if m == "@angular/core.inject"}

    def injected(value):
        if value is None or value.type != "call_expression":
            return False
        function = value.child_by_field_name("function")
        arguments = value.child_by_field_name("arguments")
        found = [c for c in arguments.named_children if c.type != "comment"]
        return (
            function.type == "identifier"
            and text(function, content) in injects
            and len(found) == 1
            and found[0].type == "identifier"
            and text(found[0], content) in types
        )

    def typed(node, imported=None, written=content):
        names = types if imported is None else _client_types(imported)
        annotation = next(
            (c for c in node.named_children if c.type == "type_annotation"), None
        )
        return annotation is not None and any(
            c.type == "type_identifier" and text(c, written) in names
            for c in annotation.named_children
        )

    if receiver.type == "identifier":
        found = folder.binding(receiver)
        return bool(types) and found is not None and injected(found[1])
    if (
        receiver.type != "member_expression"
        or receiver.child_by_field_name("object").type != "this"
    ):
        return False
    member = folder.instance_member(receiver)
    if member is None:
        return _injected_member(context, receiver, typed)
    if not types:
        return False
    value = member.child_by_field_name("value")
    return injected(value) or (value is None and typed(member))


def _injected_member(context, receiver, typed):
    """``this.NAME`` declared once, typed ``HttpClient`` and without an
    initializer, in the enclosing class or a base class above it, in this
    file or another module (a field the base class's constructor fills).
    ``typed(node, modules, content)`` checks the declaration against the
    imports of the file declaring it."""
    content, folder = context.content, context.folder
    name = text(receiver.child_by_field_name("property"), content)
    cls, seen, file = folder.enclosing_class(receiver), set(), context.file
    modules = None
    while cls is not None and cls.id not in seen:
        seen.add(cls.id)
        fields, parameter = folder._fields(cls, name)
        if fields or parameter is not None:
            declared = fields if parameter is None else [*fields, parameter]
            return (
                len(declared) == 1
                and typed(declared[0], modules, folder.content)
                and declared[0].child_by_field_name("value") is None
            )
        base = folder._base_class(cls)
        if base is None and context.script_base_of is not None:
            found = context.script_base_of(file, cls)
            if found is not None:
                file, base, folder = found
                modules = _js_modules(folder.root, folder.content)
        cls = base
    return False


def _returned(function):
    """Expressions a function returns: an arrow's expression body, or the
    values of its own ``return`` statements."""
    body = function.child_by_field_name("body")
    if body is None:
        return []
    if body.type != "statement_block":
        return [body]
    found, stack = [], list(body.named_children)
    while stack:
        node = stack.pop()
        if node.type in (
            "arrow_function",
            "function_expression",
            "function_declaration",
            "class_declaration",
            "class",
        ):
            continue
        if node.type == "return_statement":
            found.extend(c for c in node.named_children if c.type != "comment")
            continue
        stack.extend(node.named_children)
    return found


def _stomp_handshake(context, node, modules, stomp):
    """The WebSocket handshake a STOMP client's options name: ``brokerURL``
    given to a ``@stomp/stompjs`` ``Client`` or ``RxStomp`` constructor or
    ``configure``, or the SockJS ``host`` given to an ng2-stomp-service
    ``configure``."""
    content = context.content
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return
    positional = [c for c in arguments.named_children if c.type != "comment"]
    if not positional or positional[0].type != "object":
        return
    if node.type == "new_expression":
        kind = value_kind(node, content, modules)
    elif node.type == "call_expression":
        function = node.child_by_field_name("function")
        if (
            function.type != "member_expression"
            or text(function.child_by_field_name("property"), content) != "configure"
        ):
            return
        kind = stomp.get(text(function.child_by_field_name("object"), content))
    else:
        return
    options = _js_object(positional[0], content)
    if kind in ("stompjs", "rx-stomp") and "brokerURL" in options:
        value, client = options["brokerURL"], "websocket"
    elif kind == "ng2-stomp-service" and "host" in options:
        value, client = options["host"], "sockjs"
    else:
        return
    context.request_folded(
        value, lambda f: ("GET", _browser_url(f.evaluate(value))), client
    )


def extract_angular(context, modules):
    """Requests of Angular's ``HttpClient`` (``get``/``post``/... and
    ``request(method, url)``) and ``httpResource`` (and its ``text``,
    ``blob`` and ``arrayBuffer`` forms): the URL is the first argument, or
    what the reactive function returns (a URL, or a request object's
    ``url`` and ``method``, by default GET)."""
    content = context.content
    resources = {n for n, m in modules.items() if m == _ANGULAR_HTTP + ".httpResource"}
    for node in _walk(context.root):
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if arguments is None or arguments.type != "arguments":
            continue
        positional = [c for c in arguments.named_children if c.type != "comment"]
        if not positional:
            continue
        written = text(function, content)
        owner, _, kind = written.partition(".")
        if owner in resources and kind in _ANGULAR_RESOURCES:
            if positional[0].type not in ("arrow_function", "function_expression"):
                continue
            for value in _returned(positional[0]):
                if (
                    value.type in ("undefined", "null")
                    or text(value, content) == "undefined"
                ):
                    continue
                method_node = None
                if value.type == "object":
                    options = _js_object(value, content)
                    if "url" not in options:
                        continue
                    method_node = options.get("method")
                    value = options["url"]
                context.request_folded(
                    node,
                    lambda f, m=method_node, u=value: (
                        _method(f, m),
                        _browser_url(f.evaluate(u)),
                    ),
                    "angular-http",
                )
            continue
        if function.type != "member_expression":
            continue
        verb = text(function.child_by_field_name("property"), content)
        if verb not in _ANGULAR_VERBS and verb != "request":
            continue
        if not _angular_client(
            context, function.child_by_field_name("object"), modules
        ):
            continue
        if verb == "request":
            if len(positional) < 2:
                continue  # request(HttpRequest)
            method_node, url_node, fixed = positional[0], positional[1], None
        else:
            method_node, url_node, fixed = None, positional[0], _VERBS[verb]
        context.request_folded(
            node,
            lambda f, m=method_node, u=url_node, x=fixed: (
                x or _method(f, m),
                _browser_url(f.evaluate(u)),
            ),
            "angular-http",
        )


def _express_router_value(value, modules, content):
    """Whether ``value`` makes an Express app or Router: ``express()``,
    ``express.Router()`` or an imported ``Router()``."""
    if value is None or value.type != "call_expression":
        return False
    callee = text(value.child_by_field_name("function"), content)
    head, _, rest = callee.partition(".")
    return modules.get(callee) in ("express", "express.Router") or (
        modules.get(head) == "express" and rest == "Router"
    )


def _router_middleware(node, content):
    """The router ``node`` exports as its middleware (koa-router's
    ``router.routes()``), else ``node``."""
    function = None if node is None else node.child_by_field_name("function")
    if (
        node is not None
        and node.type == "call_expression"
        and function is not None
        and function.type == "member_expression"
        and text(function.child_by_field_name("property"), content)
        in ("routes", "middleware")
    ):
        return function.child_by_field_name("object")
    return node


def router_key(folder, node, content):
    """The name an Express router bound to the identifier ``node`` goes by in
    ``express_routers``: its name at module level, else its name and the
    position of its binding, so that the routers each function or getter
    builds (``const router = express.Router()``) stay apart."""
    name = text(node, content)
    found = folder.binding(node)
    if found is None or folder.scope_of(found[0]) is folder.root:
        return name
    return f"{name}@{found[0].start_point.row + 1}:{found[0].start_point.column}"


def _returned_router(function, routers, folder, content):
    """The router key a function or getter returns (``return router``), when
    each of its own return statements returns the same router."""
    returned = set()
    stack = list(function.named_children)
    while stack:
        node = stack.pop()
        if node.type in _SCRIPT_FUNCTIONS:
            continue
        if node.type == "return_statement":
            value = next((c for c in node.named_children if c.type != "comment"), None)
            if value is None or value.type != "identifier":
                return None
            returned.add(router_key(folder, value, content))
            continue
        stack.extend(node.named_children)
    if len(returned) != 1:
        return None
    (key,) = returned
    return key if key in routers else None


_SCRIPT_FUNCTIONS = (
    "function_declaration",
    "function_expression",
    "arrow_function",
    "method_definition",
    "generator_function_declaration",
)


def express_routers(tree, content, is_router=None, is_mount=None, externals=None):
    """Express apps and routers of one script file, what it exports and the
    routers it mounts, for composing route prefixes across files
    (``compose_express_prefixes``).

    Returns (routers, exports, mounts, modules, members, factories, passes,
    parameters). ``routers`` is
    the set of names (``router_key``) bound exactly once to an Express app
    or Router; ``exports`` maps
    "default" (``module.exports = x``, ``export default x``) and each named
    export (``exports.n = x``, ``export const n = ...``) to the local name;
    ``mounts`` lists (parent name, prefixes, children) for each
    ``parent.use([path,] ...)``: the folded path (several for an array, ""
    for none) and each argument that may be a router, as ("local", name) or
    (module specifier, export name), or a member read
    (``this.controller.router``) as ("member", (line, column)) of its
    property, for the caller to resolve to its definition. ``modules`` is
    ``_js_modules``; ``members`` maps the (line, column) of the name of
    each function, method or getter that returns a router it builds to that
    router, and ``factories`` each export name of such a function (a
    default export may have no name) to it. ``passes`` lists (position of
    the called name, the module it is imported from or None, argument
    index, router key) of each identifier given to a call, and
    ``parameters`` maps the name position or export name of each function
    to the router keys of its parameters.
    ``is_router(value)``, when given, also counts a bound value the SCIP
    index resolves to a router constructor (``new Router()`` of
    koa-router, ``new Hono()``); ``is_mount(property node)`` a method other
    than ``use`` that mounts a router under a path (Hono's ``route``)."""
    root = tree.root_node
    modules = _js_modules(root, content)
    folder = Folder("javascript", root, content, externals)
    bound, exports, mounts, passes = {}, {}, [], []

    def child_of(node):
        if node.type == "identifier":
            name = text(node, content)
            if name in modules:
                return ("import", modules[name])
            return ("local", router_key(folder, node, content))
        if node.type == "member_expression":
            name = node.child_by_field_name("property")
            if name is None or name.type not in (
                "property_identifier",
                "private_property_identifier",
            ):
                return None
            return ("member", (name.start_point.row + 1, name.start_point.column))
        if _router_middleware(node, content) is not node:
            # koa-router mounts a router as its middleware: router.routes().
            return child_of(_router_middleware(node, content))
        if (
            node.type == "call_expression"
            and text(node.child_by_field_name("function"), content) == "require"
        ):
            arguments = node.child_by_field_name("arguments").named_children
            if arguments and arguments[0].type == "string":
                return ("import", text(arguments[0], content)[1:-1])
            return None
        if node.type == "call_expression":
            # A call of a function that builds and returns a router
            # (``app.use("/api", makeRouter(db))``): the router it returns,
            # found by the definition of the called name, or for an
            # imported name by the module's export (a default export may
            # be a function with no name).
            called = node.child_by_field_name("function")
            if called is not None and called.type == "member_expression":
                called = called.child_by_field_name("property")
            if called is not None and called.type in (
                "identifier",
                "property_identifier",
            ):
                at = (called.start_point.row + 1, called.start_point.column)
                if called.type == "identifier" and text(called, content) in modules:
                    return ("factory", (modules[text(called, content)], at))
                return ("member", at)
        return None

    for node in _walk(root):
        if node.type == "variable_declarator":
            name = node.child_by_field_name("name")
            if name is not None and name.type == "identifier":
                bound.setdefault(router_key(folder, name, content), []).append(
                    node.child_by_field_name("value")
                )
                ancestor = node.parent.parent if node.parent is not None else None
                if ancestor is not None and ancestor.type == "export_statement":
                    exports[text(name, content)] = text(name, content)
        elif node.type == "export_statement":
            value = _router_middleware(node.child_by_field_name("value"), content)
            if value is not None and value.type == "identifier":
                exports["default"] = text(value, content)
        elif node.type == "assignment_expression":
            left = text(node.child_by_field_name("left"), content)
            right = _router_middleware(node.child_by_field_name("right"), content)
            if right is None or right.type != "identifier":
                continue
            if left == "module.exports":
                exports["default"] = text(right, content)
            elif left.startswith(("module.exports.", "exports.")):
                exports[left.rpartition(".")[2]] = text(right, content)
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            _passed(function, arguments, folder, content, passes, modules)
            if (
                function is None
                or function.type != "member_expression"
                or arguments is None
                or (
                    text(function.child_by_field_name("property"), content) != "use"
                    and (
                        is_mount is None
                        or not is_mount(function.child_by_field_name("property"))
                    )
                )
            ):
                continue
            parent = function.child_by_field_name("object")
            base = ""
            if parent.type != "identifier":
                # An app made in place (``new Hono().basePath("/v1").route(...)``,
                # a chain of calls on it): mounted at the root under its
                # basePath.
                current = parent
                while current.type == "call_expression":
                    inner = current.child_by_field_name("function")
                    if inner is None or inner.type != "member_expression":
                        break
                    if (
                        text(inner.child_by_field_name("property"), content)
                        == "basePath"
                    ):
                        given = current.child_by_field_name("arguments")
                        if given is not None and given.named_children:
                            base = folder.evaluate(given.named_children[0]) + base
                    current = inner.child_by_field_name("object")
                if current.type != "new_expression" or not (
                    is_router is not None and is_router(current)
                ):
                    continue
            positional = [c for c in arguments.named_children if c.type != "comment"]
            if len(positional) == 1 and positional[0].type == "call_expression":
                # koa-mount: app.use(mount("/api", api)) mounts a Koa app or
                # middleware under a path, (mount(api)) at the root.
                called = positional[0].child_by_field_name("function")
                if (
                    called is not None
                    and called.type == "identifier"
                    and modules.get(text(called, content)) == "koa-mount"
                ):
                    given = positional[0].child_by_field_name("arguments")
                    positional = [
                        c for c in given.named_children if c.type != "comment"
                    ]
            if not positional:
                continue
            first = positional[0]
            if first.type in ("string", "template_string", "binary_expression") or (
                first.type in ("identifier", "member_expression")
                and folder.evaluate(first).startswith("/")
            ):
                prefixes, rest = [folder.evaluate(first)], positional[1:]
            elif first.type == "array":
                prefixes = [
                    folder.evaluate(c)
                    for c in first.named_children
                    if c.type != "comment"
                ]
                rest = positional[1:]
            else:
                prefixes, rest = [""], positional
            children = [c for c in (child_of(n) for n in rest) if c is not None]
            if children and prefixes:
                mounts.append(
                    (
                        router_key(folder, parent, content)
                        if parent.type == "identifier"
                        else "<in place>",
                        [base + p for p in prefixes],
                        children,
                        # Each argument, in order: (what child_of makes of
                        # it, the name it is written as), for the middleware
                        # the use applies; the line of the use; whether it
                        # has a path.
                        tuple(
                            (child_of(n), written_name(n, content, called=True))
                            for n in rest
                        ),
                        node.start_point.row + 1,
                        rest is not positional,
                    )
                )
    routers = {
        name
        for name, values in bound.items()
        if len(values) == 1
        and (
            _express_router_value(values[0], modules, content)
            or (
                is_router is not None and values[0] is not None and is_router(values[0])
            )
        )
    }
    members, factories, local_factories, parameters = {}, {}, {}, {}
    for node in _walk(root):
        exported = None
        if node.type == "variable_declarator":
            # const makeRouter = () => { ...; return router; }
            name = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            if (
                name is None
                or name.type != "identifier"
                or value is None
                or value.type not in ("arrow_function", "function_expression")
            ):
                continue
            function = value
            ancestor = node.parent.parent if node.parent is not None else None
            if ancestor is not None and ancestor.type == "export_statement":
                exported = text(name, content)
        elif node.type in ("method_definition", "function_declaration"):
            name = node.child_by_field_name("name")
            function = node
            if name is None:
                continue
            if node.parent is not None and node.parent.type == "export_statement":
                exported = (
                    "default"
                    if any(c.type == "default" for c in node.parent.children)
                    else text(name, content)
                )
        elif node.type == "export_statement":
            # export default () => { ...; return router; }
            name = None
            function = node.child_by_field_name("value")
            if function is None or function.type not in (
                "arrow_function",
                "function_expression",
            ):
                continue
            exported = "default"
        else:
            continue
        keys = _parameter_keys(function, folder, content)
        if name is not None:
            parameters[(name.start_point.row + 1, name.start_point.column)] = keys
        if exported is not None:
            parameters[exported] = keys
        body = function.child_by_field_name("body")
        if body is None or body.type != "statement_block":
            continue
        key = _returned_router(body, routers, folder, content)
        if key is None:
            continue
        if name is not None:
            members[(name.start_point.row + 1, name.start_point.column)] = key
            if folder.scope_of(name) is folder.root:
                local_factories[text(name, content)] = key
        if exported is not None:
            factories[exported] = key
    for export, local in exports.items():
        if local in local_factories:
            factories.setdefault(export, local_factories[local])
    return routers, exports, mounts, modules, members, factories, passes, parameters


def _passed(function, arguments, folder, content, passes, modules):
    """Append (position of the called name, the module it is imported
    from or None, argument index, router key) for each identifier a call
    passes (``registerRoutes(router)``), so that the callee's parameter can
    take the prefixes of what it is given."""
    if function is None or arguments is None:
        return
    if function.type == "member_expression":
        function = function.child_by_field_name("property")
    if function is None or function.type not in ("identifier", "property_identifier"):
        return
    at = (function.start_point.row + 1, function.start_point.column)
    module = (
        modules.get(text(function, content)) if function.type == "identifier" else None
    )
    positional = [c for c in arguments.named_children if c.type != "comment"]
    for index, argument in enumerate(positional):
        if argument.type == "identifier":
            passes.append((at, module, index, router_key(folder, argument, content)))


def _parameter_keys(function, folder, content):
    """The router key of each formal parameter of a function bound to a
    plain name (None for a pattern or a rest parameter)."""
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        single = function.child_by_field_name("parameter")
        return [router_key(folder, single, content)] if single is not None else []
    keys = []
    for parameter in parameters.named_children:
        if parameter.type == "comment":
            continue
        if parameter.type in ("required_parameter", "optional_parameter"):
            parameter = parameter.child_by_field_name("pattern")
        keys.append(
            router_key(folder, parameter, content)
            if parameter is not None and parameter.type == "identifier"
            else None
        )
    return keys


def script_reexports(tree, content):
    """({exported name: (module specifier, its name)}, [specifiers of
    ``export *``]) of the names a script module re-exports from others
    (``export { default } from './documents'``, ``export { a as b } from
    './m'``, ``export * from './m'``)."""
    named, stars = {}, []
    for node in tree.root_node.named_children:
        source = (
            node.child_by_field_name("source")
            if node.type == "export_statement"
            else None
        )
        if source is None:
            continue
        module = text(source, content)[1:-1]
        clause = next(
            (c for c in node.named_children if c.type == "export_clause"), None
        )
        if clause is None:
            if not any(c.type == "namespace_export" for c in node.children):
                stars.append(module)
            continue
        for spec in clause.named_children:
            if spec.type != "export_specifier":
                continue
            name = text(spec.child_by_field_name("name"), content)
            alias = spec.child_by_field_name("alias")
            named[text(alias, content) if alias else name] = (module, name)
    return named, stars


def compose_express_prefixes(
    found, resolve, define=None, reexports=None, middleware=None
):
    """Full prefixes of Express routers mounted with ``use``.

    ``found`` maps each script file to its ``express_routers`` result and
    ``resolve(file, specifier)`` gives the file a module specifier names, or
    None. Returns {(file, router name): sorted full prefixes}: the parent's
    prefixes joined with each mount path. A mount on a name that is not a
    known router counts as mounted at the root; routers never mounted are
    left out. ``define(file, line, column)``, when given, gives the
    (file, line, column) definitions of a mounted member
    (``this.controller.router``): a getter or method returning a router it
    builds is that router. A call of an imported function is followed to
    the module's export first. A router given to a function
    (``registerRoutes(router)``) is mounted at the router's prefixes as the
    function's parameter. ``reexports`` ({file: ``script_reexports``})
    follows a name a module re-exports from another to the module that
    declares it. ``middleware``, when given, is filled with
    ``_mount_middleware``: what runs before each mounted router's routes."""

    def declared(other, export, depth=0):
        """(file, export name) of the module that declares the ``export``
        of ``other``, through re-exports; None when none of ``found``."""
        if depth > 4 or other is None:
            return None
        if other in found and export in found[other][1]:
            return other, export
        named, stars = (reexports or {}).get(other, ({}, []))
        if export in named:
            module, name = named[export]
            return declared(resolve(other, module), name, depth + 1)
        if export != "default":
            for module in stars:
                hit = declared(resolve(other, module), export, depth + 1)
                if hit is not None:
                    return hit
        return None

    def exported(file, module):
        """(file, export name) a module specifier imported in ``file``
        names, or None."""
        export = "default"
        if resolve(file, module) is None and "." in module.rpartition("/")[2]:
            module, _, export = module.rpartition(".")
        other = resolve(file, module)
        return (other, export) if other in found else None

    def target(file, kind, value, depth=0):
        if depth > 4:
            return None
        routers, exports, _, modules, *_ = found[file]
        if kind == "factory":
            # A call of an imported function: the router the module's
            # export returns, else the one its definition returns.
            module, at = value
            named = exported(file, module)
            if named is not None and named[1] in found[named[0]][5]:
                return (named[0], found[named[0]][5][named[1]])
            return target(file, "member", at, depth + 1)
        if kind == "member":
            for other, line, column in (define and define(file, *value)) or ():
                if other in found and (line, column) in found[other][4]:
                    return (other, found[other][4][(line, column)])
            return None
        if kind == "local":
            if value in routers or value in holders[file]:
                return (file, value)
            if value in exports:
                return target(file, "local", exports[value], depth + 1)
            if value in modules:
                return target(file, "import", modules[value], depth + 1)
            return None
        module, export = value, "default"
        if resolve(file, module) is None and "." in module.rpartition("/")[2]:
            module, _, export = module.rpartition(".")
        hit = declared(resolve(file, module), export)
        if hit is None:
            return None
        other, export = hit
        name = found[other][1].get(export)
        return target(other, "local", name, depth + 1) if name else None

    # A name that mounts routers (a Koa or Express app, ``app.use(router)``)
    # holds them: mounting it under a path prefixes every route it holds.
    holders = {
        file: {parent for parent, *_ in facts[2]} for file, facts in found.items()
    }
    parents = {}
    for file, (routers, _, mounts, *_) in found.items():
        for parent, prefixes, children, *_ in mounts:
            for kind, value in children:
                child = target(file, kind, value)
                if child is None:
                    continue
                key = (
                    (file, parent)
                    if parent in routers or parent in holders[file]
                    else None
                )
                parents.setdefault(child, []).append((key, prefixes))
    # A router passed to a function (``registerRoutes(router)``) is the
    # function's parameter there: the routes it adds on the parameter are
    # mounted where the router is.
    # Only what is a router, or a parameter given one, is followed: a
    # parameter given one passes it on in turn.
    passed = []
    for file, facts in found.items():
        for at, module, index, given in facts[6]:
            named = exported(file, module) if module is not None else None
            if named is not None:
                callees = [(named[0], named[1])]
            else:
                callees = [
                    (other, (line, column))
                    for other, line, column in (define and define(file, *at)) or ()
                    if other in found
                ]
            for other, key in callees:
                keys = found[other][7].get(key)
                if keys is None or index >= len(keys) or keys[index] is None:
                    continue
                passed.append(((file, given), (other, keys[index])))
    routing = {(file, name) for file, facts in found.items() for name in facts[0]}
    routing |= {(file, name) for file, names in holders.items() for name in names}
    routing |= set(parents)
    added = set()
    while True:
        new = [
            edge
            for edge in passed
            if edge not in added and edge[0] in routing | {e[1] for e in added}
        ]
        if not new:
            break
        added.update(new)
    for given, parameter in sorted(added):
        parents.setdefault(parameter, []).append((given, [""]))

    done = {}

    def full(key, active):
        if key in done:
            return done[key]
        if key not in parents or key in active:
            return {""}
        found_prefixes = set()
        for parent, prefixes in parents[key]:
            outer = full(parent, active | {key}) if parent is not None else {""}
            for o in outer:
                for prefix in prefixes:
                    found_prefixes.add((o + prefix).rstrip("/"))
        done[key] = found_prefixes
        return found_prefixes

    if middleware is not None:
        middleware.update(_mount_middleware(found, target, holders, parents))
    return {key: sorted(full(key, frozenset())) for key in parents}


def _under(path, pattern):
    """Whether a route or mount ``path`` is at or below the path a use
    applies to (``/admin``, ``/admin/*``, ``/admin/(.*)``): a whole-segment
    prefix of it."""
    base = re.split(r"[*(:]", pattern, maxsplit=1)[0].rstrip("/")
    return not base or path == base or path.startswith(base + "/")


def _mount_middleware(found, target, holders, parents):
    """{(file, router name): middleware written names} the apps and routers
    a router is mounted on run before its routes: the arguments ahead of it
    in the ``use`` call that mounts it (``app.use("/api", auth, router)``),
    and the uses of the same parent written before that call which mount no
    router, with no path or a path the mount is under
    (``app.use(auth)``, ``app.use("/api", auth)``), through every parent
    above. Each written name carries its file: (line, column, name, start,
    end, file)."""
    edges = defaultdict(list)
    for file, (routers, _, mounts, *_) in found.items():
        uses = defaultdict(list)
        for parent, prefixes, _, given, line, with_path in mounts:
            if all(spec is None or target(file, *spec) is None for spec, _ in given):
                uses[parent].append(
                    (
                        line,
                        prefixes if with_path else [""],
                        [(*w, file) for _, w in given if w is not None],
                    )
                )
        for parent, prefixes, _, given, line, _ in mounts:
            before = []
            for spec, written in given:
                child = target(file, *spec) if spec is not None else None
                if child is None:
                    if written is not None:
                        before.append((*written, file))
                    continue
                applied = [
                    w
                    for at, patterns, names in uses.get(parent, ())
                    if at < line
                    and any(_under(p, q) for p in prefixes for q in patterns)
                    for w in names
                ]
                key = (
                    (file, parent)
                    if parent in routers or parent in holders[file]
                    else None
                )
                edges[child].append((key, tuple(applied + before)))
    done = {}

    def run_before(key, active):
        if key in done:
            return done[key]
        if key not in edges or key in active:
            return ()
        names = []
        for parent, own in edges[key]:
            outer = run_before(parent, active | {key}) if parent is not None else ()
            for name in (*outer, *own):
                if name not in names:
                    names.append(name)
        done[key] = tuple(names)
        return done[key]

    return {key: names for key in parents if (names := run_before(key, frozenset()))}


class OpenapiFetchBase(str):
    """The base URL of an openapi-fetch client, as ``axios_base`` gives it
    for a ``createClient(config)`` call."""


# The modules openapi-fetch's createClient is imported from: the default
# export or the named one.
_OPENAPI_FETCH = (
    "openapi-fetch",
    "openapi-fetch.default",
    "openapi-fetch.createClient",
)
# openapi-fetch's client methods, one per HTTP method, named in upper case.
_OPENAPI_FETCH_VERBS = frozenset(HTTP_METHODS)


def _client_base(value, folder, content, key):
    """The base URL a client factory call's first argument gives under
    ``key``: "" without one, PLACEHOLDER when the config is not an object
    literal or spreads another object."""
    arguments = value.child_by_field_name("arguments")
    positional = [
        c
        for c in (arguments.named_children if arguments is not None else ())
        if c.type != "comment"
    ]
    if not positional:
        return ""
    config = positional[0]
    if config.type != "object" or any(
        c.type == "spread_element" for c in config.named_children
    ):
        return PLACEHOLDER
    base = _js_object(config, content).get(key)
    return "" if base is None else folder.evaluate(base)


def openapi_fetch_url(base, path):
    """The URL an openapi-fetch client sends ``path`` to: the path, with
    each ``{parameter}`` filled in at run time, appended to the base URL
    without its trailing slashes."""
    return base.rstrip("/") + re.sub(r"\{[^{}/]+\}", PLACEHOLDER, path)


_TS_WRAPPERS = (
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
)


def axios_base(value, modules, folder, content):
    """The base URL ("" for none, PLACEHOLDER-bearing text when not fixed)
    of the axios instance an ``axios.create(config)`` call ``value`` makes,
    or, as an OpenapiFetchBase, of the openapi-fetch client a
    ``createClient(config)`` call makes; else None. A config that is not an
    object literal, or that spreads another object, has an unknown base
    URL."""
    # TypeScript's assertions (``axios.create(...) as Client``) have the
    # value of their expression, and a name bound once holds its value.
    for _ in range(4):
        while value is not None and value.type in _TS_WRAPPERS and value.named_children:
            value = value.named_children[0]
        if value is None or value.type != "identifier":
            break
        binding = folder.binding(value)
        value = binding[1] if binding is not None else None
    if value is None or value.type != "call_expression":
        return None
    callee = value.child_by_field_name("function")
    if callee is not None and callee.type == "identifier":
        if modules.get(text(callee, content)) in _OPENAPI_FETCH:
            return OpenapiFetchBase(_client_base(value, folder, content, "baseUrl"))
        return None
    if callee is None or callee.type != "member_expression":
        return None
    owner = text(callee.child_by_field_name("object"), content)
    if text(callee.child_by_field_name("property"), content) != "create":
        return None
    owner = owner[: -len(".default")] if owner.endswith(".default") else owner
    if modules.get(owner) != "axios":
        return None
    # A base that is one of several texts (the environments a dotenv file
    # and the code's own fallback give) is each of them (``axios_url``).
    with alternatives_fold():
        return _client_base(value, folder, content, "baseURL")


def axios_url(base, url):
    """``url`` sent from an axios instance with base URL ``base``, as axios
    joins them: an absolute or protocol-relative URL ignores the base,
    otherwise the two are joined with one slash. A protocol-relative result
    is read as http. A base or URL that is one of several texts gives
    each joined URL."""
    if ALTERNATIVES in base or ALTERNATIVES in url:
        return ALTERNATIVES.join(
            dict.fromkeys(
                axios_url(b, u) for b in alternatives(base) for u in alternatives(url)
            )
        )
    if base and not re.match(r"(?i)^([a-z][a-z0-9+.-]*:)?//", url):
        url = base.rstrip("/") + "/" + url.lstrip("/") if url else base
    return "http:" + url if url.startswith("//") else url


def axios_exports(tree, content, language, externals=None):
    """{exported name, "default" for the default export: base URL} of the
    axios instances an ES module exports: ``export default NAME`` or
    ``export { NAME as x }`` of a name bound once, ``export const NAME =``,
    and ``export default`` of the ``axios.create(...)`` call itself."""
    root = tree.root_node
    modules = _js_modules(root, content)
    if "axios" not in modules.values() and not set(_OPENAPI_FETCH) & set(
        modules.values()
    ):
        return {}
    folder = Folder(language, root, content, externals)
    found = {}

    def bound(name_node):
        binding = folder.binding(name_node)
        return (
            axios_base(binding[1], modules, folder, content)
            if binding is not None
            else None
        )

    for node in root.named_children:
        if node.type != "export_statement" or node.child_by_field_name("source"):
            continue
        value = node.child_by_field_name("value")
        declaration = node.child_by_field_name("declaration")
        if value is not None:
            base = (
                bound(value)
                if value.type == "identifier"
                else axios_base(value, modules, folder, content)
            )
            if base is not None:
                found["default"] = base
        elif declaration is not None and declaration.type in (
            "lexical_declaration",
            "variable_declaration",
        ):
            for declarator in declaration.named_children:
                name = declarator.child_by_field_name("name")
                if declarator.type == "variable_declarator" and name is not None:
                    base = bound(name)
                    if base is not None:
                        found[text(name, content)] = base
        for clause in node.named_children:
            if clause.type != "export_clause":
                continue
            for spec in clause.named_children:
                name = spec.child_by_field_name("name")
                alias = spec.child_by_field_name("alias")
                if name is None or name.type != "identifier":
                    continue
                base = bound(name)
                if base is not None:
                    found[text(alias or name, content)] = base
    return found


def axios_imports(tree, content, exports_of):
    """{local name: base URL} of the axios instances a module imports;
    ``exports_of(specifier)`` is what ``axios_exports`` gives for the module
    the specifier names ({} when it is not a repository module)."""
    found = {}
    for node in tree.root_node.named_children:
        source = node.child_by_field_name("source")
        if node.type != "import_statement" or source is None:
            continue
        exported = exports_of(text(source, content)[1:-1])
        if not exported:
            continue
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for item in clause.named_children:
                if item.type == "identifier" and "default" in exported:
                    found[text(item, content)] = exported["default"]
                elif item.type == "named_imports":
                    for spec in item.named_children:
                        if spec.type != "import_specifier":
                            continue
                        name = text(spec.child_by_field_name("name"), content)
                        alias = spec.child_by_field_name("alias")
                        if name in exported:
                            found[text(alias, content) if alias else name] = exported[
                                name
                            ]
    return found


def _class_members(node, name, content):
    """Values given to ``this.NAME`` in the class around ``node``: its field
    initializers (a declaration without one gives none) and ``this.NAME =
    value`` assignments."""
    owner = node.parent
    while owner is not None and owner.type not in ("class_declaration", "class"):
        owner = owner.parent
    if owner is None:
        return []
    values = []
    for item in _walk(owner):
        if item.type in ("public_field_definition", "field_definition"):
            field = item.child_by_field_name("name") or item.child_by_field_name(
                "property"
            )
            value = item.child_by_field_name("value")
            if field is not None and text(field, content) == name and value:
                values.append(value)
        elif item.type == "assignment_expression":
            left = item.child_by_field_name("left")
            if left is not None and text(left, content) == "this." + name:
                values.append(item.child_by_field_name("right"))
    return values


def _mounted_field(context, owner):
    """Whether ``owner`` is a router held in an instance field
    (``this.app``) that code of the file mounts under a path, given to a
    ``use`` call or a call the index resolves to a router library's mount
    method (``parent.app.route(child.base, child.app)``): each instance of
    the class serves its routes under its own mount path, which is not
    read, so the routes' base is not known."""
    if (
        owner.type != "member_expression"
        or owner.child_by_field_name("object").type != "this"
    ):
        return False
    name = text(owner.child_by_field_name("property"), context.content)
    if context.mounted_fields is None:
        context.mounted_fields = set()
        for call in _walk(context.root):
            function = (
                call.child_by_field_name("function")
                if call.type == "call_expression"
                else None
            )
            arguments = call.child_by_field_name("arguments")
            if (
                function is None
                or function.type != "member_expression"
                or arguments is None
            ):
                continue
            prop = function.child_by_field_name("property")
            if text(prop, context.content) != "use" and not (
                context.script_mount is not None and context.script_mount(prop)
            ):
                continue
            given = [c for c in arguments.named_children if c.type != "comment"]
            for argument in given[1:]:
                if argument.type == "member_expression":
                    context.mounted_fields.add(
                        text(argument.child_by_field_name("property"), context.content)
                    )
    return name in context.mounted_fields


def _field_values(context, owner):
    """The values the class around ``this.NAME`` (``owner``) assigns to the
    field: ``this.NAME = ...`` anywhere in the class and the field's
    initializer; None for any other receiver."""
    if (
        owner.type != "member_expression"
        or owner.child_by_field_name("object").type != "this"
    ):
        return None
    cls = context.folder.enclosing_class(owner)
    if cls is None:
        return None
    content = context.content
    name = text(owner.child_by_field_name("property"), content)
    values = []
    for node in _walk(cls):
        if node.type == "assignment_expression":
            target = node.child_by_field_name("left")
            if (
                target.type == "member_expression"
                and target.child_by_field_name("object").type == "this"
                and text(target.child_by_field_name("property"), content) == name
            ):
                values.append(node.child_by_field_name("right"))
        elif node.type in ("public_field_definition", "field_definition"):
            key = node.child_by_field_name("name") or node.child_by_field_name(
                "property"
            )
            value = node.child_by_field_name("value")
            if key is not None and value is not None and text(key, content) == name:
                values.append(value)
    return values


def _own_prefix(context, owner):
    """The ``prefix`` option a router named ``owner`` (or held in the
    instance field ``this.NAME`` its class gives one value) is constructed
    with (``new Router({prefix: "/users"})``), else "". A prefix built from
    a constructor's parameter differs per instance: unknown text."""
    if owner.type == "identifier":
        found = context.folder.binding(owner)
        constructed = found[1] if found is not None else None
    else:
        values = _field_values(context, owner)
        constructed = values[0] if values and len(values) == 1 else None
    if constructed is None or constructed.type not in (
        "new_expression",
        "call_expression",
    ):
        return ""
    value, base = constructed, ""
    # Hono: ``new Hono().basePath("/api")``.
    while value.type == "call_expression":
        function = value.child_by_field_name("function")
        arguments = value.child_by_field_name("arguments")
        if (
            function is None
            or function.type != "member_expression"
            or text(function.child_by_field_name("property"), context.content)
            != "basePath"
            or arguments is None
            or not arguments.named_children
        ):
            break
        base = context.folder.evaluate(arguments.named_children[0]) + base
        value = function.child_by_field_name("object")
    if base:
        return base
    arguments = constructed.child_by_field_name("arguments")
    options = [
        c for c in (arguments.named_children if arguments else ()) if c.type == "object"
    ]
    for pair in options[0].named_children if options else ():
        if pair.type == "shorthand_property_identifier":
            # ``new Router({ prefix })``
            if text(pair, context.content) == "prefix":
                return context.folder.evaluate(pair)
            continue
        key = pair.child_by_field_name("key")
        if pair.type == "pair" and key is not None:
            if text(key, context.content).strip("'\"") == "prefix":
                return context.folder.evaluate(pair.child_by_field_name("value"))
    return ""


def _fastify_route(context, node, positional, verb, prefixes):
    """A Fastify route: ``instance.get(path, [options], handler)`` and the
    other shorthand methods, or ``instance.route({method, url, handler})``
    (``path`` is accepted for ``url``), under the prefixes its plugin is
    registered with (``fastify.FastifyPlugins``)."""
    content = context.content
    if verb == "route":
        if not positional or positional[0].type != "object":
            return
        options = _js_object(positional[0], content)
        url = options.get("url") or options.get("path")
        method_node = options.get("method")
        if url is None or method_node is None:
            return
        given = (
            method_node.named_children if method_node.type == "array" else [method_node]
        )
        methods = [_method(context.folder, m, None) for m in given]
        if not methods or None in methods:
            context.unread.append(
                Unread(
                    context.file,
                    node.start_point.row + 1,
                    "route",
                    "method_not_literal",
                )
            )
            return
        handler_node = options.get("handler")
    else:
        if len(positional) < 2:
            return
        url = positional[0]
        methods = [ANY_METHOD if verb == "all" else verb.upper()]
        handler_node = positional[-1]
        if handler_node.type == "object":
            handler_node = _js_object(handler_node, content).get("handler")
    handler = (
        context.named_function(text(handler_node, content))
        if handler_node is not None and handler_node.type == "identifier"
        else None
    )
    for declared in context.paths(url):
        for prefix in prefixes:
            path, base_unknown = _express_path(prefix + declared), False
            if path.startswith(PLACEHOLDER):
                rest = path.lstrip(PLACEHOLDER)
                path, base_unknown = (
                    (rest if rest.startswith("/") else "/" + rest),
                    True,
                )
            context.route(
                node,
                methods,
                path,
                "fastify",
                handler,
                base_unknown,
                handler_node=handler_node,
            )


# The method ``_script_route_resolver`` gives a registration method taking a
# route object ({method, path}) in place of a path.
ROUTE_OBJECT = "ROUTE-OBJECT"


def _typed_script_route(
    context,
    node,
    function,
    positional,
    framework,
    method,
    run_before=None,
    found_by=None,
    paths=None,
):
    """A route registered by a call whose method the SCIP index resolves to
    a router library's registration method (``script_route_of``). The path
    is the first argument, the second when koa-router names the route
    first (``router.get("user", "/users/:id", ...)``), or, on an Express
    route chain (``router.route("/x").get(h).post(h)``), the argument of
    ``route``; the handler is the last argument. A call with no handler
    argument (Express's ``app.get("port")`` setting getter) is no route.
    ``found_by`` names how the receiver was found when not by the index
    ("access-path": Jelly's access-path patterns). ``paths``, when given,
    are the path texts already folded (with the method, through calls)."""
    content = context.content
    if len(positional) < (1 if framework == "express-route" else 2):
        return
    owner = function.child_by_field_name("object")
    path_node = positional[0]
    if method == ROUTE_OBJECT:
        # The route is an object holding its method and path, declared
        # here or in another module (@hono/zod-openapi's
        # ``app.openapi(createRoute({method, path, ...}), handler)``).
        declared = (
            context.route_object(context.file, path_node)
            if context.route_object is not None
            else None
        )
        if declared is None:
            context.unread.append(
                Unread(context.file, node.start_point.row + 1, "route", "route_object")
            )
            return
        method, written = declared
        paths = [written]
    # The arguments between the path and the handler: middleware.
    own = positional[1:-1]
    if framework == "express-route":
        own = positional[:-1]
        # Walk the chain down to its ``route(path)`` call.
        while owner.type == "call_expression":
            inner = owner.child_by_field_name("function")
            if inner is None or inner.type != "member_expression":
                return
            if text(inner.child_by_field_name("property"), content) == "route":
                arguments = owner.child_by_field_name("arguments")
                written = [c for c in arguments.named_children if c.type != "comment"]
                if not written:
                    return
                path_node, owner = written[0], inner.child_by_field_name("object")
                break
            owner = inner.child_by_field_name("object")
        else:
            return
        framework = "express"
    elif (
        framework == "koa-router"
        and len(positional) >= 3
        and positional[1].type in ("string", "template_string")
    ):
        path_node = positional[1]
        own = positional[2:-1]
    handler_node = positional[-1]
    handler = (
        context.named_function(text(handler_node, content))
        if handler_node.type == "identifier"
        else None
    )
    # A route on a chain of calls (``const api = new Hono().get(...).post(...)``)
    # is on the router the chain is bound to.
    named = owner
    while named.type == "call_expression":
        inner = named.child_by_field_name("function")
        if inner is None or inner.type != "member_expression":
            break
        named = inner.child_by_field_name("object")
    if named.type != "identifier":
        outer = node
        while outer.parent is not None and outer.parent.type in (
            "member_expression",
            "call_expression",
        ):
            outer = outer.parent
        if outer.parent is not None and outer.parent.type == "variable_declarator":
            named = outer.parent.child_by_field_name("name")
    mounted = (
        router_key(context.folder, named, content)
        if named.type == "identifier"
        else text(named, content)
    )
    written_paths = list(context.paths(path_node) if paths is None else paths)
    middleware = (
        run_before(
            node,
            mounted,
            own,
            handler,
            [_express_path(_own_prefix(context, owner) + p) for p in written_paths],
        )
        if run_before is not None
        else ()
    )
    for written in written_paths:
        if (
            framework == "koa-router"
            and written
            and not written.startswith(("/", PLACEHOLDER))
        ):
            # koa-router joins a route path to the prefix its router is
            # used under (``use("/", router.routes())``) as written: "a.b"
            # under "/" serves "/a.b".
            written = "/" + written
        declared = _own_prefix(context, owner) + written
        for prefix in context.mounts.get(mounted, [""]):
            if PLACEHOLDER in prefix:
                # A router mounted under a prefix with unknown text in it
                # (``app.route(`/v${version}`, api)``): what follows the
                # unknown text starts the path, as for an unknown base.
                prefix = PLACEHOLDER + prefix.rpartition(PLACEHOLDER)[2]
            path, base_unknown = _express_path(prefix + declared), False
            if prefix.startswith(PLACEHOLDER) or path.startswith(PLACEHOLDER):
                path, base_unknown = _unknown_base(path)
            elif path.startswith("/") and _mounted_field(context, named):
                base_unknown = True
            context.route(
                node,
                [method],
                path,
                framework,
                handler,
                base_unknown,
                receiver_indexed=True,
                middleware=middleware,
                handler_node=handler_node,
                found_by=found_by,
            )


def extract_javascript(context, nest=None, axios_imports=None):
    content, root = context.content, context.root
    modules = _js_modules(root, content)
    # superagent-promise(superagent, Promise) returns the superagent API
    # with promise-returning requests.
    for node in _walk(root):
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
        ):
            called = value.child_by_field_name("function")
            if (
                called is not None
                and called.type == "identifier"
                and modules.get(text(called, content)) == "superagent-promise"
            ):
                modules[text(name, content)] = "superagent"
    axios_imports = axios_imports or {}

    def instance_config(node, base, config):
        """A request an axios instance sends from a config object literal
        (``instance.request({url, method})`` or ``instance({...})``); the
        method defaults to GET."""
        options = _js_object(config, content)
        if "url" not in options:
            return
        context.request_folded(
            node,
            lambda f, m=options.get("method"), u=options["url"], b=base: (
                _method(f, m),
                axios_url(b, f.evaluate(u)),
            ),
            "axios",
        )

    # A file orval generated from an OpenAPI spec sends each operation
    # through the mutator its configuration names, called with the request
    # config orval builds: {url, method, ...}. The mutator is the project's
    # own function (often wrapping an axios instance whose base URL is set
    # at run time), so the URL is read as the path orval wrote.
    orval = _ORVAL_HEADER.search(content[:2048]) is not None

    def orval_request(node, config):
        if config is None or config.type != "object":
            return False
        options = _js_object(config, content)
        if "url" not in options or "method" not in options:
            return False
        context.request_folded(
            node,
            lambda f, m=options["method"], u=options["url"]: (
                _method(f, m),
                f.evaluate(u),
            ),
            "orval",
        )
        return True

    # A file @hey-api/openapi-ts generated from an OpenAPI spec sends each
    # operation through its client: client.<method>({url, ...}) with the
    # method in the name, or __request(OpenAPI, {method, url, ...}) in its
    # legacy clients. The URL is the spec's path, each {parameter} filled in
    # at run time, under the base URL the client is configured with at run
    # time, which is not read.
    hey_api = _HEY_API_HEADER.search(content[:2048]) is not None

    def hey_api_request(node, config, method=None):
        if config is None or config.type != "object":
            return False
        options = _js_object(config, content)
        if "url" not in options or (method is None and "method" not in options):
            return False
        context.request_folded(
            node,
            lambda f, m=options.get("method"), u=options["url"]: (
                method or _method(f, m),
                openapi_fetch_url("", f.evaluate(u)),
            ),
            "hey-api",
        )
        return True

    def instance_base(owner):
        """The base URL of the axios instance or openapi-fetch client
        (an OpenapiFetchBase) ``owner`` names: a name bound once to
        ``axios.create(...)`` or ``createClient(...)`` or imported as one
        (``axios_imports``),
        or ``this.NAME`` given exactly one value in its class, that call,
        or the ``axios.create(...)`` call itself (``axios.create().get(u)``);
        else None."""
        bare = owner
        while bare is not None and bare.type in _TS_WRAPPERS and bare.named_children:
            bare = bare.named_children[0]
        if bare is not None and bare.type == "call_expression":
            return axios_base(bare, modules, context.folder, content)
        if owner.type == "identifier":
            found = context.folder.binding(owner)
            if found is not None:
                return axios_base(found[1], modules, context.folder, content)
            return axios_imports.get(text(owner, content))
        if (
            owner.type == "member_expression"
            and text(owner.child_by_field_name("object"), content) == "this"
        ):
            name = text(owner.child_by_field_name("property"), content)
            values = _class_members(owner, name, content)
            if len(values) == 1:
                return axios_base(values[0], modules, context.folder, content)
        return None

    if any(m.startswith(_ANGULAR_HTTP + ".") for m in modules.values()) or (
        # A class whose base, in another module, holds the client.
        context.script_base_of is not None and b"extends" in content
    ):
        extract_angular(context, modules)
    if context.language == "typescript" and any(
        m.startswith(_NEST + ".") for m in modules.values()
    ):
        extract_nest(context, modules, nest or (None, None, None, {}))
    express_names = {n for n, m in modules.items() if m == "express"}
    router_constructors = {n for n, m in modules.items() if m == "express.Router"}

    def is_app(owner):
        """``owner`` names an Express app or Router bound once in its scope."""
        if owner.type != "identifier":
            return False
        found = context.folder.binding(owner)
        if found is None or found[1].type != "call_expression":
            return False
        callee = text(found[1].child_by_field_name("function"), content)
        return (
            callee in express_names
            or callee in router_constructors
            or (
                callee.partition(".")[0] in express_names and callee.endswith(".Router")
            )
        )

    def middleware_of(argument):
        """The declaration an Express middleware argument names or calls
        (``auth``, ``requireRole("admin")``): its id when the file declares
        it, else the name as written (``written_name``) for the SCIP index
        to resolve, or None."""
        written = written_name(argument, content, called=True)
        if written is None:
            return None
        if argument.type == "call_expression":
            argument = argument.child_by_field_name("function")
        if argument.type == "identifier":
            return context.named_function(written[2]) or written
        return written

    # The middleware each app or router's use calls add, by router: (line,
    # path patterns, declarations). A use with a path first applies under
    # that path only.
    used = defaultdict(list)
    if b".use(" in content:
        for node in _walk(root):
            if node.type != "call_expression":
                continue
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if (
                function is None
                or function.type != "member_expression"
                or arguments is None
                or text(function.child_by_field_name("property"), content) != "use"
                or not is_app(function.child_by_field_name("object"))
            ):
                continue
            given = [c for c in arguments.named_children if c.type != "comment"]
            patterns = [""]
            if given and given[0].type in ("string", "template_string"):
                patterns = list(context.paths(given[0])) or [None]
                given = given[1:]
            ids = [i for i in map(middleware_of, given) if i is not None]
            if ids and None not in patterns:
                key = router_key(
                    context.folder, function.child_by_field_name("object"), content
                )
                used[key].append((node.start_point.row + 1, patterns, ids))

    def run_before(node, mounted, own, handler, paths=("",)):
        """What runs before a route's handler: what the apps and routers its
        router is mounted on run first, the route's own middleware arguments
        and its router's use calls written before it, with no path or a
        path the route's (``paths``, as declared on the router) is under."""
        line = node.start_point.row + 1
        found = (
            list(context.mount_middleware.get(mounted, ()))
            + [i for i in map(middleware_of, own) if i is not None]
            + [
                i
                for at, patterns, ids in used.get(mounted, ())
                if at < line and any(_under(p, q) for p in paths for q in patterns)
                for i in ids
            ]
        )
        return [i for n, i in enumerate(found) if i != handler and i not in found[:n]]

    def express_route(node, owner, methods, positional):
        """The routes ``owner.<method>(path, ..., handler)`` registers on an
        Express app or router, for each of ``methods``."""
        handler_node = positional[-1]
        handler = (
            context.named_function(text(handler_node, content))
            if handler_node.type == "identifier"
            else None
        )
        mounted = router_key(context.folder, owner, content)
        middleware = run_before(
            node,
            mounted,
            positional[1:-1],
            handler,
            [_express_path(p) for p in context.paths(positional[0])],
        )
        for declared in context.paths(positional[0]):
            for prefix in context.mounts.get(mounted, [""]):
                path, base_unknown = _express_path(prefix + declared), False
                if prefix.startswith(PLACEHOLDER):
                    # Mounted at a path that is not literal.
                    path, base_unknown = _unknown_base(path)
                context.route(
                    node,
                    methods,
                    path,
                    "express",
                    handler,
                    base_unknown,
                    middleware=middleware,
                    handler_node=handler_node,
                )

    # Routers by receiver (``router_key``): the router library the index
    # resolves the receiver's named method calls in this file to
    # (``v1.get(...)``), its type, which a computed method call on the same
    # receiver (``v1[method](...)``) has no name of its own to resolve.
    receiver_routers = None

    def router_of(owner):
        nonlocal receiver_routers
        if context.script_route_of is None:
            return None
        if receiver_routers is None:
            receiver_routers = defaultdict(set)
            for call in _walk(root):
                called = (
                    call.child_by_field_name("function")
                    if call.type == "call_expression"
                    else None
                )
                if called is None or called.type != "member_expression":
                    continue
                typed = context.script_route_of(
                    context.file, called.child_by_field_name("property")
                )
                key = _receiver_key(context, called.child_by_field_name("object"))
                if typed is not None and len(typed) == 2 and key is not None:
                    receiver_routers[key].add(typed[0])
        key = _receiver_key(context, owner)
        found = receiver_routers.get(key, ()) if key is not None else ()
        if len(found) > 1:
            return _SEVERAL_ROUTERS
        return next(iter(found)) if found else assigned_router(owner)

    def assigned_router(owner):
        """The router library of an instance field ``this.NAME`` whose class
        gives it one value, a router the index resolves (``this.app = new
        Hono()`` in the constructor, or a field initializer): the receiver of
        a computed method call has no named call of its own to type it."""
        if context.script_router_value is None:
            return None
        values = _field_values(context, owner)
        if values is None:
            return None
        frameworks = {context.script_router_value(value) for value in values}
        return frameworks.pop() if len(frameworks) == 1 else None

    def computed_call(node, function, positional):
        """A call of a method chosen by a value (``axios[method](url)``,
        ``app[verb](path, handler)``) on an HTTP client or router: a
        request or route for each method the value folds to. True when
        the receiver is one."""
        owner = function.child_by_field_name("object")
        index = function.child_by_field_name("index")
        if owner is None or index is None or not positional:
            return False
        module = modules.get(text(owner, content))
        base = None
        if module not in ("axios", "request", "superagent"):
            module = None
            base = instance_base(owner) if owner.type != "this" else None
            if isinstance(base, OpenapiFetchBase):
                base = None
        if module is not None or base is not None:
            named = _method_name(context.folder, index)
            if PLACEHOLDER not in named and _computed_verb(named, module) is None:
                # A method of the client that sends no request (axios.all).
                return True
            context.request_folded(
                node,
                lambda f, u=positional[0], i=index, m=module, b=base: (
                    _computed_verb(_method_name(f, i), m),
                    f.evaluate(u) if b is None else axios_url(b, f.evaluate(u)),
                ),
                module or "axios",
            )
            return True
        express = is_app(owner)
        framework = None if express else router_of(owner)
        if (not express and framework is None) or len(positional) < 2:
            return False
        if framework is _SEVERAL_ROUTERS:
            # Named calls on the receiver resolve to more than one router
            # library: which one this call registers on is not known.
            context.unread.append(
                Unread(context.file, node.start_point.row + 1, "route", "router")
            )
            return True
        method = _computed_verb(_method_name(context.folder, index), router=True)
        if method is None and not express:
            # The method is a parameter of the function around the call (a
            # router class's ``method(verb, path, ...)`` helper): each call
            # of the function gives a method with its path.
            with lists_fold():
                folded = fold_through_calls(
                    context.folder,
                    lambda f: (
                        _computed_verb(_method_name(f, index), router=True),
                        f.evaluate(positional[0]),
                    ),
                    context.calls_of,
                    lambda value: value[0] is None or PLACEHOLDER in value[1],
                )
            paths = defaultdict(list)
            for (verb, path), _ in folded:
                if verb is not None:
                    for each in alternatives(verb):
                        paths[each].extend(
                            path.replace(ALTERNATIVES, ITEMS).split(ITEMS)
                        )
            if not paths:
                context.unread.append(
                    Unread(context.file, node.start_point.row + 1, "route", "method")
                )
            for each, found in paths.items():
                known = [path for path in found if PLACEHOLDER not in path]
                _typed_script_route(
                    context,
                    node,
                    function,
                    positional,
                    framework,
                    each,
                    run_before,
                    paths=list(dict.fromkeys(known or found[:1])),
                )
            return True
        if method is None:
            context.unread.append(
                Unread(context.file, node.start_point.row + 1, "route", "method")
            )
            return True
        for each in alternatives(method):
            if express:
                express_route(node, owner, [each], positional)
            else:
                _typed_script_route(
                    context, node, function, positional, framework, each, run_before
                )
        return True

    def fetch_wrapper(function):
        """Whether ``function`` names a function made by a call given the
        global ``fetch`` (``const f = withRetries(fetch, options)``): a
        wrapper that adds behaviour (retries, defaults) to fetch and is
        called as fetch."""
        if function.type != "identifier" or b"fetch" not in content:
            return False
        found = context.folder.binding(function)
        if found is None or found[1].type != "call_expression":
            return False
        arguments = found[1].child_by_field_name("arguments")
        return any(
            c.type == "identifier"
            and text(c, content) == "fetch"
            and context.folder.binding(c) is None
            for c in (arguments.named_children if arguments is not None else ())
        )

    def fetch_fallback(function):
        """Whether ``function`` is ``(other || fetch)`` or ``(other ??
        fetch)``: the global fetch unless the code is given a function to
        call in its place, which is called as fetch."""
        while function.type == "parenthesized_expression" and function.named_children:
            function = function.named_children[0]
        if function.type != "binary_expression" or b"fetch" not in content:
            return False
        operator = function.child_by_field_name("operator")
        right = function.child_by_field_name("right")
        return (
            operator is not None
            and text(operator, content) in ("||", "??")
            and right is not None
            and right.type == "identifier"
            and text(right, content) == "fetch"
            and context.folder.binding(right) is None
        )

    stomp = stomp_names(root, content, modules) if b"tomp" in content else {}
    for node in _walk(root):
        _stomp_handshake(context, node, modules, stomp)
        if node.type in ("assignment_expression", "call_expression"):
            page = _navigation_url(node, modules, context.folder, content)
            if page is not None:
                context.request_folded(
                    node,
                    lambda f, u=page: ("GET", _browser_url(f.evaluate(u))),
                    "navigation",
                )
                continue
        if node.type == "new_expression":
            socket = _websocket_client(node, modules, content)
            arguments = node.child_by_field_name("arguments")
            positional = [
                c
                for c in (arguments.named_children if arguments is not None else ())
                if c.type != "comment"
            ]
            if socket is not None and positional:
                context.request_folded(
                    node,
                    lambda f, u=positional[0]: ("GET", _browser_url(f.evaluate(u))),
                    socket,
                )
            continue
        if node.type != "call_expression":
            continue
        function = script_callee(node)
        arguments = node.child_by_field_name("arguments")
        if arguments is None or arguments.type != "arguments":
            continue
        positional = [c for c in arguments.named_children if c.type != "comment"]
        handed = _handed_call(context.folder, content, function, positional)
        if handed is not None:
            # A helper calling the client method it is handed: read as that
            # method called with what the helper passes it.
            function, positional = handed
        written = text(function, content)
        socket = _websocket_client(node, modules, content)
        if socket is not None and positional:
            context.request_folded(
                node,
                lambda f, u=positional[0]: ("GET", _browser_url(f.evaluate(u))),
                socket,
            )
            continue
        if context.ts_rest_routes is not None and len(positional) > 1:
            implemented = context.ts_rest_routes(context.file, node)
            if implemented:
                _ts_rest_routes(context, implemented)
                continue
        if function.type == "subscript_expression" and computed_call(
            node, function, positional
        ):
            continue
        if function.type == "member_expression":
            owner = text(function.child_by_field_name("object"), content)
            verb = text(function.child_by_field_name("property"), content)
            fastify = (
                context.fastify_route_of(context.file, node, function)
                if context.fastify_route_of is not None
                else None
            )
            if fastify is not None:
                _fastify_route(context, node, positional, *fastify)
                continue
            typed = (
                context.script_route_of(
                    context.file, function.child_by_field_name("property")
                )
                if context.script_route_of is not None
                and not is_app(function.child_by_field_name("object"))
                else None
            )
            if typed is not None:
                _typed_script_route(
                    context,
                    node,
                    function,
                    positional,
                    *typed[:2],
                    run_before,
                    found_by=typed[2] if len(typed) > 2 else None,
                )
                continue
            if (
                is_app(function.child_by_field_name("object"))
                and (verb in _VERBS or verb == "all")
                and len(positional) >= 2
            ):
                express_route(
                    node,
                    function.child_by_field_name("object"),
                    [ANY_METHOD] if verb == "all" else [_VERBS[verb]],
                    positional,
                )
                continue
            if owner == "$http" and verb in _VERBS and positional:
                context.request_folded(
                    node,
                    lambda f, u=positional[0], m=_VERBS[verb]: (
                        m,
                        _browser_url(f.evaluate(u)),
                    ),
                    "angularjs-http",
                )
                continue
            if (
                hey_api
                and verb in _VERBS
                and positional
                and hey_api_request(node, positional[0], _VERBS[verb])
            ):
                continue
            module = modules.get(owner)
            if module == "axios" and verb == "request" and positional:
                # axios.request(config): the module's own instance.
                instance_config(node, "", positional[0])
                continue
            if (
                module in ("axios", "request", "superagent")
                and _client_verb(module, verb)
                and positional
            ):
                context.request_folded(
                    node,
                    lambda f, u=positional[0], m=_client_verb(module, verb): (
                        m,
                        f.evaluate(u),
                    ),
                    module,
                )
                continue
            fetch_shaped = {m.client for m in script_client_methods()}
            client = (
                context.client_of(
                    context.file, function.child_by_field_name("property")
                )
                if fetch_shaped and positional and context.client_of is not None
                else None
            )
            if client in fetch_shaped:
                # A client method a framework plugin contributes, called as
                # fetch is (send(url, options)): the options' method, GET
                # without one.
                init = positional[1] if len(positional) > 1 else None
                options = _js_object(init, content)
                default = "GET" if init is None or init.type == "object" else None
                context.request_folded(
                    node,
                    lambda f, m=options.get("method"), u=positional[0], d=default, i=init: (
                        _fetch_method(f, m, d, i),
                        f.evaluate(u),
                    ),
                    client,
                )
                continue
            if verb in _OPENAPI_FETCH_VERBS and positional:
                base = instance_base(function.child_by_field_name("object"))
                if base is None and (
                    context.client_of is not None
                    and context.client_of(
                        context.file, function.child_by_field_name("property")
                    )
                    == "openapi-fetch"
                ):
                    # A client made elsewhere (by a factory of another
                    # module or package), which the index resolves the
                    # method of: its base URL is not known here.
                    base = OpenapiFetchBase("")
                if isinstance(base, OpenapiFetchBase):
                    context.request_folded(
                        node,
                        lambda f, u=positional[0], m=verb, b=base: (
                            m,
                            openapi_fetch_url(b, f.evaluate(u)),
                        ),
                        "openapi-fetch",
                    )
                continue
            base = (
                instance_base(function.child_by_field_name("object"))
                if (verb in _VERBS or verb == "request") and positional
                else None
            )
            if isinstance(base, OpenapiFetchBase):
                continue
            made_elsewhere = (
                context.client_of(context.file, function.child_by_field_name("property"))
                if base is None
                and verb in _VERBS
                and positional
                and context.client_of is not None
                else None
            )
            if made_elsewhere == "axios" or made_elsewhere in {
                m.client for m in client_methods()
            }:
                # An axios instance made elsewhere (an injected or imported
                # client), which the index resolves the method of, or a
                # client a framework plugin contributes that is called the
                # same way (a test client): the base URL it was made with
                # is not known here.
                context.request_folded(
                    node,
                    lambda f, u=positional[0], m=_VERBS[verb]: (m, f.evaluate(u)),
                    made_elsewhere,
                )
                continue
            if base is not None and verb == "request":
                instance_config(node, base, positional[0])
            elif base is not None:
                context.request_folded(
                    node,
                    lambda f, u=positional[0], m=_VERBS[verb], b=base: (
                        m,
                        axios_url(b, f.evaluate(u)),
                    ),
                    "axios",
                )
            continue
        if function.type == "identifier" and positional:
            base = instance_base(function)
            if base is not None and not isinstance(base, OpenapiFetchBase):
                instance_config(node, base, positional[0])
                continue
            if orval and orval_request(node, positional[0]):
                continue
            if (
                hey_api
                and len(positional) >= 2
                and hey_api_request(node, positional[1])
            ):
                continue
        if written == "$http" and positional:
            options = _js_object(positional[0], content)
            if "url" not in options:
                continue
            context.request_folded(
                node,
                lambda f, m=options.get("method"), u=options["url"]: (
                    _method(f, m),
                    _browser_url(f.evaluate(u)),
                ),
                "angularjs-http",
            )
            continue
        wrapped = False
        if (
            written == "fetch"
            or (written in modules and modules[written] == _FETCH_EVENT_SOURCE)
            or fetch_fallback(function)
            or (wrapped := fetch_wrapper(function))
        ) and positional:
            init = positional[1] if len(positional) > 1 else None
            if init is not None and init.type == "identifier":
                # fetch(url, opts) with opts an object literal bound once
                bound = context.folder.binding(init)
                if bound is not None and bound[1].type == "object":
                    init = bound[1]
            options = _js_object(init, content)
            # Options that are not an object literal may set any method.
            default = "GET" if init is None or init.type == "object" else None
            context.request_folded(
                node,
                lambda f, m=options.get("method"), u=positional[0], d=default, i=init: (
                    _fetch_method(f, m, d, i),
                    f.evaluate(u),
                ),
                # Read as fetch on the assumption that the wrapper keeps
                # fetch's call shape: its own client name lets a reader
                # weigh that.
                "fetch-wrapper" if wrapped else "fetch",
            )
        elif positional and (
            (written in _OFETCH_GLOBALS and written.split(".")[0] not in modules)
            or modules.get(written) in _OFETCH_IMPORTS
        ):
            # ofetch ($fetch, Nuxt's useFetch): options may set method and
            # baseURL.
            init = positional[1] if len(positional) > 1 else None
            options = _js_object(init, content)
            default = "GET" if init is None or init.type == "object" else None
            context.request_folded(
                node,
                lambda f, o=options, u=positional[0], d=default: (
                    _method(f, o.get("method"), d),
                    _ofetch_url(f, o.get("baseURL"), f.evaluate(u)),
                ),
                "ofetch",
            )
        elif modules.get(written) in ("request", "axios") and positional:
            options = _js_object(positional[0], content)
            if options:
                url_node = options.get("url", options.get("uri"))
                method_node = options.get("method")
                if url_node is None:
                    continue
            else:
                method_node, url_node = None, positional[0]
            context.request_folded(
                node,
                lambda f, m=method_node, u=url_node: (_method(f, m), f.evaluate(u)),
                modules[written],
            )


# -- NestJS -------------------------------------------------------------------

_NEST = "@nestjs/common"
_NEST_VERBS = {
    "Get": "GET",
    "Post": "POST",
    "Put": "PUT",
    "Delete": "DELETE",
    "Patch": "PATCH",
    "Options": "OPTIONS",
    "Head": "HEAD",
    "All": ANY_METHOD,
}


def _nest_path(path):
    """A Nest route path (Express style) in route template form: ``:id`` is a
    variable and a segment starting with ``*`` matches the rest."""
    path = re.sub(r"(?<=/)\*[A-Za-z0-9_]*$", "{*rest}", path)
    return _express_path(path)


def _nest_decorator(node, modules, content):
    """(name, argument nodes) of a decorator imported from @nestjs/common."""
    call = node.named_children[0] if node.named_children else None
    if call is None or call.type != "call_expression":
        return None, []
    function = call.child_by_field_name("function")
    if function is None or function.type != "identifier":
        return None, []
    origin = modules.get(text(function, content), "")
    if not origin.startswith(_NEST + "."):
        return None, []
    arguments = call.child_by_field_name("arguments")
    found = [] if arguments is None else arguments.named_children
    return origin.rpartition(".")[2], [c for c in found if c.type != "comment"]


def _nest_paths(context, node):
    """Literal paths of a Nest path argument: a string or an array of them;
    an absent argument is the empty path."""
    if node is None:
        return [""]
    if node.type == "array":
        items = [c for c in node.named_children if c.type != "comment"]
        return [context.folder.evaluate(item) for item in items] or [""]
    return [context.folder.evaluate(node)]


def _nest_versions(folder, node, content):
    """The versions a Nest version value names: a string, an array of them,
    or VERSION_NEUTRAL (None: no version); None when it is not one of
    these."""
    items = (
        [c for c in node.named_children if c.type != "comment"]
        if node.type == "array"
        else [node]
    )
    found = []
    for item in items:
        if text(item, content).rpartition(".")[2] == "VERSION_NEUTRAL":
            found.append(None)
            continue
        value = folder.evaluate(item)
        if PLACEHOLDER in value or not value:
            return None
        found.append(value)
    return tuple(found) or None


def _nest_versioning(folder, positional, content):
    """("versioning", (versions change the path, URI prefix, default
    versions)) of an ``enableVersioning(options)`` call whose options are
    literal, else ("unread", "versioning"). URI versioning puts
    ``{prefix}{version}`` before the controller path (prefix "v" unless
    given, none for ``prefix: false``); header, media type and custom
    versioning leave the path alone."""
    unread = ("unread", "versioning")
    if len(positional) != 1 or positional[0].type != "object":
        return unread
    if any(c.type == "spread_element" for c in positional[0].named_children):
        return unread
    options = _js_object(positional[0], content)
    kind = text(options["type"], content) if "type" in options else ""
    member = kind.rpartition(".")[2]
    if not kind.startswith("VersioningType.") or member not in (
        "URI",
        "HEADER",
        "MEDIA_TYPE",
        "CUSTOM",
    ):
        return unread
    prefix = "v"
    if "prefix" in options:
        written = text(options["prefix"], content)
        prefix = "" if written == "false" else folder.evaluate(options["prefix"])
        if PLACEHOLDER in prefix:
            return unread
    defaults = (None,)
    if "defaultVersion" in options:
        defaults = _nest_versions(folder, options["defaultVersion"], content)
        if defaults is None:
            return unread
    return "versioning", (member == "URI", prefix, defaults)


def nest_settings(tree, content, language):
    """Application-wide NestJS settings a file makes: ("prefix", text) for
    ``x.setGlobalPrefix("text")``, ("versioning", ...) for a literal
    ``enableVersioning`` (``_nest_versioning``), and ("unread", reason) for a
    prefix that is not one literal argument, versioning options that are
    not literal, or a ``RouterModule`` call it cannot read. ``RouterModule``
    and ``@Module`` count only where imported from Nest (@nestjs/core and
    @nestjs/common), so another framework's same-named router is not read
    as Nest's."""
    folder = Folder(language, tree.root_node, content)
    modules = _js_modules(tree.root_node, content)
    found = []
    for node in _walk(tree.root_node):
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        if function is None or function.type != "member_expression":
            continue
        name = text(function.child_by_field_name("property"), content)
        owner = text(function.child_by_field_name("object"), content)
        arguments = node.child_by_field_name("arguments")
        positional = (
            []
            if arguments is None
            else [c for c in arguments.named_children if c.type != "comment"]
        )
        if name == "setGlobalPrefix":
            value = folder.evaluate(positional[0]) if positional else PLACEHOLDER
            if not 1 <= len(positional) <= 2:
                found.append(("unread", "global_prefix_options"))
            elif PLACEHOLDER in value:
                found.append(("unread", "global_prefix_not_literal"))
            else:
                found.append(("prefix", value))
                if len(positional) == 2:
                    found.append(
                        (
                            "exclude",
                            _nest_prefix_exclusions(folder, positional[1], content),
                        )
                    )
        elif name == "enableVersioning":
            found.append(_nest_versioning(folder, positional, content))
        elif name == "forRoutes":
            applied = _nest_middleware_use(folder, node, modules, content)
            if applied is not None:
                found.append(("middleware", applied))
        elif modules.get(owner) == "@nestjs/core.RouterModule":
            routes = (
                _nest_router_routes(folder, positional[0], content, "")
                if name == "register" and len(positional) == 1
                else None
            )
            found.append(
                ("router", tuple(routes))
                if routes is not None
                else ("unread", "router_module")
            )
    for node in _walk(tree.root_node):
        if node.type != "class_declaration":
            continue
        decorators = [c for c in node.named_children if c.type == "decorator"]
        if node.parent is not None and node.parent.type == "export_statement":
            decorators += [
                c for c in node.parent.named_children if c.type == "decorator"
            ]
        for decorator in decorators:
            call = decorator.named_children[0] if decorator.named_children else None
            if call is None or call.type != "call_expression":
                continue
            if _nest_decorator(decorator, modules, content)[0] != "Module":
                continue
            arguments = call.child_by_field_name("arguments")
            options = _js_object(
                arguments.named_children[0]
                if arguments is not None and arguments.named_children
                else None,
                content,
            )
            listed = options.get("controllers")
            name = text(node.child_by_field_name("name"), content)
            if listed is None:
                continue
            if listed.type != "array" or any(
                c.type != "identifier"
                for c in listed.named_children
                if c.type != "comment"
            ):
                found.append(("module", (name, None)))
                continue
            found.append(
                (
                    "module",
                    (
                        name,
                        tuple(
                            text(c, content)
                            for c in listed.named_children
                            if c.type == "identifier"
                        ),
                    ),
                )
            )
    return found


def _nest_prefix_exclusions(folder, node, content):
    """The paths a ``setGlobalPrefix(prefix, {exclude})`` options object
    serves without the prefix: its ``exclude`` entries, each a path or a
    ``{path, method}`` object; None when the options or an entry are not
    literal (a constant imported from another module)."""
    if (
        node is None
        or node.type != "object"
        or any(c.type == "spread_element" for c in node.named_children)
    ):
        return None
    listed = _js_object(node, content).get("exclude")
    if listed is None:
        return ()
    if listed.type != "array":
        return None
    found = []
    for entry in listed.named_children:
        if entry.type == "comment":
            continue
        if entry.type == "object":
            entry = _js_object(entry, content).get("path")
            if entry is None:
                return None
        path = folder.evaluate(entry)
        if not isinstance(path, str) or PLACEHOLDER in path:
            return None
        found.append("/" + path.strip("/"))
    return tuple(found)


def _excluded_by(path, pattern):
    """Whether a route path is one a ``setGlobalPrefix`` exclude entry
    names. The entry is a path-to-regexp pattern, as Nest matches it: a
    ``:name`` segment matches any one segment, and a wildcard segment
    (``*``, ``*name``, ``{*name}``, ``(.*)``, or ``{/*name}`` after a
    segment) the rest of the path."""
    if path == pattern:
        return True
    # An optional wildcard group (``.well-known{/*rest}``) is the rest too.
    pattern = re.sub(r"\{/\*(\w*)\}", r"/*\1", pattern)
    route = [s for s in path.split("/") if s]
    parts = [s for s in pattern.split("/") if s]
    for index, part in enumerate(parts):
        if part in ("*", "(.*)") or re.fullmatch(r"\{?\*\w*\}?", part):
            return index == len(parts) - 1
        if index >= len(route):
            return False
        if part.startswith(":"):
            continue
        if part != route[index]:
            return False
    return len(route) == len(parts)


def _nest_router_routes(folder, node, content, parent):
    """[(module class name, path)] of a literal ``RouterModule.register``
    routes array, child paths joined to their parent's; None when any
    entry, path or module is not literal."""
    if node is None or node.type != "array":
        return None
    found = []
    for entry in node.named_children:
        if entry.type == "comment":
            continue
        if entry.type != "object" or any(
            c.type == "spread_element" for c in entry.named_children
        ):
            return None
        options = _js_object(entry, content)
        path = folder.evaluate(options["path"]) if "path" in options else ""
        if PLACEHOLDER in path:
            return None
        path = join_paths(parent, path)
        module = options.get("module")
        if module is not None:
            if module.type != "identifier":
                return None
            found.append((text(module, content), path))
        if "children" in options:
            children = _nest_router_routes(folder, options["children"], content, path)
            if children is None:
                return None
            found.extend(children)
    return found


def _type_span(node):
    """(start, end) bytes of the type a type_annotation holds."""
    if node is None or node.type != "type_annotation" or not node.named_children:
        return None
    written = node.named_children[0]
    return written.start_byte, written.end_byte


def _nest_payloads(method, modules, content):
    """(direction, start, end, key) of the types a Nest handler writes for
    its request body (the parameter decorated ``@Body()`` of @nestjs/common;
    ``key`` is the body property ``@Body('key')`` names, else None) and its
    response (the method's return type)."""
    found = []
    parameters = method.child_by_field_name("parameters")
    for parameter in [] if parameters is None else parameters.named_children:
        for decorator in parameter.named_children:
            if decorator.type != "decorator":
                continue
            name, arguments = _nest_decorator(decorator, modules, content)
            if name != "Body":
                continue
            span = _type_span(parameter.child_by_field_name("type"))
            if span is None:
                break
            key = None
            if arguments and arguments[0].type == "string":
                key = text(arguments[0], content)[1:-1]
            found.append(("request", *span, key))
            break
    span = _type_span(method.child_by_field_name("return_type"))
    if span is not None:
        found.append(("response", *span, None))
    return tuple(found)


# A class Nest applies as middleware runs this method of it (NestMiddleware).
_NEST_MIDDLEWARE_MEMBER = "use"


def _nest_targets(folder, nodes, content):
    """(path template, methods or None for every method) or ("controller",
    class name) of each route a ``forRoutes`` or ``exclude`` argument
    names: a path string, a ``{path, method}`` object (``RequestMethod.X``,
    ``ALL`` for every method) or a controller class; None when one is
    none of those."""
    found = []
    for node in nodes:
        if node.type == "identifier":
            found.append(("controller", text(node, content)))
            continue
        method = None
        if node.type == "object":
            options = _js_object(node, content)
            if "path" not in options:
                return None
            path = folder.evaluate(options["path"])
            given = options.get("method")
            if given is not None:
                if given.type != "member_expression":
                    return None
                verb = text(given.child_by_field_name("property"), content).upper()
                method = None if verb == "ALL" else verb
        else:
            path = folder.evaluate(node)
        if PLACEHOLDER in path:
            return None
        found.append((_nest_path(join_paths(path)), method))
    return found


def _nest_middleware_use(folder, node, modules, content):
    """(middleware written names, routes, excluded routes) of a Nest
    module's ``consumer.apply(m...).exclude(r...).forRoutes(r...)`` on the
    ``MiddlewareConsumer`` from @nestjs/common its ``configure`` method
    takes (the parameter's declared type); routes as ``_nest_targets``.
    None for another receiver or arguments it cannot read."""
    applied = excluded = None
    targets = node.child_by_field_name("arguments")
    current = node.child_by_field_name("function").child_by_field_name("object")
    while current is not None and current.type == "call_expression":
        function = current.child_by_field_name("function")
        if function is None or function.type != "member_expression":
            return None
        arguments = current.child_by_field_name("arguments")
        given = (
            []
            if arguments is None
            else [c for c in arguments.named_children if c.type != "comment"]
        )
        step = text(function.child_by_field_name("property"), content)
        if step == "apply":
            applied = given
        elif step == "exclude":
            excluded = given
        else:
            return None
        current = function.child_by_field_name("object")
    if applied is None or current is None or current.type != "identifier":
        return None
    receiver = text(current, content)
    scope = node.parent
    while scope is not None and scope.type not in (
        "method_definition",
        "function_declaration",
        "function_expression",
        "arrow_function",
    ):
        scope = scope.parent
    parameters = None if scope is None else scope.child_by_field_name("parameters")
    typed = None
    for parameter in [] if parameters is None else parameters.named_children:
        pattern = parameter.child_by_field_name("pattern")
        if pattern is not None and text(pattern, content) == receiver:
            annotation = parameter.child_by_field_name("type")
            typed = (
                None
                if annotation is None
                else text(annotation, content).lstrip(":").strip()
            )
    if modules.get(typed) != f"{_NEST}.MiddlewareConsumer":
        return None
    named = [] if targets is None else targets.named_children
    routes = _nest_targets(folder, [c for c in named if c.type != "comment"], content)
    skipped = _nest_targets(folder, excluded or [], content)
    written = [written_name(m, content, called=True) for m in applied]
    if routes is None or skipped is None or None in written:
        return None
    return tuple(written), tuple(routes), tuple(skipped)


def _nest_pattern_part(part):
    """The regular expression of a piece of a route template: ``{var}`` one
    segment, ``{*rest}`` or ``*`` anything, other text itself."""
    if part.startswith("{*") or part == "*":
        return ".*"
    if part.startswith("{"):
        return "[^/]+"
    return re.escape(part)


def _nest_route_matches(targets, path, method, controller):
    """Whether a route (its path without the global prefix, its method and
    its controller class) is one of ``targets`` (``_nest_targets``). A
    target path matches as Nest's router does: ``{var}`` one segment,
    ``*`` anything."""
    for target in targets:
        if target[0] == "controller":
            if target[1] == controller:
                return True
            continue
        pattern, verb = target
        if verb is not None and method not in (verb, ANY_METHOD):
            continue
        expression = "".join(
            map(_nest_pattern_part, re.split(r"(\{[^}]*\}|\*)", pattern))
        )
        if re.fullmatch(expression, path) or re.fullmatch(expression, path + "/"):
            return True
    return False


def extract_nest(context, modules, nest):
    """Routes of NestJS controllers: a class decorated ``@Controller(path)``
    whose methods carry ``@Get(path)`` and the like, all from
    @nestjs/common; ``nest`` is (global prefix, unread reason, versioning)
    of the application this file belongs to. A controller's ``version``
    option, or a method's ``@Version``, is read only when the application
    enables versioning with literal options; then a route without one takes
    the default version."""
    content = context.content
    prefix, reason, versioning, routed, *rest = nest
    # Paths the global prefix leaves out (setGlobalPrefix's exclude); None
    # when they are not read, and then every route takes the prefix.
    excluded = rest[0] if rest else ()
    # Middleware the application's modules apply to routes (forRoutes),
    # with the file each is written in.
    applied = rest[1] if len(rest) > 1 else ()
    for node in _walk(context.root):
        if node.type != "class_declaration":
            continue
        decorators = [c for c in node.named_children if c.type == "decorator"]
        if node.parent is not None and node.parent.type == "export_statement":
            decorators += [
                c for c in node.parent.named_children if c.type == "decorator"
            ]
        controller = None
        for decorator in decorators:
            name, arguments = _nest_decorator(decorator, modules, content)
            if name == "Controller":
                controller = (decorator, arguments)
        if controller is None:
            continue
        decorator, arguments = controller
        line = decorator.start_point.row + 1
        first = arguments[0] if arguments else None
        class_versions = versioning[2] if versioning is not None else (None,)
        if first is not None and first.type == "object":
            options = _js_object(first, content)
            if "version" in options:
                class_versions = (
                    _nest_versions(context.folder, options["version"], content)
                    if versioning is not None
                    else None
                )
                if class_versions is None:
                    context.unread.append(
                        Unread(context.file, line, "route", "version")
                    )
                    continue
            first = options.get("path")
        class_name = text(node.child_by_field_name("name"), content)
        module_path = routed.get(class_name, "")
        if module_path is None:
            context.unread.append(Unread(context.file, line, "route", "router_module"))
            continue
        bases = [
            base if PLACEHOLDER in base else join_paths(module_path, base)
            for base in _nest_paths(context, first)
        ]
        body = node.child_by_field_name("body")
        for member, decorators in decorated_members(body):
            if member.type != "method_definition":
                continue
            method_name = text(member.child_by_field_name("name"), content)
            handler = context.definition_of(member) or context.named_function(
                f"{class_name}.{method_name}"
            )
            payloads = _nest_payloads(member, modules, content)
            versions = class_versions
            for item in decorators:
                name, args = _nest_decorator(item, modules, content)
                if name == "Version":
                    versions = (
                        _nest_versions(context.folder, args[0], content)
                        if versioning is not None and len(args) == 1
                        else None
                    )
                    if versions is None:
                        context.unread.append(
                            Unread(
                                context.file,
                                item.start_point.row + 1,
                                "route",
                                "version",
                            )
                        )
                        break
            else:
                uri, version_prefix = (
                    versioning[:2] if versioning is not None else (False, "")
                )
                segments = sorted(
                    {
                        version_prefix + v if uri and v is not None else ""
                        for v in versions
                    }
                )
                for item in decorators:
                    name, args = _nest_decorator(item, modules, content)
                    if name not in _NEST_VERBS:
                        continue
                    if reason is not None:
                        context.unread.append(
                            Unread(
                                context.file, item.start_point.row + 1, "route", reason
                            )
                        )
                        continue
                    for base in bases:
                        for path in _nest_paths(context, args[0] if args else None):
                            for segment in segments:
                                unprefixed = _nest_path(join_paths(segment, base, path))
                                full = (
                                    unprefixed
                                    if excluded
                                    and any(
                                        _excluded_by(unprefixed, pattern)
                                        for pattern in excluded
                                    )
                                    else _nest_path(
                                        join_paths(prefix or "", segment, base, path)
                                    )
                                )
                                if PLACEHOLDER in base or PLACEHOLDER in path:
                                    full = PLACEHOLDER
                                middleware = [
                                    (*m, file, _NEST_MIDDLEWARE_MEMBER)
                                    for file, written, routes, skipped in applied
                                    if _nest_route_matches(
                                        routes,
                                        unprefixed,
                                        _NEST_VERBS[name],
                                        class_name,
                                    )
                                    and not _nest_route_matches(
                                        skipped,
                                        unprefixed,
                                        _NEST_VERBS[name],
                                        class_name,
                                    )
                                    for m in written
                                ]
                                context.route(
                                    item,
                                    [_NEST_VERBS[name]],
                                    full,
                                    "nestjs",
                                    handler,
                                    payloads=payloads,
                                    middleware=middleware,
                                )


# -- Go -----------------------------------------------------------------------


def _go_imports(root, content):
    """local package name -> import path."""
    names = {}
    for node in _walk(root):
        if node.type == "import_spec":
            path = text(node.child_by_field_name("path"), content).strip('"`')
            alias = node.child_by_field_name("name")
            parts = path.split("/")
            # A major version suffix is not the package name (echo/v4).
            if len(parts) > 1 and re.fullmatch(r"v[0-9]+", parts[-1]):
                parts.pop()
            local = text(alias, content) if alias is not None else parts[-1]
            names[local] = path
    return names


def _go_method(folder, node, content):
    written = text(node, content)
    if written in _GO_METHODS:
        return _GO_METHODS[written]
    value = folder.evaluate(node).upper()
    return value if value in HTTP_METHODS else None


def _go_router_path(path, framework=None):
    """Gin/Echo ``:id`` as ``{id}`` and a ``*rest`` segment as ``{*rest}``;
    chi's ``{id}`` and ``{id:regex}`` are already route variables, and its
    ``*`` matches the rest of the path."""
    if framework == "chi":
        return "/".join("{*}" if part == "*" else part for part in path.split("/"))
    return "/".join(
        "{" + part[1:] + "}"
        if part.startswith(":") and len(part) > 1
        else "{*" + part[1:] + "}"
        if part.startswith("*")
        else part
        for part in path.split("/")
    )


def _go_known_route(context, node, route, handler):
    for full in route.paths:
        path, base_unknown = _unknown_base(_go_router_path(full, route.framework))
        context.route(
            node, list(route.methods), path, route.framework, handler, base_unknown
        )


def extract_go(context, package, go_routes, mux_handlers=None):
    """``package`` is (functions, methods): function and method names mapped
    to the declarations of that name in the file's package directory, to
    anchor ``handler`` and ``s.handler`` net/http handlers. ``go_routes``
    are the file's gin, Echo, chi and Fiber routes, as the type checker
    gives them (``go_routes``), by the (line, column, method) of their
    call. ``mux_handlers`` maps the (line, column) of a net/http ServeMux
    registration to the module function the type checker says its handler
    argument runs (one an adapter or middleware call wraps included)."""
    package_functions, package_methods = package
    content, root = context.content, context.root
    imports = _go_imports(root, content)
    http_names = {n for n, p in imports.items() if p == "net/http"}
    # httptest builds the requests a test serves to a handler or router
    # (``httptest.NewRequest(method, target, body)``).
    test_names = {n for n, p in imports.items() if p == "net/http/httptest"}
    # protoc-gen-connect-go's handlers serve each RPC at its procedure
    # path; the RPC contract (``grpc``) stands for them.
    routing = (
        bool(http_names)
        or any(p in ("github.com/gorilla/mux",) for p in imports.values())
    ) and b"Code generated by protoc-gen-connect-go" not in content
    for node in _walk(root):
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function.type == "identifier" and arguments is not None:
            # A package function of the module registering routes from its
            # arguments (go_routes: a helper over a router).
            known = go_routes.get(
                (
                    node.start_point.row + 1,
                    node.start_point.column,
                    text(function, content),
                )
            )
            if known is not None:
                _go_known_route(context, node, *known)
            continue
        if function.type != "selector_expression" or arguments is None:
            continue
        positional = arguments.named_children
        operand = function.child_by_field_name("operand")
        field = text(function.child_by_field_name("field"), content)
        operand_text = text(operand, content)
        known = go_routes.get(
            (node.start_point.row + 1, node.start_point.column, field)
        )
        if known is not None:
            _go_known_route(context, node, *known)
            continue
        if routing and field in ("HandleFunc", "Handle") and len(positional) >= 2:
            path = context.folder.evaluate(positional[0])
            methods = [ANY_METHOD]
            pattern = re.match(r"^([A-Z]+) (/.*)$", path)
            if pattern and pattern.group(1) in HTTP_METHODS:
                methods, path = [pattern.group(1)], pattern.group(2)
            if not path.startswith(("/", PLACEHOLDER)):
                # Not a path: another router's Handle (grpc-gateway's
                # ``mux.Handle("GET", pattern, ...)``).
                continue
            parent = node.parent
            if (
                parent is not None
                and parent.type == "selector_expression"
                and text(parent.child_by_field_name("field"), content) == "Methods"
                and parent.parent is not None
                and parent.parent.type == "call_expression"
            ):
                listed = [
                    _go_method(context.folder, c, content)
                    for c in parent.parent.child_by_field_name(
                        "arguments"
                    ).named_children
                ]
                if None in listed:
                    context.unread.append(
                        Unread(
                            context.file,
                            node.start_point.row + 1,
                            "route",
                            "method_not_literal",
                        )
                    )
                    continue
                methods = listed
            path, base_unknown = _unknown_base(path)
            handler_node = positional[1]
            found = []
            if handler_node.type == "identifier":
                found = package_functions.get(text(handler_node, content), [])
            elif handler_node.type == "selector_expression":
                name = text(handler_node.child_by_field_name("field"), content)
                found = package_methods.get(name, [])
            handler = found[0] if len(found) == 1 else None
            # The type checker's answer, where it has one: it also follows
            # a handler wrapped by an adapter or middleware call.
            typed = (mux_handlers or {}).get(
                (node.start_point.row + 1, node.start_point.column)
            )
            if typed is not None:
                handler = typed
            context.route(node, methods, path, "go-net-http", handler, base_unknown)
            continue
        if operand_text in test_names and field in (
            "NewRequest",
            "NewRequestWithContext",
        ):
            offset = 1 if field == "NewRequestWithContext" else 0
            if len(positional) >= offset + 2:
                context.request_folded(
                    node,
                    lambda f, method=positional[offset], url=positional[offset + 1]: (
                        _go_method(f, method, content),
                        f.evaluate(url),
                    ),
                    "go-httptest",
                )
            continue
        if operand_text not in http_names:
            continue
        if field in ("Get", "Head") and positional:
            context.request_folded(
                node,
                lambda f, field=field, url=positional[0]: (
                    field.upper(),
                    f.evaluate(url),
                ),
                "go-net-http",
            )
        elif field in ("Post", "PostForm") and positional:
            context.request_folded(
                node,
                lambda f, url=positional[0]: ("POST", f.evaluate(url)),
                "go-net-http",
            )
        elif field in ("NewRequest", "NewRequestWithContext"):
            offset = 1 if field == "NewRequestWithContext" else 0
            if len(positional) < offset + 2:
                continue
            context.request_folded(
                node,
                lambda f, method=positional[offset], url=positional[offset + 1]: (
                    _go_method(f, method, content),
                    f.evaluate(url),
                ),
                "go-net-http",
            )


_SCRIPT_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "function_expression",
        "function",
        "arrow_function",
        "method_definition",
        "generator_function_declaration",
        "generator_function",
    }
)


def spec_requests(context, operations):
    """Requests of a JavaScript/TypeScript file that a client generated from
    one of the repository's OpenAPI documents sends: a string literal that
    is an operation's path template (``openapi_specs.path_keys``), in a
    function that also writes, as a string literal, one of that path's
    HTTP methods. Generators differ in how they send (a ``callApi(path,
    method)`` helper, a ``{path, method}`` options object, a path variable
    beside the options), but each writes both into the operation's
    function. Some leave out GET, the default of every HTTP client: in a
    file with such a request, a path literal of a GET operation in a
    function that writes no method is that GET. A function where another
    reader already found a request or a route is left to it."""
    if not operations:
        return
    content = context.content
    taken = [r.line for r in context.requests] + [r.line for r in context.routes]
    methods_of = {}
    found, unwritten = False, []

    def methods(function):
        key = (function.start_byte, function.end_byte)
        if key not in methods_of:
            written = set()
            for node in _walk(function):
                if node.type not in ("string", "template_string"):
                    continue
                value = context.folder.evaluate(node)
                if isinstance(value, str) and value.lower() in _SPEC_METHODS:
                    written.add(value.upper())
            methods_of[key] = written
        return methods_of[key]

    for node in _walk(context.root):
        if node.type not in ("string", "template_string"):
            continue
        if not text(node, content)[1:2] == "/":
            continue
        value = context.folder.evaluate(node)
        if not isinstance(value, str) or not value.startswith("/"):
            continue
        declared = next(
            (operations[k] for k in openapi_specs.path_keys(value) if k in operations),
            None,
        )
        if not declared:
            continue
        function = node.parent
        while function is not None and function.type not in _SCRIPT_FUNCTIONS:
            function = function.parent
        if function is None:
            continue
        rows = (function.start_point.row + 1, function.end_point.row + 1)
        if any(rows[0] <= line <= rows[1] for line in taken):
            continue
        written = methods(function)
        if not written:
            if "GET" in declared:
                unwritten.append((node, declared["GET"][0]))
            continue
        for method in sorted(written & set(declared)):
            found = True
            context.request(
                node, method, openapi_fetch_url("", declared[method][0]), "openapi-spec"
            )
    if found:
        for node, path in unwritten:
            context.request(node, "GET", openapi_fetch_url("", path), "openapi-spec")


_SPEC_METHODS = frozenset(openapi_specs.HTTP_METHODS)


def extract_web(
    tree,
    content,
    repository_id,
    file,
    definitions,
    language,
    *,
    package=None,
    nest=None,
    externals=None,
    calls_of=None,
    mounts=None,
    mount_middleware=None,
    parameter_routers=None,
    axios_imported=None,
    go_routes=None,
    go_mux_handlers=None,
    python_router_of=None,
    script_route_of=None,
    script_router_value=None,
    script_mount=None,
    fastify_route_of=None,
    client_of=None,
    script_base_of=None,
    spec_operations=None,
    typed_routers=None,
    ts_rest_routes=None,
    route_object=None,
):
    """Routes, requests and unread facts of one non-Java source file.

    ``nest`` is the (global prefix, unread reason) of the NestJS application
    a TypeScript file belongs to; ``externals`` the values of names the file
    imports or has defined (``script_constants``); ``calls_of(name)`` the
    calls of its module-level function ``name`` with their arguments, for
    JavaScript/TypeScript requests built from that function's parameters;
    ``mounts`` the full prefixes of a file's mounted Python or Express
    routers by name (``compose_python_prefixes``,
    ``compose_express_prefixes``); ``axios_imported`` the base URLs of the
    axios instances a script imports by name (``axios_imports``);
    ``go_routes`` the Go file's router routes from the type checker,
    {(line, column, method): (GoRoute, handler declaration id)}, and
    ``go_mux_handlers`` its net/http ServeMux handlers from the type checker,
    {(line, column): handler declaration id};
    ``python_router_of(file, receiver node)`` the (framework, full prefixes)
    of a router another Python module defines, as the SCIP index resolves
    the receiver name (``_python_router_resolver``), or None;
    ``script_route_of(file, property node)`` the (framework, method) of a
    JavaScript/TypeScript route registration method the SCIP index resolves
    the called name to (``_script_route_resolver``), or None;
    ``script_router_value(value node)`` the router library of a value the
    index resolves to a router constructor (``new Hono()``), or None;
    ``script_mount(property node)`` whether the index resolves a called name
    to a router library's mount method (Hono's ``route``);
    ``fastify_route_of(file, call, member)`` the (verb, prefixes) of a
    Fastify route call (``fastify.FastifyPlugins.route_of``), or None;
    ``ts_rest_routes(file, call)`` the routes a ts-rest server's router call
    implements (``ts_rest.TsRest.routes``), or None;
    ``route_object(file, node)`` the (method, path) of the route object a
    node gives (``ts_rest.TsRest.route_object``), or None;
    ``client_of(file, name node)`` the HTTP client library (``requests``,
    ``httpx``, ``aiohttp``, ``axios``) whose request method the index
    resolves a called name to (``_client_resolver``), or None;
    ``script_base_of(file, class node)`` the (file, class node, folder) of
    the class another module declares that a script class of ``file``
    extends (``ScriptCalls.base_of``), or None;
    ``spec_operations`` the operations of the repository's OpenAPI
    documents (``openapi_specs.operations``), for clients generated from
    them (``spec_requests``); ``typed_routers`` the Python routers the
    index types (``typed_python_routers``)."""
    context = _Context(
        tree, content, repository_id, file, definitions, language, externals
    )
    context.calls_of = calls_of
    context.mounts = mounts or {}
    context.mount_middleware = mount_middleware or {}
    context.parameter_routers = parameter_routers or {}
    context.python_router_of = python_router_of
    context.typed_routers = typed_routers or {}
    context.script_route_of = script_route_of
    context.script_router_value = script_router_value
    context.script_mount = script_mount
    context.fastify_route_of = fastify_route_of
    context.ts_rest_routes = ts_rest_routes
    context.route_object = route_object
    context.client_of = client_of
    context.script_base_of = script_base_of
    if language == "python":
        extract_python(context)
    elif language in ("javascript", "typescript"):
        extract_javascript(context, nest, axios_imported)
        spec_requests(context, spec_operations)
    elif language == "go":
        extract_go(context, package or ({}, {}), go_routes or {}, go_mux_handlers)
    return context.routes, context.requests, context.unread
