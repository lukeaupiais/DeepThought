"""Error codes that JavaScript and TypeScript code raises and that other
code reacts to.

A client reacts to a failure mode by comparing an error's ``code`` (the
property Node and the web platform give errors) with a declared constant,
``err.code === ErrorCodes.NOT_FOUND`` (also ``==``, ``!==``, ``!=``, either
side, ``err?.code``), or by a ``case ErrorCodes.NOT_FOUND:`` of a ``switch``
on a ``.code``. A server raises it by passing the same constant to a
``new`` expression, ``throw new ApplicationError(ErrorCodes.NOT_FOUND)``.

The code is the declaration the SCIP index records at the member, so an
alias or a re-export still names it; a site no index resolves is dropped.
A ``new`` counts as a raise only for a constant some code compares an
error's code with. No class, object or member name is read.
"""

from dataclasses import dataclass
import re

from .brokers.messaging import _walk

_COMPARISON = {b"===", b"==", b"!==", b"!="}


@dataclass(frozen=True)
class ErrorCodeSite:
    file: str
    line: int  # 1-based
    column: int  # UTF-8 byte column of the code's member name
    role: str  # raise (a new expression's argument) | catch
    code: str  # Owner.CODE as written


def _text(content, node):
    return content[node.start_byte : node.end_byte]


def _code(content, node):
    """``Owner.CODE`` and the member name node, when ``node`` is one."""
    while node is not None and node.type in ("parenthesized_expression",):
        node = node.named_children[0] if node.named_children else None
    if node is None or node.type != "member_expression":
        return None
    owner = node.child_by_field_name("object")
    member = node.child_by_field_name("property")
    if owner is None or member is None or owner.type != "identifier":
        return None
    owner_text = _text(content, owner).decode("utf-8", "replace")
    member_text = _text(content, member).decode("utf-8", "replace")
    return f"{owner_text}.{member_text}", member


def _is_code_read(content, node):
    """``x.code`` or ``x?.code``."""
    if node is None or node.type != "member_expression":
        return False
    member = node.child_by_field_name("property")
    return member is not None and _text(content, member) == b"code"


def sites(tree, content, file):
    """The ErrorCodeSites of one JavaScript or TypeScript file."""
    found = []

    def add(role, code):
        text, member = code
        found.append(
            ErrorCodeSite(
                file, member.start_point[0] + 1, member.start_point[1], role, text
            )
        )

    for node in _walk(tree.root_node):
        if node.type == "new_expression":
            arguments = node.child_by_field_name("arguments")
            for argument in arguments.named_children if arguments is not None else ():
                code = _code(content, argument)
                if code is not None:
                    add("raise", code)
        elif node.type == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is None or _text(content, operator) not in _COMPARISON:
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            for read, other in ((left, right), (right, left)):
                if _is_code_read(content, read):
                    code = _code(content, other)
                    if code is not None:
                        add("catch", code)
                    break
        elif node.type == "switch_statement":
            value = node.child_by_field_name("value")
            while value is not None and value.type == "parenthesized_expression":
                value = value.named_children[0] if value.named_children else None
            if not _is_code_read(content, value):
                continue
            body = node.child_by_field_name("body")
            for case in body.named_children if body is not None else ():
                if case.type != "switch_case":
                    continue
                code = _code(content, case.child_by_field_name("value"))
                if code is not None:
                    add("catch", code)
    return found


# The descriptor of a SCIP symbol: "... lib/`error.ts`/ErrorCodes.NOT_FOUND."
_DESCRIPTOR = re.compile(r"/([A-Za-z_$][\w$]*)[.#]([A-Za-z_$][\w$]*)\.$")


def resolved_code(site, indexed):
    """The code the index's symbol at the site names, or None when no index
    covers the file or its symbol there is no member."""
    symbols = indexed.symbols(site.file, site.line, site.column) if indexed else None
    for symbol in symbols or ():
        match = _DESCRIPTOR.search(symbol)
        if match and not symbol.startswith("local "):
            return f"{match.group(1)}.{match.group(2)}"
    return None
