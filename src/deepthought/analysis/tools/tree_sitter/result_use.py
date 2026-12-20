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

from ..scip.indexers import LANGUAGE_SUFFIXES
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


# What a caller does with a call's answer and its failure, followed through
# the names it keeps them in (``value_flow``).

# Declarations of names: the side that names them.
_BINDS = {
    "assignment": "left",
    "assignment_statement": "left",
    "short_var_declaration": "left",
    "assignment_expression": "left",
    "variable_declarator": "name",
    "var_spec": "name",
}
# A name read where it is written: a JS ``{ x }`` object member.
_NAMES = frozenset({"identifier", "shorthand_property_identifier"})
# Values that are the same whatever a call answered.
_CONSTANTS = frozenset(
    {
        "nil",
        "null",
        "none",
        "true",
        "false",
        "undefined",
        "integer",
        "float",
        "number",
        "int_literal",
        "float_literal",
        "interpreted_string_literal",
        "raw_string_literal",
        "string",
        "string_literal",
        "template_string",
    }
)


def _bound(call):
    """The node holding the call's value as a whole statement goes (the
    call climbed through wrappers that keep it as it is), and the
    declaration or assignment it is bound in, or None."""
    node = call
    while node.parent is not None and (
        node.parent.type in _KEEPS
        or (
            node.parent.type == "expression_list" and node.parent.named_child_count == 1
        )
    ):
        node = node.parent
    parent = node.parent
    if parent is None:
        return node, None
    field = _BINDS.get(parent.type)
    if field is None:
        return node, None
    value = parent.child_by_field_name("right") or parent.child_by_field_name("value")
    if value is None:
        return node, None
    if value.id != node.id and not (
        value.type == "expression_list"
        and value.named_child_count == 1
        and value.named_children[0].id == node.id
    ):
        return node, None
    return node, parent


def _targets(binding, content):
    """The names a binding gives the call's value, in order (``_`` kept as
    None), or None when a target is not a plain name (a field, an index, a
    pattern): the value is stored somewhere else then."""
    field = _BINDS[binding.type]
    left = binding.child_by_field_name(field)
    if left is None:
        return None
    items = (
        list(left.named_children)
        if left.type in ("expression_list", "pattern_list")
        else [left]
    )
    out = []
    for item in items:
        if item.type not in _NAMES:
            return None
        text = content[item.start_byte : item.end_byte]
        out.append(None if text == b"_" else text)
    return out


def _reads(body, name, after):
    """Every read of ``name`` in ``body`` after byte ``after``; None when
    the name is given a new value there (followed no further)."""
    found = []
    stack = [body]
    while stack:
        node = stack.pop()
        if (
            node.start_byte >= after
            and node.type in _NAMES
            and node.end_byte - node.start_byte == len(name)
            and node.text == name
        ):
            up = node.parent
            field = _BINDS.get(up.type) if up is not None else None
            side = up.child_by_field_name(field) if field else None
            if side is not None and side.start_byte <= node.start_byte < side.end_byte:
                return None
            found.append(node)
        stack.extend(node.children)
    return found


def _returned(node):
    """Whether ``node`` is a value its declaration returns as it is."""
    while node.parent is not None and node.parent.type in _KEEPS:
        node = node.parent
    parent = node.parent
    if parent is not None and parent.type == "expression_list":
        parent = parent.parent
    return parent is not None and parent.type in _RETURNS


def _only_returns(block, names, must=None):
    """Whether ``block`` (a branch) does nothing but return values that are
    constants or the ``names`` as they are: it hands back what it was
    given, the same whatever the call answered."""
    statements = [c for c in block.named_children if c.type != "comment"]
    while len(statements) == 1 and statements[0].type == "statement_list":
        statements = [c for c in statements[0].named_children if c.type != "comment"]
    if block.type in _RETURNS:
        statements = [block]
    if len(statements) != 1 or statements[0].type not in _RETURNS:
        return False
    values = statements[0].named_children
    while len(values) == 1 and values[0].type == "expression_list":
        values = values[0].named_children
    given = False
    for value in values:
        while value.type in _KEEPS and value.named_child_count == 1:
            value = value.named_children[0]
        if value.type in _NAMES and value.text in names:
            given = given or value.text == must
            continue
        if value.type in _CONSTANTS:
            continue
        return False
    return given or must is None


def _passes_failure(read, names, content):
    """Whether a read of a failure is only a test against nothing whose
    branch hands the failure back as it is (``if err != nil { return
    err }``)."""
    if not _nothing_test(read, content):
        return False
    test = read.parent
    while test.parent is not None and test.parent.type == "parenthesized_expression":
        test = test.parent
    owner = test.parent
    if owner is None or owner.child_by_field_name("condition") != test:
        return False
    consequence = owner.child_by_field_name("consequence")
    if consequence is None or owner.child_by_field_name("alternative") is not None:
        return False
    return _only_returns(consequence, names, must=read.text)


# How far a call's answer and its failure reach in the caller, per channel
# (``value_flow``): never read there, only handed back as they are, or read.
NONE = "none"
HANDED = "handed"
READ = "read"

_TRIES = frozenset({"try_statement"})


def _in_try(call):
    """Whether ``call`` runs in the body of a try statement of its own
    declaration (not its handlers): a failure it throws is caught there."""
    child, parent = call, call.parent
    while parent is not None and parent.type not in _BODIES:
        if parent.type in _TRIES:
            body = parent.child_by_field_name("body")
            return body is not None and body.id == child.id
        child, parent = parent, parent.parent
    return False


def _group_end(text, i):
    """The index just past the bracketed group that opens at ``text[i]``."""
    depth = 0
    for j in range(i, len(text)):
        if text[j] in "([":
            depth += 1
        elif text[j] in ")]":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(text)


def _go_results(signature):
    """The result types a Go header lists (``func (r T) F(a A) (X, error)``
    -> ``["X", "error"]``), or None when it is not a Go function header."""
    text = (signature or "").strip()
    if not text.startswith("func"):
        return None
    i = len("func")
    while i < len(text) and text[i] == " ":
        i += 1
    if i < len(text) and text[i] == "(":
        i = _group_end(text, i)
    while i < len(text) and text[i] not in "([":
        i += 1
    if i < len(text) and text[i] == "[":
        i = _group_end(text, i)
    if i >= len(text) or text[i] != "(":
        return None
    rest = text[_group_end(text, i) :].strip().rstrip("{").strip()
    if not rest:
        return []
    if rest.startswith("("):
        rest = rest[1 : _group_end(rest, 0) - 1]
        return [p.split()[-1] for p in rest.split(",") if p.strip()]
    return [rest]


def _go_failure_last(signature):
    """Whether a Go header's results end with ``error``, and whether it has
    results besides it: ``(True, False)`` for ``func f() error``. Unknown
    headers: no failure result, an answer."""
    results = _go_results(signature)
    if results is None:
        return False, True
    failure = bool(results) and results[-1] == "error"
    return failure, len(results) > (1 if failure else 0)


def _go_found_flag(signatures):
    """Where Go headers that all hand back a value with a ``bool`` beside it
    (``(T, bool)``, ``(T, bool, error)``) put that flag: by the language's
    comma-ok convention it says whether the value was found. None when any
    header has no such flag, or the same place does not hold it in all."""
    found = set()
    for sig in signatures or ():
        results = _go_results(sig)
        if not results:
            return None
        kept = results[:-1] if results[-1] == "error" else results
        flags = [i for i, r in enumerate(kept) if r == "bool"]
        if len(flags) != 1 or len(kept) < 2:
            return None
        found.add(flags[0])
    return found.pop() if len(found) == 1 else None


# Member access in each grammar: the node kind, and the fields holding the
# value read from and the member read.
_MEMBERS = {
    "attribute": ("object", "attribute"),
    "member_expression": ("object", "property"),
    "selector_expression": ("operand", "field"),
}


def _other_member(read, part):
    """Whether ``read`` (a name holding a call's answer) only reads one
    member of it, named by none of the dotted segments of ``part``, without
    calling it: such a read cannot see a change confined to ``part``."""
    up = read.parent
    fields = _MEMBERS.get(up.type) if up is not None else None
    if fields is None:
        return False
    held, member = (up.child_by_field_name(f) for f in fields)
    if held is None or member is None or held.id != read.id:
        return False
    if member.text.decode() in str(part).split("."):
        return False
    call = up.parent
    # A method called on the answer works on all of it.
    function = call.child_by_field_name("function") if call is not None else None
    return not (_is_call(call) and function is not None and function.id == up.id)


def value_flow(
    path, source_code, start_line, lines, names, callee_signature=None, part=None
):
    """How the calls to any of ``names`` on ``lines`` reach their caller,
    per channel, followed through the names the caller keeps them in:
    ``{"answer": ..., "failure": ...}``, each ``none`` (never read there),
    ``handed`` (only handed back to the caller's own callers as it is) or
    ``read`` (compared, branched on, stored, sent, changed). The answer is
    what the call returns; the failure is what it throws (read when the
    call runs inside a try, else handed on as it propagates) or, in Go, the
    ``error`` it returns last (``callee_signature`` says which results are
    there). ``None`` when the language has no grammar or no such call is
    found. Several calls: the strongest reach per channel wins. ``direct``
    is true when every such call is itself the value returned. With
    ``part`` naming the one member of the answer that changes, a read of
    another member of the held answer is not a read (``members`` is then
    true when such reads were set aside)."""
    if not source_code or start_line is None or not lines or not names:
        return None
    tree, content = _tree(path, source_code)
    if tree is None:
        return None
    go = path.endswith(".go")
    failure_last, answers = _go_failure_last(callee_signature) if go else (False, True)
    offsets = [0]
    for text in content.split(b"\n"):
        offsets.append(offsets[-1] + len(text) + 1)
    rank = {NONE: 0, HANDED: 1, READ: 2}
    out = None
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
                if callee is None or not (callee.start_byte <= start < callee.end_byte):
                    continue
                got = _channels(node, content, go, failure_last, answers, part)
                got["answers"] = answers
                got.setdefault("direct", False)
                got.setdefault("members", False)
                if out is None:
                    out = got
                else:
                    out = {
                        k: max(out[k], got[k], key=rank.__getitem__)
                        for k in ("answer", "failure")
                    } | {
                        "answers": answers,
                        "direct": out["direct"] and got["direct"],
                        "members": out["members"] or got["members"],
                    }
    return out


def _nested(call):
    """Whether ``call`` runs in a function written inside the declaration's
    own (a callback, a closure): what it returns there goes to whoever
    calls that function, not to the declaration's callers."""
    functions = 0
    node = call.parent
    while node is not None:
        if node.type in _BODIES:
            functions += 1
        node = node.parent
    return functions > 1


def _channels(call, content, go, failure_last, answers, part=None):
    failure = (READ if _in_try(call) else HANDED) if not go else NONE
    if _nested(call):
        # A function written inside the declaration hands what it returns
        # to its own caller, which the graph does not follow from here.
        return {
            "answer": READ if _use(call, content) != IGNORES else NONE,
            "failure": READ,
        }
    plain = _use(call, content)
    if plain == IGNORES:
        return {"answer": NONE, "failure": failure}
    if plain == RETURNS:
        return {
            "answer": HANDED,
            "failure": HANDED if go and failure_last else failure,
            "direct": True,
        }
    _, binding = _bound(call)
    targets = _targets(binding, content) if binding is not None else None
    body = _body_of(call)
    if not targets or body is None:
        return {"answer": READ, "failure": READ if go and failure_last else failure}
    held = {t for t in targets if t is not None}
    if go and failure_last:
        failure_name = targets[-1] if len(targets) > 1 or not answers else None
        if failure_name is None and len(targets) == 1 and not answers:
            failure_name = targets[0]
    else:
        failure_name = None
    reach = {"answer": NONE, "failure": NONE if go else failure}
    for target in targets:
        if target is None:
            continue
        reads = _reads(body, target, binding.end_byte)
        channel = "failure" if target == failure_name else "answer"
        if reads is None:
            reach[channel] = READ
            continue
        for read in reads:
            if part and channel == "answer" and _other_member(read, part):
                reach["members"] = True
                continue
            if _returned(read) or (
                channel == "failure" and _passes_failure(read, held, content)
            ):
                if reach[channel] == NONE:
                    reach[channel] = HANDED
                continue
            reach[channel] = READ
    return reach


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
    tree = parse_source(parser, language, suffix, content)
    if tree.root_node.has_error and language in ("typescript", "javascript"):
        # A class member's text (``async load(id) { ... }``) is no program
        # on its own: it is read inside a class body opened on its first
        # row, so every row stays where it was.
        member = _MEMBER_OPEN + content + b"\n}"
        inside = parse_source(parser, language, suffix, member)
        if not inside.root_node.has_error:
            return inside, member
    return tree, content


_MEMBER_OPEN = b"class _ { "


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


def _length_of(node, content):
    """The value ``node`` takes the length of (``len(x)``), or None."""
    if node.type != "call_expression":
        return None
    callee = node.child_by_field_name("function")
    args = node.child_by_field_name("arguments")
    if (
        callee is None
        or args is None
        or content[callee.start_byte : callee.end_byte] != b"len"
        or args.named_child_count != 1
    ):
        return None
    return args.named_children[0]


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
        elif content[b.start_byte : b.end_byte] == b"0" and _length_of(a, content):
            # ``len(rows) == 0``: nothing was found.
            node = _length_of(a, content)
    return (
        node is not None
        and node.type == "identifier"
        and content[node.start_byte : node.end_byte] in own
    )


# The empty value of each kind a parameter can be left at: "not given".
_EMPTY = frozenset({b'""', b"''", b"``", b"0", b"false", b"False"})
_BOOLEAN_OPS = frozenset({b"and", b"or", b"&&", b"||"})


def _parameters(tree, content):
    """The names the declaration's own parameters bind (its receiver
    aside)."""
    for node in _walk_nodes(tree.root_node):
        params = node.child_by_field_name("parameters")
        if params is not None:
            return {
                content[n.start_byte : n.end_byte]
                for n in _walk_nodes(params)
                if n.type == "identifier"
            }
    return set()


def _given_test(condition, content, params):
    """Whether a condition only asks if parameters were given at all: each
    of its terms, joined by and/or, compares a parameter with nothing or
    its empty value (``id != 0``, ``url == ""``, ``not slug``,
    ``!id``)."""
    node = condition
    while node is not None and node.type == "parenthesized_expression":
        node = node.named_children[0] if node.named_children else None
    if node is None:
        return False
    if node.type in _COMPARISONS | {"boolean_operator"} and node.named_child_count == 2:
        op = node.child_by_field_name("operator")
        text = content[op.start_byte : op.end_byte] if op is not None else b""
        if node.type == "boolean_operator" or text in _BOOLEAN_OPS:
            return all(_given_test(c, content, params) for c in node.named_children)
        a, b = node.named_children
        for one, other in ((a, b), (b, a)):
            value = content[other.start_byte : other.end_byte]
            if value in _NOTHING or value in _EMPTY:
                return _given_test(one, content, params)
        return False
    if node.type in _NEGATIONS and node.named_child_count == 1:
        return _given_test(node.named_children[0], content, params)
    return node.type == "identifier" and content[node.start_byte : node.end_byte] in params


_GO_FUNCTIONS = frozenset(
    {"function_declaration", "method_declaration", "func_literal"}
)
# What a Go function returns as its error when it refuses: an error it
# builds (a call, a literal, its address) or one declared elsewhere (a
# package's error value), never one it was handed back or nil.
_GO_FRESH = frozenset(
    {"call_expression", "composite_literal", "unary_expression", "selector_expression"}
)


def _go_refuses(node, content, own):
    """Whether ``node`` is a Go ``return`` that fails its caller with an
    error of its own: Go code refuses by returning an error as its last
    result (the language's convention for failure, as ``raise`` and
    ``throw`` are elsewhere), so a function whose declared results end in
    ``error`` and returns a new or declared error value stops its caller
    as a throw would. Handing back an error a call gave it (a name it
    assigned) is passing a failure on."""
    if node.type != "return_statement":
        return False
    func = node.parent
    while func is not None and func.type not in _GO_FUNCTIONS:
        func = func.parent
    result = func.child_by_field_name("result") if func is not None else None
    if result is None:
        return False
    declared = content[result.start_byte : result.end_byte].strip(b"() \t\n")
    if not declared.split(b",")[-1].strip().endswith(b"error"):
        return False
    if not _go_succeeds(func, content):
        # Code that never returns a nil error hands back what a call gives
        # (a reply written, a result passed through): no return of it is
        # a refusal.
        return False
    values = node.named_children[-1] if node.named_children else None
    if values is not None and values.type == "expression_list":
        values = values.named_children[-1] if values.named_children else None
    if values is None:
        return False
    text = content[values.start_byte : values.end_byte]
    if values.type == "identifier":
        return text not in _NOTHING and text not in own
    return values.type in _GO_FRESH


def _go_succeeds(func, content):
    """Whether a Go function has a return whose last value is ``nil``: the
    path on which it does not fail (returns of functions declared inside
    it aside)."""
    stack = list(func.children)
    while stack:
        node = stack.pop()
        if node.type in _GO_FUNCTIONS:
            continue
        if node.type == "return_statement" and node.named_children:
            last = node.named_children[-1]
            if last.type == "expression_list" and last.named_children:
                last = last.named_children[-1]
            if content[last.start_byte : last.end_byte] == b"nil":
                return True
        stack.extend(node.children)
    return False


def _handling_failure(node, content, own):
    """Whether ``node`` is inside a branch taken because a value the code
    got itself is there or missing (``if err != nil``): the error it
    returns there tells what a call's failure was, not a decision of its
    own."""
    returned = _names(node, content) & own
    up = node.parent
    while up is not None and up.type not in _GO_FUNCTIONS:
        if up.type in _IFS:
            condition = up.child_by_field_name("condition")
            if condition is not None and (
                _presence_test(condition, content, own)
                # It returns what the branch tested: the value it got
                # (``if err != nil && err != io.EOF { return wrap(err) }``).
                or returned & _names(condition, content)
            ):
                return True
        up = up.parent
    return False


def _names(node, content):
    return {
        content[n.start_byte : n.end_byte]
        for n in _walk_nodes(node)
        if n.type == "identifier"
    }


def _stops(node, content):
    if node.type in _STOPS:
        return True
    if node.type == "call_expression":
        callee = node.child_by_field_name("function")
        return callee is not None and content[callee.start_byte : callee.end_byte] == (
            b"panic"
        )
    return False


def stops_its_caller(path, source_code, lookup=False):
    """Whether a declaration's own code decides that its caller may not go
    on: it raises, throws, panics or asserts on a condition, other than
    passing on a failure it caught or failing because a value it got
    itself is missing (``_presence_test``). An unconditional stop (not
    implemented) decides nothing. With ``lookup`` (the declaration reads
    stored data), failing because a parameter was not given at all
    (``_given_test``: no id and no url to look up by) is the lookup's
    precondition, not a decision on the value. ``None`` when the language
    has no grammar."""
    tree, content = _tree(path, source_code)
    if tree is None:
        return None
    own = _locals(tree, content)
    params = _parameters(tree, content) if lookup else set()
    go = path.endswith(".go")
    for node in _walk_nodes(tree.root_node):
        refuses = go and not _stops(node, content) and _go_refuses(node, content, own)
        if not _stops(node, content) and not refuses:
            continue
        if refuses and _handling_failure(node, content, own):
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
        if (
            condition is not None
            and not _presence_test(condition, content, own)
            and not (params and _given_test(condition, content, params))
        ):
            return True
    return False


def _go_error_return(node, content):
    """Whether ``node`` is a Go ``return`` handing its caller an error: the
    function's declared results end in ``error`` and the last value is not
    ``nil``, whether the error is new or one a call gave it."""
    if node.type != "return_statement":
        return False
    func = node.parent
    while func is not None and func.type not in _GO_FUNCTIONS:
        func = func.parent
    result = func.child_by_field_name("result") if func is not None else None
    if result is None:
        return False
    declared = content[result.start_byte : result.end_byte].strip(b"() \t\n")
    if not declared.split(b",")[-1].strip().endswith(b"error"):
        return False
    values = node.named_children[-1] if node.named_children else None
    if values is not None and values.type == "expression_list":
        values = values.named_children[-1] if values.named_children else None
    return values is not None and content[values.start_byte : values.end_byte] not in (
        _NOTHING
    )


def _branch_test(branch, content):
    """The test an if takes ``branch`` on, as written on one line: the
    condition (with a Go initializer before it) for its consequence, the
    same negated for its alternative, or None for any other node."""
    holder = branch.parent
    if holder is None or holder.type not in _IFS:
        return None
    condition = holder.child_by_field_name("condition")
    if condition is None:
        return None
    text = _statement_text(condition, content)
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    start = holder.child_by_field_name("initializer")
    if start is not None:
        text = _statement_text(start, content) + "; " + text
    if holder.child_by_field_name("alternative") == branch:
        return f"not ({text})"
    if holder.child_by_field_name("consequence") == branch:
        return text
    return None


def refusal_conditions(path, source_code):
    """When a declaration refuses its caller, read from its code: for each
    place it raises, throws, panics, fails an assertion or (Go) returns an
    error, the tests of the ifs it sits in, outermost first, joined with
    `` > `` (an assertion adds its own test). Failures passed on from a
    call count too: dropping the branch that hands one back lets in what
    the call refused. Places that stop on no test are left out (nothing
    decides there). Each condition once, in the order the code has them;
    ``None`` when the language has no grammar."""
    tree, content = _tree(path, source_code)
    if tree is None:
        return None
    go = (path or "").endswith(".go")
    found = []
    for node in sorted(_walk_nodes(tree.root_node), key=lambda n: n.start_byte):
        if not _stops(node, content) and not (go and _go_error_return(node, content)):
            continue
        tests = []
        if node.type == "assert_statement" and node.named_children:
            tests.append(_statement_text(node.named_children[0], content))
        child, up = node, node.parent
        while up is not None and up.type not in _FUNCTIONS | _GO_FUNCTIONS:
            test = _branch_test(child, content)
            if test is not None:
                tests.append(test)
            child, up = up, up.parent
        if not tests:
            continue
        text = (
            " > ".join(reversed(tests))
            if node.type != "assert_statement"
            else (" > ".join(list(reversed(tests[1:])) + tests[:1]))
        )
        if text not in found:
            found.append(text)
    return found


def declaration_text(path, file_text, name, like=None):
    """The text of the function or method called ``name`` (its last dotted
    part) in a file's text, from the line it starts on: of several, the
    one whose text is closest to ``like`` (the declaration as indexed).
    None when the file declares none or its language has no grammar."""
    from difflib import SequenceMatcher

    tree, content = _tree(path, file_text)
    if tree is None:
        return None
    short = (name or "").rpartition(".")[2].encode()
    found = []
    for node in _walk_nodes(tree.root_node):
        if node.type not in _FUNCTIONS | _GO_FUNCTIONS:
            continue
        holder = node.child_by_field_name("name")
        if holder is None and node.parent is not None:
            # A function held by a name (``const f = () => ...``, a class
            # field holding one) is called by that name.
            holder = node.parent.child_by_field_name("name")
        if holder is None or content[holder.start_byte : holder.end_byte] != short:
            continue
        start = content.rfind(b"\n", 0, node.start_byte) + 1
        found.append(content[start : node.end_byte].decode(errors="replace"))
    if len(found) > 1 and like:
        found.sort(key=lambda t: -SequenceMatcher(None, t, like).ratio())
    return found[0] if found else None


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


def lets_failure_through(path, source_code, start_line, lines, names):
    """Whether a call to any of ``names`` on ``lines`` (1-based file lines)
    of a declaration whose text is ``source_code`` starting at
    ``start_line`` runs outside any try of the declaration's own, so what
    it raises or throws stops the declaration too and reaches its caller
    (Python, TypeScript, JavaScript). False in Go, where a failure is a
    result the code must hand on itself (``tests_result`` with
    ``failures``); ``None`` when the language has no grammar."""
    if start_line is None or not lines or not names:
        return None
    if path.endswith(".go"):
        return False
    tree, content = _tree(path, source_code)
    if tree is None:
        return None
    offsets = [0]
    for text in content.split(b"\n"):
        offsets.append(offsets[-1] + len(text) + 1)
    lead = _decorator_rows(tree.root_node)
    rows = set()
    for line in lines:
        rows |= {line - start_line, line - start_line + lead}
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
                if not _in_try(node):
                    return True
    return False


def tests_result(
    path,
    source_code,
    start_line,
    lines,
    names,
    *,
    failures=False,
    stops=False,
    callee_signatures=(),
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
    what to do next is no check. ``callee_signatures``: the headers of the
    declarations called, when known; a Go call whose every header ends its
    results with ``error`` hands its failure in the last name it is
    assigned to, even when that is its only result (``err := save(...)``),
    so a test of that name (``err != sql.ErrNoRows`` too) asks how it
    failed, not what it answered. ``None`` when the language has no
    grammar."""
    go_failure = bool(callee_signatures) and all(
        _go_failure_last(sig)[0] for sig in callee_signatures
    )
    found_at = _go_found_flag(callee_signatures)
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
                        and (left.named_child_count > 1 or go_failure)
                    ):
                        # Go returns a failure as the last result: testing it
                        # asks whether the call failed, not what it answered.
                        last = left.named_children[-1]
                        targets = [n for n in targets if n.id != last.id]
                    if (
                        not failures
                        and path.endswith(".go")
                        and found_at is not None
                        and found_at < left.named_child_count
                    ):
                        # Go's comma-ok answer: the flag beside a value says
                        # whether anything was found, as a nil would.
                        flag = left.named_children[found_at]
                        targets = [n for n in targets if n.id != flag.id]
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
            if _member_wrapper(node):
                node = node.child_by_field_name("body")
                continue
            node = children[0] if children and node.type in _WRAPPERS else None
            continue
        rest = next((c for c in children if c.type != "decorator"), None)
        return rest.start_point[0] if rest is not None else 0
    return 0


def _member_wrapper(node):
    """Whether ``node`` is the class body ``_tree`` reads a class member's
    text in (``_MEMBER_OPEN``)."""
    return (
        node.type == "class_declaration"
        and node.start_byte == 0
        and node.text is not None
        and node.text.startswith(_MEMBER_OPEN)
    )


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


def _exit(block, content):
    """The first statement (in the order it is written) by which ``block``
    (a branch) leaves its declaration: a return, raise or throw, or a
    panic, outside any function written inside it; None if it does not."""
    stack = [block]
    while stack:
        node = stack.pop()
        if node is not block and node.type in _BODIES:
            continue
        if node.type in _LEAVES or _stops(node, content):
            return node
        stack.extend(reversed(node.named_children))
    return None


def _leaves(block, content):
    """Whether ``block`` (a branch) leaves its declaration (``_exit``)."""
    return _exit(block, content) is not None


def _branch_exit(node, content):
    """The statement a branch that ``node`` (in a condition) decides leaves
    the declaration by (``_exit``), the first one written; an assertion is
    its own. None when no branch leaves."""
    child, parent = node, node.parent
    while parent is not None:
        if parent.type in _CONDITION_OWNERS:
            return parent
        if parent.child_by_field_name("condition") == child:
            branches = [
                branch
                for branch in (
                    parent.child_by_field_name("consequence"),
                    parent.child_by_field_name("alternative"),
                    parent.child_by_field_name("body"),
                )
                if branch is not None and branch is not child
            ] + [
                c
                for c in parent.named_children
                if c.type in ("else_clause", "elif_clause")
            ]
            exits = [e for e in (_exit(b, content) for b in branches) if e is not None]
            return min(exits, key=lambda e: e.start_byte) if exits else None
        if parent.type not in _TESTS_THROUGH:
            return None
        child, parent = parent, parent.parent
    return None


def _branch_leaves(node, content):
    """Whether a branch that ``node`` (in a condition) decides leaves the
    declaration; an assertion always does."""
    return _branch_exit(node, content) is not None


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
    return tested(call, content, go, cache)[0]


def tested(call, content, go=False, cache=None):
    """(``decides``, ``stops_with``) of the node ``call``: how a branch
    tests its value (``decides``), and the statement the first branch
    that stops on it leaves by, as written (``raise HTTPException(404)``,
    ``return nil, ErrNotFound``), or None."""
    found = []  # (tests a failure, the statement a branch leaves by)
    held_in = _within_condition(call)
    if held_in is not None:
        found.append((_nothing_test(call, content), _branch_exit(held_in, content)))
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
            left.named_children[-1].id if go and left.named_child_count > 1 else None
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
                    failure = name.id == error or (_nothing_test(use, content))
                    # A return in a function written inside the body ends
                    # that function, not this one.
                    leaves = _body_of(use) is not None and (_body_of(use).id == body.id)
                    condition = _within_condition(use)
                    found.append(
                        (
                            failure,
                            (
                                _branch_exit(condition, content)
                                if leaves and condition is not None
                                else None
                            ),
                        )
                    )
    if not found:
        return None, None
    answers = [stop for failure, stop in found if not failure]
    exits = [stop for stop in (answers or [s for _, s in found]) if stop is not None]
    kind = "answer" if answers else "failure"
    if not exits:
        return kind, None
    first = min(exits, key=lambda e: e.start_byte)
    return kind + ":stops", _stop_text(first, content)


# A stop's text is cut to this many characters.
STOP_TEXT = 120


def _stop_text(node, content):
    """What a stop answers, as written: the statement, and when it returns
    nothing (a bare ``return``, ``return None``) the statement just before
    it in its block too, which is where such code writes its answer
    (``httperr.BadRequest(w, r); return``, ``res.status(404).send();
    return``)."""
    text = _statement_text(node, content)
    values = [v for v in node.named_children if v.type != "comment"]
    if node.type in _RETURNS and all(
        content[v.start_byte : v.end_byte] in _NOTHING for v in values
    ):
        before = node.prev_named_sibling
        while before is not None and before.type == "comment":
            before = before.prev_named_sibling
        if before is not None:
            return _statement_text(before, content).rstrip(";") + "; " + text
    return text


def _statement_text(node, content):
    """A statement as written, on one line, cut to ``STOP_TEXT``."""
    text = " ".join(
        content[node.start_byte : node.end_byte].decode(errors="replace").split()
    )
    return text if len(text) <= STOP_TEXT else text[: STOP_TEXT - 1] + "…"
