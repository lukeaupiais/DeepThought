"""Where a JavaScript/TypeScript route handler reads its request body and
sends its reply body.

A handler registered on a router library is given the library's reply
object as one of its parameters, and sends the body through it: Express's
``res.json(body)`` / ``res.send(body)`` (also after ``res.status(201)``),
Hono's ``c.json(body, 200)``, koa-router's ``ctx.body = body``. The spans
of those values are the route's response payloads, which the TypeScript
compiler types (CARRIES). Which parameter holds the reply object, and how
it sends a body, is the library's API: its framework plugin contributes it
(``SCRIPT_REPLY_OBJECTS``), read for the router library the route reader
resolved the registration to.

The handler is given the request object the same way, and reads the body
from it: Express's ``req.body``, koa's ``ctx.request.body``, Hono's
``c.req.valid("json")`` (``SCRIPT_REQUEST_BODIES``). Those expressions are
the route's request payloads.
"""

from ..contributions import script_reply_objects, script_request_bodies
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


def _member_chain(node, content):
    """(receiver name node, (member, ...)) of ``a.b.c``, else None."""
    members = []
    while node is not None and node.type == "member_expression":
        members.append(text(node.child_by_field_name("property"), content))
        node = node.child_by_field_name("object")
    if node is None or node.type != "identifier":
        return None
    return node, tuple(reversed(members))


def _string_argument(arguments, content):
    given = [c for c in arguments.named_children if c.type != "comment"]
    if len(given) != 1 or given[0].type != "string":
        return None
    return text(given[0], content)[1:-1]


def request_payloads(handler, framework, content):
    """(("request", start byte, end byte, None), ...) of the expressions an
    inline handler reads its request body with from the request object its
    router library gives it."""
    if handler is None or handler.type not in _FUNCTIONS:
        return ()
    names = _parameter_names(handler, content)
    found = []
    for body in script_request_bodies().get(framework, ()):
        if body.parameter >= len(names) or names[body.parameter] is None:
            continue
        name = names[body.parameter]
        stack = [handler.child_by_field_name("body")]
        while stack:
            node = stack.pop()
            if node is None:
                continue
            if node.type in _FUNCTIONS and name in _parameter_names(node, content):
                continue  # another function's parameter of the same name
            if body.argument is None and node.type == "member_expression":
                chain = _member_chain(node, content)
                if chain and text(chain[0], content) == name and chain[1] == body.path:
                    found.append(("request", node.start_byte, node.end_byte, None))
                    continue
            if body.argument is not None and node.type == "call_expression":
                chain = _member_chain(node.child_by_field_name("function"), content)
                arguments = node.child_by_field_name("arguments")
                if (
                    chain
                    and text(chain[0], content) == name
                    and chain[1] == body.path
                    and arguments is not None
                    and _string_argument(arguments, content) == body.argument
                ):
                    found.append(("request", node.start_byte, node.end_byte, None))
                    continue
            stack.extend(node.named_children)
    return tuple(sorted(set(found), key=lambda f: f[1]))
