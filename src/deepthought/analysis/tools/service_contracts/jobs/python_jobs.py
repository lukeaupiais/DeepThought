"""Background jobs of Python task queues: the function a worker runs, and the
code that enqueues it.

A task queue runs a named function in a worker process. The name is the
destination: code anywhere enqueues the job (often in another service than
the worker), and the worker runs the function registered under that name.
One model covers every library; each library's documented API says which
decorator declares a job, which keyword names it, what its name is by
default, and which calls enqueue it:

- Celery: ``@app.task`` and ``@shared_task`` declare a task named by their
  ``name`` keyword, else ``<module>.<function>``. ``task.delay(...)``,
  ``task.apply_async(...)`` and the signatures ``task.s``, ``task.si``,
  ``task.signature`` enqueue it; ``app.send_task(name)`` enqueues by name.
- RQ: ``@job(queue)`` declares a job; ``f.delay(...)`` enqueues it.
  ``Queue.enqueue(f)``, ``enqueue_call(func=f)``, ``enqueue_in(when, f)`` and
  ``enqueue_at(when, f)`` enqueue any function (or a dotted name), which RQ
  names ``<module>.<function>``.
- Dramatiq: ``@actor`` declares an actor named by its ``actor_name`` keyword,
  else by the function's name; ``f.send(...)`` and ``f.send_with_options``
  enqueue it.
- taskiq: ``@broker.task`` declares a task named by its first argument or
  ``task_name`` keyword, else ``<module>:<function>``, and so does
  ``broker.register_task(f, task_name)``; ``task.kiq(...)``,
  ``task.kicker()`` and ``task.schedule_by_time``/``schedule_by_cron``
  enqueue it, and ``AsyncKicker(task_name, broker, labels)`` enqueues by
  name.
- Procrastinate: ``@app.task`` (and a blueprint's) declares a task named by
  its ``name`` keyword, else ``<module>.<function>``; ``f.defer(...)``,
  ``f.defer_async(...)`` and ``f.configure(...).defer(...)`` enqueue it, and
  ``app.configure_task(name)`` enqueues by name.
- saq: a worker runs the functions it is given, named by the function's
  name or by the name of a ``(name, function)`` pair: the ``functions``
  keyword of saq's ``Worker``, or the ``"functions"`` entry of a settings
  dictionary (saq's documented way to give the ``saq`` command its worker)
  in a file that references saq. ``Queue.enqueue(name)`` and
  ``Queue.apply(name)`` enqueue by name.
- arq: a worker runs the functions it is given: ``func(f, name=...)`` names
  one by its ``name`` keyword, else by the function's name, and so does a
  bare function in a worker's ``functions`` list (the ``functions`` keyword
  of arq's ``Worker``, or the ``functions`` attribute of a worker settings
  class, arq's documented way to give a worker its keywords: a class whose
  body references arq). ``ArqRedis.enqueue_job(name)`` enqueues by name.
- Huey: ``@huey.task``, ``@huey.periodic_task``, ``@huey.context_task`` and
  Django's ``huey.contrib.djhuey`` decorators declare a task named
  ``<module>.<name keyword, else the function's name>``; calling the task
  (``f(...)``) enqueues it, as do ``f.schedule(...)`` and the signature
  ``f.s(...)``.

Celery beat, the scheduler Celery ships, enqueues the tasks of its
schedule by name: each entry (``{"task": name, "schedule": ...}``) of the
``beat_schedule`` setting publishes the task its ``task`` names. Celery reads
the setting as ``beat_schedule``, by its old name ``CELERYBEAT_SCHEDULE``,
or, from an object given to ``config_from_object``/``config_from_envvar``
with a ``namespace``, as ``<NAMESPACE>_BEAT_SCHEDULE``; it is assigned to that
name (also as a class attribute or one entry at a time,
``SCHEDULE["key"] = {...}``), to the app's ``conf.beat_schedule``, or given
as ``conf.update(beat_schedule=...)``. A schedule built at run time is
unread.

- Django-Q: a cluster runs any function, named ``<module>.<function>``.
  ``async_task(func)``, ``schedule(func)``, ``async_iter(func, ...)``,
  ``AsyncTask(func)`` and a ``Schedule`` row created with ``func=...``
  (``Schedule(...)``, ``Schedule.objects.create``, ``get_or_create``,
  ``update_or_create`` and their ``defaults``) enqueue the function, or the
  dotted name, they are given; so does their ``hook``, which the cluster runs
  with the task's result.

A job named by a dotted name rather than a function reference (RQ's
``q.enqueue("pkg.tasks.archive")``, Django-Q's ``schedule("pkg.tasks.f")``)
is run by the module-level function of that module and name, wherever it is
defined (``dotted_jobs``).

An enqueue whose name is a parameter of the function around it (a helper
every caller passes the job's name to) takes the name each call passes, as
the scip-python index resolves the calls (``indexed_calls``).
Likewise a job method called on a parameter of the function around it (a
helper wrapping the enqueue, ``def delay(task, *args): return
task.delay(*args)``) enqueues each job the calls of the function pass for
that parameter, when the index resolves the argument to a job of a library
with that method.

Which call is a library's decorator or method, and which function a job
reference names, is the scip-python index's answer (the symbol at the
decorator, the method or the function reference), never the text. A
function's module is the one scip-python names it by (its path from the
import root). The broker is the library's name, so a Celery task and an RQ
job of the same name are different destinations.
"""

import functools
import re

from deepthought.analysis.engine.reuse.file_facts import nodes_of
from ..values.folding import PLACEHOLDER, Folder, python_parameters, text

# The decorators declaring a job: (library, symbol pattern, name keyword or
# None, whether the default name is the function's dotted path; "module"
# when the module prefixes the name keyword too; ":" when a colon joins the
# module and the function), and the position of a name given positionally
# (or None).
_DECORATORS = (
    (
        "celery",
        re.compile(
            r"scip-python python celery \S+ .*(?:Celery#task|shared_task)\(\)\.$"
        ),
        "name",
        True,
        None,
    ),
    (
        "rq",
        re.compile(r"scip-python python rq \S+ `rq\.decorators`/job#"),
        None,
        True,
        None,
    ),
    (
        "dramatiq",
        re.compile(r"scip-python python dramatiq \S+ .*/actor\(\)\.$"),
        "actor_name",
        False,
        None,
    ),
    (
        "huey",
        re.compile(
            r"scip-python python huey \S+ (?:.*Huey#(?:periodic_|context_)?task\(\)\."
            r"|`huey\.contrib\.djhuey`/(?:db_|on_commit_)?(?:periodic_)?task(?:\(\))?\.)$"
        ),
        "name",
        "module",
        None,
    ),
    (
        "procrastinate",
        re.compile(
            r"scip-python python \S+ \S+ `procrastinate\.[\w.]+`/(?:Blueprint|App)#task\(\)\.$"
        ),
        "name",
        True,
        None,
    ),
    (
        "taskiq",
        re.compile(r"scip-python python taskiq \S+ .*Broker#task\(\)\.$"),
        "task_name",
        ":",
        0,
    ),
)
# taskiq: broker.register_task(f, task_name) declares f a task; the
# AsyncKicker class enqueues the task its first argument names.
_TASKIQ_REGISTER = re.compile(
    r"^scip-python python taskiq \S+ .*Broker#register_task\(\)\.$"
)
_TASKIQ_TASK = re.compile(r"^scip-python python taskiq \S+ .*DecoratedTask#\w+\(\)\.$")
_TASKIQ_KICKER = re.compile(
    r"^scip-python python taskiq \S+ `taskiq\.kicker`/AsyncKicker#$"
)
# Methods of a declared job that enqueue it, by library.
JOB_METHODS = {
    "celery": frozenset({"delay", "apply_async", "s", "si", "signature"}),
    "rq": frozenset({"delay"}),
    "dramatiq": frozenset({"send", "send_with_options"}),
    "arq": frozenset(),
    "huey": frozenset({"schedule", "s"}),
    "taskiq": frozenset({"kiq", "kicker", "schedule_by_time", "schedule_by_cron"}),
    "procrastinate": frozenset({"defer", "defer_async", "configure"}),
    "saq": frozenset(),
    "django-q": frozenset(),
}
# Django-Q's functions enqueueing the function (or dotted name) they are
# given, its AsyncTask class, and its Schedule model (a row is a schedule).
_DJANGO_Q = re.compile(
    r"^scip-python python \S+ \S+ `django_q\.tasks`/"
    r"(?:(async_task|schedule|async_iter)\(\)\.|(AsyncTask)#)$"
)
_DJANGO_Q_SCHEDULE = re.compile(
    r"^scip-python python \S+ \S+ `django_q\.models`/Schedule#$"
)
_SCHEDULE_ROWS = frozenset({"create", "get_or_create", "update_or_create"})
# Libraries that name a job by its function's dotted path, so that a dotted
# name enqueued is that function.
DOTTED_LIBRARIES = frozenset({"rq", "django-q"})
# Libraries whose job, called, enqueues itself rather than running here.
_CALL_ENQUEUES = frozenset({"huey"})
# Library methods that enqueue the function (or dotted name) they are given:
# library -> {method: (positional index, keyword)}.
_ENQUEUE_METHODS = {
    "celery": (
        re.compile(r"scip-python python celery \S+ .*Celery#(\w+)\(\)\.$"),
        {"send_task": (0, "name")},
    ),
    "rq": (
        re.compile(r"scip-python python rq \S+ .*Queue#(\w+)\(\)\.$"),
        {
            "enqueue": (0, "f"),
            "enqueue_call": (0, "func"),
            "enqueue_in": (1, "func"),
            "enqueue_at": (1, "func"),
        },
    ),
    "arq": (
        re.compile(r"scip-python python arq \S+ .*ArqRedis#(\w+)\(\)\.$"),
        {"enqueue_job": (0, "function")},
    ),
    "procrastinate": (
        re.compile(
            # scip-python sometimes names procrastinate's package after the
            # workspace; its module path still says procrastinate.
            r"scip-python python \S+ \S+ `procrastinate\.[\w.]+`/App#(\w+)\(\)\.$"
        ),
        {"configure_task": (0, "name")},
    ),
    "saq": (
        re.compile(r"scip-python python saq \S+ .*Queue#(\w+)\(\)\.$"),
        {"enqueue": (0, "job_or_func"), "apply": (0, "job_or_func")},
    ),
}
# saq: its Worker class, and any reference into the saq package.
_SAQ_WORKER = re.compile(r"^scip-python python saq \S+ `saq\.worker`/Worker#$")
_SAQ = re.compile(r"^scip-python python saq ")
# arq's func(coroutine, name=...), and any arq parameter named ``functions``
# (Worker's keyword): the functions a worker runs.
_ARQ_FUNC = re.compile(r"^scip-python python arq \S+ `arq\.worker`/func\(\)\.$")
_ARQ_FUNCTIONS = re.compile(r"^scip-python python arq \S+ .*\(functions\)$")
_ARQ = re.compile(r"^scip-python python arq ")
# Celery's configuration calls, whose namespace prefixes setting names, and
# the app's conf.
_CELERY_CONFIG = re.compile(
    r"^scip-python python celery \S+ .*Celery#config_from_(?:object|envvar)\(\)\.$"
)
_CELERY_CONF = re.compile(r"^scip-python python celery \S+ .*Celery#conf(?:\(\))?\.$")
# The beat schedule setting's names without a namespace (new and old).
BEAT_SETTINGS = frozenset({"beat_schedule", "CELERYBEAT_SCHEDULE"})
# The module of a workspace symbol.
_MODULE = re.compile(r"^scip-python python \S+ \S+ (`[^`]+`|[^/` ]+)/")
# A module-level function's symbol: "scip-python python <package> <version>
# `pkg.module`/name()." (the module unquoted when it has no dot).
_FUNCTION = re.compile(r"^scip-python python \S+ \S+ (`[^`]+`|[^/` ]+)/(\w+)\(\)\.$")


def function_name(symbol):
    """(module, function) of a module-level function's symbol, else None."""
    found = _FUNCTION.match(symbol)
    if found is None:
        return None
    return found.group(1).strip("`"), found.group(2)


def file_module(file, roots):
    """The dotted module a workspace-relative Python ``file`` is imported as,
    from the deepest of the import ``roots`` holding it; None when none
    does."""
    path = file.removesuffix(".py").split("/")
    best = None
    for root in roots:
        parts = [] if root in (".", "") else root.split("/")
        if path[: len(parts)] == parts and (best is None or len(parts) > len(best)):
            best = parts
    if best is None:
        return None
    rest = path[len(best) :]
    if rest and rest[-1] == "__init__":
        rest = rest[:-1]
    return ".".join(rest) or None


def _walk(node):
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    if arguments is None or arguments.type != "argument_list":
        return [], {}
    positional, keywords = [], {}
    for item in arguments.named_children:
        if item.type == "keyword_argument":
            name = item.child_by_field_name("name")
            value = item.child_by_field_name("value")
            if name is not None and value is not None:
                keywords[name.text.decode()] = value
        elif item.type not in ("comment", "list_splat", "dictionary_splat"):
            positional.append(item)
    return positional, keywords


def _at(symbols, file, node):
    line, column = node.start_point[0] + 1, node.start_point[1]
    return symbols(file, line, column) or ()


def _named(node):
    """The identifier naming what ``node`` refers to: itself, or the
    attribute of a dotted reference."""
    if node.type == "attribute":
        return node.child_by_field_name("attribute")
    return node if node.type == "identifier" else None


def declared_jobs(file, tree, content, indexed, roots=(".",)):
    """{function symbol: (library, job name or None)} of the functions one
    Python file declares as jobs, or gives RQ to enqueue (any function is an
    RQ job); the name is None when it is not a constant. ``roots`` are the
    workspace's Python import roots (``indexers.python_source_roots``)."""
    folder = Folder("python", tree.root_node, content)
    found = {}
    for node in nodes_of(tree.root_node, content, ("decorated_definition",)):
        if node.type != "decorated_definition":
            continue
        definition = node.child_by_field_name("definition")
        if definition is None or definition.type != "function_definition":
            continue
        name = definition.child_by_field_name("name")
        defined = _at(indexed.defined, file, name)
        own = [s for s in defined if function_name(s)]
        if not own and defined:
            # scip-python names some decorated functions after the type the
            # decorator returns (`celery.app.task`/f#): the symbol still
            # keys the job, and the module is the file's own, from the
            # deepest import root holding it.
            module = file_module(file, roots)
            if module is None:
                continue
            own = [defined[0]]
        if not own:
            continue
        for decorator in node.children:
            if decorator.type != "decorator" or not decorator.named_children:
                continue
            expression = decorator.named_children[0]
            call = expression if expression.type == "call" else None
            callee = call.child_by_field_name("function") if call else expression
            named = _named(callee)
            if named is None:
                continue
            at = _at(indexed.symbols, file, named)
            for library, pattern, keyword, dotted, position in _DECORATORS:
                if not any(pattern.match(s) for s in at):
                    continue
                job = None
                written = None
                if call is not None and keyword is not None:
                    positional, keywords = _arguments(call)
                    written = keywords.get(keyword)
                    if written is None and position is not None:
                        if position < len(positional):
                            written = positional[position]
                module, function = function_name(own[0]) or (
                    file_module(file, roots),
                    _text(name, content),
                )
                if written is not None:
                    value = folder.evaluate(written)
                    if isinstance(value, str) and value and PLACEHOLDER not in value:
                        job = f"{module}.{value}" if dotted == "module" else value
                else:
                    separator = ":" if dotted == ":" else "."
                    job = f"{module}{separator}{function}" if dotted else function
                found[own[0]] = (library, job)
                break
    _arq_jobs(file, tree, content, indexed, folder, found)
    _saq_jobs(file, tree, content, indexed, folder, found)
    _taskiq_registered(file, tree, content, indexed, folder, found)
    _django_q_jobs(file, tree, content, indexed, found)
    # A function RQ is given to enqueue is a job, whatever declares it.
    for node in nodes_of(tree.root_node, content, ("call",)):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        method_node = callee.child_by_field_name("attribute")
        method = _text(method_node, content)
        pattern, methods = _ENQUEUE_METHODS["rq"]
        if method not in methods or not any(
            (m := pattern.match(s)) and m.group(1) == method
            for s in _at(indexed.symbols, file, method_node)
        ):
            continue
        index, keyword = methods[method]
        positional, keywords = _arguments(node)
        given = keywords.get(keyword)
        if given is None and index < len(positional):
            given = positional[index]
        named = None if given is None else _named(given)
        for symbol in () if named is None else _at(indexed.symbols, file, named):
            parts = function_name(symbol)
            if parts is not None and symbol not in found:
                found[symbol] = ("rq", ".".join(parts))
    return found


def _arq_jobs(file, tree, content, indexed, folder, found):
    """Add to ``found`` the functions one file gives an arq worker to run:
    each ``func(f, name=...)``, and each function in a worker's
    ``functions`` list."""

    def resolves(node, pattern):
        return any(pattern.match(s) for s in _at(indexed.symbols, file, node))

    def job(reference, name=None):
        named = _named(reference)
        if named is None:
            return
        for symbol in _at(indexed.symbols, file, named):
            parts = function_name(symbol)
            if parts is not None and symbol not in found:
                found[symbol] = ("arq", name if name is not None else parts[1])

    def listed(value):
        if value is not None and value.type == "identifier":
            value = _module_value(tree, content, _text(value, content))
        if value is None or value.type not in ("list", "tuple"):
            return
        for item in value.named_children:
            if item.type in ("identifier", "attribute"):
                job(item)

    for node in nodes_of(
        tree.root_node, content, ("call", "keyword_argument", "class_definition")
    ):
        if node.type == "call":
            callee = node.child_by_field_name("function")
            named = None if callee is None else _named(callee)
            if named is not None and resolves(named, _ARQ_FUNC):
                positional, keywords = _arguments(node)
                given = keywords.get("coroutine") or (
                    positional[0] if positional else None
                )
                written = keywords.get("name")
                name = None
                if written is not None:
                    value = folder.evaluate(written)
                    if not isinstance(value, str) or not value or PLACEHOLDER in value:
                        continue
                    name = value
                if given is not None:
                    job(given, name)
        elif node.type == "keyword_argument":
            key = node.child_by_field_name("name")
            if key is not None and _text(key, content) == "functions":
                if resolves(key, _ARQ_FUNCTIONS):
                    listed(node.child_by_field_name("value"))
        elif node.type == "class_definition":
            body = node.child_by_field_name("body")
            if body is None:
                continue
            assigned = None
            for statement in body.named_children:
                if statement.type != "expression_statement":
                    continue
                inner = (
                    statement.named_children[0] if statement.named_children else None
                )
                if inner is None or inner.type != "assignment":
                    continue
                left = inner.child_by_field_name("left")
                if left is not None and _text(left, content) == "functions":
                    assigned = inner.child_by_field_name("right")
            if assigned is None:
                continue
            # A worker settings class: its body references arq.
            if any(
                n.type == "identifier" and resolves(n, _ARQ)
                for n in nodes_of(body, content, ("identifier",))
            ):
                listed(assigned)


def _saq_jobs(file, tree, content, indexed, folder, found):
    """Add to ``found`` the functions one file gives a saq worker to run:
    the ``functions`` keyword of saq's ``Worker``, and the ``"functions"``
    entry of a settings dictionary in a file that references saq. An item
    is a function (named by its name) or a ``(name, function)`` pair."""
    symbols = functools.partial(_at, indexed.symbols, file)

    def listed(value):
        if value is not None and value.type == "identifier":
            value = _module_value(tree, content, _text(value, content))
        if value is None or value.type not in ("list", "tuple", "set"):
            return
        for item in value.named_children:
            name = None
            if item.type == "tuple" and len(item.named_children) == 2:
                written, item = item.named_children
                name = folder.evaluate(written)
                if not isinstance(name, str) or not name or PLACEHOLDER in name:
                    name = None
            named = _named(item)
            for symbol in () if named is None else symbols(named):
                parts = function_name(symbol)
                if parts is not None and symbol not in found:
                    found[symbol] = ("saq", name if name is not None else parts[1])

    references_saq = None
    for node in nodes_of(tree.root_node, content, ("call", "pair")):
        if node.type == "call":
            callee = node.child_by_field_name("function")
            named = None if callee is None else _named(callee)
            if named is not None and any(_SAQ_WORKER.match(s) for s in symbols(named)):
                listed(_arguments(node)[1].get("functions"))
        elif node.type == "pair":
            key = node.child_by_field_name("key")
            if key is None or key.type != "string":
                continue
            if folder.evaluate(key) != "functions":
                continue
            if references_saq is None:
                references_saq = any(
                    n.type == "identifier" and any(_SAQ.match(s) for s in symbols(n))
                    for n in nodes_of(tree.root_node, content, ("identifier",))
                )
            if references_saq:
                listed(node.child_by_field_name("value"))


def _taskiq_registered(file, tree, content, indexed, folder, found):
    """Add to ``found`` each function ``broker.register_task(f, task_name)``
    registers: named by ``task_name``, else ``<module>:<function>``."""
    for node in nodes_of(tree.root_node, content, ("call",)):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        named = None if callee is None else _named(callee)
        if named is None or not any(
            _TASKIQ_REGISTER.match(s) for s in _at(indexed.symbols, file, named)
        ):
            continue
        positional, keywords = _arguments(node)
        given = keywords.get("func") or (positional[0] if positional else None)
        written = keywords.get("task_name") or (
            positional[1] if len(positional) > 1 else None
        )
        reference = None if given is None else _named(given)
        if reference is None:
            continue
        for symbol in _at(indexed.symbols, file, reference):
            parts = function_name(symbol)
            if parts is None or symbol in found:
                continue
            name = f"{parts[0]}:{parts[1]}"
            if written is not None:
                value = folder.evaluate(written)
                name = (
                    value
                    if isinstance(value, str) and value and PLACEHOLDER not in value
                    else None
                )
            found[symbol] = ("taskiq", name)


def _module_value(tree, content, name):
    """The value a module-level ``name = value`` binds, when the file binds
    ``name`` at module level exactly once."""
    values = []
    for statement in tree.root_node.named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        inner = statement.named_children[0]
        if inner.type != "assignment":
            continue
        left = inner.child_by_field_name("left")
        if left is not None and left.type == "identifier":
            if _text(left, content) == name:
                values.append(inner.child_by_field_name("right"))
    return values[0] if len(values) == 1 else None


def endpoints(
    file,
    tree,
    content,
    indexed,
    jobs,
    repository_id,
    definitions,
    calls_of=None,
    beat=BEAT_SETTINGS,
    arguments_of=None,
):
    """(MessageEndpoints, MessageUnreads) of one Python file: a consume site
    at each job it declares, and a publish site at each call enqueueing a job
    of ``jobs`` (``declared_jobs`` of every file) or naming one. A name built
    from parameters of the function around the call takes what each call of
    the function passes (``calls_of(function node)``); a job method called
    on a parameter takes the jobs the calls pass for it (``arguments_of
    (function node, parameter index)``)."""
    from ..brokers.messaging import MessageUnread, _Sites

    sites = _Sites(tree, content, repository_id, file, definitions)
    sites.calls_of = calls_of
    folder = Folder("python", tree.root_node, content)
    beat_endpoints(file, tree, content, indexed, beat, sites, folder)
    for node in nodes_of(tree.root_node, content, ("function_definition", "call")):
        if node.type == "function_definition":
            name = node.child_by_field_name("name")
            for symbol in _at(indexed.defined, file, name):
                if symbol in jobs:
                    library, job = jobs[symbol]
                    if job is None:
                        sites.unread.append(
                            MessageUnread(
                                file, name.start_point[0] + 1, "consume", "job_name"
                            )
                        )
                    else:
                        sites.add(
                            node,
                            "consume",
                            library,
                            job,
                            library,
                            declaration_id=sites.declaration(name),
                        )
                    break
            continue
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        called = None if callee is None else _named(callee)
        if called is not None and any(
            _TASKIQ_KICKER.match(s) for s in _at(indexed.symbols, file, called)
        ):
            # AsyncKicker(task_name, broker, labels): the task it names.
            positional, keywords = _arguments(node)
            given = keywords.get("task_name") or (positional[0] if positional else None)
            if given is None:
                sites.unread.append(
                    MessageUnread(
                        file,
                        node.start_point[0] + 1,
                        "publish",
                        "destination_not_literal",
                    )
                )
            else:
                sites.add_folded(
                    node,
                    "publish",
                    "taskiq",
                    lambda f, g=given: f.evaluate(g),
                    "taskiq",
                    folder,
                )
            continue
        django_q = _django_q_given(file, node, content, indexed)
        if django_q is not None:
            for given in django_q:
                job = _function_job(file, given, indexed.symbols, folder)
                if job is None:
                    sites.unread.append(
                        MessageUnread(
                            file,
                            node.start_point[0] + 1,
                            "publish",
                            "destination_not_literal",
                        )
                    )
                else:
                    sites.add(node, "publish", "django-q", job, "django-q")
            continue
        published = None
        # A job of a library whose jobs enqueue themselves when called.
        for symbol in () if called is None else _at(indexed.symbols, file, called):
            library, job = jobs.get(symbol, (None, None))
            if library in _CALL_ENQUEUES:
                published = (library, job)
                break
        if published is None and callee is not None and callee.type == "attribute":
            method_node = callee.child_by_field_name("attribute")
            method = _text(method_node, content)
            owner = _named(callee.child_by_field_name("object"))
            if owner is not None and any(method in m for m in JOB_METHODS.values()):
                for symbol in _at(indexed.symbols, file, owner):
                    library, job = jobs.get(symbol, (None, None))
                    if library is not None and method in JOB_METHODS[library]:
                        published = (library, job)
                        break
            if published is None:
                published = _enqueued(
                    file, node, method, method_node, indexed.symbols, jobs, folder
                )
            if published is None and arguments_of is not None:
                handed = _handed_jobs(
                    callee.child_by_field_name("object"),
                    method,
                    content,
                    indexed,
                    jobs,
                    arguments_of,
                )
                if handed:
                    for library, job, where in handed:
                        sites.add(
                            node,
                            "publish",
                            library,
                            job,
                            library,
                            argument_from=[where],
                        )
                    continue
            if published is None and method in JOB_METHODS["taskiq"]:
                # A taskiq task's method on a task the index cannot name (a
                # parameter, a task taken from a collection): an enqueue
                # whose task is not known.
                if any(
                    _TASKIQ_TASK.match(s)
                    for s in _at(indexed.symbols, file, method_node)
                ):
                    published = ("taskiq", None)
        if published is None:
            continue
        library, job = published[:2]
        if job is None and len(published) > 2:
            # A name built from parameters: each call of the function
            # around the enqueue gives it.
            given = published[2]
            sites.add_folded(
                node,
                "publish",
                library,
                lambda f, g=given: f.evaluate(g),
                library,
                folder,
            )
            continue
        if job is None:
            sites.unread.append(
                MessageUnread(
                    file, node.start_point[0] + 1, "publish", "destination_not_literal"
                )
            )
            continue
        sites.add(node, "publish", library, job, library)
    return sites.endpoints, sites.unread


def _handed_jobs(owner, method, content, indexed, jobs, arguments_of, depth=0):
    """[(library, job, "file:line")] of the jobs the calls of the function
    around ``owner.method(...)`` pass for ``owner``, one of its parameters
    (or of an enclosing function's, read by a closure),
    where the job's library has ``method``; an argument that is in turn a
    parameter of the calling function takes what its calls pass, up to
    ``_HANDED_DEPTH`` functions out. [] when ``owner`` is not a parameter or
    no call passes such a job."""
    if not any(method in methods for methods in JOB_METHODS.values()):
        return []
    found = []
    for caller, argument, where in _handed_arguments(owner, arguments_of):
        named = _named(argument)
        for symbol in () if named is None else _at(indexed.symbols, caller, named):
            library, job = jobs.get(symbol, (None, None))
            if (
                library is not None
                and job is not None
                and method in JOB_METHODS[library]
            ):
                found.append((library, job, where))
                break
        else:
            if depth < _HANDED_DEPTH:
                found.extend(
                    _handed_jobs(
                        argument,
                        method,
                        content,
                        indexed,
                        jobs,
                        _caller_arguments(arguments_of, caller),
                        depth + 1,
                    )
                )
    return found


_HANDED_DEPTH = 3


def _caller_arguments(arguments_of, caller):
    """``arguments_of`` for the functions of ``caller``'s file."""
    by_file = getattr(arguments_of, "func", None)
    if by_file is None:
        return arguments_of
    return functools.partial(by_file, caller)


def _handed_arguments(owner, arguments_of):
    """What the calls of the function around the name ``owner`` pass for
    it, when it is one of the function's parameters, or one of an enclosing
    function's that a nested function (a closure) reads; else []."""
    if owner is None or owner.type != "identifier":
        return []
    root = owner
    while root.parent is not None:
        root = root.parent
    content = root.text
    name = text(owner, content)
    function = owner.parent
    while function is not None:
        if function.type == "function_definition":
            parameters = python_parameters(function, content)
            index = next(
                (i for i, p in enumerate(parameters) if p is not None and p[0] == name),
                None,
            )
            if index is not None:
                return arguments_of(function, index)
        function = function.parent
    return []


def _function_job(file, given, symbols, folder):
    """The dotted path of the function ``given`` refers to, or the constant
    dotted name it is; None when neither."""
    if given is None:
        return None
    named = _named(given)
    for symbol in () if named is None else _at(symbols, file, named):
        parts = function_name(symbol)
        if parts is not None:
            return ".".join(parts)
    value = folder.evaluate(given)
    if isinstance(value, str) and value and PLACEHOLDER not in value:
        return value
    return None


def _enqueued(file, call, method, method_node, symbols, jobs, folder):
    """(library, job name or None) of a library call enqueueing the function
    or name it is given, else None; a name not fixed in the file comes with
    the argument node it is written as."""
    at = _at(symbols, file, method_node)
    for library, (pattern, methods) in _ENQUEUE_METHODS.items():
        if method not in methods:
            continue
        if not any((m := pattern.match(s)) and m.group(1) == method for s in at):
            continue
        index, keyword = methods[method]
        positional, keywords = _arguments(call)
        given = keywords.get(keyword)
        if given is None and index < len(positional):
            given = positional[index]
        if given is None:
            return library, None
        named = _named(given)
        if named is not None:
            for symbol in _at(symbols, file, named):
                if symbol in jobs and jobs[symbol][0] == library:
                    return jobs[symbol]
                parts = function_name(symbol)
                if parts is not None:
                    # Any function is an RQ job, named by its dotted path.
                    return library, ".".join(parts)
        value = folder.evaluate(given)
        if isinstance(value, str) and value and PLACEHOLDER not in value:
            return library, value
        return library, None, given
    return None


def beat_settings(file, tree, content, indexed):
    """The names under which Celery reads the beat schedule setting from the
    objects this file configures an app with: ``<NAMESPACE>_BEAT_SCHEDULE``
    (and lower case) for each literal ``namespace`` given to
    ``config_from_object``/``config_from_envvar``."""
    names = set()
    for node in nodes_of(tree.root_node, content, ("call",)):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        method = callee.child_by_field_name("attribute")
        if not any(_CELERY_CONFIG.match(s) for s in _at(indexed.symbols, file, method)):
            continue
        namespace = _arguments(node)[1].get("namespace")
        if namespace is not None:
            value = Folder("python", tree.root_node, content).evaluate(namespace)
            if isinstance(value, str) and value and PLACEHOLDER not in value:
                names.add(f"{value}_BEAT_SCHEDULE")
                names.add(f"{value}_beat_schedule")
    return names


def _beat_schedules(file, tree, content, indexed, settings):
    """(node, value) of each beat schedule (a whole schedule, or one entry
    when ``entry``) the file sets: (value node, whether it is one entry)."""
    for node in nodes_of(tree.root_node, content, ("assignment", "call")):
        if node.type == "assignment":
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is None or right is None:
                continue
            entry = False
            if left.type == "subscript":
                entry, left = True, left.child_by_field_name("value")
                if left is None:
                    continue
            if left.type == "identifier":
                # A setting: a module or class body binds it, not a function.
                if _text(left, content) in settings and not _in_function(node):
                    yield right, entry
            elif left.type == "attribute":
                name = left.child_by_field_name("attribute")
                owner = _named(left.child_by_field_name("object"))
                if (
                    _text(name, content) == "beat_schedule"
                    and owner is not None
                    and any(
                        _CELERY_CONF.match(s) for s in _at(indexed.symbols, file, owner)
                    )
                ):
                    yield right, entry
        elif node.type == "call":
            callee = node.child_by_field_name("function")
            if callee is None or callee.type != "attribute":
                continue
            if _text(callee.child_by_field_name("attribute"), content) != "update":
                continue
            owner = _named(callee.child_by_field_name("object"))
            if owner is None or not any(
                _CELERY_CONF.match(s) for s in _at(indexed.symbols, file, owner)
            ):
                continue
            given = _arguments(node)[1].get("beat_schedule")
            if given is not None:
                yield given, False


def _in_function(node):
    node = node.parent
    while node is not None:
        if node.type in ("function_definition", "lambda"):
            return True
        node = node.parent
    return False


def _dictionary_entries(node, content):
    """{key text: value node} of a dict literal's literal-keyed pairs; None
    when ``node`` is not a dict literal or holds a ``**`` spread."""
    if node is None or node.type != "dictionary":
        return None
    entries = {}
    for pair in node.named_children:
        if pair.type == "comment":
            continue
        if pair.type != "pair":
            return None
        key = pair.child_by_field_name("key")
        if key is None or key.type != "string":
            return None
        entries[_text(key, content)[1:-1]] = pair.child_by_field_name("value")
    return entries


def beat_endpoints(file, tree, content, indexed, settings, sites, folder):
    """Add a publish site of broker ``celery`` (client ``celery-beat``) at each
    entry of a beat schedule the file sets, naming the task its ``task``
    names; a schedule or entry that is not a literal is unread."""
    from ..brokers.messaging import MessageUnread

    def unread(node):
        sites.unread.append(
            MessageUnread(
                file, node.start_point[0] + 1, "publish", "destination_not_literal"
            )
        )

    for value, entry in _beat_schedules(file, tree, content, indexed, settings):
        schedule = [value] if entry else _dictionary_entries(value, content)
        if schedule is None:
            unread(value)
            continue
        for item in schedule if entry else schedule.values():
            fields = _dictionary_entries(item, content)
            task = None if fields is None else fields.get("task")
            name = None if task is None else folder.evaluate(task)
            if not isinstance(name, str) or not name or PLACEHOLDER in name:
                unread(item)
                continue
            sites.add(item, "publish", "celery", name, "celery-beat")


def _django_q_given(file, call, content, indexed):
    """The argument nodes naming the functions a Django-Q call enqueues
    (its function and its ``hook``; [None] when it gives none), or None when
    the call is not one."""
    callee = call.child_by_field_name("function")
    if callee is None:
        return None
    positional, keywords = _arguments(call)
    named = _named(callee)
    at = () if named is None else _at(indexed.symbols, file, named)
    if any(_DJANGO_Q_SCHEDULE.match(s) for s in at):
        fields = keywords
    elif any(_DJANGO_Q.match(s) for s in at):
        fields = dict(keywords)
        if positional:
            fields.setdefault("func", positional[0])
    elif callee.type == "attribute" and (
        _text(callee.child_by_field_name("attribute"), content) in _SCHEDULE_ROWS
    ):
        # Schedule.objects.create(func=...): the manager of Django-Q's model.
        manager = callee.child_by_field_name("object")
        if manager is None or manager.type != "attribute":
            return None
        if _text(manager.child_by_field_name("attribute"), content) != "objects":
            return None
        model = _named(manager.child_by_field_name("object"))
        if model is None or not any(
            _DJANGO_Q_SCHEDULE.match(s) for s in _at(indexed.symbols, file, model)
        ):
            return None
        fields = dict(keywords)
        defaults = _dictionary_entries(keywords.get("defaults"), content) or {}
        for key in ("func", "hook"):
            if key in defaults:
                fields.setdefault(key, defaults[key])
        if "func" not in fields:
            return None
    else:
        return None
    return [fields[key] for key in ("func", "hook") if key in fields] or [None]


def _django_q_jobs(file, tree, content, indexed, found):
    """Mark each function a Django-Q call is given (a reference the index
    resolves) a job named by its dotted path."""
    for node in nodes_of(tree.root_node, content, ("call",)):
        if node.type != "call":
            continue
        for given in _django_q_given(file, node, content, indexed) or ():
            named = None if given is None else _named(given)
            for symbol in () if named is None else _at(indexed.symbols, file, named):
                parts = function_name(symbol)
                if parts is not None and symbol not in found:
                    found[symbol] = ("django-q", ".".join(parts))


def dotted_names(file, tree, content, indexed):
    """{(library, dotted name)} the file enqueues by a constant dotted name,
    for libraries naming a job by its function's dotted path."""
    folder = Folder("python", tree.root_node, content)
    names = set()
    for node in nodes_of(tree.root_node, content, ("call",)):
        if node.type != "call":
            continue
        given = _django_q_given(file, node, content, indexed)
        if given is not None:
            for item in given:
                if item is None:
                    continue
                value = folder.evaluate(item)
                if isinstance(value, str) and "." in value and PLACEHOLDER not in value:
                    names.add(("django-q", value))
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        method_node = callee.child_by_field_name("attribute")
        method = _text(method_node, content)
        found = _enqueued(file, node, method, method_node, indexed.symbols, {}, folder)
        if found is not None and found[0] in DOTTED_LIBRARIES and found[1]:
            names.add(found[:2])
    return names


def _indexed_module(file, tree, indexed):
    """The module scip-python names the file's own definitions by, else
    None."""
    for node in _walk(tree.root_node):
        if node.type not in ("function_definition", "class_definition"):
            continue
        for symbol in _at(indexed.defined, file, node.child_by_field_name("name")):
            found = _MODULE.match(symbol)
            if found is not None and not symbol.startswith("local "):
                return found.group(1).strip("`")
    return None


def imported_functions(file, tree, content, indexed, roots=(".",)):
    """{dotted name: function symbol} of the module-level functions the
    file's module imports (``from m import f`` or ``as g``), which are
    attributes of the module (``<module>.g``) as much as of their own."""
    module = _indexed_module(file, tree, indexed) or file_module(file, roots)
    found = {}
    if module is None:
        return found
    for statement in tree.root_node.named_children:
        if statement.type != "import_from_statement":
            continue
        for item in statement.children_by_field_name("name"):
            name = item
            if item.type == "aliased_import":
                name = item.child_by_field_name("alias")
                item = item.child_by_field_name("name")
            if item is None or name is None:
                continue
            target = item.named_children[-1] if item.named_children else item
            for symbol in _at(indexed.symbols, file, target):
                if function_name(symbol) is not None:
                    found[f"{module}.{_text(name, content)}"] = symbol
                    break
    return found


def dotted_jobs(definitions, names, imported=None):
    """{function symbol: (library, name)} of the module-level functions
    (``definitions``, the index's) whose dotted path a library naming jobs
    that way enqueues (``names``, ``dotted_names`` of every file), or that a
    module imports under that path (``imported``, ``imported_functions`` of
    every file)."""
    wanted = {}
    for library, name in names:
        wanted.setdefault(name, []).append(library)
    found = {}
    for definition in definitions:
        parts = function_name(definition.symbol or "")
        if parts is None:
            continue
        for library in wanted.get(".".join(parts), ()):
            found.setdefault(definition.symbol, (library, ".".join(parts)))
    for name, symbol in (imported or {}).items():
        for library in wanted.get(name, ()):
            found.setdefault(symbol, (library, name))
    return found
