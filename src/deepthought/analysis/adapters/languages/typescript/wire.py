"""The names TypeScript and JavaScript object fields travel under in JSON:
the property's own name, as JSON.stringify writes an object's own
enumerable properties and JSON.parse reads them back
(https://tc39.es/ecma262/#sec-json.stringify). The fields of an
interface, a class (its instance fields and constructor parameter
properties; not static or #private ones) or an object type alias."""

from deepthought.analysis.tools.service_contracts.contributions import WireNames

_TYPES = ("interface_declaration", "class_declaration", "type_alias_declaration")


def _declaration(node, line):
    stack = [node]
    while stack:
        node = stack.pop()
        if node.type in _TYPES:
            name = node.child_by_field_name("name")
            if name is not None and name.start_point[0] == line:
                return node
        stack.extend(reversed(node.named_children))
    return None


def _name(node, content):
    if node is None:
        return None
    if node.type == "property_identifier":
        return content[node.start_byte : node.end_byte].decode(errors="replace")
    if node.type == "string":
        return "".join(
            content[c.start_byte : c.end_byte].decode(errors="replace")
            for c in node.named_children
            if c.type == "string_fragment"
        )
    return None


def members(tree, content, line, sending):
    """[(member, line, name)] of the type named on ``line``."""
    declaration = _declaration(tree.root_node, line - 1)
    if declaration is None:
        return []
    body = (
        declaration.child_by_field_name("value")
        if declaration.type == "type_alias_declaration"
        else declaration.child_by_field_name("body")
    )
    found = []
    for member in [] if body is None else body.named_children:
        at = member.start_point[0] + 1
        if member.type == "property_signature":
            name = _name(member.child_by_field_name("name"), content)
        elif member.type == "public_field_definition":
            if any(c.type == "static" for c in member.children):
                continue
            name = _name(member.child_by_field_name("name"), content)
        elif member.type == "method_definition":
            if _name(member.child_by_field_name("name"), content) == "constructor":
                parameters = member.child_by_field_name("parameters")
                for p in [] if parameters is None else parameters.named_children:
                    if any(
                        c.type == "accessibility_modifier" or c.type == "readonly"
                        for c in p.children
                    ):
                        pattern = p.child_by_field_name("pattern")
                        if pattern is not None and pattern.type == "identifier":
                            text = content[pattern.start_byte : pattern.end_byte]
                            found.append(
                                (
                                    text.decode(errors="replace"),
                                    p.start_point[0] + 1,
                                    text.decode(errors="replace"),
                                )
                            )
            continue
        else:
            continue
        if name:
            found.append((name, at, name))
    return found


WIRE_NAMES = WireNames(members)
