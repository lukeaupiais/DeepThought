"""The names TypeScript and JavaScript object fields travel under in JSON:
the property's own name, as JSON.stringify writes an object's own
enumerable properties and JSON.parse reads them back
(https://tc39.es/ecma262/#sec-json.stringify). The fields of an
interface, a class (its instance fields and constructor parameter
properties; not static or #private ones), an object type alias, or the
object type literals of an alias's intersection or union. A
type keyed only by HTTP status codes holds one reply document per status;
its 2xx entries are the body.

A function that builds a type's object from the keys of a document it is
given, or a document from a type's fields, decides the names those
fields travel under where it is called on the document (``mappers``)."""

from collections import defaultdict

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


_FUNCTIONS = ("function_declaration", "arrow_function", "method_definition")


def mappers(tree, content, resolve):
    """[(name, line, start byte, end byte, returns, takes, pairs)] of each
    function of the file that returns an object literal whose properties
    are read from one of its parameters, each property from a single key
    (``return {workingTime: json['working_time']}``): its name and the line
    of the name, its span, the declarations of the repository its written
    return type names and those the written type of the parameter read
    names, each as (file, line), and the pairs (property written, key
    read). Read from a document into the type it returns, the key is the
    name a field of that type travels under; written from the type the
    parameter takes into a document, the property is. Where properties
    are read from several parameters, the one most are read from is the
    document. A method called on a parameter (``json.slice()``) is not a
    key read. A function returning a call it hands a parameter to
    (``return ItemFromJSONTyped(json, false)``) is listed with no pairs:
    the document goes on through it. ``resolve(node)``: as
    ``WireNames.declare`` has it."""
    found, stack = [], [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type not in _FUNCTIONS:
            continue
        name = _function_name(node)
        parameters = node.child_by_field_name("parameters")
        if name is None or parameters is None:
            continue
        own = {}
        for parameter in parameters.named_children:
            pattern = parameter.child_by_field_name("pattern")
            if pattern is not None and pattern.type == "identifier":
                own[pattern.text.decode(errors="replace")] = parameter
        read = _read_pairs(node, own, content)
        if read:
            counts = defaultdict(int)
            for _, _, parameter in read:
                counts[parameter] += 1
            document = max(counts, key=lambda p: (counts[p], -list(own).index(p)))
        else:
            document = _handed_on(node, own)
            if document is None:
                continue
        pairs = tuple(
            dict.fromkeys((w, k) for w, k, parameter in read if parameter == document)
        )
        found.append(
            (
                name.text.decode(errors="replace"),
                name.start_point[0] + 1,
                node.start_byte,
                node.end_byte,
                _named_types(node.child_by_field_name("return_type"), resolve),
                _named_types(own[document].child_by_field_name("type"), resolve),
                pairs,
            )
        )
    return found


def _function_name(node):
    if node.type != "arrow_function":
        return node.child_by_field_name("name")
    holder = node.parent
    while holder is not None and holder.type == "parenthesized_expression":
        holder = holder.parent
    if holder is not None and holder.type == "variable_declarator":
        return holder.child_by_field_name("name")
    return None


_WRAPPED = ("parenthesized_expression", "as_expression", "satisfies_expression")


def _returned_objects(function):
    """The object literals ``function`` itself returns (not those of the
    functions inside it)."""
    return [value for value in _returned(function) if value.type == "object"]


def _handed_on(function, own):
    """The first parameter of ``own`` that a call ``function`` returns is
    given (``return ItemFromJSONTyped(json, false)``), or None."""
    for value in _returned(function):
        while value.type == "await_expression" and value.named_children:
            value = value.named_children[0]
        arguments = (
            value.child_by_field_name("arguments")
            if value.type == "call_expression"
            else None
        )
        for argument in [] if arguments is None else arguments.named_children:
            name = argument.text.decode(errors="replace")
            if argument.type == "identifier" and name in own:
                return name
    return None


def _returned(function):
    """The values ``function`` itself returns, without parentheses and
    casts."""
    body = function.child_by_field_name("body")
    if body is None:
        return []
    if body.type != "statement_block":
        returned = [body]
    else:
        returned, stack = [], list(body.named_children)
        while stack:
            node = stack.pop()
            if node.type in _FUNCTIONS or node.type in (
                "function_expression",
                "class_declaration",
                "class",
            ):
                continue
            if node.type == "return_statement":
                returned.extend(node.named_children[:1])
            else:
                stack.extend(node.named_children)
    values = []
    for value in returned:
        while value.type in _WRAPPED and value.named_children:
            value = value.named_children[0]
        values.append(value)
    return values


def _read_pairs(function, own, content):
    """[(property, key read, parameter)] of the object literals
    ``function`` returns, each property read from one key of one of its
    parameters."""
    pairs = []
    for literal in _returned_objects(function):
        for entry in literal.named_children:
            if entry.type != "pair":
                continue
            written = _name(entry.child_by_field_name("key"), content)
            value = entry.child_by_field_name("value")
            keys = set() if value is None else _keys_read(value, own, content)
            if written and len(keys) == 1 and None not in {k for k, _ in keys}:
                pairs.append((written, *keys.pop()))
    return pairs


def _keys_read(value, own, content):
    """{(key, parameter)} of the keys of the parameters ``own`` that
    ``value`` reads (``json['k']``, ``json.k``)."""
    keys, stack = set(), [value]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type == "subscript_expression":
            holder = node.child_by_field_name("object")
            key = node.child_by_field_name("index")
            if key is not None and key.type == "string":
                key = _name(key, content)
            else:
                key = None
        elif node.type == "member_expression":
            if (
                node.parent is not None
                and node.parent.type == "call_expression"
                and node.parent.child_by_field_name("function") == node
            ):
                continue
            holder = node.child_by_field_name("object")
            key = _name(node.child_by_field_name("property"), content)
        else:
            continue
        if (
            holder is not None
            and holder.type == "identifier"
            and holder.text.decode(errors="replace") in own
        ):
            keys.add((key, holder.text.decode(errors="replace")))
    return keys


def _named_types(annotation, resolve):
    """{(file, line)} of the repository's declarations the type names in
    ``annotation`` stand for."""
    found, stack = set(), [] if annotation is None else [annotation]
    while stack:
        node = stack.pop()
        if node.type == "type_identifier":
            found.update((file, line) for file, _, _, line, _ in resolve(node))
        stack.extend(node.named_children)
    return frozenset(found)


WIRE_NAMES = WireNames(members, mappers=mappers)
