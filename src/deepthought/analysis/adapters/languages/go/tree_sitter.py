"""Go contributions to the tree-sitter tool: where Go code writes a struct
field without naming it.

A field's writes are the assignments and keyed composite literals that name
it, which the index records. Two forms write one without naming it:

- a positional composite literal (``T{a, b}``, or an element of a slice or
  map literal whose type is elided) sets every field of its struct type;
- an address taken of the field (``&x.f``) lets any code write it;
- a type defined from another (``type T U``) lets a conversion copy every
  field from one to the other;
- code outside the repository writes an exported field of a package other
  modules may import (any package but ``main`` and those under an
  ``internal`` directory).

``scan`` finds them, by name: the struct type names written
positionally, the field names whose address is taken and the exported
field names of importable packages. Matching by name
over-approximates (two types of one name both count), so a field outside
these is one whose every write the index has.
"""

from __future__ import annotations


def _text(node):
    return node.text.decode("utf-8", "replace")


def _type_name(node):
    """The name of the struct type a composite literal's type names, or
    None: ``T``, ``pkg.T``, ``T[int]``."""
    if node is None:
        return None
    if node.type == "type_identifier":
        return _text(node)
    if node.type == "qualified_type":
        name = node.child_by_field_name("name")
        return _text(name) if name is not None else None
    if node.type == "generic_type":
        return _type_name(node.child_by_field_name("type"))
    if node.type == "pointer_type":
        return _type_name(node.named_children[0] if node.named_children else None)
    return None


def _element_type(node):
    """The type of the elements of a slice, array or map literal's type."""
    if node is None:
        return None
    if node.type in {"slice_type", "array_type", "implicit_length_array_type"}:
        return node.child_by_field_name("element")
    if node.type == "map_type":
        return node.child_by_field_name("value")
    return None


def _literal(value, kind, types):
    """Record a literal_value of type ``kind`` (a type node, or None when
    unknown) and the elided literals in it."""
    elements = [c for c in value.named_children if c.type == "literal_element"]
    keyed = [c for c in value.named_children if c.type == "keyed_element"]
    if elements and not keyed:
        name = _type_name(kind)
        if name is not None:
            types.add(name)
    inner = _element_type(kind)
    for child in elements + [k.named_children[-1] for k in keyed if k.named_children]:
        for part in child.named_children:
            if part.type == "literal_value":
                _literal(part, inner, types)


def _importable(file, root):
    """Whether other modules may import the package of ``file``."""
    if "internal" in file.split("/")[:-1]:
        return False
    for child in root.named_children:
        if child.type == "package_clause":
            name = child.named_children[0] if child.named_children else None
            return name is None or _text(name) != "main"
    return True


def scan(file, tree, types, fields):
    importable = _importable(file, tree.root_node)
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "field_declaration" and importable:
            for name in node.children_by_field_name("name"):
                if _text(name)[:1].isupper():
                    fields.add(_text(name))
        if node.type == "type_spec":
            # ``type T U``: a conversion between T and U copies every field.
            named = _type_name(node.child_by_field_name("type"))
            if named is not None:
                types.add(named)
                name = node.child_by_field_name("name")
                if name is not None:
                    types.add(_text(name))
        elif node.type == "composite_literal":
            value = node.child_by_field_name("body")
            if value is not None:
                _literal(value, node.child_by_field_name("type"), types)
        elif (
            node.type == "unary_expression"
            and node.child_by_field_name("operator") is not None
            and _text(node.child_by_field_name("operator")) == "&"
        ):
            operand = node.child_by_field_name("operand")
            if operand is not None and operand.type == "selector_expression":
                field = operand.child_by_field_name("field")
                if field is not None:
                    fields.add(_text(field))
        stack.extend(node.children)


def file_names(tree):
    """``[(kind, text, line, column)]``: the text of each string literal
    written in full (``"..."`` without escapes, or a raw string), kind
    ``"path"``, and each pattern of a ``//go:embed`` directive, kind
    ``"pattern"``, placed on the declaration it embeds into (line 1-based,
    column 0-based). Import paths and struct tags are no file names."""
    found = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in ("import_spec", "field_declaration"):
            continue
        if node.type == "interpreted_string_literal":
            if not any(c.type == "escape_sequence" for c in node.children):
                text = _text(node)[1:-1]
                row, column = node.start_point
                found.append(("path", text, row + 1, column))
            continue
        if node.type == "raw_string_literal":
            row, column = node.start_point
            found.append(("path", _text(node)[1:-1], row + 1, column))
            continue
        if node.type == "comment" and _text(node).startswith("//go:embed "):
            target = node.next_named_sibling
            row, column = (target or node).start_point
            for pattern in _text(node)[len("//go:embed ") :].split():
                found.append(("pattern", pattern.strip('"`'), row + 1, column))
            continue
        stack.extend(node.children)
    return found
