"""Temporal task queues in Python: the workers polling a task queue, and the
code putting workflows and activities on it.

A Temporal worker polls one task queue and runs the workflows and activities
it registers; a client starting a workflow, a workflow starting a child or an
activity, or a schedule starting a workflow, names the task queue the work is
put on. The task queue is the destination (broker ``temporal``, the same as
in Go, so a Python starter and a Go worker of one queue link).

The Python SDK (``temporalio``) takes the queue as a ``task_queue`` keyword
on every one of those calls (``Worker(...)``, ``Client.start_workflow``,
``execute_workflow``, ``workflow.start_activity``/``execute_activity`` and
their ``_method``/``_class`` forms, ``start_child_workflow``,
``execute_child_workflow``, ``continue_as_new``, ``ScheduleActionStartWorkflow``
and the rest). scip-python names that keyword as the parameter of the
callable it resolves the call to, so the keyword's symbol says both that the
call is the SDK's and which callable it is: the ``Worker`` constructor's
consumes the queue, every other one publishes to it. A call that leaves the
keyword out keeps its parent's queue and adds nothing.
"""

import re

from deepthought.analysis.tools.service_contracts.values.folding import (
    PLACEHOLDER,
    Folder,
)
from deepthought.analysis.tools.service_contracts.jobs.python_jobs import (
    _at,
    _named,
    _text,
    _walk,
)

BROKER = "temporal"
# The task_queue parameter of a temporalio callable, as scip-python names it
# at a keyword argument: group 1 is the callable.
_PARAMETER = re.compile(r"^scip-python python temporalio \S+ (\S+)\(task_queue\)$")
# A temporalio class or callable a call resolves to.
_CALLABLE = re.compile(r"^scip-python python temporalio \S+ (\S+(?:#|\(\)\.))$")
_WORKER = re.compile(r"/Worker#(?:__init__\(\)\.)?$")
# The taskQueue property of an options type an @temporalio package declares,
# as scip-typescript names it at an object literal's property: group 1 is
# the package, its version and the type.
_SCRIPT_PROPERTY = re.compile(
    r"^scip-typescript npm (@temporalio/[\w-]+ \S+ \S*#)taskQueue\.$"
)
_SCRIPT_WORKER = re.compile(r"^@temporalio/worker .*/WorkerOptions#$")


def endpoints(
    file,
    tree,
    content,
    indexed,
    repository_id,
    definitions,
    language="python",
    externals=None,
):
    """(MessageEndpoints, MessageUnreads) of one Python, TypeScript or
    JavaScript file: a consume site at each Temporal worker it creates and a
    publish site at each call or options object putting work on a task
    queue."""
    from deepthought.analysis.tools.service_contracts.brokers.messaging import (
        MessageUnread,
        _Sites,
    )

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder(language, tree.root_node, content, externals)
    if language != "python":
        _script(file, tree, content, indexed, folder, sites, MessageUnread)
        return sites.endpoints, sites.unread
    for node in _walk(tree.root_node):
        if node.type != "keyword_argument":
            continue
        name = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if name is None or value is None or _text(name, content) != "task_queue":
            continue
        call = node.parent.parent if node.parent is not None else None
        if call is None or call.type != "call":
            continue
        callables = [
            m.group(1)
            for s in _at(indexed.symbols, file, name)
            if (m := _PARAMETER.match(s))
        ]
        if not callables:
            # scip-python leaves the keyword of some overloaded callables
            # unnamed; the callee it resolves the call to still names it.
            callee = _named(call.child_by_field_name("function"))
            callables = [
                m.group(1)
                for s in (() if callee is None else _at(indexed.symbols, file, callee))
                if (m := _CALLABLE.match(s))
            ]
        if not callables:
            continue
        role = "consume" if any(_WORKER.search(c) for c in callables) else "publish"
        queue = folder.evaluate(value)
        if not isinstance(queue, str) or not queue or PLACEHOLDER in queue:
            sites.unread.append(
                MessageUnread(
                    file, call.start_point[0] + 1, role, "destination_not_literal"
                )
            )
            continue
        sites.add(call, role, BROKER, queue, BROKER)
    return sites.endpoints, sites.unread


def _script(file, tree, content, indexed, folder, sites, unread):
    """The ``taskQueue`` properties of a TypeScript or JavaScript file that
    scip-typescript resolves to a property the Temporal SDK declares: the
    worker's options consume the queue, every other options type (a
    workflow's, a child workflow's, an activity's, a schedule action's)
    publishes to it."""
    for node in _walk(tree.root_node):
        if node.type == "pair":
            key = node.child_by_field_name("key")
            value = node.child_by_field_name("value")
        elif node.type == "shorthand_property_identifier":
            key = value = node
        else:
            continue
        if key is None or value is None or _text(key, content) != "taskQueue":
            continue
        declared = [
            m.group(1)
            for s in _at(indexed.symbols, file, key)
            if (m := _SCRIPT_PROPERTY.match(s))
        ]
        if not declared:
            continue
        role = (
            "consume" if any(_SCRIPT_WORKER.search(d) for d in declared) else "publish"
        )
        queue = folder.evaluate(value)
        if not isinstance(queue, str) or not queue or PLACEHOLDER in queue:
            sites.unread.append(
                unread(file, node.start_point[0] + 1, role, "destination_not_literal")
            )
            continue
        sites.add(node, role, BROKER, queue, BROKER)
