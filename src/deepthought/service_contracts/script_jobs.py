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
gives (``externals``). A queue held in a name another file defines is not
read.
"""

from .folding import PLACEHOLDER, Folder, text
from .web import _js_modules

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


def extract(sites, language, externals=None):
    """Publish and consume sites of one JavaScript or TypeScript file's job
    queues into ``sites`` (a messaging ``_Sites``)."""
    content, root = sites.content, sites.root
    modules = _js_modules(root, content)
    if not any(
        origin and (origin in _MODULES or origin.rpartition(".")[0] in _MODULES)
        for origin in modules.values()
    ):
        return
    folder = Folder(language, root, content, externals)

    def name(node):
        if node is None:
            return PLACEHOLDER
        value = folder.evaluate(node)
        return value if isinstance(value, str) and value else PLACEHOLDER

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
                sites.add(node, "consume", found[0], name(found[2]), found[0])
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
                continue
            broker, queue = held
            if verb in _PUBLISH:
                sites.add(node, "publish", broker, name(queue), broker)
            elif verb == "process" and broker == "bull":
                sites.add(node, "consume", broker, name(queue), broker)


def endpoints(tree, content, repository_id, file, definitions, language, externals):
    """(MessageEndpoints, MessageUnreads) of one file's job queues."""
    from .messaging import _Sites

    sites = _Sites(tree, content, repository_id, file, definitions)
    extract(sites, language, externals)
    return sites.endpoints, sites.unread
