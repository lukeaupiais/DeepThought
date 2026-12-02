"""Hooks a records API runs for one object's operation, registered by a
class decorator naming ``object.operation``.

twenty's ``@WorkspaceQueryHook('workflowVersion.destroyOne')`` (or
``@WorkspaceQueryHook({ key: 'task.deleteOne', type:
WorkspaceQueryHookType.POST_HOOK })``) registers the class: the records API
runs its ``execute`` before (a pre hook, the default) or after (a post hook)
that operation on that object. The object is the workspace entity class
declaring it: ``@WorkspaceEntity({ nameSingular: 'workflowVersion', ... })``,
else, where entities carry no such decorator, the one class named
``WorkflowVersionWorkspaceEntity``.
"""

from dataclasses import dataclass

HOOK_DECORATORS = frozenset({"WorkspaceQueryHook"})
ENTITY_DECORATORS = frozenset({"WorkspaceEntity"})
ENTITY_SUFFIX = "WorkspaceEntity"


@dataclass(frozen=True)
class QueryHook:
    file: str
    line: int  # of the class name, 1-based
    class_name: str
    object: str
    operation: str
    phase: str  # "pre" or "post"


@dataclass(frozen=True)
class EntityName:
    file: str
    line: int  # of the class name, 1-based
    class_name: str
    object: str


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _string(node, content):
    """A string literal's text, or a template literal's without
    substitutions; else None."""
    if node.type == "string":
        return _text(node, content)[1:-1]
    if node.type == "template_string":
        if any(c.type == "template_substitution" for c in node.named_children):
            return None
        return _text(node, content)[1:-1]
    return None


def _decorators(declaration):
    """The decorator nodes of a class declaration, those written before an
    ``export`` too."""
    found = [c for c in declaration.children if c.type == "decorator"]
    parent = declaration.parent
    if parent is not None and parent.type == "export_statement":
        found += [c for c in parent.children if c.type == "decorator"]
    return found


def _call(decorator, content, names):
    """(name, arguments node) of a decorator ``@name(...)`` in ``names``."""
    call = next(iter(decorator.named_children), None)
    if call is None or call.type != "call_expression":
        return None
    function = call.child_by_field_name("function")
    if function is None:
        return None
    name = _text(function, content).rsplit(".", 1)[-1]
    if name not in names:
        return None
    return name, call.child_by_field_name("arguments")


def _pairs(node, content):
    """{key: value node} of an object literal."""
    found = {}
    for pair in node.named_children:
        if pair.type != "pair":
            continue
        key = pair.child_by_field_name("key")
        value = pair.child_by_field_name("value")
        if key is not None and value is not None:
            found[_text(key, content).strip("'\"")] = value
    return found


def _classes(tree):
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in ("class_declaration", "abstract_class_declaration"):
            yield node
        stack.extend(node.named_children)


def hooks(file, tree, content):
    """The QueryHooks and EntityNames the classes of a TypeScript file
    declare."""
    found, entities = [], []
    for declaration in _classes(tree):
        name_node = declaration.child_by_field_name("name")
        if name_node is None:
            continue
        class_name = _text(name_node, content)
        line = name_node.start_point[0] + 1
        for decorator in _decorators(declaration):
            call = _call(decorator, content, HOOK_DECORATORS | ENTITY_DECORATORS)
            if call is None or call[1] is None:
                continue
            first = next(iter(call[1].named_children), None)
            if first is None:
                continue
            if call[0] in ENTITY_DECORATORS:
                if first.type == "object":
                    value = _pairs(first, content).get("nameSingular")
                    singular = _string(value, content) if value is not None else None
                    if singular:
                        entities.append(EntityName(file, line, class_name, singular))
                continue
            phase = "pre"
            key = _string(first, content)
            if key is None and first.type == "object":
                options = _pairs(first, content)
                if "key" in options:
                    key = _string(options["key"], content)
                kind = options.get("type")
                if kind is not None and _text(kind, content).endswith("POST_HOOK"):
                    phase = "post"
            if not key or key.count(".") != 1:
                continue
            object_name, operation = key.split(".")
            if object_name and operation:
                found.append(
                    QueryHook(file, line, class_name, object_name, operation, phase)
                )
    return found, entities


def entity_class(object_name, entities, class_names):
    """The class name of the workspace entity declaring ``object_name``:
    the one its ``@WorkspaceEntity`` names, else the one class named
    ``<Object>WorkspaceEntity`` (``class_names``: {name: declarations});
    None when not exactly one."""
    named = {e.class_name for e in entities if e.object == object_name}
    if len(named) == 1:
        return next(iter(named))
    if named:
        return None
    candidate = object_name[:1].upper() + object_name[1:] + ENTITY_SUFFIX
    if class_names.get(candidate, 0) == 1:
        return candidate
    return None


@dataclass(frozen=True)
class ObjectArgument:
    """A call argument naming a workspace object: its entity class
    (``kind`` "class") or the object's name as a string ("object"), as
    ``getRepository(WorkflowWorkspaceEntity)`` and ``getRepository(
    workspaceId, 'workflow')`` do."""

    file: str
    line: int  # of the argument, 1-based
    column: int
    callee: str  # the called name (a method's own name)
    position: int
    kind: str
    value: str


def object_arguments(file, tree, content, classes, objects):
    """The ObjectArguments of a TypeScript file: arguments that are an
    identifier in ``classes`` or a string in ``objects``."""
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type not in ("call_expression", "new_expression"):
            continue
        function = node.child_by_field_name(
            "function" if node.type == "call_expression" else "constructor"
        )
        arguments = node.child_by_field_name("arguments")
        if function is None or arguments is None:
            continue
        if function.type == "member_expression":
            function = function.child_by_field_name("property")
        if function is None or function.type not in (
            "identifier",
            "property_identifier",
        ):
            continue
        callee = _text(function, content)
        items = [a for a in arguments.named_children if a.type != "comment"]
        for position, item in enumerate(items):
            if item.type == "identifier" and _text(item, content) in classes:
                kind, value = "class", _text(item, content)
            elif item.type in ("string", "template_string"):
                value = _string(item, content)
                if value not in objects:
                    continue
                kind = "object"
            else:
                continue
            found.append(
                ObjectArgument(
                    file,
                    item.start_point[0] + 1,
                    item.start_point[1],
                    callee,
                    position,
                    kind,
                    value,
                )
            )
    return found


def object_uses(arguments):
    """The ``arguments`` naming an object by its name where the same
    callee takes an entity class in that position elsewhere: a function
    that takes either, as twenty's ``getRepository``."""
    takes_classes = {(a.callee, a.position) for a in arguments if a.kind == "class"}
    return [
        a
        for a in arguments
        if a.kind == "object" and (a.callee, a.position) in takes_classes
    ]
