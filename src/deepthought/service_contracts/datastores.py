"""Calls on a datastore's client: the code that depends on a Redis server.

A Go call is a Redis use when the Go type checker says the method it calls
is go-redis's (github.com/redis/go-redis, github.com/go-redis/redis, any
major version) on one of its client types (a Client, ClusterClient, Ring,
Conn, transaction, pipeline or pub/sub connection), or go-redsync's (a
lock held in Redis). A JavaScript or TypeScript call is one when the SCIP
index (scip-typescript, run with the project's dependencies installed)
names the method it calls as one of a Redis client package's (ioredis,
node-redis, redlock), however the client reached the caller (an injected
constructor parameter, a factory's result, a field).

Each use links the declaration around the call to the repository's one
``redis`` datastore: which server a client talks to is decided where the
client is built, which the uses do not see.
"""

from dataclasses import dataclass
import re

from .messaging import _walk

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
    client: str  # go-redis | go-redsync | ioredis | node-redis | redlock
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
            if value.field:
                found.append(
                    DatastoreAddress(
                        literal.file,
                        literal.line,
                        "redis",
                        "go-redis",
                        "config",
                        value.field,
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
    from .connect_clients import imports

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
    r".*(?:/(?:Redis|Cluster)#(?:`<constructor>`\(\)\.)?|/create(?:Client|Cluster)\(\)\.)$"
)
# A key or variable that holds a server's address.
_ADDRESS_NAME = re.compile(
    r"(?i)(addr|address|host|hostname|url|uri|endpoint|server|servers|nodes|dsn)$"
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


def _address_reads(arguments, content, depth=0):
    """("config", key path) and ("env", name) of the configuration chains
    (``config.redis.address``) and ``process.env`` reads holding an
    address, in ``arguments`` and the declared values of the names it
    uses."""
    found = set()
    for node in _walk(arguments):
        if node.type == "member_expression":
            if node.parent is not None and node.parent.type == "member_expression":
                if node.parent.child_by_field_name("object") == node:
                    outer = _chain(node.parent, content)
                    if outer is not None and _ADDRESS_NAME.search(outer[-1]):
                        continue  # the longer chain is read instead
            parts = _chain(node, content)
            if parts is None or not _ADDRESS_NAME.search(parts[-1]):
                continue
            if parts[:2] == ["process", "env"] and len(parts) == 3:
                found.add(("env", parts[2]))
                continue
            # Drop the configuration object: its name, or this and the
            # field holding it.
            keys = parts[2:] if parts[0] == "this" else parts[1:]
            if len(keys) >= 2:
                found.add(("config", ".".join(keys).lower()))
        elif node.type in ("identifier", "shorthand_property_identifier") and depth < 2:
            parent = node.parent
            if parent is not None and parent.type == "member_expression":
                continue
            value = _declared_value(node, content)
            if value is not None:
                found |= _address_reads(value, content, depth + 1)
    return found


def script_addresses(found, indexed):
    """DatastoreAddresses of the Redis clients built where the SCIP index
    (``ScipReferences``) resolves a construction (``script_constructions``)
    to a Redis client constructor, or to a function of the repository that
    builds one (``newRedisClient(...)``): from the configuration chains and
    ``process.env`` reads holding an address that its arguments use."""
    built, factories = [], set()
    for file, node, name, content in found:
        symbols = indexed.symbols(file, name.start_point[0] + 1, name.start_point[1])
        matched = next(
            filter(None, map(_SCRIPT_CONSTRUCTOR.match, symbols or ())), None
        )
        if matched is None:
            continue
        package = matched.group(1)
        client = "ioredis" if package == "ioredis" else "node-redis"
        built.append((file, node, client, content))
        declared = _function_name(_enclosing_function(node))
        if declared is not None:
            factories.add(
                (file, declared.start_point[0] + 1, declared.start_point[1], client)
            )
    sites = {(f, line, column): client for f, line, column, client in factories}
    for file, node, name, content in found:
        defined = indexed.definition_sites(
            file, name.start_point[0] + 1, name.start_point[1]
        )
        client = next((sites[d] for d in defined or () if d in sites), None)
        if client is not None:
            built.append((file, node, client, content))
    addresses = []
    for file, node, client, content in built:
        arguments = node.child_by_field_name("arguments")
        if arguments is None:
            continue
        for source, key in sorted(_address_reads(arguments, content)):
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
    return addresses
