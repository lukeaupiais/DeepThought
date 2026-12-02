"""Kubernetes annotation and label keys Go code writes and reads.

A controller often passes a value to another program through an object's
metadata: ws-manager writes ``annotations[wsk8s.WorkspaceNetConnLimitAnnotation]
= "true"`` on a workspace pod, and ws-daemon reads
``ws.Pod.Annotations[kubernetes.WorkspaceNetConnLimitAnnotation]``. Read
from the syntax (tree-sitter):

- writes: ``x[K] = v`` where ``x`` ends in ``annotations`` or ``labels``
  (any case: a local map, ``pod.Annotations``, ``obj.ObjectMeta.Labels``),
  and the keys of a ``map[string]string{K: v}`` literal that is the value of
  an ``Annotations:`` or ``Labels:`` field or is assigned to such a name;
- reads: ``x[K]`` anywhere else, with ``x`` as above or a
  ``GetAnnotations()`` / ``GetLabels()`` call.

``K`` is a string literal, or a constant (``K``, ``pkg.K``) declared once in
the repository's Go code with a string literal value, also through a
``string(K)`` conversion; other keys are not read. The key's kind is
``annotation`` or ``label``, from the name.

Status conditions (``condition_uses``) pass state the same way: a
controller sets ``metav1.Condition{Type: string(WorkspaceConditionTimeout)}``
on a custom resource's status and another reads it with
``meta.IsStatusConditionTrue(ws.Status.Conditions, string(...))``:

- writes: a ``Condition{Type: K}`` composite literal (any package's
  ``Condition`` type);
- reads, of a type some code writes: a call one of whose arguments ends in
  ``Conditions`` and another is ``K``, and a comparison of ``x.Type`` with
  ``K``.
"""

from dataclasses import dataclass

KINDS = {"annotations": "annotation", "labels": "label"}
_GETTERS = {"GetAnnotations": "annotation", "GetLabels": "label"}


@dataclass(frozen=True)
class MetadataUse:
    file: str
    line: int  # 1-based
    column: int  # 0-based
    kind: str  # "annotation" or "label"
    key: str
    writes: bool


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(current.named_children)


def _string(node, content):
    if node.type in ("interpreted_string_literal", "raw_string_literal"):
        text = _text(node, content)[1:-1]
        return text if "\\" not in text else None
    return None


def constants(tree, content):
    """{name: value} of the string constants a Go file declares."""
    found = {}
    for node in _walk(tree.root_node):
        if node.type != "const_spec":
            continue
        names = [c for c in node.children_by_field_name("name")]
        value = node.child_by_field_name("value")
        if value is None or len(value.named_children) != len(names):
            continue
        for name, item in zip(names, value.named_children):
            text = _string(item, content)
            if text is not None:
                found[_text(name, content)] = text
    return found


def _container_kind(node, content):
    """``annotation`` / ``label`` when ``node`` (an indexed operand) names
    annotations or labels, else None."""
    if node.type == "call_expression":
        function = node.child_by_field_name("function")
        if function is not None:
            name = _text(function, content).rsplit(".", 1)[-1]
            return _GETTERS.get(name)
        return None
    if node.type in ("identifier", "selector_expression"):
        name = _text(node, content).rsplit(".", 1)[-1].lower()
        return KINDS.get(name)
    return None


def uses(file, tree, content, resolve):
    """The MetadataUses of a Go file; ``resolve(node)`` gives a key's text
    (None when unknown)."""
    found = []
    written = set()

    def add(node, kind, key_node, writes):
        key = resolve(key_node)
        if key:
            found.append(
                MetadataUse(
                    file,
                    node.start_point[0] + 1,
                    node.start_point[1],
                    kind,
                    key,
                    writes,
                )
            )

    for node in _walk(tree.root_node):
        if node.type == "assignment_statement":
            left = node.child_by_field_name("left")
            for target in left.named_children if left is not None else ():
                if target.type != "index_expression":
                    continue
                written.add(target.id)
                kind = _container_kind(target.child_by_field_name("operand"), content)
                if kind:
                    add(target, kind, target.child_by_field_name("index"), True)
        elif node.type == "composite_literal":
            kind_node = node.child_by_field_name("type")
            if kind_node is None or kind_node.type != "map_type":
                continue
            kind = _literal_kind(node, content)
            body = node.child_by_field_name("body")
            if kind is None or body is None:
                continue
            for element in body.named_children:
                if element.type != "keyed_element" or len(element.named_children) < 2:
                    continue
                key = element.named_children[0]
                if key.type == "literal_element" and key.named_children:
                    key = key.named_children[0]
                add(element, kind, key, True)
    for node in _walk(tree.root_node):
        if node.type != "index_expression" or node.id in written:
            continue
        kind = _container_kind(node.child_by_field_name("operand"), content)
        if kind:
            add(node, kind, node.child_by_field_name("index"), False)
    return found


def _literal_kind(literal, content):
    """The kind a map literal's keys are, from where it goes: the value of
    an ``Annotations:``/``Labels:`` field, or assigned to such a name."""
    parent = literal.parent
    if parent is not None and parent.type == "literal_element":
        parent = parent.parent
    if parent is not None and parent.type == "keyed_element":
        name = _text(parent.named_children[0], content).lower()
        return KINDS.get(name)
    if parent is not None and parent.type == "expression_list":
        statement = parent.parent
        if statement is not None and statement.type in (
            "short_var_declaration",
            "assignment_statement",
        ):
            left = statement.child_by_field_name("left")
            right = statement.child_by_field_name("right")
            if left is not None and right is not None:
                ids = [c.id for c in right.named_children]
                index = ids.index(literal.id) if literal.id in ids else -1
                if 0 <= index < len(left.named_children):
                    return _container_kind(left.named_children[index], content)
    if parent is not None and parent.type == "var_spec":
        names = parent.children_by_field_name("name")
        if names:
            return KINDS.get(_text(names[0], content).lower())
    return None


def key_resolver(all_constants, content):
    """resolve(node) for a file: a string literal's text, or the value of
    the constant ``K`` / ``pkg.K`` names when exactly one value is declared
    under that name (``all_constants``: {name: {values}})."""

    def resolve(node):
        if node is None:
            return None
        text = _string(node, content)
        if text is not None:
            return text
        if node.type == "call_expression":
            # A conversion: string(K).
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if (
                function is not None
                and _text(function, content) == "string"
                and arguments is not None
                and len(arguments.named_children) == 1
            ):
                return resolve(arguments.named_children[0])
            return None
        if node.type in ("identifier", "selector_expression"):
            name = _text(node, content).rsplit(".", 1)[-1]
            values = all_constants.get(name, set())
            if len(values) == 1:
                return next(iter(values))
        return None

    return resolve


def condition_writes(file, tree, content, resolve):
    """The status condition types a Go file sets: MetadataUses (kind
    ``condition``) of each ``Condition{Type: K}`` literal."""
    found = []
    for node in _walk(tree.root_node):
        if node.type != "composite_literal":
            continue
        kind = node.child_by_field_name("type")
        body = node.child_by_field_name("body")
        if kind is None or body is None:
            continue
        if _text(kind, content).rsplit(".", 1)[-1] != "Condition":
            continue
        for element in body.named_children:
            if element.type != "keyed_element" or len(element.named_children) < 2:
                continue
            name, value = element.named_children[0], element.named_children[-1]
            if _text(name, content) != "Type":
                continue
            if value.type == "literal_element" and value.named_children:
                value = value.named_children[0]
            key = resolve(value)
            if key:
                found.append(
                    MetadataUse(
                        file,
                        element.start_point[0] + 1,
                        element.start_point[1],
                        "condition",
                        key,
                        True,
                    )
                )
    return found


def condition_reads(file, tree, content, resolve, written):
    """The reads of status condition types in ``written`` a Go file makes:
    a call passing conditions (an argument ending in ``Conditions``) and
    the type, or a comparison of ``x.Type`` with the type."""
    found = []

    def add(node, key):
        found.append(
            MetadataUse(
                file,
                node.start_point[0] + 1,
                node.start_point[1],
                "condition",
                key,
                False,
            )
        )

    for node in _walk(tree.root_node):
        if node.type == "call_expression":
            arguments = node.child_by_field_name("arguments")
            if arguments is None or len(arguments.named_children) < 2:
                continue
            items = arguments.named_children
            if not any(
                _text(item, content).rsplit(".", 1)[-1].lower().endswith("conditions")
                for item in items
            ):
                continue
            for item in items:
                key = resolve(item)
                if key in written:
                    add(node, key)
        elif node.type == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is None or _text(operator, content) not in ("==", "!="):
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            for side, other in ((left, right), (right, left)):
                if (
                    side is not None
                    and side.type == "selector_expression"
                    and _text(side, content).endswith(".Type")
                ):
                    key = resolve(other)
                    if key in written:
                        add(node, key)
    return found
