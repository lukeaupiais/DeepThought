"""Message destinations that code publishes to and consumes from.

Kafka: Spring ``KafkaTemplate.send(topic, ...)`` and ``@KafkaListener(topics
= ...)``, and Python kafka-python ``KafkaProducer.send(topic)`` and
``KafkaConsumer(topic, ...)``. AMQP (RabbitMQ): Spring
``RabbitTemplate.convertAndSend`` and ``@RabbitListener(queues = ...)``,
Python pika ``basic_publish``/``queue_bind``/``basic_consume`` and Go
``amqp`` ``Publish``/``QueueBind``/``Consume``.

An AMQP destination is ``exchange/routing-key``. A consumer of queue ``q``
receives what is published to the default exchange with key ``q`` (``/q``),
as every broker binds each queue to it, and what is published to ``x`` with
key ``k`` for each ``QueueBind(q, k, x)`` in the same file. Only exact keys
are read: a binding key with ``*`` or ``#`` (a topic exchange pattern) is
recorded as unread. Destinations with unknown text are not read.

STOMP (WebSocket messaging): Spring ``@MessageMapping`` methods consume
``<application prefix><path>``, ``@SendTo``, ``@SubscribeMapping`` and
``SimpMessagingTemplate.convertAndSend`` publish, and JavaScript STOMP clients
(``Stomp.over``/``Stomp.client``, webstomp, ``@stomp/stompjs`` ``Client``,
AngularJS ngStomp ``$stomp``: ``send``/``publish`` and ``subscribe``;
``@stomp/rx-stomp`` ``RxStomp``: ``publish`` and ``watch``;
``ng2-stomp-service`` ``StompService``: ``send`` and ``subscribe``; see
``stomp_clients``). The broker is ``stomp``.

GraphQL subscription pubsub: ``publish(topic, ...)`` and
``asyncIterator(topic)`` (or ``asyncIterableIterator``, ``subscribe``) on a
name bound to a ``PubSub`` (graphql-subscriptions and the servers that
re-export it) or a ``RedisPubSub``. An in-memory PubSub's destination is
``file#name/topic``, as it delivers only within its own instance; a
RedisPubSub's is the Redis channel.
"""

from dataclasses import dataclass, replace
import re

from deepthought.core.definition_files import in_file
from . import mqtt_topics, nats, pg_notify, redis_lists, redis_streams

from deepthought.analysis.tools.tree_sitter.syntax import decorated_members, identifier
from ..values.folding import (
    ALTERNATIVES,
    ITEMS,
    Folder,
    config_reader,
    lists_fold,
    text,
)
from ..routes.http import PLACEHOLDER
from ..values.script_constants import fold_through_calls
from .stomp_clients import bound_kinds, value_kind
from deepthought.analysis.adapters.frameworks.spring.web import (
    _Imports,
    _annotations,
    _arguments,
    _Values,
)
from ..routes.web import _js_modules, _js_object, _python_imports, _type_span


@dataclass(frozen=True)
class MessageEndpoint:
    """One publish or consume site and the destination it names.

    ``declaration_id`` is the handler (a listener method) or the innermost
    declaration around a call, None at file level. ``module`` and
    ``service`` name the build module and service that run the code when
    that is not the file's own module (library code a service depends on).
    """

    id: str
    file: str
    line: int
    column: int
    declaration_id: str | None
    role: str  # publish | consume
    broker: str  # kafka | amqp
    destination: str
    client: str
    module: str | None = None
    service: str | None = None
    # How the running service is named (SpringConfig.identity), and the
    # Compose services ("file:name") that deploy it, for Spring Cloud Stream.
    service_identity: str | None = None
    deployed_as: tuple = ()
    # The calls ("file:line") that pass the destination to the parameter of
    # the function around the site, when that is where it comes from.
    argument_from: tuple = ()
    # (direction, start byte, end byte, body key) of the types a handler writes for
    # the message ("request") and its reply ("response"), which the
    # TypeScript compiler resolves (CARRIES).
    payloads: tuple = ()
    # Values the site sends that its reader could not read for types (a
    # kafkajs message value not written as JSON.stringify(x)).
    payloads_unread: int = 0
    # (direction, (declaring file, type name, line)) of the types the Go
    # type checker gives for what the site sends (CARRIES).
    types: tuple = ()
    # ("key path", "document") of each configuration value the destination
    # is read from (config_documents): the code reads the key, the
    # repository's configuration document sets it.
    config: tuple = ()
    # (first line, last line) of the code that handles what a consume site
    # receives when it is part of a larger declaration (a case of a
    # reducer's switch, a case reducer callback): what the declaration
    # publishes on those lines is what this message leads to.
    scope: tuple = ()
    # The lines of the publishing code whose values the message carries
    # (a thunk's returned value): a change reached on one of them changes
    # the message.
    value_lines: tuple = ()
    # How the site's client was found when not by the client's own rule:
    # "access-path" for a call Jelly's API usage patterns match (the client
    # value flows from the library through other modules or helpers).
    found_by: str | None = None


@dataclass(frozen=True)
class MessageUnread:
    file: str
    line: int
    role: str
    reason: str


class _Sites:
    def __init__(self, tree, content, repository_id, file, definitions):
        self.root = tree.root_node
        self.content = content
        self.repository_id = repository_id
        self.file = file
        mine = in_file(definitions, file)
        self.spans = {(d.line, d.column, d.end_line, d.end_column): d.id for d in mine}
        self.enclosing = sorted(
            (((d.line, d.column), (d.end_line, d.end_column), d.id) for d in mine),
            reverse=True,
        )
        self.endpoints, self.unread = [], []
        self._ordinals = {}
        self.calls_of = None
        # symbols_at(node): the SCIP symbols the index records at a node's
        # start (``ScipReferences.symbols``), or None without an index.
        self.symbols_at = None
        # definition_values(file, name node): [(language, root, content,
        # value node)] of the declarations the index resolves the name to,
        # a const's initializer or an object property's value.
        self.definition_values = None
        # environment(name, fallback): the text a read of the environment
        # variable holds where the file runs (environment_reads.
        # environment_value), None when not known.
        self.environment = None
        # config.values(key path): the ConfigValues the configuration
        # documents nearest the file set at the key (config_documents.
        # FileConfig), None when not read; config_used holds the (key path,
        # document, text) of the values read for the site being read: the
        # record of the configuration reader in force for the file
        # (``folding.config_values``), which folders of the file add to.
        self.config = None
        reader = config_reader(content)
        self.config_used = getattr(reader, "used", None)
        if self.config_used is None:
            self.config_used = []
        self.config_used.clear()
        # library_calls: {(start row, start column, end row, end column) of a
        # call expression (0-based, UTF-8 bytes): (client, kind)} for the
        # calls JS_CLIENT_PATTERNS match; found_by marks the sites added
        # from them.
        self.library_calls = {}
        self.found_by = None

    def declaration(self, node, exact=False):
        start = (node.start_point.row + 1, node.start_point.column)
        end = (node.end_point.row + 1, node.end_point.column)
        if exact:
            return self.spans.get((*start, *end))
        return next((i for s, e, i in self.enclosing if s <= start and end <= e), None)

    def add(
        self,
        node,
        role,
        broker,
        destination,
        client,
        declaration_id=None,
        argument_from=(),
        payloads=(),
        payloads_unread=0,
        types=(),
        scope=(),
        value_lines=(),
    ):
        if ITEMS in destination or ALTERNATIVES in destination:
            # A list of destinations (topics split from one setting), or
            # the values a destination may have: a site for each.
            for item in dict.fromkeys(
                destination.replace(ALTERNATIVES, ITEMS).split(ITEMS)
            ):
                self.add(
                    node,
                    role,
                    broker,
                    item,
                    client,
                    declaration_id,
                    argument_from,
                    payloads,
                    payloads_unread,
                    types,
                    scope,
                    value_lines,
                )
            return
        line = node.start_point.row + 1
        if broker == "redis" and PLACEHOLDER in destination:
            # A channel named from a fixed prefix and a variable rest
            # (chan:updates:<id>) is the family chan:updates:*, which a
            # pattern subscription of that text consumes.
            prefix = destination.split(PLACEHOLDER)[0]
            if len(prefix) > 1 and prefix[-1] in ":./-_#":
                destination = prefix + "*"
        if broker == "nats" and PLACEHOLDER in destination:
            # A subject whose variable parts are whole tokens (orders.<id>,
            # orders.<id>.created) is the family with * there, which a
            # wildcard subscription of that text receives.
            tokens = destination.split(".")
            if all(t == PLACEHOLDER or PLACEHOLDER not in t for t in tokens) and any(
                t != PLACEHOLDER for t in tokens
            ):
                destination = ".".join("*" if t == PLACEHOLDER else t for t in tokens)
        if broker == "mqtt" and PLACEHOLDER in destination:
            # A topic whose variable parts are whole levels (room/<id>/cmd)
            # is the family with + there, which a wildcard subscription of
            # that text receives. Its first level must be fixed: a variable
            # root (<root>/status) may span any number of levels.
            levels = destination.split("/")
            first = next((v for v in levels if v), PLACEHOLDER)
            if (
                all(v == PLACEHOLDER or PLACEHOLDER not in v for v in levels)
                and first != PLACEHOLDER
            ):
                destination = "/".join("+" if v == PLACEHOLDER else v for v in levels)
        if PLACEHOLDER in destination:
            self.unread.append(
                MessageUnread(self.file, line, role, "destination_not_literal")
            )
            return
        # Kafka has no empty topic: the text is set elsewhere (a flag, say).
        if broker == "kafka" and not destination:
            self.unread.append(MessageUnread(self.file, line, role, "empty_topic"))
            return
        key = (role, broker, destination, line)
        ordinal = self._ordinals.get(key, 0)
        self._ordinals[key] = ordinal + 1
        self.endpoints.append(
            MessageEndpoint(
                id=identifier(
                    self.repository_id,
                    self.file,
                    f"{role} {broker} {destination} {line}",
                    "MessageEndpoint",
                    ordinal,
                ),
                file=self.file,
                line=line,
                column=node.start_point.column,
                declaration_id=(
                    declaration_id
                    if declaration_id is not None
                    else self.declaration(node)
                ),
                role=role,
                broker=broker,
                destination=destination,
                client=client,
                argument_from=tuple(argument_from),
                payloads=tuple(payloads),
                payloads_unread=payloads_unread,
                types=tuple(types),
                scope=tuple(scope),
                value_lines=tuple(value_lines),
                found_by=self.found_by,
                # The configuration values read for the site that the
                # destination holds.
                config=tuple(
                    sorted(
                        {
                            (key, document)
                            for key, document, text in self.config_used
                            if text and text in destination
                        }
                    )
                ),
            )
        )

    def add_folded(
        self,
        node,
        role,
        broker,
        compute,
        client,
        folder,
        payloads=(),
        payloads_unread=0,
        types=(),
    ):
        """Add the sites of the destination ``compute(folder)`` gives; one
        built from parameters of the module-level function around the site
        takes, instead, each value that calls of the function give
        (``self.calls_of``)."""
        # A destination may be a list (topics split from one setting).
        mark = len(self.config_used)
        with lists_fold():
            found = fold_through_calls(folder, compute, self.calls_of)
        if len(self.config_used) > mark:
            # The values this destination read, not those of an earlier
            # site of the file.
            self.config_used[:] = self.config_used[mark:]
        for destination, calls in found:
            self.add(
                node,
                role,
                broker,
                destination,
                client,
                argument_from=calls,
                payloads=payloads,
                payloads_unread=payloads_unread,
                types=types,
            )

    def consume_queue(
        self,
        node,
        queue,
        bindings,
        client,
        declaration_id=None,
        identity=None,
        argument_from=(),
    ):
        """A consumer of ``queue``: the default exchange plus its bindings.
        A binding is (queue, key, exchange), optionally with the identity of
        the declaration its queue comes from: a queue whose name is not
        known (the broker names it) still has the bindings of the same
        declaration. A queue that is a list (or one of several values) is a
        consumer of each."""
        if ITEMS in queue or ALTERNATIVES in queue:
            for item in dict.fromkeys(queue.replace(ALTERNATIVES, ITEMS).split(ITEMS)):
                self.consume_queue(
                    node,
                    item,
                    bindings,
                    client,
                    declaration_id,
                    identity,
                    argument_from,
                )
            return
        self.add(
            node,
            "consume",
            "amqp",
            queue if PLACEHOLDER in queue else "/" + queue,
            client,
            declaration_id,
            argument_from=argument_from,
        )
        for binding in _binding_items(bindings):
            bound_queue, key, exchange = binding[:3]
            if PLACEHOLDER in queue:
                bound = binding[3] if len(binding) > 3 else None
                if identity is None or bound != identity:
                    continue
            elif bound_queue != queue:
                continue
            if "*" in key or "#" in key:
                self.unread.append(
                    MessageUnread(
                        self.file, node.start_point.row + 1, "consume", "key_pattern"
                    )
                )
                continue
            self.add(
                node,
                "consume",
                "amqp",
                f"{exchange}/{key}",
                client,
                declaration_id,
                argument_from=binding[4] if len(binding) > 4 else argument_from,
            )

    def consume_queue_folded(self, node, queue_in, bindings_in, client, folder):
        """A consumer of the queue ``queue_in(folder)`` gives, with the
        bindings ``bindings_in(folder)`` gives: a queue built from
        parameters of the function around the site, or from members its
        class leaves to subclasses, takes each value its callers or
        subclasses give, with the bindings as they fold there
        (``self.calls_of``)."""

        def compute(f):
            queue = queue_in(f)
            # Only the queue decides what the value is folded through.
            seen = dict(f.parameters_seen)
            bindings = bindings_in(f)
            f.parameters_seen.clear()
            f.parameters_seen.update(seen)
            return queue, bindings

        with lists_fold():
            found = fold_through_calls(
                folder,
                compute,
                self.calls_of,
                unknown=lambda value: PLACEHOLDER in value[0],
            )
        for (queue, bindings), calls in found:
            self.consume_queue(node, queue, list(bindings), client, argument_from=calls)


def _routed(exchange, key):
    """``exchange/key``, the destination of a routing key on an exchange
    (AMQP; a topic on a pub/sub component, Dapr); when either is a list or
    one of several values (ITEMS, ALTERNATIVES), each pair, so a site for
    each keeps its exchange."""
    if not any(s in part for part in (exchange, key) for s in (ITEMS, ALTERNATIVES)):
        return f"{exchange}/{key}"
    separator = ITEMS if ITEMS in exchange or ITEMS in key else ALTERNATIVES

    def items(value):
        return value.replace(ALTERNATIVES, ITEMS).split(ITEMS)

    return separator.join(
        f"{e}/{k}"
        for e in dict.fromkeys(items(exchange))
        for k in dict.fromkeys(items(key))
    )


def _binding_items(bindings):
    """Bindings with one key each: a key that is a list (or one of several
    values) binds each of them."""
    for binding in bindings:
        key = binding[1]
        if ITEMS in key or ALTERNATIVES in key:
            for item in dict.fromkeys(key.replace(ALTERNATIVES, ITEMS).split(ITEMS)):
                yield (binding[0], item, *binding[2:])
        else:
            yield binding


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


# -- Java -------------------------------------------------------------------


def _typed_names(root, content, imports, simple_types):
    """Names declared only with one of ``simple_types`` (generics ignored)
    imported from a Spring package."""
    declared = {}
    for node in _walk(root):
        if node.type not in (
            "field_declaration",
            "local_variable_declaration",
            "formal_parameter",
        ):
            continue
        type_node = node.child_by_field_name("type")
        written = re.sub(r"<.*", "", text(type_node, content)) if type_node else ""
        names = (
            [node.child_by_field_name("name")]
            if node.type == "formal_parameter"
            else [
                d.child_by_field_name("name")
                for d in node.children_by_field_name("declarator")
            ]
        )
        for name in names:
            if name is not None:
                declared.setdefault(text(name, content), set()).add(written)
    return {
        name
        for name, types in declared.items()
        if len(types) == 1
        and (t := next(iter(types))) in simple_types
        and imports.from_spring(t)
    }


_KAFKA_LISTENER = ("org.springframework.kafka.annotation",)
_RABBIT_LISTENER = ("org.springframework.amqp.rabbit.annotation",)


_STOMP_HANDLER = ("org.springframework.messaging.handler.annotation",)
_STOMP_SIMP = ("org.springframework.messaging.simp.annotation",)
_STOMP_CONFIG = ("org.springframework.messaging.simp.config",)
_STOMP_TEMPLATES = {
    "SimpMessagingTemplate",
    "SimpMessageSendingOperations",
    "SimpMessageOperations",
}


def stomp_prefixes(tree, content, constants=None):
    """The application destination prefixes a file sets: None without a
    ``setApplicationDestinationPrefixes`` call on a MessageBrokerRegistry
    parameter, a list of prefixes (PLACEHOLDER marks one not fixed) with it."""
    root = tree.root_node
    imports = _Imports(root, content)
    values = _Values(root, content, constants, imports)
    found = None
    for node in _walk(root):
        if node.type != "method_declaration":
            continue
        parameters = node.child_by_field_name("parameters")
        registries = {
            text(p.child_by_field_name("name"), content)
            for p in (parameters.named_children if parameters else ())
            if p.child_by_field_name("type") is not None
            and imports.spring_name(
                text(p.child_by_field_name("type"), content), _STOMP_CONFIG
            )
            == "MessageBrokerRegistry"
        }
        for call in _walk(node):
            if call.type != "method_invocation" or not registries:
                continue
            target = call.child_by_field_name("object")
            if (
                target is None
                or text(target, content) not in registries
                or text(call.child_by_field_name("name"), content)
                != "setApplicationDestinationPrefixes"
            ):
                continue
            found = (found or []) + [
                values.evaluate(a)
                for a in call.child_by_field_name("arguments").named_children
                if a.type not in ("line_comment", "block_comment")
            ]
    return found


def _stomp_path(prefix, path):
    """A mapping path joined to a type-level one, as AntPathMatcher.combine
    does for paths with slashes; None when it does not start with one."""
    joined = prefix.rstrip("/") + "/" + path.lstrip("/") if prefix else path
    return joined if joined.startswith("/") else None


def _extract_stomp(sites, imports, values, application_prefixes):
    """STOMP destinations of Spring message-handling methods and of
    SimpMessagingTemplate sends."""
    content, root = sites.content, sites.root

    def strings(annotation):
        found = _arguments(annotation)
        node = found.get("value", found.get("destination"))
        return values.strings(node) if node is not None else []

    for declaration in _walk(root):
        if declaration.type != "class_declaration":
            continue
        type_paths = [""]
        for written, annotation in _annotations(declaration, content):
            if imports.spring_name(written, _STOMP_HANDLER) == "MessageMapping":
                type_paths = strings(annotation) or [""]
        body = declaration.child_by_field_name("body")
        for node in body.named_children if body is not None else ():
            if node.type != "method_declaration":
                continue
            handler = sites.declaration(node, exact=True)
            line = node.start_point.row + 1
            incoming, outgoing = [], []
            for written, annotation in _annotations(node, content):
                name = imports.spring_name(written, _STOMP_HANDLER) or (
                    imports.spring_name(written, _STOMP_SIMP)
                )
                if name in ("MessageMapping", "SubscribeMapping"):
                    paths = strings(annotation)
                    if not paths:
                        sites.unread.append(
                            MessageUnread(sites.file, line, "consume", "no_destination")
                        )
                    incoming.extend((name, annotation, p) for p in paths)
                elif name == "SendTo":
                    outgoing.append((annotation, strings(annotation)))
                elif name == "SendToUser":
                    sites.unread.append(
                        MessageUnread(sites.file, line, "publish", "user_destination")
                    )
            if not incoming:
                continue
            if application_prefixes is None:
                sites.unread.append(
                    MessageUnread(sites.file, line, "consume", "application_prefix")
                )
                continue
            for name, annotation, path in incoming:
                for type_path in type_paths:
                    joined = _stomp_path(type_path, path)
                    if joined is None or PLACEHOLDER in type_path + path:
                        sites.unread.append(
                            MessageUnread(
                                sites.file, line, "consume", "destination_not_literal"
                            )
                        )
                        continue
                    for prefix in application_prefixes:
                        destination = prefix.rstrip("/") + joined
                        # A subscription is answered by the method's return.
                        role = "publish" if name == "SubscribeMapping" else "consume"
                        sites.add(
                            annotation,
                            role,
                            "stomp",
                            destination,
                            "spring-stomp",
                            handler,
                        )
            for annotation, destinations in outgoing:
                if not destinations:
                    sites.unread.append(
                        MessageUnread(sites.file, line, "publish", "default_send_to")
                    )
                for destination in destinations:
                    sites.add(
                        annotation,
                        "publish",
                        "stomp",
                        destination,
                        "spring-stomp",
                        handler,
                    )
    templates = _typed_names(root, content, imports, _STOMP_TEMPLATES)
    for node in _walk(root):
        if node.type != "method_invocation":
            continue
        receiver = node.child_by_field_name("object")
        if receiver is None or receiver.type not in ("identifier", "field_access"):
            continue
        if text(receiver, content).removeprefix("this.") not in templates:
            continue
        name = text(node.child_by_field_name("name"), content)
        arguments = [
            c
            for c in node.child_by_field_name("arguments").named_children
            if c.type not in ("line_comment", "block_comment")
        ]
        if name == "convertAndSendToUser":
            sites.unread.append(
                MessageUnread(
                    sites.file, node.start_point.row + 1, "publish", "user_destination"
                )
            )
        elif name in ("convertAndSend", "send") and len(arguments) >= 2:
            sites.add(
                node, "publish", "stomp", values.evaluate(arguments[0]), "spring-stomp"
            )


def extract_java(
    sites, constants=None, template_exchange=None, application_prefixes=None
):
    content, root = sites.content, sites.root
    imports = _Imports(root, content)
    values = _Values(root, content, constants, imports)
    kafka = _typed_names(root, content, imports, {"KafkaTemplate"})
    rabbit = _typed_names(
        root, content, imports, {"RabbitTemplate", "AmqpTemplate", "RabbitOperations"}
    )
    _extract_stomp(sites, imports, values, application_prefixes)
    for node in _walk(root):
        if node.type == "method_declaration":
            handler = sites.declaration(node, exact=True)
            for written, annotation in _annotations(node, content):
                arguments = _arguments(annotation)
                if imports.spring_name(written, _KAFKA_LISTENER) == "KafkaListener":
                    topics = arguments.get("topics", arguments.get("value"))
                    if topics is None:
                        sites.unread.append(
                            MessageUnread(
                                sites.file,
                                node.start_point.row + 1,
                                "consume",
                                "no_topics",
                            )
                        )
                    for topic in values.strings(topics):
                        sites.add(
                            annotation,
                            "consume",
                            "kafka",
                            topic,
                            "spring-kafka",
                            handler,
                        )
                elif imports.spring_name(written, _RABBIT_LISTENER) == "RabbitListener":
                    queues = arguments.get("queues", arguments.get("value"))
                    if queues is None:
                        sites.unread.append(
                            MessageUnread(
                                sites.file,
                                node.start_point.row + 1,
                                "consume",
                                "no_queues",
                            )
                        )
                    for queue in values.strings(queues):
                        sites.consume_queue(
                            annotation, queue, (), "spring-amqp", handler
                        )
        elif node.type == "method_invocation":
            receiver = node.child_by_field_name("object")
            name = text(node.child_by_field_name("name"), content)
            if receiver is None or receiver.type not in ("identifier", "field_access"):
                continue
            owner = text(receiver, content).removeprefix("this.")
            arguments = [
                c
                for c in node.child_by_field_name("arguments").named_children
                if c.type not in ("line_comment", "block_comment")
            ]
            if owner in kafka and name in ("send", "sendDefault") and arguments:
                if name == "sendDefault":
                    sites.unread.append(
                        MessageUnread(
                            sites.file,
                            node.start_point.row + 1,
                            "publish",
                            "default_topic",
                        )
                    )
                    continue
                first = arguments[0]
                if first.type == "object_creation_expression":
                    created = first.child_by_field_name("arguments").named_children
                    topic = values.evaluate(created[0]) if created else PLACEHOLDER
                elif len(arguments) >= 2:
                    topic = values.evaluate(first)
                else:
                    topic = PLACEHOLDER  # send(Message): topic in a header
                sites.add(node, "publish", "kafka", topic, "spring-kafka")
            elif (
                owner in rabbit
                and name in ("convertAndSend", "send")
                and len(arguments) >= 2
            ):
                if len(arguments) >= 3:
                    destination = (
                        values.evaluate(arguments[0])
                        + "/"
                        + values.evaluate(arguments[1])
                    )
                elif template_exchange is not None:
                    # (routing key, message): the template's own exchange.
                    destination = (
                        template_exchange + "/" + values.evaluate(arguments[0])
                    )
                else:
                    sites.unread.append(
                        MessageUnread(
                            sites.file,
                            node.start_point.row + 1,
                            "publish",
                            "template_exchange",
                        )
                    )
                    continue
                sites.add(node, "publish", "amqp", destination, "spring-amqp")


# -- Python -----------------------------------------------------------------


def _keywords(arguments, content):
    found, positional = {}, []
    for child in arguments.named_children:
        if child.type == "keyword_argument":
            found[text(child.child_by_field_name("name"), content)] = (
                child.child_by_field_name("value")
            )
        elif child.type != "comment":
            positional.append(child)
    return found, positional


def _argument(keywords, positional, name, index):
    if name in keywords:
        return keywords[name]
    return positional[index] if len(positional) > index else None


def extract_python(sites, imports):
    content, root = sites.content, sites.root
    folder = Folder("python", root, content)

    def value(node):
        return PLACEHOLDER if node is None else folder.evaluate(node)

    modules = {origin.split(".")[0] for origin in imports.values()}
    pika = "pika" in modules
    kafka = "kafka" in modules
    calls = [n for n in _walk(root) if n.type == "call"]
    binds = []
    if pika:
        for node in calls:
            function = node.child_by_field_name("function")
            if (
                function.type == "attribute"
                and text(function.child_by_field_name("attribute"), content)
                == "queue_bind"
            ):
                binds.append(_keywords(node.child_by_field_name("arguments"), content))

    def bindings_in(within):
        def value(node):
            return PLACEHOLDER if node is None else within.evaluate(node)

        found = []
        for keywords, positional in binds:
            queue = value(_argument(keywords, positional, "queue", 0))
            exchange = value(_argument(keywords, positional, "exchange", 1))
            key = _argument(keywords, positional, "routing_key", 2)
            # pika binds with the queue name when no routing key is given.
            key = queue if key is None else value(key)
            found.append((queue, key, exchange))
        return tuple(found)

    for node in calls:
        # Configuration values read for this call's sites only.
        sites.config_used.clear()
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if arguments is None or arguments.type != "argument_list":
            continue
        keywords, positional = _keywords(arguments, content)
        if function.type == "attribute":
            method = text(function.child_by_field_name("attribute"), content)
            owner = function.child_by_field_name("object")
            if pika and method == "basic_publish":
                exchange = value(_argument(keywords, positional, "exchange", 0))
                key = value(_argument(keywords, positional, "routing_key", 1))
                sites.add(node, "publish", "amqp", _routed(exchange, key), "pika")
            elif pika and method == "basic_consume":
                given = _argument(keywords, positional, "queue", 0)
                sites.consume_queue_folded(
                    node,
                    lambda f, g=given: PLACEHOLDER if g is None else f.evaluate(g),
                    bindings_in,
                    "pika",
                    folder,
                )
            elif method == "send" and (kafka or sites.symbols_at is not None):
                found = folder.binding(owner) if owner.type == "identifier" else None
                if found is not None and found[1].type == "call":
                    origin = _origin(found[1], imports, content)
                else:
                    origin = _indexed_client(
                        sites,
                        function.child_by_field_name("attribute"),
                        {"kafka.KafkaProducer": "kafka.KafkaProducer"},
                    )
                if origin != "kafka.KafkaProducer":
                    continue
                topic = _argument(keywords, positional, "topic", 0)
                sites.add_folded(
                    node, "publish", "kafka", _evaluate(topic), "kafka-python", folder
                )
        elif kafka and _origin(node, imports, content) == "kafka.KafkaConsumer":
            if not positional:
                sites.unread.append(
                    MessageUnread(
                        sites.file, node.start_point.row + 1, "consume", "no_topics"
                    )
                )
            for topic in positional:
                sites.add_folded(
                    node, "consume", "kafka", _evaluate(topic), "kafka-python", folder
                )


# Python clients whose producer or consumer is a name bound once to a
# constructor call of the library: (module, class) -> (role, method names,
# how topics are given).
_PYTHON_KAFKA = {
    "confluent_kafka.Producer": ("confluent-kafka", "publish"),
    "confluent_kafka.Consumer": ("confluent-kafka", "consume"),
    "confluent_kafka.DeserializingConsumer": ("confluent-kafka", "consume"),
    "confluent_kafka.SerializingProducer": ("confluent-kafka", "publish"),
    "aiokafka.AIOKafkaProducer": ("aiokafka", "publish"),
    "aiokafka.AIOKafkaConsumer": ("aiokafka", "consume"),
}


def _evaluate(node):
    """``compute`` for ``_Sites.add_folded``: the folded text of ``node``,
    unknown text for a missing argument."""
    return lambda folder: PLACEHOLDER if node is None else folder.evaluate(node)


def _unawaited(node):
    while node is not None and node.type in ("await", "parenthesized_expression"):
        node = node.named_children[0] if node.named_children else None
    return node


def _bound_call(folder, node):
    """The call (awaited or not) the name ``node`` is bound to once."""
    if node is None or node.type != "identifier":
        return None
    found = folder.binding(node)
    value = _unawaited(found[1]) if found is not None else None
    return value if value is not None and value.type == "call" else None


def _class_key(symbol):
    """``package.Class`` for the class of a scip-python class or method
    symbol: the first segment of its module and its type's name, the form a
    library's public import of the class takes
    (`aiokafka.producer.producer`/AIOKafkaProducer#send() gives
    ``aiokafka.AIOKafkaProducer``); None for a local or another symbol."""
    parts = symbol.split(" ", 4)
    if len(parts) != 5 or parts[0] == "local":
        return None
    descriptor = parts[4]
    if descriptor.startswith("`"):
        end = descriptor.find("`", 1)
        if end < 0:
            return None
        module, rest = descriptor[1:end], descriptor[end + 2 :]
    else:
        module, _, rest = descriptor.partition("/")
    owner = rest.partition("#")[0] if "#" in rest else None
    if not module or not owner or not owner.isidentifier():
        return None
    return f"{module.split('.')[0]}.{owner}"


def _indexed_client(sites, method, table):
    """The entry of ``table`` (``package.Class`` keyed) for the class whose
    method the index resolves the called name ``method`` to: a receiver the
    code declares with the library's class, or with a Protocol whose one
    implementation is that class (``ScipReferences.symbols``)."""
    if sites.symbols_at is None:
        return None
    name = text(method, sites.content)
    found = {
        table[key]
        for symbol in sites.symbols_at(method) or ()
        if symbol.endswith(f"#{name}().") and (key := _class_key(symbol)) in table
    }
    return next(iter(found)) if len(found) == 1 else None


def extract_python_clients(sites, imports):
    """confluent-kafka and aiokafka producers and consumers, and aio-pika
    channels, of a Python file importing the library.

    - confluent-kafka: ``produce(topic, ...)`` on a name bound once to a
      ``Producer``/``SerializingProducer``, ``subscribe([topics])`` on a
      ``Consumer``/``DeserializingConsumer``.
    - aiokafka: ``send``/``send_and_wait``/``send_batch(topic, ...)`` on an
      ``AIOKafkaProducer``; the topics an ``AIOKafkaConsumer`` is constructed
      with, or ``subscribe(topics=[...])`` on one.
    - aio-pika: ``publish(message, routing_key)`` on an exchange, which is
      ``<channel>.default_exchange`` or a name bound once to
      ``declare_exchange(name)``/``get_exchange(name)``; ``consume`` or
      ``iterator`` on a queue, a name bound once to ``declare_queue(name)``
      or ``get_queue(name)``, which receives the default exchange keyed with
      its name and each ``bind(exchange, routing_key)`` of it in the file (the
      key defaults to the queue's name, as aio-pika binds).
    """
    content, root = sites.content, sites.root
    modules = {origin.split(".")[0] for origin in imports.values()}
    kafka = bool(modules & {"confluent_kafka", "aiokafka"})
    pika = "aio_pika" in modules
    # A client declared by type need not be imported where it is used.
    typed = sites.symbols_at is not None
    if not kafka and not pika and not typed:
        return
    folder = Folder("python", root, content)

    def value(node):
        return PLACEHOLDER if node is None else folder.evaluate(node)

    def topics(node):
        """The texts of a list or tuple of topics, else of one topic."""
        node = _unawaited(node)
        if node is not None and node.type in ("list", "tuple"):
            return [value(n) for n in node.named_children if n.type != "comment"]
        if node is not None and node.type == "identifier":
            found = folder.binding(node)
            if found is not None and found[1].type in ("list", "tuple"):
                return topics(found[1])
        return [value(node)]

    def client(owner, method=None):
        call = _bound_call(folder, owner)
        if call is None:
            found = (
                None
                if method is None
                else _indexed_client(sites, method, _PYTHON_KAFKA)
            )
            return None if found is None else (found, owner)
        return _PYTHON_KAFKA.get(_origin(call, imports, content)), call

    def declared(owner, methods):
        """(name node, call) of the declare/get call ``owner`` is bound to."""
        call = _bound_call(folder, owner)
        if call is None:
            return None
        function = call.child_by_field_name("function")
        if (
            function.type != "attribute"
            or text(function.child_by_field_name("attribute"), content) not in methods
        ):
            return None
        keywords, positional = _keywords(call.child_by_field_name("arguments"), content)
        return _argument(keywords, positional, "name", 0), call

    def queue_name(node):
        """A queue's name; one not given, or empty, the broker chooses."""
        name = PLACEHOLDER if node is None else value(node)
        return PLACEHOLDER if name == "" else name

    def exchange(node):
        """The exchange name an aio-pika exchange expression is, or None."""
        node = _unawaited(node)
        if node is None:
            return None
        if node.type == "attribute":
            if (
                text(node.child_by_field_name("attribute"), content)
                == "default_exchange"
            ):
                return ""
            return None
        if node.type == "string":
            return value(node)
        found = declared(node, ("declare_exchange", "get_exchange"))
        return None if found is None else value(found[0])

    calls = [n for n in _walk(root) if n.type == "call"]
    bindings = []
    if pika:
        for node in calls:
            function = node.child_by_field_name("function")
            if (
                function.type != "attribute"
                or text(function.child_by_field_name("attribute"), content) != "bind"
            ):
                continue
            queue = declared(
                function.child_by_field_name("object"), ("declare_queue", "get_queue")
            )
            if queue is None:
                continue
            keywords, positional = _keywords(
                node.child_by_field_name("arguments"), content
            )
            bound = exchange(_argument(keywords, positional, "exchange", 0))
            if bound is None:
                continue
            name = queue_name(queue[0])
            key = _argument(keywords, positional, "routing_key", 1)
            key = name if key is None or key.type == "none" else value(key)
            bindings.append((name, key, bound, queue[1].id))
    for node in calls:
        # Configuration values read for this call's sites only.
        sites.config_used.clear()
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if arguments is None or arguments.type != "argument_list":
            continue
        keywords, positional = _keywords(arguments, content)
        if function.type != "attribute":
            found = _PYTHON_KAFKA.get(_origin(node, imports, content))
            if found == ("aiokafka", "consume"):
                for topic in positional:
                    if topic.type == "list_splat" and topic.named_children:
                        # ``*topics``: each item of the list is a topic.
                        topic = topic.named_children[0]
                    # A topic given by the callers of a wrapper (or of the
                    # class whose attribute holds it) takes each value they
                    # pass (``sites.calls_of``).
                    sites.add_folded(
                        node, "consume", "kafka", _evaluate(topic), "aiokafka", folder
                    )
            continue
        method = text(function.child_by_field_name("attribute"), content)
        owner = function.child_by_field_name("object")
        if (kafka or typed) and method in (
            "produce",
            "send",
            "send_and_wait",
            "send_batch",
            "subscribe",
        ):
            found = client(owner, function.child_by_field_name("attribute"))
            if found is None or found[0] is None:
                continue
            (name, role), _ = found
            if role == "publish" and (
                (name == "confluent-kafka" and method == "produce")
                or (
                    name == "aiokafka" and method != "produce" and method != "subscribe"
                )
            ):
                topic = _argument(keywords, positional, "topic", 0)
                # A topic given by the callers of a wrapper takes each
                # value they pass (``sites.calls_of``).
                sites.add_folded(
                    node, "publish", "kafka", _evaluate(topic), name, folder
                )
            elif role == "consume" and method == "subscribe":
                given = _argument(keywords, positional, "topics", 0)
                if given is None:
                    sites.unread.append(
                        MessageUnread(
                            sites.file, node.start_point.row + 1, "consume", "no_topics"
                        )
                    )
                    continue
                for topic in topics(given):
                    sites.add(node, "consume", "kafka", topic, name)
        elif pika and method == "publish":
            bound = exchange(owner)
            if bound is None:
                continue
            key = value(_argument(keywords, positional, "routing_key", 1))
            sites.add(node, "publish", "amqp", _routed(bound, key), "aio-pika")
        elif pika and method in ("consume", "iterator"):
            queue = declared(owner, ("declare_queue", "get_queue"))
            if queue is None:
                continue
            sites.consume_queue(
                node,
                queue_name(queue[0]),
                bindings,
                "aio-pika",
                identity=queue[1].id,
            )


# -- Dapr ---------------------------------------------------------------------
#
# Dapr publishes and subscribes through a pub/sub component named in each
# call, so a topic is "<component>/<topic>" on the broker "dapr", whichever
# SDK (Python, JavaScript, Go) sends or receives it.

_DAPR_PYTHON_CLIENT = re.compile(
    r"dapr(?:\.aio)?\.clients(?:\.grpc\.client)?\.(?:DaprClient|DaprGrpcClient(?:Async)?)"
)
_DAPR_PYTHON_APPS = frozenset(
    {"dapr.ext.grpc.App", "dapr.ext.fastapi.DaprApp", "dapr.ext.flask.DaprApp"}
)
# Client methods: (role, pubsub keyword, topic keyword).
_DAPR_PYTHON_METHODS = {
    "publish_event": ("publish", "pubsub_name", "topic_name"),
    "publish_events": ("publish", "pubsub_name", "topic_name"),
    "subscribe": ("consume", "pubsub_name", "topic"),
    "subscribe_with_handler": ("consume", "pubsub_name", "topic"),
}


def _python_bound_origins(root, content, imports):
    """{name: origin} for the names every assignment and ``with ... as`` in
    the file binds to a call of the same imported callable."""
    found = {}
    for node in _walk(root):
        if node.type == "assignment":
            name, value = (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            )
        elif node.type == "as_pattern":
            name, value = node.child_by_field_name("alias"), node.named_children[0]
            if name is not None and name.type == "as_pattern_target":
                name = name.named_children[0] if name.named_children else None
        else:
            continue
        if name is None or name.type != "identifier" or value is None:
            continue
        value = _unawaited(value)
        origin = (
            _origin(value, imports, content)
            if value is not None and value.type == "call"
            else None
        )
        found.setdefault(text(name, content), set()).add(origin)
    return {
        name: next(iter(origins))
        for name, origins in found.items()
        if len(origins) == 1 and None not in origins
    }


def extract_python_dapr(sites, imports):
    """Dapr pub/sub of a Python file: ``publish_event(s)`` and the streaming
    ``subscribe(_with_handler)`` on a name bound to a ``DaprClient``, and
    ``@app.subscribe(pubsub, topic)`` on a name bound to the gRPC ``App`` or
    the FastAPI or Flask ``DaprApp`` extension."""
    content, root = sites.content, sites.root
    if not any(origin.startswith("dapr.") for origin in imports.values()):
        return
    folder = Folder("python", root, content)
    bound = _python_bound_origins(root, content, imports)
    for node in _walk(root):
        if node.type != "call":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if (
            function.type != "attribute"
            or arguments is None
            or arguments.type != "argument_list"
        ):
            continue
        owner = function.child_by_field_name("object")
        method = text(function.child_by_field_name("attribute"), content)
        origin = bound.get(text(owner, content)) if owner.type == "identifier" else None
        if origin is None:
            continue
        keywords, positional = _keywords(arguments, content)
        if _DAPR_PYTHON_CLIENT.fullmatch(origin) and method in _DAPR_PYTHON_METHODS:
            role, pubsub, topic = _DAPR_PYTHON_METHODS[method]
        elif origin in _DAPR_PYTHON_APPS and method == "subscribe":
            # The gRPC App names it pubsub_name, the HTTP extensions pubsub.
            role = "consume"
            pubsub = "pubsub_name" if origin == "dapr.ext.grpc.App" else "pubsub"
            topic = "topic"
        else:
            continue
        given = (
            _argument(keywords, positional, pubsub, 0),
            _argument(keywords, positional, topic, 1),
        )
        sites.add_folded(
            node,
            role,
            "dapr",
            lambda f, given=given: "/".join(
                PLACEHOLDER if g is None else f.evaluate(g) for g in given
            ),
            "dapr",
            folder,
        )


def _origin(call, imports, content):
    written = text(call.child_by_field_name("function"), content)
    head, _, rest = written.partition(".")
    origin = imports.get(head)
    if origin is None:
        return None
    return origin + ("." + rest if rest else "")


# -- Go -----------------------------------------------------------------------
#
# Go is read from the type checker's facts (``go_facts``): calls with the
# package declaring the method and the string values of their arguments, and
# keyed composite literals of struct types from other modules. Which package
# a call or a literal belongs to is go/types' answer, not an import pattern;
# constant folding and locals assigned once are gofacts'. The tables below
# say which methods and struct fields of each client library carry a
# destination: that is the libraries' API, not a reading of the code.

_GO_AMQP = ("github.com/streadway/amqp", "github.com/rabbitmq/amqp091-go")
# Channel methods that publish to (exchange, routing key), after a
# context.Context in the WithContext forms.
_GO_AMQP_PUBLISH = frozenset(
    {
        "Publish",
        "PublishWithContext",
        "PublishWithDeferredConfirm",
        "PublishWithDeferredConfirmWithContext",
    }
)
_KAFKA_GO = "github.com/segmentio/kafka-go"
_SARAMA = ("github.com/IBM/sarama", "github.com/Shopify/sarama")
_CONFLUENT = re.compile(r"github\.com/confluentinc/confluent-kafka-go(?:/v\d+)?/kafka")
# go-zero's go-queue Kafka client: NewPusher(brokers, topic) publishes to
# topic; MustNewQueue(conf, handler) and NewQueue consume the Topic of conf,
# a KqConf, which go-zero services load from their configuration documents.
_GO_QUEUE_KQ = "github.com/zeromicro/go-queue/kq"
# go-redis, by its module paths (github.com/redis/go-redis/v9,
# github.com/go-redis/redis/v8).
_GO_REDIS = re.compile(r"github\.com/(?:redis/go-redis|go-redis/redis)(?:/v\d+)?")
# Job queues: asynq names a job by its type (asynq.NewTask(type, payload)
# creates one, ServeMux.HandleFunc/Handle(type, handler) processes it);
# machinery by its task name (a tasks.Signature literal's Name is sent,
# Server.RegisterTask(name, function) processes it).
_ASYNQ = "github.com/hibiken/asynq"
# Temporal: a worker polls one task queue (worker.New(client, taskQueue,
# options)); a workflow started from a client (StartWorkflowOptions), a
# child workflow or an activity given a TaskQueue (ChildWorkflowOptions,
# ActivityOptions) is put on that queue. The client and workflow packages
# alias these option types from the SDK's internal package.
_TEMPORAL_WORKER = "go.temporal.io/sdk/worker"
_TEMPORAL_OPTIONS = re.compile(r"go\.temporal\.io/sdk/(?:internal|client|workflow)")
_TEMPORAL_QUEUED = frozenset(
    {"StartWorkflowOptions", "ChildWorkflowOptions", "ActivityOptions"}
)
# River: a job is named by its arguments type's Kind() (the JobArgs
# interface); AddWorker[T](workers, worker) registers the worker of T's
# jobs, and Client.Insert(ctx, args, opts) (InsertTx(ctx, tx, args, opts))
# inserts one, as does each InsertManyParams{Args: args} literal given to
# InsertMany, and NewPeriodicJob(schedule, constructor, opts) each job its
# constructor literal returns.
_RIVER = "github.com/riverqueue/river"
_RIVER_INSERT = {"Insert": 1, "InsertTx": 2}
_MACHINERY = re.compile(r"github\.com/RichardKnop/machinery/v[12]")
_MACHINERY_TASKS = re.compile(r"github\.com/RichardKnop/machinery/v[12]/tasks")
# Watermill: its message package and its Pub/Sub modules (watermill-kafka,
# watermill-amqp, watermill-nats, ...). Every Pub/Sub implements
# message.Publisher's Publish(topic, messages...) and message.Subscriber's
# Subscribe(ctx, topic); a message.Router handler subscribes to a topic and
# may publish its results to another. A topic is Watermill's own name, which
# each Pub/Sub maps to its broker in its own way (a Kafka topic, an AMQP
# exchange and queue, a table), so the destination is Watermill's.
_WATERMILL = re.compile(
    r"github\.com/ThreeDotsLabs/watermill(?:-[\w-]+)?(?:/v\d+)?(?:/[\w./-]*)?"
)
_WATERMILL_MESSAGE = re.compile(
    r"github\.com/ThreeDotsLabs/watermill(?:/v\d+)?/message"
)
# message.Router methods: (topic argument, role) pairs.
_WATERMILL_ROUTER = {
    "AddHandler": ((1, "consume"), (3, "publish")),
    "AddNoPublisherHandler": ((1, "consume"),),
    "AddConsumerHandler": ((1, "consume"),),
}
# The CQRS component's buses publish commands and events, whose topics a
# function of the message's name generates: not a topic argument.
_WATERMILL_CQRS = re.compile(r".*/components/cqrs")
# Import paths whose files go_facts must check for messaging to be read.
GO_BROKER_IMPORTS = (
    _ASYNQ,
    "go.temporal.io/sdk",
    "RichardKnop/machinery",
    _RIVER,
    *_GO_AMQP,
    _KAFKA_GO,
    *_SARAMA,
    "confluent-kafka-go",
    _GO_QUEUE_KQ,
    "github.com/ThreeDotsLabs/watermill",
    "github.com/dapr/go-sdk",
    "redis/go-redis",
    "go-redis/redis",
    "nats-io/nats.go",
    pg_notify.GO_LISTENER,
    *mqtt_topics.GO_IMPORTS,
    # Amazon SQS and SNS (aws_messaging reads their request literals).
    "github.com/aws/aws-sdk-go/service/sqs",
    "github.com/aws/aws-sdk-go/service/sns",
    "github.com/aws/aws-sdk-go-v2/service/sqs",
    "github.com/aws/aws-sdk-go-v2/service/sns",
    "github.com/aws/aws-sdk-go/service/eventbridge",
    "github.com/aws/aws-sdk-go-v2/service/eventbridge",
)


def _go_kafka_client(path):
    if path == _KAFKA_GO:
        return "kafka-go"
    if path in _SARAMA:
        return "sarama"
    if _CONFLUENT.fullmatch(path):
        return "confluent-kafka-go"
    return None


# (client, type) -> (role, field) of composite literals that name a topic.
_GO_KAFKA_LITERALS = {
    ("kafka-go", "Writer"): ("publish", "Topic"),
    ("kafka-go", "WriterConfig"): ("publish", "Topic"),
    ("kafka-go", "Message"): ("publish", "Topic"),
    ("kafka-go", "ReaderConfig"): ("consume", "Topic"),
    ("sarama", "ProducerMessage"): ("publish", "Topic"),
    ("confluent-kafka-go", "TopicPartition"): ("publish", "Topic"),
}


_DAPR_GO_CLIENT = "github.com/dapr/go-sdk/client"
_DAPR_GO_PUBLISH = frozenset(
    {"PublishEvent", "PublishEventfromCustomContent", "PublishEvents"}
)
# Struct literals that subscribe: a service's AddTopicEventHandler takes a
# common.Subscription, the client's streaming Subscribe SubscriptionOptions.
_DAPR_GO_SUBSCRIPTIONS = frozenset(
    {
        ("github.com/dapr/go-sdk/service/common", "Subscription"),
        (_DAPR_GO_CLIENT, "SubscriptionOptions"),
    }
)


def go_broker_file(content):
    """Whether a Go source imports one of the broker clients read here."""
    return any(path.encode() in content for path in GO_BROKER_IMPORTS)


def extract_go(sites, facts):
    """AMQP and Kafka sites of one Go file from its ``go_facts``: (calls,
    literals, reason) where reason says why the file was not, or only partly,
    type-checked (None when it was)."""
    calls, literals, reason = facts[:3]
    constant_methods = facts[3] if len(facts) > 3 else {}
    if reason is not None:
        sites.unread.append(MessageUnread(sites.file, 1, "go_types", reason))
    nodes = {
        (node.start_point.row + 1, node.start_point.column): node
        for node in _walk(sites.root)
        if node.type in ("call_expression", "composite_literal")
    }
    # Method calls by where the method's name is written: a call made on
    # another call's result (``s.Client().Consume(...)``) starts where that
    # call starts.
    named = {}
    for node in _walk(sites.root):
        function = (
            node.child_by_field_name("function")
            if node.type == "call_expression"
            else None
        )
        field = (
            function.child_by_field_name("field")
            if function is not None and function.type == "selector_expression"
            else None
        )
        if field is not None:
            named[(field.start_point.row + 1, field.start_point.column)] = node
    # Elements of a slice or map literal that leave their type out
    # (``[]T{{...}}``): read only where a rule asks for them.
    elided = {
        (node.start_point.row + 1, node.start_point.column): node
        for node in _walk(sites.root)
        if node.type == "literal_value"
    }
    at = {(c.line, c.column): c for c in calls}

    def value(item):
        if item is None:
            return PLACEHOLDER
        if item.text is not None:
            return item.text
        if item.env is not None and sites.environment is not None:
            return sites.environment(item.env, item.default)
        if item.config is not None and sites.config is not None:
            # A field of the configuration the repository decodes: the
            # text its configuration documents set at the key, when they
            # agree on one.
            found = sites.config.values(item.config)
            texts = {v.value for v in found}
            if len(texts) == 1:
                text = texts.pop()
                sites.config_used.extend((item.config, v.file, text) for v in found)
                return text
        if item.result is not None:
            # q.Name after q, err := ch.QueueDeclare(name, ...): the name;
            # for "" the broker names the queue, so it is not known.
            line, column, index, field = item.result
            call = at.get((line, column))
            if (
                call is not None
                and call.declared in _GO_AMQP
                and call.method == "QueueDeclare"
                and (index, field) == (0, "Name")
                and call.values
                and call.values[0].text
            ):
                return call.values[0].text
        return PLACEHOLDER

    def declaration(item):
        """The QueueDeclare result field a queue argument reads, or None."""
        if item is None or item.text is not None or item.result is None:
            return None
        line, column, _, field = item.result
        call = at.get((line, column))
        if call is None or call.declared not in _GO_AMQP or not field:
            return None
        return item.result if call.method == "QueueDeclare" else None

    def marshalled(item):
        """The type a message value serializes: b after b, err :=
        json.Marshal(v) (through conversions), as go/types gives v's named
        type and its declaration; () when not known, and a None type for a
        value whose static type is an interface (counted as unresolved)."""
        if item is None or item.result is None:
            return ()
        line, column, index, field = item.result
        call = at.get((line, column))
        if (
            call is None
            or call.declared != "encoding/json"
            or call.method not in ("Marshal", "MarshalIndent")
            or (index, field) != (0, "")
        ):
            return ()
        if call.interfaces and call.interfaces[0]:
            # json encodes the value's dynamic type, which is not known.
            return (("request", None),)
        if (
            not call.types
            or call.types[0] is None
            or not call.declarations
            or call.declarations[0] is None
        ):
            return ()
        file, line = call.declarations[0]
        return (("request", (file, call.types[0][1], line)),)

    literal_at = {(literal.line, literal.column): literal for literal in literals}

    def message_value(node, client, literal):
        """The Value element of the message a publish literal belongs to:
        its own, or, for confluent-kafka-go's TopicPartition, that of the
        Message literal around it."""
        elements = dict(literal.elements)
        if client != "confluent-kafka-go":
            return elements.get("Value")
        outer = node.parent
        while outer is not None and outer.type != "composite_literal":
            outer = outer.parent
        if outer is None:
            return None
        around = literal_at.get((outer.start_point.row + 1, outer.start_point.column))
        if around is None or around.type[1] != "Message":
            return None
        return dict(around.elements).get("Value")

    def argument(call, index):
        return call.values[index] if index < len(call.values) else None

    def strings(item):
        return [None] if item is None or item.strings is None else item.strings

    def unfixed(item):
        """Whether the type checker does not fix every item of a list
        argument or element (a field, a wrapper's parameter, a literal with
        a field among its items): folded instead."""
        return item is None or item.strings is None or None in item.strings

    def text_of(item):
        return PLACEHOLDER if item is None else item

    def add_argument(node, call, index, role, broker, client):
        """A site whose destination is the call's argument ``index``; one
        built from parameters of the function around the call (a wrapper)
        takes each value the function's callers pass (``sites.calls_of``)."""
        add_arguments(node, call, (index,), role, broker, client, lambda t: t)

    def add_arguments(node, call, indexes, role, broker, client, join):
        """A site whose destination ``join`` makes of the call's arguments
        at ``indexes``; those built from parameters of the function around
        the call (a wrapper) take each value its callers pass."""
        items = [argument(call, index) for index in indexes]
        texts = [value(item) for item in items]
        arguments = node.child_by_field_name("arguments")
        nodes = (
            [c for c in arguments.named_children if c.type != "comment"]
            if arguments is not None
            else []
        )
        folded = [
            PLACEHOLDER in text
            and (item is None or (item.env is None and item.result is None))
            and index < len(nodes)
            for index, item, text in zip(indexes, items, texts)
        ]
        if sites.calls_of is not None and any(folded):

            def compute(f):
                return join(
                    *(
                        f.evaluate(nodes[index]) if fold else text
                        for index, text, fold in zip(indexes, texts, folded)
                    )
                )

            sites.add_folded(
                node,
                role,
                broker,
                compute,
                client,
                Folder("go", sites.root, sites.content),
            )
            return
        sites.add(node, role, broker, join(*texts), client)

    def element(node, field):
        """The value node of the keyed element ``field`` of a composite
        literal node, None when it has none."""
        body = node.child_by_field_name("body") if node is not None else None
        for child in body.named_children if body is not None else ():
            if child.type != "keyed_element" or len(child.named_children) != 2:
                continue
            key, found = child.named_children
            if sites.content[key.start_byte : key.end_byte].decode() == field:
                return found.named_children[0] if found.named_children else found
        return None

    def add_element(node, literal, field, role, broker, client, types=()):
        """A site whose destination is the literal's element ``field``; one
        that is a parameter of the function around the literal (a wrapper
        building a client or message from what it is given) takes each
        value the function's callers pass (``sites.calls_of``). Any other
        name keeps the type checker's text: a package variable a flag sets
        is not its zero value."""
        item = dict(literal.elements).get(field)
        text = value(item)
        found = element(node, field)
        if (
            found is not None
            and found.type == "unary_expression"
            and found.child_by_field_name("operator") is not None
            and found.child_by_field_name("operator").type == "&"
            and found.child_by_field_name("operand") is not None
            and found.child_by_field_name("operand").type == "identifier"
        ):
            # A pointer field (confluent-kafka-go's Topic *string) given the
            # address of a name holds that name's value.
            found = found.child_by_field_name("operand")
        if (
            text == PLACEHOLDER
            and sites.calls_of is not None
            and (item is None or (item.env is None and item.result is None))
            and found is not None
            and (
                found.type == "identifier"
                or (
                    found.type == "selector_expression"
                    and getattr(found.child_by_field_name("operand"), "type", None)
                    == "identifier"
                )
            )
        ):
            folder = Folder("go", sites.root, sites.content)
            with lists_fold():
                folder.evaluate(found)
            if folder.parameters_seen:
                sites.add_folded(
                    node,
                    role,
                    broker,
                    lambda f, n=found: f.evaluate(n),
                    client,
                    Folder("go", sites.root, sites.content),
                    types=types,
                )
                return
        sites.add(node, role, broker, text, client, types=types)

    sited = []
    for call in calls:
        node = (
            named.get((call.name_line, call.name_column))
            if call.name_line is not None
            else None
        ) or nodes.get((call.line, call.column))
        if node is not None:
            sited.append((node, call))

    micro_calls = {
        (node.start_byte, node.end_byte): (node, call)
        for node, call in sited
        if call.declared == nats.GO_MICRO
    }

    def _micro_service(call):
        """Whether the call's receiver is statically a micro ``Service``."""
        return call.receiver == (nats.GO_MICRO, nats.MICRO_SERVICE)

    def micro_prefixes(receiver, depth=0):
        """The group prefixes of the micro ``Service`` or ``Group`` the
        expression ``receiver`` is, outermost first: [] for a service, None
        when a group is not followed (a field, a parameter, two
        assignments). A call on a ``Service`` starts the chain."""
        if receiver is None or depth > 8:
            return None
        if receiver.type == "parenthesized_expression" and receiver.named_children:
            return micro_prefixes(receiver.named_children[0], depth + 1)
        if receiver.type == "call_expression":
            found = micro_calls.get((receiver.start_byte, receiver.end_byte))
            if found is None:
                return []
            _, call = found
            if call.method != nats.MICRO_GROUP:
                # micro.AddService(...): a service, no prefix.
                return []
            function = receiver.child_by_field_name("function")
            arguments = receiver.child_by_field_name("arguments")
            if function is None or arguments is None or not arguments.named_children:
                return None
            outer = (
                []
                if _micro_service(call)
                else micro_prefixes(function.child_by_field_name("operand"), depth + 1)
            )
            if outer is None:
                return None
            return [*outer, arguments.named_children[0]]
        if receiver.type != "identifier":
            return None
        # A local name: the one value it is bound to in its function.
        scope = receiver.parent
        while scope is not None and scope.type not in (
            "function_declaration",
            "method_declaration",
            "func_literal",
        ):
            scope = scope.parent
        if scope is None:
            return None
        name = sites.content[receiver.start_byte : receiver.end_byte]
        bound = []
        for each in _walk(scope):
            if each.type not in ("short_var_declaration", "assignment_statement"):
                continue
            left = each.child_by_field_name("left")
            right = each.child_by_field_name("right")
            if left is None or right is None:
                continue
            names = [c for c in left.named_children]
            values = [c for c in right.named_children]
            for index, target in enumerate(names):
                if (
                    target.type == "identifier"
                    and sites.content[target.start_byte : target.end_byte] == name
                ):
                    if len(values) == len(names):
                        bound.append(values[index])
                    else:
                        # svc, err := micro.AddService(...): the call's
                        # first result.
                        bound.append(
                            values[0] if len(values) == 1 and index == 0 else None
                        )
        if len(bound) != 1 or bound[0] is None:
            return None
        return micro_prefixes(bound[0], depth + 1)

    def add_micro_endpoint(node, call):
        """An endpoint of a micro service: its subject, under its groups."""
        arguments = node.child_by_field_name("arguments")
        written = (
            [c for c in arguments.named_children if c.type != "comment"]
            if arguments is not None
            else []
        )
        target, target_call, index = node, call, 0
        for option in written[2:]:
            found = micro_calls.get((option.start_byte, option.end_byte))
            if found is not None and found[1].method == nats.MICRO_SUBJECT:
                target, target_call = found
        function = node.child_by_field_name("function")
        # A service's own endpoints have no prefix, whatever expression
        # gives the service (a parameter, a field).
        prefixes = (
            []
            if _micro_service(call)
            else micro_prefixes(
                function.child_by_field_name("operand")
                if function is not None
                else None
            )
        )
        if prefixes is None:
            sites.unread.append(
                MessageUnread(
                    sites.file,
                    node.start_point.row + 1,
                    "consume",
                    "group_not_followed",
                )
            )
            return
        if not prefixes:
            add_argument(target, target_call, index, "consume", nats.BROKER, "nats.go")
            return
        folder = Folder("go", sites.root, sites.content)
        parts = [folder.evaluate(each) for each in prefixes]
        parts.append(value(argument(target_call, index)))
        sites.add(node, "consume", nats.BROKER, ".".join(parts), "nats.go")

    declare_nodes = {
        (call.line, call.column): node
        for node, call in sited
        if call.declared in _GO_AMQP and call.method == "QueueDeclare"
    }

    def declared_name(item):
        """The name argument node of the QueueDeclare call whose result a
        queue argument reads, or None."""
        if item is None or item.text is not None or item.result is None:
            return None
        line, column, index, field = item.result
        node = declare_nodes.get((line, column))
        call = at.get((line, column))
        if node is None or (index, field) != (0, "Name"):
            return None
        if call is None or (call.values and call.values[0].text is not None):
            # A name the type checker fixes ("" too: the broker names it).
            return None
        arguments = node.child_by_field_name("arguments")
        named = (
            [c for c in arguments.named_children if c.type != "comment"]
            if arguments is not None
            else []
        )
        return named[0] if named else None

    def bound(node, call):
        """The bindings a QueueBind call makes: (queue, key, exchange,
        declaration, calls). A key or exchange the type checker does not
        fix (a field a constructor sets, a wrapper's parameter) takes each
        value the callers give (``sites.calls_of``), with those calls."""
        items = [argument(call, index) for index in range(3)]
        texts = [value(item) for item in items]
        identity = declaration(items[0])
        arguments = node.child_by_field_name("arguments")
        written = (
            [c for c in arguments.named_children if c.type != "comment"]
            if arguments is not None
            else []
        )
        folded = [
            index > 0
            and PLACEHOLDER in text
            and (item is None or (item.env is None and item.result is None))
            and index < len(written)
            for index, (item, text) in enumerate(zip(items, texts))
        ]
        # q.Name after q, err := ch.QueueDeclare(name, ...) in the same
        # function, where name is not fixed (a wrapper's parameter): the
        # queue folds through the callers with the key and the exchange.
        declared = declared_name(items[0]) if PLACEHOLDER in texts[0] else None
        if declared is not None:
            folded[0] = True
            written = [declared, *written[1:]]
        if sites.calls_of is None or not any(folded):
            return [(*texts, identity, ())]

        def compute(f):
            return tuple(
                f.evaluate(written[index]) if fold else text
                for index, (text, fold) in enumerate(zip(texts, folded))
            )

        return [
            (*found, identity, calls)
            for found, calls in fold_through_calls(
                Folder("go", sites.root, sites.content),
                compute,
                sites.calls_of,
                lambda found: any(PLACEHOLDER in t for t in found),
            )
        ]

    bindings = [
        binding
        for node, call in sited
        if call.declared in _GO_AMQP and call.method == "QueueBind"
        for binding in bound(node, call)
    ]
    for node, call in sited:
        sites.config_used.clear()
        method = call.method
        if call.declared and _GO_REDIS.fullmatch(call.declared):
            # Publish(ctx, channel, message); Subscribe(ctx, channels...),
            # of which go_facts reads the first.
            if method in ("Publish", "SPublish"):
                add_argument(node, call, 1, "publish", "redis", "go-redis")
            elif method in ("Subscribe", "SSubscribe", "PSubscribe"):
                # A pattern (chan:*) is the destination as written: the
                # channel family publishers with a variable suffix meet.
                add_argument(node, call, 1, "consume", "redis", "go-redis")
            else:
                # A list or a stream used as a queue: the commands taking its
                # key after the context (stream arguments structs below).
                for role, index, broker, client in [
                    (role, index, redis_lists.BROKER, redis_lists.CLIENT)
                    for role, index in redis_lists.go_arguments(method)
                ] + [
                    (role, index, redis_streams.BROKER, redis_streams.CLIENT)
                    for role, index in redis_streams.go_arguments(method)
                ]:
                    key = value(argument(call, index))
                    if PLACEHOLDER in key:
                        continue
                    sites.add(node, role, broker, key, client)
            continue
        if call.declared == pg_notify.GO_LISTENER and method == "Handle":
            add_argument(
                node, call, 0, "consume", pg_notify.BROKER, pg_notify.CLIENT_PGXLISTEN
            )
            continue
        if call.declared == _TEMPORAL_WORKER and method == "New":
            add_argument(node, call, 1, "consume", "temporal", "temporal")
            continue
        if call.declared == _RIVER:
            if method in ("AddWorker", "AddWorkerSafely") and call.type_arguments:
                role, jobs = "consume", call.type_arguments[:1]
            elif method == "NewPeriodicJob":
                # Each job its constructor literal returns (none when the
                # constructor is not a literal: unread).
                role, jobs = "publish", call.type_arguments or (None,)
            elif method in _RIVER_INSERT and call.receiver is not None:
                index = _RIVER_INSERT[method]
                role = "publish"
                jobs = (call.types[index] if index < len(call.types) else None,)
            else:
                continue
            for args in dict.fromkeys(jobs):
                kind = None if args is None else constant_methods.get((*args, "Kind"))
                if kind is None:
                    sites.unread.append(
                        MessageUnread(
                            sites.file, call.line, role, "destination_not_literal"
                        )
                    )
                else:
                    sites.add(node, role, "river", kind, "river")
            continue
        if call.declared == _ASYNQ:
            if method in ("NewTask", "NewTaskWithHeaders"):
                add_argument(node, call, 0, "publish", "asynq", "asynq")
            elif method in ("HandleFunc", "Handle") and call.receiver is not None:
                if call.receiver[1] == "ServeMux":
                    add_argument(node, call, 0, "consume", "asynq", "asynq")
            continue
        if call.declared and _WATERMILL.fullmatch(call.declared):
            receiver = call.receiver[1] if call.receiver is not None else None
            if receiver == "Router" and _WATERMILL_MESSAGE.fullmatch(call.declared):
                for index, role in _WATERMILL_ROUTER.get(method, ()):
                    sites.add(
                        node,
                        role,
                        "watermill",
                        value(argument(call, index)),
                        "watermill",
                    )
            elif not _WATERMILL_CQRS.fullmatch(call.declared):
                # Publish(topic, messages...) and Subscribe(ctx, topic) of
                # any Pub/Sub, by its interface or its own type.
                if method == "Publish":
                    add_argument(node, call, 0, "publish", "watermill", "watermill")
                elif method == "Subscribe":
                    add_argument(node, call, 1, "consume", "watermill", "watermill")
            continue
        if call.declared == _DAPR_GO_CLIENT:
            if method in _DAPR_GO_PUBLISH:
                # (ctx, pubsubName, topicName, data, ...)
                sites.add(
                    node,
                    "publish",
                    "dapr",
                    _routed(value(argument(call, 1)), value(argument(call, 2))),
                    "dapr",
                )
            continue
        if call.declared and _MACHINERY.fullmatch(call.declared):
            if method == "RegisterTask":
                add_argument(node, call, 0, "consume", "machinery", "machinery")
            continue
        topic = mqtt_topics.go_argument(call.declared, method)
        if topic is not None:
            role, index = topic
            add_argument(
                node, call, index, role, mqtt_topics.BROKER, "paho.mqtt.golang"
            )
            continue
        if call.declared == nats.GO_MICRO:
            if method == nats.MICRO_ENDPOINT:
                add_micro_endpoint(node, call)
            continue
        subject = nats.go_argument(call.declared, method)
        if subject is not None:
            role, index = subject
            add_argument(node, call, index, role, nats.BROKER, "nats.go")
            continue
        if call.declared in _GO_AMQP:
            if method in _GO_AMQP_PUBLISH:
                offset = 1 if method.endswith("WithContext") else 0
                add_arguments(
                    node,
                    call,
                    (offset, offset + 1),
                    "publish",
                    "amqp",
                    "go-amqp",
                    _routed,
                )
            elif method in ("Consume", "ConsumeWithContext"):
                offset = 1 if method == "ConsumeWithContext" else 0
                queue = argument(call, offset)
                arguments = node.child_by_field_name("arguments")
                given = (
                    [c for c in arguments.named_children if c.type != "comment"]
                    if arguments is not None
                    else []
                )
                # A queue a wrapper takes as a parameter, directly or as the
                # name of the queue it declares (q.Name): each value its
                # callers pass, as a publish's destination is folded.
                written = None
                if queue is not None and queue.result is not None:
                    written = declared_name(queue)
                elif (queue is None or queue.env is None) and offset < len(given):
                    written = given[offset]
                if (
                    sites.calls_of is not None
                    and PLACEHOLDER in value(queue)
                    and written is not None
                ):
                    sites.consume_queue_folded(
                        node,
                        lambda f, n=written: f.evaluate(n),
                        lambda f: tuple(bindings),
                        "go-amqp",
                        Folder("go", sites.root, sites.content),
                    )
                    continue
                sites.consume_queue(
                    node,
                    value(queue),
                    bindings,
                    "go-amqp",
                    identity=declaration(queue),
                )
            continue
        if call.declared == _GO_QUEUE_KQ:
            if method == "NewPusher":
                add_argument(node, call, 1, "publish", "kafka", "go-queue")
            elif method in ("MustNewQueue", "NewQueue"):
                # conf read from the configuration documents: the value
                # they set at its Topic key (KqConf's field, untagged).
                conf = argument(call, 0)
                topic = (
                    replace(conf, config=conf.config + ".topic")
                    if conf is not None and conf.config
                    else None
                )
                sites.add(node, "consume", "kafka", value(topic), "go-queue")
            continue
        client = _go_kafka_client(call.declared)
        if client == "sarama":
            if method == "ConsumePartition":
                add_argument(node, call, 0, "consume", "kafka", "sarama")
            elif method == "Consume" and call.receiver is not None:
                if call.receiver[1] != "ConsumerGroup":
                    continue
                listed = argument(call, 1)
                if unfixed(listed):
                    add_argument(node, call, 1, "consume", "kafka", "sarama")
                    continue
                for item in strings(listed):
                    sites.add(node, "consume", "kafka", text_of(item), "sarama")
        elif client == "confluent-kafka-go" and method in (
            "Subscribe",
            "SubscribeTopics",
        ):
            listed = argument(call, 0)
            if method == "SubscribeTopics" and unfixed(listed):
                # A list the type checker does not fix (a field, a
                # wrapper's parameter): the values its callers give.
                add_argument(node, call, 0, "consume", "kafka", "confluent-kafka-go")
                continue
            names = (
                [value(argument(call, 0))]
                if method == "Subscribe"
                else [text_of(item) for item in strings(argument(call, 0))]
            )
            for name in names:
                # A leading ^ subscribes to a regular expression.
                if name.startswith("^"):
                    sites.unread.append(
                        MessageUnread(sites.file, call.line, "consume", "topic_pattern")
                    )
                    continue
                sites.add(node, "consume", "kafka", name, "confluent-kafka-go")
    for literal in literals:
        sites.config_used.clear()
        node = nodes.get((literal.line, literal.column))
        river = node or elided.get((literal.line, literal.column))
        mqtt_role = mqtt_topics.go_literal(*literal.type)
        if mqtt_role is not None:
            topic = dict(literal.elements).get("Topic")
            if river is not None and topic is not None:
                text = value(topic)
                if mqtt_role == "consume" and PLACEHOLDER not in text:
                    text = mqtt_topics.filter_of(text)
                sites.add(river, mqtt_role, mqtt_topics.BROKER, text, "paho.golang")
            continue
        if (
            river is not None
            and literal.type == (_RIVER, "InsertManyParams")
            and "Args" in dict(literal.element_types)
        ):
            # InsertMany(ctx, []InsertManyParams{{Args: SortArgs{}}}): one
            # job of the Args element's kind per element.
            kind = constant_methods.get((*dict(literal.element_types)["Args"], "Kind"))
            if kind is None:
                sites.unread.append(
                    MessageUnread(
                        sites.file, literal.line, "publish", "destination_not_literal"
                    )
                )
            else:
                sites.add(river, "publish", "river", kind, "river")
            continue
        if (
            node is not None
            and literal.type[1] in _TEMPORAL_QUEUED
            and _TEMPORAL_OPTIONS.fullmatch(literal.type[0])
            and "TaskQueue" in dict(literal.elements)
        ):
            add_element(node, literal, "TaskQueue", "publish", "temporal", "temporal")
            continue
        stream = (
            redis_streams.GO_LITERALS.get(literal.type[1])
            if _GO_REDIS.fullmatch(literal.type[0])
            else None
        )
        if node is not None and literal.type in nats.GO_CONSUMER_CONFIGS:
            elements = dict(literal.elements)
            if "FilterSubject" in elements:
                add_element(
                    node, literal, "FilterSubject", "consume", nats.BROKER, "nats.go"
                )
            elif "FilterSubjects" in elements:
                item = elements["FilterSubjects"]
                found = list(item.strings) if item is not None and item.strings else []
                if not found or any(s is None or PLACEHOLDER in s for s in found):
                    written = element(node, "FilterSubjects")
                    if (
                        sites.calls_of is not None
                        and written is not None
                        and written.type == "composite_literal"
                    ):
                        # Subjects a wrapper is given fold through its callers.
                        folder = Folder("go", sites.root, sites.content)
                        with lists_fold():
                            folder.evaluate(written)
                        if folder.parameters_seen:
                            sites.add_folded(
                                node,
                                "consume",
                                nats.BROKER,
                                lambda f, n=written: f.evaluate(n),
                                "nats.go",
                                Folder("go", sites.root, sites.content),
                            )
                            continue
                    sites.unread.append(
                        MessageUnread(
                            sites.file,
                            literal.line,
                            "consume",
                            "destination_not_literal",
                        )
                    )
                    continue
                for subject in dict.fromkeys(found):
                    sites.add(node, "consume", nats.BROKER, subject, "nats.go")
            continue
        if node is not None and literal.type == nats.MICRO_ENDPOINT_CONFIG:
            if "Subject" in dict(literal.elements):
                add_element(node, literal, "Subject", "consume", nats.BROKER, "nats.go")
            continue
        if (
            node is not None
            and literal.type == (nats.GO_CORE, "Msg")
            and "Subject" in dict(literal.elements)
        ):
            # PublishMsg(&nats.Msg{Subject: ...}).
            add_element(node, literal, "Subject", "publish", nats.BROKER, "nats.go")
            continue
        if node is not None and stream is not None:
            # go-redis stream arguments: Stream, or Streams (keys, then ids).
            role, field = stream
            item = dict(literal.elements).get(field)
            if field == "Stream":
                found = [value(item)] if item is not None else []
            else:
                found = redis_streams.first_half(
                    list(item.strings) if item and item.strings else None
                )
            if not found or any(k is None or PLACEHOLDER in k for k in found):
                sites.unread.append(
                    MessageUnread(
                        sites.file, literal.line, role, "destination_not_literal"
                    )
                )
                continue
            for key in dict.fromkeys(found):
                sites.add(node, role, redis_streams.BROKER, key, redis_streams.CLIENT)
            continue
        if (
            node is not None
            and _MACHINERY_TASKS.fullmatch(literal.type[0])
            and literal.type[1] == "Signature"
        ):
            elements = dict(literal.elements)
            if "Name" in elements:
                sites.add(
                    node, "publish", "machinery", value(elements["Name"]), "machinery"
                )
            continue
        if node is not None and tuple(literal.type) in _DAPR_GO_SUBSCRIPTIONS:
            elements = dict(literal.elements)
            sites.add(
                node,
                "consume",
                "dapr",
                _routed(
                    value(elements.get("PubsubName")), value(elements.get("Topic"))
                ),
                "dapr",
            )
            continue
        client = _go_kafka_client(literal.type[0])
        rule = _GO_KAFKA_LITERALS.get((client, literal.type[1]))
        if node is None or rule is None:
            continue
        role, field = rule
        elements = dict(literal.elements)
        if client == "kafka-go" and role == "consume" and "GroupTopics" in elements:
            listed = element(node, "GroupTopics")
            given = elements["GroupTopics"]
            folded = listed is not None and unfixed(given)
            if folded:
                # A list the type checker does not fix (a parameter, a
                # field, an accessor's return): its items as folded, and
                # for a wrapper's parameter the list each caller gives.
                sites.add_folded(
                    node,
                    role,
                    "kafka",
                    lambda f, n=listed: f.evaluate(n),
                    client,
                    Folder("go", sites.root, sites.content),
                )
            body = (
                listed.child_by_field_name("body")
                if listed is not None and listed.type == "composite_literal"
                else None
            )
            items = (
                [
                    c.named_children[0] if c.named_children else c
                    for c in body.named_children
                    if c.type == "literal_element"
                ]
                if body is not None
                else []
            )
            for index, item in enumerate(() if folded else strings(given)):
                if item is None and index < len(items):
                    # What the type checker gives an element it does not
                    # fold (a constant, configuration or environment read).
                    item = Folder("go", sites.root, sites.content).evaluate(
                        items[index]
                    )
                sites.add(node, role, "kafka", text_of(item), client)
        # A kafka-go Message without Topic goes to its Writer's topic.
        if field in elements:
            add_element(
                node,
                literal,
                field,
                role,
                "kafka",
                client,
                types=(
                    marshalled(message_value(node, client, literal))
                    if role == "publish"
                    else ()
                ),
            )


# -- JavaScript / TypeScript -------------------------------------------------


def _bound_kinds(root, content, classify):
    """{name: kind} for the names (``x`` or ``this.x``) that every assignment
    in the file binds to a value ``classify`` gives the same kind."""
    found = {}
    for node in _walk(root):
        if node.type == "variable_declarator":
            name, value = (
                node.child_by_field_name("name"),
                node.child_by_field_name("value"),
            )
            written = text(name, content) if name is not None else None
        elif node.type == "assignment_expression":
            name, value = (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            )
            written = text(name, content) if name is not None else None
        elif node.type in ("public_field_definition", "field_definition"):
            name = node.child_by_field_name("name") or node.child_by_field_name(
                "property"
            )
            value = node.child_by_field_name("value")
            written = "this." + text(name, content) if name is not None else None
        else:
            continue
        if written is None or value is None:
            continue
        kind = classify(value)
        found.setdefault(written, set()).add(kind)
    return {
        name: next(iter(kinds))
        for name, kinds in found.items()
        if len(kinds) == 1 and None not in kinds
    }


def _constructed(value, content, modules, exports):
    """Whether ``value`` is ``new C(...)`` of a class one of ``exports``
    ({module: class}) names, imported under any local name."""
    if value.type != "new_expression":
        return False
    constructor = text(value.child_by_field_name("constructor"), content)
    owner, _, member = constructor.rpartition(".")
    return any(
        modules.get(constructor) == f"{module}.{name}"
        or (member == name and modules.get(owner) == module)
        for module, name in exports
    )


_PUBSUB_CLASSES = (
    ("graphql-subscriptions", "PubSub"),
    ("apollo-server", "PubSub"),
    ("apollo-server-express", "PubSub"),
    ("graphql-yoga", "PubSub"),
    ("@nestjs/graphql", "PubSub"),
)
_REDIS_PUBSUB = (("graphql-redis-subscriptions", "RedisPubSub"),)


def _kafkajs_values(messages, content):
    """((direction, start, end, None) of what kafkajs messages' ``value``
    serializes, the number of values not read): the argument of
    ``JSON.stringify(x)``, written as the value or inside
    ``Buffer.from(...)``, for every ``value`` member written in the
    ``messages`` expression (an array, or ``rs.map(r => ({value: ...}))``).
    The TypeScript compiler gives the types of the value at that span
    (ts_facts); a value written another way is counted, not guessed."""
    found, unread = [], 0
    for pair in [] if messages is None else _walk(messages):
        if pair.type != "pair":
            continue
        key = pair.child_by_field_name("key")
        if key is None or text(key, content).strip("'\"") != "value":
            continue
        value = pair.child_by_field_name("value")
        while True:
            if value is None or value.type != "call_expression":
                unread += 1
                break
            arguments = [
                a
                for a in value.child_by_field_name("arguments").named_children
                if a.type != "comment"
            ]
            called = text(value.child_by_field_name("function"), content)
            if called == "JSON.stringify" and arguments:
                found.append(
                    ("request", arguments[0].start_byte, arguments[0].end_byte, None)
                )
                break
            if called == "Buffer.from" and arguments:
                value = arguments[0]
                continue
            unread += 1
            break
    return tuple(found), unread


_KAFKAJS = (("kafkajs", "Kafka"),)
_AMQPLIB = ("amqplib", "amqplib/callback_api")
_CHANNEL_FACTORIES = ("createChannel", "createConfirmChannel")


def _awaited(node):
    """``node`` without ``await`` and parentheses."""
    while node is not None and node.type in (
        "await_expression",
        "parenthesized_expression",
    ):
        children = node.named_children
        node = children[-1] if children else None
    return node


def _member_call(node, content):
    """(receiver text, method) of ``a.b(...)``, else None."""
    node = _awaited(node)
    if node is None or node.type != "call_expression":
        return None
    function = node.child_by_field_name("function")
    if function is None or function.type != "member_expression":
        return None
    return (
        text(function.child_by_field_name("object"), content),
        text(function.child_by_field_name("property"), content),
    )


def _callback_parameters(node, content):
    """Parameter names of a function or arrow function, in order."""
    if node is None or node.type not in (
        "function_expression",
        "function",
        "arrow_function",
    ):
        return []
    single = node.child_by_field_name("parameter")
    if single is not None:
        return [text(single, content)]
    parameters = node.child_by_field_name("parameters")
    if parameters is None:
        return []
    names = []
    for child in parameters.named_children:
        pattern = child.child_by_field_name("pattern") or child
        names.append(text(pattern, content) if pattern.type == "identifier" else None)
    return names


def _amqplib_channels(root, content):
    """Names bound to an amqplib channel: assigned ``createChannel()`` (or
    ``createConfirmChannel``) everywhere in the file, or the channel parameter
    of its callback (callback API) or of its ``.then`` (promise API)."""

    def classify(value):
        found = _member_call(value, content)
        return "channel" if found and found[1] in _CHANNEL_FACTORIES else None

    names = set(_bound_kinds(root, content, classify))
    for node in _walk(root):
        if node.type != "call_expression":
            continue
        found = _member_call(node, content)
        if found is None:
            continue
        arguments = node.child_by_field_name("arguments")
        callbacks = [c for c in arguments.named_children if c.type != "comment"]
        if found[1] in _CHANNEL_FACTORIES and callbacks:
            parameters = _callback_parameters(callbacks[-1], content)
            index = 1  # (err, channel)
        elif found[1] == "then" and callbacks:
            receiver = node.child_by_field_name("function").child_by_field_name(
                "object"
            )
            inner = _member_call(receiver, content)
            if inner is None or inner[1] not in _CHANNEL_FACTORIES:
                continue
            parameters = _callback_parameters(callbacks[0], content)
            index = 0
        else:
            continue
        if len(parameters) > index and parameters[index]:
            names.add(parameters[index])
    return names


def _required_members(root, content):
    """{local name: "module.Export"} of ``const {Export} = require("module")``
    (and ``{Export: local}``)."""
    names = {}
    for node in _walk(root):
        if node.type != "variable_declarator":
            continue
        pattern, value = (
            node.child_by_field_name("name"),
            node.child_by_field_name("value"),
        )
        if pattern is None or pattern.type != "object_pattern" or value is None:
            continue
        if value.type != "call_expression" or (
            text(value.child_by_field_name("function"), content) != "require"
        ):
            continue
        arguments = value.child_by_field_name("arguments").named_children
        if not arguments or arguments[0].type != "string":
            continue
        module = text(arguments[0], content)[1:-1]
        for item in pattern.named_children:
            if item.type == "shorthand_property_identifier_pattern":
                export = local = text(item, content)
            elif item.type == "pair_pattern":
                export = text(item.child_by_field_name("key"), content)
                target = item.child_by_field_name("value")
                if target is None or target.type != "identifier":
                    continue
                local = text(target, content)
            else:
                continue
            names[local] = f"{module}.{export}"
    return names


def _evaluator(node):
    """A destination computed from one expression (None: unknown)."""
    return lambda folder: PLACEHOLDER if node is None else folder.evaluate(node)


# The Express methods that register a route for an HTTP method (all: any).
EXPRESS_VERBS = ("get", "post", "put", "patch", "delete", "options", "head", "all")

# The Redis pub/sub methods redis_pubsub reads (spublish and ssubscribe are
# the sharded forms; a psubscribe pattern is left unread).
REDIS_PUBSUB_METHODS = ("publish", "spublish", "subscribe", "ssubscribe", "psubscribe")

_STOMP_VERBS = {
    # kind: {verb: (role, destination argument is an options object)}
    "stompjs": {
        "publish": ("publish", True),
        "send": ("publish", False),
        "subscribe": ("consume", False),
    },
    "rx-stomp": {"publish": ("publish", True), "watch": ("consume", None)},
    "ng2-stomp-service": {"send": ("publish", False), "subscribe": ("consume", False)},
}


def _client_patterns():
    patterns = {}
    for verb in ("send", "sendBatch"):
        patterns[f"kafkajs-{verb}"] = (
            f"call <kafkajs>.Kafka().producer().{verb}",
            ("kafkajs", "producer"),
        )
    patterns["kafkajs-subscribe"] = (
        "call <kafkajs>.Kafka().consumer().subscribe",
        ("kafkajs", "consumer"),
    )
    for channel in ("createChannel", "createConfirmChannel"):
        for verb in ("publish", "sendToQueue", "consume", "bindQueue"):
            patterns[f"amqplib-{channel}-{verb}"] = (
                f"call <amqplib>.connect().{channel}().{verb}",
                ("amqplib", "channel"),
            )
    # Redis clients (redis_pubsub): ioredis's class, as the module (require),
    # its default or its named exports, and node-redis's createClient; a
    # client's duplicate() (the usual subscriber) and the like follow (**).
    redis = {
        "ioredis": ("<ioredis>()", "<ioredis>.default()", "<ioredis>.Redis()"),
        "ioredis-cluster": ("<ioredis>.Cluster()", "<ioredis>.default.Cluster()"),
        "node-redis": ("<redis>.createClient()", "<@redis/client>.createClient()"),
    }
    for client, made in redis.items():
        for index, start in enumerate(made):
            for verb in REDIS_PUBSUB_METHODS:
                patterns[f"{client}-{index}-{verb}"] = (
                    f"call {start}**.{verb}",
                    (client.removesuffix("-cluster"), "redis"),
                )
    # STOMP clients (stomp_clients): @stomp/stompjs's Client and the
    # Stomp.over/Stomp.client factories of stompjs, @stomp/stompjs and
    # webstomp-client; @stomp/rx-stomp's RxStomp.
    stomp = {
        "stompjs": (
            "<@stomp/stompjs>.Client()",
            "<@stomp/stompjs>.Stomp.over()",
            "<@stomp/stompjs>.Stomp.client()",
            "<stompjs>.over()",
            "<stompjs>.client()",
            "<stompjs>.Stomp.over()",
            "<stompjs>.Stomp.client()",
            "<webstomp-client>.over()",
            "<webstomp-client>.client()",
        ),
        "rx-stomp": ("<@stomp/rx-stomp>.RxStomp()",),
    }
    for kind, made in stomp.items():
        for index, start in enumerate(made):
            for verb in _STOMP_VERBS[kind]:
                patterns[f"{kind}-{index}-{verb}"] = (
                    f"call {start}.{verb}",
                    ("stomp", kind),
                )
    # Express routes (web._typed_script_route): a verb on an app
    # (express()) or a Router, and on a route(path) chain of either, wherever
    # the app or router is passed (a routes module given the app).
    for verb in EXPRESS_VERBS:
        for start in ("<express>()", "<express>.Router()"):
            patterns[f"express-{start[10:-2] or 'app'}-{verb}"] = (
                f"call {start}.{verb}",
                ("http-route", f"express:{verb}"),
            )
            patterns[f"express-{start[10:-2] or 'app'}-route-{verb}"] = (
                f"call {start}.route()**.{verb}",
                ("http-route", f"express-route:{verb}"),
            )
    return patterns


# Jelly API usage patterns ({id: (pattern, (client, kind))}) of the client
# calls extract_javascript_brokers reads: the library's export, the calls
# that make the client from it, and the method called on the client. A call
# matches wherever its receiver flows from the library (js_callgraph.
# pattern_matches), so a client made in one module and used in another is
# read where it is used.
JS_CLIENT_PATTERNS = _client_patterns()


def library_kind(sites, node):
    """(client, kind) of a call JS_CLIENT_PATTERNS match (sites.
    library_calls), (None, None) for any other."""
    start = node.start_point
    function = node.child_by_field_name("function")
    if function is not None and function.type == "await_expression":
        # The grammar reads ``await obj.f<T>(...)`` as a call of ``await
        # obj.f``: the call expression the patterns match starts after the
        # keyword.
        awaited = [c for c in function.named_children if c.type != "comment"]
        if awaited:
            start = awaited[0].start_point
    return sites.library_calls.get(
        (start.row, start.column, node.end_point.row, node.end_point.column),
        (None, None),
    )


# A kafkajs or amqplib client method as scip-typescript names it: the
# library's own typings (or its DefinitelyTyped package), the type that
# declares the method, and the method (``Sender#typeLiteral21:send().``).
_JS_CLIENT_METHOD = re.compile(
    r"scip-typescript npm (?:@types/)?(kafkajs|amqplib) \S+ "
    r".*/(\w+)#(?:typeLiteral\d+:)?(\w+)\(\)\.$"
)
# The client kind of each type that declares the methods read: a kafkajs
# Producer is a Sender (so is a Transaction), a ConfirmChannel a Channel.
_JS_CLIENT_TYPES = {
    ("kafkajs", "Producer"): "producer",
    ("kafkajs", "Sender"): "producer",
    ("kafkajs", "Transaction"): "producer",
    ("kafkajs", "Consumer"): "consumer",
    ("amqplib", "Channel"): "channel",
    ("amqplib", "ConfirmChannel"): "channel",
}


# The calls _typed_client may resolve, for skipping files that make none.
_JS_CLIENT_VERBS = re.compile(
    rb"\.\s*(?:send|sendBatch|subscribe|publish|sendToQueue|consume|bindQueue)\s*\("
)


def _typed_client(sites, node, verb):
    """The client kind of a call whose method the SCIP index resolves to a
    kafkajs producer or consumer or an amqplib channel: a receiver typed
    with the library's client type wherever it comes from (a constructor
    parameter, a field, a helper's return), or None."""
    if sites.symbols_at is None:
        return None
    method = node.child_by_field_name("function").child_by_field_name("property")
    if method is None:
        return None
    found = {
        _JS_CLIENT_TYPES.get((m.group(1), m.group(2)))
        for symbol in sites.symbols_at(method) or ()
        if (m := _JS_CLIENT_METHOD.match(symbol)) and m.group(3) == verb
    }
    return next(iter(found)) if len(found) == 1 else None


def extract_javascript_brokers(sites, language):
    """kafkajs producers and consumers, and amqplib channels: names the file
    binds to the client, and calls Jelly's access paths find made on one
    (``sites.library_calls``). A topic that is a parameter of the enclosing
    module-level function is read from the calls of that function
    (``sites.calls_of``)."""
    content, root = sites.content, sites.root
    modules = {**_required_members(root, content), **_js_modules(root, content)}
    kafkajs = "kafkajs" in {m.split(".")[0] for m in modules.values() if m}
    amqplib = any(m in _AMQPLIB for m in modules.values())
    if (
        not kafkajs
        and not amqplib
        and not sites.library_calls
        and (sites.symbols_at is None or not _JS_CLIENT_VERBS.search(content))
    ):
        return
    folder = Folder(language, root, content)
    clients = {}
    if kafkajs:
        # Names bound to, or typed as, a kafkajs Kafka.
        kafkas = set(
            bound_kinds(
                root,
                content,
                modules,
                lambda v: (
                    "kafka"
                    if _constructed(_awaited(v), content, modules, _KAFKAJS)
                    else None
                ),
                {("kafkajs", "Kafka"): "kafka"},
            )
        )

        def classify(value):
            value = _awaited(value)
            found = _member_call(value, content)
            if found is None or found[1] not in ("producer", "consumer"):
                return None
            receiver = value.child_by_field_name("function").child_by_field_name(
                "object"
            )
            if found[0] in kafkas or _constructed(
                _awaited(receiver), content, modules, _KAFKAJS
            ):
                return found[1]
            return None

        clients.update(_bound_kinds(root, content, classify))
    channels = _amqplib_channels(root, content) if amqplib else set()
    calls = []
    for node in _walk(root):
        if node.type != "call_expression":
            continue
        found = _member_call(node, content)
        if found is None:
            continue
        positional = [
            c
            for c in node.child_by_field_name("arguments").named_children
            if c.type != "comment"
        ]
        calls.append((node, found[0], found[1], positional))

    def matched(node):
        client, kind = library_kind(sites, node)
        return kind if client in ("kafkajs", "amqplib") else None

    asserted = _asserted_queues(calls, content)
    # Calls on a receiver the file does not bind, whose method the index
    # resolves to the library's client type.
    typed = {
        id(node): found
        for node, owner, verb, _ in calls
        if owner not in clients
        and owner not in channels
        and matched(node) is None
        and (found := _typed_client(sites, node, verb)) is not None
    }

    def queue_of(node, owner, given, within=None):
        """The queue a channel call names: ``q.queue`` of a const bound to
        the same channel's ``assertQueue(name)`` (amqplib resolves it to
        ``{queue: name, ...}``) is that name; any other argument as it
        folds (in ``within``, a folder whose parameters have values)."""
        within = within or folder
        found = _asserted_queue(node, owner, given, asserted, content)
        name = None if found is None else within.evaluate(found)
        # assertQueue("") has the broker name the queue.
        return within.evaluate(given) if not name else name

    binds = [
        (node, owner, positional)
        for node, owner, verb, positional in calls
        if (
            owner in channels
            or matched(node) == "channel"
            or typed.get(id(node)) == "channel"
        )
        and verb == "bindQueue"
        and len(positional) >= 3
    ]

    def bindings_in(within):
        return tuple(
            (
                queue_of(node, owner, positional[0], within),
                within.evaluate(positional[2]),
                within.evaluate(positional[1]),
            )
            for node, owner, positional in binds
        )

    bindings = list(bindings_in(folder))
    for node, owner, verb, positional in calls:
        kind = clients.get(owner)
        if id(node) in typed:
            # The index resolves the method to the library's client type.
            sites.found_by = "symbol"
            try:
                _javascript_client_call(
                    sites,
                    folder,
                    bindings,
                    node,
                    typed[id(node)],
                    verb,
                    positional,
                    lambda given, within=None, n=node, o=owner: queue_of(
                        n, o, given, within
                    ),
                    bindings_in,
                )
            finally:
                sites.found_by = None
            continue
        if kind is None and owner not in channels and matched(node) is not None:
            # Only the access path shows the receiver is the client.
            sites.found_by = "access-path"
            try:
                _javascript_client_call(
                    sites,
                    folder,
                    bindings,
                    node,
                    matched(node),
                    verb,
                    positional,
                    lambda given, within=None, n=node, o=owner: queue_of(
                        n, o, given, within
                    ),
                    bindings_in,
                )
            finally:
                sites.found_by = None
            continue
        _javascript_client_call(
            sites,
            folder,
            bindings,
            node,
            "channel" if owner in channels else kind,
            verb,
            positional,
            lambda given, within=None, n=node, o=owner: queue_of(n, o, given, within),
            bindings_in,
        )


def _asserted_queues(calls, content):
    """{(enclosing function id, name): (channel receiver text, queue name
    node)} of ``const name = [await] <channel>.assertQueue(queue, ...)``."""
    found = {}
    for node, owner, verb, positional in calls:
        if verb != "assertQueue" or not positional:
            continue
        outer = node.parent
        if outer is not None and outer.type == "await_expression":
            outer = outer.parent
        if outer is None or outer.type != "variable_declarator":
            continue
        name = outer.child_by_field_name("name")
        declaration = outer.parent
        if (
            name is None
            or name.type != "identifier"
            or declaration is None
            or declaration.type != "lexical_declaration"
            or text(declaration.children[0], content) != "const"
        ):
            continue
        key = (_enclosing_function(node), text(name, content))
        # A name declared twice in one function is no one queue.
        found[key] = None if key in found else (owner, positional[0])
    return found


def _enclosing_function(node):
    """The id of the function around ``node``, None at module level."""
    node = node.parent
    while node is not None:
        if node.type in (
            "function_declaration",
            "function_expression",
            "function",
            "arrow_function",
            "method_definition",
            "generator_function_declaration",
        ):
            return node.id
        node = node.parent
    return None


def _asserted_queue(node, owner, given, asserted, content):
    """The queue name node ``given`` (``q.queue``) stands for, where q is a
    const of the call's own function bound to ``assertQueue`` on the same
    channel receiver; else None."""
    if given is None or given.type != "member_expression":
        return None
    target = given.child_by_field_name("object")
    if (
        target is None
        or target.type != "identifier"
        or text(given.child_by_field_name("property"), content) != "queue"
    ):
        return None
    found = asserted.get((_enclosing_function(node), text(target, content)))
    if found is None or found[0] != owner:
        return None
    return found[1]


def _javascript_client_call(
    sites,
    folder,
    bindings,
    node,
    kind,
    verb,
    positional,
    queue_of=None,
    bindings_in=None,
):
    """The sites of one call on a kafkajs producer or consumer, or on an
    amqplib channel (``kind``). ``queue_of(argument, folder)`` folds a
    channel call's queue argument; ``bindings_in(folder)`` gives the
    file's bindings, (queue, key, exchange), as they fold there."""
    if queue_of is None:

        def queue_of(given, within=None):
            return (within or folder).evaluate(given)

    content = sites.content
    if kind == "producer" and verb in ("send", "sendBatch") and positional:
        options = _js_object(positional[0], content)
        if verb == "send":
            sent = [(options.get("topic"), options.get("messages"))]
        else:
            batch = options.get("topicMessages")
            if batch is None or batch.type != "array":
                sent = [(None, None)]
            else:
                sent = [
                    (
                        _js_object(item, content).get("topic"),
                        _js_object(item, content).get("messages"),
                    )
                    for item in batch.named_children
                    if item.type != "comment"
                ]
        for topic, messages in sent:
            values, unread = _kafkajs_values(messages, content)
            sites.add_folded(
                node,
                "publish",
                "kafka",
                _evaluator(topic),
                "kafkajs",
                folder,
                payloads=values,
                payloads_unread=unread,
            )
    elif kind == "consumer" and verb == "subscribe" and positional:
        options = _js_object(positional[0], content)
        if "topic" in options:
            topics = [options["topic"]]
        elif "topics" in options and options["topics"].type == "array":
            topics = [
                c for c in options["topics"].named_children if c.type != "comment"
            ]
        elif "topics" in options:
            # A list held in a name or passed in (``{topics}``): its items,
            # each a destination (``Sites.add``), where it folds to a list.
            topics = [options["topics"]]
        else:
            topics = [None]
        for topic in topics:
            if topic is not None and topic.type == "regex":
                sites.unread.append(
                    MessageUnread(
                        sites.file,
                        node.start_point.row + 1,
                        "consume",
                        "topic_pattern",
                    )
                )
                continue
            sites.add_folded(
                node, "consume", "kafka", _evaluator(topic), "kafkajs", folder
            )
    elif kind == "channel":
        if verb == "publish" and len(positional) >= 2:
            exchange, key = positional[:2]
            sites.add_folded(
                node,
                "publish",
                "amqp",
                lambda f, e=exchange, k=key: _routed(f.evaluate(e), f.evaluate(k)),
                "amqplib",
                folder,
            )
        elif verb == "sendToQueue" and positional:
            sites.add_folded(
                node,
                "publish",
                "amqp",
                lambda f, q=positional[0]: _routed("", f.evaluate(q)),
                "amqplib",
                folder,
            )
        elif verb == "consume" and positional:
            if bindings_in is None:
                sites.consume_queue(node, queue_of(positional[0]), bindings, "amqplib")
            else:
                sites.consume_queue_folded(
                    node,
                    lambda f, q=positional[0]: queue_of(q, f),
                    bindings_in,
                    "amqplib",
                    folder,
                )


_DAPR_JS = "@dapr/dapr"
_DAPR_JS_CLASSES = {
    (_DAPR_JS, "DaprClient"): "client",
    (_DAPR_JS, "DaprServer"): "server",
}
# pubsub methods by the kind of object they are called on: the client
# publishes, the server (and the client's streaming API) subscribes.
_DAPR_JS_METHODS = {
    "publish": ("client", "publish"),
    "publishBulk": ("client", "publish"),
    "subscribe": (None, "consume"),
    "subscribeWithOptions": ("server", "consume"),
    "subscribeToRoute": ("server", "consume"),
    "subscribeBulk": ("server", "consume"),
}


def extract_javascript_dapr(sites, language):
    """Dapr pub/sub of a JavaScript or TypeScript file importing
    ``@dapr/dapr``: ``X.pubsub.publish(pubsub, topic, ...)`` on a
    ``DaprClient`` and ``X.pubsub.subscribe(pubsub, topic, ...)`` (and its
    variants) on a ``DaprServer`` or a client, where X is a name or
    ``this.NAME`` every assignment binds to ``new`` of that class."""
    content, root = sites.content, sites.root
    modules = {**_required_members(root, content), **_js_modules(root, content)}
    if not any(m and m.split(".")[0] == _DAPR_JS for m in modules.values()):
        return

    def classify(value):
        value = _awaited(value)
        for (module, name), kind in _DAPR_JS_CLASSES.items():
            if _constructed(value, content, modules, ((module, name),)):
                return kind
        return None

    kinds = bound_kinds(root, content, modules, classify, _DAPR_JS_CLASSES)
    if not kinds:
        return
    folder = Folder(language, root, content)
    for node in _walk(root):
        found = _member_call(node, content) if node.type == "call_expression" else None
        if found is None or found[1] not in _DAPR_JS_METHODS:
            continue
        owner, _, member = found[0].rpartition(".")
        kind = kinds.get(owner)
        wanted, role = _DAPR_JS_METHODS[found[1]]
        if member != "pubsub" or kind is None or wanted not in (None, kind):
            continue
        positional = [
            c
            for c in node.child_by_field_name("arguments").named_children
            if c.type != "comment"
        ]
        given = tuple(positional[:2]) + (None,) * (2 - len(positional[:2]))
        sites.add_folded(
            node,
            role,
            "dapr",
            lambda f, given=given: "/".join(
                PLACEHOLDER if g is None else f.evaluate(g) for g in given
            ),
            "dapr",
            folder,
        )


_NEST_MICROSERVICES = "@nestjs/microservices"
# scip-typescript's symbol of a NestJS client's send or emit: the
# ClientProxy base class or a transport client (ClientKafka, ClientRMQ...)
# of @nestjs/microservices.
_NEST_CLIENT_METHOD = re.compile(
    r"scip-typescript npm @nestjs/microservices \S+ .*/Client\w*#(?:send|emit)\(\)\.$"
)
_NEST_CLIENTS = {
    "ClientProxy",
    "ClientKafka",
    "ClientRMQ",
    "ClientNats",
    "ClientRedis",
    "ClientMqtt",
    "ClientTCP",
}


def _const_objects(root, content):
    """{name: object literal} of the names declared once in the file, by
    ``const``, with an object literal."""
    found = {}
    for node in _walk(root):
        if node.type != "variable_declarator":
            continue
        name = node.child_by_field_name("name")
        if name is None or name.type != "identifier":
            continue
        parent = node.parent
        constant = (
            parent is not None
            and parent.type == "lexical_declaration"
            and parent.children
            and text(parent.children[0], content) == "const"
        )
        # Any other declaration of the name (a let, a var) is ambiguous.
        value = node.child_by_field_name("value") if constant else None
        found.setdefault(text(name, content), []).append(value)
    return {
        name: values[0]
        for name, values in found.items()
        if len(values) == 1 and values[0] is not None and values[0].type == "object"
    }


def _nest_escape(value):
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _nest_keys_ordered(keys):
    """Whether sorting ``keys`` by code point gives the order Nest gives them
    (``localeCompare``). That holds for keys of ASCII letters and digits whose
    order does not depend on case; other keys are not read."""
    if not all(re.fullmatch(r"[A-Za-z0-9]+", k) for k in keys):
        return False
    return sorted(keys) == sorted(keys, key=lambda k: (k.lower(), k.swapcase()))


def _nest_route(node, folder, content, objects=None, declared=None, depth=0):
    """A NestJS pattern as the route Nest matches it by
    (``transformPatternToRoute``): a string or number as written, an object
    as ``{"key":value,...}`` with sorted keys and quoted string values.
    ``objects`` are the file's ``_const_objects``; ``declared`` is (file,
    ``definition_values``): a name or member (``PATTERNS.LOGIN``) the index
    resolves to one declaration whose value is an object literal, in this
    module or another, is that object."""
    if node is None:
        return PLACEHOLDER
    if node.type == "identifier" and objects and text(node, content) in objects:
        node = objects[text(node, content)]
    elif (
        declared is not None
        and declared[1] is not None
        and depth < _NEST_DEPTH
        and node.type in ("identifier", "member_expression")
    ):
        name = (
            node if node.type == "identifier" else node.child_by_field_name("property")
        )
        found = declared[1](declared[0], name) if name is not None else []
        if len(found) == 1:
            file, language, root, defined, value = found[0]
            value = _unwrapped(value)
            if value is not None and value.type in _NEST_LITERALS:
                return _nest_route(
                    value,
                    Folder(language, root, defined),
                    defined,
                    None,
                    (file, declared[1]),
                    depth + 1,
                )
            if value is not None and value.type in ("identifier", "member_expression"):
                # A const naming another declaration (``ALIAS = PATTERNS.X``)
                # is followed in its own module.
                route = _nest_route(
                    value,
                    Folder(language, root, defined),
                    defined,
                    None,
                    (file, declared[1]),
                    depth + 1,
                )
                if route != PLACEHOLDER and PLACEHOLDER not in route:
                    return route
    if node.type == "number":
        written = text(node, content)
        return written if re.fullmatch(r"-?\d+", written) else PLACEHOLDER
    if node.type in ("true", "false", "null"):
        return node.type
    if node.type == "object":
        parts = []
        for pair in node.named_children:
            if pair.type == "comment":
                continue
            if pair.type != "pair":
                return PLACEHOLDER
            key = folder.evaluate(pair.child_by_field_name("key"))
            if pair.child_by_field_name("key").type == "property_identifier":
                key = text(pair.child_by_field_name("key"), content)
            route = _nest_member(
                pair.child_by_field_name("value"),
                folder,
                content,
                objects,
                declared,
                depth,
            )
            parts.append((key, route))
        keys = [k for k, _ in parts]
        if len(set(keys)) != len(keys) or not _nest_keys_ordered(keys):
            return PLACEHOLDER
        order = sorted(keys)
        routes = dict(parts)
        return "{" + ",".join(f'"{_nest_escape(k)}":{routes[k]}' for k in order) + "}"
    return folder.evaluate(node)


# How many declarations a NestJS pattern is followed through.
_NEST_DEPTH = 4
# Declared values a pattern name stands for.
_NEST_LITERALS = ("object", "string", "template_string", "number")


def _nest_member(value, folder, content, objects, declared, depth):
    """The route of an object pattern's property value: a string, written
    or held in a name (``{cmd: PATTERNS.LOGIN}`` where ``LOGIN: 'login'``,
    in this module or another), quoted as JSON quotes it; numbers,
    booleans, null and objects as ``_nest_route`` gives them."""
    if value.type in ("string", "template_string"):
        return f'"{_nest_escape(folder.evaluate(value))}"'
    if value.type in ("number", "true", "false", "null", "object"):
        return _nest_route(value, folder, content, objects, declared, depth)
    if (
        declared is not None
        and declared[1] is not None
        and depth < _NEST_DEPTH
        and value.type in ("identifier", "member_expression")
    ):
        name = (
            value
            if value.type == "identifier"
            else value.child_by_field_name("property")
        )
        found = declared[1](declared[0], name) if name is not None else []
        if len(found) == 1:
            file, language, root, defined, held = found[0]
            held = _unwrapped(held)
            if held is not None and held.type in _NEST_LITERALS + (
                "identifier",
                "member_expression",
                "true",
                "false",
                "null",
            ):
                return _nest_member(
                    held,
                    Folder(language, root, defined),
                    defined,
                    None,
                    (file, declared[1]),
                    depth + 1,
                )
    route = _nest_route(value, folder, content, objects, declared, depth)
    if route.startswith("{") or route == PLACEHOLDER:
        return route
    return f'"{_nest_escape(route)}"'


def _unwrapped(node):
    """The expression inside ``(x)``, ``x as T``, ``x satisfies T``."""
    while node is not None and node.type in (
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
    ):
        node = next((c for c in node.named_children if c.type != "comment"), None)
    return node


def _imported_from(name, modules, module):
    return modules.get(name, "") == f"{module}.{name}" or modules.get(
        name, ""
    ).startswith(f"{module}.")


def _nest_clients(root, content, modules):
    """Names (``this.x`` or ``x``) declared in the file only with a NestJS
    client type (``ClientProxy`` and its transport subclasses)."""
    found = {}
    for node in _walk(root):
        if node.type in ("public_field_definition", "field_definition"):
            name = node.child_by_field_name("name")
            written = "this." + text(name, content) if name is not None else None
        elif node.type in ("required_parameter", "optional_parameter"):
            pattern = node.child_by_field_name("pattern")
            if pattern is None or pattern.type != "identifier":
                continue
            # A parameter property (private x: T) is also this.x.
            modifier = any(
                c.type in ("accessibility_modifier", "readonly")
                or text(c, content) == "readonly"
                for c in node.children
            )
            written = ("this." if modifier else "") + text(pattern, content)
        elif node.type == "variable_declarator":
            name = node.child_by_field_name("name")
            written = text(name, content) if name is not None else None
        else:
            continue
        annotation = node.child_by_field_name("type")
        if written is None or annotation is None:
            continue
        kind = annotation.named_children[0] if annotation.named_children else None
        typed = text(kind, content) if kind is not None else ""
        found.setdefault(written, set()).add(
            typed in _NEST_CLIENTS
            and _imported_from(typed, modules, _NEST_MICROSERVICES)
        )
    return {name for name, kinds in found.items() if kinds == {True}}


def _nest_message_payloads(method, modules, content, kind):
    """(direction, start, end, None) of the types a Nest pattern handler writes
    for the message (its parameter decorated ``@Payload()``, else its first
    parameter when that has no decorator, as Nest passes the data first)
    and, for a ``@MessagePattern``, its reply (the return type)."""
    found = []
    parameters = method.child_by_field_name("parameters")
    written = [] if parameters is None else parameters.named_children

    def decorators(parameter):
        return [
            d.named_children[0].child_by_field_name("function")
            for d in parameter.named_children
            if d.type == "decorator"
            and d.named_children
            and d.named_children[0].type == "call_expression"
        ]

    data = next(
        (
            p
            for p in written
            if any(
                f is not None
                and f.type == "identifier"
                and text(f, content) == "Payload"
                and _imported_from("Payload", modules, _NEST_MICROSERVICES)
                for f in decorators(p)
            )
        ),
        None,
    )
    if (
        data is None
        and written
        and not any(d.type == "decorator" for d in written[0].named_children)
    ):
        data = written[0]
    span = None if data is None else _type_span(data.child_by_field_name("type"))
    if span is not None:
        found.append(("request", *span, None))
    if kind == "message":
        span = _type_span(method.child_by_field_name("return_type"))
        if span is not None:
            found.append(("response", *span, None))
    return tuple(found)


def extract_nest_microservices(sites, language):
    """NestJS microservice patterns: ``@MessagePattern``/``@EventPattern``
    handlers of controllers consume, and a client's ``send``/``emit``
    publish. A message and an event of the same pattern are different
    destinations, as Nest matches them separately."""
    content, root = sites.content, sites.root
    modules = _js_modules(root, content)
    imported = any(m and m.startswith(_NEST_MICROSERVICES) for m in modules.values())
    # A client the file does not declare (another class's field, a
    # wrapper's getter) is found by the method the index resolves.
    typed = sites.symbols_at is not None and (
        b".send(" in content or b".emit(" in content
    )
    if not imported and not typed:
        return
    folder = Folder(language, root, content)
    objects = _const_objects(root, content)

    def decorator_call(node):
        call = node.named_children[0] if node.named_children else None
        if call is None or call.type != "call_expression":
            return None, []
        function = call.child_by_field_name("function")
        if function is None or function.type != "identifier":
            return None, []
        arguments = call.child_by_field_name("arguments")
        found = [] if arguments is None else arguments.named_children
        return text(function, content), [c for c in found if c.type != "comment"]

    for node in _walk(root) if imported else ():
        if node.type != "class_declaration":
            continue
        decorators = [c for c in node.named_children if c.type == "decorator"]
        if node.parent is not None and node.parent.type == "export_statement":
            decorators += [
                c for c in node.parent.named_children if c.type == "decorator"
            ]
        if not any(
            decorator_call(d)[0] == "Controller"
            and _imported_from("Controller", modules, "@nestjs/common")
            for d in decorators
        ):
            continue
        body = node.child_by_field_name("body")
        for member, decorators in decorated_members(body):
            if member.type != "method_definition":
                continue
            for item in decorators:
                name, arguments = decorator_call(item)
                if name not in ("MessagePattern", "EventPattern") or not (
                    _imported_from(name, modules, _NEST_MICROSERVICES)
                ):
                    continue
                kind = "message" if name == "MessagePattern" else "event"
                payloads = _nest_message_payloads(member, modules, content, kind)
                route = _nest_route(
                    arguments[0] if arguments else None,
                    folder,
                    content,
                    objects,
                    (sites.file, sites.definition_values),
                )
                sites.add(
                    item,
                    "consume",
                    "nestjs",
                    f"{kind}:{route}",
                    "nestjs-microservices",
                    sites.declaration(member),
                    payloads=payloads,
                )
    clients = _nest_clients(root, content, modules) if imported else {}
    if not clients and not typed:
        return
    for node in _walk(root):
        if node.type != "call_expression":
            continue
        found = _member_call(node, content)
        if found is None or found[1] not in ("send", "emit"):
            continue
        found_by = None
        if found[0] not in clients:
            method = node.child_by_field_name("function").child_by_field_name(
                "property"
            )
            if not typed or not any(
                _NEST_CLIENT_METHOD.match(symbol)
                for symbol in sites.symbols_at(method) or ()
            ):
                continue
            found_by = "symbol"
        arguments = [
            c
            for c in node.child_by_field_name("arguments").named_children
            if c.type != "comment"
        ]
        if not arguments:
            continue
        kind = "message" if found[1] == "send" else "event"
        # The data the client sends; its types come from the TypeScript
        # compiler, by the span (ts_facts).
        data = arguments[1] if len(arguments) > 1 else None
        sites.found_by = found_by
        try:
            _nest_send(sites, node, kind, arguments, data, folder, objects)
        finally:
            sites.found_by = None


def _nest_send(sites, node, kind, arguments, data, folder, objects):
    """The publish site of a NestJS client's send (a message) or emit (an
    event)."""
    content = sites.content
    declared = (sites.file, sites.definition_values)
    sites.add_folded(
        node,
        "publish",
        "nestjs",
        lambda f, a=arguments[0], k=kind: (
            f"{k}:{_nest_route(a, f, content, objects, declared)}"
        ),
        "nestjs-microservices",
        folder,
        payloads=(
            () if data is None else (("request", data.start_byte, data.end_byte, None),)
        ),
    )


def extract_javascript(sites, language):
    content, root = sites.content, sites.root
    modules = _js_modules(root, content)

    def classify(value):
        stomp = value_kind(value, content, modules)
        if stomp is not None:
            return stomp
        if _constructed(value, content, modules, _PUBSUB_CLASSES):
            return "graphql-pubsub"
        if _constructed(value, content, modules, _REDIS_PUBSUB):
            return "redis"
        return None

    names = bound_kinds(root, content, modules, classify)
    # AngularJS ngStomp's injected service, read as $http is in web.py.
    if b"$stomp" in content:
        names["$stomp"] = "stompjs"
    stomp_calls = any(c == "stomp" for c, _ in sites.library_calls.values())
    if not names and not stomp_calls:
        return
    folder = Folder(language, root, content)
    for node in _walk(root):
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function.type != "member_expression" or arguments is None:
            continue
        owner = text(function.child_by_field_name("object"), content)
        kind = names.get(owner)
        found_by = None
        if kind is None:
            # A STOMP client only the access path shows (made elsewhere).
            client, kind = library_kind(sites, node)
            if client != "stomp":
                continue
            found_by = "access-path"
        verb = text(function.child_by_field_name("property"), content)
        positional = [c for c in arguments.named_children if c.type != "comment"]
        if not positional:
            continue
        if kind in _STOMP_VERBS:
            if verb not in _STOMP_VERBS[kind]:
                continue
            role, options = _STOMP_VERBS[kind][verb]
            target = positional[0]
            if options or (options is None and target.type == "object"):
                found = _js_object(target, content)
                if "destination" not in found:
                    continue
                target = found["destination"]
            sites.found_by = found_by
            try:
                sites.add_folded(node, role, "stomp", _evaluator(target), kind, folder)
            finally:
                sites.found_by = None
            continue
        if verb == "publish":
            role, topics = "publish", [positional[0]]
        elif verb in ("asyncIterator", "asyncIterableIterator", "subscribe"):
            first = positional[0]
            role = "consume"
            topics = (
                [c for c in first.named_children if c.type != "comment"]
                if first.type == "array"
                else [first]
            )
        else:
            continue
        for topic in topics:
            name = folder.evaluate(topic)
            if kind == "redis":
                sites.add(node, role, "redis", name, "graphql-redis-subscriptions")
            elif PLACEHOLDER in name:
                sites.add(node, role, kind, name, "graphql-subscriptions")
            else:
                # An in-memory PubSub delivers only to its own instance.
                sites.add(
                    node,
                    role,
                    kind,
                    f"{sites.file}#{owner}/{name}",
                    "graphql-subscriptions",
                )


def extract_messaging(
    tree,
    content,
    repository_id,
    file,
    definitions,
    language,
    *,
    constants=None,
    template_exchange=None,
    application_prefixes=None,
    calls_of=None,
    symbols_at=None,
    definition_values=None,
    go_facts=None,
    environment=None,
    config=None,
    library_calls=None,
):
    """Publish and consume sites, and unread ones, of one source file.

    ``template_exchange`` is the exchange a Spring RabbitTemplate of the
    file's module sends to when given only a routing key, None if unknown.
    ``calls_of(name)`` gives the calls of the file's module-level function
    ``name`` and their arguments (JavaScript/TypeScript), for destinations
    built from its parameters. ``go_facts`` is (calls, literals, reason) of
    a Go file that imports a broker client (``extract_go``).
    ``symbols_at(node)`` gives the SCIP symbols the index records at a
    node of a Python file, for a client the code declares by type.
    ``environment(name, fallback)`` is the text an environment variable
    read holds where the file runs, for a Go destination read from one.
    ``config`` (``config_documents.FileConfig``) gives the values the
    repository's configuration documents nearest the file set at a key
    path, for a Go destination read from a configuration struct.
    ``library_calls`` maps the spans of the file's calls that
    JS_CLIENT_PATTERNS match to their (client, kind).
    ``definition_values(file, name)`` gives the values of the declarations
    the index resolves a JavaScript/TypeScript name to (a NestJS pattern
    held in another module's constant object).
    """
    sites = _Sites(tree, content, repository_id, file, definitions)
    sites.library_calls = library_calls or {}
    sites.calls_of = calls_of
    sites.symbols_at = symbols_at
    sites.definition_values = definition_values
    sites.environment = environment
    sites.config = config
    if config is not None:
        sites.config_used = config.used
        # Values read before this file's sites (folding elsewhere) are not
        # theirs.
        sites.config_used.clear()
    if language == "java":
        extract_java(sites, constants, template_exchange, application_prefixes)
    elif language == "python":
        imports = _python_imports(sites.root, content)
        extract_python(sites, imports)
        extract_python_clients(sites, imports)
        extract_python_dapr(sites, imports)
    elif language == "go":
        if go_facts is not None:
            extract_go(sites, go_facts)
    elif language in ("javascript", "typescript"):
        extract_javascript(sites, language)
        extract_javascript_brokers(sites, language)
        extract_nest_microservices(sites, language)
        extract_javascript_dapr(sites, language)
    return sites.endpoints, sites.unread


# What a published message holds when the code builds it from a literal:
# the keys of the dict, object or map literal in the publishing call's
# arguments. Read from the syntax tree by node kinds alone, the same for
# Python, Go, TypeScript and JavaScript: no library or function names.
_LITERALS = frozenset({"dictionary", "object", "composite_literal"})
_CALLS = frozenset({"call", "call_expression", "new_expression"})
_PAIRS = frozenset({"pair", "keyed_element"})


class PayloadKeys:
    """``payload_keys(file, line, column)``: the sorted literal keys of the
    message the call at that place publishes, or None when its arguments
    build none.

    The candidates are the dict, object and Go map literals in the call's
    arguments, outside functions written there. A literal another call
    serializes or wraps (``json.dumps({...})``, ``Buffer.from(JSON.stringify
    ({...}))``) is the message, rather than an options literal beside it,
    so when any candidate sits inside a call within the arguments, those
    are taken; else the arguments' own literals. A literal holding another
    candidate inside a call (``{topic, messages: [{value: encode({...})}]}``)
    is an envelope, not the message. A key is a string literal or a plain
    name (``{id}``, ``{id: x}``); a literal with any other key, or a Go
    struct literal (its type names its fields), gives none."""

    _KEPT = 16

    def __init__(self, root):
        from collections import OrderedDict

        self.root = root
        self.trees = OrderedDict()
        self.parsers = {}

    def _tree(self, file):
        from pathlib import PurePosixPath

        from deepthought.analysis.tools.tree_sitter.syntax import (
            LANGUAGES,
            make_parser,
            parse_source,
            script_source,
        )

        if file in self.trees:
            self.trees.move_to_end(file)
            return self.trees[file]
        suffix = PurePosixPath(file).suffix
        language = next(
            (
                name
                for name, (suffixes, _, _) in LANGUAGES.items()
                if suffix in suffixes
                and name in ("python", "go", "typescript", "javascript")
            ),
            None,
        )
        found = (None, None, None)
        if language is not None:
            try:
                suffix, content = script_source(file, (self.root / file).read_bytes())
                key = (language, suffix)
                if key not in self.parsers:
                    self.parsers[key] = make_parser(language, suffix)
                found = (
                    language,
                    parse_source(self.parsers[key], language, suffix, content),
                    content,
                )
            except (OSError, ImportError, ValueError):
                found = (None, None, None)
        self.trees[file] = found
        while len(self.trees) > self._KEPT:
            self.trees.popitem(last=False)
        return found

    def __call__(self, file, line, column):
        if line is None or column is None:
            return None
        language, tree, content = self._tree(file)
        if tree is None:
            return None
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        while node is not None and node.type not in _CALLS:
            node = node.parent
        arguments = node.child_by_field_name("arguments") if node is not None else None
        if arguments is None:
            return None
        found = []  # (literal, inside a call within the arguments)
        stack = [(child, False) for child in arguments.named_children]
        while stack:
            current, wrapped = stack.pop()
            if current.type in _FUNCTION_LITERALS:
                continue
            if current.type == "identifier":
                # A name the code set to a literal before the call
                # (``order = {"orderId": i}; publish(json.dumps(order))``).
                held = self._held(current, node, content)
                if held is not None:
                    found.append((held, wrapped))
                continue
            if self._literal(current, language):
                found.append((current, wrapped))
            inner = wrapped or current.type in _CALLS
            stack.extend((child, inner) for child in current.named_children)
        if any(wrapped for _, wrapped in found):
            found = [(f, w) for f, w in found if w]
        literals = [f for f, _ in found]
        # An envelope holds another candidate inside a call.
        messages = [
            f
            for f in literals
            if not any(
                other is not f and self._serialized_within(other, f)
                for other in literals
            )
        ]
        keys = set()
        for literal in messages:
            named = self._keys(literal, content, language)
            if named is None:
                return None
            keys |= named
        return sorted(keys) or None

    def _held(self, name, call, content):
        """The literal the last assignment of ``name`` before ``call`` in
        its scope (the function around it, or the file) gives it, or None
        when that assignment gives anything else."""
        text = content[name.start_byte : name.end_byte]
        scope = call.parent
        while scope is not None and scope.type not in _SCOPES:
            scope = scope.parent
        if scope is None:
            return None
        last = None
        stack = [scope]
        while stack:
            current = stack.pop()
            if current is not scope and current.type in _SCOPES:
                continue
            if current.start_byte >= call.start_byte:
                continue
            sides = _ASSIGNED.get(current.type)
            if sides is not None:
                left = current.child_by_field_name(sides[0])
                right = current.child_by_field_name(sides[1])
                if left is not None and left.type == "expression_list":
                    left = (
                        left.named_children[0] if left.named_child_count == 1 else None
                    )
                if right is not None and right.type == "expression_list":
                    right = (
                        right.named_children[0]
                        if right.named_child_count == 1
                        else None
                    )
                if (
                    left is not None
                    and left.type == "identifier"
                    and content[left.start_byte : left.end_byte] == text
                    and (last is None or current.start_byte > last[0])
                ):
                    last = (current.start_byte, right)
            stack.extend(current.named_children)
        if last is None or last[1] is None:
            return None
        return last[1] if self._literal(last[1], None) else None

    @staticmethod
    def _literal(node, language):
        if node.type not in _LITERALS:
            return False
        if node.type == "composite_literal":
            kind = node.child_by_field_name("type")
            return kind is not None and kind.type == "map_type"
        return True

    @staticmethod
    def _serialized_within(inner, outer):
        up = inner.parent
        through_call = False
        while up is not None and up.id != outer.id:
            if up.type in _CALLS:
                through_call = True
            up = up.parent
        return up is not None and through_call

    @staticmethod
    def _keys(literal, content, language):
        body = (
            literal.child_by_field_name("body")
            if literal.type == "composite_literal"
            else literal
        )
        if body is None:
            return None
        keys = set()
        for child in body.named_children:
            if child.type == "comment":
                continue
            if child.type == "shorthand_property_identifier":
                keys.add(content[child.start_byte : child.end_byte].decode())
                continue
            if child.type not in _PAIRS:
                # A spread, a splat or a computed member: keys not known.
                return None
            key = (
                child.child_by_field_name("key")
                if child.type == "pair"
                else (child.named_children[0] if child.named_children else None)
            )
            if key is not None and key.type == "literal_element":
                key = key.named_children[0] if key.named_children else None
            text = PayloadKeys._key_text(key, content)
            if text is None:
                return None
            keys.add(text)
        return keys

    @staticmethod
    def _key_text(key, content):
        if key is None:
            return None
        if key.type in ("property_identifier",):
            return content[key.start_byte : key.end_byte].decode()
        if key.type in ("string", "interpreted_string_literal", "raw_string_literal"):
            parts = [
                c
                for c in key.named_children
                if c.type in ("string_content", "string_fragment")
            ]
            if len(parts) == 1:
                return content[parts[0].start_byte : parts[0].end_byte].decode()
            raw = content[key.start_byte : key.end_byte].decode()
            inner = raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] else None
            if inner is not None and not any(c in inner for c in "{}$\\"):
                return inner
        return None


_FUNCTION_LITERALS = frozenset(
    {"lambda", "arrow_function", "function_expression", "func_literal"}
)
# Where a name set before a call is looked up: the function around it, or
# the file.
_SCOPES = frozenset(
    {
        "function_definition",
        "function_declaration",
        "method_declaration",
        "method_definition",
        "arrow_function",
        "function_expression",
        "func_literal",
        "lambda",
        "module",
        "program",
        "source_file",
    }
)
# Assignments by their (name, value) fields.
_ASSIGNED = {
    "assignment": ("left", "right"),
    "variable_declarator": ("name", "value"),
    "assignment_expression": ("left", "right"),
    "short_var_declaration": ("left", "right"),
    "assignment_statement": ("left", "right"),
}
