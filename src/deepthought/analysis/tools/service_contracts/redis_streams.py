"""Redis streams used as queues, in every language with a Redis client.

A producer appends to a stream (XADD) and a consumer reads it (XREAD,
XREADGROUP) or works its consumer group (XGROUP CREATE, XACK, XCLAIM,
XAUTOCLAIM). The stream's key is the queue: one MessageDestination with
broker ``redis-stream``, a namespace of its own (a list or a pub/sub channel
of the same name is another thing). These are the Redis commands as the
server documents them; each client exposes them as methods of its client,
compared here without case or underscores, with the argument shapes its
documentation gives:

- go-redis: ``XAdd(ctx, &XAddArgs{Stream: k})``, ``XRead``/``XReadGroup``
  with ``Streams: []string{k..., id...}`` (the keys are the first half),
  ``XAck``/``XGroupCreate``/``XGroupCreateMkStream(ctx, k, ...)``, and
  ``XClaimArgs``/``XAutoClaimArgs{Stream: k}``;
- redis-py: ``xadd(k, ...)``, ``xack``/``xgroup_create``/``xclaim``/
  ``xautoclaim(k, ...)``, ``xread(streams)`` and ``xreadgroup(group,
  consumer, streams)`` where ``streams`` maps each key to an id;
- node-redis: ``xAdd``/``xAck``/``xGroupCreate``/``xClaim``/
  ``xAutoClaim(k, ...)``, ``xRead(streams)`` and ``xReadGroup(group,
  consumer, streams)`` where ``streams`` is ``{key, id}`` or an array of
  them;
- ioredis: ``xadd``/``xack``/``xclaim``/``xautoclaim(k, ...)``,
  ``xgroup("CREATE", k, ...)``, and ``xread``/``xreadgroup(...,
  "STREAMS", k..., id...)`` (the keys are the first half after STREAMS).

Which call is a client's method is decided by the language's type facts:
go/types for Go, the SCIP index for JavaScript, TypeScript and Python.
"""

BROKER = "redis-stream"
CLIENT = "redis-stream"

# command -> role of the commands whose first argument (after a Go context)
# is the stream's key.
_KEYED = {
    "xadd": "publish",
    "xack": "consume",
    "xgroupcreate": "consume",
    "xgroupcreatemkstream": "consume",
    "xclaim": "consume",
    "xautoclaim": "consume",
}
# Commands reading streams whose keys come in a streams argument.
_READS = frozenset({"xread", "xreadgroup"})
# go-redis argument structs -> (role, field holding the key or keys).
GO_LITERALS = {
    "XAddArgs": ("publish", "Stream"),
    "XReadArgs": ("consume", "Streams"),
    "XReadGroupArgs": ("consume", "Streams"),
    "XClaimArgs": ("consume", "Stream"),
    "XAutoClaimArgs": ("consume", "Stream"),
}


def normal(method):
    return method.replace("_", "").lower()


def is_command(method):
    name = normal(method)
    return name in _KEYED or name in _READS or name == "xgroup"


def go_arguments(method):
    """((role, argument index), ...) of a go-redis method taking the key
    after its context; the others take an argument struct (GO_LITERALS)."""
    name = normal(method)
    if name in _KEYED and name != "xadd" and name not in ("xclaim", "xautoclaim"):
        return ((_KEYED[name], 1),)
    return ()


def first_half(keys_and_ids):
    """The keys of a STREAMS list: its first half, or None when it is not
    of even length."""
    if keys_and_ids is None or len(keys_and_ids) % 2:
        return None
    return keys_and_ids[: len(keys_and_ids) // 2]


def python_targets(method, positional, keywords):
    """[(role, kind, node)] of a redis-py stream call: kind "key" for a key
    expression, "mapping" for a dict whose keys are stream keys."""
    name = normal(method)
    if name in _KEYED:
        node = positional[0] if positional else keywords.get("name")
        return [(_KEYED[name], "key", node)]
    if name == "xread":
        node = positional[0] if positional else keywords.get("streams")
        return [("consume", "mapping", node)]
    if name == "xreadgroup":
        node = positional[2] if len(positional) > 2 else keywords.get("streams")
        return [("consume", "mapping", node)]
    return []


def script_targets(method, given, client, text):
    """[(role, kind, node or nodes)] of an ioredis or node-redis stream
    call with arguments ``given`` (``text(node)`` is a node's source): kind
    "key" for a key expression, "entries" for node-redis ``{key, id}``
    objects (one or an array), "tokens" for ioredis arguments after
    ``STREAMS`` (a list of nodes), and "subcommand" for ioredis ``xgroup``
    (its first argument names the subcommand, its second the key).
    node-redis takes ``commandOptions(...)`` before the arguments when
    given."""
    if (
        client != "ioredis"
        and given
        and given[0].type == "call_expression"
        and text(given[0].child_by_field_name("function")).rpartition(".")[2]
        == "commandOptions"
    ):
        given = given[1:]
    name = normal(method)
    if name in _KEYED:
        return [(_KEYED[name], "key", given[0] if given else None)]
    if name == "xgroup":
        return [("consume", "subcommand", given)]
    if name in _READS:
        if client == "ioredis":
            return [("consume", "tokens", given)]
        index = 0 if name == "xread" else 2
        return [("consume", "entries", given[index] if len(given) > index else None)]
    return []
