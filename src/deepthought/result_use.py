"""What a caller does with the result of a call: passes it on, uses it, or
ignores it.

A behaviour change reaches every caller, but a caller that returns the
call's result as it is only passes the change on (its own callers decide), a
caller that ignores the result is reached only through side effects, and a
caller that branches on it, transforms it or builds its own answer from it is
where behaviour really changes. This reads it from the caller's own syntax
tree (the tree-sitter grammars the analysis parses with), the same way in
every language: the call is found on its line by name, then the expression
around it is climbed through wrappers that keep the value as it is (await,
parentheses, a non-null or type assertion, a single-value expression list)
to the statement that holds it.
"""

from __future__ import annotations

import re

from .indexers import LANGUAGE_SUFFIXES
from .text_check import _parser

RETURNS = "returns"
USES = "uses"
IGNORES = "ignores"

# Nodes that keep a value as it is.
_KEEPS = frozenset(
    {
        "await",
        "await_expression",
        "parenthesized_expression",
        "non_null_expression",
        "as_expression",
        "satisfies_expression",
        "type_assertion",
    }
)
_RETURNS = frozenset({"return_statement"})
_STATEMENTS = frozenset({"expression_statement"})
_ASSIGNMENTS = frozenset(
    {
        "assignment",
        "assignment_statement",
        "short_var_declaration",
        "assignment_expression",
    }
)


def _is_call(node):
    return "call" in node.type and "statement" not in node.type


def _blank(node, content):
    """An assignment's left side that only discards (``_`` or ``_, _``)."""
    names = re.findall(rb"[\w$]+", content[node.start_byte : node.end_byte])
    return bool(names) and all(n == b"_" for n in names)


def _use(call, content):
    node = call
    while node.parent is not None:
        parent = node.parent
        if parent.type in _KEEPS:
            node = parent
            continue
        if parent.type == "expression_list" and parent.named_child_count == 1:
            node = parent
            continue
        if parent.type in _RETURNS:
            return RETURNS
        if (
            parent.type == "arrow_function"
            and parent.child_by_field_name("body") == node
        ):
            return RETURNS
        if parent.type in _STATEMENTS:
            return IGNORES
        if parent.type in _ASSIGNMENTS:
            left = parent.child_by_field_name("left")
            if left is not None and left != node and _blank(left, content):
                return IGNORES
        return USES
    return USES


def result_use(path, source_code, start_line, lines, names):
    """``returns``, ``uses`` or ``ignores`` for the calls to any of
    ``names`` on ``lines`` (1-based file lines) of a declaration whose text
    is ``source_code`` starting at ``start_line``; ``None`` when the
    language has no grammar or no such call is found. Several calls: any use
    wins over passing on, which wins over ignoring."""
    if not source_code or start_line is None or not lines or not names:
        return None
    suffix = "." + path.rpartition(".")[2] if "." in (path or "") else ""
    language = LANGUAGE_SUFFIXES.get(suffix)
    parser = _parser(language, suffix) if language else None
    if parser is None:
        return None
    from .syntax import parse_source

    content = source_code.encode()
    tree = parse_source(parser, language, suffix, content)
    offsets = [0]
    for text in content.split(b"\n"):
        offsets.append(offsets[-1] + len(text) + 1)
    found = set()
    for line in lines:
        row = line - start_line
        if row < 0 or row >= len(offsets) - 1:
            continue
        text = content[offsets[row] : offsets[row + 1]]
        for name in names:
            word = name.encode()
            for m in re.finditer(
                rb"(?<![\w$])" + re.escape(word) + rb"(?![\w$])", text
            ):
                start = offsets[row] + m.start()
                node = tree.root_node.descendant_for_byte_range(
                    start, start + len(word)
                )
                while node is not None and not _is_call(node):
                    node = node.parent
                callee = node.child_by_field_name("function") if node else None
                # The name must be what is called, not an argument passed.
                if callee is not None and callee.start_byte <= start < callee.end_byte:
                    found.add(_use(node, content))
    for kind in (USES, RETURNS, IGNORES):
        if kind in found:
            return kind
    return None
