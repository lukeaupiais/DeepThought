"""Job queues and events of JavaScript and TypeScript read through
scip-typescript: pg-boss, graphile-worker, Agenda and Inngest.

A job is put on a queue by its name and run by the worker registered for
that name, often in another service. Each library's documented API names
the job in a fixed argument, so a call is a site when scip-typescript (run
with the project's dependencies installed) resolves the called method or
function to the library's own declaration, whatever the receiver is called
and however it reached the call (an instance another module exports, an
injected parameter, a task's ``helpers``):

- pg-boss: ``PgBoss#send``/``sendAfter``/``sendThrottled``/``sendDebounced``
  and ``schedule`` publish to the queue of their first argument, as does
  ``insert(name, jobs)`` (pg-boss 10 and later) or, given only the jobs, the
  ``name`` of each; ``work`` and ``fetch`` consume it.
- graphile-worker: ``addJob`` (of the worker utilities and of a task's
  helpers) publishes the task of its first argument and ``quickAddJob`` the
  task of its second; each key of the ``taskList`` object a runner is given
  (written there, or the object a ``const`` in scope is initialised with) is
  a task it consumes. Tasks loaded from a ``taskDirectory``, spread in from
  another object, or added through SQL are not read.
- Agenda (``agenda`` and its published forks ``@hokify/agenda`` and
  ``@whisthub/agenda``, which keep its API): ``define`` consumes the job of its first argument; ``now`` and
  ``create`` publish the job of their first argument, ``every`` and
  ``schedule`` the job (or each job of an array) of their second.
- Inngest (broker ``inngest``, the destination is the event name): a
  function made with the client's ``createFunction(options, trigger,
  handler)`` consumes the ``event`` of each trigger (one object, an array,
  or the options' ``triggers``; cron triggers name none), and each
  ``waitForEvent(id, {event})`` of the step tools its handler is given;
  the client's ``send(payload)`` and the handler's ``sendEvent(id,
  payload)`` publish each payload's ``name``.

- Socket.IO (broker ``socket.io``, the destination is the event name): a
  server's or a client's ``emit``, ``emitWithAck`` and ``serverSideEmit``
  (``socket.io``'s ``Socket``, ``Namespace``, ``Server``,
  ``BroadcastOperator``, ``RemoteSocket``; ``socket.io-client``'s ``Socket``)
  publish the event of their first argument, and ``on``/``once`` (the
  server's ``StrictEventEmitter``, the client's
  ``@socket.io/component-emitter``) consume it, so a browser's ``emit``
  meets the server's listener and the other way round. Socket.IO's own
  events (``connect``, ``connection``, ``disconnect``, ``connect_error``,
  ``disconnecting``, and the client manager's ``open``, ``close``,
  ``error``, ``ping``, ``packet`` and ``reconnect*``) are the library's,
  not a message, and are not read. Namespaces are not told apart.

The broker is the library (``pg-boss``, ``graphile-worker``, ``agenda``):
each stores its jobs its own way, so they never share a queue. The name is
folded with the values of imported constants the TypeScript compiler gives;
a name not fixed that way is unread (``destination_not_literal``).
"""

import re

from deepthought.analysis.tools.tree_sitter.syntax import adjacent_decorators
from ..values.folding import PLACEHOLDER, Folder, alternatives, alternatives_fold
from ..values.script_constants import fold_through_calls
from .python_jobs import _at, _text, _walk

# A queue library's method or function as scip-typescript names it:
# "scip-typescript npm pg-boss 10.1.5 `types.d.ts`/PgBoss#send()." and
# "scip-typescript npm graphile-worker 0.16.6 dist/`workerUtils.d.ts`/quickAddJob().".
# Group 1 is the package, 2 the declaring type (None for a function), 3 the
# member.
_SYMBOL = re.compile(
    r"^scip-typescript npm (pg-boss|graphile-worker|agenda|@hokify/agenda|"
    r"@whisthub/agenda|eventemitter2|@nestjs/event-emitter|socket\.io|"
    r"socket\.io-client|@socket\.io/component-emitter) \S+ "
    r"\S*?(?:(\w+)#)?(\w+)(?:\(\))?\.$"
)
# Any symbol a queue library's package declares; group 1 is the package.
_PACKAGE = re.compile(
    r"^scip-typescript npm (pg-boss|graphile-worker|agenda|@hokify/agenda|"
    r"@whisthub/agenda|eventemitter2|@nestjs/event-emitter|socket\.io|"
    r"socket\.io-client|@socket\.io/component-emitter) "
)
# The packages above, as their names appear in a script that uses them.
PACKAGES = frozenset(
    name.encode()
    for name in (
        "pg-boss",
        "graphile-worker",
        "agenda",
        "eventemitter2",
        "@nestjs/event-emitter",
        "socket.io",
        "@socket.io/component-emitter",
    )
)
_BROKERS = {
    "pg-boss": "pg-boss",
    "graphile-worker": "graphile-worker",
    "agenda": "agenda",
    "@hokify/agenda": "agenda",
    "@whisthub/agenda": "agenda",
    "eventemitter2": "eventemitter2",
    "@nestjs/event-emitter": "eventemitter2",
    "socket.io": "socket.io",
    "socket.io-client": "socket.io",
    "@socket.io/component-emitter": "socket.io",
}
# Socket.IO's own events: a connection's lifecycle, not messages.
_SOCKET_IO_RESERVED = frozenset(
    {
        "connect",
        "connection",
        "connect_error",
        "disconnect",
        "disconnecting",
        "newListener",
        "removeListener",
        "new_namespace",
        "open",
        "close",
        "error",
        "ping",
        "packet",
        "reconnect",
        "reconnect_attempt",
        "reconnect_error",
        "reconnect_failed",
    }
)
# (broker, member) -> (role, position of the job's name).
_CALLS = {
    ("pg-boss", "send"): ("publish", 0),
    ("pg-boss", "sendAfter"): ("publish", 0),
    ("pg-boss", "sendThrottled"): ("publish", 0),
    ("pg-boss", "sendDebounced"): ("publish", 0),
    ("pg-boss", "schedule"): ("publish", 0),
    ("pg-boss", "insert"): ("publish", 0),
    ("pg-boss", "work"): ("consume", 0),
    ("pg-boss", "fetch"): ("consume", 0),
    ("graphile-worker", "addJob"): ("publish", 0),
    ("graphile-worker", "quickAddJob"): ("publish", 1),
    ("agenda", "define"): ("consume", 0),
    ("agenda", "now"): ("publish", 0),
    ("agenda", "create"): ("publish", 0),
    ("agenda", "every"): ("publish", 1),
    ("agenda", "schedule"): ("publish", 1),
    ("eventemitter2", "emit"): ("publish", 0),
    ("eventemitter2", "emitAsync"): ("publish", 0),
    ("eventemitter2", "on"): ("consume", 0),
    ("eventemitter2", "once"): ("consume", 0),
    ("eventemitter2", "many"): ("consume", 0),
    ("eventemitter2", "addListener"): ("consume", 0),
    ("eventemitter2", "prependListener"): ("consume", 0),
    ("eventemitter2", "prependOnceListener"): ("consume", 0),
    ("eventemitter2", "prependMany"): ("consume", 0),
    ("socket.io", "emit"): ("publish", 0),
    ("socket.io", "emitWithAck"): ("publish", 0),
    ("socket.io", "serverSideEmit"): ("publish", 0),
    ("socket.io", "on"): ("consume", 0),
    ("socket.io", "once"): ("consume", 0),
    # @nestjs/event-emitter's method decorator: the method listens.
    ("eventemitter2", "OnEvent"): ("consume", 0),
}
# Inngest's client method a call resolves to (group 1), and the step tools a
# function's handler is given, as scip-typescript names them.
_INNGEST = re.compile(
    r"^scip-typescript npm inngest \S+ \S*/Inngest#(createFunction|send)(?:\(\))?\.$"
)
_INNGEST_STEP = re.compile(r"^scip-typescript npm inngest \S+ \S*:step\.$")
# Object properties whose value names jobs: (broker, type, property) -> role.
# pg-boss's JobInsert#name is one job's name; graphile-worker's
# RunnerOptions#taskList holds the tasks as its keys.
_PROPERTIES = {
    ("pg-boss", "JobInsert", "name"): "publish",
    ("graphile-worker", "RunnerOptions", "taskList"): "consume",
}
# The receiver types each broker's calls must be declared on: a member of
# another type of the package (an option's field) is not a call of the API.
_TYPES = {
    "pg-boss": frozenset({"PgBoss"}),
    "graphile-worker": frozenset({None, "Helpers", "WorkerUtils", "Runner"}),
    "agenda": frozenset({"Agenda"}),
    "eventemitter2": frozenset({"EventEmitter2", None}),
    "socket.io": frozenset(
        {
            "StrictEventEmitter",
            "Socket",
            "Namespace",
            "Server",
            "BroadcastOperator",
            "RemoteSocket",
            "Emitter",
        }
    ),
}


def _library(file, node, indexed):
    """(broker, declaring type, member) of the queue library declaration
    scip-typescript resolves ``node`` to, else None."""
    for symbol in _at(indexed.symbols, file, node):
        match = _SYMBOL.match(symbol)
        if match:
            return _BROKERS[match.group(1)], match.group(2), match.group(3)
    return None


def _broker(file, node, indexed):
    """The broker of the library package a symbol the index gives ``node``
    is declared in, else None."""
    for symbol in _at(indexed.symbols, file, node):
        match = _PACKAGE.match(symbol)
        if match:
            return _BROKERS[match.group(1)]
    return None


def _held(file, receiver, member, content, indexed, origins):
    """(broker, None, member) for a call of a broker's API member on a
    receiver the index leaves untyped (a parameter of untyped JavaScript,
    an object a getter returns) that holds only objects of that broker's
    library, followed to where they were made or handed over
    (``ValueOrigins.libraries``); else None."""
    name = _text(member, content)
    if not any(m == name for _, m in _CALLS):
        return None
    brokers = origins.libraries(file, receiver, lambda f, n: _broker(f, n, indexed))
    if len(brokers) != 1:
        return None
    broker = next(iter(brokers))
    return (broker, None, name) if (broker, name) in _CALLS else None


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    if arguments is None:
        return []
    return [c for c in arguments.named_children if c.type != "comment"]


def endpoints(
    file,
    tree,
    content,
    indexed,
    repository_id,
    definitions,
    language,
    externals,
    calls_of=None,
    origins=None,
):
    """(MessageEndpoints, MessageUnreads) of one JavaScript or TypeScript
    file's pg-boss, graphile-worker and Agenda sites. ``origins`` (a
    ``ValueOrigins`` over every script) gives a receiver the index leaves
    untyped the library whose object it holds (``_held``)."""
    from ..brokers.messaging import MessageUnread, _Sites

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder(language, tree.root_node, content, externals)

    def add(node, role, broker, value, declaration_id=None):
        if broker == "eventemitter2" and value is not None and value.type == "array":
            # EventEmitter2 reads an array as one namespaced event; its
            # delimiter is the emitter's option.
            value = None
        names = (
            [v for v in value.named_children if v.type != "comment"]
            if value is not None and value.type == "array"
            else [value]
        )
        for item in names:
            # A name a parameter gives (a helper wrapping the library's call)
            # takes each value the helper's callers pass (``calls_of``).
            if item is None:
                found = [(None, ())]
            else:
                # A name that may be one of several values (a conditional's
                # branches) is a site for each.
                with alternatives_fold():
                    found = fold_through_calls(
                        folder, lambda f, i=item: f.evaluate(i), calls_of, _unknown
                    )
            for value, calls in found:
                for name in alternatives(value):
                    add_one(node, role, broker, name, calls, declaration_id)

    def add_one(node, role, broker, name, calls, declaration_id):
        if not isinstance(name, str) or not name or PLACEHOLDER in name:
            sites.unread.append(
                MessageUnread(
                    file, node.start_point[0] + 1, role, "destination_not_literal"
                )
            )
            return
        if broker == "socket.io" and name in _SOCKET_IO_RESERVED:
            return
        if broker == "eventemitter2" and "*" in name:
            # A wildcard listener matches events by pattern.
            sites.unread.append(
                MessageUnread(file, node.start_point[0] + 1, role, "topic_pattern")
            )
            return
        sites.add(
            node,
            role,
            broker,
            name,
            broker,
            declaration_id=declaration_id,
            argument_from=calls,
        )

    for node in _walk(tree.root_node):
        if node.type in ("string", "template_string"):
            _sql_jobs(file, node, content, folder, sites, MessageUnread)
            continue
        if node.type == "call_expression":
            _inngest(file, node, content, indexed, add)
            function = node.child_by_field_name("function")
            if function is not None and function.type == "await_expression":
                # tree-sitter reads ``await a.b<T>(x)`` as a call of the
                # awaited ``a.b``.
                function = next(iter(function.named_children), None)
            receiver = None
            if function is not None and function.type == "member_expression":
                receiver = function.child_by_field_name("object")
                function = function.child_by_field_name("property")
            if function is None or function.type not in (
                "identifier",
                "property_identifier",
            ):
                continue
            found = _library(file, function, indexed)
            if found is None and receiver is not None and origins is not None:
                found = _held(file, receiver, function, content, indexed, origins)
            elif found is not None and found[1] not in _TYPES[found[0]]:
                continue
            if found is None:
                continue
            broker, _, member = found
            entry = _CALLS.get((broker, member))
            if entry is None:
                continue
            role, position = entry
            arguments = _arguments(node)
            if (broker, member) == ("pg-boss", "insert"):
                # insert(name, jobs) names the queue (pg-boss 10 and later);
                # insert(jobs) names each job's, read at its name property.
                if not arguments or arguments[0].type == "array":
                    continue
                role, position = "publish", 0
            if (
                broker == "pg-boss"
                and member in ("send", "fetch", "work")
                and (arguments and arguments[0].type == "object")
            ):
                # send({ name, data }) and the like: the request's name.
                arguments = [_pair(arguments[0], "name", content)] + arguments[1:]
            declaration_id = None
            if member == "OnEvent" and node.parent is not None:
                if node.parent.type != "decorator":
                    continue
                method = adjacent_decorators(node.parent, forward=True)[1]
                if method is None or method.type != "method_definition":
                    continue
                declaration_id = sites.declaration(method)
            add(
                node,
                role,
                broker,
                arguments[position] if len(arguments) > position else None,
                declaration_id,
            )
        elif node.type in ("pair", "shorthand_property_identifier"):
            key = node.child_by_field_name("key") if node.type == "pair" else node
            if key is None:
                continue
            found = _library(file, key, indexed)
            if found is None:
                continue
            role = _PROPERTIES.get(found)
            if role is None:
                continue
            broker = found[0]
            value = node.child_by_field_name("value") if node.type == "pair" else node
            if found[2] == "taskList":
                if value is not None and value.type in (
                    "identifier",
                    "shorthand_property_identifier",
                ):
                    value = _declared_object(tree.root_node, value, content)
                if value is None or value.type != "object":
                    sites.unread.append(
                        MessageUnread(
                            file,
                            node.start_point[0] + 1,
                            role,
                            "destination_not_literal",
                        )
                    )
                    continue
                for task in value.named_children:
                    if task.type in ("spread_element", "comment"):
                        # Tasks another object holds are not read.
                        continue
                    task_key = (
                        task.child_by_field_name("key")
                        if task.type in ("pair", "method_definition")
                        else task
                        if task.type == "shorthand_property_identifier"
                        else None
                    )
                    if task_key is None:
                        continue
                    name = _text(task_key, content).strip("'\"`")
                    if task_key.type == "computed_property_name":
                        inner = task_key.named_children
                        name = folder.evaluate(inner[0]) if inner else None
                    if isinstance(name, str) and name and PLACEHOLDER not in name:
                        sites.add(task, role, broker, name, broker)
                    else:
                        sites.unread.append(
                            MessageUnread(
                                file,
                                task.start_point[0] + 1,
                                role,
                                "destination_not_literal",
                            )
                        )
            else:
                add(node, role, broker, value)
    return sites.endpoints, sites.unread


def _unknown(value):
    return not isinstance(value, str) or PLACEHOLDER in value


def _pair(record, key, content):
    """The value of ``key`` in an object literal, else None."""
    for item in record.named_children:
        if (
            item.type == "pair"
            and _text(item.child_by_field_name("key"), content).strip("'\"") == key
        ):
            return item.child_by_field_name("value")
        if item.type == "shorthand_property_identifier" and _text(item, content) == key:
            return item
    return None


def _declared_object(root, name, content):
    """The object literal a ``const``/``let`` of ``name``'s text is
    initialised with, declared before ``name`` in a scope enclosing it (the
    nearest such declaration), else None."""
    written = _text(name, content)
    best = None
    for node in _walk(root):
        if node.type != "variable_declarator" or node.start_byte > name.start_byte:
            continue
        target = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if target is None or value is None or _text(target, content) != written:
            continue
        scope = node.parent
        while scope is not None and scope.type not in (
            "statement_block",
            "program",
        ):
            scope = scope.parent
        if scope is None or not (scope.start_byte <= name.start_byte < scope.end_byte):
            continue
        if best is None or node.start_byte > best.start_byte:
            best = node
    if best is None:
        return None
    value = best.child_by_field_name("value")
    while value is not None and value.type in (
        "as_expression",
        "satisfies_expression",
        "parenthesized_expression",
    ):
        value = next(iter(value.named_children), None)
    return value


def _inngest(file, call, content, indexed, add):
    """Inngest event sites of one call resolved to its client: a function
    created with ``createFunction(options, trigger, handler)`` consumes each
    trigger's ``event`` (one trigger object or an array of them, or the
    options' ``triggers``) and each ``step.waitForEvent(id, {event})`` of its
    handler; ``send(payload)`` (one payload or an array) and the handler's
    ``step.sendEvent(id, payload)`` publish each payload's ``name``."""
    function = call.child_by_field_name("function")
    if function is None or function.type != "member_expression":
        return
    method = function.child_by_field_name("property")
    if method is None:
        return
    called = [
        m.group(1)
        for s in _at(indexed.symbols, file, method)
        if (m := _INNGEST.match(s))
    ]
    if not called:
        return
    arguments = _arguments(call)
    if called[0] == "send":
        _named_records(call, arguments[:1], "name", "publish", content, add)
        return
    options = arguments[0] if arguments else None
    triggers = arguments[1:2] if len(arguments) > 2 else []
    if options is not None and options.type == "object":
        triggers += [v for v in [_pair(options, "triggers", content)] if v is not None]
    _named_records(call, triggers, "event", "consume", content, add, optional=True)
    handler = arguments[-1] if len(arguments) > 1 else None
    if handler is None or handler.type not in ("arrow_function", "function_expression"):
        return
    steps = set()
    for node in _walk(handler.child_by_field_name("parameters") or handler):
        if node.type in (
            "shorthand_property_identifier_pattern",
            "pair_pattern",
        ):
            key = (
                node if node.type != "pair_pattern" else node.child_by_field_name("key")
            )
            local = (
                node
                if node.type != "pair_pattern"
                else node.child_by_field_name("value")
            )
            if (
                key is not None
                and local is not None
                and any(_INNGEST_STEP.match(s) for s in _at(indexed.symbols, file, key))
            ):
                steps.add(_text(local, content))
    if not steps:
        return
    body = handler.child_by_field_name("body")
    for node in _walk(body) if body is not None else ():
        if node.type != "call_expression":
            continue
        callee = node.child_by_field_name("function")
        if callee is not None and callee.type == "await_expression":
            callee = next(iter(callee.named_children), None)
        if callee is None or callee.type != "member_expression":
            continue
        owner = callee.child_by_field_name("object")
        tool = callee.child_by_field_name("property")
        if owner is None or tool is None or _text(owner, content) not in steps:
            continue
        given = _arguments(node)[1:2]
        if _text(tool, content) == "sendEvent":
            _named_records(node, given, "name", "publish", content, add)
        elif _text(tool, content) == "waitForEvent":
            _named_records(node, given, "event", "consume", content, add)


def _named_records(site, values, key, role, content, add, optional=False):
    """``add`` the ``key`` of each object literal ``values`` give, alone or
    in an array; a value that is no object literal is unread. With
    ``optional``, an object without ``key`` (an Inngest cron trigger) is
    skipped."""
    records = []
    for value in values:
        if value.type == "array":
            records += [v for v in value.named_children if v.type != "comment"]
        else:
            records.append(value)
    if not records:
        add(site, role, "inngest", None)
    for record in records:
        if record.type != "object":
            add(site, role, "inngest", None)
            continue
        name = _pair(record, key, content)
        if name is None and optional:
            continue
        add(site, role, "inngest", name)


# graphile-worker's SQL API: graphile_worker.add_job(identifier, ...) (and
# add_jobs' spec rows are not read). The identifier is a quoted literal or
# a bound parameter: $N (PostgreSQL) or ? (a driver's placeholder).
_ADD_JOB = re.compile(r"graphile_worker\.add_job\(\s*(?:'((?:[^']|'')*)'|\$(\d+)|(\?))")


def _sql_jobs(file, node, content, folder, sites, unread):
    """Jobs a SQL string adds through ``graphile_worker.add_job``: the
    identifier written there, or the value the enclosing call binds to its
    parameter (``query(sql, [name])``); any other is unread."""
    written = _text(node, content)
    for match in _ADD_JOB.finditer(written):
        name = None
        if match.group(1) is not None:
            name = match.group(1).replace("''", "'")
        else:
            index = (
                int(match.group(2)) - 1
                if match.group(2)
                else written[: match.start(3)].count("?")
            )
            bound = _bound(node, index)
            if bound is not None:
                value = folder.evaluate(bound)
                if isinstance(value, str) and value and PLACEHOLDER not in value:
                    name = value
        if name is None:
            sites.unread.append(
                unread(
                    file, node.start_point[0] + 1, "publish", "destination_not_literal"
                )
            )
            continue
        sites.add(node, "publish", "graphile-worker", name, "graphile-worker")


def _bound(sql, index):
    """The ``index``-th element of the array the call passing ``sql`` gives
    as its next argument (``client.query(sql, [a, b])``), else None."""
    arguments = sql.parent
    if arguments is None or arguments.type != "arguments":
        return None
    given = [c for c in arguments.named_children if c.type != "comment"]
    at = next((i for i, c in enumerate(given) if c.id == sql.id), None)
    if at is None or at + 1 >= len(given) or given[at + 1].type != "array":
        return None
    values = [c for c in given[at + 1].named_children if c.type != "comment"]
    return values[index] if 0 <= index < len(values) else None
