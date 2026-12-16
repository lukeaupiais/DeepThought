"""The names Python class attributes travel under in a JSON document: the
attribute's own name, as the standard library's dataclasses.asdict and
the serializers built on annotated classes (pydantic, attrs, msgspec)
write them by default. The fields of a class are the attributes its body
annotates (https://docs.python.org/3/reference/simple_stmts.html#annotated-assignment-statements),
not ``ClassVar`` ones. A name a serializer renames a field to (an alias)
is not read: such a field is not linked."""

from deepthought.analysis.tools.service_contracts.contributions import WireNames


def _class(node, line):
    stack = [node]
    while stack:
        node = stack.pop()
        if node.type == "class_definition":
            name = node.child_by_field_name("name")
            if name is not None and name.start_point[0] == line:
                return node
        stack.extend(reversed(node.named_children))
    return None


def members(tree, content, line, sending):
    """[(member, line, name)] of the class named on ``line``."""
    node = _class(tree.root_node, line - 1)
    body = None if node is None else node.child_by_field_name("body")
    found = []
    for statement in [] if body is None else body.named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        left = assignment.child_by_field_name("left")
        annotation = assignment.child_by_field_name("type")
        if (
            assignment.type != "assignment"
            or left is None
            or annotation is None
            or left.type != "identifier"
        ):
            continue
        written = content[annotation.start_byte : annotation.end_byte].decode(
            errors="replace"
        )
        if written.split("[", 1)[0].rsplit(".", 1)[-1] == "ClassVar":
            continue
        name = content[left.start_byte : left.end_byte].decode(errors="replace")
        found.append((name, left.start_point[0] + 1, name))
    return found


WIRE_NAMES = WireNames(members)
