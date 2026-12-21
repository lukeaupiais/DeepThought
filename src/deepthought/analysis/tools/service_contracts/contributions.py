"""What language and framework plugins contribute to the service-contracts
tool.

``INDEXED_ROUTE_READERS``: a function ``read(sources, indexed, definitions,
repository_id, router_of=None, packages=None)`` that finds the routes a
framework declares in code, using the SCIP index to tell what each name is.
``sources`` holds only the files in the plugin's languages. ``router_of(file,
name)`` gives the (framework, prefixes) of the router object a name refers
to, among the routers the tool has read, else None. ``packages``
(``installed.InstalledPackages``) holds the source of the installed
packages, for routes a plugin package declares where the repository mounts
it. It returns ``(routes, unread)``: the ``Route``
facts found and an ``Unread`` for each declaration it could not read.

``FILE_ROUTE_READERS``: a function ``read(tree, content, repository_id,
file, definitions)`` that finds the routes one source file declares, from
its syntax tree alone. It is called for each file in the plugin's
languages and returns ``(routes, unread)`` as above.

``PROJECT_ROUTE_READERS``: for routes whose path depends on other files
(a router mounted elsewhere, a project's routes directory), a function
``prepare(root, sources)`` that scans the repository at ``root`` and the
sources in the plugin's languages (``(coverage, content, tree)``) and
returns ``None`` when the project does not use the framework, else a
function ``read(tree, content, repository_id, file, definitions)`` called
for each non-test file in those languages, returning ``(routes,
unread)``.

``MESSAGE_READERS``: for the message endpoints a framework declares
(topics and queues it publishes to or consumes from), a function
``prepare(root, sources, indexed, scope)`` given the repository root, the
non-test sources in the plugin's languages, the SCIP index and
``scope(file, language, tree, content)``, the context in which a file's
values fold (enter it while reading a file). It returns None when the
project does not use the framework, else ``read(file, tree, content,
indexed, repository_id, definitions)``, called for each of those sources
inside its scope, returning ``(endpoints, unread)``: the
``MessageEndpoint`` facts and an ``Unread`` for each site not read.

``GENERATED_CLIENTS``: a ``GeneratedClients`` for a code generator that
writes HTTP clients from an API spec of the repository. ``read(root,
files)``, given ``{file: content}`` of the sources in the plugin's
languages, returns ``(operations, unread)``: for each operation, the
generated function that sends it (``file``, ``line``, ``function``), its
``http_method`` and ``path``, and where the spec declares it
(``spec_file``, ``spec_line``); and an item with ``file``, ``line`` and
``reason`` for each one not read. Each operation becomes a request sent
by ``client``, in place of the requests that the ``replaces`` clients
make in the same generated file.

``WIRE_NAMES``: a ``WireNames`` for the documents the plugin's languages
serialize their types to. ``members(tree, content, line, sending)``,
given a parsed source file and the line naming a type declared in it,
returns ``[(member, line, name)]``: each field of the type that travels
in the document, the line declaring it and the name it travels under.
``sending`` tells whether the type is written or read. A member whose
fields the serializer flattens into the holder (an embedded type, or the
body entry of a map of replies by status code) is listed with name None,
member None for an embedded type; a field never sent is left out.
``fold_case``: the serializer matches names case-insensitively when it
reads a document. A framework plugin that renames fields gives
``rename(tree, content, line, members, sending, bases)`` instead of
``members`` (``bases()``: ``(tree, content, line, bases)`` of each
declaration of the repository the type extends, as the index resolves
them): it returns the members the language plugin read, with the names
the framework's serializer gives them (leaving out one whose name it
cannot tell), each entry keeping whatever follows its name (the file a
``declare`` entry carries); renames apply in the order the plugins loaded. A framework
plugin whose serializer builds fields the language does not declare as
fields gives ``declare(tree, content, line, sending, resolve)``,
returning more ``[(member, line, name, file)]``, where ``file`` is the
file declaring the member when that is not the type's own (a field
another class declares), else None. ``resolve(node)``, for a name node
of the type's file, gives ``(file, tree, content, line, resolve)`` of
each declaration of the repository the index resolves it to (with the
same function for that declaration's file). A language plugin whose code
maps documents to its types by hand gives ``mappers(tree, content,
resolve)``, returning ``[(name, line, start, end, returns, takes,
pairs)]`` for each function of the file that returns an object literal
whose properties it reads from one key each of its parameters: the name
of the function and the line of the name, its byte span, the (file, line)
of the repository's declarations its written return type and its
parameters' written types name, and the (property written, key read)
pairs (``payloads/wire_fields.mapped_names`` says when one counts).

``FIELD_TYPES``: ``read(references, trees, definition)`` for fields a
framework builds on a class of the plugin's languages that the language
does not declare with a type (a serializer's nested serializer field):
given the scip-python references, ``{file: (content, tree)}`` and the
class ``Definition``, it returns ``[(field, line, classes, unresolved)]``,
the repository class ``Definition``s each field holds and the count of
names the index could not resolve. The tool follows them as it follows
annotated fields.

``ROUTE_PAYLOADS``: a ``RoutePayloads`` for a framework whose routes say
the types of their request body and reply in code: ``framework``, the
name the framework's routes are recorded under (``Route.framework``), and
``read(references, trees, route, definitions)``, given the scip-python
references, ``{file: (content, tree)}`` of the Python sources, the route
and ``{id: Definition}``, returning ``(found, unresolved)``: for each type,
(direction, "request" or "response", its class ``Definition``, the body
key or None, and ``of``, (id of the repository's generic class, position)
whose type argument it is written as, else None, and the document path
the type sits under in the body as a tuple of field names, or None for the
whole body), and the count of names the index could not resolve;
``rules``, the evidence rule of each direction's edges.

``GO_ROUTERS``: a ``GoRouter`` for a Go HTTP router library: the import
``packages`` declaring its router types, the ``model`` of its API
(``go_routes.RouterModel``: the methods registering routes, where the path
and handler are among their arguments, groups and mounts) and the evidence
``rule`` of the routes it declares. A route is a call whose receiver the
Go type checker types as one of the model's router types.

``GO_HANDLER_BODIES``: a ``GoHandlerBodies`` for a Go library whose
handlers read their request body or write their reply through methods:
``calls`` maps (import path of the declaring package, receiver type,
method) to (direction, "request" or "response", index of the argument
holding the body); ``imports`` are the import path prefixes that mark a
file whose handlers may make such calls.

``URL_BUILDERS``: a ``UrlBuilder`` for a function or method of a web
framework that gives the path of a route from the route's name
(``reverse("articles:detail")``, ``app.url_path_for("get-article")``):
``symbol``, a pattern of the SCIP symbol the index resolves the called name
to; ``argument``, the index of the positional argument holding the name;
``keyword``, the keyword argument that may hold it instead. A request to
such a call's result reaches the route of that name
(``HttpRoute.registered_name``).

``CLIENT_METHODS``: a ``ClientMethod`` for an HTTP client, such as a web
framework's test client, whose request methods are named after the HTTP
method and take the URL first (``client.get(url)``, Python's
``client.request(method, url)``): ``symbol``, a pattern of the SCIP symbol
the index resolves the called method to; ``factory``, a pattern of the
symbol of a function whose result such methods are called on
(``request(app).get(url)``), for when the index does not resolve the
method; and the ``client`` name the requests are recorded under.

``SCRIPT_CLIENT_METHODS``: a ``ScriptClientMethod`` for a JavaScript or
TypeScript HTTP client whose request method is called with fetch's shape
(``send(url, {method, ...})``, GET without a method): ``symbol``, a
pattern of the SCIP symbol the index resolves the called name to, and
the ``client`` name the requests are recorded under.

``SCRIPT_REPLY_OBJECTS``: a ``ScriptReplyObject`` for a JavaScript or
TypeScript router library whose handlers are given a reply object and send
the reply body through it: the ``framework`` its routes are recorded
under, the position of the handler ``parameter`` holding the reply object,
the ``methods`` of that object whose first argument is the body
(``res.json(body)``, also on a chain such as ``res.status(201).json``),
and the ``property`` assigned the body (``ctx.body = body``), or None.

``SCRIPT_REQUEST_BODIES``: a ``ScriptRequestBody`` for a JavaScript or
TypeScript router library whose handlers are given a request object and
read the request body from it: the ``framework`` its routes are recorded
under, the position of the handler ``parameter`` holding the object, the
member ``path`` from it to the body (``req.body``: ``("body",)``), and,
when the last member is a method returning the body, the string
``argument`` it is called with (``c.req.valid("json")``), else None.

``NAME_CONVERTERS``: a ``NameConverters`` for a library of functions that
convert a name from one spelling to another (snake case to camel case and
the like), which a serializer may be told to call on every field name:
the top-level ``package`` and the dotted paths of its ``functions``. A
reference to one of them, under whatever module of the package re-exports
it, is resolved by importing it from the installed library and run on the
field names.
"""

import importlib
import re

from dataclasses import dataclass
from typing import Callable

from deepthought.core.plugins import plugin_registry

INDEXED_ROUTE_READERS = "service_contracts.indexed_route_readers"
FILE_ROUTE_READERS = "service_contracts.file_route_readers"
PROJECT_ROUTE_READERS = "service_contracts.project_route_readers"
MESSAGE_READERS = "service_contracts.message_readers"
GENERATED_CLIENTS = "service_contracts.generated_clients"
WIRE_NAMES = "service_contracts.wire_names"
ROUTE_PAYLOADS = "service_contracts.route_payloads"
GO_ROUTERS = "service_contracts.go_routers"
GO_HANDLER_BODIES = "service_contracts.go_handler_bodies"
SCRIPT_CLIENT_METHODS = "service_contracts.script_client_methods"
CLIENT_METHODS = "service_contracts.client_methods"
URL_BUILDERS = "service_contracts.url_builders"
SCRIPT_REPLY_OBJECTS = "service_contracts.script_reply_objects"
SCRIPT_REQUEST_BODIES = "service_contracts.script_request_bodies"
NAME_CONVERTERS = "service_contracts.name_converters"
FIELD_TYPES = "service_contracts.field_types"


@dataclass(frozen=True)
class GeneratedClients:
    read: Callable
    client: str
    replaces: frozenset[str]


@dataclass(frozen=True)
class WireNames:
    members: Callable | None = None
    fold_case: bool = False
    rename: Callable | None = None
    declare: Callable | None = None
    mappers: Callable | None = None


@dataclass(frozen=True)
class RoutePayloads:
    framework: str
    read: Callable
    rules: dict


@dataclass(frozen=True)
class GoRouter:
    packages: tuple[str, ...]
    model: object
    rule: object


@dataclass(frozen=True)
class GoHandlerBodies:
    calls: dict
    imports: tuple[str, ...]


@dataclass(frozen=True)
class UrlBuilder:
    symbol: re.Pattern
    argument: int = 0
    keyword: str | None = None


@dataclass(frozen=True)
class ClientMethod:
    symbol: re.Pattern
    client: str
    factory: re.Pattern | None = None


@dataclass(frozen=True)
class ScriptClientMethod:
    symbol: re.Pattern
    client: str


@dataclass(frozen=True)
class ScriptReplyObject:
    framework: str
    parameter: int
    methods: tuple[str, ...] = ()
    property: str | None = None


@dataclass(frozen=True)
class ScriptRequestBody:
    framework: str
    parameter: int
    path: tuple[str, ...]
    argument: str | None = None


@dataclass(frozen=True)
class NameConverters:
    package: str
    functions: tuple[str, ...]


def _values(point):
    return tuple(c.value for c in plugin_registry.contributions(point))


def route_payloads():
    """{framework: RoutePayloads} of the ``ROUTE_PAYLOADS`` readers."""
    return {c.framework: c for c in _values(ROUTE_PAYLOADS)}


def go_routers():
    return _values(GO_ROUTERS)


def go_handler_bodies():
    return _values(GO_HANDLER_BODIES)


def script_client_methods():
    return _values(SCRIPT_CLIENT_METHODS)


def client_methods():
    return _values(CLIENT_METHODS)


def url_builders():
    return _values(URL_BUILDERS)


def script_reply_objects():
    """{framework: ScriptReplyObject} of the ``SCRIPT_REPLY_OBJECTS``."""
    return {c.framework: c for c in _values(SCRIPT_REPLY_OBJECTS)}


def script_request_bodies():
    """{framework: (ScriptRequestBody, ...)} of the ``SCRIPT_REQUEST_BODIES``."""
    found = {}
    for body in _values(SCRIPT_REQUEST_BODIES):
        found.setdefault(body.framework, []).append(body)
    return {framework: tuple(bodies) for framework, bodies in found.items()}


def _attribute(path):
    module, _, name = path.rpartition(".")
    return getattr(importlib.import_module(module), name)


def name_converter(module, name):
    """The installed function ``name`` of ``module`` stands for when it is
    one of the name converters a plugin contributed, else None."""
    for converters in _values(NAME_CONVERTERS):
        if module != converters.package and not module.startswith(
            converters.package + "."
        ):
            continue
        try:
            found = _attribute(f"{module}.{name}")
        except (ImportError, AttributeError):
            continue
        if any(found is _attribute(path) for path in converters.functions):
            return found
    return None


def _readers(point):
    """``(languages, read)`` for each reader at ``point``, in the order the
    plugins loaded."""
    contributions = plugin_registry.contributions(point)
    return tuple(
        (plugin_registry.plugins[c.plugin].languages, c.value) for c in contributions
    )


def indexed_route_readers():
    return _readers(INDEXED_ROUTE_READERS)


def file_route_readers():
    return _readers(FILE_ROUTE_READERS)


def project_route_readers():
    return _readers(PROJECT_ROUTE_READERS)


def message_readers():
    return _readers(MESSAGE_READERS)


def client_generators():
    """``(plugin, languages, GeneratedClients)`` for each generator, in the
    order the plugins loaded."""
    contributions = plugin_registry.contributions(GENERATED_CLIENTS)
    return tuple(
        (c.plugin, plugin_registry.plugins[c.plugin].languages, c.value)
        for c in contributions
    )


def wire_names():
    return _readers(WIRE_NAMES)


def field_types():
    """``(languages, read)`` of the ``FIELD_TYPES`` readers."""
    return _readers(FIELD_TYPES)
