"""Message destinations of FastStream services, for each broker FastStream
supports: Kafka (``faststream.kafka``, ``faststream.confluent``), RabbitMQ
(``faststream.rabbit``), NATS (``faststream.nats``) and Redis
(``faststream.redis``).

FastStream's documented API is the same on every broker, router and its
FastAPI integration:

- ``@broker.subscriber(...)`` makes the function consume a destination;
- ``@broker.publisher(...)`` makes it publish what it returns, and
  ``pub = broker.publisher(...)`` gives an object whose ``publish`` sends;
- ``broker.publish(message, ...)`` (and ``publish_batch``, ``request``)
  sends one message.

What the arguments name depends on the broker: Kafka topics (positional;
``topic=``), NATS subjects (``subject``), Redis pub/sub channels
(``channel``) or, with ``list=``/``stream=``, a list or a stream, and
RabbitMQ queues and exchanges (``queue``, ``exchange``, ``routing_key``). A
queue, exchange or Redis destination may be a schema object
(``RabbitQueue(name, routing_key=...)``, ``RabbitExchange(name)``,
``PubSub(channel)``, ``ListSub(list)``, ``StreamSub(stream)``), written
inline or bound once to a name. A router constructed with ``prefix=``
prefixes every name its subscribers and publishers give (FastStream's own
routers; the FastAPI integration's ``prefix`` is the HTTP one).

RabbitMQ destinations are the ``exchange/routing-key`` text the other AMQP
readers use: a consumed queue ``q`` receives ``/q``, and the exchange it is
bound to keyed with the queue's routing key (else its name); a publish
goes to its exchange (else the default one) keyed with its routing key,
else its queue's name. A fanout exchange (``RabbitExchange(type=FANOUT)``)
ignores keys, so its queues and its publishes all meet at ``exchange/``; a
headers exchange routes by headers, and a binding key with ``*`` or ``#``
is a pattern: both are counted as unread.

Which call is FastStream's, which broker it belongs to, and which object a
name refers to in any module, is the scip-python index's answer (the
symbol at the method, the class or the name), never the text.
"""

import re

from deepthought.analysis.tools.service_contracts.values.folding import (
    PLACEHOLDER,
    Folder,
)
from deepthought.analysis.tools.service_contracts.jobs.python_jobs import (
    _arguments,
    _at,
    _named,
    _text,
    _walk,
)

_KINDS = "kafka|confluent|rabbit|nats|redis"
_METHOD = re.compile(
    rf"`faststream\.({_KINDS})(?:\.[\w.]+)?`/\w+#"
    r"(subscriber|publisher|publish|publish_batch|request)\(\)\.$"
)
_SCHEMA = re.compile(
    rf"`faststream\.({_KINDS})(?:\.[\w.]+)?`/"
    r"(RabbitQueue|RabbitExchange|PubSub|ListSub|StreamSub)#$"
)
_ROUTER = re.compile(rf"`faststream\.({_KINDS})(?:\.[\w.]+)?`/\w*Router#$")
_PUBLISHER_SENDS = frozenset({"publish", "request"})


def _kind_method(symbols, file, node):
    for symbol in _at(symbols, file, node):
        found = _METHOD.search(symbol)
        if found:
            return found.group(1), found.group(2)
    return None


def _key(file, symbol):
    return (file, symbol) if symbol.startswith("local") else symbol


def _literal(folder, node):
    if node is None:
        return None
    value = folder.evaluate(node)
    return value if isinstance(value, str) else PLACEHOLDER


class Declarations:
    """Schema objects, router prefixes and publisher objects bound once to
    a name in any analyzed file, keyed by the name's symbol."""

    def __init__(self):
        self.schemas = {}  # symbol -> (class, {field: text})
        self.prefixes = {}  # router symbol -> prefix text
        self.publishers = {}  # symbol -> (file, publisher call, folder, owner)

    def read(self, file, tree, content, indexed):
        folder = Folder("python", tree.root_node, content)
        for node in _walk(tree.root_node):
            if node.type != "assignment":
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is None or right is None or left.type != "identifier":
                continue
            if right.type != "call":
                continue
            defined = _at(indexed.defined, file, left) or _at(
                indexed.symbols, file, left
            )
            if not defined:
                continue
            symbol = _key(file, defined[0])
            callee = right.child_by_field_name("function")
            named = _named(callee)
            if named is None:
                continue
            at = _at(indexed.symbols, file, named)
            schema = next((m.group(2) for s in at if (m := _SCHEMA.search(s))), None)
            if schema is not None:
                self.schemas[symbol] = (schema, _schema_fields(schema, right, folder))
                continue
            if any(_ROUTER.search(s) and ".fastapi" not in s for s in at):
                # A router's prefix is its first argument.
                positional, keywords = _arguments(right)
                prefix = keywords.get("prefix", positional[0] if positional else None)
                self.prefixes[symbol] = (
                    "" if prefix is None else _literal(folder, prefix)
                )
                continue
            if callee.type == "attribute":
                found = _kind_method(indexed.symbols, file, named)
                if found is not None and found[1] == "publisher":
                    owner = _named(callee.child_by_field_name("object"))
                    self.publishers[symbol] = (file, right, folder, owner)

    def prefix(self, file, owner, indexed):
        if owner is None:
            return ""
        for symbol in _at(indexed.symbols, file, owner):
            key = _key(file, symbol)
            if key in self.prefixes:
                return self.prefixes[key]
        return ""

    def schema(self, file, node, folder, indexed):
        """(class, fields) of a schema object written inline or named."""
        if node is None:
            return None
        if node.type == "call":
            named = _named(node.child_by_field_name("function"))
            at = () if named is None else _at(indexed.symbols, file, named)
            schema = next((m.group(2) for s in at if (m := _SCHEMA.search(s))), None)
            if schema is None:
                return None
            return schema, _schema_fields(schema, node, folder)
        named = _named(node)
        if named is not None:
            for symbol in _at(indexed.symbols, file, named):
                key = _key(file, symbol)
                if key in self.schemas:
                    return self.schemas[key]
        return None


# The keyword naming each schema's destination (also its first positional).
_SCHEMA_NAME = {
    "RabbitQueue": "name",
    "RabbitExchange": "name",
    "PubSub": "channel",
    "ListSub": "list",
    "StreamSub": "stream",
}


def _schema_fields(schema, call, folder):
    positional, keywords = _arguments(call)
    name = keywords.get(_SCHEMA_NAME[schema], positional[0] if positional else None)
    fields = {"name": _literal(folder, name) or PLACEHOLDER}
    if schema == "RabbitQueue" and "routing_key" in keywords:
        fields["routing_key"] = _literal(folder, keywords["routing_key"])
    if schema == "RabbitExchange" and "type" in keywords:
        # ExchangeType.FANOUT or "fanout": what kind of routing it does.
        written = folder.evaluate(keywords["type"])
        if not isinstance(written, str) or PLACEHOLDER in written:
            written = keywords["type"].text.decode().rsplit(".", 1)[-1]
        fields["type"] = written.lower()
    if schema == "PubSub" and "pattern" in keywords:
        fields["pattern"] = keywords["pattern"].type == "true"
    return fields


def _given(positional, keywords, keyword, index):
    if keyword in keywords:
        return keywords[keyword]
    return positional[index] if index is not None and len(positional) > index else None


def destinations(kind, method, call, file, folder, indexed, declared, prefix):
    """[(role, broker, destination)] a FastStream call names; a destination
    of None is not read."""
    positional, keywords = _arguments(call)
    role = "consume" if method == "subscriber" else "publish"
    # Where the destination is among the positional arguments: the
    # decorators take it first, the sends after the message.
    first = 0 if method in ("subscriber", "publisher") else 1

    def name(node):
        if node is None:
            return None
        found = declared.schema(file, node, folder, indexed)
        if found is not None:
            return found[1]["name"]
        return _literal(folder, node)

    if kind in ("kafka", "confluent"):
        if method == "subscriber":
            topics = [n for n in positional]
            if not topics:
                return [(role, "kafka", None)]
            return [(role, "kafka", prefix + (name(n) or "")) for n in topics]
        topic = _given(positional, keywords, "topic", first)
        if topic is None:
            return [(role, "kafka", None)]
        return [(role, "kafka", prefix + (name(topic) or ""))]
    if kind == "nats":
        subject = _given(positional, keywords, "subject", first)
        if subject is None:
            return [(role, "nats", None)]
        return [(role, "nats", prefix + (name(subject) or ""))]
    if kind == "redis":
        for keyword, broker in (
            ("list", "redis-list"),
            ("stream", "redis-stream"),
        ):
            if keyword in keywords:
                return [(role, broker, prefix + (name(keywords[keyword]) or ""))]
        channel = _given(positional, keywords, "channel", first)
        if channel is None:
            return [(role, "redis", None)]
        found = declared.schema(file, channel, folder, indexed)
        if found is not None and found[0] == "ListSub":
            return [(role, "redis-list", prefix + found[1]["name"])]
        if found is not None and found[0] == "StreamSub":
            return [(role, "redis-stream", prefix + found[1]["name"])]
        if found is not None and found[1].get("pattern"):
            return [(role, "redis", None)]
        return [(role, "redis", prefix + (name(channel) or ""))]
    # RabbitMQ.
    queue_node = _given(positional, keywords, "queue", first)
    exchange_node = _given(positional, keywords, "exchange", first + 1)
    queue = declared.schema(file, queue_node, folder, indexed)
    if queue is not None:
        queue_name, routing_key = queue[1]["name"], queue[1].get("routing_key")
    else:
        queue_name, routing_key = _literal(folder, queue_node) or "", None
    if queue_name:
        queue_name = prefix + queue_name
    exchange = declared.schema(file, exchange_node, folder, indexed)
    exchange_name = (
        exchange[1]["name"]
        if exchange is not None
        else (_literal(folder, exchange_node) or "")
    )
    exchange_type = exchange[1].get("type", "direct") if exchange is not None else ""
    if exchange_type == "headers":
        # Routed by message headers, not by a key.
        return [(role, "amqp", ("headers_exchange",))]
    if role == "consume":
        if not queue_name:
            return [(role, "amqp", None)]
        found = [(role, "amqp", "/" + queue_name)]
        if exchange_type == "fanout":
            # Every queue bound to a fanout exchange gets every message.
            found.append((role, "amqp", exchange_name + "/"))
        elif exchange_name:
            key = routing_key or queue_name
            if "*" in key or "#" in key:
                found.append((role, "amqp", ("key_pattern",)))
            else:
                found.append((role, "amqp", f"{exchange_name}/{key}"))
        return found
    if exchange_type == "fanout":
        return [(role, "amqp", exchange_name + "/")]
    given_key = keywords.get("routing_key")
    key = _literal(folder, given_key) if given_key is not None else None
    key = key or routing_key or queue_name
    if not key:
        return [(role, "amqp", None)]
    return [(role, "amqp", f"{exchange_name}/{key}")]


def endpoints(file, tree, content, indexed, declared, repository_id, definitions):
    """(MessageEndpoints, MessageUnreads) of one Python file: a consume site
    at each subscriber function, a publish site at each publisher function,
    each broker send and each send of a publisher object."""
    from deepthought.analysis.tools.service_contracts.brokers.messaging import (
        MessageUnread,
        _Sites,
    )

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder("python", tree.root_node, content)

    def add(node, found, declaration_id=None):
        for role, broker, destination in found:
            if destination is None or isinstance(destination, tuple):
                reason = (
                    "destination_not_read" if destination is None else destination[0]
                )
                sites.unread.append(
                    MessageUnread(file, node.start_point[0] + 1, role, reason)
                )
                continue
            sites.add(
                node,
                role,
                broker,
                destination,
                "faststream",
                declaration_id=declaration_id,
            )

    def call_sites(call):
        """(kind, method, prefix) of a FastStream call, else None."""
        callee = call.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            return None
        found = _kind_method(
            indexed.symbols, file, callee.child_by_field_name("attribute")
        )
        if found is None:
            return None
        owner = _named(callee.child_by_field_name("object"))
        return (*found, declared.prefix(file, owner, indexed))

    def publisher_send(node):
        """pub.publish(message) on a publisher object: True when read."""
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            return False
        if _text(callee.child_by_field_name("attribute"), content) not in (
            _PUBLISHER_SENDS
        ):
            return False
        owner = _named(callee.child_by_field_name("object"))
        for symbol in () if owner is None else _at(indexed.symbols, file, owner):
            key = _key(file, symbol)
            if key not in declared.publishers:
                continue
            at_file, call, at_folder, router = declared.publishers[key]
            kind, method = _kind_method(
                indexed.symbols,
                at_file,
                call.child_by_field_name("function").child_by_field_name("attribute"),
            )
            add(
                node,
                destinations(
                    kind,
                    method,
                    call,
                    at_file,
                    at_folder,
                    indexed,
                    declared,
                    declared.prefix(at_file, router, indexed),
                ),
            )
            return True
        return False

    for node in _walk(tree.root_node):
        if node.type == "decorated_definition":
            definition = node.child_by_field_name("definition")
            if definition is None or definition.type != "function_definition":
                continue
            own = sites.declaration(definition.child_by_field_name("name"))
            for decorator in node.children:
                if decorator.type != "decorator" or not decorator.named_children:
                    continue
                call = decorator.named_children[0]
                if call.type != "call":
                    continue
                found = call_sites(call)
                if found is None or found[1] not in ("subscriber", "publisher"):
                    continue
                kind, method, prefix = found
                add(
                    definition,
                    destinations(
                        kind, method, call, file, folder, indexed, declared, prefix
                    ),
                    own,
                )
            continue
        if (
            node.type != "call"
            or node.parent is None
            or node.parent.type == "decorator"
        ):
            continue
        if publisher_send(node):
            continue
        found = call_sites(node)
        if found is not None and found[1] in ("publish", "publish_batch", "request"):
            kind, method, prefix = found
            add(
                node,
                destinations(
                    kind, method, node, file, folder, indexed, declared, prefix
                ),
            )
    return sites.endpoints, sites.unread


def prepare(root, sources, indexed, scope):
    """The FastStream endpoint reader for a project, or None when no source
    mentions FastStream: every file's schema objects, router prefixes and
    publisher objects are read first, as the declaring file runs them, then
    each file's subscribers, publishers and sends."""
    declaring = [
        (coverage, content, tree)
        for coverage, content, tree in sources
        if b"faststream" in content
    ]
    if not declaring:
        return None
    declared = Declarations()
    for coverage, content, tree in declaring:
        with scope(coverage.file, coverage.language, tree, content):
            declared.read(coverage.file, tree, content, indexed)

    def read(file, tree, content, indexed, repository_id, definitions):
        return endpoints(
            file, tree, content, indexed, declared, repository_id, definitions
        )

    return read
