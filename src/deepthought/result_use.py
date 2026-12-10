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


# What makes a declaration a check: it can stop the code that calls it, or
# that code decides on its answer. Read from the syntax tree, the same in
# every grammar: the node kinds below are the statements that end a call
# with a failure, and the conditions a caller branches on.
_STOPS = frozenset({"raise_statement", "throw_statement", "assert_statement"})
_CONDITION_OWNERS = frozenset({"assert_statement"})
_TESTS_THROUGH = frozenset(
    {
        "not_operator",
        "unary_expression",
        "boolean_operator",
        "binary_expression",
        "comparison_operator",
        "parenthesized_expression",
        "await",
        "await_expression",
        "non_null_expression",
        "as_expression",
        "type_assertion",
    }
)
_HOLDS = {
    "assignment": "left",
    "assignment_statement": "left",
    "short_var_declaration": "left",
    "variable_declarator": "name",
    "assignment_expression": "left",
    "var_spec": "name",
}


def _tree(path, source_code):
    suffix = "." + path.rpartition(".")[2] if "." in (path or "") else ""
    language = LANGUAGE_SUFFIXES.get(suffix)
    parser = _parser(language, suffix) if language else None
    if parser is None or not source_code:
        return None, None
    from .syntax import parse_source

    content = source_code.encode()
    return parse_source(parser, language, suffix, content), content


def _walk_nodes(node):
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(node.children)


def stops_its_caller(path, source_code):
    """Whether a declaration's own code can end the call with a failure:
    it raises, throws, asserts or panics, or (where the language returns
    failures as values) one of its results is the language's error type.
    ``None`` when the language has no grammar."""
    tree, content = _tree(path, source_code)
    if tree is None:
        return None
    for node in _walk_nodes(tree.root_node):
        if node.type in _STOPS:
            return True
        if node.type == "call_expression":
            callee = node.child_by_field_name("function")
            if callee is not None and content[callee.start_byte : callee.end_byte] == (
                b"panic"
            ):
                return True
        if node.type in ("function_declaration", "method_declaration"):
            result = node.child_by_field_name("result")
            if result is not None and any(
                n.type == "type_identifier"
                and content[n.start_byte : n.end_byte] == b"error"
                for n in _walk_nodes(result)
            ):
                return True
    return False


def _in_condition(node):
    """Whether ``node`` (a call, or a name holding its value) decides a
    branch: it is, or is inside an expression that is, the condition of an
    if, a loop or a conditional expression, or an assertion."""
    child, parent = node, node.parent
    while parent is not None:
        if parent.child_by_field_name("condition") == child:
            return True
        if parent.type in _CONDITION_OWNERS:
            return True
        if parent.type in ("conditional_expression",) and (
            len(parent.named_children) > 1 and parent.named_children[1] == child
        ):
            return True
        if parent.type not in _TESTS_THROUGH:
            return False
        child, parent = parent, parent.parent
    return False


def tests_result(path, source_code, start_line, lines, names):
    """Whether the calls to any of ``names`` on ``lines`` (1-based file
    lines) of a declaration whose text is ``source_code`` starting at
    ``start_line`` decide a branch with their result: the call is in a
    condition (an if, a loop, a conditional expression, an assertion,
    through negation, comparison or boolean operators), or the names it
    is assigned to are. ``None`` when the language has no grammar."""
    if start_line is None or not lines or not names:
        return None
    tree, content = _tree(path, source_code)
    if tree is None:
        return None
    offsets = [0]
    for text in content.split(b"\n"):
        offsets.append(offsets[-1] + len(text) + 1)
    held = set()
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
                if node is None:
                    continue
                callee = node.child_by_field_name("function")
                if callee is None or not (callee.start_byte <= start < callee.end_byte):
                    continue
                if _in_condition(node):
                    return True
                # Held in names: a condition on any of them later decides
                # on the result (``ok = check(...)``, ``err := check(...)``).
                up = node.parent
                while up is not None and up.type in _TESTS_THROUGH | {
                    "expression_list"
                }:
                    up = up.parent
                field = _HOLDS.get(up.type) if up is not None else None
                left = up.child_by_field_name(field) if field else None
                if left is not None:
                    held |= {
                        content[n.start_byte : n.end_byte]
                        for n in _walk_nodes(left)
                        if n.type == "identifier"
                        and content[n.start_byte : n.end_byte] != b"_"
                    }
    if not held:
        return False
    return any(
        n.type == "identifier"
        and content[n.start_byte : n.end_byte] in held
        and _in_condition(n)
        for n in _walk_nodes(tree.root_node)
    )
