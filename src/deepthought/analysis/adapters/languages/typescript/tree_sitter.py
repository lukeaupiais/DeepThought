"""TypeScript and JavaScript contributions to the tree-sitter tool: where
code writes a field without the index recording the write.

The index records a write where code names a field it assigns, apart from
a class field's initializer, which is its definition. Any object can also
be given any property at run time, so only a field the language keeps
inside its class can have all its writes known:

- a JavaScript ``#name`` field, or a TypeScript ``private`` one (the
  compiler rejects a write from outside the class, and a class with one is
  not satisfied by an object literal or a spread);
- written in its class only by name (``this.x = v``, recorded), by its
  initializer (``x = v``, no recorded write), or without a name through
  ``Object.assign(this, ...)``, ``Object.defineProperty(this, ...)`` or a
  computed ``this[k] = v``;
- and from outside by ``Object.assign(o, src)``, which TypeScript does not
  check against private fields.

``scan`` finds these by name: a field that is not private (including
interface and type members and constructor parameter properties), a
private one whose initializer is not ``null`` or ``undefined``, and the
literal keys ``Object.assign`` copies go into ``fields``; a class that
writes its own fields without naming them into ``types``; and ``*`` into
``types`` when ``Object.assign`` copies from something other than an
object literal into something other than a new one.
"""

from __future__ import annotations

ANY = "*"

_NULLS = {"null", "undefined"}
_FIELDS = {"public_field_definition", "field_definition"}


def _text(node):
    return node.text.decode("utf-8", "replace")


def _private(node):
    name = node.child_by_field_name("name") or node.child_by_field_name("property")
    if name is not None and name.type == "private_property_identifier":
        return True
    return any(
        c.type == "accessibility_modifier" and _text(c) == "private"
        for c in node.children
    )


def _class_name(node):
    at = node.parent
    while at is not None and at.type not in {
        "class_declaration",
        "class",
        "abstract_class_declaration",
    }:
        at = at.parent
    if at is None:
        return ANY
    name = at.child_by_field_name("name")
    return _text(name) if name is not None else ANY


def _object_call(node, method):
    """Whether ``node`` is a call of ``Object.<method>``."""
    function = node.child_by_field_name("function")
    if function is None or function.type != "member_expression":
        return False
    owner = function.child_by_field_name("object")
    name = function.child_by_field_name("property")
    return (
        owner is not None
        and _text(owner) == "Object"
        and name is not None
        and _text(name) == method
    )


def _arguments(node):
    arguments = node.child_by_field_name("arguments")
    return [
        a
        for a in (arguments.named_children if arguments else ())
        if a.type != "comment"
    ]


def _assign(node, types, fields):
    values = _arguments(node)
    if not values:
        return
    target, sources = values[0], values[1:]
    if target.type == "this":
        types.add(_class_name(node))
        return
    if target.type == "object":
        return
    for source in sources:
        if source.type != "object":
            types.add(ANY)
            return
        for pair in source.named_children:
            if pair.type == "pair":
                key = pair.child_by_field_name("key")
                if key is not None:
                    fields.add(_text(key).strip("'\"`"))
            elif pair.type == "shorthand_property_identifier":
                fields.add(_text(pair))
            else:
                types.add(ANY)
                return


def scan(file, tree, types, fields):
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in _FIELDS:
            name = node.child_by_field_name("name") or node.child_by_field_name(
                "property"
            )
            value = node.child_by_field_name("value")
            if name is not None and (
                not _private(node) or (value is not None and value.type not in _NULLS)
            ):
                fields.add(_text(name))
        elif node.type in {"property_signature", "method_signature"}:
            name = node.child_by_field_name("name")
            if name is not None:
                fields.add(_text(name))
        elif node.type in {"required_parameter", "optional_parameter"}:
            if any(
                c.type in {"accessibility_modifier", "override_modifier"}
                or _text(c) == "readonly"
                for c in node.children
            ):
                pattern = node.child_by_field_name("pattern")
                if pattern is not None:
                    fields.add(_text(pattern))
        elif node.type == "call_expression":
            if _object_call(node, "assign"):
                _assign(node, types, fields)
            elif _object_call(node, "defineProperty") or _object_call(
                node, "defineProperties"
            ):
                values = _arguments(node)
                if values and values[0].type == "this":
                    types.add(_class_name(node))
                else:
                    types.add(ANY)
        elif node.type in {"assignment_expression", "augmented_assignment_expression"}:
            left = node.child_by_field_name("left")
            if left is not None and left.type == "subscript_expression":
                owner = left.child_by_field_name("object")
                if owner is not None and owner.type == "this":
                    types.add(_class_name(node))
        stack.extend(node.children)


def file_names(tree):
    """``[(kind, text, line, column)]``: the text of each string literal
    written in full (a quoted string without escapes, or a template string
    without substitutions), kind ``"path"`` (line 1-based, column 0-based).
    The modules ``import`` and ``export`` statements name are no file names:
    the import edges hold them."""
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in ("import_statement", "export_statement") and (
            node.child_by_field_name("source") is not None
        ):
            source = node.child_by_field_name("source")
            stack.extend(c for c in node.children if c != source)
            continue
        if node.type in ("string", "template_string"):
            parts = node.named_children
            if all(c.type == "string_fragment" for c in parts):
                row, column = node.start_point
                text = "".join(_text(c) for c in parts)
                found.append(("path", text, row + 1, column))
            continue
        stack.extend(node.children)
    return found
