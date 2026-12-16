"""Calls on a datastore's client: the code that depends on a Redis server.

A Go call is a Redis use when the Go type checker says the method it calls
is go-redis's (github.com/redis/go-redis, github.com/go-redis/redis, any
major version) on one of its client types (a Client, ClusterClient, Ring,
Conn, transaction, pipeline or pub/sub connection), or go-redsync's (a
lock held in Redis). A JavaScript or TypeScript call is one when the SCIP
index (scip-typescript, run with the project's dependencies installed)
names the method it calls as one of a Redis client package's (ioredis,
node-redis, redlock), however the client reached the caller (an injected
constructor parameter, a factory's result, a field). A Python call is one
when the SCIP index (scip-python) names the method it calls as a method of
a class of a Redis client distribution (redis-py, including its asyncio and
cluster clients, aioredis, coredis, valkey).

Each use links the declaration around the call to the repository's one
``redis`` datastore: which server a client talks to is decided where the
client is built, which the uses do not see.
"""

from dataclasses import dataclass
import re

from ..brokers.messaging import _walk

# go-redis by its module paths, any major version, and go-redsync.
_GO_REDIS = re.compile(r"github\.com/(?:redis/go-redis|go-redis/redis)(?:/v\d+)?")
_GO_REDSYNC = re.compile(r"github\.com/go-redsync/redsync(?:/v\d+)?(?:/.*)?")
# go-redis's types that talk to the server; a command's result (StringCmd)
# is not a use of its own.
_GO_REDIS_CLIENTS = frozenset(
    {
        "Client",
        "ClusterClient",
        "Ring",
        "Conn",
        "Tx",
        "Pipeline",
        "Pipeliner",
        "UniversalClient",
        "Cmdable",
        "StatefulCmdable",
        "PubSub",
        "SentinelClient",
        "FailoverClient",
    }
)
# Import paths whose users go_facts must check (in modules requiring one).
# The datastores read here; a broker of the same name (Redis pub/sub) runs
# on one.
STORES = frozenset({"redis"})
GO_DATASTORE_MODULES = ("redis/go-redis", "go-redis/redis", "go-redsync/redsync")
# scip-typescript's symbol of a Redis client package's method:
# "scip-typescript npm ioredis 5.3.2 `built/Redis.d.ts`/Redis#get()."
_SCRIPT_METHOD = re.compile(
    r"scip-typescript npm (ioredis|redis|@redis/\S+|redlock) \S+ .*#(\w+)\(\)\.$"
)
# The packages, as package.json names them, whose clients reach Redis.
SCRIPT_PACKAGES = frozenset({"ioredis", "redis", "@redis/client", "redlock"})


@dataclass(frozen=True)
class DatastoreUse:
    """A call on a datastore client: ``file:line``, 0-based ``column``."""

    file: str
    line: int
    column: int
    store: str  # redis
    # go-redis | go-redsync | ioredis | node-redis | redlock | redis-py
    client: str
    method: str
    # Read from the type a class field or constructor parameter declares
    # (``redis: Redis`` with Redis imported from ioredis), not from the
    # index's symbol at the call.
    declared: bool = False


def go_uses(calls):
    """DatastoreUses of the ``go_facts`` GoCalls."""
    found = []
    for call in calls:
        declared = call.declared or ""
        if _GO_REDIS.fullmatch(declared):
            if call.receiver is None or call.receiver[1] not in _GO_REDIS_CLIENTS:
                continue
            client = "go-redis"
        elif _GO_REDSYNC.fullmatch(declared):
            client = "go-redsync"
        else:
            continue
        found.append(
            DatastoreUse(
                call.file, call.line, call.column, "redis", client, call.method
            )
        )
    return found


@dataclass(frozen=True)
class DatastoreAddress:
    """Where a datastore client is built from a value the deployment sets:
    a configuration key path (``config``: "redis.address") or an
    environment variable (``env``)."""

    file: str
    line: int
    store: str
    client: str
    source: str  # config | env
    key: str
    # With an environment variable: the text the code uses when it is
    # unset, when the code gives one (a tag's default, a helper's fallback).
    default: str | None = None


# go-redis's option types and the fields that hold a server address.
_GO_REDIS_OPTIONS = {
    "Options": ("Addr",),
    "ClusterOptions": ("Addrs",),
    "UniversalOptions": ("Addrs",),
    "FailoverOptions": ("SentinelAddrs",),
    "RingOptions": ("Addrs",),
}


def go_addresses(literals):
    """DatastoreAddresses of go-redis option literals (``go_facts``
    GoLiterals) whose address is a configuration field or an environment
    lookup."""
    found = []
    for literal in literals:
        package, name = literal.type
        if not _GO_REDIS.fullmatch(package) or name not in _GO_REDIS_OPTIONS:
            continue
        for key, value in literal.elements:
            if key not in _GO_REDIS_OPTIONS[name]:
                continue
            # Keyed by the chain's json or yaml tags or names (field), as
            # the configuration reads are; else, when a decoder filling the
            # type keys it by another tag (mapstructure), as it does.
            if value.field or value.config:
                found.append(
                    DatastoreAddress(
                        literal.file,
                        literal.line,
                        "redis",
                        "go-redis",
                        "config",
                        value.field or value.config,
                    )
                )
            if value.env:
                found.append(
                    DatastoreAddress(
                        literal.file,
                        literal.line,
                        "redis",
                        "go-redis",
                        "env",
                        value.env,
                        value.default,
                    )
                )
    return found


def go_module_uses_datastore(go_mod_text):
    """Whether a go.mod requires a datastore client read here."""
    return any(path in go_mod_text for path in GO_DATASTORE_MODULES)


def script_candidates(tree, content, file):
    """(file, call node, method name node) of the method calls of one
    JavaScript or TypeScript file."""
    found = []
    for node in _walk(tree.root_node):
        if node.type != "call_expression":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "member_expression":
            continue
        name = callee.child_by_field_name("property")
        if name is not None:
            found.append((file, node, name))
    return found


# Redis client classes, as the packages export them.
_SCRIPT_CLIENT_PACKAGES = {
    "ioredis": "ioredis",
    "redis": "node-redis",
    "@redis/client": "node-redis",
}


def script_declared_uses(tree, content, file):
    """DatastoreUses of the Redis clients a class holds in a field or a
    constructor parameter property whose declared type is a class imported
    from ioredis or node-redis (``@inject(Redis) protected redis: Redis``):
    each method call on ``this.<field>`` (``this.redis.get(k)``), and each
    place the client is handed on (an argument, an array element, an object
    property value: ``new Redlock([this.redis])``, ``{ storeClient:
    this.redis }``, method ``passed``). Read from the declarations when the
    index names no method there (the client's package was not installed,
    or the client came through a dependency-injection token)."""
    from deepthought.analysis.adapters.frameworks.connect.clients import imports

    imported = imports(tree.root_node, content)
    clients = {
        local: _SCRIPT_CLIENT_PACKAGES[module]
        for local, (module, _) in imported.items()
        if module in _SCRIPT_CLIENT_PACKAGES
    }
    if not clients:
        return []

    def text(node):
        return content[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def declared_client(annotation):
        if annotation is None:
            return None
        names = [
            n for n in _walk(annotation) if n.type in ("type_identifier", "identifier")
        ]
        return clients.get(text(names[0])) if len(names) == 1 else None

    uses = []
    for body in _walk(tree.root_node):
        if body.type != "class_body":
            continue
        fields = {}
        for member in body.named_children:
            if member.type in ("public_field_definition", "field_definition"):
                name = member.child_by_field_name("name")
                client = declared_client(member.child_by_field_name("type"))
                if name is not None and client:
                    fields[text(name)] = client
            elif member.type == "method_definition":
                name = member.child_by_field_name("name")
                parameters = member.child_by_field_name("parameters")
                if name is None or text(name) != "constructor" or parameters is None:
                    continue
                for parameter in parameters.named_children:
                    if not any(
                        c.type in ("accessibility_modifier", "readonly")
                        or text(c) == "readonly"
                        for c in parameter.children
                    ):
                        continue
                    pattern = parameter.child_by_field_name("pattern")
                    client = declared_client(parameter.child_by_field_name("type"))
                    if pattern is not None and client:
                        fields[text(pattern)] = client
        if not fields:
            continue
        for node in _walk(body):
            if node.type != "member_expression":
                continue
            target = node.child_by_field_name("object")
            field = node.child_by_field_name("property")
            if target is None or field is None or target.type != "this":
                continue
            client = fields.get(text(field))
            if client is None:
                continue
            parent = node.parent
            if (
                parent is not None
                and parent.type == "member_expression"
                and parent.child_by_field_name("object") == node
                and parent.parent is not None
                and parent.parent.type == "call_expression"
                and parent.parent.child_by_field_name("function") == parent
            ):
                method = parent.child_by_field_name("property")
                call = parent.parent
                uses.append(
                    DatastoreUse(
                        file,
                        call.start_point[0] + 1,
                        call.start_point[1],
                        "redis",
                        client,
                        text(method),
                        True,
                    )
                )
            elif parent is not None and (
                parent.type in ("arguments", "array")
                or (
                    parent.type == "pair"
                    and parent.child_by_field_name("value") == node
                )
            ):
                uses.append(
                    DatastoreUse(
                        file,
                        node.start_point[0] + 1,
                        node.start_point[1],
                        "redis",
                        client,
                        "passed",
                        True,
                    )
                )
    return uses


# scip-python's symbol of a method of a Redis client distribution's class:
# "scip-python python redis 8.2.0 `redis.commands.core`/ListCommands#rpush()."
_PYTHON_METHOD = re.compile(
    r"scip-python python (redis|aioredis|coredis|valkey) \S+ .*#(\w+)\(\)\.$"
)


def python_candidates(tree, content, file):
    """(file, call node, method name node) of the method calls
    (``x.m(...)``) of one Python file."""
    found = []
    for node in _walk(tree.root_node):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        name = callee.child_by_field_name("attribute")
        if name is not None:
            found.append((file, node, name))
    return found


def python_uses(found, indexed):
    """DatastoreUses of the Python candidates the SCIP index resolves to a
    method of a Redis client distribution's class."""
    uses = []
    for file, node, name in found:
        symbols = indexed.symbols(file, name.start_point[0] + 1, name.start_point[1])
        matched = next(filter(None, map(_PYTHON_METHOD.match, symbols or ())), None)
        if matched is None:
            continue
        uses.append(
            DatastoreUse(
                file,
                node.start_point[0] + 1,
                node.start_point[1],
                "redis",
                "redis-py",
                matched.group(2),
            )
        )
    return uses


# scip-python's symbols of a Redis client being built: a client or pool
# class of a Redis client distribution (its constructor or ``from_url``)
# and the distributions' module-level ``from_url``.
_PYTHON_CONSTRUCTOR = re.compile(
    r"scip-python python (?:redis|aioredis|coredis|valkey) \S+ \S+/"
    r"(?:(Redis|StrictRedis|RedisCluster|Valkey|ValkeyCluster|"
    r"ConnectionPool|BlockingConnectionPool)#(?:(from_url)\(\)\.|__init__\(\)\.)?"
    r"|(from_url)\(\)\.)$"
)
# Where the clients take the server's address, as redis-py documents it:
# ``from_url(url)``; ``Redis(host, port, ...)`` and the keywords host, port
# and unix_socket_path (RedisCluster's host and port; a pool's are its
# connection keywords).
_PYTHON_ADDRESS_KEYWORDS = ("url", "host", "port", "unix_socket_path", "path")
_PYTHON_ADDRESS_POSITIONS = {"from_url": 1, "Redis": 2, "StrictRedis": 2, "Valkey": 2}


def python_constructions(tree, content, file):
    """(file, call node, callee name node, content) of each call of one
    Python file: the sites that may build a Redis client."""
    found = []
    for node in _walk(tree.root_node):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is not None and callee.type == "attribute":
            callee = callee.child_by_field_name("attribute")
        if callee is not None and callee.type == "identifier":
            found.append((file, node, callee, content))
    return found


def python_addresses(found, indexed, reads, sources):
    """DatastoreAddresses of the Python calls the SCIP index resolves to
    building a Redis client: each environment variable the address
    arguments are read from (``python_constants.variables_of``)."""
    from ..values.python_constants import variables_of

    addresses = []
    for file, node, name, content in found:
        symbols = indexed.symbols(file, name.start_point[0] + 1, name.start_point[1])
        matched = next(
            filter(None, map(_PYTHON_CONSTRUCTOR.match, symbols or ())), None
        )
        if matched is None:
            continue
        kind = "from_url" if matched.group(2) or matched.group(3) else matched.group(1)
        arguments = node.child_by_field_name("arguments")
        selected = []
        positional = 0
        for argument in arguments.named_children if arguments is not None else ():
            if argument.type == "keyword_argument":
                key = argument.child_by_field_name("name")
                if key is not None and key.text.decode() in _PYTHON_ADDRESS_KEYWORDS:
                    selected.append(argument.child_by_field_name("value"))
            elif argument.type not in ("comment", "list_splat", "dictionary_splat"):
                if positional < _PYTHON_ADDRESS_POSITIONS.get(kind, 0):
                    selected.append(argument)
                positional += 1
        variables = set()
        for value in selected:
            if value is not None:
                variables |= variables_of(file, value, indexed, reads, sources)
        for variable in sorted(variables):
            addresses.append(
                DatastoreAddress(
                    file,
                    node.start_point[0] + 1,
                    "redis",
                    "redis-py",
                    "python-env",
                    variable,
                )
            )
    return addresses


def script_uses(found, indexed):
    """DatastoreUses of the candidates the SCIP index (``ScipReferences``)
    resolves to a Redis client package's method."""
    uses = []
    for file, node, name in found:
        symbols = indexed.symbols(file, name.start_point[0] + 1, name.start_point[1])
        matched = next(filter(None, map(_SCRIPT_METHOD.match, symbols or ())), None)
        if matched is None:
            continue
        package = matched.group(1)
        client = package if package in ("ioredis", "redlock") else "node-redis"
        uses.append(
            DatastoreUse(
                file,
                node.start_point[0] + 1,
                node.start_point[1],
                "redis",
                client,
                matched.group(2),
            )
        )
    return uses


# scip-typescript's symbols of a Redis client constructor: ioredis's
# ``new Redis(...)``/``new Cluster(...)`` (the class or its constructor) and
# node-redis's ``createClient(...)``/``createCluster(...)``.
_SCRIPT_CONSTRUCTOR = re.compile(
    r"scip-typescript npm (ioredis|redis|@redis/\S+) \S+ "
    r".*/(?:(Redis|Cluster)#(?:`<constructor>`\(\)\.)?|(create(?:Client|Cluster))\(\)\.)$"
)
# Where each client constructor takes the server's address, as the
# libraries document it: (argument shape, option path) pairs. ioredis's
# ``new Redis(port, host)``, ``new Redis(url)`` and ``new Redis({host, port,
# path})``; ``new Cluster([node, ...])`` with each node a URL or ``{host,
# port}``; node-redis's ``createClient({url, socket: {host, port, path}})``
# and ``createCluster({rootNodes: [{url, socket}]})``.
_IOREDIS_OPTIONS = (("host",), ("port",), ("path",))
_NODE_REDIS_OPTIONS = (
    ("url",),
    ("socket", "host"),
    ("socket", "port"),
    ("socket", "path"),
)
_SCRIPT_FUNCTIONS = (
    "function_declaration",
    "function_expression",
    "arrow_function",
    "method_definition",
    "generator_function_declaration",
)


def script_constructions(tree, content, file):
    """(file, call node, callee name node) of each ``new X(...)`` and
    ``f(...)``/``o.f(...)`` call of one JavaScript or TypeScript file: the
    sites that may build a Redis client, directly or through a factory."""
    found = []
    for node in _walk(tree.root_node):
        if node.type == "new_expression":
            callee = node.child_by_field_name("constructor")
        elif node.type == "call_expression":
            callee = node.child_by_field_name("function")
        else:
            continue
        if callee is not None and callee.type == "member_expression":
            callee = callee.child_by_field_name("property")
        if callee is not None and callee.type in ("identifier", "property_identifier"):
            found.append((file, node, callee, content))
    return found


def _enclosing_function(node):
    current = node.parent
    while current is not None and current.type not in _SCRIPT_FUNCTIONS:
        current = current.parent
    return current


def _function_name(function):
    """The name node of a function declaration or method, or of the
    variable an arrow function or function expression is bound to."""
    if function is None:
        return None
    name = function.child_by_field_name("name")
    if name is not None:
        return name
    parent = function.parent
    if parent is not None and parent.type == "variable_declarator":
        return parent.child_by_field_name("name")
    return None


def _declared_value(identifier, content):
    """The value of the one declaration of ``identifier``'s name (as a
    plain name or inside a destructuring pattern) in its function, else in
    the enclosing ones."""
    name = content[identifier.start_byte : identifier.end_byte]
    top = identifier
    while top.parent is not None:
        top = top.parent
    scope = _enclosing_function(identifier)
    while True:
        root = scope if scope is not None else top
        values = []
        for node in _walk(root):
            if node.type != "variable_declarator" or (
                _enclosing_function(node) != scope
            ):
                continue
            pattern = node.child_by_field_name("name")
            if pattern is not None and any(
                part.type
                in (
                    "identifier",
                    "shorthand_property_identifier_pattern",
                )
                and content[part.start_byte : part.end_byte] == name
                for part in _walk(pattern)
            ):
                values.append(node.child_by_field_name("value"))
        if values:
            return values[0] if len(values) == 1 else None
        if scope is None:
            return None
        scope = _enclosing_function(scope)


def _chain(node, content):
    """The property names of a member chain ``a.b.c`` read from a name or
    ``this``, root first, or None."""
    parts = []
    while node.type == "member_expression":
        name = node.child_by_field_name("property")
        if name is None or name.type != "property_identifier":
            return None
        parts.append(content[name.start_byte : name.end_byte].decode())
        node = node.child_by_field_name("object")
    if node.type not in ("identifier", "this"):
        return None
    parts.append(content[node.start_byte : node.end_byte].decode())
    return parts[::-1]


def _property(node, name, content):
    """The value of property ``name`` of an object literal, or None."""
    for item in node.named_children:
        if item.type == "pair":
            key = item.child_by_field_name("key")
            if key is not None and _text(key, content).strip("'\"") == name:
                return item.child_by_field_name("value")
        elif item.type == "shorthand_property_identifier":
            if _text(item, content) == name:
                return item
    return None


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode()


def _parameters(function, content):
    """{name: index} of a function's plain parameters."""
    found = {}
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        single = function.child_by_field_name("parameter")
        return {_text(single, content): 0} if single is not None else {}
    for index, item in enumerate(parameters.named_children):
        name = item.child_by_field_name("pattern") or item
        if name.type == "identifier":
            found[_text(name, content)] = index
    return found


def _chain_root(node):
    while node.type == "member_expression":
        node = node.child_by_field_name("object")
    return node


def _select(node, path, content, parameters, depth=0):
    """What the option ``path`` of ``node`` holds: ``("value", node)`` for
    an expression, ``("param", index, path)`` for an option of the
    enclosing function's parameter, or ``("chain", node, path)`` for an
    option of a configuration object read whole (``new Redis(config.cache)``
    with ``path`` ``host``: the key ``cache.host``)."""
    if node is None or depth > 4:
        return []
    if node.type == "parenthesized_expression" and node.named_children:
        return _select(node.named_children[0], path, content, parameters, depth)
    if node.type == "member_expression":
        parts = _chain(node, content)
        if (
            parts is not None
            and parts[0] in parameters
            and _declared_value(_chain_root(node), content) is None
        ):
            # opts.host, with opts the function's parameter.
            return [("param", parameters[parts[0]], (*parts[1:], *path))]
    if not path:
        if node.type in ("identifier", "shorthand_property_identifier"):
            name = _text(node, content)
            if name in parameters and _declared_value(node, content) is None:
                return [("param", parameters[name], ())]
        return [("value", node)]
    if node.type == "object":
        value = _property(node, path[0], content)
        return _select(value, path[1:], content, parameters, depth + 1)
    if node.type in ("identifier", "shorthand_property_identifier"):
        value = _declared_value(node, content)
        if value is not None:
            return _select(value, path, content, parameters, depth + 1)
        name = _text(node, content)
        if name in parameters:
            return [("param", parameters[name], tuple(path))]
        return []
    if node.type == "member_expression":
        return [("chain", node, tuple(path))]
    return []


def _address_options(call, kind, content, parameters):
    """The address parts a client constructor call is given (``_select``
    results), by the library's documented arguments."""
    arguments = call.child_by_field_name("arguments")
    if arguments is None:
        return []
    args = [a for a in arguments.named_children if a.type != "comment"]
    found = []

    def options(node, paths):
        for path in paths:
            found.extend(_select(node, list(path), content, parameters))

    def literal(node):
        """The object or array literal a node is, through its declaration."""
        seen = 0
        while node is not None and node.type == "identifier" and seen < 3:
            node, seen = _declared_value(node, content), seen + 1
        return node

    if kind == "Redis":
        for arg in args:
            shape = literal(arg)
            if shape is not None and shape.type == "object":
                options(arg, _IOREDIS_OPTIONS)
            else:
                found.extend(_select(arg, [], content, parameters))
    elif kind == "Cluster":
        nodes = literal(args[0]) if args else None
        for item in (
            nodes.named_children if nodes is not None and nodes.type == "array" else ()
        ):
            shape = literal(item)
            if shape is not None and shape.type == "object":
                options(item, _IOREDIS_OPTIONS)
            else:
                found.extend(_select(item, [], content, parameters))
    elif kind == "createClient":
        if args:
            options(args[0], _NODE_REDIS_OPTIONS)
    elif kind == "createCluster":
        roots = _select(args[0], ["rootNodes"], content, parameters) if args else []
        for root in roots:
            if root[0] != "value":
                continue
            shape = literal(root[1])
            for item in (
                shape.named_children
                if shape is not None and shape.type == "array"
                else ()
            ):
                options(item, _NODE_REDIS_OPTIONS)
    return found


def _value_reads(node, content, depth=0):
    """("config", key path) and ("env", name) of the configuration chains
    (``config.redis.address``) and ``process.env`` reads a value is built
    from, through the declared values of the names it uses. A chain is read
    whole (``config.redis.address`` in ``config.redis.address.split(":")``),
    without the method it calls."""
    found = set()
    for item in _walk(node):
        if item.type == "member_expression":
            parent = item.parent
            if parent is not None and parent.type == "member_expression":
                if parent.child_by_field_name("object") == item and not (
                    parent.parent is not None
                    and parent.parent.type == "call_expression"
                    and parent.parent.child_by_field_name("function") == parent
                ):
                    continue  # the longer chain is read instead
            if (
                parent is not None
                and parent.type == "call_expression"
                and parent.child_by_field_name("function") == item
            ):
                continue  # a method called, not a value
            found |= _chain_read(_chain(item, content))
        elif item.type in ("identifier", "shorthand_property_identifier") and depth < 2:
            parent = item.parent
            if parent is not None and parent.type == "member_expression":
                continue
            value = _declared_value(item, content)
            if value is not None:
                found |= _value_reads(value, content, depth + 1)
    return found


def _chain_read(parts, path=()):
    """The read a member chain (plus an option ``path`` below it) is."""
    if parts is None:
        return set()
    parts = [*parts, *path]
    if parts[:2] == ["process", "env"]:
        return {("env", parts[2])} if len(parts) == 3 else set()
    # Drop the configuration object: its name, or this and the field
    # holding it.
    keys = parts[2:] if parts[0] == "this" else parts[1:]
    return {("config", ".".join(keys).lower())} if len(keys) >= 2 else set()


def _reads(selected, content):
    found = set()
    for item in selected:
        if item[0] == "value":
            found |= _value_reads(item[1], content)
        elif item[0] == "chain":
            found |= _chain_read(_chain(item[1], content), item[2])
    return found


def script_addresses(found, indexed):
    """DatastoreAddresses of the Redis clients built where the SCIP index
    (``ScipReferences``) resolves a construction (``script_constructions``)
    to a Redis client constructor, or to a function of the repository that
    builds one from its parameters (``newRedisClient(opts)``). The address
    is what the library takes it from (``_address_options``: ioredis's
    host, port, path or URL, node-redis's url or socket), followed into the
    factory's arguments, and its deployed sources are the configuration
    chains and ``process.env`` reads that value is built from."""
    addresses = []

    def add(file, node, client, reads):
        for source, key in sorted(reads):
            addresses.append(
                DatastoreAddress(
                    file,
                    node.start_point[0] + 1,
                    "redis",
                    client,
                    f"script-{source}",
                    key,
                )
            )

    factories = {}
    for file, node, name, content in found:
        symbols = indexed.symbols(file, name.start_point[0] + 1, name.start_point[1])
        matched = next(
            filter(None, map(_SCRIPT_CONSTRUCTOR.match, symbols or ())), None
        )
        if matched is None:
            continue
        client = "ioredis" if matched.group(1) == "ioredis" else "node-redis"
        kind = matched.group(2) or matched.group(3)
        function = _enclosing_function(node)
        parameters = _parameters(function, content) if function is not None else {}
        selected = _address_options(node, kind, content, parameters)
        add(file, node, client, _reads(selected, content))
        declared = _function_name(function)
        if declared is not None:
            site = (file, declared.start_point[0] + 1, declared.start_point[1])
            refs = [item[1:] for item in selected if item[0] == "param"]
            factories.setdefault(site, (client, set()))[1].update(refs)
    for file, node, name, content in found:
        defined = indexed.definition_sites(
            file, name.start_point[0] + 1, name.start_point[1]
        )
        site = next((d for d in defined or () if d in factories), None)
        if site is None:
            continue
        client, refs = factories[site]
        arguments = node.child_by_field_name("arguments")
        args = (
            [a for a in arguments.named_children if a.type != "comment"]
            if arguments is not None
            else []
        )
        reads = set()
        for index, path in refs:
            if index < len(args):
                reads |= _reads(_select(args[index], list(path), content, {}), content)
        add(file, node, client, reads)
    return addresses
