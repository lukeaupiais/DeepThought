"""Where a JavaScript/TypeScript route handler sends its reply body.

A handler registered on a router library is given the library's reply
object as one of its parameters, and sends the body through it: Express's
``res.json(body)`` / ``res.send(body)`` (also after ``res.status(201)``),
Hono's ``c.json(body, 200)``, koa-router's ``ctx.body = body``. The spans
of those values are the route's response payloads, which the TypeScript
compiler types (CARRIES). Which parameter holds the reply object, and how
it sends a body, is the library's API: its framework plugin contributes it
(``SCRIPT_REPLY_OBJECTS``), read for the router library the route reader
resolved the registration to.
"""

from ..contributions import script_reply_objects
from ..values.folding import text

_FUNCTIONS = ("arrow_function", "function_expression", "function")


def _parameter_names(function, content):
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        # A single parameter without parentheses: ``c => c.json(x)``.
        single = function.child_by_field_name("parameter")
        return [text(single, content)] if single is not None else []
    names = []
    for item in parameters.named_children:
        if item.type == "comment":
            continue
        pattern = (
            item.child_by_field_name("pattern")
            if item.type
            in (
                "required_parameter",
                "optional_parameter",
            )
            else item
        )
        names.append(
            text(pattern, content)
            if pattern is not None and pattern.type == "identifier"
            else None
        )
    return names


def _receiver(node):
    """The name a member call chain starts from: ``res`` of
    ``res.status(201).json``'s object."""
    while node is not None:
        if node.type == "identifier":
            return node
        if node.type == "call_expression":
            node = node.child_by_field_name("function")
        elif node.type == "member_expression":
            node = node.child_by_field_name("object")
        elif node.type in ("parenthesized_expression", "non_null_expression"):
            node = next((c for c in node.named_children if c.type != "comment"), None)
        else:
            return None
    return None


def reply_payloads(handler, framework, content):
    """(("response", start byte, end byte, None), ...) of the values an
    inline handler (a function or arrow argument) sends as its reply body
    through the reply object its router library gives it."""
    if handler is None or handler.type not in _FUNCTIONS:
        return ()
    reply = script_reply_objects().get(framework)
    if reply is None:
        return ()
    position, methods, property_name = reply.parameter, reply.methods, reply.property
    names = _parameter_names(handler, content)
    if position >= len(names) or names[position] is None:
        return ()
    name = names[position]
    found = []
    stack = [handler.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if node.type in _FUNCTIONS and name in _parameter_names(node, content):
            continue  # another function's parameter of the same name
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if (
                function is not None
                and function.type == "member_expression"
                and text(function.child_by_field_name("property"), content) in methods
                and arguments is not None
            ):
                receiver = _receiver(function.child_by_field_name("object"))
                given = [c for c in arguments.named_children if c.type != "comment"]
                if receiver is not None and text(receiver, content) == name and given:
                    found.append(
                        ("response", given[0].start_byte, given[0].end_byte, None)
                    )
        elif node.type == "assignment_expression" and property_name is not None:
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if (
                left is not None
                and right is not None
                and left.type == "member_expression"
                and text(left.child_by_field_name("property"), content) == property_name
            ):
                owner = left.child_by_field_name("object")
                if (
                    owner is not None
                    and owner.type == "identifier"
                    and (text(owner, content) == name)
                ):
                    found.append(("response", right.start_byte, right.end_byte, None))
        stack.extend(node.named_children)
    return tuple(sorted(set(found), key=lambda f: f[1]))
