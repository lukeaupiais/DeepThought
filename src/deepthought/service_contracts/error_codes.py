"""Typed error codes that JavaScript and TypeScript code raises and that
other code reacts to.

A server raises a failure mode by constructing an error with a code
constant, ``throw new ApplicationError(ErrorCodes.NOT_FOUND, "...")``: a
``new`` of a class whose name ends in ``Error`` or ``Exception`` whose first
argument is a member ``Owner.CODE`` of a capitalized object (an enum or a
constant object), or whose later argument is a member of an object named
``Code`` or ``*Codes`` (``new ConnectError(message, Code.NotFound)``). A client reacts to it by comparing an error's ``code``
with the same constant, ``err.code === ErrorCodes.NOT_FOUND`` (also ``==``,
``!==``, ``!=``, either side, ``err?.code``), or by a ``case
ErrorCodes.NOT_FOUND:`` of a ``switch`` on a ``.code``.

The code is the constant, ``ErrorCodes.NOT_FOUND``: the descriptor of the
SCIP symbol the index records at the member when one covers the file (so an
alias or a re-export still names the declaration), else the text written.
A raise and a reaction meet at that code, so a change to what raises a
failure mode reaches the code, in another package or service, that handles
it.
"""

from dataclasses import dataclass
import re

from .messaging import _walk

_CODE = re.compile(r"[A-Z][A-Z0-9_]*|[A-Z][A-Za-z0-9]*")
_OWNER = re.compile(r"[A-Z][A-Za-z0-9_]*")
_CODES_OWNER = re.compile(r"Codes?\.")
_ERROR_CLASS = re.compile(r"\w*(Error|Exception)")
_COMPARISON = {b"===", b"==", b"!==", b"!="}


@dataclass(frozen=True)
class ErrorCodeSite:
    file: str
    line: int  # 1-based
    column: int  # UTF-8 byte column of the code's member name
    role: str  # raise | catch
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
    if not _OWNER.fullmatch(owner_text) or not _CODE.fullmatch(member_text):
        return None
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
            constructor = node.child_by_field_name("constructor")
            arguments = node.child_by_field_name("arguments")
            if (
                constructor is None
                or arguments is None
                or not arguments.named_children
                or not _ERROR_CLASS.fullmatch(
                    _text(content, constructor).decode("utf-8", "replace")
                )
            ):
                continue
            code = _code(content, arguments.named_children[0])
            if code is None:
                # A later argument whose owner is named a code
                # (new ConnectError(message, Code.NotFound)).
                for argument in arguments.named_children[1:]:
                    code = _code(content, argument)
                    if code is not None and _CODES_OWNER.search(code[0]):
                        break
                    code = None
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
    """(code, resolved): the code the index's symbol at the site names, or
    the written one when no index covers the file or names no member."""
    symbols = indexed.symbols(site.file, site.line, site.column) if indexed else None
    for symbol in symbols or ():
        match = _DESCRIPTOR.search(symbol)
        if match and not symbol.startswith("local "):
            return f"{match.group(1)}.{match.group(2)}", True
    return site.code, False
