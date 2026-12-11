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


def _called_as(names):
    """The words a call to each of ``names`` writes at its call site: a
    method or member stored as ``Type.member`` is called through a value
    (``a.member(...)``, ``self.member(...)``), so its last part is looked
    for as well as the whole name."""
    out = []
    for name in names:
        for word in (name, name.rsplit(".", 1)[-1]):
            if word and word not in out:
                out.append(word)
    return out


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
        for name in _called_as(names):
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


_CATCHES = frozenset({"except_clause", "catch_clause"})
_IFS = frozenset({"if_statement", "elif_clause"})
_NOTHING = frozenset({b"None", b"nil", b"null", b"undefined"})
_NEGATIONS = frozenset({"not_operator", "unary_expression", "parenthesized_expression"})
_COMPARISONS = frozenset({"comparison_operator", "binary_expression"})


def _locals(tree, content):
    """Names a declaration assigns itself: what it looked up or built."""
    found = set()
    for node in _walk_nodes(tree.root_node):
        field = _HOLDS.get(node.type)
        left = node.child_by_field_name(field) if field else None
        if left is not None:
            found |= {
                content[n.start_byte : n.end_byte]
                for n in _walk_nodes(left)
                if n.type == "identifier"
            }
    return found


def _presence_test(condition, content, own):
    """Whether a condition only asks if a value the declaration got itself
    is there (``if not x``, ``if x is None``, ``if (!x)``, ``if x == nil``):
    a lookup that fails when nothing is found, not a decision about who
    may go on."""
    node = condition
    while node is not None and node.type in _NEGATIONS and node.named_child_count == 1:
        node = node.named_children[0]
    if node is not None and node.type in _COMPARISONS and node.named_child_count == 2:
        a, b = node.named_children
        if content[b.start_byte : b.end_byte] in _NOTHING:
            node = a
        elif content[a.start_byte : a.end_byte] in _NOTHING:
            node = b
    return (
        node is not None
        and node.type == "identifier"
        and content[node.start_byte : node.end_byte] in own
    )


def _stops(node, content):
    if node.type in _STOPS:
        return True
    if node.type == "call_expression":
        callee = node.child_by_field_name("function")
        return callee is not None and content[callee.start_byte : callee.end_byte] == (
            b"panic"
        )
    return False


def stops_its_caller(path, source_code):
    """Whether a declaration's own code decides that its caller may not go
    on: it raises, throws, panics or asserts on a condition, other than
    passing on a failure it caught or failing because a value it got
    itself is missing (``_presence_test``). An unconditional stop (not
    implemented) decides nothing. ``None`` when the language has no
    grammar."""
    tree, content = _tree(path, source_code)
    if tree is None:
        return None
    own = _locals(tree, content)
    for node in _walk_nodes(tree.root_node):
        if not _stops(node, content):
            continue
        if node.type == "assert_statement":
            test = node.named_children[0] if node.named_children else None
            if test is not None and not _presence_test(test, content, own):
                return True
            continue
        up = node.parent
        while up is not None and up.type not in _IFS | _CATCHES:
            up = up.parent
        if up is None or up.type in _CATCHES:
            continue
        condition = up.child_by_field_name("condition")
        if condition is not None and not _presence_test(condition, content, own):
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


_FUNCTIONS = frozenset(
    {
        "function_definition",
        "lambda",
        "func_literal",
        "function_declaration",
        "function_expression",
        "arrow_function",
        "method_definition",
    }
)


def _fails(block, content):
    """Whether ``block`` (a branch) stops its code with a failure: it
    raises, throws, panics or asserts, or returns a value other than
    nothing (``return nil, err``, ``return Forbidden()``; a bare ``return``
    or ``return None`` only ends early)."""
    stack = [block]
    while stack:
        node = stack.pop()
        if node is not block and node.type in _FUNCTIONS:
            continue
        if _stops(node, content):
            return True
        if node.type in _RETURNS:
            values = node.named_children
            while values and values[-1].type == "expression_list":
                values = values[-1].named_children
            if (
                values
                and content[values[-1].start_byte : values[-1].end_byte] not in _NOTHING
            ):
                return True
            continue
        stack.extend(node.named_children)
    return False


def _decides_failure(node, content):
    """Whether ``node`` decides a branch that fails (``_fails``): it is in
    an assertion, or in the condition of an if whose branches stop with a
    failure on one side."""
    child, parent = node, node.parent
    while parent is not None:
        if parent.type in _CONDITION_OWNERS:
            return True
        if parent.child_by_field_name("condition") == child:
            return any(
                branch is not None and _fails(branch, content)
                for branch in (
                    parent.child_by_field_name("consequence"),
                    parent.child_by_field_name("alternative"),
                )
            )
        if parent.type not in _TESTS_THROUGH:
            return False
        child, parent = parent, parent.parent
    return False


def tests_result(
    path, source_code, start_line, lines, names, *, failures=False, stops=False
):
    """Whether the calls to any of ``names`` on ``lines`` (1-based file
    lines) of a declaration whose text is ``source_code`` starting at
    ``start_line`` decide a branch with their result: the call is in a
    condition (an if, a loop, a conditional expression, an assertion,
    through negation, comparison or boolean operators), or the names it
    is assigned to are. A test of whether the call failed (its result
    compared with nothing, Go's trailing error) counts only with
    ``failures``. With ``stops``, only a branch that stops with a failure
    counts (``_decides_failure``): the caller does not go on when the answer
    says no, as a check decides; a flag or a getter whose answer only picks
    what to do next is no check. ``None`` when the language has no
    grammar."""
    decides = (
        (lambda n: _decides_failure(n, content))
        if stops
        else (lambda n: _in_condition(n))
    )
    if start_line is None or not lines or not names:
        return None
    tree, content = _tree(path, source_code)
    if tree is None:
        return None
    offsets = [0]
    for text in content.split(b"\n"):
        offsets.append(offsets[-1] + len(text) + 1)
    # A declaration's text can begin with its decorators while its line is
    # that of the definition under them: a call's row is read both ways.
    lead = _decorator_rows(tree.root_node)
    rows = set()
    for line in lines:
        rows |= {line - start_line, line - start_line + lead}
    held = set()
    for row in sorted(rows):
        if row < 0 or row >= len(offsets) - 1:
            continue
        text = content[offsets[row] : offsets[row + 1]]
        for name in _called_as(names):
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
                if _in_condition(node) and (
                    failures or not _nothing_test(node, content)
                ):
                    if decides(node):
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
                    targets = [
                        n
                        for n in _walk_nodes(left)
                        if n.type == "identifier"
                        and content[n.start_byte : n.end_byte] != b"_"
                    ]
                    if (
                        not failures
                        and path.endswith(".go")
                        and left.named_child_count > 1
                    ):
                        # Go returns a failure as the last result: testing it
                        # asks whether the call failed, not what it answered.
                        last = left.named_children[-1]
                        targets = [n for n in targets if n.id != last.id]
                    held |= {content[n.start_byte : n.end_byte] for n in targets}
    if not held:
        return False
    return any(
        n.type == "identifier"
        and content[n.start_byte : n.end_byte] in held
        and _in_condition(n)
        and (failures or not _nothing_test(n, content))
        and decides(n)
        for n in _walk_nodes(tree.root_node)
    )


def _decorator_rows(root):
    """How many rows the decorators the text begins with take before the
    definition they decorate (0 when it begins with none)."""
    node = root.named_children[0] if root.named_children else None
    while node is not None:
        children = node.named_children
        if not children or children[0].type != "decorator":
            if node.type == "decorated_definition":
                inner = node.child_by_field_name("definition")
                return inner.start_point[0] if inner is not None else 0
            node = children[0] if children and node.type in _WRAPPERS else None
            continue
        rest = next((c for c in children if c.type != "decorator"), None)
        return rest.start_point[0] if rest is not None else 0
    return 0


# Nodes a declaration's text may be wrapped in (a module, a class body, an
# export) before its decorators.
_WRAPPERS = frozenset(
    {"program", "module", "export_statement", "class_body", "source_file"}
)


def _nothing_test(node, content):
    """Whether ``node`` is only compared with nothing (``err != nil``,
    ``x is None``, ``x === null``): that asks whether the call failed or
    found anything, not what it answered. A call whose callers only test
    its error decides nothing for them by its answer; any call that can
    fail is tested so."""
    parent = node.parent
    while parent is not None and parent.type == "parenthesized_expression":
        node, parent = parent, parent.parent
    if parent is None or parent.type not in _COMPARISONS:
        return False
    if parent.named_child_count != 2:
        return False
    other = next(c for c in parent.named_children if c.id != node.id)
    return content[other.start_byte : other.end_byte] in _NOTHING


# What a declaration does with a call's answer, read once while the file is
# parsed and kept on the call link (``CALLS.decides``): the call, or a name
# its value is assigned to, is the condition of a branch. "answer" when the
# branch tests what the call answered, "failure" when it only tests whether
# the call failed or found anything (compared with nothing, Go's trailing
# error); ":stops" when a branch it decides leaves the declaration (a
# return, raise, throw or panic), as a check does when its answer is no.
_BODIES = _FUNCTIONS | {"method_declaration", "function_item", "method"}
_LEAVES = frozenset({"return_statement", "raise_statement", "throw_statement"})


def _leaves(block, content):
    """Whether ``block`` (a branch) leaves its declaration: it returns,
    raises, throws or panics, outside any function written inside it."""
    stack = [block]
    while stack:
        node = stack.pop()
        if node is not block and node.type in _BODIES:
            continue
        if node.type in _LEAVES or _stops(node, content):
            return True
        stack.extend(node.named_children)
    return False


def _branch_leaves(node, content):
    """Whether a branch that ``node`` (in a condition) decides leaves the
    declaration; an assertion always does."""
    child, parent = node, node.parent
    while parent is not None:
        if parent.type in _CONDITION_OWNERS:
            return True
        if parent.child_by_field_name("condition") == child:
            return any(
                branch is not None and _leaves(branch, content)
                for branch in (
                    parent.child_by_field_name("consequence"),
                    parent.child_by_field_name("alternative"),
                    parent.child_by_field_name("body"),
                )
                if branch is not child
            ) or any(
                c.type in ("else_clause", "elif_clause") and _leaves(c, content)
                for c in parent.named_children
            )
        if parent.type not in _TESTS_THROUGH:
            return False
        child, parent = parent, parent.parent
    return False


def _within_condition(node):
    """The condition of an if, a loop, a conditional expression or an
    assertion that holds ``node`` anywhere in it (``x.length > 0``,
    ``isArray(x)``, ``len(x) == 0``), or None; not past a statement or a
    function written inside it."""
    child, parent = node, node.parent
    while parent is not None and parent.type not in _BODIES:
        if parent.child_by_field_name("condition") == child:
            return child
        if parent.type in _CONDITION_OWNERS:
            return child
        if parent.type == "conditional_expression" and (
            len(parent.named_children) > 1 and parent.named_children[1] == child
        ):
            return child
        if parent.type.endswith(("statement", "_clause", "block")):
            return None
        child, parent = parent, parent.parent
    return None


def _body_of(node):
    up = node.parent
    while up is not None and up.type not in _BODIES:
        up = up.parent
    return up


def _conditions(body, content):
    """Name -> the identifier nodes of that name in a condition of
    ``body``, functions written inside it included."""
    out = {}
    stack = [body]
    while stack:
        node = stack.pop()
        if node.type == "identifier" and _within_condition(node):
            out.setdefault(content[node.start_byte : node.end_byte], []).append(node)
        stack.extend(node.children)
    return out


def decides(call, content, go=False, cache=None):
    """``CALLS.decides`` of the call node ``call`` in ``content`` (bytes):
    "answer", "answer:stops", "failure", "failure:stops", or None when no
    branch tests its value. ``cache`` (a dict) keeps each declaration's
    conditions between calls of one file."""
    found = []  # (tests a failure, leaves)
    held_in = _within_condition(call)
    if held_in is not None:
        found.append((_nothing_test(call, content), _branch_leaves(held_in, content)))
    up = call.parent
    while up is not None and up.type in _TESTS_THROUGH | {"expression_list"}:
        up = up.parent
    field = _HOLDS.get(up.type) if up is not None else None
    left = up.child_by_field_name(field) if field else None
    if left is not None:
        names = [
            n
            for n in _walk_nodes(left)
            if n.type == "identifier" and content[n.start_byte : n.end_byte] != b"_"
        ]
        error = (
            left.named_children[-1].id
            if go and left.named_child_count > 1
            else None
        )
        body = _body_of(call)
        if body is not None and names:
            if cache is None:
                cache = {}
            conds = cache.get(body.id)
            if conds is None:
                conds = cache[body.id] = _conditions(body, content)
            for name in names:
                text = content[name.start_byte : name.end_byte]
                for use in conds.get(text, ()):
                    if use.start_byte < call.end_byte:
                        continue
                    failure = name.id == error or (
                        _nothing_test(use, content)
                    )
                    # A return in a function written inside the body ends
                    # that function, not this one.
                    leaves = _body_of(use) is not None and (
                        _body_of(use).id == body.id
                    )
                    condition = _within_condition(use)
                    found.append(
                        (
                            failure,
                            leaves
                            and condition is not None
                            and _branch_leaves(condition, content),
                        )
                    )
    if not found:
        return None
    answers = [stops for failure, stops in found if not failure]
    kind, stops = (
        ("answer", any(answers))
        if answers
        else ("failure", any(stops for _, stops in found))
    )
    return kind + (":stops" if stops else "")
