"""Named values one language writes into a message field and another
language branches on: a server sends ``{"event": "channel_updated"}`` (or
``{"type": "D"}``) and a client picks its handler by that text.

Nothing in the code calls across that line, so the engine sees no link
between the server code that builds the message and the client code that
handles it. This adds one: a message destination of protocol
``wire-value`` named ``KEY=TEXT``, published by the code that puts TEXT in a
field sent as KEY, and consumed by the code that tests KEY against TEXT.

Producers (the text must fold to a string: a literal, a constant, an enum
member, or a Go function parameter whose calls in the graph pass one):

- Go: a keyed element ``F: v`` of a composite literal whose struct field
  ``F`` has the JSON tag KEY; and a constant of a named string type that
  some struct field of that type carries as KEY (``Event EventType
  `json:"event"```), at every reference to the constant.
- TypeScript/JavaScript: a pair ``KEY: v`` of an object literal.
- Python: a pair ``"KEY": v`` of a dict literal.

Consumers:

- TypeScript/JavaScript: ``switch (x.KEY)`` cases and ``x.KEY === v`` /
  ``x["KEY"] == v`` (and the negations).
- Python: ``x["KEY"] == v`` and ``x.get("KEY") == v`` (and ``!=``).
- Go: ``switch x.F`` cases where ``F`` is a field tagged KEY.

The code a matching branch runs consumes the message too: a function the
branch calls with the tested object, or one it calls without it that no
code outside tests calls anywhere but in such branches. A ``switch`` case
with no statements shares the body of the case it falls through to. A
negated test (``!=``, ``not``) or one joined by ``or`` guards no body.

A link is made only between different languages (Go, Python, and
TypeScript/JavaScript as one), since a value crossing languages crosses a
wire, and only where the consuming function's tests of KEY agree with what
is produced: every text it tests under KEY is produced under KEY, or at
least two are. Files whose bytes differ from the snapshot's
(``File.file_sha256``) are not read. Test files are not read.
"""

from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re

from deepthought.analysis.tools.tree_sitter.syntax import make_parser, parse_source

PROTOCOL = "wire-value"
RULE_ID = "wire_values.same-key-and-text"
_TAG = re.compile(r'json:"([^",]+)')
_TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|testdata|e2e[^/]*)/|_test\.go$|\.(test|spec)\.[jt]sx?$|(^|/)test_[^/]*\.py$|_test\.py$"
)
_SCRIPT = {
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}
FAMILY = {
    "go": "go",
    "python": "python",
    "typescript": "script",
    "javascript": "script",
}


def language_of(path):
    suffix = PurePosixPath(path).suffix
    if suffix == ".go":
        return "go"
    if suffix == ".py":
        return "python"
    return _SCRIPT.get(suffix)


def _text(content, node):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _walk(node):
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _string(content, node):
    """The text of a plain string literal node, else None."""
    if node.type in ("interpreted_string_literal", "raw_string_literal"):
        raw = _text(content, node)
        return raw[1:-1] if len(raw) >= 2 else None
    if node.type == "string":
        parts = [
            c
            for c in node.named_children
            if c.type in ("string_fragment", "string_content")
        ]
        if all(
            c.type
            in ("string_fragment", "string_content", "string_start", "string_end")
            for c in node.named_children
        ):
            return "".join(_text(content, c) for c in parts)
    if node.type == "template_string" and not any(
        c.type == "template_substitution" for c in node.named_children
    ):
        raw = _text(content, node)
        return raw[1:-1]
    return None


def _value(content, node):
    """A value expression: ("str", text) | ("name", n) | ("member", q, n)."""
    while node is not None and node.type in (
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "literal_element",
        "non_null_expression",
    ):
        node = node.named_children[0] if node.named_children else None
    if node is None:
        return None
    text = _string(content, node)
    if text is not None:
        return ("str", text)
    if node.type in ("identifier",):
        return ("name", _text(content, node))
    if node.type == "selector_expression":
        operand, field = (
            node.child_by_field_name("operand"),
            node.child_by_field_name("field"),
        )
        if operand is not None and operand.type == "identifier" and field is not None:
            return ("member", _text(content, operand), _text(content, field))
    if node.type == "member_expression":
        obj, prop = (
            node.child_by_field_name("object"),
            node.child_by_field_name("property"),
        )
        if (
            obj is not None
            and prop is not None
            and obj.type in ("identifier", "member_expression")
        ):
            return (
                "member",
                _text(content, obj).rsplit(".", 1)[-1],
                _text(content, prop),
            )
    if node.type == "attribute":
        obj, attr = (
            node.child_by_field_name("object"),
            node.child_by_field_name("attribute"),
        )
        if (
            obj is not None
            and attr is not None
            and obj.type in ("identifier", "attribute")
        ):
            return (
                "member",
                _text(content, obj).rsplit(".", 1)[-1],
                _text(content, attr),
            )
    return None


def _functions(root, kinds):
    """[(start line, end line)] of the function nodes under ``root``."""
    return [
        (n.start_point[0] + 1, n.end_point[0] + 1)
        for n in _walk(root)
        if n.type in kinds
    ]


def _enclosing(node, kinds):
    while node is not None and node.type not in kinds:
        node = node.parent
    return node


_GO_FUNCTIONS = ("function_declaration", "method_declaration", "func_literal")


def read_go(content):
    """Facts of one Go file: constants, tagged fields, literal producers,
    constant references and switch consumers."""
    tree = parse_source(make_parser("go", ".go"), "go", ".go", content)
    facts = {
        "package": None,
        "consts": [],
        "fields": [],
        "literals": [],
        "refs": [],
        "switches": [],
        "imports": [],
    }
    for node in _walk(tree.root_node):
        kind = node.type
        if kind == "package_clause" and node.named_children:
            facts["package"] = _text(content, node.named_children[0])
        elif kind == "import_spec":
            path = node.child_by_field_name("path")
            text = _string(content, path) if path is not None else None
            if text:
                facts["imports"].append(text)
        elif kind == "const_spec":
            name, value = (
                node.child_by_field_name("name"),
                node.child_by_field_name("value"),
            )
            type_ = node.child_by_field_name("type")
            names = (
                [c for c in node.children_by_field_name("name")]
                if hasattr(node, "children_by_field_name")
                else [name]
            )
            values = value.named_children if value is not None else []
            for i, n in enumerate(names):
                if i < len(values):
                    text = _string(content, values[i])
                    if text is not None:
                        facts["consts"].append(
                            (
                                _text(content, n),
                                _text(content, type_) if type_ is not None else None,
                                text,
                            )
                        )
        elif kind == "type_spec":
            struct = node.child_by_field_name("type")
            name = node.child_by_field_name("name")
            if struct is None or struct.type != "struct_type" or name is None:
                continue
            for field in _walk(struct):
                if field.type != "field_declaration":
                    continue
                tag = field.child_by_field_name("tag")
                type_ = field.child_by_field_name("type")
                match = _TAG.search(_text(content, tag)) if tag is not None else None
                if match is None or match.group(1) == "-":
                    continue
                type_text = (
                    _text(content, type_).lstrip("*").rsplit(".", 1)[-1]
                    if type_ is not None
                    else None
                )
                for fname in field.children_by_field_name("name"):
                    facts["fields"].append(
                        (
                            _text(content, name),
                            _text(content, fname),
                            type_text,
                            match.group(1),
                        )
                    )
        elif kind == "composite_literal":
            type_ = node.child_by_field_name("type")
            body = node.child_by_field_name("body")
            if type_ is None or body is None:
                continue
            type_name = _text(content, type_).rsplit(".", 1)[-1]
            function = _enclosing(node, _GO_FUNCTIONS)
            for element in body.named_children:
                if element.type != "keyed_element":
                    continue
                key, value = (
                    element.child_by_field_name("key"),
                    element.child_by_field_name("value"),
                )
                if key is None or value is None:
                    items = element.named_children
                    if len(items) != 2:
                        continue
                    key, value = items
                key_text = _text(content, key)
                if not re.fullmatch(r"\w+", key_text):
                    continue
                described = _value(content, value)
                if described is None:
                    continue
                params = _go_params(content, function) if function is not None else []
                facts["literals"].append(
                    (
                        element.start_point[0] + 1,
                        type_name,
                        key_text,
                        described,
                        params.index(described[1])
                        if described[0] == "name" and described[1] in params
                        else None,
                        function.start_point[0] + 1 if function is not None else None,
                    )
                )
        elif kind in ("identifier", "selector_expression"):
            parent = node.parent
            if (
                kind == "identifier"
                and parent is not None
                and parent.type
                in (
                    "selector_expression",
                    "const_spec",
                    "parameter_declaration",
                )
            ):
                continue
            if _go_tested(content, node):
                continue
            described = _value(content, node)
            if described is not None and described[0] in ("name", "member"):
                facts["refs"].append((node.start_point[0] + 1, described))
        elif kind == "expression_switch_statement":
            value = node.child_by_field_name("value")
            if value is None or value.type != "selector_expression":
                continue
            field = value.child_by_field_name("field")
            cases = []
            subject = _subject(content, value)
            for case in node.named_children:
                if case.type != "expression_case":
                    continue
                listed = case.child_by_field_name("value")
                for item in listed.named_children if listed is not None else []:
                    described = _value(content, item)
                    if described is not None:
                        cases.append(
                            (
                                described,
                                (
                                    case.start_point[0] + 1,
                                    case.end_point[0] + 1,
                                    subject,
                                ),
                            )
                        )
            if cases and field is not None:
                facts["switches"].append(
                    (node.start_point[0] + 1, _text(content, field), cases)
                )
    return facts


def _go_tested(content, node):
    """Whether a reference only tests a value (``x.Type == C``, ``case C:``):
    it reads the constant, it does not put it in a message."""
    parent = node.parent
    while parent is not None and parent.type in (
        "expression_list",
        "parenthesized_expression",
    ):
        parent = parent.parent
    if parent is None:
        return False
    if parent.type == "expression_case":
        return True
    if parent.type == "binary_expression":
        operator = parent.child_by_field_name("operator")
        return operator is not None and _text(content, operator) in ("==", "!=")
    return False


def _go_params(content, function):
    params = function.child_by_field_name("parameters")
    names = []
    for declaration in params.named_children if params is not None else []:
        found = declaration.children_by_field_name("name")
        names += [_text(content, n) for n in found] or [None]
    return names


_SCRIPT_FUNCTIONS = (
    "function_declaration",
    "function_expression",
    "arrow_function",
    "method_definition",
    "function",
    "generator_function_declaration",
)
_EQUALITY = ("===", "==", "!==", "!=")


def _script_key(content, node):
    """KEY of ``x.KEY`` or ``x["KEY"]``."""
    while node is not None and node.type in (
        "parenthesized_expression",
        "non_null_expression",
    ):
        node = node.named_children[0] if node.named_children else None
    if node is None:
        return None
    if node.type == "member_expression":
        prop = node.child_by_field_name("property")
        return _text(content, prop) if prop is not None else None
    if node.type == "subscript_expression":
        index = node.child_by_field_name("index")
        return _string(content, index) if index is not None else None
    return None


def read_script(content, language, ext=None):
    """Facts of one TypeScript/JavaScript file: named texts, object-literal
    producers and consumers."""
    ext = ext or {"typescript": ".ts", "javascript": ".js"}[language]
    tree = parse_source(make_parser(language, ext), language, ext, content)
    facts = {"names": [], "members": [], "producers": [], "consumers": []}
    for node in _walk(tree.root_node):
        kind = node.type
        if kind == "enum_declaration":
            name = node.child_by_field_name("name")
            body = node.child_by_field_name("body")
            for member in body.named_children if body is not None else []:
                if member.type == "enum_assignment":
                    mname, value = (
                        member.child_by_field_name("name"),
                        member.child_by_field_name("value"),
                    )
                    text = _string(content, value) if value is not None else None
                    if text is not None and mname is not None:
                        facts["members"].append(
                            (
                                _text(content, name),
                                _text(content, mname).strip("'\""),
                                text,
                            )
                        )
        elif kind == "variable_declarator":
            name, value = (
                node.child_by_field_name("name"),
                node.child_by_field_name("value"),
            )
            if name is None or value is None or name.type != "identifier":
                continue
            while (
                value.type
                in ("as_expression", "satisfies_expression", "parenthesized_expression")
                and value.named_children
            ):
                value = value.named_children[0]
            text = _string(content, value)
            if text is not None:
                facts["names"].append((_text(content, name), text))
            elif value.type == "object":
                for pair in value.named_children:
                    if pair.type != "pair":
                        continue
                    key, item = (
                        pair.child_by_field_name("key"),
                        pair.child_by_field_name("value"),
                    )
                    text = _string(content, item) if item is not None else None
                    if text is not None and key is not None:
                        facts["members"].append(
                            (
                                _text(content, name),
                                _text(content, key).strip("'\""),
                                text,
                            )
                        )
        elif kind == "pair":
            key, value = (
                node.child_by_field_name("key"),
                node.child_by_field_name("value"),
            )
            parent = node.parent
            declarator = parent.parent if parent is not None else None
            while declarator is not None and declarator.type in (
                "as_expression",
                "satisfies_expression",
                "parenthesized_expression",
            ):
                declarator = declarator.parent
            if declarator is not None and declarator.type == "variable_declarator":
                continue  # a table of named texts, read above
            if key is None or value is None:
                continue
            key_text = (
                _string(content, key) if key.type == "string" else _text(content, key)
            )
            described = _value(content, value)
            if described is not None and re.fullmatch(r"[\w$-]+", key_text or ""):
                facts["producers"].append(
                    (node.start_point[0] + 1, key_text, described)
                )
        elif kind == "switch_statement":
            value = node.child_by_field_name("value")
            key = _script_key(
                content,
                value.named_children[0]
                if value is not None and value.named_children
                else None,
            )
            body = node.child_by_field_name("body")
            if key is None or body is None:
                continue
            subject = _subject(content, value.named_children[0])
            cases = [
                c
                for c in body.named_children
                if c.type in ("switch_case", "switch_default")
            ]
            for index, case in enumerate(cases):
                if case.type != "switch_case":
                    continue
                item = case.child_by_field_name("value")
                described = _value(content, item) if item is not None else None
                if described is None:
                    continue
                # A case with no statements falls through to the next
                # case that has some (``case A: case B: handle(msg)``).
                last = case
                for later in cases[index:]:
                    last = later
                    if _statements(later):
                        break
                facts["consumers"].append(
                    (
                        case.start_point[0] + 1,
                        key,
                        described,
                        (
                            case.start_point[0] + 1,
                            last.end_point[0] + 1,
                            subject,
                        ),
                    )
                )
        elif kind == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is None or _text(content, operator) not in _EQUALITY:
                continue
            left, right = (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            )
            for one, other in ((left, right), (right, left)):
                key = _script_key(content, one)
                described = _value(content, other) if other is not None else None
                if key is not None and described is not None:
                    facts["consumers"].append(
                        (
                            node.start_point[0] + 1,
                            key,
                            described,
                            _branch(
                                node,
                                "if_statement",
                                "consequence",
                                _subject(content, one),
                            ),
                        )
                    )
                    break
    return facts


def _statements(case):
    """The statements of a switch case: its children but its value and
    comments."""
    value = case.child_by_field_name("value")
    return [
        c
        for c in case.named_children
        if c.type != "comment" and (value is None or c.id != value.id)
    ]


def _subject(content, node):
    """The name of the object whose field a test reads (``msg`` of
    ``msg.event``), else None."""
    while node is not None and node.type in (
        "parenthesized_expression",
        "non_null_expression",
    ):
        node = node.named_children[0] if node.named_children else None
    if node is None:
        return None
    inner = (
        node.child_by_field_name("object")
        or node.child_by_field_name("value")
        or node.child_by_field_name("operand")
    )
    if node.type == "call":
        function = node.child_by_field_name("function")
        inner = function.child_by_field_name("object") if function is not None else None
    if inner is not None and inner.type == "identifier":
        return _text(content, inner)
    return None


def _branch(node, statement, field, subject):
    """(first, last line, subject) of the branch a test guards: the body of
    the ``statement`` whose condition holds ``node``, else None. The body
    runs only when the text matches, so none for a test that is negated
    (``!=``, ``not``) or that ``or``/``||`` joins with another."""
    operator = node.child_by_field_name("operator")
    texts = [c.type for c in node.children if not c.is_named]
    if (operator is not None and operator.type in ("!=", "!==")) or "!=" in texts:
        return None
    parent = node.parent
    while parent is not None and parent.type in (
        "parenthesized_expression",
        "binary_expression",
        "boolean_operator",
        "not_operator",
    ):
        if parent.type == "not_operator" or any(
            c.type in ("||", "or", "??") for c in parent.children if not c.is_named
        ):
            return None
        parent = parent.parent
    if parent is None or parent.type != statement:
        return None
    body = parent.child_by_field_name(field)
    if body is None:
        return None
    return (body.start_point[0] + 1, body.end_point[0] + 1, subject)


def _python_key(content, node):
    """KEY of ``x["KEY"]`` or ``x.get("KEY")``."""
    if node.type == "subscript":
        index = node.child_by_field_name("subscript")
        return _string(content, index) if index is not None else None
    if node.type == "call":
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if (
            function is not None
            and function.type == "attribute"
            and _text(content, function.child_by_field_name("attribute")) == "get"
            and arguments is not None
            and arguments.named_children
        ):
            return _string(content, arguments.named_children[0])
    return None


def read_python(content):
    """Facts of one Python file."""
    tree = parse_source(make_parser("python", ".py"), "python", ".py", content)
    facts = {"names": [], "members": [], "producers": [], "consumers": []}
    for node in _walk(tree.root_node):
        kind = node.type
        if kind == "assignment":
            left, right = (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            )
            if left is None or right is None or left.type != "identifier":
                continue
            text = _string(content, right)
            if text is None:
                continue
            owner = _enclosing(node.parent, ("class_definition", "function_definition"))
            if owner is None:
                facts["names"].append((_text(content, left), text))
            elif owner.type == "class_definition":
                facts["members"].append(
                    (
                        _text(content, owner.child_by_field_name("name")),
                        _text(content, left),
                        text,
                    )
                )
        elif (
            kind == "pair"
            and node.parent is not None
            and node.parent.type == "dictionary"
        ):
            key, value = (
                node.child_by_field_name("key"),
                node.child_by_field_name("value"),
            )
            key_text = _string(content, key) if key is not None else None
            described = _value(content, value) if value is not None else None
            if key_text and described is not None:
                facts["producers"].append(
                    (node.start_point[0] + 1, key_text, described)
                )
        elif kind == "comparison_operator":
            operands = node.named_children
            operators = [_text(content, c) for c in node.children if not c.is_named]
            if len(operands) != 2 or operators[:1] not in (["=="], ["!="]):
                continue
            for one, other in ((operands[0], operands[1]), (operands[1], operands[0])):
                key = _python_key(content, one)
                described = _value(content, other)
                if key is not None and described is not None:
                    facts["consumers"].append(
                        (
                            node.start_point[0] + 1,
                            key,
                            described,
                            _branch(
                                node,
                                "if_statement",
                                "consequence",
                                _subject(content, one),
                            ),
                        )
                    )
                    break
    return facts


def _unique(pairs):
    """{name: text} for names that hold one text only."""
    seen = defaultdict(set)
    for name, text in pairs:
        seen[name].add(text)
    return {name: next(iter(texts)) for name, texts in seen.items() if len(texts) == 1}


def link(files, calls_into=None):
    """The wire-value sites of ``files`` ({path: (language, facts)}).

    ``calls_into(path, function line, index)`` gives, for a Go function
    parameter, the (path, line, value) of each argument its calls pass (from
    the graph), and the call is where the text is sent from; without it
    parameters are not followed. Returns
    ``{(key, text): {"publish": {(path, line)}, "consume": {(path, line)}}}``
    for the pairs that are linked."""
    go = {p: f for p, (lang, f) in files.items() if lang == "go"}
    scripts = {p: f for p, (lang, f) in files.items() if FAMILY.get(lang) == "script"}
    python = {p: f for p, (lang, f) in files.items() if lang == "python"}

    # Go: constants by (package directory, name) and by (package name, name).
    go_const = {}
    by_package = defaultdict(list)
    package_of = {}
    for path, facts in go.items():
        directory = str(PurePosixPath(path).parent)
        package_of[path] = facts["package"]
        for name, type_, text in facts["consts"]:
            go_const[(directory, name)] = (text, type_)
            by_package[(facts["package"], name)].append((text, type_))
    keys_of_type = defaultdict(set)
    keys_of_field = defaultdict(set)
    for facts in go.values():
        for _struct, field, type_, key in facts["fields"]:
            keys_of_field[(_struct, field)].add(key)
            keys_of_field[(None, field)].add(key)
            if type_:
                keys_of_type[type_].add(key)

    def go_fold(path, described):
        directory = str(PurePosixPath(path).parent)
        if described[0] == "str":
            return described[1], None
        if described[0] == "name":
            return go_const.get((directory, described[1]), (None, None))
        found = {(t, ty) for t, ty in by_package.get((described[1], described[2]), [])}
        return next(iter(found)) if len(found) == 1 else (None, None)

    produced = defaultdict(set)  # (key, text) -> {(path, line, family)}
    for path, facts in go.items():
        for line, type_name, field, described, param, function_line in facts[
            "literals"
        ]:
            keys = keys_of_field.get((type_name, field)) or set()
            if not keys:
                continue
            sites = []
            if param is not None and calls_into is not None:
                # The text comes from the call passing it: the caller sends it.
                for caller, caller_line, value in calls_into(
                    path, function_line, param
                ):
                    sites.append((caller, caller_line, go_fold(caller, value)[0]))
            else:
                sites.append((path, line, go_fold(path, described)[0]))
            for key in keys:
                for site_path, site_line, text in sites:
                    if text is not None:
                        produced[(key, text)].add((site_path, site_line, "go"))
        for line, described in facts["refs"]:
            if described[0] == "name":
                text, type_ = go_const.get(
                    (str(PurePosixPath(path).parent), described[1]), (None, None)
                )
            else:
                text, type_ = go_fold(path, described)
            for key in keys_of_type.get(type_, ()) if type_ else ():
                produced[(key, text)].add((path, line, "go"))

    script_names = _unique(n for f in scripts.values() for n in f["names"])
    script_members = _unique(
        ((c, m), t) for f in scripts.values() for c, m, t in f["members"]
    )
    python_names = _unique(n for f in python.values() for n in f["names"])
    python_members = _unique(
        ((c, m), t) for f in python.values() for c, m, t in f["members"]
    )

    def fold(described, names, members):
        if described[0] == "str":
            return described[1]
        if described[0] == "name":
            return names.get(described[1])
        return members.get((described[1], described[2]))

    for table, names, members, family in (
        (scripts, script_names, script_members, "script"),
        (python, python_names, python_members, "python"),
    ):
        for path, facts in table.items():
            for line, key, described in facts["producers"]:
                text = fold(described, names, members)
                if text is not None:
                    produced[(key, text)].add((path, line, family))

    consumed = []  # (path, line, family, key, text)
    for table, names, members, family in (
        (scripts, script_names, script_members, "script"),
        (python, python_names, python_members, "python"),
    ):
        for path, facts in table.items():
            for line, key, described, body in facts["consumers"]:
                text = fold(described, names, members)
                if text is not None:
                    consumed.append((path, line, family, key, text, body))
    for path, facts in go.items():
        for line, field, cases in facts["switches"]:
            keys = keys_of_field.get((None, field)) or set()
            if len(keys) != 1:
                continue
            key = next(iter(keys))
            for described, body in cases:
                text = go_fold(path, described)[0]
                if text is not None:
                    consumed.append((path, body[0], "go", key, text, body))
    return consumed, produced


def agree(consumed, produced, functions):
    """Keep consumer sites whose function's tests of a key agree with what
    other languages produce; returns the linked pairs."""
    group = defaultdict(set)
    for path, line, family, key, text, _body in consumed:
        group[(path, functions(path, line), key)].add(text)
    linked = defaultdict(lambda: {"publish": set(), "consume": set()})
    for path, line, family, key, text, body in consumed:
        if not text.strip():
            continue  # an empty text tells nothing apart
        sources = {s for s in produced.get((key, text), ()) if s[2] != family}
        if not sources:
            continue
        tested = group[(path, functions(path, line), key)]
        made = {
            t for t in tested if any(s[2] != family for s in produced.get((key, t), ()))
        }
        if not (made == tested or len(made) >= 2):
            continue
        linked[(key, text)]["consume"].add((path, line))
        if body is not None:
            linked[(key, text)].setdefault("bodies", set()).add(
                (path, line) + tuple(body)
            )
        linked[(key, text)]["publish"].update((p, ln) for p, ln, _ in sources)
    return linked


def read_file(path, content):
    language = language_of(path)
    if language is None or _TEST_FILE.search(path):
        return None
    try:
        if language == "go":
            return language, read_go(content)
        if language == "python":
            return language, read_python(content)
        return language, read_script(content, language, PurePosixPath(path).suffix)
    except (ValueError, RecursionError):
        return None


_FILES = """
MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot})
WHERE f.language IN ['go', 'python', 'typescript', 'javascript']
RETURN f.path AS path, f.file_sha256 AS digest
"""

_DECLARATIONS = """
UNWIND $files AS file
MATCH (s:Symbol {repo_url: $repo, snapshot_id: $snapshot, file_path: file})
WHERE s.start_line IS NOT NULL AND s.end_line IS NOT NULL
  AND (s:Function OR s:Method)
RETURN s.file_path AS path, s.start_line AS start, s.end_line AS end,
       elementId(s) AS name
"""

_CALLERS = """
UNWIND $asks AS ask
MATCH (f:Symbol {repo_url: $repo, snapshot_id: $snapshot, file_path: ask.file})
WHERE f.start_line = ask.line AND (f:Function OR f:Method)
MATCH (c)-[r:CALLS]->(f)
WHERE c.file_path IS NOT NULL AND r.line IS NOT NULL
RETURN ask.file AS file, ask.line AS line, c.file_path AS caller,
       collect(DISTINCT r.line) AS lines, f.name AS callee
"""

# The functions the branch handling a message calls with it.
_HANDLERS = """
UNWIND $asks AS ask
MATCH (c) WHERE elementId(c) = ask.caller
MATCH (c)-[r:CALLS]->(h:Symbol)
WHERE r.line >= ask.first AND r.line <= ask.last
  AND h.repo_url = $repo AND h.snapshot_id = $snapshot
RETURN ask.id AS id, r.line AS line, elementId(h) AS handler
"""

# Where each function is called from (file, line), tests included.
_CALL_SITES = """
UNWIND $ids AS id
MATCH (h) WHERE elementId(h) = id
OPTIONAL MATCH (c)-[r:CALLS]->(h)
RETURN id, collect(DISTINCT [coalesce(r.file_path, c.file_path), r.line]) AS sites
"""

_WRITE_NODES = """
UNWIND $rows AS row
MERGE (d:MessageDestination:Contract {qualified_name: row.name, repo_url: $repo, snapshot_id: $snapshot})
SET d.protocol = $protocol, d.destination = row.destination,
    d.name = $protocol + ' ' + row.destination, d.display_name = $protocol + ' ' + row.destination
RETURN count(*) AS written
"""

_WRITE_LINKS = """
UNWIND $rows AS row
MATCH (d:MessageDestination {qualified_name: row.name, repo_url: $repo, snapshot_id: $snapshot})
MATCH (s) WHERE elementId(s) = row.source
CALL (s, d, row) {
  WITH s, d, row WHERE row.type = 'PUBLISHES'
  MERGE (s)-[r:PUBLISHES {line: row.line, client: $protocol}]->(d)
  SET r.file_path = row.file, r.evidence_type = 'static_source', r.rule_id = $rule
  RETURN 1 AS one
  UNION
  WITH s, d, row WHERE row.type = 'CONSUMES'
  MERGE (s)-[r:CONSUMES {line: row.line, client: $protocol}]->(d)
  SET r.file_path = row.file, r.evidence_type = 'static_source', r.rule_id = $rule
  RETURN 1 AS one
}
RETURN count(*) AS written
"""

_MARK = """
MATCH (s:AnalysisSnapshot {repo_url: $repo, snapshot_id: $snapshot})
SET s.wire_values_engine = $engine
"""


def _call_arguments(content, line, callee, index):
    """The value of argument ``index`` of the calls of ``callee`` on
    ``line`` of Go source ``content``."""
    tree = parse_source(make_parser("go", ".go"), "go", ".go", content)
    found = []
    for node in _walk(tree.root_node):
        if node.type != "call_expression" or node.start_point[0] + 1 != line:
            continue
        function = node.child_by_field_name("function")
        name = (
            _text(content, function).rsplit(".", 1)[-1]
            if function is not None
            else None
        )
        if name != callee:
            continue
        arguments = node.child_by_field_name("arguments")
        items = arguments.named_children if arguments is not None else []
        if index < len(items):
            described = _value(content, items[index])
            if described is not None:
                found.append(described)
    return found


async def add_wire_values(
    driver, repository_id, snapshot_id, workspace, *, database="neo4j", batch=1000
):
    """Write ``wire-value`` destinations and their PUBLISHES/CONSUMES links
    for the stored snapshot, from its source in ``workspace``."""
    from deepthought._version import __version__

    workspace = Path(workspace).resolve(strict=True)
    params = {"repo": repository_id, "snapshot": snapshot_id}
    async with driver.session(database=database) as session:
        result = await session.run(_FILES, params)
        stored = [record async for record in result]
    files, differ, contents = {}, [], {}
    for record in stored:
        path = record["path"]
        if _TEST_FILE.search(path) or language_of(path) is None:
            continue
        try:
            content = (workspace / path).read_bytes()
        except OSError:
            differ.append(path)
            continue
        if record["digest"] is None or sha256(content).hexdigest() != record["digest"]:
            differ.append(path)
            continue
        read = read_file(path, content)
        if read is not None:
            files[path] = read
            contents[path] = content

    # Go parameters a literal puts in a tagged field: what their calls pass.
    asks = sorted(
        {
            (path, function_line)
            for path, (lang, facts) in files.items()
            if lang == "go"
            for _l, _t, _f, _d, param, function_line in facts["literals"]
            if param is not None and function_line is not None
        }
    )
    passed = defaultdict(list)
    async with driver.session(database=database) as session:
        for start in range(0, len(asks), batch):
            chunk = [{"file": f, "line": ln} for f, ln in asks[start : start + batch]]
            result = await session.run(_CALLERS, {**params, "asks": chunk})
            async for record in result:
                passed[(record["file"], record["line"])].append(
                    (record["caller"], record["lines"], record["callee"])
                )

    def calls_into(path, function_line, index):
        out = []
        for caller, lines, callee in passed.get((path, function_line), ()):
            content = contents.get(caller)
            if content is None:
                continue
            for line in lines:
                out += [
                    (caller, line, v)
                    for v in _call_arguments(content, line, callee, index)
                ]
        return out

    consumed, produced = link(files, calls_into)
    used_files = sorted(
        {p for p, *_ in consumed} | {p for s in produced.values() for p, _l, _f in s}
    )
    spans = defaultdict(list)
    async with driver.session(database=database) as session:
        for start in range(0, len(used_files), 500):
            result = await session.run(
                _DECLARATIONS, {**params, "files": used_files[start : start + 500]}
            )
            async for record in result:
                spans[record["path"]].append(
                    (record["start"], record["end"], record["name"])
                )

    def declaration(path, line):
        best = None
        for start, end, name in spans.get(path, ()):
            if start <= line <= end and (
                best is None or end - start < best[1] - best[0]
            ):
                best = (start, end, name)
        return best

    linked = agree(
        consumed, produced, lambda p, ln: (declaration(p, ln) or (None, None, None))[2]
    )
    destinations, links = [], set()
    for (key, text), sites in sorted(linked.items()):
        destination = f"{key}={text}"
        name = f"{repository_id}::{PROTOCOL}::message-destination::{destination}"
        destinations.append({"name": name, "destination": destination})
        for role, rel in (("publish", "PUBLISHES"), ("consume", "CONSUMES")):
            for path, line in sites[role]:
                found = declaration(path, line)
                if found is not None:
                    links.add((name, found[2], rel, path, line))
    # The branch handling a message: the functions it calls with the
    # tested object handle it too (``case X: handleX(msg)``).
    asks = []
    for (key, text), sites in sorted(linked.items()):
        name = f"{repository_id}::{PROTOCOL}::message-destination::{key}={text}"
        for path, line, first, last, subject in sorted(sites.get("bodies", ())):
            found = declaration(path, line)
            if found is None or not subject:
                continue
            asks.append(
                {
                    "id": len(asks),
                    "caller": found[2],
                    "first": first,
                    "last": last,
                    "path": path,
                    "subject": subject,
                    "name": name,
                }
            )
    unpassed = defaultdict(list)
    async with driver.session(database=database) as session:
        for start in range(0, len(asks), batch):
            result = await session.run(
                _HANDLERS, {**params, "asks": asks[start : start + batch]}
            )
            async for record in result:
                ask = asks[record["id"]]
                lines = contents.get(ask["path"], b"").splitlines()
                text_line = (
                    lines[record["line"] - 1].decode("utf-8", "replace")
                    if 0 < record["line"] <= len(lines)
                    else ""
                )
                link_row = (
                    ask["name"],
                    record["handler"],
                    "CONSUMES",
                    ask["path"],
                    record["line"],
                )
                if re.search(
                    r"(?<![\w$])" + re.escape(ask["subject"]) + r"(?![\w$])", text_line
                ):
                    links.add(link_row)
                else:
                    # Called without the message: it handles the message
                    # only if nothing else runs it (below).
                    unpassed[record["handler"]].append(link_row)
        # A function a branch calls without the message (``case X:
        # refresh()``) still runs because the message came, but so it does
        # wherever else it is called: it handles the message only when every
        # call of it outside tests is inside a branch on a message's text.
        branches = defaultdict(list)
        for ask in asks:
            branches[ask["path"]].append((ask["first"], ask["last"]))
        handlers = sorted(unpassed)
        for start in range(0, len(handlers), batch):
            result = await session.run(
                _CALL_SITES, {**params, "ids": handlers[start : start + batch]}
            )
            async for record in result:
                sites = [
                    (path, line)
                    for path, line in record["sites"]
                    if path and not _TEST_FILE.search(path)
                ]
                if sites and all(
                    line is not None
                    and any(
                        first <= line <= last for first, last in branches.get(path, ())
                    )
                    for path, line in sites
                ):
                    links.update(unpassed[record["id"]])
    rows = [
        {"name": n, "source": s, "type": t, "file": f, "line": ln}
        for n, s, t, f, ln in sorted(links)
    ]
    written = 0
    async with driver.session(database=database) as session:
        q = {**params, "protocol": PROTOCOL, "rule": RULE_ID}
        for start in range(0, len(destinations), batch):
            await (
                await session.run(
                    _WRITE_NODES, {**q, "rows": destinations[start : start + batch]}
                )
            ).consume()
        for start in range(0, len(rows), batch):
            result = await session.run(
                _WRITE_LINKS, {**q, "rows": rows[start : start + batch]}
            )
            written += (await result.single())["written"]
        await (await session.run(_MARK, {**params, "engine": __version__})).consume()
    return {
        "snapshot_id": snapshot_id,
        "files_read": len(files),
        "files_left_as_they_were": len(differ),
        "destinations": len(destinations),
        "publishes": sum(1 for r in rows if r["type"] == "PUBLISHES"),
        "consumes": sum(1 for r in rows if r["type"] == "CONSUMES"),
        "links_written": written,
        "by_key": _count(k for k, _ in linked),
    }


def _count(items):
    counts = defaultdict(int)
    for item in items:
        counts[item] += 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1])[:20])
