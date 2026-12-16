"""Job queues of JavaScript and TypeScript: Bull and BullMQ, directly and
through NestJS's modules for them.

A job queue is named: code adds jobs to the queue of a name and a worker
processes the jobs of that name, often in another service. The queue's name
is the destination (broker ``bull`` or ``bullmq``: the two store jobs
differently, so they never share a queue). These are the libraries'
documented APIs:

- BullMQ: ``new Queue(name)`` and its ``add``/``addBulk`` publish; ``new
  Worker(name, processor)`` consumes.
- Bull: ``new Queue(name)`` (the module's default export) and its
  ``add``/``addBulk`` publish; its ``process`` consumes.
- ``@nestjs/bullmq`` and ``@nestjs/bull``: a class decorated
  ``@Processor(name)`` consumes; a constructor parameter or field decorated
  ``@InjectQueue(name)`` is that queue, and ``this.<field>.add``/``addBulk``
  publish to it.

Which name is the library's is read from the file's imports. The queue name
is folded with the values of imported constants the TypeScript compiler
gives (``externals``); a name a parameter gives (a helper that makes the
worker or the queue) takes each value the helper's callers pass.

A queue held in a name another file defines (an exported queue, a
singleton's field, a function or method that returns it) is read through
scip-typescript (``IndexedQueues``): a call the index resolves to the
library's ``Queue#add``/``addBulk`` publishes to the queue each ``new``
expression its receiver may hold was made with (``value_origins``), when
the index resolves that constructor to the same library.
"""

import re

from ..values.folding import PLACEHOLDER, Folder, alternatives, alternatives_fold, text
from ..values.script_constants import fold_through_calls
from ..values.value_origins import ValueOrigins
from ..routes.web import _js_modules

# The library a queue method or class is declared in, as scip-typescript
# names it: "scip-typescript npm bullmq 5.7.0 dist/esm/classes/`queue.d.ts`/
# Queue#add()." (Bull's types come from @types/bull).
_PACKAGE = re.compile(r"^scip-typescript npm (bullmq|bull|@types/bull) \S+ ")
_PUBLISH_METHOD = re.compile(r"Queue#(add|addBulk)\(\)\.$")

# module -> broker.
_MODULES = {
    "bullmq": "bullmq",
    "bull": "bull",
    "@nestjs/bullmq": "bullmq",
    "@nestjs/bull": "bull",
}
_PUBLISH = frozenset({"add", "addBulk"})


def _walk(node):
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _library(written, modules, export):
    """The broker of a name imported from a queue library as ``export`` (a
    module's default export when ``export`` is None), else None."""
    origin = modules.get(written)
    if origin is None:
        return None
    for module, broker in _MODULES.items():
        if export is None and origin == module:
            return broker
        if export is not None and origin == f"{module}.{export}":
            return broker
    return None


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    if arguments is None:
        return []
    return [c for c in arguments.named_children if c.type != "comment"]


def _constructed(node, content, modules):
    """The broker and name node of ``new Queue(name)`` / ``new Worker(name,
    ...)``, with the class: (broker, class, name node) or None."""
    if node is None or node.type != "new_expression":
        return None
    constructor = node.child_by_field_name("constructor")
    if constructor is None or constructor.type != "identifier":
        return None
    written = text(constructor, content)
    for export in ("Queue", "Worker"):
        broker = _library(written, modules, export)
        if broker is not None:
            arguments = _arguments(node)
            return broker, export, arguments[0] if arguments else None
    # Bull's default export is its Queue.
    broker = _library(written, modules, None)
    if broker == "bull":
        arguments = _arguments(node)
        return broker, "Queue", arguments[0] if arguments else None
    return None


def _decorator_call(decorator, content, modules, export):
    """(broker, first argument) of ``@export(argument)`` imported from a
    queue library, else None."""
    call = next(
        (c for c in decorator.named_children if c.type == "call_expression"), None
    )
    if call is None:
        return None
    function = call.child_by_field_name("function")
    if function is None or function.type != "identifier":
        return None
    broker = _library(text(function, content), modules, export)
    if broker is None:
        return None
    arguments = _arguments(call)
    return broker, arguments[0] if arguments else None


def extract(sites, language, externals=None, calls_of=None, publishes=None):
    """Publish and consume sites of one JavaScript or TypeScript file's job
    queues into ``sites`` (a messaging ``_Sites``)."""
    content, root = sites.content, sites.root
    modules = _js_modules(root, content)
    if not any(
        origin and (origin in _MODULES or origin.rpartition(".")[0] in _MODULES)
        for origin in modules.values()
    ):
        if publishes is not None:
            for node in _walk(root):
                if node.type == "call_expression":
                    _indexed_publish(sites, node, publishes)
        return
    folder = Folder(language, root, content, externals)

    def name(node):
        if node is None:
            return PLACEHOLDER
        value = folder.evaluate(node)
        return value if isinstance(value, str) and value else PLACEHOLDER

    def add_named(node, role, broker, argument, through_calls=True):
        # A name a parameter gives folds through the calls of its function
        # only at the construction itself (a worker): a queue used elsewhere
        # was not made by those calls.
        for value, calls in names_of(
            folder, argument, calls_of if through_calls else None
        ):
            sites.add(node, role, broker, value, broker, argument_from=calls)

    # Names bound to a constructed queue: local or this.<field> = new Queue().
    queues = {}
    fields = {}
    for node in _walk(root):
        if node.type == "variable_declarator":
            found = _constructed(node.child_by_field_name("value"), content, modules)
            target = node.child_by_field_name("name")
            if found and found[1] == "Queue" and target is not None:
                queues[text(target, content)] = (found[0], found[2])
        elif node.type == "assignment_expression":
            found = _constructed(node.child_by_field_name("right"), content, modules)
            target = node.child_by_field_name("left")
            if found and found[1] == "Queue" and target is not None:
                written = text(target, content)
                if written.startswith("this."):
                    fields[written[5:]] = (found[0], found[2])
                else:
                    queues[written] = (found[0], found[2])
        elif node.type in ("public_field_definition", "field_definition"):
            field = node.child_by_field_name("name") or node.child_by_field_name(
                "property"
            )
            value = node.child_by_field_name("value")
            found = _constructed(value, content, modules)
            if found and found[1] == "Queue" and field is not None:
                fields[text(field, content)] = (found[0], found[2])
            for decorator in (c for c in node.children if c.type == "decorator"):
                injected = _decorator_call(decorator, content, modules, "InjectQueue")
                if injected and field is not None:
                    fields[text(field, content)] = injected
        elif node.type in ("required_parameter", "optional_parameter"):
            pattern = node.child_by_field_name("pattern")
            for decorator in (c for c in node.children if c.type == "decorator"):
                injected = _decorator_call(decorator, content, modules, "InjectQueue")
                if injected and pattern is not None:
                    fields[text(pattern, content)] = injected
    for node in _walk(root):
        if node.type == "new_expression":
            found = _constructed(node, content, modules)
            if found and found[1] == "Worker":
                add_named(node, "consume", found[0], found[2])
        elif node.type == "class_declaration" or node.type == "class":
            decorators = [c for c in node.children if c.type == "decorator"]
            parent = node.parent
            if parent is not None and parent.type == "export_statement":
                decorators += [c for c in parent.children if c.type == "decorator"]
            for decorator in decorators:
                processor = _decorator_call(decorator, content, modules, "Processor")
                if processor is None:
                    continue
                broker, argument = processor
                if argument is not None and argument.type == "object":
                    # @Processor({ name: "queue" })
                    argument = next(
                        (
                            p.child_by_field_name("value")
                            for p in argument.named_children
                            if p.type == "pair"
                            and text(p.child_by_field_name("key"), content).strip("'\"")
                            == "name"
                        ),
                        None,
                    )
                sites.add(
                    node,
                    "consume",
                    broker,
                    name(argument),
                    broker,
                    declaration_id=sites.declaration(node),
                )
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            if function is None or function.type != "member_expression":
                continue
            verb = text(function.child_by_field_name("property"), content)
            owner = function.child_by_field_name("object")
            written = text(owner, content)
            held = (
                fields.get(written[5:])
                if written.startswith("this.")
                else queues.get(written)
            )
            if held is None:
                if publishes is not None:
                    _indexed_publish(sites, node, publishes)
                continue
            broker, queue = held
            if verb in _PUBLISH:
                add_named(node, "publish", broker, queue, through_calls=False)
            elif verb == "process" and broker == "bull":
                add_named(node, "consume", broker, queue, through_calls=False)


def names_of(folder, argument, calls_of):
    """[(name, calls)] a queue's name ``argument`` may have: folded in its
    file, a parameter through the calls of its function; a name not fixed
    is PLACEHOLDER."""
    if argument is None:
        return [(PLACEHOLDER, ())]
    with alternatives_fold():
        found = fold_through_calls(
            folder, lambda f: f.evaluate(argument), calls_of, _unknown
        )
    named = []
    for value, calls in found:
        for item in alternatives(value) if isinstance(value, str) else [value]:
            named.append(
                (item if isinstance(item, str) and item else PLACEHOLDER, calls)
            )
    return named


def _unknown(value):
    return not isinstance(value, str) or not value or PLACEHOLDER in value


def _indexed_publish(sites, node, publishes):
    found = publishes(node)
    if found is None:
        return
    broker, named = found
    if not named:
        named = [(PLACEHOLDER, ())]
    for value, calls in named:
        sites.add(node, "publish", broker, value, broker, argument_from=calls)


class IndexedQueues:
    """Publishes through queues another file makes, read through the
    scip-typescript index. ``trees``: {file: (tree, content)};
    ``language_of``: {file: language}; ``externals(file)`` gives a file's
    folded constants. A queue's name is read where it is made: a name a
    parameter gives is not followed, since the calls of that function are
    not the ones that reached this publish."""

    def __init__(self, trees, indexed, language_of, externals):
        self.indexed = indexed
        self.trees = trees
        self.language_of = language_of
        self.externals = externals
        self.origins = ValueOrigins(trees, indexed)
        self.folders = {}

    def _package(self, file, node):
        for symbol in (
            self.indexed.symbols(file, node.start_point[0] + 1, node.start_point[1])
            or ()
        ):
            match = _PACKAGE.match(symbol)
            if match:
                return match.group(1), symbol
        return None, None

    def _folder(self, file):
        if file not in self.folders:
            tree, content = self.trees[file]
            self.folders[file] = Folder(
                self.language_of[file], tree.root_node, content, self.externals(file)
            )
        return self.folders[file]

    def publish(self, file, call):
        """(broker, [(name, calls)]) of a call the index resolves to a
        queue library's ``Queue#add``/``addBulk``, else None."""
        function = call.child_by_field_name("function")
        if function is None or function.type != "member_expression":
            return None
        method = function.child_by_field_name("property")
        if method is None or text(method, self.trees[file][1]) not in _PUBLISH:
            return None
        package, symbol = self._package(file, method)
        if package is None or not _PUBLISH_METHOD.search(symbol):
            return None
        broker = "bullmq" if package == "bullmq" else "bull"
        named = []
        for made_in, made in self.origins.made(
            file, function.child_by_field_name("object")
        ):
            constructor = made.child_by_field_name("constructor")
            if constructor is None:
                continue
            if (
                self._package(made_in, self.origins._named(constructor) or constructor)[
                    0
                ]
                != package
            ):
                continue
            arguments = _arguments(made)
            named.extend(
                names_of(
                    self._folder(made_in), arguments[0] if arguments else None, None
                )
            )
        return broker, list(dict.fromkeys(named))


def endpoints(
    tree,
    content,
    repository_id,
    file,
    definitions,
    language,
    externals,
    calls_of=None,
    queues=None,
):
    """(MessageEndpoints, MessageUnreads) of one file's job queues;
    ``queues`` (an ``IndexedQueues``) reads publishes through queues other
    files make."""
    from ..brokers.messaging import _Sites

    sites = _Sites(tree, content, repository_id, file, definitions)
    extract(
        sites,
        language,
        externals,
        calls_of,
        None if queues is None else (lambda node: queues.publish(file, node)),
    )
    return sites.endpoints, sites.unread
