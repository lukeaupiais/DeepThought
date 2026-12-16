"""MQTT topics, in every language with an MQTT client.

A topic is a destination of broker ``mqtt``. Publishing sends to it and a
subscription consumes from it, through the clients' documented APIs:

- Python (scip-python): paho-mqtt's ``Client.publish(topic, ...)``,
  ``subscribe(topic | (topic, qos) | [(topic, qos), ...])`` and
  ``message_callback_add(subscription, callback)``; aiomqtt's (and its
  earlier name asyncio-mqtt's) ``Client.publish`` and ``subscribe``;
  fastapi-mqtt's ``FastMQTT.publish`` and ``subscribe`` (also as a
  decorator).
- JavaScript and TypeScript (scip-typescript): MQTT.js's
  ``MqttClient.publish``/``publishAsync`` and ``subscribe``/
  ``subscribeAsync`` (a topic, an array of topics, or an object keyed by
  topic).
- Go (go/types, read in ``messaging.extract_go``): Eclipse Paho's
  ``Client.Publish(topic, ...)``, ``Subscribe(topic, ...)`` and
  ``AddRoute(topic, ...)``, and paho.golang's ``Publish{Topic: ...}`` and
  ``SubscribeOptions{Topic: ...}`` literals.

Which call is the client's is decided by the language's type facts, never by
a method name alone. paho-mqtt calls its callbacks (``client.on_connect =
handler``, ``on_message``, ...) with the client as their first argument, so
where scip-python resolves the assigned attribute to a paho-mqtt Client
callback and the assigned name to a function of the same file, calls on that
function's first parameter (after ``self``) are the client's too: the
documented place to subscribe is ``on_connect``. A topic folds like every other destination (literals,
constants, templates, and the callers of a wrapper function).

A subscription's topic filter may hold wildcards: ``+`` matches one level and
a final ``#`` any number of levels (also none). Such a subscription stays a
destination as written, and also consumes each topic published in the graph
that it matches (``expand_wildcards``), as the broker delivers. A shared
subscription (``$share/<group>/<filter>``, or ``$queue/<filter>``) consumes
its filter.
"""

import dataclasses
import re

BROKER = "mqtt"
# Eclipse Paho for Go: its packages, by import path.
GO_PAHO = "github.com/eclipse/paho.mqtt.golang"
GO_PAHO_V5 = "github.com/eclipse/paho.golang/paho"
GO_AUTOPAHO = "github.com/eclipse/paho.golang/autopaho"
GO_IMPORTS = (GO_PAHO, "github.com/eclipse/paho.golang")
# Method -> (role, topic argument index) of Paho's Go Client.
_GO_PAHO = {
    "Publish": ("publish", 0),
    "Subscribe": ("consume", 0),
    "AddRoute": ("consume", 0),
}
# paho.golang's packet literals: type -> role (their Topic element).
GO_LITERALS = {"Publish": "publish", "SubscribeOptions": "consume"}

# A Python client's method as scip-python names it ("scip-python python
# paho-mqtt 2.1.0 `paho.mqtt.client`/Client#publish()."): group 1 the
# method. The package may be named after the workspace when the stubs are
# vendored, so only the module and the class are matched.
_PYTHON_METHOD = re.compile(
    r"^scip-python python \S+ \S+ "
    r"`(?:paho\.mqtt\.client|aiomqtt\.client|asyncio_mqtt\.client|"
    r"fastapi_mqtt\.fastmqtt)`/(?:Client|FastMQTT)#(\w+)\(\)\.$"
)
# A paho-mqtt Client callback attribute (on_connect, on_message, ...).
_PYTHON_CALLBACK = re.compile(
    r"^scip-python python \S+ \S+ `paho\.mqtt\.client`/Client#on_\w+(?:\(\))?\.$"
)
_PYTHON_ROLES = {
    "publish": "publish",
    "subscribe": "consume",
    "message_callback_add": "consume",
}
# MQTT.js's client as scip-typescript names it ("scip-typescript npm mqtt
# 5.10.1 build/lib/`client.d.ts`/MqttClient#publish().").
_SCRIPT_METHOD = re.compile(r"^scip-typescript npm mqtt \S+ .*MqttClient#(\w+)\(\)\.$")
_SCRIPT_ROLES = {
    "publish": "publish",
    "publishAsync": "publish",
    "subscribe": "consume",
    "subscribeAsync": "consume",
}
CLIENTS = ("paho-mqtt", "aiomqtt", "fastapi-mqtt", "mqtt.js", "paho.golang")
# Quick gate: text that may name an MQTT client.
_GATE = re.compile(rb"mqtt", re.IGNORECASE)
_SHARED = re.compile(r"^\$share/[^/]+/|^\$queue/")


def may_hold(content):
    return _GATE.search(content) is not None


def go_argument(declared, method):
    """(role, topic argument index) of a Paho Go method, else None."""
    if declared == GO_PAHO:
        return _GO_PAHO.get(method)
    return None


def go_literal(path, name):
    """The role of a paho.golang packet literal's Topic, else None."""
    if path in (GO_PAHO_V5, GO_AUTOPAHO):
        return GO_LITERALS.get(name)
    return None


def filter_of(topic):
    """The topic filter a subscription consumes (shared prefix removed)."""
    return _SHARED.sub("", topic)


def _levels_match(pattern, topic):
    if not pattern:
        return not topic
    if pattern[0] == "#":
        return len(pattern) == 1
    if not topic:
        return False
    # A published family's variable level (+) is covered only by a
    # wildcard level.
    if topic[0] == "+":
        return pattern[0] == "+" and _levels_match(pattern[1:], topic[1:])
    return (pattern[0] == "+" or pattern[0] == topic[0]) and _levels_match(
        pattern[1:], topic[1:]
    )


def matches(pattern, topic):
    """Whether a subscription to ``pattern`` receives ``topic``. Topics
    starting with ``$`` are not matched by a filter starting with a
    wildcard, as brokers deliver."""
    if topic.startswith("$") and pattern[:1] in ("+", "#"):
        return False
    return _levels_match(pattern.split("/"), topic.split("/"))


def is_wildcard(topic):
    return any(level in ("+", "#") for level in topic.split("/"))


def expand_wildcards(endpoints):
    """``endpoints`` and, for each MQTT subscription with wildcards, one
    consume endpoint per topic published in ``endpoints`` that it matches: a
    concrete topic, or a family with + levels (a topic built from variable
    levels) that the filter covers whatever those levels hold."""
    published = sorted(
        {
            e.destination
            for e in endpoints
            if e.broker == BROKER and e.role == "publish" and "#" not in e.destination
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
        for topic in published:
            if topic != endpoint.destination and matches(endpoint.destination, topic):
                added.append(
                    dataclasses.replace(
                        endpoint, id=f"{endpoint.id}:{topic}", destination=topic
                    )
                )
    return list(endpoints) + added


def _client(language, symbol):
    """(client, method) a symbol names, else None."""
    if language == "python":
        match = _PYTHON_METHOD.match(symbol)
        if match is None:
            return None
        module = symbol.split("`")[1]
        client = (
            "paho-mqtt"
            if module.startswith("paho")
            else "fastapi-mqtt"
            if module.startswith("fastapi")
            else "aiomqtt"
        )
        return client, match.group(1)
    match = _SCRIPT_METHOD.match(symbol)
    return ("mqtt.js", match.group(1)) if match is not None else None


def _topics(node, role):
    """The nodes holding the topics a topic argument gives: itself; for a
    subscription, each element of a list or array (the first item of a
    (topic, qos) tuple or of an array), or each key of an object."""
    if node.type in ("parenthesized_expression",) and node.named_children:
        return _topics(node.named_children[0], role)
    if role == "consume" and node.type in ("list", "array"):
        found = []
        for item in node.named_children:
            if item.type == "comment":
                continue
            found.extend(_topics(item, role))
        return found
    if role == "consume" and node.type == "tuple":
        items = [c for c in node.named_children if c.type != "comment"]
        return [items[0]] if items else []
    if role == "consume" and node.type == "object":
        keys = []
        for pair in node.named_children:
            if pair.type == "pair":
                key = pair.child_by_field_name("key")
                if key is not None:
                    keys.append(key)
        return keys
    return [node]


def _paho_callbacks(file, root, content, indexed):
    """{(function node id, parameter name)} of the functions of a file that
    are assigned as paho-mqtt Client callbacks, with the name of the
    parameter the client is passed as."""
    from ..jobs.python_jobs import _at, _walk

    assigned = set()
    for node in _walk(root):
        if node.type != "assignment":
            continue
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or right is None or left.type != "attribute":
            continue
        attribute = left.child_by_field_name("attribute")
        if not any(
            _PYTHON_CALLBACK.match(s) for s in _at(indexed.symbols, file, attribute)
        ):
            continue
        named = (
            right.child_by_field_name("attribute")
            if right.type == "attribute"
            else right
        )
        if named is None or named.type != "identifier":
            continue
        assigned.update(_at(indexed.symbols, file, named))
    if not assigned:
        return set()
    found = set()
    for node in _walk(root):
        if node.type != "function_definition":
            continue
        name = node.child_by_field_name("name")
        if not assigned.intersection(_at(indexed.defined, file, name)):
            continue
        parameters = node.child_by_field_name("parameters")
        names = [
            content[p.start_byte : p.end_byte].decode("utf-8", "replace")
            for p in (parameters.named_children if parameters is not None else ())
            if p.type == "identifier"
            or p.type in ("typed_parameter", "default_parameter")
        ]
        names = [n.split(":")[0].split("=")[0].strip() for n in names]
        if names and names[0] in ("self", "cls"):
            names = names[1:]
        if names:
            found.add((node.id, names[0]))
    return found


def _enclosing_function(node):
    current = node.parent
    while current is not None and current.type != "function_definition":
        current = current.parent
    return current


def endpoints(
    file, language, tree, content, indexed, repository_id, definitions, calls_of=None
):
    """(MessageEndpoints, MessageUnreads) of one Python, JavaScript or
    TypeScript file's MQTT client calls."""
    from ..values.folding import Folder
    from ..routes.http import PLACEHOLDER
    from .messaging import _Sites
    from ..jobs.python_jobs import _at, _walk

    sites = _Sites(tree, content, repository_id, file, definitions)
    sites.calls_of = calls_of
    folder = Folder(language, sites.root, content)
    python = language == "python"
    roles = _PYTHON_ROLES if python else _SCRIPT_ROLES
    callbacks = _paho_callbacks(file, sites.root, content, indexed) if python else set()
    for node in _walk(sites.root):
        if node.type != ("call" if python else "call_expression"):
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != (
            "attribute" if python else "member_expression"
        ):
            continue
        name = callee.child_by_field_name("attribute" if python else "property")
        if name is None:
            continue
        method = content[name.start_byte : name.end_byte].decode("utf-8", "replace")
        role = roles.get(method)
        if role is None:
            continue
        found = next(
            (
                c
                for c in map(
                    lambda s: _client(language, s), _at(indexed.symbols, file, name)
                )
                if c is not None and c[1] == method
            ),
            None,
        )
        if found is None and callbacks:
            receiver = callee.child_by_field_name("object")
            function = _enclosing_function(node)
            if (
                receiver is not None
                and receiver.type == "identifier"
                and function is not None
                and (
                    function.id,
                    content[receiver.start_byte : receiver.end_byte].decode(),
                )
                in callbacks
            ):
                found = ("paho-mqtt", method)
        if found is None:
            continue
        client = found[0]
        arguments = node.child_by_field_name("arguments")
        topic = None
        for argument in arguments.named_children if arguments is not None else ():
            if argument.type == "keyword_argument":
                key = argument.child_by_field_name("name")
                if content[key.start_byte : key.end_byte] in (b"topic", b"sub"):
                    topic = argument.child_by_field_name("value")
                    break
            elif argument.type != "comment" and topic is None:
                topic = argument
                break
        if topic is None:
            continue
        for item in _topics(topic, role):
            if role == "consume":

                def compute(f, n=item):
                    text = f.evaluate(n)
                    return text if PLACEHOLDER in text else filter_of(text)

            else:

                def compute(f, n=item):
                    return f.evaluate(n)

            sites.add_folded(node, role, BROKER, compute, client, folder)
    return sites.endpoints, sites.unread
