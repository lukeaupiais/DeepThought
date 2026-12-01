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
