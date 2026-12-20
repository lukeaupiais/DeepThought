"""Python contributions to the tree-sitter tool: where Python code writes a
field without the index recording the write.

The index records a write where code names a field it assigns, apart from
the place the indexer takes as the field's definition. A Python field can
also be written without being named, or in ways that name it only as text:

- an assignment where the field is defined (``self.x = v`` in a method, a
  class-level ``x = v`` or ``x: T = v``) is no recorded write;
- a constructor the class does not define itself (one a decorator, a base
  class or a metaclass gives it, as dataclasses, attrs and ``NamedTuple``
  do) fills its fields from arguments that name them only as parameters,
  or not at all, and so does one its own ``__init__`` hands arguments to
  (``super().__init__(**data)``);
- ``setattr`` and ``object.__setattr__`` name a field as a string, or not at
  all, and ``__dict__`` and ``vars()`` reach every field;
- code outside the repository writes a public field: Python marks a field
  private only by a leading underscore, so a field without one counts as
  written.

``scan`` finds these by name: a field assigned a value other than ``None``,
set by name, or public goes into ``fields``; a class with no ``__init__`` of
its own that has a decorator, a base or a class keyword into ``types``;
and ``*`` into ``types`` when a file sets fields it does not name. Matching
by name over-approximates, so a field outside these has every write that
gives it a value in the index.
"""

from __future__ import annotations

ANY = "*"

_TARGET_LISTS = {"pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern"}


def _text(node):
    return node.text.decode("utf-8", "replace")


def _targets(node):
    """The names an assignment target binds on an object (``o.name``) or,
    in a class body, as a class attribute (bare names)."""
    if node is None:
        return
    if node.type == "attribute":
        name = node.child_by_field_name("attribute")
        if name is not None:
            yield name, True
    elif node.type == "identifier":
        yield node, False
    elif node.type in _TARGET_LISTS or node.type == "parenthesized_expression":
        for child in node.named_children:
            yield from _targets(child)


def _in_class_body(node):
    """Whether the statement holding ``node`` sits directly in a class body."""
    at = node.parent
    while at is not None and at.type in {"expression_statement", "assignment"}:
        at = at.parent
    return (
        at is not None
        and at.type == "block"
        and at.parent is not None
        and at.parent.type == "class_definition"
    )


def _callee_name(node):
    if node is None:
        return None
    if node.type == "identifier":
        return _text(node)
    if node.type == "attribute":
        name = node.child_by_field_name("attribute")
        return _text(name) if name is not None else None
    return None


def _string(node):
    if node is None or node.type != "string":
        return None
    parts = [c for c in node.named_children if c.type == "string_content"]
    if len(parts) == 1 and not any(
        c.type == "interpolation" for c in node.named_children
    ):
        return _text(parts[0])
    return None


def _setattr(node, types, fields):
    """``setattr(o, "name", v)``, ``object.__setattr__(self, "name", v)``."""
    callee = _callee_name(node.child_by_field_name("function"))
    if callee not in {"setattr", "__setattr__"}:
        return False
    arguments = node.child_by_field_name("arguments")
    values = [
        c
        for c in (arguments.named_children if arguments else ())
        if c.type != "comment"
    ]
    name = _string(values[1]) if len(values) >= 2 else None
    if name is None:
        types.add(ANY)
    else:
        fields.add(name)
    return True


def _call(node, types, fields):
    _setattr(node, types, fields)


def _init_of(node):
    """The ``__init__`` a class body defines, or None."""
    body = node.child_by_field_name("body")
    for statement in body.named_children if body is not None else ():
        if statement.type == "decorated_definition":
            statement = statement.child_by_field_name("definition")
        if statement is not None and statement.type == "function_definition":
            name = statement.child_by_field_name("name")
            if name is not None and _text(name) == "__init__":
                return statement
    return None


def _hands_on(init):
    """Whether an ``__init__`` passes arguments to another constructor
    (``super().__init__(**data)``, ``Base.__init__(self, a)``), which may
    fill this class's fields without naming them."""
    stack = [init]
    while stack:
        node = stack.pop()
        if node.type == "call" and _callee_name(
            node.child_by_field_name("function")
        ) in {"__init__", "__new__"}:
            arguments = node.child_by_field_name("arguments")
            values = [
                a
                for a in (arguments.named_children if arguments else ())
                if a.type != "comment"
            ]
            if len(values) > (1 if values and _text(values[0]) == "self" else 0):
                return True
        stack.extend(node.children)
    return False


# Methods of a mapping that only read it.
_READING = {"get", "items", "keys", "values", "copy", "__contains__", "__getitem__"}


def _read(node):
    """Whether the mapping ``node`` evaluates to (``vars(o)``, ``o.__dict__``)
    is only read where it is used: a reading method called on it, iterated,
    unpacked into a new mapping, tested with ``in`` or subscripted to read."""
    parent = node.parent
    if parent is None:
        return False
    if parent.type == "attribute" and parent.child_by_field_name("object") == node:
        method = parent.child_by_field_name("attribute")
        return (
            method is not None
            and _text(method) in _READING
            and parent.parent is not None
            and parent.parent.type == "call"
        )
    if parent.type in {"for_statement", "for_in_clause"}:
        return parent.child_by_field_name("right") == node
    if parent.type == "dictionary_splat":
        return True
    if parent.type == "comparison_operator":
        return True
    if parent.type == "subscript" and parent.child_by_field_name("value") == node:
        at = parent.parent
        return not (
            at is not None
            and at.type in {"assignment", "augmented_assignment", "delete_statement"}
            and at.child_by_field_name("left") in (parent, None)
        )
    return False


def _given_init(node):
    """Whether a constructor the class does not define may fill its
    fields: it has no ``__init__`` and has a decorator, a base or a class
    keyword, or its ``__init__`` hands arguments on to another."""
    init = _init_of(node)
    if init is not None:
        return _hands_on(init)
    if node.parent is not None and node.parent.type == "decorated_definition":
        return True
    superclasses = node.child_by_field_name("superclasses")
    return any(
        _text(base) != "object"
        for base in (superclasses.named_children if superclasses else ())
        if base.type != "comment"
    )


def scan(file, tree, types, fields):
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in {"assignment", "augmented_assignment"}:
            right = node.child_by_field_name("right")
            valued = node.type == "augmented_assignment" or (
                right is not None and right.type != "none"
            )
            for name, on_object in _targets(node.child_by_field_name("left")):
                text = _text(name)
                if (on_object or _in_class_body(node)) and (
                    valued or not text.startswith("_")
                ):
                    fields.add(text)
        elif node.type in {"for_statement", "for_in_clause"}:
            for name, on_object in _targets(node.child_by_field_name("left")):
                if on_object:
                    fields.add(_text(name))
        elif node.type == "class_definition":
            name = node.child_by_field_name("name")
            if name is not None and _given_init(node):
                types.add(_text(name))
        elif node.type == "call":
            _call(node, types, fields)
        elif node.type == "attribute":
            name = node.child_by_field_name("attribute")
            if name is not None and _text(name) == "__dict__" and not _read(node):
                types.add(ANY)
        elif (
            node.type == "identifier"
            and _text(node) == "vars"
            and node.parent is not None
            and node.parent.type == "call"
            and node.parent.child_by_field_name("function") == node
            and not _read(node.parent)
        ):
            types.add(ANY)
        stack.extend(node.children)


def file_names(tree):
    """``[(kind, text, line, column)]``: the text of each string literal
    written in full (no interpolation or escape), kind ``"path"`` (line
    1-based, column 0-based). Docstrings are no file names."""
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "string":
            parent = node.parent
            parts = [
                c for c in node.children if c.type not in ("string_start", "string_end")
            ]
            docstring = parent is not None and parent.type == "expression_statement"
            if not docstring and all(c.type == "string_content" for c in parts):
                row, column = node.start_point
                text = "".join(_text(c) for c in parts)
                found.append(("path", text, row + 1, column))
            continue
        stack.extend(node.children)
    return found
