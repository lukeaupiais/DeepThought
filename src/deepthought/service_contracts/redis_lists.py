"""Redis lists used as queues, in every language with a Redis client.

A producer pushes onto a list (LPUSH, RPUSH, and their X forms) and a
consumer pops from it (LPOP, RPOP, the blocking BLPOP and BRPOP, and the
moves LMOVE, BLMOVE, RPOPLPUSH, BRPOPLPUSH, which pop one list and push
another). The list's key is the queue: one MessageDestination with broker
``redis-list``, a namespace of its own (a pub/sub channel of the same name
is another thing). These are the Redis commands as the server documents
them; each client library exposes them as methods of its client (go-redis
``LPush``, ioredis ``lpush``, node-redis ``lPush``, redis-py ``lpush``),
compared here without case or underscores. Which call is a client's method
is decided by the language's type facts: go/types for Go, the SCIP index
for JavaScript, TypeScript and Python.

The key is the command's key argument as each language's front end folds
it (a constant, or an array of them). In Go every command takes a context
first, and the blocking pops take the timeout before their keys.
"""

import re

# command -> (role, key index, moved-to index or None), arguments counted
# after a Go context.
LIST_COMMANDS = {
    "lpush": ("publish", 0, None),
    "rpush": ("publish", 0, None),
    "lpushx": ("publish", 0, None),
    "rpushx": ("publish", 0, None),
    "lpop": ("consume", 0, None),
    "rpop": ("consume", 0, None),
    "blpop": ("consume", 0, None),
    "brpop": ("consume", 0, None),
    "lmove": ("consume", 0, 1),
    "blmove": ("consume", 0, 1),
    "rpoplpush": ("consume", 0, 1),
    "brpoplpush": ("consume", 0, 1),
}
BROKER = "redis-list"
CLIENT = "redis-list"


def command(method):
    """(role, key index, moved-to index) of a client method, else None."""
    return LIST_COMMANDS.get(method.replace("_", "").lower())


def go_arguments(method):
    """((role, argument index), ...) of a go-redis method: a context first,
    and BLPop/BRPop take the timeout before their keys."""
    found = command(method)
    if found is None:
        return ()
    role, key, moved = found
    if method.lower() in ("blpop", "brpop"):
        return ((role, 2),)
    out = [(role, key + 1)]
    if moved is not None:
        out.append(("publish", moved + 1))
    return tuple(out)


def script_arguments(method):
    """((role, argument index), ...) of a JavaScript, TypeScript or Python
    client method."""
    found = command(method)
    if found is None:
        return ()
    role, key, moved = found
    out = [(role, key)]
    if moved is not None:
        out.append(("publish", moved))
    return tuple(out)


# scip-python's symbol of a method of a Redis client distribution's class:
# "scip-python python redis 8.2.0 `redis.commands.core`/ListCommands#rpush()."
_PYTHON_METHOD = re.compile(
    r"scip-python python (redis|aioredis|coredis|valkey) \S+ .*#(\w+)\(\)\.$"
)


def python_endpoints(
    file, tree, content, symbols, repository_id, definitions, calls_of=None
):
    """(MessageEndpoints, MessageUnreads) of one Python file's list and
    stream commands (``redis_streams``): each ``x.m(...)`` the scip-python
    index (``symbols(file, line, column)``) names as a Redis client's
    method, keyed by the constant (or list or tuple of constants) its key
    argument folds to, or by the keys of a streams dict. A key built from
    parameters of the function around the call takes each value the
    function's callers pass (``calls_of``, ``fold_through_calls``)."""
    from . import redis_streams
    from .folding import ITEMS, PLACEHOLDER, Folder, lists_fold
    from .messaging import MessageUnread, _Sites, _walk
    from .script_constants import fold_through_calls

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder("python", tree.root_node, content)

    def keys(node):
        if node is None:
            return None
        if node.type in ("list", "tuple"):
            found = [keys(item) for item in node.named_children]
            if not found or any(k is None for k in found):
                return None
            return [k for item in found for k in item]
        value = folder.evaluate(node)
        if isinstance(value, str) and value and PLACEHOLDER not in value:
            return [value]
        return None

    def folded_keys(node):
        """[(keys or None, calls)] of a key argument: as ``keys`` gives it,
        or, when that is unknown, each value callers of the function
        around it give."""
        found = keys(node)
        if found is not None or node is None or calls_of is None:
            return [(found, ())]

        def compute(f):
            value = f.evaluate(node)
            return value if isinstance(value, str) else PLACEHOLDER

        with lists_fold():
            values = fold_through_calls(folder, compute, calls_of)
        return [
            (
                [v for v in value.split(ITEMS) if v]
                if value and PLACEHOLDER not in value
                else None,
                calls,
            )
            for value, calls in values
        ]

    def mapping_keys(node):
        if node is None or node.type != "dictionary":
            return None
        found = []
        for pair in node.named_children:
            if pair.type != "pair":
                return None
            key = keys(pair.child_by_field_name("key"))
            if key is None:
                return None
            found.extend(key)
        return found or None

    for node in _walk(tree.root_node):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        name = callee.child_by_field_name("attribute")
        method = content[name.start_byte : name.end_byte].decode("utf-8", "replace")
        listed = script_arguments(method)
        if not listed and not redis_streams.is_command(method):
            continue
        line, column = name.start_point[0] + 1, name.start_point[1]
        if not any(
            m and m.group(2) == method
            for m in map(_PYTHON_METHOD.match, symbols(file, line, column) or ())
        ):
            continue
        arguments = node.child_by_field_name("arguments")
        positional, keywords = [], {}
        for a in arguments.named_children if arguments else ():
            if a.type == "keyword_argument":
                key = a.child_by_field_name("name")
                keywords[content[key.start_byte : key.end_byte].decode()] = (
                    a.child_by_field_name("value")
                )
            elif a.type != "comment":
                positional.append(a)
        wanted = [
            (role, BROKER, CLIENT, found, calls)
            for role, index in listed
            for found, calls in folded_keys(
                positional[index] if index < len(positional) else None
            )
        ]
        for role, kind, target in redis_streams.python_targets(
            method, positional, keywords
        ):
            for found, calls in (
                folded_keys(target) if kind == "key" else [(mapping_keys(target), ())]
            ):
                wanted.append(
                    (role, redis_streams.BROKER, redis_streams.CLIENT, found, calls)
                )
        missing = set()
        for role, broker, client, found, calls in wanted:
            if not found:
                # One unread per role, however many callers leave it unknown.
                if role in missing:
                    continue
                missing.add(role)
                sites.unread.append(
                    MessageUnread(
                        file, node.start_point[0] + 1, role, "destination_not_literal"
                    )
                )
                continue
            for key in dict.fromkeys(found):
                sites.add(node, role, broker, key, client, argument_from=calls)
    return sites.endpoints, sites.unread
