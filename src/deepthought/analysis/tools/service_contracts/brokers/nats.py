"""NATS subjects, in every language with a NATS client.

A subject is a destination of broker ``nats``. Publishing (``Publish``,
``PublishMsg``, ``PublishRequest``, ``PublishAsync``) and requests
(``Request``, ``RequestWithContext``) publish to it; subscriptions
(``Subscribe``, ``QueueSubscribe``, ``ChanSubscribe``, ``PullSubscribe``
and their Sync forms) consume from it. These are the clients' documented
APIs: nats.go's ``Conn``, ``EncodedConn`` and ``JetStreamContext`` (and
the ``jetstream`` package's ``Publish(ctx, subject, data)``), with a
``Msg{Subject: ...}`` literal for ``PublishMsg``; nats-py's ``publish``,
``request``, ``subscribe`` and ``pull_subscribe`` of its client and
JetStream context; and nats.js's ``publish``, ``request`` and
``subscribe``. A JetStream consumer configuration (``ConsumerConfig``
with ``FilterSubject`` or ``FilterSubjects``) consumes the subjects it
filters on; one without a filter takes the whole stream and is not read.
An endpoint of a nats.go ``micro`` service consumes the requests sent to
its subject (its name, or the subject its options give, under the prefixes
of the groups it is added to).
Which call is the client's is decided by the language's type
facts: go/types for Go, the SCIP index for Python, JavaScript and
TypeScript.

A subscription's subject may hold wildcards: ``*`` matches one token and a
final ``>`` one or more. Such a subscription stays a destination as
written, and also consumes each subject published in the graph that it
matches (``expand_wildcards``), as the NATS server delivers.
"""

import dataclasses
import re

BROKER = "nats"
# nats.go's packages, by import path.
GO_CORE = "github.com/nats-io/nats.go"
GO_JETSTREAM = "github.com/nats-io/nats.go/jetstream"
# Method -> (role, subject argument index) for nats.go's core client and
# legacy JetStream context (no context argument).
_GO_CORE = {
    "Publish": ("publish", 0),
    "PublishRequest": ("publish", 0),
    "PublishAsync": ("publish", 0),
    "Request": ("publish", 0),
    "RequestWithContext": ("publish", 1),
    "Subscribe": ("consume", 0),
    "SubscribeSync": ("consume", 0),
    "QueueSubscribe": ("consume", 0),
    "QueueSubscribeSync": ("consume", 0),
    "QueueSubscribeSyncWithChan": ("consume", 0),
    "ChanSubscribe": ("consume", 0),
    "ChanQueueSubscribe": ("consume", 0),
    "PullSubscribe": ("consume", 0),
}
# The jetstream package's publishers take a context first.
_GO_JETSTREAM = {
    "Publish": ("publish", 1),
    "PublishAsync": ("publish", 0),
}
# Consumer configurations, the subjects a JetStream consumer receives:
# ``FilterSubject`` or ``FilterSubjects`` of the jetstream package's
# ``ConsumerConfig``/``OrderedConsumerConfig`` and nats.go's legacy
# ``ConsumerConfig`` (the libraries' documented fields).
GO_CONSUMER_CONFIGS = frozenset(
    {
        (GO_JETSTREAM, "ConsumerConfig"),
        (GO_JETSTREAM, "OrderedConsumerConfig"),
        (GO_CORE, "ConsumerConfig"),
    }
)
# nats.go's service framework: ``AddEndpoint(name, handler, opts...)`` of a
# ``Service`` or ``Group`` receives requests on its name, or on the subject
# ``WithEndpointSubject(subject)`` gives; a group's endpoints are under the
# prefix ``AddGroup(prefix)`` gives (``prefix.subject``), and the
# ``EndpointConfig{Subject: ...}`` of a service's configuration is an
# endpoint too (the micro package's documented API).
GO_MICRO = "github.com/nats-io/nats.go/micro"
MICRO_ENDPOINT = "AddEndpoint"
MICRO_SUBJECT = "WithEndpointSubject"
MICRO_GROUP = "AddGroup"
MICRO_SERVICE = "Service"
MICRO_ENDPOINT_CONFIG = (GO_MICRO, "EndpointConfig")
# The npm packages of nats.js, as package.json names them.
SCRIPT_PACKAGES = frozenset(
    {"nats", "@nats-io/transport-node", "@nats-io/nats-core", "@nats-io/jetstream"}
)
# Python and JavaScript client methods -> role.
_SCRIPT = {
    "publish": "publish",
    "request": "publish",
    "subscribe": "consume",
    "pull_subscribe": "consume",
}
# scip-python's symbol of a nats-py method:
# "scip-python python nats-py 2.6.0 `nats.aio.client`/Client#publish()."
PYTHON_METHOD = re.compile(
    r"scip-python python (?:nats-py|nats-core|nats-jetstream) \S+ .*#(\w+)\(\)\.$"
)
# scip-typescript's symbol of a nats.js method:
# "scip-typescript npm nats 2.19.0 lib/nats-base-client/`core.d.ts`/
# NatsConnection#publish()."
SCRIPT_METHOD = re.compile(
    r"scip-typescript npm (?:nats|@nats-io/\S+) \S+ .*#(\w+)\(\)\.$"
)


def go_argument(declared, method):
    """(role, subject argument index) of a nats.go method, else None."""
    if declared == GO_CORE:
        return _GO_CORE.get(method)
    if declared == GO_JETSTREAM:
        return _GO_JETSTREAM.get(method)
    return None


def script_role(method):
    return _SCRIPT.get(method)


def _tokens_match(pattern, subject):
    if not pattern:
        return not subject
    if pattern[0] == ">":
        return len(pattern) == 1 and bool(subject)
    if not subject:
        return False
    return (pattern[0] == "*" or pattern[0] == subject[0]) and _tokens_match(
        pattern[1:], subject[1:]
    )


def matches(pattern, subject):
    """Whether a subscription to ``pattern`` receives ``subject``."""
    return _tokens_match(pattern.split("."), subject.split("."))


def is_wildcard(subject):
    return any(token in ("*", ">") for token in subject.split("."))


def expand_wildcards(endpoints):
    """``endpoints`` and, for each NATS subscription with wildcards, one
    consume endpoint per concrete subject published in ``endpoints`` that it
    matches."""
    published = sorted(
        {
            e.destination
            for e in endpoints
            if e.broker == BROKER
            and e.role == "publish"
            and not is_wildcard(e.destination)
        }
    )
    added = []
    for endpoint in endpoints:
        if (
            endpoint.broker != BROKER
            or endpoint.role != "consume"
            or not is_wildcard(endpoint.destination)
        ):
            continue
        for subject in published:
            if matches(endpoint.destination, subject):
                added.append(
                    dataclasses.replace(
                        endpoint,
                        id=f"{endpoint.id}:{subject}",
                        destination=subject,
                    )
                )
    return list(endpoints) + added


def python_endpoints(file, tree, content, symbols, repository_id, definitions):
    """(MessageEndpoints, MessageUnreads) of one Python file's nats-py
    calls: each ``x.m(...)`` the scip-python index (``symbols(file, line,
    column)``) names as a nats-py method, keyed by the subject its first
    argument (or ``subject=``) folds to."""
    from ..values.folding import Folder
    from ..routes.http import PLACEHOLDER
    from .messaging import _Sites, _walk

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder("python", tree.root_node, content)
    for node in _walk(tree.root_node):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        name = callee.child_by_field_name("attribute")
        method = content[name.start_byte : name.end_byte].decode("utf-8", "replace")
        role = script_role(method)
        if role is None:
            continue
        line, column = name.start_point[0] + 1, name.start_point[1]
        if not any(
            m and m.group(1) == method
            for m in map(PYTHON_METHOD.match, symbols(file, line, column) or ())
        ):
            continue
        subject = None
        arguments = node.child_by_field_name("arguments")
        for argument in arguments.named_children if arguments else ():
            if argument.type == "keyword_argument":
                key = argument.child_by_field_name("name")
                if content[key.start_byte : key.end_byte] == b"subject":
                    subject = argument.child_by_field_name("value")
            elif argument.type != "comment" and subject is None:
                subject = argument
                break
        sites.add_folded(
            node,
            role,
            BROKER,
            lambda f, subject=subject: (
                f.evaluate(subject) if subject is not None else PLACEHOLDER
            ),
            "nats-py",
            folder,
        )
    return sites.endpoints, sites.unread
