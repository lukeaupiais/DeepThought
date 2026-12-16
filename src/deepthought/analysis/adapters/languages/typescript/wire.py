"""The names TypeScript and JavaScript object fields travel under in JSON:
the property's own name, as JSON.stringify writes an object's own
enumerable properties and JSON.parse reads them back
(https://tc39.es/ecma262/#sec-json.stringify). The fields of an
interface, a class (its instance fields and constructor parameter
properties; not static or #private ones), an object type alias, or the
object type literals of an alias's intersection or union. A
type keyed only by HTTP status codes holds one reply document per status;
its 2xx entries are the body."""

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


def _status_map(body, content):
    """The body entries of a type keyed only by HTTP status codes, as
    clients generated from an OpenAPI document type a call's replies
    (``{200: Item; 404: unknown}``): each reply is a document of its own,
    and the success (2xx) entries hold the body a caller gets, so their
    fields are the holder's. None for any other type."""
    entries = [
        m for m in ([] if body is None else body.named_children) if m.type != "comment"
    ]
    codes = []
    for member in entries:
        name = member.child_by_field_name("name")
        if member.type != "property_signature" or name is None:
            return None
        text = content[name.start_byte : name.end_byte].decode(errors="replace")
        text = text.strip("'\"")
        if not (text.isdigit() and len(text) == 3 and "1" <= text[0] <= "5"):
            return None
        codes.append((text, member.start_point[0] + 1))
    if not codes:
        return None
    return [(code, at, None) for code, at in codes if code[0] == "2"]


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
    statuses = _status_map(body, content)
    if statuses is not None:
        return statuses
    if body is not None and body.type in _COMBINED:
        return _literal_parts(body, content)
    return _members_of(body, content)


# An alias's type made of parts (``Base & { name: string }``, a union of
# object types): the members of its object type literals are its own.
_COMBINED = ("intersection_type", "union_type", "parenthesized_type")


def _literal_parts(body, content):
    """The members of the object type literals among ``body``'s parts; a
    name written in more than one of them is left out, as the indexer's
    symbols leave it (``literal_members``). Named parts are not read."""
    found, stack = [], [body]
    while stack:
        node = stack.pop()
        if node.type in _COMBINED:
            stack.extend(reversed(node.named_children))
        elif node.type == "object_type":
            found.extend(_members_of(node, content))
    names = [name for _, _, name in found]
    return [m for m in found if names.count(m[2]) == 1]


def _members_of(body, content):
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
