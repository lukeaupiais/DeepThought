"""The names Go struct fields travel under in JSON, as encoding/json
documents them (https://pkg.go.dev/encoding/json#Marshal): the name in the
field's ``json`` struct tag, else the field's own; a field tagged ``-`` and
an unexported field are never sent; an embedded struct without a tag name
has its fields flattened into the holder. Decoding matches names
case-insensitively."""

import ast

from deepthought.analysis.tools.service_contracts.contributions import WireNames


def struct_tag(tag, key):
    """The value of ``key`` in a struct tag, as reflect.StructTag.Lookup
    reads it (``key:"value"`` pairs separated by spaces), or None."""
    i = 0
    while i < len(tag):
        while i < len(tag) and tag[i] == " ":
            i += 1
        start = i
        while i < len(tag) and tag[i] > " " and tag[i] not in ':"\x7f':
            i += 1
        if i == start or i + 1 >= len(tag) or tag[i] != ":" or tag[i + 1] != '"':
            return None
        name = tag[start:i]
        i += 1
        start = i
        i += 1
        while i < len(tag) and tag[i] != '"':
            i += 2 if tag[i] == "\\" else 1
        if i >= len(tag):
            return None
        quoted = tag[start : i + 1]
        i += 1
        if name == key:
            try:
                return ast.literal_eval(quoted)
            except (SyntaxError, ValueError):
                return None
    return None


def _json_name(tag, member, embedded):
    """(name, flattened) of a struct field by its tag, or None when it is
    never sent."""
    value = None if tag is None else struct_tag(tag, "json")
    if value == "-":
        return None
    name = None if value is None else value.split(",", 1)[0]
    if name:
        return name, False
    if embedded:
        return None, True
    if not member[:1].isupper():
        return None
    return member, False


def _type_spec(node, line):
    """The type_spec whose name is on ``line`` (0-based)."""
    stack = [node]
    while stack:
        node = stack.pop()
        if node.type == "type_spec":
            name = node.child_by_field_name("name")
            if name is not None and name.start_point[0] == line:
                return node
        stack.extend(reversed(node.named_children))
    return None


def members(tree, content, line, sending):
    """[(member, line, name)] of the struct type named on ``line``."""
    spec = _type_spec(tree.root_node, line - 1)
    struct = None if spec is None else spec.child_by_field_name("type")
    if struct is None or struct.type != "struct_type":
        return []
    body = next(
        (c for c in struct.named_children if c.type == "field_declaration_list"),
        None,
    )
    found = []
    for field in [] if body is None else body.named_children:
        if field.type != "field_declaration":
            continue
        tag_node = field.child_by_field_name("tag")
        tag = None
        if tag_node is not None:
            tag = content[tag_node.start_byte + 1 : tag_node.end_byte - 1].decode(
                errors="replace"
            )
        names = [
            content[c.start_byte : c.end_byte].decode(errors="replace")
            for c in field.children_by_field_name("name")
        ]
        at = field.start_point[0] + 1
        if not names:
            # Embedded: the field is named by its type's name.
            kind = field.child_by_field_name("type")
            text = (
                ""
                if kind is None
                else content[kind.start_byte : kind.end_byte].decode(errors="replace")
            )
            member = text.lstrip("*").split("[", 1)[0].rsplit(".", 1)[-1]
            travels = _json_name(tag, member, True)
            if travels is not None:
                name, flattened = travels
                found.append((None if flattened else member, at, name))
            continue
        for member in names:
            travels = _json_name(tag, member, False)
            if travels is not None:
                found.append((member, at, travels[0]))
    return found


WIRE_NAMES = WireNames(members, fold_case=True)
