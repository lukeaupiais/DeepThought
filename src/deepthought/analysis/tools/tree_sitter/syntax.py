# Definition mappings and structural name-field extraction adapted from
# DeepThought's Tree-sitter analyzer (Copyright (c) 2025 DeepThought, MIT).
# See licenses/deepthought-original-MIT.txt. Graph/ML/database coupling removed.
"""Explicit selected grammars and structural definitions; no semantic guessing."""

from collections import defaultdict
import importlib
from hashlib import sha256
import json
import posixpath
from pathlib import PurePosixPath
import contextvars
import re
import threading

from . import embedded_scripts
from deepthought.core.models import (
    CallSite,
    Definition,
    ImplBlock,
    Import,
    PackageClause,
    Supertype,
)

LANGUAGES = {
    "python": ((".py",), "tree_sitter_python", "language"),
    "typescript": (
        # A Vue or Svelte component is read as its script blocks
        # (the Vue and Svelte framework plugins' sfc modules).
        (".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"),
        "tree_sitter_typescript",
        "language_typescript",
    ),
    "javascript": (
        (".js", ".jsx", ".mjs", ".cjs"),
        "tree_sitter_javascript",
        "language",
    ),
    "go": ((".go",), "tree_sitter_go", "language"),
    "java": ((".java",), "tree_sitter_java", "language"),
    "rust": ((".rs",), "tree_sitter_rust", "language"),
    "c": ((".c", ".h"), "tree_sitter_c", "language"),
    "cpp": (
        (
            ".cc",
            ".cpp",
            ".cxx",
            ".c++",
            ".hh",
            ".hpp",
            ".hxx",
            ".h++",
            ".ipp",
            ".inl",
            ".h",
        ),
        "tree_sitter_cpp",
        "language",
    ),
    "ruby": ((".rb",), "tree_sitter_ruby", "language"),
    "php": ((".php",), "tree_sitter_php", "language_php"),
    "csharp": ((".cs",), "tree_sitter_c_sharp", "language"),
}
# Languages analyzed when none are selected: the ones the engine resolves
# with compilers (SCIP indexers, pyright, the Go and TypeScript type checkers).
# A repository's files in any of them are in its graph unless a caller narrows
# the set; a missing grammar is reported per file (grammar_unavailable). Java,
# Rust, C, C++, Ruby, PHP and C# are opt-in: select them with
# languages=("java", ...) or --language.
DEFAULT_LANGUAGES = ("go", "javascript", "python", "typescript")
KINDS = {
    "function_definition": "Function",
    "function_declaration": "Function",
    "function_signature": "Function",
    "generator_function_declaration": "Function",
    "method_definition": "Method",
    "method_signature": "Method",
    "abstract_method_signature": "Method",
    "class_definition": "Class",
    "class_declaration": "Class",
    "abstract_class_declaration": "Class",
    "interface_declaration": "Interface",
    "enum_declaration": "Enum",
    "type_alias_declaration": "TypeAlias",
    "internal_module": "Namespace",
    "module": "Namespace",
    # Go: methods are named by receiver type, type specs by their type.
    "method_declaration": "Method",
    "method_elem": "Method",
    "type_spec": "Type",
    "type_alias": "TypeAlias",
    # Java: class, interface, enum and method declarations share the names
    # above; annotation elements are methods, as javac declares them.
    "record_declaration": "Record",
    "annotation_type_declaration": "Annotation",
    "annotation_type_element_declaration": "Method",
    "constructor_declaration": "Constructor",
    "compact_constructor_declaration": "Constructor",
    # Rust: functions in an impl or trait are methods (see _rust_kind); an
    # impl names no declaration but scopes its items by the implementing type.
    "function_item": "Function",
    "function_signature_item": "Function",
    "struct_item": "Struct",
    "enum_item": "Enum",
    "enum_variant": "EnumVariant",
    "union_item": "Union",
    "trait_item": "Trait",
    "type_item": "TypeAlias",
    "associated_type": "TypeAlias",
    "mod_item": "Module",
    "macro_definition": "Macro",
}
_GO_TYPE_KINDS = {"struct_type": "Struct", "interface_type": "Interface"}


def _go_receiver(node, content):
    """Receiver type name of a Go method declaration, without pointer or type args."""
    receiver = node.child_by_field_name("receiver")
    parameter = (
        next(
            (c for c in receiver.named_children if c.type == "parameter_declaration"),
            None,
        )
        if receiver is not None
        else None
    )
    kind = parameter.child_by_field_name("type") if parameter is not None else None
    while kind is not None and kind.type in {"pointer_type", "generic_type"}:
        kind = (
            next((c for c in kind.named_children if c.type != "type_arguments"), None)
            if kind.type == "pointer_type"
            else kind.child_by_field_name("type")
        )
    if kind is None or kind.type != "type_identifier":
        return None
    return content[kind.start_byte : kind.end_byte].decode("utf-8")


def _rust_impl_type(node, content):
    """Name of the type an impl block implements for: the last path segment,
    without references, pointers or type arguments; None for other types."""
    kind = node.child_by_field_name("type")
    while kind is not None and kind.type in {
        "reference_type",
        "pointer_type",
        "generic_type",
    }:
        kind = kind.child_by_field_name("type")
    if kind is not None and kind.type == "scoped_type_identifier":
        kind = kind.child_by_field_name("name")
    if kind is None or kind.type not in {"type_identifier", "primitive_type"}:
        return None
    return _text(kind, content)


def _rust_kind(node, kind):
    """A Rust function is a method in an impl or trait body."""
    body = node.parent
    if (
        node.type in {"function_item", "function_signature_item"}
        and body is not None
        and body.parent is not None
        and body.parent.type in {"impl_item", "trait_item"}
    ):
        return "Method"
    return kind


# JavaScript and TypeScript class fields, by the field naming them.
_JS_FIELDS = {"field_definition": "property", "public_field_definition": "name"}


def _js_function_value(value):
    """Whether a declared value is a function: an arrow function, or a
    function expression without its own name."""
    return value is not None and (
        value.type == "arrow_function"
        or (
            value.type in {"function_expression", "function", "generator_function"}
            and value.child_by_field_name("name") is None
        )
    )


_JS_VALUE_WRAPPERS = frozenset(
    {
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
        "await_expression",
    }
)


def _js_made_with_function(value):
    """Whether a declared value is what a call makes from a function literal
    it is given: ``wrap(async (req, res) => ...)``, ``createSelector(a, (x)
    => ...)``, ``create<S>()((set) => ...)``. Every call of the chain the
    value is the result of counts (a curried call's arguments too); a
    function literal among the arguments of any of them makes the value."""
    while value is not None and value.type in _JS_VALUE_WRAPPERS:
        value = next(iter(value.named_children), None)
    while value is not None and value.type == "call_expression":
        arguments = value.child_by_field_name("arguments")
        for argument in arguments.named_children if arguments is not None else ():
            while argument.type in _JS_VALUE_WRAPPERS and argument.named_children:
                argument = argument.named_children[0]
            if _js_function_value(argument) or argument.type == "function_expression":
                return True
        value = value.child_by_field_name("function")
        while value is not None and value.type in _JS_VALUE_WRAPPERS:
            value = next(iter(value.named_children), None)
    return False


def _function_typed(node):
    """Whether a TypeScript property signature's type is a function type."""
    annotation = node.child_by_field_name("type")
    return annotation is not None and any(
        child.type == "function_type" for child in annotation.named_children
    )


def decorated_members(body):
    """(member, decorators) of each member of a TypeScript/JavaScript class
    body, with the decorators written before it. Comments between the
    decorators and the member, or among the decorators, are skipped."""
    pending = []
    for member in [] if body is None else body.named_children:
        if member.type == "comment":
            continue
        if member.type == "decorator":
            pending.append(member)
            continue
        yield member, pending
        pending = []


def adjacent_decorators(node, forward=False):
    """The class-body siblings of ``node`` (a member or one of its
    decorators) that are decorators, in source order, skipping comments:
    the ones before ``node``, or with ``forward`` the ones after it, up to
    the first other member. Returns (decorators, the member reached)."""
    found = []
    sibling = node.next_named_sibling if forward else node.prev_named_sibling
    while sibling is not None and sibling.type in ("decorator", "comment"):
        if sibling.type == "decorator":
            found.append(sibling)
        sibling = sibling.next_named_sibling if forward else sibling.prev_named_sibling
    return (found if forward else found[::-1]), sibling


def identifier(
    repository_id: str, file: str, symbol: str, kind: str, ordinal: int | str
) -> str:
    key = json.dumps(
        [repository_id, file, symbol, kind, ordinal], separators=(",", ":")
    )
    return sha256(key.encode()).hexdigest()


def declaration_owners(definitions):
    """(declaration, owner) for each of ``definitions``, file by file: its
    owner is the innermost other declaration whose span strictly encloses
    it in the same file, or None. Parse-tree spans nest, so a stack of open
    spans gives each owner."""
    spans = {}
    for d in definitions:
        spans.setdefault(d.file, []).append(
            ((d.line, d.column), (d.end_line, d.end_column), d)
        )
    for items in spans.values():
        items.sort(key=lambda item: (item[0], tuple(-v for v in item[1])))
        open_spans = []
        for start, end, inner in items:
            while open_spans and open_spans[-1][1] < end:
                open_spans.pop()
            owner = next(
                (
                    outer
                    for _, outer_end, outer in reversed(open_spans)
                    if (outer_end, outer.line, outer.column) != (end, *start)
                ),
                None,
            )
            open_spans.append((start, end, inner))
            yield inner, owner


class GrammarMissing(RuntimeError):
    """A grammar the code needs is not installed or does not load."""


# The languages every plan and graph answer reads code in; their grammars
# are checked before a server answers anything (``require_grammars``).
REQUIRED_GRAMMARS = ("go", "javascript", "python", "typescript")


def load_parser(language: str, suffix: str):
    """``make_parser``, raising ``GrammarMissing`` with what to install
    when the grammar's package is missing or does not load."""
    try:
        return make_parser(language, suffix)
    except (ImportError, ValueError, AttributeError) as error:
        package = LANGUAGES[language][1].replace("_", "-")
        raise GrammarMissing(
            f"the {language} grammar ({package}) does not load: {error}. "
            "Install deepthought[languages]."
        ) from error


def require_grammars(languages=REQUIRED_GRAMMARS):
    """Load each grammar ``languages`` names (TypeScript's TSX one too),
    raising ``GrammarMissing`` naming every one that does not load."""
    missing = []
    for language in languages:
        suffixes = (
            (".ts", ".tsx") if language == "typescript" else LANGUAGES[language][0][:1]
        )
        for suffix in suffixes:
            try:
                load_parser(language, suffix)
            except GrammarMissing as error:
                missing.append(str(error))
                break
    if missing:
        raise GrammarMissing("; ".join(missing))


def make_parser(language: str, suffix: str):
    from tree_sitter import Language, Parser

    _, module, factory = LANGUAGES[language]
    if suffix == ".tsx":
        factory = "language_tsx"
    grammar = importlib.import_module(module)
    return Parser(Language(getattr(grammar, factory)()))


def extract(
    tree,
    content: bytes,
    repository_id: str,
    file: str,
    *,
    nodes=None,
    expander: "RustExpander | None" = None,
) -> list[Definition]:
    """Named declarations in source order; ``nodes`` receives id -> (node,
    name). An ``expander`` reads Rust items written in pass-through macro
    invocations."""
    children = expander.children if expander else (lambda node: node.named_children)
    definitions = []
    ordinals = {}
    script = file.endswith(_SCRIPT_SUFFIXES)
    defaults = _js_default_names(tree.root_node, content) if script else set()
    aliases = _js_export_aliases(tree.root_node, content) if script else {}
    types = None
    literals = script or file.endswith((".go", ".py"))
    # Each node with its scope, whether a class holds it, and the symbol of
    # the declaration around it (``owner``), which names the function
    # literals inside (``function_literal``).
    stack = [(tree.root_node, (), False, None)]
    while stack:
        node, scope, in_class, owner = stack.pop()
        segment = function_literal(node, content) if literals else None
        if segment is not None and (owner is not None or segment != RETURNED):
            symbol = f"{owner}.{segment}" if owner else segment
            ordinal = ordinals.get((symbol, "Function"), 0)
            ordinals[(symbol, "Function")] = ordinal + 1
            definition = Definition(
                id=identifier(repository_id, file, symbol, "Function", ordinal),
                file=file,
                symbol=symbol,
                kind="Function",
                line=node.start_point.row + 1,
                column=node.start_point.column,
                end_line=node.end_point.row + 1,
                end_column=node.end_point.column,
                function_value=True,
            )
            definitions.append(definition)
            if nodes is not None:
                nodes[definition.id] = (node, node)
            # Declarations inside keep the names they had: only literals
            # nest under it.
            stack.extend(
                (child, scope, False, symbol) for child in reversed(children(node))
            )
            continue
        test = _js_test_case(node, content) if script else None
        if test is not None:
            kind, segment, name_node = test
            symbol = ".".join((*scope, segment))
            ordinal = ordinals.get((symbol, kind), 0)
            ordinals[(symbol, kind)] = ordinal + 1
            definition = Definition(
                id=identifier(repository_id, file, symbol, kind, ordinal),
                file=file,
                symbol=symbol,
                kind=kind,
                line=node.start_point.row + 1,
                column=node.start_point.column,
                end_line=node.end_point.row + 1,
                end_column=node.end_point.column,
            )
            definitions.append(definition)
            if nodes is not None:
                nodes[definition.id] = (node, name_node)
            stack.extend(
                (child, (*scope, segment), False, symbol)
                for child in reversed(children(node))
            )
            continue
        kind = KINDS.get(node.type)
        if node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            name = node.child_by_field_name("name")
            # An anonymous function expression (`function* () {}`); a named
            # one keeps its own name.
            if (
                _js_function_value(value)
                and name is not None
                and name.type == "identifier"
            ):
                kind = "Function"
            elif (
                script
                and not scope
                and name is not None
                and name.type == "identifier"
                and _js_made_with_function(value)
            ):
                # A module-level value a call makes from a function literal
                # (a wrapped handler, a memoized selector, a store): the
                # literal's code is the value's, as a function.
                kind = "Function"
        name_node = node.child_by_field_name("name") if kind else None
        if node.type in _JS_FIELDS and _js_function_value(
            node.child_by_field_name("value")
        ):
            # A class field holding a function (`fetch = async () => {}`)
            # declares a method: its body's calls are the field's.
            kind = "Method"
            name_node = node.child_by_field_name(_JS_FIELDS[node.type])
        if script and not scope and node.type == "assignment_expression":
            # CommonJS exports a function by assigning it to a member of the
            # module's exports (`exports.list = (req, res) => {}`,
            # `module.exports.list = function () {}`): it declares `list`.
            left = node.child_by_field_name("left")
            owner = left.child_by_field_name("object") if left is not None else None
            if (
                owner is not None
                and left.type == "member_expression"
                and _js_function_value(node.child_by_field_name("right"))
                and content[owner.start_byte : owner.end_byte]
                in (b"exports", b"module.exports")
            ):
                kind = "Function"
                name_node = left.child_by_field_name("property")
        if node.type == "property_signature" and _function_typed(node):
            # An interface member typed as a function (`run: () => void`)
            # declares a method: classes implement it with methods, and a
            # call of it runs theirs.
            kind = "Method"
            name_node = node.child_by_field_name("name")
        if node.type == "type_alias_statement":
            # Python's `type Name = ...` and `type Name[T] = ...` (PEP 695).
            name_node = node.child_by_field_name("left")
            while name_node is not None and name_node.type != "identifier":
                name_node = next(iter(name_node.named_children), None)
            kind = "TypeAlias" if name_node is not None else None
        if node.type == "type_spec":
            kind = _GO_TYPE_KINDS.get(
                getattr(node.child_by_field_name("type"), "type", None), "Type"
            )
        if node.type == "impl_item":
            implemented = _rust_impl_type(node, content)
            if implemented is not None:
                scope = (*scope, implemented)
        kind = _rust_kind(node, kind)
        if name_node is not None:
            name = content[name_node.start_byte : name_node.end_byte].decode("utf-8")
            if name.startswith("r#"):
                name = name[2:]  # A Rust raw identifier names the bare word.
            if script and name_node.type == "string" and node.type in _QUOTABLE_MEMBERS:
                # A member keyed by a string literal (`'settings.changed':
                # ...`) is named by the string: `'x'` and `x` are one key.
                name = name[1:-1]
            symbol = ".".join((*scope, name))
            if node.type == "method_declaration" and node.child_by_field_name(
                "receiver"
            ):
                # A Go method belongs to its receiver type, not to a scope.
                receiver = _go_receiver(node, content)
                symbol = f"{receiver}.{name}" if receiver else name
            if node.type == "function_definition" and in_class:
                kind = "Method"
            ordinal = ordinals.get((symbol, kind), 0)
            ordinals[(symbol, kind)] = ordinal + 1
            parameters = node.child_by_field_name("parameters")
            arity = {}
            if (
                parameters is not None
                and parameters.type == "formal_parameters"
                and file.endswith(".java")
            ):
                # Java; a receiver parameter (``Outer this``) is not counted.
                declared = [
                    c
                    for c in parameters.named_children
                    if c.type in {"formal_parameter", "spread_parameter"}
                ]
                own = _java_type_variables(node, content, 1)
                variables = {
                    **dict.fromkeys(_java_type_variables(node.parent, content), "*"),
                    **dict.fromkeys(own, "?"),
                }
                arity = {
                    "parameters": len(declared),
                    "variadic": bool(declared)
                    and declared[-1].type == "spread_parameter",
                    "parameter_types": tuple(
                        _java_parameter_type(c, content, variables) for c in declared
                    ),
                }
                if _java_private(node, content):
                    arity["private"] = True
                body = node.parent
                if (
                    body is not None
                    and body.type == "class_body"
                    and body.parent is not None
                    and body.parent.type == "enum_constant"
                ):
                    arity["constant_body"] = True
                if node.type == "method_declaration":
                    returned = _java_declared_type(
                        node.child_by_field_name("type"), None, content
                    )
                    if returned is not None and returned.split(".")[0] not in variables:
                        arity["result_type"] = returned
            elif file.endswith(".java") and node.type in {
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
            }:
                statics = _java_static_fields(node, content)
                if statics:
                    arity = {"fields": statics}
                declared = _java_field_names(node, content)
                if declared:
                    arity = {**(arity or {}), "properties": declared}
            elif node.type == "annotation_type_element_declaration":
                arity = {"parameters": 0}
            elif node.type == "macro_definition":
                arity = {"macro_export": _rust_macro_export(node)}
            elif node.type == "function_item":
                returned = _rust_result_type(node, content)
                if returned is not None:
                    arity = {"result_type": returned}
            elif node.type == "function_definition" and _python_overload(node, content):
                arity = {"overload": True}
            elif script and _ts_overload(node, name, content):
                arity = {"overload": True}
                if any(c.type == "static" for c in node.children):
                    arity["static"] = True
            elif node.type in {"method_definition", *_JS_FIELDS} and any(
                c.type == "static" for c in node.children
            ):
                arity = {"static": True}
            elif script and _js_default_export(node, name, defaults):
                arity = {"default_export": True}
            if script and aliases.get(name) and _js_top_level(node):
                arity = {**arity, "export_aliases": aliases[name]}
            if script and kind == "Class":
                properties = _js_properties(node, content)
                if properties:
                    arity = {**arity, "properties": properties}
                if types is None:
                    types = _js_type_names(tree.root_node, content)
                fields = _js_fields(node, content, types)
                if fields:
                    arity = {**arity, "fields": fields}
            if node.type == "function_definition" and file.endswith(".py"):
                returned = node.child_by_field_name("return_type")
                written = (
                    _python_annotation(returned, content)
                    if returned is not None
                    else None
                )
                if written is not None:
                    arity = {**arity, "result_type": written}
            if node.type == "class_definition" and file.endswith(".py"):
                fields = _python_fields(node, content)
                if fields:
                    arity = {**arity, "fields": fields}
            if file.endswith(".go"):
                if node.type in {
                    "function_declaration",
                    "method_declaration",
                    "method_elem",
                }:
                    arity = {
                        "result_type": _go_result_type(node, content),
                        "signature": _go_signature(node, content),
                    }
                elif kind == "Interface":
                    arity = {"embeds": _go_embeds(node, content)}
                elif kind == "Struct":
                    arity = {"fields": _go_fields(node, content)}
                elif kind == "Type":
                    underlying = _go_type(
                        node.child_by_field_name("type"),
                        content,
                        _go_type_parameters(node, content),
                    )
                    written = node.child_by_field_name("type")
                    if underlying is not None and (
                        underlying.startswith("[]")
                        or getattr(written, "type", None)
                        in {"type_identifier", "qualified_type", "generic_type"}
                    ):
                        arity = {"underlying_type": underlying}
            definition = Definition(
                id=identifier(repository_id, file, symbol, kind, ordinal),
                file=file,
                symbol=symbol,
                kind=kind,
                line=node.start_point.row + 1,
                column=node.start_point.column,
                end_line=node.end_point.row + 1,
                end_column=node.end_point.column,
                **arity,
            )
            definitions.append(definition)
            if nodes is not None:
                nodes[definition.id] = (node, name_node)
            scope = (*scope, name)
            in_class = kind == "Class"
            owner = symbol
        elif script and node.type == "property_signature":
            # The members of an object type held by a member (`'/v1/rooms':
            # { GET: ... }`) belong to that member.
            member = _object_typed_member(node, content)
            if member is not None:
                scope = (*scope, member)
        stack.extend(
            (child, scope, in_class, owner) for child in reversed(children(node))
        )
    return definitions


# Members whose key may be written as a string literal.
_QUOTABLE_MEMBERS = frozenset(
    (
        "property_signature",
        "method_signature",
        "abstract_method_signature",
        "method_definition",
        "public_field_definition",
        "field_definition",
        "pair",
    )
)


def _object_typed_member(node, content):
    """The name of a TypeScript property signature whose type is an object
    type literal (``'/v1/rooms': { GET: ... }``), unquoted; else None."""
    annotation = node.child_by_field_name("type")
    value = (
        annotation.named_children[0]
        if annotation is not None and annotation.named_children
        else None
    )
    name = node.child_by_field_name("name")
    if value is None or value.type != "object_type" or name is None:
        return None
    written = content[name.start_byte : name.end_byte].decode("utf-8")
    return written[1:-1] if name.type == "string" else written


# C: declarators that wrap the declared name.
_C_WRAPPERS = {
    "pointer_declarator",
    "parenthesized_declarator",
    "attributed_declarator",
    "array_declarator",
    "function_declarator",
}
_C_SPECIFIERS = {
    "struct_specifier": "Struct",
    "union_specifier": "Union",
    "enum_specifier": "Enum",
}


def _c_prefixed_name(node):
    """The name of a function declared after a macro the grammar does not
    know (``API int f(...)``, ``API int (f)(...)``), from the shape the
    grammar gives it; None for any other function declarator.

    ``API T f(...)`` with ``T`` a type name parses as the declarator ``T``
    with ``f`` in an error node before the parameters. ``API int (f)(...)``
    parses as a function declarator applied to ``int(f)``, which C does not
    allow without parentheses: the name is the inner list's one type.
    """
    error = next((c for c in node.children if c.type == "ERROR"), None)
    if (
        error is not None
        and len(error.named_children) == 1
        and error.named_children[0].type == "identifier"
    ):
        return error.named_children[0]
    inner = node.child_by_field_name("declarator")
    parameters = inner.child_by_field_name("parameters") if inner else None
    entries = parameters.named_children if parameters is not None else []
    if (
        len(entries) == 1
        and entries[0].type == "parameter_declaration"
        and entries[0].child_by_field_name("declarator") is None
        and getattr(entries[0].child_by_field_name("type"), "type", None)
        == "type_identifier"
    ):
        return entries[0].child_by_field_name("type")
    return None


def _c_declared_name(declarator, kinds):
    """The identifier a C declarator declares and the declarator holding it
    (parentheses aside), when the identifier is of ``kinds``; else None."""
    node, holder = declarator, None
    while node is not None and node.type in _C_WRAPPERS:
        if node.type == "parenthesized_declarator":
            # `(name)` groups; the declarator around it holds the name.
            node = next(iter(node.named_children), None)
            continue
        if node.type == "function_declarator":
            recovered = _c_prefixed_name(node)
            if recovered is not None:
                return recovered, node
        holder, node = node, node.child_by_field_name("declarator")
    if node is None or node.type not in kinds:
        return None
    return node, holder


def _c_static(node, content):
    """Whether a C function declaration or definition is declared
    ``static``."""
    return any(
        c.type == "storage_class_specifier" and _text(c, content) == "static"
        for c in node.children
    )


def _c_locals(function, content):
    """The names a C function definition's parameters and the declarations
    in its body declare, whatever their kind."""
    found = set()
    declarator = function.child_by_field_name("declarator")
    stack = [declarator, function.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if node.type in {"parameter_declaration", "declaration"}:
            for d in node.children_by_field_name("declarator"):
                declared = d
                while declared is not None and declared.type != "identifier":
                    declared = (
                        declared.child_by_field_name("declarator")
                        if declared.type != "parenthesized_declarator"
                        else next(iter(declared.named_children), None)
                    )
                if declared is not None:
                    found.add(_text(declared, content))
        stack.extend(node.named_children)
    return found


def extract_c_call_sites(
    tree, content: bytes, repository_id: str, file: str, definitions
) -> list[CallSite]:
    """C calls ``f(...)`` of a plain name, in every preprocessor branch,
    each with the function definition around it. ``shadowed`` is True when
    a parameter or declaration of that function declares the name (a
    pointer to a function, or a prototype written in the body), or a
    declaration at file scope declares it as a variable."""
    functions = sorted(
        (
            ((d.line, d.column), (d.end_line, d.end_column), d.id)
            for d in definitions
            if d.file == file
        ),
        reverse=True,
    )
    sites, ordinals, scopes = [], {}, {}
    # File-scope variables, pointers to functions among them.
    variables = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "function_definition":
            continue
        if node.type == "declaration":
            for declarator in node.children_by_field_name("declarator"):
                if declarator.type == "init_declarator":
                    declarator = declarator.child_by_field_name("declarator")
                declared = _c_declared_name(declarator, {"identifier"})
                if declared is not None and getattr(declared[1], "type", None) != (
                    "function_declarator"
                ):
                    variables.add(_text(declared[0], content))
            continue
        stack.extend(node.named_children)
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type == "function_definition":
            scopes[node.id] = _c_locals(node, content)
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        if function is None or function.type != "identifier":
            continue
        callee = _text(function, content)
        start = (node.start_point.row + 1, node.start_point.column)
        end = (node.end_point.row + 1, node.end_point.column)
        caller = next((i for s, e, i in functions if s <= start and end <= e), None)
        outer = node.parent
        while outer is not None and outer.type != "function_definition":
            outer = outer.parent
        ordinal = ordinals.get(callee, 0)
        ordinals[callee] = ordinal + 1
        sites.append(
            CallSite(
                id=identifier(repository_id, file, callee, "Call", ordinal),
                file=file,
                callee=callee,
                kind="call",
                line=start[0],
                column=start[1],
                end_line=end[0],
                end_column=end[1],
                caller_id=caller,
                shadowed=True
                if callee in variables
                or (outer is not None and callee in scopes.get(outer.id, ()))
                else None,
            )
        )
    return sites


def extract_c(
    tree, content: bytes, repository_id: str, file: str, *, nodes=None
) -> list[Definition]:
    """C declarations at file scope, in source order, in every preprocessor
    branch: functions (definitions and prototypes), named structs, unions
    and enums that have a body, typedef names, and macros wherever they are
    defined. Names are not qualified: C has one file scope. A macro the
    grammar could not read (it contains an error node) is left out. ``nodes`` receives id -> (node, name).
    """
    found, ordinals = [], {}

    def add(node, name_node, kind):
        name = _text(name_node, content)
        ordinal = ordinals.get((name, kind), 0)
        ordinals[(name, kind)] = ordinal + 1
        flags = {}
        if kind == "Function":
            if _c_static(node, content):
                flags["static"] = True
            if node.type != "function_definition":
                flags["prototype"] = True
        definition = Definition(
            id=identifier(repository_id, file, name, kind, ordinal),
            file=file,
            symbol=name,
            kind=kind,
            line=node.start_point.row + 1,
            column=node.start_point.column,
            end_line=node.end_point.row + 1,
            end_column=node.end_point.column,
            **flags,
        )
        found.append(definition)
        if nodes is not None:
            nodes[definition.id] = (node, name_node)

    def macro(node):
        # A definition the grammar could not read (a comment in a continued
        # line) may take a later word for its name.
        if not node.has_error:
            add(node, node.child_by_field_name("name"), "Macro")

    def specifiers(node):
        """Structs, unions and enums with a body written in a type, at any
        depth of member declarations (C does not scope them)."""
        stack = [node]
        while stack:
            current = stack.pop()
            kind = _C_SPECIFIERS.get(current.type)
            if kind is not None:
                name = current.child_by_field_name("name")
                if name is not None and current.child_by_field_name("body"):
                    add(current, name, kind)
                body = current.child_by_field_name("body")
                if body is not None and kind != "Enum":
                    stack.extend(
                        member.child_by_field_name("type")
                        for member in reversed(body.named_children)
                        if member.type == "field_declaration"
                        and member.child_by_field_name("type") is not None
                    )

    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in {"translation_unit", "linkage_specification", "ERROR"} or (
            node.type.startswith("preproc_")
            and node.type not in {"preproc_def", "preproc_function_def"}
        ):
            stack.extend(reversed(node.named_children))
            continue
        if node.type == "declaration_list":
            stack.extend(reversed(node.named_children))
            continue
        if node.type in {"preproc_def", "preproc_function_def"}:
            macro(node)
            continue
        kind = node.child_by_field_name("type")
        if kind is not None and node.type in {
            "function_definition",
            "declaration",
            "type_definition",
        }:
            specifiers(kind)
        if node.type == "function_definition":
            declared = _c_declared_name(
                node.child_by_field_name("declarator"), {"identifier"}
            )
            if declared is not None and getattr(declared[1], "type", None) == (
                "function_declarator"
            ):
                add(node, declared[0], "Function")
            elif node.child_by_field_name("body") is not None:
                # `namespace n {` in a C++ branch reads as a definition with
                # no parameters; its body holds file-scope items.
                stack.extend(reversed(node.child_by_field_name("body").named_children))
                continue
        elif (
            node.type in {"function_declarator", "pointer_declarator"}
            and node.parent is not None
            and node.parent.type == "ERROR"
        ):
            # A function's declarator standing alone in text the grammar
            # could not parse: its type and body are siblings.
            declared = _c_declared_name(node, {"identifier"})
            if declared is not None and getattr(declared[1], "type", None) == (
                "function_declarator"
            ):
                add(node, declared[0], "Function")
        elif node.type == "declaration":
            for declarator in node.children_by_field_name("declarator"):
                declared = _c_declared_name(declarator, {"identifier"})
                # A prototype; a pointer to a function is a variable.
                if (
                    declared is not None
                    and declared[1] is not None
                    and (declared[1].type == "function_declarator")
                ):
                    add(node, declared[0], "Function")
        elif node.type == "type_definition":
            for declarator in node.children_by_field_name("declarator"):
                declared = _c_declared_name(declarator, {"type_identifier"})
                if declared is not None:
                    add(node, declared[0], "TypeAlias")
        elif node.type in _C_SPECIFIERS:
            specifiers(node)
        # A macro defined inside an item (a function body, a struct's
        # members) is defined for the rest of the file.
        inner = list(reversed(node.named_children))
        while inner:
            current = inner.pop()
            if current.type in {"preproc_def", "preproc_function_def"}:
                macro(current)
            else:
                inner.extend(reversed(current.named_children))
    return found


# `class API Name {` and `class API Name : Base {`: C++ allows no word
# between a class key and the class's name, so the first word is a macro
# (an export or visibility attribute). Comments and literals are skipped.
_CPP_CLASS_MACRO = re.compile(
    rb"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'"
    rb"|\b(?:class|struct|union)\s+(?P<macro>[A-Za-z_]\w*)"
    rb"(?=\s+(?!final\b)[A-Za-z_]\w*\s*(?:final\s*)?[:{])"
    # A line holding only an upper-case name with an underscore
    # (`FMT_BEGIN_EXPORT`, `FMT_CONSTEXPR` before a declaration on the next
    # line): a macro, which the grammar would read as a type.
    rb"|(?:(?<=\n)|\A)[ \t]*(?P<line>[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)[ \t]*(?=\r?\n|\Z)"
    # The same name before a constructor or destructor on its line
    # (`FMT_CONSTEXPR explicit checker(...) : a(1) {`): read as a return
    # type, it makes the member initializers a parse error that ends the
    # class early.
    rb"|(?:(?<=\n)|\A)[ \t]*(?P<ctor>[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)"
    rb"(?=[ \t]+(?:(?:explicit|constexpr|inline)[ \t]+)*~?[A-Za-z_]\w*[ \t]*\()",
    re.DOTALL,
)


def prepare_source(language: str, content: bytes) -> bytes:
    """The text the grammar parses. For C++, a macro between a class key
    and the class's name (``class API Name {``) and a line holding only an
    upper-case macro name are replaced with spaces, so offsets, lines and
    every other byte are kept; other languages are parsed as written."""
    if language != "cpp":
        return content

    def blank(match):
        group = next((g for g in ("macro", "line", "ctor") if match.group(g)), None)
        if group is None:  # a comment or literal
            return match.group(0)
        start, end = match.span(group)
        whole = match.group(0)
        offset = start - match.start()
        return whole[:offset] + b" " * (end - start) + whole[offset + end - start :]

    return _CPP_CLASS_MACRO.sub(blank, content)


# `class` written as an attribute name: after a blank, before `=`.
_JSX_CLASS = re.compile(rb"(?<=\s)class(?=\s*=[^=>])")


def component_reader(file):
    """The module reading components like ``file`` (``vue_sfc`` for
    ``.vue``, ``svelte_sfc`` for ``.svelte``), or None for any other file."""
    file = str(file)
    if file.endswith(".vue"):
        from deepthought.analysis.adapters.frameworks.vue import sfc as vue_sfc

        return vue_sfc
    if file.endswith(".svelte"):
        from deepthought.analysis.adapters.frameworks.svelte import sfc as svelte_sfc

        return svelte_sfc
    return None


def script_source(file, content: bytes):
    """(suffix, source): what ``make_parser`` and ``parse_source`` read the
    file ``file`` with ``content`` as. A Vue (``.vue``) or Svelte
    (``.svelte``) component is read as its script blocks, every other byte
    blanked (``embedded_scripts.script_source``), in TypeScript, or TSX when a block
    is written in TSX or JSX; every offset of a block is the component's
    own. Any other file is itself."""
    reader = component_reader(file)
    if reader is None:
        return PurePosixPath(str(file)).suffix, content
    component = reader.component(content)
    return (
        ".tsx" if component.jsx else ".ts",
        embedded_scripts.script_source(content, component),
    )


def parse_source(parser, language: str, suffix: str, content: bytes):
    """The tree of ``content`` (``read_source`` without the rows it read
    as blank)."""
    return read_source(parser, language, suffix, content)[0]


# A Go top-level declaration starts a line (gofmt writes them at column 0).
_GO_TOP = re.compile(rb"^(?:func|type|var|const|import)\b", re.M)
_GO_DECLARATIONS = {
    "function_declaration",
    "method_declaration",
    "type_declaration",
    "var_declaration",
    "const_declaration",
    "import_declaration",
}


def _go_swallowing(tree, starts):
    """The first top-level node that loses declarations, or None: an error
    node (it holds a declaration the grammar could not close), or a node
    with an error that spans the start of a later top-level declaration."""
    for child in tree.root_node.children:
        if child.type == "ERROR":
            return child
        if child.has_error and any(
            child.start_byte < at < child.end_byte for at in starts
        ):
            return child
    return None


def _first_error_row(node, skip):
    """The row of the first innermost error or missing node under ``node``
    on a row not in ``skip`` (the declaration's own first row, rows already
    read as blank)."""
    stack = [node]
    while stack:
        current = stack.pop()
        inner = [c for c in current.children if c.has_error or c.is_missing]
        if (
            (current.type == "ERROR" or current.is_missing)
            and not [c for c in current.children if c.has_error]
            and current.start_point.row not in skip
        ):
            return current.start_point.row
        stack.extend(reversed(inner))
    return None


def _go_recovered(parser, tree, source):
    """(tree, rows): a Go grammar that lags the language (tree-sitter-go
    0.25 rejects Go 1.26's ``new(expr)``) can read the error as an
    unclosed construct that swallows every declaration after it. While a
    top-level node with an error spans the start of a later top-level
    declaration (a line starting ``func``, ``type``, ``var``, ``const`` or
    ``import``), the row of its first innermost error is read as blank
    (line breaks kept, so every offset stays) and the source parsed again.
    A top-level error node (a declaration the grammar could not close) is
    read the same way. The tree is used when it holds more top-level
    declarations; ``rows``
    are the rows read as blank, for the run's diagnostics."""
    starts = [m.start() for m in _GO_TOP.finditer(source)]
    repaired, rows, current = bytearray(source), [], tree
    lines = source.split(b"\n")
    offsets, offset = [], 0
    for line in lines:
        offsets.append(offset)
        offset += len(line) + 1
    for _ in range(len(lines)):
        node = _go_swallowing(current, starts)
        if node is None:
            break
        row = _first_error_row(node, {node.start_point.row, *rows})
        if row is None:
            break
        rows.append(row)
        for index in range(offsets[row], offsets[row] + len(lines[row])):
            if repaired[index] not in (0x0A, 0x0D):
                repaired[index] = 0x20
        current = parser.parse(bytes(repaired))

    def declared(t):
        return sum(1 for c in t.root_node.children if c.type in _GO_DECLARATIONS)

    if rows and declared(current) > declared(tree):
        return current, sorted(rows)
    return tree, []


def read_source(parser, language: str, suffix: str, content: bytes):
    """(tree, rows): the tree of ``content``, parsed from ``prepare_source``,
    and the rows read as blank to parse what follows them (Go, below). In a
    TypeScript file (not TSX) the grammar reads a type member that starts
    a line with ``<`` (a generic call signature, ``<T>(x: T): T``) after a
    member without a separator as part of that member's type, and fails.
    So the blank before each such ``<`` on a line an innermost error spans
    (or ends the line before) is read as ``;``, which keeps every offset,
    and that tree is used when it has fewer errors. JavaScript JSX
    attributes named ``class`` are read the same way (below). A Vue
    component is read as ``script_source`` gives it."""
    source = prepare_source(language, content)
    tree = parser.parse(source)
    if not tree.root_node.has_error:
        return tree, []
    if language == "go":
        return _go_recovered(parser, tree, source)
    return _repaired(parser, language, suffix, tree, source), []


def _repaired(parser, language, suffix, tree, source):
    if language == "javascript":
        # The JavaScript grammar rejects the JSX attribute name `class`
        # (`<div class="a">`, as Preact and Solid write it), and the error
        # can swallow the whole file. The name is read as `klass`, which
        # keeps every offset; that tree is used when it has fewer errors.
        repaired = _JSX_CLASS.sub(b"klass", source)
        if repaired == source:
            return tree
        candidate = parser.parse(repaired)
        return candidate if _error_rows(candidate)[0] < _error_rows(tree)[0] else tree
    if language == "python":
        # The grammar has no type-parameter defaults (PEP 696:
        # ``class C[T, D = Any]``) and no lazy imports (PEP 810: ``lazy
        # import x``, ``lazy from x import y``). Each default and each
        # ``lazy`` keyword is read as blanks, which keeps every offset (a
        # lazy import is then an ordinary import); that tree is used when
        # it has fewer errors.
        repaired = _PYTHON_LAZY_IMPORT.sub(
            rb"\1    ", _python_type_parameter_defaults(source)
        )
        if repaired == source:
            return tree
        candidate = parser.parse(repaired)
        return candidate if _error_rows(candidate)[0] < _error_rows(tree)[0] else tree
    if language != "typescript":
        return tree
    tree, source = _tagged_template_types(parser, tree, source)
    if suffix == ".tsx" or not tree.root_node.has_error:
        return tree
    errors = _error_rows(tree)
    repaired, offset = bytearray(source), 0
    for row, line in enumerate(source.split(b"\n")):
        indent = len(line) - len(line.lstrip(b" \t"))
        if indent and line[indent : indent + 1] == b"<" and row in errors[1]:
            repaired[offset + indent - 1] = ord(";")
        offset += len(line) + 1
    if repaired == source:
        return tree
    candidate = parser.parse(bytes(repaired))
    return candidate if _error_rows(candidate)[0] < errors[0] else tree


# The soft keyword of a lazy import statement, at the start of a line.
_PYTHON_LAZY_IMPORT = re.compile(rb"(?m)^([ \t]*)lazy(?=[ \t]+(?:import|from)[ \t])")
_PYTHON_TYPE_PARAMETERS = re.compile(rb"\b(?:class|def|type)[ \t]+\w+[ \t]*\[")


def _python_type_parameter_defaults(source):
    """``source`` with the default of each type parameter of a class,
    function or type alias header (``= Any`` in ``class C[T, D = Any]``)
    replaced by blanks. Brackets, parentheses and strings inside a default
    are skipped over; line breaks are kept."""
    out = bytearray(source)
    for match in _PYTHON_TYPE_PARAMETERS.finditer(source):
        depth, i, blanking, quote = 0, match.end(), False, None
        while i < len(source):
            ch = source[i : i + 1]
            if quote:
                if ch == b"\\":
                    if blanking:
                        out[i] = 32
                    i += 1
                elif ch == quote:
                    quote = None
            elif ch in (b"'", b'"'):
                quote = ch
            elif ch in (b"[", b"(", b"{"):
                depth += 1
            elif ch in (b")", b"}"):
                depth -= 1
            elif ch == b"]":
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0 and ch == b",":
                blanking = False
            elif depth == 0 and ch == b"=":
                blanking = True
            if blanking and ch not in (b"\n", b"\r") and i < len(out):
                out[i] = 32
            i += 1
    return bytes(out)


def _tagged_template_types(parser, tree, source):
    """(tree, source): the grammar fails on a tagged template with some
    type arguments (``sql<{ a: string }>`...` ``, ``sql<string[]>`...` ``). The
    type arguments before each such template, on a row an innermost error
    spans, are read as blanks (line breaks kept, so every offset stays),
    and that tree is used when it has fewer errors."""
    errors = _error_rows(tree)
    repaired = bytearray(source)
    position = source.find(b">`")
    while position != -1:
        depth, start = 0, position
        while start >= 0 and position - start < 4000:
            character = source[start : start + 1]
            if character == b">":
                depth += 1
            elif character == b"<":
                depth -= 1
                if depth == 0:
                    break
            elif character == b"`":
                start = -1
                break
            start -= 1
        before = source[start - 1 : start] if start > 0 else b""
        row = source.count(b"\n", 0, position)
        if (
            start > 0
            and depth == 0
            and (before.isalnum() or before in (b"_", b"$"))
            and row in errors[1]
        ):
            for index in range(start, position + 1):
                if repaired[index] not in (0x0A, 0x0D):
                    repaired[index] = 0x20
        position = source.find(b">`", position + 1)
    if repaired == source:
        return tree, source
    candidate = parser.parse(bytes(repaired))
    if _error_rows(candidate)[0] < errors[0]:
        return candidate, bytes(repaired)
    return tree, source


def _error_rows(tree):
    """``(count, rows)``: the number of error and missing nodes in ``tree``,
    and the rows each innermost one spans, with the row after it."""
    count, rows, stack = 0, set(), [tree.root_node]
    while stack:
        node = stack.pop()
        if not node.has_error:
            continue
        inner = [c for c in node.children if c.has_error]
        if node.type == "ERROR" or node.is_missing:
            count += 1
            if not inner:
                rows.update(range(node.start_point.row, node.end_point.row + 2))
        stack.extend(inner)
    return count, rows


# C++: declarators that wrap the declared name, beyond C's.
_CPP_WRAPPERS = _C_WRAPPERS | {"reference_declarator"}
_CPP_CLASSES = {
    "class_specifier": "Class",
    "struct_specifier": "Struct",
    "union_specifier": "Union",
    "enum_specifier": "Enum",
}
_CPP_NAMES = {
    "identifier",
    "field_identifier",
    "type_identifier",
    "namespace_identifier",
    "destructor_name",
    "operator_name",
    "operator_cast",
    "qualified_identifier",
    "template_function",
    "template_type",
}


def _cpp_name(node, content):
    """The scope written before a C++ name and the name's last part, as
    (scope parts, name text, name node): ``n::C<int>::C`` gives
    (["n", "C"], "C", node of the last ``C``). Operators are spelled as clang
    spells them (``operator==``, ``operator new``)."""
    scope = []
    while node.type == "qualified_identifier":
        written = node.child_by_field_name("scope")
        if written is not None:
            if written.type in {"template_type", "template_function"}:
                written = written.child_by_field_name("name")
            scope.append(_text(written, content))
        node = node.child_by_field_name("name")
        if node is None:
            return None
    if node.type in {"template_type", "template_function"}:
        node = node.child_by_field_name("name")
    if node is None:
        return None
    text = _text(node, content)
    if node.type == "destructor_name":
        text = "~" + text.lstrip("~").strip()
    elif node.type == "operator_name":
        text = re.sub(r"\s+", "", text)
        text = re.sub(r"^operator(?=[A-Za-z_])", "operator ", text)
    elif node.type == "operator_cast":
        # `operator const char*() const`: the type runs to the parameters.
        end, stack = node.end_byte, [node]
        while stack:
            current = stack.pop()
            if current.type == "parameter_list":
                end = min(end, current.start_byte)
            else:
                stack.extend(current.named_children)
        cast = content[node.start_byte : end].decode("utf-8")
        text = "operator " + re.sub(r"\s+", " ", cast.removeprefix("operator")).strip()
    return scope, text, node


def _cpp_function(declarator):
    """The name a C++ function declarator declares, when the declarator is a
    function's (not a pointer to one); else None."""
    node, holder = declarator, None
    while node is not None and node.type in _CPP_WRAPPERS:
        if node.type == "parenthesized_declarator":
            node = next(iter(node.named_children), None)
            continue
        if node.type == "function_declarator":
            recovered = _c_prefixed_name(node)
            if recovered is not None:
                return recovered
        error = next((c for c in node.named_children if c.type == "ERROR"), None)
        if error is not None and len(error.named_children) == 1:
            # `int *f() LOCKS(m)` and `int *x GUARDED_BY(m)`: what is
            # declared is in an error node and the macro reads as the
            # declarator (see _cpp_declarators).
            node = error.named_children[0]
            continue
        holder, node = (
            node,
            node.child_by_field_name("declarator")
            or next(
                # `T& f()` holds its declarator in no field.
                (c for c in node.named_children if c.type in _CPP_WRAPPERS),
                None,
            ),
        )
    if node is not None and node.type == "operator_cast":
        return node
    if (
        node is None
        or node.type not in _CPP_NAMES
        or getattr(holder, "type", None) != "function_declarator"
    ):
        return None
    return node


def _cpp_declarators(node):
    """The declarators of a declaration. ``void f() LOCKS(m);`` parses with
    the function's declarator in an error node and the macro as the
    declarator: when an error node holds one declarator, that is the one
    declared. ``API T f();`` puts the type ``T`` in the error node and keeps
    ``f``, so ``int x GUARDED_BY(m);``, which has the same shape, reads as a
    function ``GUARDED_BY``.

    Two shapes declare no function. A class defined in the declaration
    (``class C {...} f();``) cannot be a function's return type in C++, so
    its declarators are text after a body the grammar closed early. A
    declarator after a bit-field width (``F() : size_(n), cap_(n) {}``, a
    constructor's member initializers after a macro the grammar does not
    know) is not a function either.
    """
    written = node.child_by_field_name("type")
    if (
        written is not None
        and written.type in _CPP_CLASSES
        and written.child_by_field_name("body") is not None
    ):
        return []
    declarators = node.children_by_field_name("declarator")
    width = next((c for c in node.children if c.type == "bitfield_clause"), None)
    if width is not None:
        declarators = [d for d in declarators if d.start_byte < width.start_byte]
    errors = [c for c in node.children if c.type == "ERROR"]
    if (
        len(declarators) == 1
        and len(errors) == 1
        and [c.type in _CPP_WRAPPERS for c in errors[0].named_children] == [True]
    ):
        return [errors[0].named_children[0]]
    return declarators


def _cpp_names_class(declarator, scope, content) -> bool:
    """Whether a function declarator declares a constructor of the class
    whose symbol ends ``scope`` (empty in an unnamed class)."""
    name = declarator.child_by_field_name("declarator")
    return name is not None and bool(scope) and _text(name, content) == scope[-1]


def extract_cpp(
    tree, content: bytes, repository_id: str, file: str, *, nodes=None
) -> list[Definition]:
    """C++ declarations outside function bodies, in source order, in every
    preprocessor branch: namespaces, classes, structs, unions and enums with
    a body, functions and methods (definitions and prototypes), type aliases
    (``typedef`` and ``using``), and macros wherever they are defined.

    Symbols join the enclosing namespaces and classes and the scope written
    before a name with ``.``. A function is a Method when it is declared in
    a class body or its name is written with a scope (``C::f``) whose last
    part is not a namespace the file opens; the written scope is not looked
    up further, so ``n::f`` in a file that never opens ``n`` is a Method. A friend function is declared in the namespace around
    its class. Anonymous namespaces and unnamed types add no scope.
    ``nodes`` receives id -> (node, name).
    """
    found, ordinals = [], {}

    def add(node, name_node, scope, name, kind):
        symbol = ".".join((*scope, name))
        ordinal = ordinals.get((symbol, kind), 0)
        ordinals[(symbol, kind)] = ordinal + 1
        definition = Definition(
            id=identifier(repository_id, file, symbol, kind, ordinal),
            file=file,
            symbol=symbol,
            kind=kind,
            line=node.start_point.row + 1,
            column=node.start_point.column,
            end_line=node.end_point.row + 1,
            end_column=node.end_point.column,
        )
        found.append(definition)
        if nodes is not None:
            nodes[definition.id] = (node, name_node)

    def macros(node):
        # A macro defined inside an item is defined for the rest of the file.
        inner = [node]
        while inner:
            current = inner.pop()
            if current.type in {"preproc_def", "preproc_function_def"}:
                if not current.has_error:
                    name = current.child_by_field_name("name")
                    add(current, name, (), _text(name, content), "Macro")
            else:
                inner.extend(reversed(current.named_children))

    def function(node, declarator, scope, in_class):
        name = _cpp_function(declarator)
        if name is None:
            return False
        parts = _cpp_name(name, content)
        if parts is None:
            return False
        written, text, name_node = parts
        method = in_class or (written and written[-1] not in namespaces)
        add(
            node,
            name_node,
            (*scope, *written),
            text,
            "Method" if method else "Function",
        )
        return True

    # Namespaces this file opens: `void n::f() {}` with `n` one of them is
    # a function, any other written scope is taken to be a class.
    namespaces, pending = set(), [tree.root_node]
    while pending:
        current = pending.pop()
        if current.type == "namespace_identifier" and (
            current.parent.type
            in {"namespace_definition", "nested_namespace_specifier"}
        ):
            namespaces.add(_text(current, content))
        pending.extend(current.named_children)

    # (node, scope, in a class body, scope of the innermost namespace)
    stack = [(tree.root_node, (), False, ())]
    while stack:
        node, scope, in_class, outer = stack.pop()
        kind = node.type
        if kind in {
            "translation_unit",
            "linkage_specification",
            "ERROR",
            "declaration_list",
            "template_declaration",
        } or (
            kind.startswith("preproc_")
            and kind not in {"preproc_def", "preproc_function_def"}
        ):
            stack.extend(
                (c, scope, in_class, outer) for c in reversed(node.named_children)
            )
            continue
        if kind == "friend_declaration":
            stack.extend(
                (c, outer, False, outer) for c in reversed(node.named_children)
            )
            continue
        if kind in {"preproc_def", "preproc_function_def"}:
            macros(node)
            continue
        if kind == "namespace_definition":
            name = node.child_by_field_name("name")
            inner = scope
            parts = (
                name.named_children
                if name is not None and name.type == "nested_namespace_specifier"
                else [name]
                if name is not None
                else []
            )
            for part in parts:
                add(node, part, inner, _text(part, content), "Namespace")
                inner = (*inner, _text(part, content))
            body = node.child_by_field_name("body")
            if body is not None:
                stack.extend(
                    (c, inner, False, inner) for c in reversed(body.named_children)
                )
            continue
        if kind in _CPP_CLASSES:
            body = node.child_by_field_name("body")
            if body is None:
                continue
            name = node.child_by_field_name("name")
            # `enum : unsigned {` parses with a missing name.
            parts = (
                _cpp_name(name, content)
                if name is not None and not name.is_missing
                else None
            )
            inner = scope
            if parts is not None:
                written, text, name_node = parts
                add(node, name_node, (*scope, *written), text, _CPP_CLASSES[kind])
                inner = (*scope, *written, text)
            # An enum's body holds enumerators, which are not declarations.
            stack.extend((c, inner, True, outer) for c in reversed(body.named_children))
            continue
        written = node.child_by_field_name("type")
        if written is not None and written.type in _CPP_CLASSES:
            # A type defined where it is used: `struct S {...} s;`.
            stack.append((written, scope, in_class, outer))
        if kind == "function_definition":
            function(node, node.child_by_field_name("declarator"), scope, in_class)
        elif (
            kind
            in {"function_declarator", "pointer_declarator", "reference_declarator"}
            and node.parent is not None
            and node.parent.type == "ERROR"
            # With nothing before it, `M(a, b);` is a macro's invocation,
            # unless it names the class it is in: a constructor
            # (`C(int n) : #if ...`).
            and (
                node.prev_named_sibling is not None
                or (in_class and _cpp_names_class(node, scope, content))
            )
        ):
            # A function's declarator standing alone in text the grammar
            # could not parse (see extract_c).
            function(node, node, scope, in_class)
        elif kind in {"declaration", "field_declaration"}:
            for declarator in _cpp_declarators(node):
                function(node, declarator, scope, in_class)
        elif kind == "type_definition":
            for declarator in node.children_by_field_name("declarator"):
                declared = _c_declared_name(declarator, {"type_identifier"})
                if declared is not None:
                    add(
                        node,
                        declared[0],
                        scope,
                        _text(declared[0], content),
                        "TypeAlias",
                    )
        elif kind == "alias_declaration":
            name = node.child_by_field_name("name")
            add(node, name, scope, _text(name, content), "TypeAlias")
        macros_in = [c for c in node.named_children if c is not written]
        for child in macros_in:
            macros(child)
    return found


_RUBY_SCOPES = {"class": "Class", "module": "Module"}


def _ruby_constant_path(node, content):
    """(names, absolute) of a class or module name: ``B::C`` gives
    (["B", "C"], False), ``::C`` gives (["C"], True)."""
    names = []
    while node is not None and node.type == "scope_resolution":
        names.append(_text(node.child_by_field_name("name"), content))
        node = node.child_by_field_name("scope")
        if node is None:
            return list(reversed(names)), True
    if node.type != "constant":
        return None
    names.append(_text(node, content))
    return list(reversed(names)), False


def extract_ruby(
    tree, content: bytes, repository_id: str, file: str, *, nodes=None
) -> list[Definition]:
    """Ruby modules, classes and methods, in source order.

    Symbols join the enclosing modules and classes and the path written in
    a name (``class B::C`` in ``module A`` is ``A.B.C``; ``::C`` starts at
    the top) with ``.``. A ``def`` in a class or module body, in its
    ``class << self`` or in a block written there (``included do``,
    ``Class.new do``) is a ``Method`` of that class or module, whether it
    defines an instance or a singleton method (``def self.m``); elsewhere it
    is a ``Function``. A ``def`` inside another method's body is not
    recorded. ``nodes`` receives id -> (node, name).
    """
    found, ordinals = [], {}

    def add(node, name_node, symbol, kind):
        ordinal = ordinals.get((symbol, kind), 0)
        ordinals[(symbol, kind)] = ordinal + 1
        definition = Definition(
            id=identifier(repository_id, file, symbol, kind, ordinal),
            file=file,
            symbol=symbol,
            kind=kind,
            line=node.start_point.row + 1,
            column=node.start_point.column,
            end_line=node.end_point.row + 1,
            end_column=node.end_point.column,
        )
        found.append(definition)
        if nodes is not None:
            nodes[definition.id] = (node, name_node)

    # (node, scope, inside a class or module body, inside a method body)
    stack = [(tree.root_node, (), False, False)]
    while stack:
        node, scope, in_type, in_def = stack.pop()
        kind = _RUBY_SCOPES.get(node.type)
        if kind is not None and in_def:
            # Ruby does not allow a class or module in a method body.
            continue
        if kind is not None:
            name = node.child_by_field_name("name")
            path = _ruby_constant_path(name, content) if name is not None else None
            if path is None:
                continue
            names, absolute = path
            inner = (*(() if absolute else scope), *names)
            last = name.child_by_field_name("name") if name.type != "constant" else name
            add(node, last, ".".join(inner), kind)
            stack.extend((c, inner, True, False) for c in reversed(node.named_children))
            continue
        if node.type in {"method", "singleton_method"}:
            name = node.child_by_field_name("name")
            if name is not None:
                text = _text(name, content)
                symbol = ".".join((*scope, text))
                # A receiver (`def obj.m`) makes it a method of that object.
                method = in_type or node.type == "singleton_method"
                add(node, name, symbol, "Method" if method else "Function")
            # A def in a method body defines its method when that method
            # runs, under the same scope.
            stack.extend(
                (c, scope, in_type, True) for c in reversed(node.named_children)
            )
            continue
        if node.type == "singleton_class":
            # `class << obj` opens the object's singleton class: its defs are
            # methods.
            stack.extend(
                (c, scope, True, in_def) for c in reversed(node.named_children)
            )
            continue
        stack.extend((c, scope, in_type, in_def) for c in reversed(node.named_children))
    return found


_PHP_TYPES = {
    "class_declaration": "Class",
    "interface_declaration": "Interface",
    "trait_declaration": "Trait",
    "enum_declaration": "Enum",
}


def extract_php(
    tree, content: bytes, repository_id: str, file: str, *, nodes=None
) -> list[Definition]:
    """PHP classes, interfaces, traits, enums, functions and methods, in
    source order.

    Symbols join the namespace (``namespace A\\B;`` up to the next
    namespace statement, or a braced ``namespace A\\B { }``) and the
    enclosing class-like declaration with ``.``. Declarations in a
    conditional block (``if (!function_exists('f')) { function f() {} }``)
    are recorded, and so are those in a function or method body or a
    closure: PHP declares them in the current namespace when that code runs,
    so their symbols are namespace-qualified. An anonymous class's methods
    are named by the path to the class (``N.C.make.handle`` for one in
    ``C::make``). ``nodes`` receives id -> (node, name).
    """
    found, ordinals = [], {}

    def add(node, name_node, symbol, kind):
        ordinal = ordinals.get((symbol, kind), 0)
        ordinals[(symbol, kind)] = ordinal + 1
        definition = Definition(
            id=identifier(repository_id, file, symbol, kind, ordinal),
            file=file,
            symbol=symbol,
            kind=kind,
            line=node.start_point.row + 1,
            column=node.start_point.column,
            end_line=node.end_point.row + 1,
            end_column=node.end_point.column,
        )
        found.append(definition)
        if nodes is not None:
            nodes[definition.id] = (node, name_node)

    def children(node, scope):
        """Each named child with its scope: a namespace statement scopes
        the statements after it."""
        items = []
        for child in node.named_children:
            if child.type == "namespace_definition":
                name = child.child_by_field_name("name")
                names = tuple(_text(name, content).split("\\")) if name else ()
                if child.child_by_field_name("body") is None:
                    scope = names
                    continue
                items.append((child, names, False))
                continue
            items.append((child, scope, False))
        return items

    # (node, scope, inside a class-like body, namespace, lexical path): a
    # function or class declared in a body goes to the namespace, and an
    # anonymous class's methods are named by the path to where it is.
    stack = [(n, s, t, s, s) for n, s, t in reversed(children(tree.root_node, ()))]
    while stack:
        node, scope, in_type, namespace, path = stack.pop()
        kind = _PHP_TYPES.get(node.type)
        if kind is not None:
            name = node.child_by_field_name("name")
            inner = (*scope, _text(name, content))
            add(node, name, ".".join(inner), kind)
            stack.extend(
                (c, inner, True, namespace, inner)
                for c in reversed(node.named_children)
            )
            continue
        if node.type == "anonymous_class":
            stack.extend(
                (c, path, True, namespace, path) for c in reversed(node.named_children)
            )
            continue
        if node.type in {"function_definition", "method_declaration"}:
            name = node.child_by_field_name("name")
            symbol = (*scope, _text(name, content))
            add(node, name, ".".join(symbol), "Method" if in_type else "Function")
            stack.extend(
                (c, namespace, False, namespace, symbol)
                for c in reversed(node.named_children)
            )
            continue
        stack.extend(
            (c, scope, in_type, namespace, path) for c in reversed(node.named_children)
        )
    return found


# `@overload`, `@typing.overload` and the usual module aliases.
_PYTHON_OVERLOADS = {
    "overload",
    "typing.overload",
    "t.overload",
    "typing_extensions.overload",
}


def _python_overload(node, content) -> bool:
    """Whether a Python function is a ``typing.overload`` signature, which
    declares a call form and is not the function that runs."""
    parent = node.parent
    return parent is not None and any(
        child.type == "decorator"
        and _text(child, content).lstrip("@").strip() in _PYTHON_OVERLOADS
        for child in parent.children
    )


_TS_IMPLEMENTATIONS = {
    "function_signature": {"function_declaration", "generator_function_declaration"},
    "method_signature": {"method_definition"},
}


def _ts_overload(node, name, content) -> bool:
    """Whether a TypeScript signature without a body is an overload of a
    function or method implemented beside it, which is what runs."""
    kinds = _TS_IMPLEMENTATIONS.get(node.type)
    if kinds is None or node.parent is None:
        return False
    container = node.parent
    if container.type == "export_statement" and container.parent is not None:
        container = container.parent
    for child in container.children:
        if child.type == "export_statement":
            child = child.child_by_field_name("declaration") or child
        named = child.child_by_field_name("name") if child.type in kinds else None
        if named is not None and _text(named, content) == name:
            return True
    return False


_CSHARP_TYPES = {
    "class_declaration": "Class",
    "struct_declaration": "Struct",
    "interface_declaration": "Interface",
    "record_declaration": "Record",
    "enum_declaration": "Enum",
}
_CSHARP_MEMBERS = {
    "method_declaration": "Method",
    "constructor_declaration": "Constructor",
}


def extract_csharp(
    tree, content: bytes, repository_id: str, file: str, *, nodes=None
) -> list[Definition]:
    """C# classes, structs, interfaces, records and enums, and their methods
    and constructors, in source order.

    Symbols join the namespace (``namespace A.B { }``, or a file-scoped
    ``namespace A.B;`` for the declarations after it) and the enclosing
    type declarations with ``.``; type parameters are not part of a name.
    Local functions, lambdas, properties, operators, delegates and enum
    members are not recorded. ``nodes`` receives id -> (node, name).
    """
    found, ordinals = [], {}

    def add(node, name_node, symbol, kind):
        ordinal = ordinals.get((symbol, kind), 0)
        ordinals[(symbol, kind)] = ordinal + 1
        definition = Definition(
            id=identifier(repository_id, file, symbol, kind, ordinal),
            file=file,
            symbol=symbol,
            kind=kind,
            line=node.start_point.row + 1,
            column=node.start_point.column,
            end_line=node.end_point.row + 1,
            end_column=node.end_point.column,
        )
        found.append(definition)
        if nodes is not None:
            nodes[definition.id] = (node, name_node)

    def names(node):
        return tuple(_text(node, content).replace(" ", "").split(".")) if node else ()

    def members(node, scope):
        """Named children with their scope; a file-scoped namespace scopes
        the declarations after it."""
        items = []
        for child in node.named_children:
            if child.type == "file_scoped_namespace_declaration":
                scope = (*scope, *names(child.child_by_field_name("name")))
                continue
            items.append((child, scope))
        return items

    stack = list(reversed(members(tree.root_node, ())))
    while stack:
        node, scope = stack.pop()
        if node.type == "namespace_declaration":
            inner = (*scope, *names(node.child_by_field_name("name")))
            body = node.child_by_field_name("body")
            if body is not None:
                stack.extend(reversed(members(body, inner)))
            continue
        if node.type == "declaration_list":
            stack.extend(reversed(members(node, scope)))
            continue
        kind = _CSHARP_TYPES.get(node.type)
        if kind is not None:
            name = node.child_by_field_name("name")
            inner = (*scope, _text(name, content))
            add(node, name, ".".join(inner), kind)
            body = node.child_by_field_name("body")
            if body is not None and body.type == "declaration_list":
                stack.extend(reversed(members(body, inner)))
            continue
        kind = _CSHARP_MEMBERS.get(node.type)
        if kind is not None and scope:
            name = node.child_by_field_name("name")
            add(node, name, ".".join((*scope, _text(name, content))), kind)
    return found


def _rust_macro_export(node):
    """Whether a ``macro_rules!`` definition carries ``#[macro_export]``."""
    sibling = node.prev_named_sibling
    while sibling is not None and sibling.type in {
        "attribute_item",
        "line_comment",
        "block_comment",
    }:
        if sibling.type == "attribute_item":
            attribute = sibling.named_children[0] if sibling.named_children else None
            path = attribute.named_children[0] if attribute else None
            if path is not None and path.text == b"macro_export":
                return True
        sibling = sibling.prev_named_sibling
    return False


def _text(node, content: bytes) -> str:
    return content[node.start_byte : node.end_byte].decode("utf-8")


def _bound(node, content):
    """(imported name, local name) for a possibly aliased import element."""
    if node.type in {"aliased_import", "import_specifier", "export_specifier"}:
        name = node.child_by_field_name("name")
        alias = node.child_by_field_name("alias")
        name = _text(name, content)
        return name, _text(alias, content) if alias is not None else name
    name = _text(node, content)
    return name, name


def _python_imports(node, content):
    """Yield (specifier, kind, names, local names) for one Python import."""
    if node.type == "import_statement":
        for child in node.children_by_field_name("name"):
            module, local = _bound(child, content)
            # `import a.b` binds `a`; `import a.b as c` binds `c`.
            if child.type != "aliased_import":
                local = module.split(".")[0]
            yield module, "import", (), (local,)
    elif node.type == "import_from_statement":
        module = node.child_by_field_name("module_name")
        if module is None:
            return
        pairs = [_bound(c, content) for c in node.children_by_field_name("name")]
        if any(child.type == "wildcard_import" for child in node.children):
            pairs.append(("*", "*"))
        yield (
            _text(module, content),
            "from_import",
            tuple(name for name, _ in pairs),
            tuple(local for _, local in pairs),
        )


def _typescript_imports(node, content):
    """Yield (specifier, kind, names, local names) for an import or re-export.

    JavaScript ES modules share this syntax. A ``require("x")`` call
    (``require``) or an ``import("x")`` call (``dynamic_import``) is recorded
    too: the module it loads, as the TypeScript compiler records it. The
    specifier is a string literal, or a template without substitutions; it
    is require's only argument and import()'s first. A require() that
    initializes a destructuring declaration (``const { a, b: c } =
    require("x")``) binds the names it destructures, which the compiler
    takes as aliases of what the module exports under those names; any
    other call binds none.
    """
    if node.type == "call_expression":
        yield from _import_call(node, content)
        return
    if node.type not in {"import_statement", "export_statement"}:
        return
    source = node.child_by_field_name("source")
    if source is None or source.type != "string":
        return
    fragments = [c for c in source.named_children if c.type == "string_fragment"]
    if len(fragments) != 1:
        return
    pairs = []
    if node.type == "import_statement":
        clause = next(
            (c for c in node.named_children if c.type == "import_clause"), None
        )
        for child in clause.named_children if clause is not None else ():
            if child.type == "identifier":
                pairs.append(("default", _text(child, content)))
            elif child.type == "namespace_import":
                local = next(c for c in child.named_children if c.type == "identifier")
                pairs.append(("*", _text(local, content)))
            elif child.type == "named_imports":
                pairs.extend(
                    _bound(c, content)
                    for c in child.named_children
                    if c.type == "import_specifier"
                )
        names = tuple(name for name, _ in pairs)
        yield (
            _text(fragments[0], content),
            "import",
            names,
            tuple(local for _, local in pairs),
        )
        return
    clause = next((c for c in node.named_children if c.type == "export_clause"), None)
    if clause is None:
        namespace = next(
            (c for c in node.named_children if c.type == "namespace_export"), None
        )
        names = ("*",)
        exported = (
            ("*",)
            if namespace is None or not namespace.named_children
            else (_text(namespace.named_children[0], content),)
        )
    else:
        pairs = [
            _bound(c, content)
            for c in clause.named_children
            if c.type == "export_specifier"
        ]
        names = tuple(name for name, _ in pairs)
        exported = tuple(alias for _, alias in pairs)
    # A re-export binds no local name in the exporting module.
    yield _text(fragments[0], content), "export_from", names, (), exported


def _import_call(node, content):
    function = node.child_by_field_name("function")
    arguments = node.child_by_field_name("arguments")
    if function is None or arguments is None:
        return
    if function.type == "import":
        kind = "dynamic_import"
    elif _text(function, content) == "require":
        kind = "require"
    else:
        return
    given = arguments.named_children
    # import() may take import attributes after the specifier.
    if not given or (kind == "require" and len(given) != 1):
        return
    literal = given[0]
    if literal.type not in {"string", "template_string"}:
        return
    parts = literal.named_children
    if len(parts) != 1 or parts[0].type != "string_fragment":
        return
    pairs = _required_names(node, content) if kind == "require" else []
    yield (
        _text(parts[0], content),
        kind,
        tuple(name for name, _ in pairs),
        tuple(local for _, local in pairs),
    )


def _required_names(node, content):
    """(name, local name) for each property ``const { a, b: c } =
    require("x")`` destructures into a name of its own: ``a`` and ``c``. A
    nested pattern, a default value, a rest element or a computed or quoted
    key binds no export by name, so it is left out."""
    declarator = node.parent
    if declarator is None or declarator.type != "variable_declarator":
        return []
    # A plain name or an array pattern has no property patterns.
    pairs = []
    for child in declarator.child_by_field_name("name").named_children:
        if child.type == "shorthand_property_identifier_pattern":
            pairs.append((_text(child, content), _text(child, content)))
        elif child.type == "pair_pattern":
            key = child.child_by_field_name("key")
            value = child.child_by_field_name("value")
            if (
                key is not None
                and key.type == "property_identifier"
                and value is not None
                and value.type == "identifier"
            ):
                pairs.append((_text(key, content), _text(value, content)))
    return pairs


def _go_imports(node, content):
    """Yield one import per Go import spec: the package path and its binding.

    An alias binds that name, ``.`` imports every exported name (``*``), and
    ``_`` binds nothing. Without an alias the binding is the package's declared
    name, which only the imported package states, so none is recorded.
    """
    if node.type != "import_spec":
        return
    path = node.child_by_field_name("path")
    if path is None or path.type != "interpreted_string_literal":
        return
    parts = [c for c in path.named_children]
    if len(parts) != 1 or parts[0].type != "interpreted_string_literal_content":
        return
    alias = node.child_by_field_name("name")
    if alias is None or alias.type == "blank_identifier":
        names = local_names = ()
    elif alias.type == "dot":
        names = local_names = ("*",)
    else:
        names, local_names = (), (_text(alias, content),)
    yield _text(parts[0], content), "import", names, local_names


def _java_name(node, content):
    """Dotted text of a Java (scoped) identifier, without spaces or comments."""
    if node.type == "identifier":
        return _text(node, content)
    scope = node.child_by_field_name("scope")
    name = node.child_by_field_name("name")
    if node.type != "scoped_identifier" or scope is None or name is None:
        return None
    prefix = _java_name(scope, content)
    return None if prefix is None else prefix + "." + _text(name, content)


def _java_imports(node, content):
    """Yield one import per Java import declaration.

    The specifier is the imported type or package. ``import a.b.C;`` imports
    the type and binds ``C``; ``import static a.b.C.m;`` imports member ``m``
    of type ``a.b.C``; ``a.b.*`` imports every type of a package or every
    member type (or, with ``static``, static member) of a type, named ``*``.
    """
    if node.type != "import_declaration":
        return
    path = next(
        (
            c
            for c in node.named_children
            if c.type in {"scoped_identifier", "identifier"}
        ),
        None,
    )
    name = _java_name(path, content) if path is not None else None
    if name is None:
        return
    if any(c.type == "asterisk" for c in node.named_children):
        yield name, "import", ("*",), ("*",)
    elif any(c.type == "static" for c in node.children):
        owner, _, member = name.rpartition(".")
        yield owner, "import", (member,), (member,)
    else:
        yield name, "import", (), (name.rsplit(".", 1)[-1],)


def _c_imports(node, content):
    """A C ``#include "path"`` in any preprocessor branch: the path as
    written, kind ``include``. ``#include <path>`` and computed includes are
    not read."""
    # Only an include has a path.
    path = node.child_by_field_name("path")
    if path is None:
        return
    # `<path>` and a macro hold no string content.
    text = "".join(
        _text(c, content) for c in path.named_children if c.type == "string_content"
    )
    if text:
        yield text, "include", (), ()


def _php_imports(node, content):
    """Yield one import per clause of a PHP ``use`` declaration.

    The specifier is the imported name as written, without a leading
    backslash and with a group's prefix (``use A\\{B, C}`` imports
    ``A\\B`` and ``A\\C``). The kind is ``use`` for a class or namespace,
    ``use_function`` or ``use_const`` for ``use function`` or ``use const``;
    each binds its alias or the name's last part.
    """
    if node.type != "namespace_use_declaration":
        return
    group = node.child_by_field_name("body")
    prefix = next((c for c in node.named_children if c.type == "namespace_name"), None)
    clauses = [
        c for c in (group or node).named_children if c.type == "namespace_use_clause"
    ]
    # `use function A\\f, A\\g;`: the grammar puts the keyword in the first
    # clause, though it applies to every clause.
    written = node.child_by_field_name("type")
    if written is None and group is None and clauses:
        written = clauses[0].child_by_field_name("type")
    for clause in clauses:
        keyword = written or clause.child_by_field_name("type")
        name = next(
            c for c in clause.named_children if c.type in {"qualified_name", "name"}
        )
        specifier = _text(name, content).lstrip("\\")
        if prefix is not None:
            specifier = _text(prefix, content) + "\\" + specifier
        alias = clause.child_by_field_name("alias")
        local = _text(alias, content) if alias else specifier.rsplit("\\", 1)[-1]
        kind = "use_" + keyword.type if keyword is not None else "use"
        yield specifier, kind, (), (local,)


def _rust_inline_modules(node, content, expander=None):
    """Names of the inline ``mod name { ... }`` around a node, outermost first;
    an item written in an expanded macro invocation is in the modules around
    the invocation."""
    parents = []
    outer = node.parent
    while outer is not None:
        if outer.type == "source_file":
            outer = expander.invocation(outer) if expander else None
            continue
        if outer.type == "mod_item":
            parents.append(_text(outer.child_by_field_name("name"), content))
        outer = outer.parent
    return [p.removeprefix("r#") for p in reversed(parents)]


# Rust macros that emit each item they are given unchanged, apart from added
# attributes: one rule, `($($i:item)*)` (optionally after `#![$m:meta]`),
# transcribed as `$( #[...]* $i )*`.
_RUST_ITEM_MATCHER = re.compile(r"\((?:#!\[\$\w+:meta\])?\$\(\$(\w+):item\)\*\)")
_RUST_ATTRIBUTE = r"#\[(?:[^\[\]]|\[[^\[\]]*\])*\]"


def rust_macro_rules(tree, content: bytes):
    """(name, passes items through) for each ``macro_rules!`` definition."""
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type != "macro_definition":
            continue
        name = node.child_by_field_name("name")
        rules = [c for c in node.named_children if c.type == "macro_rule"]
        through = False
        if name is not None and len(rules) == 1:
            left = rules[0].child_by_field_name("left")
            right = rules[0].child_by_field_name("right")
            compact = [
                re.sub(r"\s+", "", _text(side, content)) if side else ""
                for side in (left, right)
            ]
            matched = _RUST_ITEM_MATCHER.fullmatch(compact[0])
            through = bool(matched) and bool(
                re.fullmatch(
                    r"[\(\[\{]\$\((?:%s)*\$%s\)\*[\)\]\}]"
                    % (_RUST_ATTRIBUTE, re.escape(matched.group(1))),
                    compact[1],
                )
            )
        if name is not None:
            yield _text(name, content).removeprefix("r#"), through


# Standard macros whose arguments are expressions (a format string is one).
_RUST_EXPRESSION_MACROS = {
    "assert",
    "assert_eq",
    "assert_ne",
    "debug_assert",
    "debug_assert_eq",
    "debug_assert_ne",
    "dbg",
    "eprint",
    "eprintln",
    "format",
    "format_args",
    "panic",
    "print",
    "println",
    "todo",
    "unimplemented",
    "unreachable",
    "vec",
    "write",
    "writeln",
}


class RustExpander:
    """Items written in invocations of item pass-through macros.

    An invocation at module level of a macro in ``item_macros`` (each of its
    definitions passes items through, see rust_macro_rules) is read as the
    items in its body: the body is parsed on its own, in place, and its
    items take the invocation's place in the tree.
    """

    def __init__(self, content: bytes, item_macros):
        self.content = content
        self.item_macros = frozenset(item_macros)
        self.parser = None
        self.trees, self.invocations = [], {}

    def invocation(self, root):
        """The invocation an expanded body's root stands for, or None."""
        return self.invocations.get((root.start_byte, root.end_byte))

    def parent(self, node):
        """``node.parent``, or for an expanded body's root the invocation."""
        if node.type == "source_file":
            return self.invocation(node)
        return node.parent

    def _parse(self, ranges):
        from tree_sitter import Range

        if self.parser is None:
            self.parser = make_parser("rust", ".rs")
        self.parser.included_ranges = [
            Range(self._point(start), self._point(end), start, end)
            for start, end in ranges
        ]
        return self.parser.parse(self.content)

    def _point(self, offset):
        line = self.content.count(b"\n", 0, offset)
        return (line, offset - (self.content.rfind(b"\n", 0, offset) + 1))

    def arguments(self, node):
        """The expressions written as arguments of an invocation of a
        standard macro whose arguments are expressions (``assert!``,
        ``format!``, ``vec!``, ...), each parsed on its own, in place, as an
        expression statement; None for any other node."""
        if node.type != "macro_invocation":
            return None
        name = node.child_by_field_name("macro")
        body = next(c for c in node.named_children if c.type == "token_tree")
        path = _text(name, self.content).split("::")
        if path[-1] not in _RUST_EXPRESSION_MACROS or (
            len(path) > 1
            and path[:-1]
            not in (
                ["std"],
                ["core"],
                ["alloc"],
                ["", "std"],
                ["", "core"],
                ["", "alloc"],
            )
        ):
            return None
        # The statement needs a closing `;`: the first one after the body,
        # included after each argument, keeps every position in place.
        semicolon = self.content.find(b";", body.end_byte)
        if semicolon < 0:
            return None
        found, argument = [], []
        for token in body.children[1:-1]:
            if token.type == ",":
                found.append(argument)
                argument = []
            else:
                argument.append(token)
        found.append(argument)
        children = []
        for tokens in found:
            if not tokens:
                continue
            tree = self._parse(
                [
                    (tokens[0].start_byte, tokens[-1].end_byte),
                    (semicolon, semicolon + 1),
                ]
            )
            if tree.root_node.has_error:
                continue
            self.trees.append(tree)
            self.invocations[(tree.root_node.start_byte, tree.root_node.end_byte)] = (
                node
            )
            children.extend(tree.root_node.named_children)
        return children

    def children(self, node):
        expressions = self.arguments(node)
        if expressions is not None:
            return expressions
        if (
            node.type != "macro_invocation"
            or node.parent is None
            or not (
                node.parent.type == "source_file"
                or (
                    node.parent.type == "declaration_list"
                    and node.parent.parent is not None
                    and node.parent.parent.type == "mod_item"
                )
            )
        ):
            return node.named_children
        name = node.child_by_field_name("macro")
        body = next((c for c in node.named_children if c.type == "token_tree"), None)
        if (
            name is None
            or body is None
            or _text(name, self.content).split("::")[-1] not in self.item_macros
        ):
            return node.named_children
        tree = self._parse([(body.start_byte + 1, body.end_byte - 1)])
        if tree.root_node.has_error:
            return node.named_children
        self.trees.append(tree)
        self.invocations[(tree.root_node.start_byte, tree.root_node.end_byte)] = node
        return tree.root_node.named_children


def _rust_path(node, content):
    """Segments of a use path: ``crate::a::b`` -> ["crate", "a", "b"]; a
    leading ``::`` is an empty first segment."""
    if node is None:
        return []
    if node.type == "scoped_identifier":
        path = node.child_by_field_name("path")
        prefix = _rust_path(path, content) if path is not None else [""]
        return prefix + _rust_path(node.child_by_field_name("name"), content)
    return [_text(node, content).removeprefix("r#")]


def _rust_use_tree(node, content, prefix):
    """(path, kind, local name) for each leaf of a use tree."""
    if node.type == "use_list":
        for child in node.named_children:
            yield from _rust_use_tree(child, content, prefix)
    elif node.type == "scoped_use_list":
        path = prefix + _rust_path(node.child_by_field_name("path"), content)
        yield from _rust_use_tree(node.child_by_field_name("list"), content, path)
    elif node.type == "use_wildcard":
        inner = node.named_children[0] if node.named_children else None
        yield prefix + _rust_path(inner, content), "use_glob", None
    elif node.type == "use_as_clause":
        path = prefix + _rust_path(node.child_by_field_name("path"), content)
        alias = _text(node.child_by_field_name("alias"), content)
        yield path, "use", alias.removeprefix("r#")
    elif node.type in {"identifier", "scoped_identifier", "self", "crate", "super"}:
        path = prefix + _rust_path(node, content)
        if path[-1] == "self" and len(path) > 1:
            # `a::{self}` names the module a itself.
            path = path[:-1]
        yield path, "use", path[-1]


def _rust_imports(node, content, expander=None):
    """Rust ``mod name;``, ``use`` and ``extern crate`` declarations.

    Each leaf of a ``use`` tree is one import of kind ``use`` (or
    ``use_glob`` for ``path::*``): the specifier is the full path joined by
    ``::`` (a leading ``::`` kept), ``names`` the inline modules around the
    declaration, and ``local_names`` the name it binds (an alias applied).
    ``extern crate name [as alias];`` is kind ``extern_crate``.
    """
    if node.type == "mod_item":
        yield from _rust_modules(node, content, expander)
    elif node.type == "use_declaration":
        parents = tuple(_rust_inline_modules(node, content, expander))
        argument = node.child_by_field_name("argument")
        if argument is None:
            return
        for path, kind, local in _rust_use_tree(argument, content, []):
            if not path or not all(path[1:]):
                continue
            yield (
                "::".join(path),
                kind,
                parents,
                () if local is None else (local,),
            )
    elif node.type == "extern_crate_declaration":
        name = node.child_by_field_name("name")
        alias = node.child_by_field_name("alias")
        if name is None:
            return
        word = _text(name, content).removeprefix("r#")
        local = _text(alias, content).removeprefix("r#") if alias else word
        yield (
            word,
            "extern_crate",
            tuple(_rust_inline_modules(node, content, expander)),
            (local,),
        )


def _rust_modules(node, content, expander=None):
    """A Rust ``mod name;`` declaration, as the file module it includes.

    The specifier is the module's path from the declaring file's module
    directory (``a/b`` for ``mod a { mod b; }``). With a ``#[path]``
    attribute (kind ``module_path``) it is the file path the attribute gives,
    and ``names`` are the inline modules around the declaration.
    """
    if node.type != "mod_item" or node.child_by_field_name("body") is not None:
        return
    name = node.child_by_field_name("name")
    if name is None:
        return
    word = _text(name, content).removeprefix("r#")
    parents = _rust_inline_modules(node, content, expander)
    path = None
    sibling = node.prev_named_sibling
    while sibling is not None and sibling.type in {
        "attribute_item",
        "line_comment",
        "block_comment",
    }:
        attribute = sibling.named_children[0] if sibling.named_children else None
        if (
            sibling.type == "attribute_item"
            and attribute is not None
            and attribute.type == "attribute"
            and _text(attribute.named_children[0], content) == "path"
        ):
            value = next(
                (c for c in attribute.named_children if c.type == "string_literal"),
                None,
            )
            if value is not None:
                path = _text(value, content)[1:-1]
        sibling = sibling.prev_named_sibling
    if path is not None:
        yield path, "module_path", tuple(parents), (word,)
    else:
        yield "/".join((*parents, word)), "module", (), (word,)


_IMPORT_CALLS = frozenset({"require", "dynamic_import"})


def extract_imports(
    tree,
    content: bytes,
    repository_id: str,
    file: str,
    language: str,
    *,
    expander: "RustExpander | None" = None,
) -> list[Import]:
    """Static import statements in source order, and JavaScript and
    TypeScript ``require()`` and ``import()`` calls of a string literal. An
    ``expander`` reads Rust items written in pass-through macro
    invocations."""
    children = expander.children if expander else (lambda node: node.named_children)
    visit = {
        "python": _python_imports,
        "go": _go_imports,
        "java": _java_imports,
        "php": _php_imports,
        "c": _c_imports,
    }.get(language, _typescript_imports)
    imports, ordinals = [], {}
    exports = (
        _js_local_exports(tree.root_node, content)
        if visit is _typescript_imports and language != "rust"
        else {}
    )
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        found = (
            _rust_imports(node, content, expander)
            if language == "rust"
            else visit(node, content)
        )
        block = (
            _rust_block(node)
            if node.type in {"use_declaration", "extern_crate_declaration"}
            else None
        )
        for specifier, kind, names, local_names, *exported in found:
            # The compiler records require() in JavaScript only.
            if kind == "require" and language != "javascript":
                continue
            # Calls are counted apart, so statement identities stay the same.
            label = "ImportCall" if kind in _IMPORT_CALLS else "Import"
            ordinal = ordinals.get((label, specifier), 0)
            ordinals[(label, specifier)] = ordinal + 1
            imports.append(
                Import(
                    id=identifier(repository_id, file, specifier, label, ordinal),
                    file=file,
                    specifier=specifier,
                    kind=kind,
                    line=node.start_point.row + 1,
                    column=node.start_point.column,
                    end_line=node.end_point.row + 1,
                    end_column=node.end_point.column,
                    names=names,
                    local_names=local_names,
                    block=block,
                    exported_names=exported[0] if exported else None,
                    reexported_as=_js_reexported(local_names, exports),
                )
            )
        stack.extend(reversed(children(node)))
    return imports


def _js_local_exports(root, content):
    """{local: exported names} for each ``export { local as name }`` (no
    ``from``) of a JavaScript or TypeScript module, ``export { local }``,
    ``default`` and ``export default local`` included."""
    found = {}
    for child in root.named_children:
        if child.type != "export_statement" or child.child_by_field_name("source"):
            continue
        value = child.child_by_field_name("value")
        if value is not None:
            # `export default name`; other values match no local name.
            found.setdefault(_text(value, content), []).append("default")
        for clause in child.named_children:
            for specifier in clause.named_children:
                if specifier.type != "export_specifier":
                    continue
                name = specifier.child_by_field_name("name")
                alias = specifier.child_by_field_name("alias") or name
                found.setdefault(_text(name, content), []).append(_text(alias, content))
    return found


def _js_reexported(local_names, exports):
    """``Import.reexported_as`` of a JavaScript or TypeScript import that
    binds ``local_names``, or None."""
    pairs = tuple(
        dict.fromkeys(
            (local, name) for local in local_names for name in exports.get(local, ())
        )
    )
    return pairs or None


def _rust_block(node):
    """The span of the innermost block a Rust declaration is written in (a
    function body, or a block in one), or None when a module holds it."""
    outer = node.parent
    while outer is not None and outer.type not in {"mod_item", "source_file"}:
        if outer.type == "block":
            return (
                outer.start_point.row + 1,
                outer.start_point.column,
                outer.end_point.row + 1,
                outer.end_point.column,
            )
        outer = outer.parent
    return None


_CHAIN_PARTS = {
    "identifier",
    "property_identifier",
    "private_property_identifier",  # JavaScript `obj.#m`
    "field_identifier",
    "this",
}


def _dotted(node, content):
    """'a.b.c' for a pure identifier chain; None for any other callee shape."""
    if node.type in _CHAIN_PARTS:
        return _text(node, content)
    if node.type in {"attribute", "member_expression", "selector_expression"}:
        obj = node.child_by_field_name(
            "operand" if node.type == "selector_expression" else "object"
        )
        prop = node.child_by_field_name(
            {
                "attribute": "attribute",
                "member_expression": "property",
                "selector_expression": "field",
            }[node.type]
        )
        if obj is None or prop is None or prop.type not in _CHAIN_PARTS:
            return None
        if any(child.type == "optional_chain" for child in node.children):
            return None
        head = _dotted(obj, content)
        return None if head is None else head + "." + _text(prop, content)
    return None


def _java_dotted(node, content):
    """'a.B.c' for a Java name, field chain or (possibly generic) type."""
    if node.type in {"identifier", "type_identifier", "this"}:
        return _text(node, content)
    if node.type == "field_access":
        obj = node.child_by_field_name("object")
        field = node.child_by_field_name("field")
        if obj is None or field is None or field.type != "identifier":
            return None
        head = _java_dotted(obj, content)
        return None if head is None else head + "." + _text(field, content)
    if node.type in {"scoped_type_identifier", "generic_type"}:
        parts = [c for c in node.named_children if c.type != "type_arguments"]
        names = [_java_dotted(c, content) for c in parts]
        if not names or None in names:
            return None
        return ".".join(names)
    return None


def _java_unparenthesized(node):
    while (
        node is not None
        and node.type == "parenthesized_expression"
        and node.named_children
    ):
        node = node.named_children[0]
    return node


def _java_chain(node, content):
    """Callee text of a Java receiver that is a call chain: ``a.b().c()``,
    ``new T().m()`` (arguments dropped); None for any other shape."""
    node = _java_unparenthesized(node)
    if node is None:
        return None
    if node.type == "method_invocation":
        name = node.child_by_field_name("name")
        receiver = node.child_by_field_name("object")
        head = None if receiver is None else _java_chain(receiver, content)
        if name is None or (receiver is not None and head is None):
            return None
        return (f"{head}." if head else "") + _text(name, content) + "()"
    if node.type == "object_creation_expression":
        written = node.child_by_field_name("type")
        typed = None if written is None else _java_dotted(written, content)
        return None if typed is None else f"new {typed}()"
    return _java_dotted(node, content)


def _java_receiver_call(node):
    """``CallSite.receiver_call`` of a Java call whose receiver is itself a
    method call or ``new``: that expression's span."""
    if node.type != "method_invocation":
        return None
    receiver = _java_unparenthesized(node.child_by_field_name("object"))
    if receiver is None or receiver.type not in {
        "method_invocation",
        "object_creation_expression",
    }:
        return None
    return (
        receiver.start_point.row + 1,
        receiver.start_point.column,
        receiver.end_point.row + 1,
        receiver.end_point.column,
    )


def _java_arguments(node):
    """Arguments written in a Java call or ``new``; None for other languages."""
    if node.type not in {"method_invocation", "object_creation_expression"}:
        return None
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return None
    return sum(
        1
        for c in arguments.named_children
        if c.type not in {"line_comment", "block_comment"}
    )


def _rust_call_path(node, content):
    """Segments of a Rust call path, or None: ``a::b::f`` -> ["a", "b", "f"],
    ``Vec::<u8>::new`` -> ["Vec", "new"]; a leading ``::`` is an empty first
    segment, and a qualified path (``<T as Trait>::f``) is None."""
    if node.type == "scoped_identifier":
        path = node.child_by_field_name("path")
        name = node.child_by_field_name("name")
        prefix = [""] if path is None else _rust_call_path(path, content)
        if prefix is None or name is None:
            return None
        return prefix + [_text(name, content).removeprefix("r#")]
    if node.type == "generic_type":
        inner = node.child_by_field_name("type")
        return None if inner is None else _rust_call_path(inner, content)
    if node.type in {
        "identifier",
        "type_identifier",
        "self",
        "super",
        "crate",
    }:
        return [_text(node, content).removeprefix("r#")]
    return None


def _rust_receiver(node, content):
    """A method call's receiver as a dotted name (``self``, ``x``,
    ``self.a.b``), or None for any other expression."""
    if node.type in {"self", "identifier"}:
        return _text(node, content).removeprefix("r#")
    if node.type == "field_expression":
        value = node.child_by_field_name("value")
        field = node.child_by_field_name("field")
        head = None if value is None else _rust_receiver(value, content)
        if head is None or field is None or field.type != "field_identifier":
            return None
        return head + "." + _text(field, content).removeprefix("r#")
    return None


def _tree_parent(node):
    return node.parent


def _rust_mentions(node, name, content):
    """Whether an identifier ``name`` occurs in ``node`` (a pattern binds it,
    or may)."""
    if node is None:
        return False
    if node.type == "identifier":
        return _text(node, content).removeprefix("r#") == name
    return any(_rust_mentions(c, name, content) for c in node.named_children)


def _rust_declaration(node, name, content, parent=_tree_parent):
    """The innermost declaration of the local ``name`` that scopes over
    ``node`` when it is a parameter or ``let`` that binds it alone; None
    when it binds it in a pattern, or is of any other kind (a match arm,
    ``if let``, ``for``). ``parent`` steps out of a node, and out of a macro
    argument to its invocation."""
    child, scope = node, node.parent
    while scope is not None:
        if scope.type == "block":
            for statement in reversed(scope.named_children):
                if statement.start_byte >= child.start_byte:
                    continue
                # Only a `let` has a pattern among a block's statements.
                pattern = statement.child_by_field_name("pattern")
                if not _rust_mentions(pattern, name, content):
                    continue
                return statement if pattern.type == "identifier" else None
        elif scope.type in {"function_item", "closure_expression"}:
            parameters = scope.child_by_field_name("parameters")
            for parameter in parameters.named_children if parameters else ():
                pattern = (
                    parameter.child_by_field_name("pattern")
                    if parameter.type == "parameter"
                    else parameter
                )
                if not _rust_mentions(pattern, name, content):
                    continue
                return parameter if pattern.type == "identifier" else None
            if scope.type == "function_item":
                # A function item sees no local of an enclosing body.
                return None
        elif scope.type in {
            "match_arm",
            "if_expression",
            "while_expression",
            "for_expression",
        }:
            # A pattern there may bind it (`Some(x)`, `if let`, `for x in`).
            written = scope.child_by_field_name(
                "condition"
                if scope.type in {"if_expression", "while_expression"}
                else "pattern"
            )
            if _rust_mentions(written, name, content):
                return None
        child, scope = scope, parent(scope)
    return None


def _rust_type_parameters(node, content, parent=_tree_parent):
    """The type names the generic items around ``node`` declare as
    parameters, bounds included."""
    found = set()
    scope = node.parent
    while scope is not None:
        if scope.type in {"function_item", "impl_item", "trait_item"}:
            stack = [scope.child_by_field_name("type_parameters")]
            while stack:
                current = stack.pop()
                if current is None:
                    continue
                if current.type == "type_identifier":
                    found.add(_text(current, content))
                stack.extend(current.named_children)
        scope = parent(scope)
    return found


def _rust_written_type(written, node, content, parent=_tree_parent):
    """The type path, joined by ``::``, a type node writes through
    references and type arguments (``A``, ``&m::A<T>``), or ``Self``; None
    for any other type, or a type parameter of the items around ``node``."""
    inner = written
    while inner is not None and inner.type in {"reference_type", "generic_type"}:
        inner = inner.child_by_field_name("type")
    if inner is None or inner.type not in {"type_identifier", "scoped_type_identifier"}:
        # A raw pointer is not dereferenced for a method call.
        return None
    path = _rust_type_path(written, content)
    if path is None or path in _rust_type_parameters(node, content, parent):
        return None
    return path


def _rust_result_type(node, content):
    """``result_type`` of a Rust function item."""
    returned = node.child_by_field_name("return_type")
    return _rust_written_type(returned, returned, content)


def _rust_receiver_type(node, content, callee, parent=_tree_parent):
    """``receiver_type`` of a Rust call ``x.m()``: the type path, joined by
    ``::``, that the innermost declaration of the local ``x`` writes
    (``x: A``, ``x: &m::A<T>``, ``let x: A``), or ``Self``; else its
    ``receiver_call``: the receiver call (``T::new().m()``) or the call an
    untyped ``let x = T::new();`` binds."""
    receiver, _, name = callee.rpartition(".")
    if not receiver:
        # A path call has no receiver.
        return {}
    if receiver.endswith("()"):
        function = node.child_by_field_name("function")
        if function.type == "generic_function":
            function = function.child_by_field_name("function")
        return {"receiver_call": _span(function.child_by_field_name("value"))}
    declaration = _rust_declaration(node, receiver, content, parent)
    if declaration is None:
        return {}
    written = declaration.child_by_field_name("type")
    if written is None:
        value = declaration.child_by_field_name("value")
        if value is None or value.type != "call_expression":
            return {}
        return {"receiver_call": _span(value)}
    path = _rust_written_type(written, node, content, parent)
    return {} if path is None else {"receiver_type": path}


def _span(node):
    return (
        node.start_point.row + 1,
        node.start_point.column,
        node.end_point.row + 1,
        node.end_point.column,
    )


def _rust_callee(node, content):
    """A Rust call's callee: a path joined by ``::`` (a leading ``::`` kept),
    or a method call on a dotted receiver as ``receiver.name``; else None."""
    function = node.child_by_field_name("function")
    if function is not None and function.type == "generic_function":
        function = function.child_by_field_name("function")
    if function is None:
        return None
    if function.type == "field_expression":
        value = function.child_by_field_name("value")
        field = function.child_by_field_name("field")
        if value is not None and value.type == "call_expression":
            # A method of a call's result: `T::new().m()`, `x.a().m()`.
            inner = _rust_callee(value, content)
            head = None if inner is None else inner + "()"
        else:
            head = None if value is None else _rust_receiver(value, content)
        if head is None or field is None or field.type != "field_identifier":
            return None
        return head + "." + _text(field, content).removeprefix("r#")
    path = _rust_call_path(function, content)
    return None if path is None else "::".join(path)


def _callee(node, content, rust=False):
    if rust:
        return (
            (_rust_callee(node, content), "call")
            if node.type == "call_expression"
            else None
        )
    if node.type == "method_invocation":
        name = node.child_by_field_name("name")
        receiver = node.child_by_field_name("object")
        if receiver is None:
            return _text(name, content), "call"
        head = _java_dotted(receiver, content)
        return (None if head is None else head + "." + _text(name, content)), "call"
    if node.type == "object_creation_expression":
        target = node.child_by_field_name("type")
        return (_java_dotted(target, content) if target is not None else None), "new"
    if node.type in {"call", "call_expression"}:
        target = _call_function(node)
        return (_dotted(target, content), "call") if target is not None else None
    if node.type == "new_expression":
        target = node.child_by_field_name("constructor")
        return (_dotted(target, content), "new") if target is not None else None
    return None


# The field of a member access that holds its name, by node type.
_MEMBER_NAMES = {
    "member_expression": "property",
    "attribute": "attribute",
    "selector_expression": "field",
}


def _call_function(node):
    """The function a call calls. The TypeScript grammar reads
    ``await a.f<T>()`` as a call of ``await a.f`` with type arguments: the
    function is what is awaited, and the call is."""
    target = node.child_by_field_name("function")
    if target is not None and target.type == "await_expression":
        return target.named_children[0] if target.named_children else None
    return target


# Where a call's value goes and which of the caller's parameters it passes
# on, read from the syntax around the call (``CallSite.result_use``,
# ``CallSite.forwards``). Which declaration the call reaches is the
# resolver's (the indexes'); these are only the positions around it.
_FLOW_WRAPPERS = {
    "parenthesized_expression",
    "await_expression",
    "await",
    "non_null_expression",
    "as_expression",
    "satisfies_expression",
    "type_assertion",
}
_FUNCTION_NODES = {
    "function_declaration",
    "method_declaration",
    "func_literal",
    "function_definition",
    "lambda",
    "function_expression",
    "function",
    "generator_function",
    "generator_function_declaration",
    "arrow_function",
    "method_definition",
}
_LOCAL_DECLARATIONS = {
    "short_var_declaration": "left",
    "var_spec": "name",
    "variable_declarator": "name",
}


def _tested(node, content, go, cache):
    """(``CallSite.decides``, ``CallSite.stops_with``) of the call ``node``
    (``result_use.tested``)."""
    from .result_use import tested

    return tested(node, content, go=go, cache=cache)


def _result_use(node):
    """``CallSite.result_use`` of the call ``node``."""
    child, parent = node, node.parent
    while parent is not None and parent.type in _FLOW_WRAPPERS:
        child, parent = parent, parent.parent
    if parent is None:
        return "used"
    kind = parent.type
    if kind == "expression_list" and parent.parent is not None:
        # Go: `return a, F()`, `x, err := F()`, `s.f = F()`.
        index = [c.id for c in parent.named_children].index(child.id)
        child, parent = parent, parent.parent
        kind = parent.type
        if kind in {"assignment_statement", "short_var_declaration"}:
            left = parent.child_by_field_name("left")
            if parent.child_by_field_name("right") is None or (
                parent.child_by_field_name("right").id != child.id
            ):
                return "used"
            targets = [] if left is None else list(left.named_children)
            target = targets[index] if len(targets) > index else None
            if len(parent.child_by_field_name("right").named_children) == 1:
                target = targets[0] if len(targets) == 1 else None
                if len(targets) > 1:
                    stored = any(
                        t.type in {"selector_expression", "index_expression"}
                        for t in targets
                    )
                    return "stored" if stored else "assigned"
            if target is not None and target.type in {
                "selector_expression",
                "index_expression",
            }:
                return "stored"
            return "assigned"
    if kind in {"return_statement", "return"}:
        return "returned"
    if kind == "arrow_function" and parent.child_by_field_name("body") is not None:
        return (
            "returned" if parent.child_by_field_name("body").id == child.id else "used"
        )
    if kind in {"expression_statement", "go_statement", "defer_statement"}:
        return "dropped"
    if kind in {"argument_list", "arguments", "keyword_argument", "variadic_argument"}:
        return "passed"
    if kind in {"spread_element", "list_splat", "dictionary_splat"}:
        return (
            "passed"
            if parent.parent is not None
            and parent.parent.type
            in {
                "arguments",
                "argument_list",
            }
            else "used"
        )
    if kind in {"assignment", "assignment_expression", "augmented_assignment"}:
        left = parent.child_by_field_name("left")
        right = parent.child_by_field_name("right")
        if right is None or right.id != child.id:
            return "used"
        if left is not None and left.type in {
            "attribute",
            "subscript",
            "member_expression",
            "subscript_expression",
        }:
            return "stored"
        return "assigned"
    if kind == "variable_declarator":
        value = parent.child_by_field_name("value")
        return "assigned" if value is not None and value.id == child.id else "used"
    if kind == "var_spec":
        return "assigned"
    return "used"


def _parameter_list(function, content):
    """The names a function's own parameter list declares, in order (not a
    Go receiver, not Python's ``self`` or ``cls``): None for a parameter
    without a plain name (a pattern, an unnamed Go parameter) and for a Go
    ``context.Context``."""
    parameters = function.child_by_field_name("parameters")
    if parameters is None and function.type == "arrow_function":
        single = function.child_by_field_name("parameter")
        return [_text(single, content)] if single is not None else []
    if parameters is None:
        return []
    names = []
    for item in parameters.named_children:
        if item.type in {"comment", "keyword_separator", "positional_separator"}:
            continue
        if item.type in {"parameter_declaration", "variadic_parameter_declaration"}:
            declared = item.children_by_field_name("name")
            kind = item.child_by_field_name("type")
            context = kind is not None and _text(kind, content) == "context.Context"
            names.extend(
                None if context or n is None else _text(n, content)
                for n in declared or [None]
            )
            continue
        name = None
        if item.type == "identifier":
            name = item
        elif item.type in {"required_parameter", "optional_parameter"}:
            pattern = item.child_by_field_name("pattern")
            if pattern is not None and pattern.type == "rest_pattern":
                pattern = next(iter(pattern.named_children), None)
            if pattern is not None and pattern.type == "identifier":
                name = pattern
        elif item.type == "assignment_pattern":
            left = item.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                name = left
        elif item.type == "rest_pattern":
            inner = next(iter(item.named_children), None)
            if inner is not None and inner.type == "identifier":
                name = inner
        elif item.type in {"default_parameter", "typed_default_parameter"}:
            name = item.child_by_field_name("name")
        elif item.type in {
            "typed_parameter",
            "list_splat_pattern",
            "dictionary_splat_pattern",
        }:
            name = next(
                (c for c in item.named_children if c.type == "identifier"), None
            )
        names.append(None if name is None else _text(name, content))
    if function.type == "function_definition" and names[:1] in (["self"], ["cls"]):
        names = names[1:]
    return names


def _parameter_names(function, content):
    """The names a function's own parameter list declares (not a Go
    receiver, not Python's ``self`` or ``cls``)."""
    return {
        name for name in _parameter_list(function, content) if name is not None
    } | _context_parameters(function, content)


def _context_parameters(function, content):
    """A Go function's ``context.Context`` parameters, by name."""
    parameters = function.child_by_field_name("parameters")
    if parameters is None or function.type not in {
        "function_declaration",
        "method_declaration",
        "func_literal",
    }:
        return set()
    return {
        _text(n, content)
        for item in parameters.named_children
        if item.type == "parameter_declaration"
        and item.child_by_field_name("type") is not None
        and _text(item.child_by_field_name("type"), content) == "context.Context"
        for n in item.children_by_field_name("name")
    }


def _redeclared(function, content, names):
    """Of ``names``, those a declaration in ``function``'s body declares
    again (a Go ``:=`` or ``var``, a JavaScript ``let``, ``const`` or
    ``var``), outside functions nested in it."""
    return _local_declarations(function, content) & names


# The names each function body declares, kept for the file being read:
# every call in a function asks about the same body, and walking it again
# per call made reading a file quadratic in its function sizes.
_DECLARATIONS_SEEN = threading.local()


def _local_declarations(function, content):
    """Every name a declaration in ``function``'s body declares (see
    ``_redeclared``), outside functions nested in it."""
    seen = _DECLARATIONS_SEEN
    if getattr(seen, "content", None) is not content:
        seen.content, seen.names = content, {}
    key = (function.start_byte, function.end_byte, function.type)
    found = seen.names.get(key)
    if found is not None:
        return found
    found = set()
    body = function.child_by_field_name("body")
    stack = [] if body is None else [body]
    while stack:
        node = stack.pop()
        if node.type in _FUNCTION_NODES:
            continue
        field = _LOCAL_DECLARATIONS.get(node.type)
        if field is not None:
            for target in node.children_by_field_name(field):
                stack_names = [target]
                while stack_names:
                    n = stack_names.pop()
                    if n.type == "identifier":
                        found.add(_text(n, content))
                    elif n.type == "expression_list":
                        stack_names.extend(n.named_children)
        stack.extend(node.named_children)
    found = frozenset(found)
    seen.names[key] = found
    return found


_LITERALS = {
    "func_literal",
    "lambda",
    "function_expression",
    "function",
    "generator_function",
    "arrow_function",
}
_CALL_NODES = {"call_expression", "call", "new_expression"}


def _runs_in(node, caller_line, named=frozenset()):
    """``CallSite.runs_in`` of the call ``node``: the calls ("line:column"
    where each one's CALLS edge is placed: its callee's last name, as
    ``callee_at``) that a function literal holding it is passed to
    as an argument, innermost first, up to the caller's declaration (which
    starts on ``caller_line``). ``lock.using(k, async () => job.run())``
    gives ``job.run()`` the place of ``lock.using(...)``. A named function
    literal (``function_literal``; ``named`` holds where each starts, as
    (line, column)) is no stop: the calls it is passed to are the
    declaration around it's, which holds it as a value."""
    found = []
    outer = node.parent
    while outer is not None:
        if outer.type in _FUNCTION_NODES:
            start = (outer.start_point.row + 1, outer.start_point.column)
            if outer.type not in _LITERALS or (
                start[0] == caller_line and start not in named
            ):
                break
            holder = outer.parent
            if (
                holder is not None
                and holder.type in {"arguments", "argument_list"}
                and holder.parent is not None
                and holder.parent.type in _CALL_NODES
            ):
                call = holder.parent
                # Where the CALLS edge of that call is placed: its callee's
                # last name (``callee_at``), else where the call starts.
                line, column = _callee_at(call) or (
                    call.start_point.row + 1,
                    call.start_point.column,
                )
                found.append(f"{line}:{column}")
            else:
                break  # a literal stored or returned: not run by a call here
        outer = outer.parent
    return tuple(found) or None


# Assignments whose right side's value reaches the names on their left:
# (node type, left field, right field).
_VALUE_ASSIGNMENTS = {
    "short_var_declaration": ("left", "right"),
    "assignment_statement": ("left", "right"),
    "var_spec": ("name", "value"),
    "range_clause": ("left", "right"),
    "variable_declarator": ("name", "value"),
    "assignment_expression": ("left", "right"),
    "augmented_assignment_expression": ("left", "right"),
    "for_in_statement": ("left", "right"),
    "assignment": ("left", "right"),
    "augmented_assignment": ("left", "right"),
    "for_statement": ("left", "right"),
    "named_expression": ("name", "value"),
    "receive_statement": ("left", "right"),
    # Python comprehension loops; Go sends (the channel takes the value)
    # and type switches (the name takes what is switched on).
    "for_in_clause": ("left", "right"),
    "send_statement": ("channel", "value"),
    "type_switch_statement": ("alias", "value"),
}
# Targets that store into a value (a field, an element, a pointee): the
# value they are part of takes it. The field holding that value.
_VALUE_PARTS = {
    "selector_expression": "operand",
    "member_expression": "object",
    "attribute": "object",
    "subscript": "value",
    "subscript_expression": "object",
    "index_expression": "operand",
}
_VALUE_NAMES = {"identifier", "shorthand_property_identifier_pattern"}
# At most this many lines a call's arguments take their value from.
_VALUE_LINES = 200


# Field accesses: (node type, object field, field-name field). A store
# into ``x.f`` gives the field its value; a read of ``x.f`` takes the
# field's value and what ``x`` holds as a whole; a read of ``x`` takes
# all of it.
_VALUE_FIELDS = {
    "selector_expression": ("operand", "field"),
    "member_expression": ("object", "property"),
    "attribute": ("object", "attribute"),
}
# Nodes that declare names for their own part of a function: comprehensions
# (their loop names) and catch clauses (their parameter); a nested function
# declares its parameters (``_scope_names``).
_COMPREHENSIONS = frozenset(
    {
        "list_comprehension",
        "set_comprehension",
        "dictionary_comprehension",
        "generator_expression",
    }
)


def _pattern_names(node, content):
    """The plain names a binding pattern ``node`` declares (``{a, b: c}``,
    ``[d, ...e]``, ``x, y``), not its keys, types or default values."""
    found, stack = [], [node]
    while stack:
        current = stack.pop()
        if current.type in _VALUE_NAMES:
            found.append(_text(current, content))
        elif current.type == "pair_pattern":
            stack.extend(c for c in (current.child_by_field_name("value"),) if c)
        elif current.type in {"assignment_pattern", "object_assignment_pattern"}:
            stack.extend(c for c in (current.child_by_field_name("left"),) if c)
        elif current.type not in {
            "type_annotation",
            "property_identifier",
            "default_value",
        }:
            stack.extend(current.named_children)
    return found


def _parameter_patterns(function, content):
    """[(position, names)] for the parameters of a JavaScript or TypeScript
    ``function`` that destructure their argument (``function f({ user })``):
    the names take what the argument at that position gives."""
    parameters = function.child_by_field_name("parameters")
    if parameters is None or parameters.type != "formal_parameters":
        return []
    found, position = [], 0
    for item in parameters.named_children:
        if item.type == "comment":
            continue
        pattern = item
        if item.type in {"required_parameter", "optional_parameter"}:
            pattern = item.child_by_field_name("pattern")
        elif item.type == "assignment_pattern":
            pattern = item.child_by_field_name("left")
        if pattern is not None and pattern.type in {"object_pattern", "array_pattern"}:
            found.append((position, _pattern_names(pattern, content)))
        position += 1
    return found


def _scope_names(node, content):
    """The names ``node`` declares for its own part of a function: a
    function's parameters, a comprehension's loop names, a catch clause's
    parameter. None when it declares none."""
    if node.type in _FUNCTION_NODES:
        names = {n for n in _parameter_list(node, content) if n is not None}
        names |= _context_parameters(node, content)
        for _, more in _parameter_patterns(node, content):
            names.update(more)
        parameters = node.child_by_field_name("parameters")
        if parameters is not None and node.type == "function_definition":
            # Python's ``self`` and ``cls`` are the nested function's own.
            names.update(
                _text(c, content)
                for c in parameters.named_children[:1]
                if c.type == "identifier"
            )
        return names or None
    if node.type in _COMPREHENSIONS:
        names = set()
        for clause in node.named_children:
            if clause.type == "for_in_clause":
                left = clause.child_by_field_name("left")
                if left is not None:
                    names.update(_pattern_names(left, content))
        return names or None
    if node.type == "catch_clause":
        parameter = node.child_by_field_name("parameter")
        return set(_pattern_names(parameter, content)) if parameter else None
    return None


class _Scope:
    """Names in ``function``'s body, told apart by where they are declared:
    a name a function nested in it, a comprehension or a catch clause
    declares for itself is not the outer name (``name@start``)."""

    def __init__(self, function, content):
        self.root = function
        self.content = content
        self.names = {}
        # Every name a part of the function declares for itself: any other
        # name is the function's own, with no walk up from where it is read.
        self.declared = set()
        body = function.child_by_field_name("body")
        stack = [] if body is None else [body]
        while stack:
            current = stack.pop()
            if current.type in _FUNCTION_NODES or current.type in (
                _COMPREHENSIONS | {"catch_clause"}
            ):
                names = _scope_names(current, content)
                self.names[current.id] = names
                self.declared |= names or set()
            stack.extend(current.named_children)

    def key(self, identifier):
        name = _text(identifier, self.content)
        if name not in self.declared:
            return name
        child, node = identifier, identifier.parent
        while node is not None and node.id != self.root.id:
            if node.id not in self.names:
                self.names[node.id] = _scope_names(node, self.content)
            declared = self.names[node.id]
            if (
                declared
                and name in declared
                and not _outer_part(node, child, identifier)
            ):
                return f"{name}@{node.start_byte}"
            child, node = node, node.parent
        return name

    def literal_key(self, literal, name):
        return f"{name}@{literal.start_byte}"


def _outer_part(scope, child, identifier):
    """Whether ``identifier`` (in ``child`` of a comprehension ``scope``) is
    in the iterable of its first loop, which the enclosing code evaluates."""
    if scope.type not in _COMPREHENSIONS or child.type != "for_in_clause":
        return False
    first = next((c for c in scope.named_children if c.type == "for_in_clause"), None)
    right = child.child_by_field_name("right")
    return (
        first is not None
        and first.id == child.id
        and right is not None
        and right.start_byte <= identifier.start_byte < right.end_byte
    )


def _key(node, content, scope):
    return scope.key(node) if scope is not None else _text(node, content)


def _field_key(node, content, scope):
    """``x.f`` for a field access whose object is a plain name (or
    ``this``); None otherwise."""
    fields = _VALUE_FIELDS.get(node.type)
    if fields is None:
        return None
    owner = node.child_by_field_name(fields[0])
    field = node.child_by_field_name(fields[1])
    if owner is None or field is None:
        return None
    if owner.type == "identifier":
        return _key(owner, content, scope) + "." + _text(field, content)
    if owner.type == "this":
        return "this." + _text(field, content)
    return None


def _value_targets(node, content, scope=None):
    """The local names an assignment's left side ``node`` gives a value: a
    store into a field of a plain name (``x.f = v``) gives ``x.f``."""
    found, stack = [], [node]
    while stack:
        current = stack.pop()
        if current.type in _VALUE_NAMES:
            found.append(_key(current, content, scope))
        elif current.type in _VALUE_PARTS:
            field = _field_key(current, content, scope)
            if field is not None:
                found.append(field)
                continue
            part = current.child_by_field_name(_VALUE_PARTS[current.type])
            if part is not None:
                stack.append(part)
        elif current.type in {"unary_expression", "pointer_expression"}:
            stack.extend(current.named_children[-1:])
        elif current.type not in {"type_annotation", "field_identifier"}:
            stack.extend(current.named_children)
    return found


# Rows (of the parsed text) whose calls answer with values of their own:
# a value taken from such a call's result is not what it was handed
# (``argument_parameters``). Empty while indexing.
_ANSWERING_ROWS = contextvars.ContextVar("answering_rows", default=frozenset())
# Names that stand for the code's own object (``self``, ``this``, a Go
# receiver), each read as the pseudo-parameter ``pR`` (``argument_parameters``).
_OWN_OBJECT = contextvars.ContextVar("own_object", default=())


def _value_names(node, content, scope=None):
    """The names an expression ``node`` reads (not a field's or a keyword
    argument's own name, nor a Go composite literal's keys): ``x`` for a
    name read whole, ``x.f`` for a field of it."""
    found, stack = set(), [node]
    answering = _ANSWERING_ROWS.get()
    while stack:
        current = stack.pop()
        if (
            answering
            and current.type in _CALL_NODES
            and current.start_point.row in answering
        ):
            # What the call answers is its own value, not what it reads.
            continue
        if _OWN_OBJECT.get() and current.type in _CALL_NODES:
            # A call reads what it is given and what it is called on, not
            # the name of the function it runs.
            arguments = current.child_by_field_name("arguments")
            if arguments is not None:
                stack.append(arguments)
            receiver = _call_receiver(current)
            if receiver is not None:
                stack.append(receiver)
            continue
        if current.type == "this" and _OWN_OBJECT.get():
            found.add("this")
            continue
        # ``{team}`` reads the name ``team`` too.
        if current.type in ("identifier", "shorthand_property_identifier"):
            found.add(_key(current, content, scope))
        elif current.type in _VALUE_FIELDS:
            field = _field_key(current, content, scope)
            if field is not None:
                found.add(field)
            else:
                owner = current.child_by_field_name(_VALUE_FIELDS[current.type][0])
                if owner is not None:
                    stack.append(owner)
        elif current.type == "keyword_argument":
            stack.extend(
                c for c in (current.child_by_field_name("value"),) if c is not None
            )
        elif current.type == "keyed_element":
            stack.extend(
                c for c in (current.child_by_field_name("value"),) if c is not None
            )
        else:
            stack.extend(current.named_children)
    return found


class _Held(dict):
    """{name: where its value comes from}, as ``_value_sources`` finds it.
    ``of(name)`` is what a read of it takes: a name read whole takes its
    fields' values too, a field (``x.f``) what ``x`` holds whole."""

    def __init__(self, *args, fields=None):
        super().__init__(*args)
        self.fields = fields if fields is not None else defaultdict(set)

    def of(self, name):
        found = set(self.get(name, ()))
        if "." in name:
            found |= self.get(name.split(".", 1)[0], set())
        else:
            for field in self.fields.get(name, ()):
                found |= self.get(field, set())
        return found


def _value_lines(node):
    return set(range(node.start_point.row + 1, node.end_point.row + 2))


def _declaration_around(node, caller_line):
    """The function around ``node`` that is the caller's declaration
    (starting on ``caller_line``, or whose declaration around it does)."""
    function = node.parent
    while function is not None:
        if function.type in _FUNCTION_NODES:
            starts = {function.start_point.row + 1}
            outer = function.parent
            for _ in range(2):
                if outer is None:
                    break
                starts.add(outer.start_point.row + 1)
                outer = outer.parent
            if caller_line in starts:
                return function
        function = function.parent
    return None


# Left sides that take a list element by element.
_VALUE_PATTERNS = frozenset(
    {
        "array_pattern",
        "pattern_list",
        "tuple_pattern",
        "list_pattern",
        "expression_list",
    }
)
# Right sides listing one value per element.
_VALUE_LISTS = frozenset({"array", "expression_list", "tuple", "list"})
# Calls whose result lists what their arguments give, element by element:
# JavaScript's Promise.all/allSettled over an array, Python's
# asyncio.gather over its arguments (named through the module).
_VALUE_GATHERS = {
    "Promise.all": "array",
    "Promise.allSettled": "array",
    "asyncio.gather": "arguments",
}


def _value_pairs(left, right, content):
    """[(left nodes, value node)] when an assignment unpacks a list written
    out on its right side element by element (``[me, team] = await
    Promise.all([getMe(), getTeam()])``, ``a, b = f(), g()``, Go's ``a, b
    := f(), g()``): each name takes only its own element's value. None for
    any other assignment."""
    if len(left) != 1 or left[0].type not in _VALUE_PATTERNS:
        return None
    names = left[0].named_children
    if any(n.type in ("rest_pattern", "list_splat_pattern", "comment") for n in names):
        return None
    if left[0].type == "array_pattern":
        # A hole (``[, b]``) shifts the elements: only plain lists.
        commas = [c for c in left[0].children if c.type == ","]
        if len(commas) != max(len(names) - 1, 0) or any(
            a.type == "," and b.type == ","
            for a, b in zip(left[0].children, left[0].children[1:])
        ):
            return None
    value = right
    while value.type in ("await_expression", "await", "parenthesized_expression"):
        inner = value.named_children
        if len(inner) != 1:
            return None
        value = inner[0]
    if value.type in ("call_expression", "call"):
        callee = value.child_by_field_name("function")
        arguments = value.child_by_field_name("arguments")
        kind = _VALUE_GATHERS.get(_text(callee, content)) if callee else None
        if kind is None or arguments is None:
            return None
        items = [c for c in arguments.named_children if c.type != "comment"]
        if kind == "array":
            if len(items) != 1 or items[0].type != "array":
                return None
            value = items[0]
        else:
            elements = items
            value = None
    if value is not None:
        if value.type not in _VALUE_LISTS:
            return None
        elements = [c for c in value.named_children if c.type != "comment"]
    if len(elements) != len(names) or any(
        e.type in ("spread_element", "list_splat") for e in elements
    ):
        return None
    return [([name], element) for name, element in zip(names, elements)]


def _address_arguments(call, content):
    """The local name nodes a Go call takes the address of as an argument
    (``&rows``)."""
    arguments = call.child_by_field_name("arguments")
    found = []
    for argument in [] if arguments is None else arguments.named_children:
        if argument.type != "unary_expression":
            continue
        operator = argument.child_by_field_name("operator")
        operand = argument.child_by_field_name("operand")
        if (
            operator is not None
            and _text(operator, content) == "&"
            and operand is not None
            and operand.type == "identifier"
        ):
            found.append(operand)
    return found


def _unwrapped(node):
    while node is not None and node.type in _FLOW_WRAPPERS:
        inner = [c for c in node.named_children if c.type != "comment"]
        node = inner[0] if len(inner) == 1 else None
    return node


def _call_receiver(call):
    """What a method call is called on (``xs`` in ``xs.map(f)``), or None."""
    target = _call_function(call)
    fields = _VALUE_FIELDS.get(target.type) if target is not None else None
    return None if fields is None else target.child_by_field_name(fields[0])


def _literal_parameters(literal, content, scope):
    """[(position, keys)] of a function literal's parameters, by position."""
    found = [
        (index, [scope.literal_key(literal, name)])
        for index, name in enumerate(_parameter_list(literal, content))
        if name is not None
    ]
    found += [
        (index, [scope.literal_key(literal, n) for n in names])
        for index, names in _parameter_patterns(literal, content)
    ]
    return found


def _value_sources(function, content):
    """{local name: where its value comes from} (``_Held``): the lines whose
    values reach it, and ``pN`` when the function's own parameter N does,
    from its assignments (in closures in it too), regardless of order.

    Besides assignments: a loop or comprehension name takes what it loops
    over; ``with x() as y`` and ``except E as y`` give ``y``; a Go channel
    takes what is sent on it and a type switch's name what it switches on;
    a function literal passed to a call (``xs.map(u => ...)``,
    ``map(lambda u: ..., xs)``) takes, in its parameters, the call's other
    arguments and what it is called on, and one called where it is written
    (``func(x T) {...}(u)``) its arguments by position; a call on a local
    whose result is dropped (``out.append(u)``, ``buf.WriteString(u)``)
    may store its arguments in it; a Go call given a local's address
    (``Find(&rows)``) may fill it. Names a nested function, comprehension
    or catch clause declares for itself are told apart from the outer ones
    (``_Scope``), and a store into a field (``x.f = v``) is kept by field
    (``_Held.of``)."""
    scope = _Scope(function, content)
    sources = {
        name: {f"p{index}"}
        for index, name in enumerate(_parameter_list(function, content))
        if name is not None
    }
    for name in _OWN_OBJECT.get():
        sources.setdefault(name, {"pR"})
    for index, names in _parameter_patterns(function, content):
        for name in names:
            sources.setdefault(name, set()).add(f"p{index}")
    assignments, mutated = [], []
    body = function.child_by_field_name("body")
    stack = [] if body is None else [body]
    while stack:
        current = stack.pop()
        fields = _VALUE_ASSIGNMENTS.get(current.type)
        if fields is not None:
            left = current.children_by_field_name(fields[0])
            right = current.child_by_field_name(fields[1])
            if left and right is not None:
                pairs = _value_pairs(left, right, content)
                if pairs is None:
                    pairs = [(_go_results_held(current, left, right), right)]
                for items, value in pairs:
                    targets = [
                        n
                        for item in items
                        for n in _value_targets(item, content, scope)
                    ]
                    if targets:
                        assignments.append(
                            (
                                targets,
                                _value_lines(value),
                                _value_names(value, content, scope),
                            )
                        )
        elif current.type == "as_pattern":
            # ``with open_it() as y``, ``except E as y``.
            alias = current.child_by_field_name("alias")
            value = next(
                (c for c in current.named_children if c.type != "as_pattern_target"),
                None,
            )
            if alias is not None and value is not None:
                assignments.append(
                    (
                        _value_targets(alias, content, scope),
                        _value_lines(value),
                        _value_names(value, content, scope),
                    )
                )
        elif current.type in _CALL_NODES:
            # Go: a call given a variable's address (``Find(&rows)``,
            # ``json.Unmarshal(data, &cfg)``, ``row.Scan(&id)``) may fill it
            # in: the variable takes the call's value.
            for operand in _address_arguments(current, content):
                target = _key(operand, content, scope)
                assignments.append(
                    (
                        [target],
                        _value_lines(current),
                        _value_names(current, content, scope) - {target},
                    )
                )
            arguments = current.child_by_field_name("arguments")
            items = (
                []
                if arguments is None
                else [
                    a
                    for a in arguments.named_children
                    if a.type not in {"comment", "type_arguments"}
                ]
            )
            receiver = _call_receiver(current)
            called = _unwrapped(_call_function(current))
            if called is not None and called.type in _LITERALS:
                # Called where it is written: its parameters take the
                # arguments by position.
                for index, keys in _literal_parameters(called, content, scope):
                    if index < len(items):
                        assignments.append(
                            (
                                keys,
                                _value_lines(items[index]),
                                _value_names(items[index], content, scope),
                            )
                        )
            for item in items:
                literal = _unwrapped(item)
                if literal is None or literal.type not in _LITERALS:
                    continue
                # A function literal handed to a call: it is called with
                # what the call has, its other arguments and its receiver.
                given = [i for i in items if i.id != item.id]
                if receiver is not None:
                    given.append(receiver)
                if not given:
                    continue
                lines = set().union(*(_value_lines(g) for g in given))
                names = set().union(*(_value_names(g, content, scope) for g in given))
                for _, keys in _literal_parameters(literal, content, scope):
                    assignments.append((keys, lines, names))
            if (
                receiver is not None
                and receiver.type == "identifier"
                and items
                and _result_use(current) == "dropped"
            ):
                # A method call on a local whose result is dropped stores
                # what it is given in the local, or does nothing with it. A
                # function literal it is given is run, not stored.
                stored = [
                    i
                    for i in items
                    if _unwrapped(i) is None or _unwrapped(i).type not in _LITERALS
                ]
                if stored:
                    mutated.append(
                        (
                            _key(receiver, content, scope),
                            set().union(*(_value_lines(i) for i in stored)),
                            set().union(
                                *(_value_names(i, content, scope) for i in stored)
                            ),
                        )
                    )
        stack.extend(current.named_children)
    # Only locals: a name the function assigns (a parameter or a field it
    # is handed may be the caller's, which it does not hold).
    local = {t for targets, _, _ in assignments for t in targets if "." not in t}
    assignments += [
        ([target], lines, names - {target})
        for target, lines, names in mutated
        if target in local and target not in sources
    ]
    fields = defaultdict(set)
    for targets, _, _ in assignments:
        for target in targets:
            if "." in target:
                fields[target.split(".", 1)[0]].add(target)
    held = _Held(sources, fields=fields)
    held.scope = scope
    changed = True
    while changed:
        # Every set only grows, within the function's lines and parameters.
        changed = False
        for targets, lines, names in assignments:
            value = set(lines)
            for name in names:
                value |= held.of(name)
            for target in targets:
                kept = held.setdefault(target, set())
                if not value <= kept:
                    kept |= value
                    changed = True
    return held


def _listed(tokens):
    """``tokens`` in order as a ``value_from`` entry gives them: at most
    ``_VALUE_LINES`` lines, and every parameter."""
    lines = sorted(t for t in tokens if type(t) is int)[:_VALUE_LINES]
    return lines + sorted(t for t in tokens if type(t) is not int)


def _return_sources(function, content, sources):
    """``"line:tokens"`` for each return statement of ``function`` (not of
    the functions in it), as ``CallSite.value_from`` gives an argument's:
    the lines whose values reach what it returns and ``pN`` for its own
    parameters; an expression body is returned. ``["0:"]`` when it returns
    nothing."""
    body = function.child_by_field_name("body")
    if body is None:
        return None
    scope = getattr(sources, "scope", None)
    results = function.child_by_field_name("result")
    # A Go result declared ``error``: what a return statement gives there is
    # the error, not the value.
    errors = (
        [
            _text(t, content) == "error"
            for item in results.named_children
            if item.type == "parameter_declaration"
            for t in [item.child_by_field_name("type")]
            * max(1, len(item.children_by_field_name("name")))
        ]
        if results is not None and results.type == "parameter_list"
        else [_text(results, content) == "error"]
        if results is not None and results.type == "type_identifier"
        else []
    )
    named = (
        {
            _text(n, content)
            for item in results.named_children
            if item.type == "parameter_declaration"
            and _text(item.child_by_field_name("type"), content) != "error"
            for n in item.children_by_field_name("name")
        }
        if results is not None and results.type == "parameter_list"
        else set()
    )
    returns = []
    if body.type not in {"block", "statement_block", "compound_statement"}:
        returns.append((body, [body]))
    stack = [body]
    while stack:
        current = stack.pop()
        if current.type == "return_statement":
            values = [c for c in current.named_children if c.type != "comment"]
            returns.append((current, values))
        elif current is body or current.type not in _FUNCTION_NODES:
            stack.extend(current.named_children)
    found = []
    for statement, values in returns:
        bare = not values
        if len(values) == 1 and values[0].type == "expression_list":
            values = [v for v in values[0].named_children if v.type != "comment"]
        if len(values) == len(errors):
            values = [v for v, error in zip(values, errors) if not error]
        tokens = set().union(*(_value_lines(v) for v in values))
        names = set().union(*(_value_names(v, content, scope) for v in values))
        if bare:
            # A bare Go return returns its named results.
            names = named
        for name in names:
            tokens |= _held_of(sources, name)
        found.append(
            f"{statement.start_point.row + 1}:"
            + ",".join(str(t) for t in _listed(tokens))
        )
    return found or ["0:"]


# Literals that build a record from named entries, and their entries: a
# JavaScript/TypeScript object's pairs, a Go composite literal's keyed
# elements, a Python dict's pairs and a call's keyword arguments.
_RECORD_LITERALS = {
    "object": ("pair",),
    "literal_value": ("keyed_element",),
    "dictionary": ("pair",),
    "argument_list": ("keyword_argument",),
}
# A member read: its object and the member's name, by field.
_MEMBER_READS = {
    "member_expression": ("object", "property"),
    "selector_expression": ("operand", "field"),
    "attribute": ("object", "attribute"),
}
# A value that falls back to another (``a.b ?? null``, ``a.b or ""``)
# still copies ``a.b``.
_FALLBACKS = {"??", "||", "or"}


def _entry_parts(entry, content):
    """``(key, value)`` nodes of a literal entry, the key's text bare."""
    if entry.type == "keyword_argument":
        key, value = (
            entry.child_by_field_name("name"),
            entry.child_by_field_name("value"),
        )
    elif entry.type == "pair":
        key, value = (
            entry.child_by_field_name("key"),
            entry.child_by_field_name("value"),
        )
    else:
        named = [c for c in entry.named_children if c.type != "comment"]
        if len(named) != 2:
            return None, None
        key, value = named
    if key is None or value is None:
        return None, None
    while key.type == "literal_element" and key.named_children:
        key = key.named_children[0]
    while value.type == "literal_element" and value.named_children:
        value = value.named_children[0]
    text = _text(key, content).strip("\"'`")
    return (text if text.isidentifier() else None), value


def _copied_member(value, content):
    """``(object text, member name)`` when ``value`` reads a member, through
    parentheses and fallbacks; else None."""
    while True:
        if value.type == "parenthesized_expression" and value.named_children:
            value = value.named_children[0]
        elif value.type in ("binary_expression", "boolean_operator"):
            operator = value.child_by_field_name("operator")
            left = value.child_by_field_name("left")
            if operator is None or left is None:
                return None
            if _text(operator, content) not in _FALLBACKS:
                return None
            value = left
        else:
            break
    fields = _MEMBER_READS.get(value.type)
    if fields is None:
        return None
    holder = value.child_by_field_name(fields[0])
    member = value.child_by_field_name(fields[1])
    if holder is None or member is None:
        return None
    return _text(holder, content), _text(member, content)


def _member_copies(function, content):
    """``"first-last:name,name"`` for each record literal in ``function``'s
    body (closures in it too) that copies two or more members of one object
    under their own names (``{id: f.id, value: f.value}``,
    ``T{Name: v.Name}``, ``dict(name=v.name)``): the lines it spans and the
    member names it copies. Code that copies a record entry by entry carries
    only the members it names, so a member added to that record is dropped
    there until the copy names it too. None when there is none."""
    body = function.child_by_field_name("body")
    if body is None:
        return None
    found = []
    stack = [body]
    while stack:
        current = stack.pop()
        stack.extend(current.named_children)
        entries = _RECORD_LITERALS.get(current.type)
        if entries is None:
            continue
        by_holder = defaultdict(set)
        for entry in current.named_children:
            if entry.type not in entries:
                continue
            key, value = _entry_parts(entry, content)
            if key is None:
                continue
            copied = _copied_member(value, content)
            if copied is not None and copied[1].lower() == key.lower():
                by_holder[copied[0]].add(copied[1])
        names = max(by_holder.values(), key=len, default=set())
        if len(names) >= 2:
            found.append(
                f"{current.start_point.row + 1}-{current.end_point.row + 1}:"
                + ",".join(sorted(names))
            )
    return sorted(found) or None


def _field_store_sources(function, content, sources):
    """``"line:tokens"`` for each line of ``function``'s body (closures in
    it too) that stores into a field or element of an object (``o.f = v``,
    ``o[k] = v``), as ``CallSite.value_from`` gives an argument's: the
    lines whose values reach what it stores and ``pN`` for the function's
    own parameters (``_value_sources``); None when there is none."""
    body = function.child_by_field_name("body")
    if body is None:
        return None
    scope = getattr(sources, "scope", None)
    found = defaultdict(set)
    stack = [body]
    while stack:
        current = stack.pop()
        stack.extend(current.named_children)
        fields = _VALUE_ASSIGNMENTS.get(current.type)
        if fields is None or current.type in _LOOP_ASSIGNMENTS:
            continue
        right = current.child_by_field_name(fields[1])
        if right is None:
            continue
        stored = [
            item
            for item in current.children_by_field_name(fields[0])
            for item in (
                item.named_children
                if item.type in {"expression_list", "pattern_list", "tuple_pattern"}
                else [item]
            )
            if item.type in _VALUE_PARTS
        ]
        if not stored:
            continue
        tokens = set(_value_lines(right))
        for name in _value_names(right, content, scope):
            tokens |= _held_of(sources, name)
        for item in stored:
            found[item.start_point.row + 1] |= tokens
    if not found:
        return None
    return [
        f"{line}:" + ",".join(str(t) for t in _listed(found[line]))
        for line in sorted(found)
    ]


def _held_of(sources, name):
    return sources.of(name) if isinstance(sources, _Held) else sources.get(name, set())


def _parameter_line_kinds(function, content, sources=None):
    """(whole, parts), read in one walk of ``function``'s body. whole:
    ``"line:N,M"`` for each line that reads its own parameters N and M, or
    a local that holds their value (``_value_sources``), whole (not a
    field or element of it, nor where an assignment stores into it), in
    line order; parts: the lines that read a field or element of them
    instead. Each is None when there is none."""
    body = function.child_by_field_name("body")
    if body is None:
        return None, None
    if sources is None:
        sources = _value_sources(function, content)
    scope = getattr(sources, "scope", None) or _Scope(function, content)

    known = {}

    def positions(name):
        if name not in known:
            known[name] = {
                t[1:]
                for t in _held_of(sources, name)
                if isinstance(t, str) and t.startswith("p")
            }
        return known[name]

    # Only the parameter itself is a whole read: a field or element of it
    # (``o.Title``) is a part, another value.
    found = {False: defaultdict(set), True: defaultdict(set)}
    stack = [body]
    while stack:
        current = stack.pop()
        if current.type in _VALUE_NAMES or current.type == (
            "shorthand_property_identifier"
        ):
            held = positions(scope.key(current))
            if held:
                outer = current.parent
                part = (
                    outer is not None
                    and outer.type in _VALUE_PARTS
                    and outer.child_by_field_name(_VALUE_PARTS[outer.type]) == current
                )
                found[part][current.start_point.row + 1] |= held
        fields = _VALUE_ASSIGNMENTS.get(current.type)
        right = None if fields is None else current.child_by_field_name(fields[1])
        # What an assignment stores into is no read of it.
        stack.extend(current.named_children if right is None else [right])
    return tuple(
        [
            f"{line}:" + ",".join(sorted(lines[line], key=int))
            for line in sorted(lines)[:_VALUE_LINES]
        ]
        if lines
        else None
        for lines in (found[False], found[True])
    )


def _receiver_name(function, content):
    """The name ``function``'s own object goes by in its body: a Go
    method's receiver, the first parameter of a Python method defined in a
    class body (``self``, ``cls``); None otherwise (JavaScript and
    TypeScript use ``this``)."""
    if function.type == "method_declaration":
        receiver = function.child_by_field_name("receiver")
        for item in receiver.named_children if receiver is not None else ():
            if item.type == "parameter_declaration":
                name = item.child_by_field_name("name")
                return _text(name, content) if name is not None else None
        return None
    if function.type != "function_definition":
        return None
    holder = function.parent
    if holder is not None and holder.type == "decorated_definition":
        holder = holder.parent
    if (
        holder is None
        or holder.type != "block"
        or holder.parent is None
        or holder.parent.type != "class_definition"
    ):
        return None
    parameters = function.child_by_field_name("parameters")
    for item in parameters.named_children if parameters is not None else ():
        if item.type == "identifier":
            return _text(item, content)
        if item.type in {"typed_parameter", "default_parameter"}:
            name = next(
                (c for c in item.named_children if c.type == "identifier"), None
            )
            return _text(name, content) if name is not None else None
        return None
    return None


# Assignments that bind loop or channel names, not stores into an object.
_LOOP_ASSIGNMENTS = frozenset(
    {
        "range_clause",
        "for_in_statement",
        "for_statement",
        "for_in_clause",
        "send_statement",
        "type_switch_statement",
        "receive_statement",
    }
)


_SHADOWING = {
    "for_statement",
    "for_in_statement",
    "for_range_loop",
}


def _object_root(value):
    """The name an expression is an alias of or a part of (``m`` in
    ``m[k].f``, ``*p``), or the expression itself."""
    if value.type in {"expression_list", "pattern_list"}:
        items = [c for c in value.named_children if c.type != "comment"]
        if len(items) == 1:
            value = items[0]
    while value.type in _VALUE_PARTS or value.type in {
        "parenthesized_expression",
        "unary_expression",
        "pointer_expression",
    }:
        inner = (
            value.child_by_field_name(_VALUE_PARTS[value.type])
            if value.type in _VALUE_PARTS
            else (value.named_children[-1] if value.named_children else None)
        )
        if inner is None:
            break
        value = inner
    return value


def _shadowed_by(node, name, function, content):
    """What the declaration of ``name`` nearest ``node`` inside a block of
    ``function`` gives it (the root of what a Go ``range`` or a loop
    iterates, the right side of a ``:=`` or ``let`` before it in an
    enclosing block); None when no block in the function declares it
    again (it is the function's own name: a parameter, the receiver)."""
    child, current = node, node.parent
    while current is not None and current.id != function.id:
        if current.type in _SHADOWING:
            clauses = [current] + [
                c for c in current.named_children if c.type == "range_clause"
            ]
            for clause in clauses:
                left = clause.child_by_field_name("left")
                right = clause.child_by_field_name("right")
                if (
                    left is not None
                    and right is not None
                    and left.id != child.id
                    and name in _declared_names(left, content)
                ):
                    return _object_root(right)
        for sibling in current.named_children:
            if sibling.id == child.id or sibling.start_byte >= child.start_byte:
                break
            declarators = [sibling] + [
                c for c in sibling.named_children if c.type in _LOCAL_DECLARATIONS
            ]
            for declarator in declarators:
                field = _LOCAL_DECLARATIONS.get(declarator.type)
                if field is None:
                    continue
                for target in declarator.children_by_field_name(field):
                    if name in _declared_names(target, content):
                        right = declarator.child_by_field_name(
                            "right"
                        ) or declarator.child_by_field_name("value")
                        return _object_root(right) if right is not None else target
        child, current = current, current.parent
    return None


def _declared_names(node, content):
    found, stack = set(), [node]
    while stack:
        n = stack.pop()
        if n.type == "identifier":
            found.add(_text(n, content))
        elif n.type in {"expression_list", "pattern_list", "tuple_pattern"}:
            stack.extend(n.named_children)
    return found


def _builds(call, content):
    """Whether ``call`` builds a new object: ``new X()`` in JavaScript and
    TypeScript, Go's ``new`` and ``make``."""
    if call.type == "new_expression":
        return True
    function = _call_function(call)
    return function is not None and _text(function, content) in {"new", "make"}


def _object_origins(function, content, scope):
    """{local name: where the object it names comes from}: ``pN`` for the
    function's parameter N (or a part of it, ``x := m[k]``, ``for _, t :=
    range ts``), ``r`` for its own object, ``l`` for one it builds or gets
    from a call. Stores into a name's fields are not where it comes from."""
    receiver = _receiver_name(function, content)
    origins = {
        name: {f"p{index}"}
        for index, name in enumerate(_parameter_list(function, content))
        if name is not None
    }
    for index, names in _parameter_patterns(function, content):
        for name in names:
            origins.setdefault(name, set()).add(f"p{index}")
    if receiver is not None:
        origins.setdefault(receiver, set()).add("r")
    pairs = []
    body = function.child_by_field_name("body")
    stack = [] if body is None else [body]
    while stack:
        current = stack.pop()
        stack.extend(current.named_children)
        fields = _VALUE_ASSIGNMENTS.get(current.type)
        if fields is None:
            continue
        right = current.child_by_field_name(fields[1])
        if right is None:
            continue
        # Only an alias of an object or a part of one is that object (``t
        # := m[k]``, ``x = obj.items``, a loop over it); what a call or any
        # other expression gives is another.
        names = set()
        values = (
            [c for c in right.named_children if c.type != "comment"]
            if right.type in {"expression_list", "pattern_list"}
            else [right]
        )
        for value in values:
            while value.type in _VALUE_PARTS or value.type in {
                "parenthesized_expression",
                "unary_expression",
                "pointer_expression",
            }:
                inner = (
                    value.child_by_field_name(_VALUE_PARTS[value.type])
                    if value.type in _VALUE_PARTS
                    else (value.named_children[-1] if value.named_children else None)
                )
                if inner is None:
                    break
                value = inner
            if value.type == "identifier":
                names.add(_key(value, content, scope))
            elif value.type == "this":
                names.add("this")
            elif value.type in _CALL_NODES and not _builds(value, content):
                # What a call returns may be an object other code holds
                # too (a registry's entry, a cached one).
                names.add("@call")
        for item in current.children_by_field_name(fields[0]):
            stack_names = [item]
            while stack_names:
                n = stack_names.pop()
                if n.type == "identifier":
                    pairs.append((_key(n, content, scope), names))
                elif n.type in {
                    "expression_list",
                    "pattern_list",
                    "tuple_pattern",
                    "list_pattern",
                }:
                    stack_names.extend(n.named_children)
    for target, _ in pairs:
        origins.setdefault(target, {"l"})
    origins.setdefault("this", {"r"})
    origins["@call"] = {"g"}
    changed = True
    while changed:
        changed = False
        for target, names in pairs:
            got = set()
            for name in names:
                got |= {t for t in origins.get(name, ()) if t != "l"}
            if not got <= origins[target]:
                origins[target] |= got
                changed = True
    return origins


def _field_store_lines(function, content, sources=None):
    """``"line:kinds"`` for each line of ``function``'s body that stores
    into a field or element of an object (``o.f = v``, ``o[k] = v``,
    ``o[k].f = v``), by whose object it is: ``pN`` for one the function
    was handed as its parameter N (or a local holding one), ``r`` for the
    function's own object (a receiver, ``self``, ``this``), ``l`` for one
    only the function holds (a local it builds or gets), ``g`` for any
    other (a package variable, a captured name, a call's result). A store
    into a field of one object reaches the code that object goes to, not
    every reader of the field; None when there is none."""
    body = function.child_by_field_name("body")
    if body is None:
        return None
    if sources is None:
        sources = _value_sources(function, content)
    scope = getattr(sources, "scope", None) or _Scope(function, content)
    receiver = _receiver_name(function, content)

    stores = []
    stack = [body]
    while stack:
        current = stack.pop()
        stack.extend(current.named_children)
        fields = _VALUE_ASSIGNMENTS.get(current.type)
        if fields is None or current.type in _LOOP_ASSIGNMENTS:
            continue
        items = []
        for item in current.children_by_field_name(fields[0]):
            if item.type in {"expression_list", "pattern_list", "tuple_pattern"}:
                items.extend(c for c in item.named_children if c.type != "comment")
            else:
                items.append(item)
        for item in items:
            # ``*p = v`` stores into what ``p`` points to.
            pointee = False
            while item.type in {"parenthesized_expression", "unary_expression"}:
                if not item.named_children:
                    break
                pointee = pointee or item.type == "unary_expression"
                item = item.named_children[-1]
            if item.type not in _VALUE_PARTS and not (
                pointee and item.type == "identifier"
            ):
                continue
            root = item
            while root.type in _VALUE_PARTS or root.type in {
                "parenthesized_expression",
                "unary_expression",
            }:
                inner = (
                    root.child_by_field_name(_VALUE_PARTS[root.type])
                    if root.type in _VALUE_PARTS
                    else (root.named_children[-1] if root.named_children else None)
                )
                if inner is None:
                    break
                root = inner
            stores.append((item.start_point.row + 1, root))
    if not stores:
        return None
    declared = _redeclared(
        function,
        content,
        {_text(r, content) for _, r in stores if r.type == "identifier"},
    )

    origins = _object_origins(function, content, scope)
    handed_names = {
        name: {f"p{index}"}
        for index, name in enumerate(_parameter_list(function, content))
        if name is not None
    }

    def kinds(root):
        if root.type == "this":
            return {"r"}
        if root.type != "identifier":
            return {"g"}
        name = _text(root, content)
        key = _key(root, content, scope)
        value = _shadowed_by(root, name, function, content)
        if value is not None:
            # A name a block declares again (a loop's, a ``:=`` in it):
            # that object, not the parameter or receiver of the same name.
            if value.type == "identifier":
                inner = _key(value, content, scope)
                if inner != key:
                    found = origins.get(inner)
                    if found is None:
                        local = _redeclared(function, content, {_text(value, content)})
                        return {"l"} if local else {"g"}
                    handed = {t for t in found if t.startswith("p")}
                    return handed | (found & {"g", "r"}) or {"l"}
            if value.type == "this":
                return {"r"}
            if value.type in _CALL_NODES and not _builds(value, content):
                return {"g"}
            return {"l"}
        if name == receiver and key == name:
            return {"r"}
        if key in handed_names:
            # The function's own parameter: the object its caller hands.
            return set(handed_names[key])
        found = origins.get(key)
        if found is None:
            return {"l"} if name in declared else {"g"}
        handed = {t for t in found if t.startswith("p")} | (found & {"g"})
        return handed or (found & {"r"}) or {"l"}

    found = defaultdict(set)
    for line, root in stores:
        found[line] |= kinds(root)
    if not found:
        return None
    return [
        f"{line}:" + ",".join(sorted(found[line]))
        for line in sorted(found)[:_VALUE_LINES]
    ]


def _value_token_order(token):
    return (0, token, "") if type(token) is int else (1, 0, token)


def _value_from(node, content, caller_line, cache):
    """``CallSite.value_from`` of the call ``node``."""
    if caller_line is None:
        return None
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return None
    items = [
        a
        for a in arguments.named_children
        if a.type not in {"comment", "type_arguments"}
    ]
    if not items:
        return None
    function = _declaration_around(node, caller_line)
    if function is None:
        return None
    if function.id not in cache:
        cache[function.id] = _value_sources(function, content)
    sources = cache[function.id]
    found, position = [], 0
    for item in items:
        keyword = item.type in {
            "keyword_argument",
            "spread_element",
            "list_splat",
            "dictionary_splat",
        } or (item.type == "variadic_argument")
        literal = _unwrapped(item)
        if literal is not None and literal.type in _LITERALS:
            # A function handed over is a function: what it holds is what
            # it reads from around it, not every line of its body (the
            # calls in it are the declaration's own).
            tokens = {item.start_point.row + 1}
        else:
            tokens = _value_lines(item)
        for name in _value_names(item, content, sources.scope):
            tokens |= sources.of(name)
        found.append(
            ("*" if keyword else str(position))
            + ":"
            + ",".join(str(t) for t in _listed(tokens))
        )
        if not keyword:
            position += 1
    return tuple(found)


def argument_parameters(
    path, source_code, call_row, callee, positions, answering_rows=(), called_on=False
):
    """Where the arguments a function's call gives come from, read from its
    own text ``source_code`` (``path`` names its language): of the call to
    ``callee`` (its last name) on ``call_row`` (0-based in the text), the
    arguments at ``positions`` (None: all; keyword and spread arguments
    always), as the function's own parameters they take values from (their
    indexes, as ``CallSite.value_from`` numbers them), ``"R"`` when they
    read the function's own object (``self``, ``this``, a Go receiver) and
    ``"F"`` when they read a name from around the function (an outer
    function's, a module's).
    Values taken from the result of a call on ``answering_rows`` (code that
    answers with values of its own, not what it is handed) are not
    followed into what that call was given. None when the call or the
    function is not found. With ``called_on``, what the call is made on is
    read as well: ``"S"`` when it is the function's own object (a method
    calling another on itself), else the parameters it takes its value
    from, as for an argument."""
    from ..scip.indexers import LANGUAGE_SUFFIXES
    from .text_check import _parser

    suffix = "." + path.rpartition(".")[2] if "." in (path or "") else ""
    language = LANGUAGE_SUFFIXES.get(suffix)
    parser = _parser(language, suffix) if language else None
    if parser is None or not source_code:
        return None
    import textwrap

    function = None
    # A method's text alone is not a whole file in every language: it is
    # read again inside a class when it does not parse as one.
    for before, text in (("", textwrap.dedent(source_code)), ("class _ {\n", None)):
        if text is None:
            text = before + textwrap.dedent(source_code) + "\n}"
        content = text.encode()
        tree = parse_source(parser, language, suffix, content)
        function = next(
            (
                n
                for n in _walk_down(tree.root_node)
                if n.type in _FUNCTION_NODES and not n.has_error
            ),
            None,
        )
        if function is not None:
            shift = before.count("\n")
            call_row += shift
            answering_rows = {r + shift for r in answering_rows}
            break
    if function is None:
        return None
    short = callee.rsplit(".", 1)[-1]
    call = None
    for node in _walk_down(function):
        if (
            node.type in _CALL_NODES
            and node.start_point.row <= call_row <= node.end_point.row
        ):
            called = _call_function(node)
            text = _text(called, content) if called is not None else ""
            if re.search(rf"(^|[.\s]){re.escape(short)}\s*$", text or ""):
                if call is None or node.start_point.row >= call.start_point.row:
                    call = node
    if call is None:
        return None
    own = ["self", "cls", "this"]
    receiver = function.child_by_field_name("receiver")
    if receiver is not None:
        own += [
            m for m in re.findall(r"\(\s*([A-Za-z_]\w*)\s", _text(receiver, content))
        ]
    rows = _ANSWERING_ROWS.set(frozenset(answering_rows))
    names = _OWN_OBJECT.set(tuple(own))
    try:
        sources = _value_sources(function, content)
        arguments = call.child_by_field_name("arguments")
        items = [
            a
            for a in (arguments.named_children if arguments is not None else ())
            if a.type not in {"comment", "type_arguments"}
        ]
        found, position = set(), 0
        for item in items:
            keyword = item.type in {
                "keyword_argument",
                "spread_element",
                "list_splat",
                "dictionary_splat",
                "variadic_argument",
            }
            if keyword or positions is None or position in positions:
                for name in _value_names(item, content, sources.scope):
                    base = name.split(".")[0]
                    if base in own:
                        found.add("R")
                        continue
                    held = sources.of(name)
                    if base not in sources and not held:
                        # Neither a parameter nor a name the function
                        # assigns: one from around it (an outer function's,
                        # a module's).
                        found.add("F")
                    for token in held:
                        if isinstance(token, str) and token.startswith("p"):
                            found.add(token[1:])
            if not keyword:
                position += 1
        on = _call_receiver(call) if called_on else None
        for name in _value_names(on, content, sources.scope) if on is not None else ():
            base = name.split(".")[0]
            if base in own:
                # Its own object when called on it whole. A field of it (a
                # client, a store it holds) was set by whatever made the
                # object, not handed to this call: not followed.
                if name == base:
                    found.add("S")
                continue
            for token in sources.of(name):
                if isinstance(token, str) and token.startswith("p"):
                    found.add(token[1:])
        return {int(t) if t.isdigit() else t for t in found}
    finally:
        _ANSWERING_ROWS.reset(rows)
        _OWN_OBJECT.reset(names)


# Where statements sit: a function's body and the blocks inside it.
_STATEMENT_HOLDERS = {
    "block",
    "statement_block",
    "program",
    "module",
    "source_file",
    "switch_body",
    "expression_switch_statement",
    "communication_case",
    "expression_case",
    "default_case",
    "switch_case",
    "switch_default",
}


def row_parameters(path, source_code, row):
    """The parameters (indexes, as ``CallSite.value_from`` numbers them)
    the statement holding ``row`` (0-based in the text) reads values from,
    through the names the function assigns from them; read from the
    function's own text ``source_code`` the same way in every language.
    None when the function or the row is not found."""
    from ..scip.indexers import LANGUAGE_SUFFIXES
    from .text_check import _parser

    suffix = "." + path.rpartition(".")[2] if "." in (path or "") else ""
    language = LANGUAGE_SUFFIXES.get(suffix)
    parser = _parser(language, suffix) if language else None
    if parser is None or not source_code:
        return None
    import textwrap

    function = None
    for before, text in (("", textwrap.dedent(source_code)), ("class _ {\n", None)):
        if text is None:
            text = before + textwrap.dedent(source_code) + "\n}"
        content = text.encode()
        tree = parse_source(parser, language, suffix, content)
        function = next(
            (
                n
                for n in _walk_down(tree.root_node)
                if n.type in _FUNCTION_NODES and not n.has_error
            ),
            None,
        )
        if function is not None:
            row += before.count("\n")
            break
    if function is None or not (
        function.start_point.row <= row <= function.end_point.row
    ):
        return None
    line = content.split(b"\n")[row] if row < content.count(b"\n") + 1 else b""
    column = len(line) - len(line.lstrip())
    node = function.descendant_for_point_range((row, column), (row, column))
    inner = node
    while inner is not None and inner != function and inner.type not in _CALL_NODES:
        inner = inner.parent
    while (
        node is not None
        and node.parent is not None
        and node.parent.type not in _STATEMENT_HOLDERS
        and node.parent != function
    ):
        node = node.parent
    if node is None or node == function:
        return None
    # The calls the row makes, when it starts any: what they are given and
    # called on (not what other parts of the statement read, such as the
    # error a Go ``if`` tests).
    reads, stack = [], [node]
    while stack:
        current = stack.pop()
        if current.type in _CALL_NODES and current.start_point.row == row:
            reads.append(current)
            continue
        stack.extend(current.named_children)
    if not reads and inner is not None and inner.type in _CALL_NODES:
        # A row inside a call that starts above it.
        reads.append(inner)
    own = ["self", "cls", "this"]
    receiver = function.child_by_field_name("receiver")
    if receiver is not None:
        own += re.findall(r"\(\s*([A-Za-z_]\w*)\s", _text(receiver, content))
    names = _OWN_OBJECT.set(tuple(own))
    try:
        sources = _value_sources(function, content)
        found = set()
        given = []
        for call in reads:
            # What a call chain is given: each call's arguments, not the
            # name it starts from (a connection, a client) unless that is
            # a call's result.
            while call is not None and call.type in _CALL_NODES:
                arguments = call.child_by_field_name("arguments")
                if arguments is not None:
                    given.append(arguments)
                call = _call_receiver(call)
                while call is not None and call.type in _VALUE_FIELDS:
                    call = call.child_by_field_name(_VALUE_FIELDS[call.type][0])
        read = {
            n
            for r in (given if reads else [node])
            for n in _value_names(r, content, sources.scope)
        }
        for name in read:
            for token in sources.of(name):
                if isinstance(token, str) and token[:1] == "p" and token[1:].isdigit():
                    found.add(int(token[1:]))
        return found
    finally:
        _OWN_OBJECT.reset(names)


def _walk_down(node):
    stack = [node]
    while stack:
        current = stack.pop(0)
        yield current
        stack[0:0] = current.children


# How deep ``CallSite.passes`` lists the keys of nested literals, and how
# many entries it keeps at most.
_PASSES_DEPTH = 3
_PASSES_LIMIT = 64
# Literals whose keys name what they give: object, dict and struct literals.
_KEYED_LITERALS = {"object", "dictionary", "literal_value"}


def _keyed_literal(node):
    """The keyed literal ``node`` is, through parentheses, ``&``, type
    assertions and a Go composite literal's type; None otherwise."""
    while node is not None:
        if node.type in _KEYED_LITERALS:
            return node
        if node.type == "composite_literal":
            node = node.child_by_field_name("body")
        elif node.type in {
            "literal_element",
            "parenthesized_expression",
            "unary_expression",
            "as_expression",
            "satisfies_expression",
            "non_null_expression",
            "type_assertion",
        }:
            node = next(
                (
                    c
                    for c in node.named_children
                    if c.type in _KEYED_LITERALS
                    or c.type
                    in {
                        "composite_literal",
                        "literal_element",
                        "parenthesized_expression",
                        "unary_expression",
                        "object",
                        "dictionary",
                    }
                ),
                None,
            )
        else:
            return None
    return None


def _literal_keys(literal, content, prefix, out, depth):
    """``prefix.key`` for each key ``literal`` gives, nested literals'
    keys too (``prefix.key.inner``); ``prefix.*`` for a spread, whose keys
    are not known."""
    for item in literal.named_children:
        key = value = None
        if item.type == "pair":
            key, value = (
                item.child_by_field_name("key"),
                item.child_by_field_name("value"),
            )
        elif item.type == "keyed_element":
            parts = [c for c in item.named_children if c.type != "comment"]
            if len(parts) == 2:
                key, value = parts
        elif item.type in {"shorthand_property_identifier"}:
            key = item
        elif item.type in {"spread_element", "dictionary_splat"}:
            out.append(prefix + ".*")
            continue
        if key is None:
            continue
        while key.type == "literal_element" and key.named_children:
            key = key.named_children[0]
        name = _text(key, content)
        if key.type in {"string", "string_literal", "interpreted_string_literal"}:
            name = name.strip("\"'`")
            if not name.isidentifier():
                continue
        elif key.type not in {
            "identifier",
            "property_identifier",
            "field_identifier",
            "shorthand_property_identifier",
        }:
            continue
        out.append(f"{prefix}.{name}")
        inner = _keyed_literal(value) if value is not None else None
        if inner is not None and depth < _PASSES_DEPTH:
            _literal_keys(inner, content, f"{prefix}.{name}", out, depth + 1)


def _assigned_keys(function, name, before, content, prefix, out):
    """Keys a local ``name`` holds before byte ``before`` of ``function``:
    those of the keyed literal it is bound to, and the fields assigned on it
    (``name.f = v``, ``name["f"] = v``). False when it is bound more than
    once or to something else, so its keys are not known."""
    bound, fields = [], []
    stack = [function]
    while stack:
        current = stack.pop()
        if current.start_byte >= before:
            continue
        stack.extend(current.named_children)
        left = right = None
        if current.type in {
            "variable_declarator",
            "assignment",
            "assignment_expression",
        }:
            left = current.child_by_field_name("name") or current.child_by_field_name(
                "left"
            )
            right = current.child_by_field_name("value") or current.child_by_field_name(
                "right"
            )
        elif current.type in {
            "short_var_declaration",
            "assignment_statement",
            "var_spec",
        }:
            lefts = current.child_by_field_name("left") or current.child_by_field_name(
                "name"
            )
            rights = current.child_by_field_name(
                "right"
            ) or current.child_by_field_name("value")
            if lefts is not None and rights is not None:
                ls = (
                    [c for c in lefts.named_children]
                    if lefts.type == "expression_list"
                    else [lefts]
                )
                rs = (
                    [c for c in rights.named_children]
                    if rights.type == "expression_list"
                    else [rights]
                )
                if len(ls) == len(rs):
                    for left_item, right_item in zip(ls, rs):
                        _assigned_one(
                            left_item, right_item, name, content, bound, fields
                        )
            continue
        if left is not None:
            _assigned_one(left, right, name, content, bound, fields)
    if len(bound) != 1:
        return False
    literal = _keyed_literal(bound[0]) if bound[0] is not None else None
    if literal is None:
        return False
    _literal_keys(literal, content, prefix, out, 1)
    out.extend(f"{prefix}.{f}" for f in fields)
    return True


def _assigned_one(left, right, name, content, bound, fields):
    if left.type == "identifier" and _text(left, content) == name:
        bound.append(right)
        return
    if left.type in {"member_expression", "attribute", "selector_expression"}:
        owner = left.child_by_field_name("object") or left.child_by_field_name(
            "operand"
        )
        field = (
            left.child_by_field_name("property")
            or left.child_by_field_name("attribute")
            or left.child_by_field_name("field")
        )
        if (
            owner is not None
            and field is not None
            and owner.type == "identifier"
            and _text(owner, content) == name
        ):
            fields.append(_text(field, content))
    elif left.type in {"subscript", "subscript_expression"}:
        owner = left.child_by_field_name("value") or left.child_by_field_name("object")
        key = left.child_by_field_name("subscript") or left.child_by_field_name("index")
        if (
            owner is not None
            and key is not None
            and owner.type == "identifier"
            and _text(owner, content) == name
            and key.type == "string"
        ):
            field = _text(key, content).strip("\"'`")
            if field.isidentifier():
                fields.append(field)


def _passes(node, content, caller_line):
    """``CallSite.passes`` of the call ``node``."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return None
    items = [
        a
        for a in arguments.named_children
        if a.type not in {"comment", "type_arguments"}
    ]
    function = (
        _declaration_around(node, caller_line) if caller_line is not None else None
    )
    found, position = [], 0
    for item in items:
        if item.type in {
            "spread_element",
            "list_splat",
            "dictionary_splat",
            "variadic_argument",
        }:
            found.append("*")
            continue
        if item.type == "keyword_argument":
            name = _text(item.child_by_field_name("name"), content)
            found.append(name + "=")
            prefix, value = name + "=", item.child_by_field_name("value")
        else:
            prefix, value = str(position), item
            found.append(prefix)
            position += 1
        literal = _keyed_literal(value) if value is not None else None
        if literal is not None:
            _literal_keys(literal, content, prefix, found, 1)
        elif value is not None and value.type == "identifier" and function is not None:
            _assigned_keys(
                function, _text(value, content), node.start_byte, content, prefix, found
            )
    if not found:
        return None
    unique = list(dict.fromkeys(found))
    return tuple(unique[:_PASSES_LIMIT])


def _receiver_from(node, content, caller_line, cache):
    """``CallSite.receiver_from`` of the call ``node``: the parameters of
    the caller's declaration that what the call is made on takes its value
    from (``res`` in ``res.status(200).json(x)``, ``w`` in
    ``json.NewEncoder(w).Encode(x)``)."""
    receiver = _call_receiver(node)
    if caller_line is None or receiver is None:
        return None
    function = _declaration_around(node, caller_line)
    if function is None:
        return None
    if function.id not in cache:
        cache[function.id] = _value_sources(function, content)
    sources = cache[function.id]
    found = set()
    for name in _value_names(receiver, content, sources.scope):
        found |= {t for t in sources.of(name) if isinstance(t, str)}
    return tuple(sorted(found, key=lambda t: int(t[1:]))) or None


def _catch_site(node):
    """(kind, handler) of the call ``node``: ``("try", catch clause)`` when
    it sits in the body of a try statement with a catch (``except``) clause,
    inside the same function; ``("catch", the .catch call's argument)``
    when a promise's ``.catch(...)`` is chained on it; ``("err", the if
    statement)`` when a Go call's error result is checked by an ``if err !=
    nil`` (``_go_error_check``); None otherwise."""
    checked = _go_error_check(node)
    if checked is not None:
        return "err", checked
    parent = node.parent
    if (
        parent is not None
        and parent.type == "member_expression"
        and parent.child_by_field_name("object") == node
    ):
        name = parent.child_by_field_name("property")
        if (
            name is not None
            and name.text == b"catch"
            and parent.parent is not None
            and parent.parent.type == "call_expression"
        ):
            arguments = parent.parent.child_by_field_name("arguments")
            handler = (
                next(iter(arguments.named_children), None)
                if arguments is not None
                else None
            )
            return "catch", handler
    inner, outer = node, node.parent
    while outer is not None and outer.type not in _FUNCTION_NODES:
        if outer.type == "try_statement":
            body = outer.child_by_field_name("body")
            clauses = [
                c
                for c in outer.children
                if c.type in {"catch_clause", "except_clause", "except_group_clause"}
            ]
            handler = outer.child_by_field_name("handler")
            if handler is not None and handler not in clauses:
                clauses.insert(0, handler)
            if (
                clauses
                and body is not None
                and body.start_byte <= inner.start_byte
                and inner.end_byte <= body.end_byte
            ):
                return "try", clauses[0]
        inner, outer = outer, outer.parent
    return None


def _go_results_held(statement, left, right):
    """The names on the left of an assignment that take what its one call
    on the right gives: in Go, every name but the last when several take
    the call's results (``user, err := load(id)``). A Go function returns
    its error last, and an error says whether the call failed, not what it
    read: deciding on it, wrapping it or comparing it hands none of the
    data on."""
    if statement.type not in {"short_var_declaration", "assignment_statement"}:
        return left
    names = (
        [c for item in left for c in item.named_children if c.type != "comment"]
        if len(left) == 1 and left[0].type == "expression_list"
        else list(left)
    )
    values = (
        [c for c in right.named_children if c.type != "comment"]
        if right.type == "expression_list"
        else [right]
    )
    if len(names) < 2 or len(values) != 1 or values[0].type != "call_expression":
        return left
    return names[:-1]


def _go_error_check(node):
    """The ``if`` statement that checks the error a Go call ``node``
    returns: the call is the whole right side of ``v, err := f()`` (or
    ``err = f()``), and the declaration is the initializer of ``if ...;
    err != nil`` or is followed by ``if err != nil``. None otherwise."""
    if node.type != "call_expression":
        return None
    values = node.parent
    if values is None or values.type != "expression_list":
        return None
    if len(values.named_children) != 1:
        return None
    statement = values.parent
    if statement is None or statement.type not in {
        "short_var_declaration",
        "assignment_statement",
    }:
        return None
    if statement.child_by_field_name("right") != values:
        return None
    left = statement.child_by_field_name("left")
    names = [c for c in (left.named_children if left else ()) if c.type == "identifier"]
    if not names or names[-1].text == b"_":
        return None
    name = re.escape(names[-1].text.decode("utf-8", "replace"))
    check = re.compile(rf"(?<![\w.]){name}\s*!=\s*nil\b|\bnil\s*!=\s*{name}\b")
    parent = statement.parent
    if (
        parent is not None
        and parent.type == "if_statement"
        and parent.child_by_field_name("initializer") == statement
    ):
        found = parent
    else:
        found = statement.next_named_sibling
        while found is not None and found.type == "comment":
            found = found.next_named_sibling
        if found is None or found.type != "if_statement":
            return None
    condition = found.child_by_field_name("condition")
    if condition is None or not check.search(
        (condition.text or b"").decode("utf-8", "replace")
    ):
        return None
    return found


# Go calls that end the process or the goroutine with the failure.
_GO_PANICS = re.compile(r"^(panic|Fatal|Fatalf|Fatalln|Panic|Panicf|Panicln|Exit)$")
_GO_FUNCTIONS = {"function_declaration", "method_declaration", "func_literal"}


# Functions that make a new non-nil error value, by the import path of the
# package that declares them, each with the name the package declares
# itself under (what an unaliased import binds) as its documentation gives
# it.
_GO_ERROR_MAKERS = {
    "errors": ("errors", {"New", "Join"}),
    "fmt": ("fmt", {"Errorf"}),
    "github.com/pkg/errors": (
        "errors",
        {"New", "Errorf", "Wrap", "Wrapf", "WithStack", "WithMessage", "WithMessagef"},
    ),
    "github.com/cockroachdb/errors": (
        "errors",
        {"New", "Newf", "Errorf", "Wrap", "Wrapf", "WithStack", "WithMessage"},
    ),
    "github.com/go-faster/errors": ("errors", {"New", "Errorf", "Wrap", "Wrapf"}),
    "golang.org/x/xerrors": ("xerrors", {"New", "Errorf"}),
    "google.golang.org/grpc/status": ("status", {"Error", "Errorf"}),
    "connectrpc.com/connect": ("connect", {"NewError"}),
    "github.com/bufbuild/connect-go": ("connect", {"NewError"}),
}


def _go_makes_error(call):
    """Whether the Go ``call`` is ``pkg.F(...)`` where ``pkg`` is bound, by
    the file's imports, to a package whose ``F`` makes a new error
    (``_GO_ERROR_MAKERS``)."""
    function = call.child_by_field_name("function")
    if function is None or function.type != "selector_expression":
        return False
    operand = function.child_by_field_name("operand")
    field = function.child_by_field_name("field")
    if operand is None or field is None or operand.type != "identifier":
        return False
    root = call
    while root.parent is not None:
        root = root.parent
    bound = operand.text.decode("utf-8", "replace")
    stack = [c for c in root.named_children if c.type == "import_declaration"]
    while stack:
        spec = stack.pop()
        if spec.type in {"import_declaration", "import_spec_list"}:
            stack.extend(spec.named_children)
            continue
        if spec.type != "import_spec":
            continue
        path = spec.child_by_field_name("path")
        alias = spec.child_by_field_name("name")
        if path is None:
            continue
        found = _GO_ERROR_MAKERS.get(path.text.decode("utf-8", "replace").strip('"`'))
        if found is None:
            continue
        name = alias.text.decode("utf-8", "replace") if alias is not None else found[0]
        if name == bound:
            return field.text.decode("utf-8", "replace") in found[1]
    return False


def _go_error_result(node):
    """How many results the Go function around ``node`` declares, when its
    last result has the predeclared type ``error``; else None."""
    function = node.parent
    while function is not None and function.type not in _GO_FUNCTIONS:
        function = function.parent
    result = function.child_by_field_name("result") if function is not None else None
    if result is None:
        return None
    if result.type != "parameter_list":
        return (
            1 if result.type == "type_identifier" and result.text == b"error" else None
        )
    types = []
    for declaration in result.named_children:
        if declaration.type != "parameter_declaration":
            continue
        kind = declaration.child_by_field_name("type")
        names = declaration.children_by_field_name("name")
        types.extend([kind] * max(1, len(names)))
    if (
        types
        and types[-1] is not None
        and types[-1].type == "type_identifier"
        and types[-1].text == b"error"
    ):
        return len(types)
    return None


def _go_error_handling(check):
    """``_catch_handling`` for a Go ``if err != nil`` statement ``check``:
    what its block does with the error."""
    block = check.child_by_field_name("consequence")
    condition = check.child_by_field_name("condition")
    name = None
    if condition is not None:
        found = re.search(rb"(\w+)\s*!=\s*nil|nil\s*!=\s*(\w+)", condition.text or b"")
        if found:
            name = (found.group(1) or found.group(2)).decode("utf-8", "replace")
    if block is None:
        return "ignores it (silent)"
    found = {"throw": [], "return": [], "continue": [], "break": [], "call": []}
    _handler_parts(block, found)
    for call in found["call"]:
        if _GO_PANICS.match(_call_name(call)):
            return "panics"
    if found["return"]:
        values = next(iter(found["return"][0].named_children), None)
        items = (
            list(values.named_children)
            if values is not None and values.type == "expression_list"
            else [values]
            if values is not None
            else []
        )
        mentions = (
            re.compile(rf"(?<![\w.]){re.escape(name)}\b".encode()) if name else None
        )
        for item in items:
            if mentions is not None and mentions.search(item.text or b""):
                return "returns the error"
        # The function declares an ``error`` last result and returns there a
        # declared error value or a new error from a library that makes
        # one: its caller gets an error. A call of anything else returns
        # whatever that call returns.
        last = items[-1] if items else None
        if (
            last is not None
            and _go_error_result(check) == len(items)
            and (
                last.type in {"identifier", "selector_expression"}
                or (last.type == "call_expression" and _go_makes_error(last))
            )
        ):
            target = (
                last.child_by_field_name("function")
                if last.type == "call_expression"
                else last
            )
            shown = (target.text if target is not None else b"").decode(
                "utf-8", "replace"
            )
            return f"returns the error as {shown}"
        if not items or all(i.type == "nil" for i in items):
            return "returns nothing (silent)"
        kept = [i for i in items if i.type != "nil"]
        return _value_class(kept[0])
    if found["continue"]:
        return "skips this iteration (silent)"
    if found["break"]:
        return "stops the loop (silent)"
    return _calls_and_carries_on(found["call"])


def _caught(node):
    """``CallSite.caught`` of the call ``node``: ``"try"`` when it sits in
    the body of a try statement with a catch (``except``) clause, inside the
    same function; ``"catch"`` when a promise's ``.catch(...)`` is chained on
    it; ``"err"`` when an ``if err != nil`` checks the Go call's error. None
    otherwise: a failure there reaches the caller."""
    site = _catch_site(node)
    return site[0] if site else None


_EMPTY_VALUES = {
    b"nil",
    b"null",
    b"undefined",
    b"None",
    b"void 0",
}
_FALSE_VALUES = {b"false", b"False", b"0", b'""', b"''", b"[]", b"{}", b"()"}


def _handler_parts(node, found):
    """The throw, return, continue and call nodes in ``node``, not inside
    a function literal it holds."""
    for child in node.named_children:
        if child.type in _FUNCTION_NODES:
            continue
        if child.type in {"throw_statement", "raise_statement"}:
            found["throw"].append(child)
        elif child.type == "return_statement":
            found["return"].append(child)
        elif child.type in {"continue_statement", "break_statement"}:
            found[child.type.split("_")[0]].append(child)
        elif child.type in {"call_expression", "call", "await_expression"}:
            if child.type != "await_expression":
                found["call"].append(child)
        _handler_parts(child, found)


def _call_name(call):
    callee = call.child_by_field_name("function")
    if callee is None:
        return ""
    while callee.type in _MEMBER_NAMES:
        last = callee.child_by_field_name(_MEMBER_NAMES[callee.type])
        if last is None:
            break
        callee = last
    return callee.text.decode("utf-8", "replace")


def _calls_and_carries_on(calls):
    """What a handler that only makes ``calls`` does: it calls the first one
    as written and goes on, the failure not passed to its caller. Whether
    that call reports the failure or recovers from it is the callee's to
    say, not its name's."""
    for call in calls:
        callee = call.child_by_field_name("function")
        shown = (callee.text if callee is not None else b"").decode("utf-8", "replace")
        if shown:
            shown = " ".join(shown.split())
            return f"calls {shown if len(shown) <= 40 else shown[:37] + '...'} and carries on"
    return "ignores it (silent)"


def _value_class(value):
    """What returning ``value`` from a handler means."""
    text = b" ".join((value.text or b"").split()) if value is not None else b""
    if not text or text in _EMPTY_VALUES:
        return "returns nothing (silent)"
    if text in _FALSE_VALUES or text in {b"[ ]", b"{ }"}:
        return f"returns {text.decode()} (silent)"
    shown = text.decode("utf-8", "replace")
    return "falls back to " + (shown if len(shown) <= 40 else shown[:37] + "...")


def _thrown(statement):
    """``rethrows`` or ``rethrows as X`` for a throw or raise statement."""
    value = next(iter(statement.named_children), None)
    while value is not None and value.type in {
        "new_expression",
        "call",
        "await_expression",
    }:
        target = value.child_by_field_name("constructor") or value.child_by_field_name(
            "function"
        )
        if target is None:
            break
        name = target.text.decode("utf-8", "replace").split(".")[-1]
        return f"rethrows as {name}"
    return "rethrows"


def _catch_handling(node):
    """What the handler around the call ``node`` does with its failure:
    ``rethrows [as X]``, ``returns nothing``, ``returns false`` (or another
    empty value), ``falls back to <value>``, ``skips this iteration``,
    ``ignores it``, ``calls <call> and carries on``, or
    ``passes to <function>`` for a named ``.catch`` handler; a silent
    failure (the caller sees no error and gets nothing) is marked
    ``(silent)``. None where the call is not caught."""
    site = _catch_site(node)
    if site is None:
        return None
    kind, handler = site
    if kind == "err":
        return _go_error_handling(handler)
    if handler is None:
        return "ignores it (silent)"
    if kind == "catch":
        if handler.type not in _FUNCTION_NODES:
            name = handler.text.decode("utf-8", "replace").split(".")[-1]
            return f"passes to {name}"
        body = handler.child_by_field_name("body")
        if body is None:
            return "ignores it (silent)"
        if body.type != "statement_block":
            if body.type in {"call_expression", "call"}:
                return _calls_and_carries_on([body])
            return _value_class(body)
        handler = body
    found = {"throw": [], "return": [], "continue": [], "break": [], "call": []}
    _handler_parts(handler, found)
    if found["throw"]:
        return _thrown(found["throw"][0])
    if found["return"]:
        return _value_class(next(iter(found["return"][0].named_children), None))
    if found["continue"]:
        return "skips this iteration (silent)"
    if found["break"]:
        return "stops the loop (silent)"
    return _calls_and_carries_on(found["call"])


def _forwards(node, content, caller_line):
    """``CallSite.forwards`` of the call ``node``: arguments that are the
    caller's own parameters as they are. Only when the innermost function
    around the call is the caller's declaration (starting on
    ``caller_line``), not a function literal inside it."""
    function = node.parent
    while function is not None and function.type not in _FUNCTION_NODES:
        function = function.parent
    if function is None or caller_line is None:
        return None
    starts = {function.start_point.row + 1}
    if function.parent is not None:
        starts.add(function.parent.start_point.row + 1)
        if function.parent.parent is not None:
            starts.add(function.parent.parent.start_point.row + 1)
    if caller_line not in starts:
        return None
    names = _parameter_names(function, content)
    if not names:
        return None
    names -= _redeclared(function, content, names)
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return None
    found, position = [], 0
    for argument in arguments.named_children:
        if argument.type in {"comment", "type_arguments"}:
            continue
        value, keyword = argument, None
        if argument.type == "keyword_argument":
            keyword = argument.child_by_field_name("name")
            value = argument.child_by_field_name("value")
        elif argument.type in {
            "variadic_argument",
            "spread_element",
            "list_splat",
            "dictionary_splat",
        }:
            value = next(iter(argument.named_children), None)
        if value is not None and value.type == "identifier":
            name = _text(value, content)
            if name in names:
                found.append(
                    f"{_text(keyword, content)}={name}"
                    if keyword is not None
                    else f"{position}:{name}"
                )
        if keyword is None:
            position += 1
    return tuple(found) or None


def _callee_at(node):
    """``CallSite.callee_at``: (line, column) where the last name of a
    Python, JavaScript, TypeScript or Go call's callee starts, or None."""
    target = (
        node.child_by_field_name("constructor")
        if node.type == "new_expression"
        else _call_function(node)
    )
    if target is not None and target.type in _MEMBER_NAMES:
        target = target.child_by_field_name(_MEMBER_NAMES[target.type])
    if target is None or target.type not in {
        "identifier",
        "property_identifier",
        "private_property_identifier",
        "field_identifier",
    }:
        return None
    return (target.start_point.row + 1, target.start_point.column)


# Loops binding a variable to each item of a collection: the node type, and
# the fields naming the bound variable and the collection.
_ITEM_LOOPS = {
    "for_statement": ("left", "right"),  # Python
    "for_in_statement": ("left", "right"),  # JavaScript, TypeScript for...of
}


def _field_read(node):
    """(line, name) of a member read (``x.f``) node, or None."""
    if node is None or node.type not in _MEMBER_NAMES:
        return None
    name = node.child_by_field_name(_MEMBER_NAMES[node.type])
    if name is None:
        return None
    return (name.start_point.row + 1, name.text.decode("utf-8", "replace"))


def _bound_names(node):
    """The plain names a loop's left side binds."""
    if node is None:
        return set()
    if node.type == "identifier":
        return {node.text.decode("utf-8", "replace")}
    found = set()
    for child in node.named_children:
        if child.type in {"identifier", "variable_declarator", "expression_list"}:
            found |= (
                _bound_names(child)
                if child.type != "identifier"
                else {child.text.decode("utf-8", "replace")}
            )
    return found


def _callee_read(node):
    """``CallSite.callee_read`` of the call ``node``: the field read whose
    value it calls, directly (``x.f(...)``) or through the variable of the
    nearest loop over it that binds the callee's name."""
    target = _call_function(node)
    if target is None:
        return None
    if target.type in _MEMBER_NAMES:
        return _field_read(target)
    if target.type != "identifier":
        return None
    name = target.text.decode("utf-8", "replace")
    at = node.parent
    while at is not None:
        if at.type in _ITEM_LOOPS:
            left, right = _ITEM_LOOPS[at.type]
            if name in _bound_names(at.child_by_field_name(left)):
                return _field_read(at.child_by_field_name(right))
            # Go: ``for _, h := range x.f``.
            for clause in at.named_children:
                if clause.type == "range_clause" and name in _bound_names(
                    clause.child_by_field_name("left")
                ):
                    return _field_read(clause.child_by_field_name("right"))
        if at.type in {
            "function_definition",
            "function_declaration",
            "method_declaration",
            "method_definition",
            "func_literal",
            "arrow_function",
            "function_expression",
            "lambda",
        }:
            return None
        at = at.parent
    return None


_PYTHON_COMPREHENSIONS = {
    "list_comprehension",
    "set_comprehension",
    "dictionary_comprehension",
    "generator_expression",
}
_PYTHON_SCOPES = {"function_definition", "lambda", "class_definition"}
_PYTHON_PATTERNS = {
    "pattern_list",
    "tuple_pattern",
    "list_pattern",
    "tuple",
    "list",
    "parenthesized_expression",
    "list_splat_pattern",
    "dictionary_splat_pattern",
    "as_pattern_target",
}


def _python_targets(node, content, found):
    """Add the names a binding target binds (``a``, ``a, *b``); an attribute
    or subscript target binds no name."""
    if node is None:
        return
    if node.type == "identifier":
        found.add(_text(node, content))
    elif node.type in _PYTHON_PATTERNS:
        for child in node.named_children:
            _python_targets(child, content, found)


def _python_parameters(parameters, content, found):
    for item in parameters.named_children if parameters is not None else ():
        name = item.child_by_field_name("name")
        if name is not None:
            found.add(_text(name, content))
        elif item.type == "typed_parameter":
            _python_targets(item.named_children[0], content, found)
        else:
            _python_targets(item, content, found)


def _python_dotted(node, content):
    """'a.b' for an identifier or attribute chain; None otherwise."""
    if node.type == "identifier":
        return _text(node, content)
    if node.type == "attribute":
        head = _python_dotted(node.child_by_field_name("object"), content)
        attribute = node.child_by_field_name("attribute")
        if head is not None and attribute is not None:
            return f"{head}.{_text(attribute, content)}"
    return None


def _python_annotation(node, content):
    """The class a Python annotation names (``T``, ``m.T``, ``"T"``,
    ``Optional[T]``, ``T | None``, ``T[...]``) as written; None for any
    other shape."""
    if node is not None and node.type == "type":
        node = node.named_children[0] if node.named_children else None
    if node is None:
        return None
    if node.type == "string":
        parts = [c for c in node.named_children if c.type == "string_content"]
        text = _text(parts[0], content) if len(parts) == 1 else ""
        return text if re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", text) else None
    if node.type == "binary_operator":
        sides = [
            c
            for c in (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            )
        ]
        operator = node.child_by_field_name("operator")
        if operator is None or _text(operator, content) != "|":
            return None
        rest = [c for c in sides if c is not None and c.type != "none"]
        return _python_annotation(rest[0], content) if len(rest) == 1 else None
    if node.type in {"generic_type", "subscript"}:
        if node.type == "generic_type":
            head, *arguments = node.named_children
            arguments = [a.named_children[0] for a in arguments if a.named_children]
            arguments = [
                a.named_children[0] if a.type == "type" and a.named_children else a
                for a in arguments
            ]
        else:
            head = node.child_by_field_name("value")
            arguments = node.children_by_field_name("subscript")
        name = _python_dotted(head, content) if head is not None else None
        if (
            name in {"Optional", "typing.Optional", "t.Optional"}
            and len(arguments) == 1
        ):
            return _python_annotation(arguments[0], content)
        # A generic class with type arguments (`C[int]`) is that class; a
        # typing construct (`Union[...]`, `list[T]`) names no repository
        # class, which the lookup of the name tells.
        return name
    return _python_dotted(node, content)


def _python_bindings(scope, content, parameters=True):
    """(names bound in a function, lambda or comprehension scope, names it
    declares ``global`` or with a nested ``def`` or ``class``, which the
    lexical rule resolves as before even when also assigned). A function binds its parameters and every name it
    assigns, iterates into, catches, opens with ``as``, deletes, captures
    in a ``case`` or assigns with ``:=``, wherever in its body (a
    ``nonlocal`` name is bound in an enclosing function already); nested
    functions, classes, lambdas and comprehensions are scopes of their own
    (an ``:=`` in a comprehension still binds in the function). Imports and
    nested ``def``/``class`` names are declarations, resolved as before."""
    bound, declared = set(), set()
    if scope.type in _PYTHON_COMPREHENSIONS:
        for clause in scope.named_children:
            if clause.type == "for_in_clause":
                _python_targets(clause.child_by_field_name("left"), content, bound)
        return bound, declared
    if parameters:
        _python_parameters(scope.child_by_field_name("parameters"), content, bound)
    # A comprehension's body is walked: only `:=` binds there.
    stack = [scope.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node.type == "named_expression":
            _python_targets(node.child_by_field_name("name"), content, bound)
        elif node.type in {"assignment", "augmented_assignment", "for_statement"}:
            _python_targets(node.child_by_field_name("left"), content, bound)
        elif node.type == "as_pattern":
            _python_targets(node.child_by_field_name("alias"), content, bound)
        elif node.type == "delete_statement":
            for child in node.named_children:
                _python_targets(child, content, bound)
        elif node.type == "global_statement":
            declared |= {_text(c, content) for c in node.named_children}
        elif (
            node.type == "dotted_name"
            and node.parent.type == "case_pattern"
            and len(node.named_children) == 1
        ):
            # `case f:` and `case [f]:` capture; `case C.x:` compares.
            bound.add(_text(node, content))
        if node.type not in _PYTHON_SCOPES:
            stack.extend(node.named_children)
        elif node.type != "lambda":
            # A nested `def` or `class` declares its name in this scope.
            declared.add(_text(node.child_by_field_name("name"), content))
    return bound, declared


_JS_FUNCTIONS = {
    "function_declaration",
    "generator_function_declaration",
    "function_expression",
    "function",
    "generator_function",
    "arrow_function",
    "method_definition",
}
_JS_BLOCKS = {"program", "statement_block", "class_static_block", "switch_body"}
_JS_DECLARATIONS = {
    "function_declaration",
    "generator_function_declaration",
    "function_signature",
    "class_declaration",
    "abstract_class_declaration",
    "enum_declaration",
    "internal_module",
    "module",
}


def _js_pattern_names(node):
    """The identifiers a JavaScript or TypeScript binding pattern declares."""
    if node is None:
        return []
    kind = node.type
    if kind in {"identifier", "shorthand_property_identifier_pattern"}:
        return [node]
    if kind in {"assignment_pattern", "object_assignment_pattern"}:
        return _js_pattern_names(node.child_by_field_name("left"))
    if kind == "pair_pattern":
        return _js_pattern_names(node.child_by_field_name("value"))
    if kind in {"required_parameter", "optional_parameter"}:
        return _js_pattern_names(node.child_by_field_name("pattern"))
    if kind in {"object_pattern", "array_pattern", "rest_pattern"}:
        return [n for c in node.named_children for n in _js_pattern_names(c)]
    return []


def _js_required(node):
    """Whether a declarator's value is ``require(...)``: an import."""
    value = node.child_by_field_name("value")
    function = value.child_by_field_name("function") if value is not None else None
    return (
        value is not None
        and value.type == "call_expression"
        and function is not None
        and function.type == "identifier"
        and function.text == b"require"
    )


def _js_declarators(node, content, found):
    """Add the names a ``let``, ``const`` or ``var`` declaration binds."""
    for declarator in node.named_children:
        if declarator.type != "variable_declarator":
            continue
        name = declarator.child_by_field_name("name")
        for identifier in _js_pattern_names(name):
            key = (
                "import"
                if _js_required(declarator)
                else _js_start(declarator if identifier == name else identifier)
            )
            found.setdefault(_text(identifier, content), []).append(key)


def _js_start(node):
    return (node.start_point.row + 1, node.start_point.column)


def _js_scope_bindings(node, content):
    """{name: [binding]} that the scope ``node`` declares; a binding is the
    start of the declaring node, ``"import"``, or ``"unknown"`` where the
    language may or may not bind the name there."""
    found = {}
    kind = node.type
    if kind in _JS_BLOCKS:
        statements = [
            s
            for c in node.named_children
            for s in (
                c.named_children
                if c.type in {"switch_case", "switch_default"}
                else (c,)
            )
        ]
        for statement in statements:
            if statement.type == "export_statement":
                declared = statement.child_by_field_name("declaration")
                if declared is None:
                    continue
                statement = declared
            if statement.type == "ambient_declaration" and statement.named_children:
                statement = statement.named_children[0]
            if statement.type == "lexical_declaration":
                _js_declarators(statement, content, found)
            elif statement.type in _JS_DECLARATIONS:
                name = statement.child_by_field_name("name")
                if name is not None:
                    found.setdefault(_text(name, content), []).append(
                        _js_start(statement)
                    )
            elif statement.type in {"import_statement", "import_alias"}:
                for identifier in _js_import_names(statement):
                    found.setdefault(_text(identifier, content), []).append("import")
    if kind in _JS_FUNCTIONS:
        parameters = node.child_by_field_name("parameters")
        single = node.child_by_field_name("parameter")
        for parameter in (
            parameters.named_children if parameters is not None else [single]
        ):
            for identifier in _js_pattern_names(parameter):
                found.setdefault(_text(identifier, content), []).append(
                    _js_start(identifier)
                )
        name = node.child_by_field_name("name")
        if kind in {"function_expression", "function", "generator_function"} and (
            name is not None
        ):
            # A named function expression binds its name inside itself.
            found.setdefault(_text(name, content), []).append(_js_start(name))
    if kind in _JS_FUNCTIONS or kind == "program":
        body = node if kind == "program" else node.child_by_field_name("body")
        stack = list(body.named_children) if body is not None else []
        while stack:
            child = stack.pop()
            if child.type in _JS_FUNCTIONS - {
                "function_declaration",
                "generator_function_declaration",
            }:
                continue
            if child.type in {"variable_declaration"}:
                _js_declarators(child, content, found)
            elif child.type == "for_in_statement" and any(
                c.type == "var" for c in child.children
            ):
                for identifier in _js_pattern_names(child.child_by_field_name("left")):
                    found.setdefault(_text(identifier, content), []).append(
                        _js_start(identifier)
                    )
            if child.type in {"function_declaration", "generator_function_declaration"}:
                if child.parent != body:
                    # A function declared in a nested block: sloppy mode
                    # also binds it in the function around.
                    name = child.child_by_field_name("name")
                    if name is not None:
                        found.setdefault(_text(name, content), []).append("unknown")
                continue
            stack.extend(child.named_children)
    if kind == "for_statement":
        initializer = node.child_by_field_name("initializer")
        if initializer is not None and initializer.type == "lexical_declaration":
            _js_declarators(initializer, content, found)
    if kind == "for_in_statement" and not any(c.type == "var" for c in node.children):
        if any(c.type in {"let", "const"} for c in node.children):
            for identifier in _js_pattern_names(node.child_by_field_name("left")):
                found.setdefault(_text(identifier, content), []).append(
                    _js_start(identifier)
                )
    if kind == "catch_clause":
        for identifier in _js_pattern_names(node.child_by_field_name("parameter")):
            found.setdefault(_text(identifier, content), []).append(
                _js_start(identifier)
            )
    return found


def _js_import_names(node):
    """The local names an import statement binds."""
    if node.type == "import_alias":
        return [c for c in node.named_children[:1] if c.type == "identifier"]
    names = []
    stack = list(node.named_children)
    while stack:
        child = stack.pop()
        if child.type == "import_clause":
            stack.extend(child.named_children)
        elif child.type == "identifier":
            names.append(child)
        elif child.type == "namespace_import":
            names.extend(c for c in child.named_children if c.type == "identifier")
        elif child.type == "named_imports":
            for specifier in child.named_children:
                alias = specifier.child_by_field_name("alias")
                name = specifier.child_by_field_name("name")
                bound = alias if alias is not None else name
                if bound is not None and bound.type == "identifier":
                    names.append(bound)
    return names


_SCRIPT_SUFFIXES = (
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".vue",
    ".svelte",
)
# The test runners' (Jest, Vitest, Mocha, node:test, Jasmine, Bun) functions
# that declare a test case or a group of them, and the modifiers written
# between the function and its arguments (``it.only``, ``test.each(rows)``,
# ``it.skipIf(cond)``).
_JS_TEST_FUNCTIONS = {
    "it": "Test",
    "test": "Test",
    "specify": "Test",
    "bench": "Test",
    "fit": "Test",
    "xit": "Test",
    "xtest": "Test",
    "describe": "TestSuite",
    "suite": "TestSuite",
    "context": "TestSuite",
    "fdescribe": "TestSuite",
    "xdescribe": "TestSuite",
}
TEST_KINDS = frozenset(_JS_TEST_FUNCTIONS.values())
_JS_TEST_MODIFIERS = {
    "only",
    "skip",
    "todo",
    "concurrent",
    "sequential",
    "fails",
    "each",
    "for",
    "skipIf",
    "runIf",
}
_JS_CALLBACKS = {"arrow_function", "function_expression", "function"}
_JS_QUOTE_ESCAPES = {"\\'", '\\"', "\\`", "\\\\"}


def _js_test_case(node, content):
    """(kind, segment, name node) for a statement (or an array element) that
    declares a test case or a suite: ``it("renders", () => ...)``, ``describe.each(rows)("x", fn)``.
    The callee is one of the runners' bare functions, optionally with
    modifiers; the first argument is a string without substitutions and a
    later one a function. The segment is the callee as written, without
    modifier arguments, and the name as a JSON string (``it("renders")``),
    which no identifier can be, so a test case is never a name's target."""
    if node.type != "call_expression" or node.parent is None:
        return None
    # A statement, or an element of a list of them
    # (`await Promise.all([it("a", fa), it("b", fb)])`).
    if node.parent.type not in {"expression_statement", "array"}:
        return None
    arguments = node.child_by_field_name("arguments")
    function = node.child_by_field_name("function")
    if arguments is None or function is None or arguments.type != "arguments":
        return None
    parts = []
    while True:
        if function.type == "call_expression":
            # A modifier taking arguments: `.each(rows)`, `.skipIf(cond)`.
            function = function.child_by_field_name("function")
            if function is None or function.type != "member_expression":
                return None
            continue
        if function.type == "member_expression":
            modifier = function.child_by_field_name("property")
            if modifier is None or _text(modifier, content) not in _JS_TEST_MODIFIERS:
                return None
            parts.append(_text(modifier, content))
            function = function.child_by_field_name("object")
            if function is None:
                return None
            continue
        break
    kind = _JS_TEST_FUNCTIONS.get(_text(function, content))
    if kind is None:
        return None
    values = arguments.named_children
    if len(values) < 2 or not any(v.type in _JS_CALLBACKS for v in values[1:]):
        return None
    title = values[0]
    name = _js_string_value(title, content)
    if name is None:
        return None
    callee = ".".join((_text(function, content), *reversed(parts)))
    return kind, f"{callee}({json.dumps(name, ensure_ascii=False)})", title


def _js_string_value(title, content):
    """A JavaScript or TypeScript string literal's text, when it is written
    out whole (no substitution, no escape but an escaped quote); else None."""
    if title.type not in {"string", "template_string"}:
        return None
    name = []
    for part in title.named_children:
        text = _text(part, content)
        if part.type == "string_fragment":
            name.append(text)
        elif part.type == "escape_sequence" and text in _JS_QUOTE_ESCAPES:
            name.append(text[1])
        else:
            # A substitution or another escape: the name is not written out.
            return None
    return "".join(name)


def _string_value(node, content):
    """A string literal's text when it is written out whole, in Go,
    JavaScript, TypeScript or Python; else None (not a string, or one with
    a substitution or an escape)."""
    kind = node.type
    if kind in {"string", "template_string"} and node.parent is not None:
        if any(c.type == "string_start" for c in node.children):
            # Python: no f-string substitution, no escape, no prefix.
            start = next(c for c in node.children if c.type == "string_start")
            if _text(start, content) not in {'"', "'", '"""', "'''"} or any(
                c.type not in {"string_start", "string_content", "string_end"}
                for c in node.children
            ):
                return None
            return "".join(
                _text(c, content) for c in node.children if c.type == "string_content"
            )
        return _js_string_value(node, content)
    if kind == "raw_string_literal":
        return _text(node, content)[1:-1]
    if kind == "interpreted_string_literal":
        if any(c.type == "escape_sequence" for c in node.named_children):
            return None
        return _text(node, content)[1:-1]
    return None


# Function literals: Go, JavaScript and TypeScript (unnamed function
# expressions), Python.
_FUNCTION_LITERALS = {
    "func_literal",
    "arrow_function",
    "function_expression",
    "function",
    "generator_function",
    "lambda",
}
_ARGUMENT_LISTS = {"argument_list", "arguments"}
_CALLEE_TEXT = re.compile(r"[\w$]+(?:\.[\w$]+)*")
# Where a returned function literal is: ``Outer.(returned)``. No
# identifier can be written so, so it is never a name's target.
RETURNED = "(returned)"


def function_literal(node, content):
    """The name segment of a function literal named by where it is written,
    or None: a function passed to a call whose first argument is a string
    written out whole is ``callee("text")`` (``t.Run("rejects")``,
    ``router.get("/users")``, ``bus.on("saved")``), as the callee is
    written; one returned by the declaration around it (``return func``,
    an arrow function's body) is ``(returned)``. The string is the name
    code itself gives the function; no callee is singled out by its name.
    A JavaScript test case's function is the test case's
    (``_js_test_case``)."""
    if (
        node.type not in _FUNCTION_LITERALS
        or node.child_by_field_name("name") is not None
    ):
        return None
    parent = node.parent
    while parent is not None and parent.type in {"parenthesized_expression"}:
        node, parent = parent, parent.parent
    if parent is None:
        return None
    if parent.type in _ARGUMENT_LISTS:
        call = parent.parent
        if call is None or call.type not in {"call_expression", "call"}:
            return None
        values = [v for v in parent.named_children if v.type != "comment"]
        if len(values) < 2 or values[0].id == node.id:
            return None
        title = _string_value(values[0], content)
        function = call.child_by_field_name("function")
        if title is None or function is None:
            return None
        if _js_test_case(call, content) is not None:
            return None
        callee = _text(function, content)
        for receiver in ("this.", "self."):
            # The language's own receiver says nothing of where it is.
            if callee.startswith(receiver):
                callee = callee[len(receiver) :]
        if not _CALLEE_TEXT.fullmatch(callee):
            # `router.route("/x").get(...)`: its last name.
            last = (
                function.child_by_field_name("property")
                or function.child_by_field_name("field")
                or function.child_by_field_name("attribute")
            )
            if last is None:
                return None
            callee = _text(last, content)
        return f"{callee}({json.dumps(title, ensure_ascii=False)})"
    if parent.type == "expression_list" and parent.parent is not None:
        if len(parent.named_children) != 1:
            return None
        parent = parent.parent
    if parent.type in {"return_statement"} or (
        parent.type == "arrow_function"
        and getattr(parent.child_by_field_name("body"), "id", None) == node.id
    ):
        return RETURNED
    return None


def _js_default_names(root, content):
    """Names a JavaScript or TypeScript module exports as ``default`` by
    ``export default name`` or ``export { name as default }`` (no ``from``)."""
    found = set()
    for child in root.named_children:
        if child.type != "export_statement":
            continue
        if any(c.type == "default" for c in child.children):
            value = child.child_by_field_name("value")
            if value is not None:
                # Only an identifier's text can be a declared name.
                found.add(_text(value, content))
        elif child.child_by_field_name("source") is None:
            for clause in child.named_children:
                if clause.type != "export_clause":
                    continue
                for specifier in clause.named_children:
                    name = specifier.child_by_field_name("name")
                    alias = specifier.child_by_field_name("alias")
                    if (
                        name is not None
                        and alias is not None
                        and _text(alias, content) == "default"
                    ):
                        found.add(_text(name, content))
    return found


def _js_export_aliases(root, content):
    """{name: aliases} for each ``export { name as alias }`` (no ``from``)
    of a JavaScript or TypeScript module, ``default`` aside."""
    found = {}
    for child in root.named_children:
        if child.type != "export_statement" or child.child_by_field_name("source"):
            continue
        for clause in child.named_children:
            # Only an export clause's specifiers have an alias.
            for specifier in clause.named_children:
                name = specifier.child_by_field_name("name")
                alias = specifier.child_by_field_name("alias")
                if name is None or alias is None:
                    continue
                name, alias = _text(name, content), _text(alias, content)
                if alias not in {"default", name}:
                    found[name] = (*found.get(name, ()), alias)
    return {name: tuple(dict.fromkeys(names)) for name, names in found.items()}


def _js_top_level(node):
    """Whether a JavaScript or TypeScript declaration is at module level."""
    parent = node.parent
    if node.type == "variable_declarator" and parent is not None:
        parent = parent.parent
    if parent is not None and parent.type == "export_statement":
        parent = parent.parent
    return parent is not None and parent.type == "program"


def _js_default_export(node, name, defaults):
    """Whether a JavaScript or TypeScript declaration is its module's
    ``default`` export: written as ``export default`` or, at module level,
    named by one of ``defaults``."""
    parent = node.parent
    if node.type == "variable_declarator":
        # `const f = () => ...`: the declaration is the declarator's parent.
        parent = parent.parent if parent is not None else None
    if parent is None:
        return False
    if parent.type == "export_statement":
        if any(c.type == "default" for c in parent.children):
            return True
        parent = parent.parent
    return parent is not None and parent.type == "program" and name in defaults


def _js_binding(node, content, callee, cache):
    """``CallSite.binding`` for a JavaScript or TypeScript call of
    ``callee``: the declaration of that plain name, or of ``x`` in ``x.m``,
    the call sees."""
    parts = callee.split(".")
    if len(parts) > 2 or parts[0] in {"this", "super"}:
        return None
    callee = parts[0]
    scope = node.parent
    while scope is not None:
        if scope.type == "with_statement" or scope.has_error:
            # A scope the parser could not read may declare the name.
            return None
        if scope.id not in cache:
            cache[scope.id] = _js_scope_bindings(scope, content)
        entries = cache[scope.id].get(callee)
        if entries:
            if len(entries) != 1 or entries[0] in {"import", "unknown"}:
                return None
            return entries[0]
        scope = scope.parent
    return ()


def _js_properties(node, content):
    """``Definition.properties`` of a JavaScript or TypeScript class."""
    body = node.child_by_field_name("body")
    found = []
    for member in body.named_children if body is not None else ():
        if member.type in {"public_field_definition", "field_definition"}:
            if any(c.type == "static" for c in member.children):
                continue
            name = member.child_by_field_name(
                "name" if member.type == "public_field_definition" else "property"
            )
            if name is not None and name.type == "property_identifier":
                found.append(_text(name, content))
        elif (
            member.type == "method_definition"
            and _text(member.child_by_field_name("name"), content) == "constructor"
        ):
            parameters = member.child_by_field_name("parameters")
            for parameter in parameters.named_children if parameters else ():
                pattern = parameter.child_by_field_name("pattern")
                if (
                    parameter.type in {"required_parameter", "optional_parameter"}
                    and pattern is not None
                    and pattern.type == "identifier"
                    and any(
                        c.type
                        in {"accessibility_modifier", "readonly", "override_modifier"}
                        for c in parameter.children
                    )
                ):
                    found.append(_text(pattern, content))
    # A name the grammar recovered from a syntax error may be missing.
    return tuple(dict.fromkeys(f for f in found if f))


def _js_written_class(written, content, types):
    """The class or interface name a type annotation (``T``, ``T<U>``,
    ``T | undefined``, ``T | null``) or a ``new`` expression's constructor
    writes, or None. A name the file declares as a type alias or type
    parameter may not be the class."""
    if written is not None and written.type == "type_annotation":
        written = written.named_children[0] if written.named_children else None
    if written is not None and written.type == "union_type":
        # `T | undefined` holds a `T` wherever it is called on.
        members = [
            m
            for m in written.named_children
            if not (
                m.named_children and m.named_children[0].type in {"undefined", "null"}
            )
        ]
        written = members[0] if len(members) == 1 else None
    if written is not None and written.type == "generic_type":
        written = written.child_by_field_name("name")
    if written is None or written.type not in {"identifier", "type_identifier"}:
        return None
    name = _text(written, content)
    if written.type == "type_identifier" and name in types:
        # Type aliases and type parameters share the type namespace with
        # classes but are not scopes' bindings.
        return None
    return written, name


def _js_this_instance(node):
    """Whether ``this`` at ``node`` is an instance of the innermost class
    around it: inside an instance method or field initializer, through
    arrow functions only."""
    scope = node.parent
    while scope is not None:
        if scope.type in {
            "method_definition",
            "public_field_definition",
            "field_definition",
        }:
            # A class expression declares no class the call is named in.
            owner = scope.parent.parent if scope.parent is not None else None
            return (
                owner is not None
                and owner.type in {"class_declaration", "abstract_class_declaration"}
                and not any(c.type == "static" for c in scope.children)
            )
        if scope.type in _JS_FUNCTIONS - {"arrow_function"} or scope.type in {
            "class_static_block",
            "program",
        }:
            return False
        scope = scope.parent
    return False


def _js_member_path(node, content):
    """``(head node, names)`` of a member chain ``h.a.b`` of plain property
    names, or None; ``h`` alone gives ``(h, ())``."""
    names = []
    while node.type == "member_expression":
        name = node.child_by_field_name("property")
        if name is None or name.type != "property_identifier":
            return None
        names.append(_text(name, content))
        node = node.child_by_field_name("object")
    if node.type not in {"identifier", "this"}:
        return None
    return node, tuple(reversed(names))


def _js_origin(node, name, content, cache, root, depth):
    """``(type, binding, steps, hops)`` for the value the name ``name`` holds
    where ``node`` is: the class its declaration annotates or constructs,
    or ``"this"``, then the property names to follow from it. ``hops`` is
    whether another declaration or ``this`` was followed. None otherwise."""
    if depth > 4:
        return None
    if name == "this":
        return ("this", None, (), True) if _js_this_instance(node) else None
    binding = _js_binding(node, content, name + ".m", cache)
    if not binding:
        return None
    # The binding of a declared variable or parameter starts at its name,
    # and of a destructured one at that name in the pattern.
    point = (binding[0] - 1, binding[1])
    named = root.named_descendant_for_point_range(point, point)
    declaration, key = named.parent, None
    if named.type == "shorthand_property_identifier_pattern":
        key, declaration = _text(named, content), declaration.parent
    elif declaration.type == "pair_pattern":
        written = declaration.child_by_field_name("key")
        if written is None or written.type != "property_identifier":
            return None
        key, declaration = _text(written, content), declaration.parent.parent
    if ("types",) not in cache:
        cache[("types",)] = _js_type_names(root, content)
    types = cache[("types",)]
    if declaration.type in {"required_parameter", "optional_parameter"} and key is None:
        found = _js_written_class(
            declaration.child_by_field_name("type"), content, types
        )
        if found is None:
            return None
        return (found[1], _js_binding(found[0], content, found[1], cache), (), False)
    if declaration.type != "variable_declarator":
        return None
    if key is None:
        found = _js_written_class(
            declaration.child_by_field_name("type"), content, types
        )
        value = declaration.child_by_field_name("value")
        if found is None and value is not None and value.type == "new_expression":
            found = _js_written_class(
                value.child_by_field_name("constructor"), content, types
            )
        if found is not None:
            return (
                found[1],
                _js_binding(found[0], content, found[1], cache),
                (),
                False,
            )
    elif not (
        declaration.child_by_field_name("name").type == "object_pattern"
        and declaration.child_by_field_name("type") is None
    ):
        return None
    value = declaration.child_by_field_name("value")
    path = _js_member_path(value, content) if value is not None else None
    if path is None:
        return None
    head, names = path
    origin = _js_origin(head, _text(head, content), content, cache, root, depth + 1)
    if origin is None:
        return None
    return (
        origin[0],
        origin[1],
        (*origin[2], *names, *((key,) if key else ())),
        True,
    )


def _js_receiver(node, content, callee, cache, root):
    """``receiver_type``, ``receiver_binding`` and ``receiver_steps`` of a
    JavaScript or TypeScript call ``x.a.m()``: the class ``T`` (or
    ``"this"``) that ``x`` holds, by ``_js_origin``, and the property names
    from it to the receiver."""
    parts = callee.split(".")
    if len(parts) < 2 or parts[0] == "super" or callee.startswith("this.#"):
        return {}
    if parts[0] == "this" and len(parts) == 2:
        # `this.m()` is the enclosing class's method by its own rule.
        return {}
    origin = _js_origin(node, parts[0], content, cache, root, 0)
    if origin is None:
        return {}
    type_name, binding, steps, hops = origin
    steps = (*steps, *parts[1:-1])
    if hops and not steps and type_name != "this":
        # Only an annotation or `new` types a receiver without a member
        # chain: `const y = x` is not followed.
        return {}
    found = {"receiver_type": type_name}
    if type_name != "this":
        found["receiver_binding"] = binding
    if steps:
        found["receiver_steps"] = steps
    return found


def _js_fields(node, content, types):
    """``Definition.fields`` of a JavaScript or TypeScript class: (name,
    class) for each instance field annotated with a class or initialized
    with ``new`` of one, constructor parameter property annotated with one,
    and getter whose return type is one."""
    body = node.child_by_field_name("body")
    found = []
    for member in body.named_children if body is not None else ():
        if any(c.type == "static" for c in member.children):
            continue
        if member.type in {"public_field_definition", "field_definition"}:
            name = member.child_by_field_name(
                "name" if member.type == "public_field_definition" else "property"
            )
            written = _js_written_class(
                member.child_by_field_name("type"), content, types
            )
            value = member.child_by_field_name("value")
            if written is None and value is not None and value.type == "new_expression":
                written = _js_written_class(
                    value.child_by_field_name("constructor"), content, types
                )
            if name is not None and name.type == "property_identifier" and written:
                found.append((_text(name, content), written[1]))
        elif member.type == "method_definition":
            name = member.child_by_field_name("name")
            if _text(name, content) == "constructor":
                parameters = member.child_by_field_name("parameters")
                for parameter in parameters.named_children if parameters else ():
                    pattern = parameter.child_by_field_name("pattern")
                    written = _js_written_class(
                        parameter.child_by_field_name("type"), content, types
                    )
                    if (
                        pattern is not None
                        and written
                        and any(
                            c.type
                            in {
                                "accessibility_modifier",
                                "readonly",
                                "override_modifier",
                            }
                            for c in parameter.children
                        )
                    ):
                        found.append((_text(pattern, content), written[1]))
            elif any(c.type == "get" for c in member.children):
                written = _js_written_class(
                    member.child_by_field_name("return_type"), content, types
                )
                if name.type == "property_identifier" and written:
                    found.append((_text(name, content), written[1]))
    # A name the grammar recovered from a syntax error may be missing
    # (empty): no field.
    return tuple(dict.fromkeys(f for f in found if f[0] and f[1]))


def _js_type_names(root, content):
    """The names of the type aliases and type parameters a TypeScript file
    declares, and of the interfaces it declares anywhere but at the top
    level (a namespace's or a function's, which may shadow another type of
    that name)."""
    found, stack = set(), [root]
    while stack:
        node = stack.pop()
        if node.type in {"type_alias_declaration", "type_parameter"} or (
            node.type == "interface_declaration"
            and not (
                node.parent.type == "program"
                or (
                    node.parent.type == "export_statement"
                    and node.parent.parent.type == "program"
                )
            )
        ):
            declared = node.child_by_field_name("name")
            if declared is not None:
                found.add(_text(declared, content))
        stack.extend(node.named_children)
    return found


def _python_shadowed(node, content, callee, cache):
    """Whether the first name of a Python call's callee is bound in a
    function, lambda or comprehension around the call, so that it does not
    name a module-level declaration or import. True or None."""
    head = callee.split(".")[0]
    child, scope = node, node.parent
    while scope is not None:
        inside = False
        if scope.type in {"function_definition", "lambda"}:
            inside = child == scope.child_by_field_name("body")
        elif scope.type in _PYTHON_COMPREHENSIONS:
            # The first iterable is evaluated in the enclosing scope.
            first = next(
                (c for c in scope.named_children if c.type == "for_in_clause"), None
            )
            inside = first is None or child != first
        elif scope.type == "class_definition":
            # Names a class body binds are not seen in its methods.
            pass
        if inside:
            key = (scope.start_byte, scope.end_byte, scope.type)
            if key not in cache:
                cache[key] = _python_bindings(scope, content)
            bound, declared = cache[key]
            if head in declared:
                return None
            if head in bound:
                return True
        child, scope = scope, scope.parent
    return None


def _python_body_imports(scope):
    """Whether a function body holds an import outside its nested scopes."""
    stack = [scope.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        if node.type in {"import_statement", "import_from_statement"}:
            return True
        if node.type not in _PYTHON_SCOPES:
            stack.extend(node.named_children)
    return False


def _python_receiver(node, content, callee, cache):
    """``receiver_type`` of a Python call, and ``receiver_call``: the span
    of the call a local's one assignment makes (``x = f(...)``). For
    ``x.a.m()`` and ``self.a.b.m()``: ``x``'s class as for ``x.m()``, or
    ``"self"`` for a method's instance, and the attributes as
    ``receiver_steps``."""
    parts = callee.split(".")
    if len(parts) > 2:
        if not all(re.fullmatch(r"[A-Za-z_]\w*", part) for part in parts):
            return {"receiver_type": None}
        head, steps = parts[0], tuple(parts[1:-1])
        if _python_self(node, content, head, cache):
            return {"receiver_type": "self", "receiver_steps": steps}
        written = _python_receiver_type(node, content, f"{head}.{parts[-1]}", cache)
        if written is None:
            return {"receiver_type": None}
        return {"receiver_type": written, "receiver_steps": steps}
    calls = []
    written = _python_receiver_type(node, content, callee, cache, calls)
    if not calls:
        return {"receiver_type": written}
    (right,) = calls
    return {
        "receiver_type": written,
        "receiver_call": (
            right.start_point.row + 1,
            right.start_point.column,
            right.end_point.row + 1,
            right.end_point.column,
        ),
    }


def _python_receiver_type(node, content, callee, cache, calls=None):
    """For a Python call ``x.m()``, the class that the annotation of the
    parameter ``x`` names (``x: T``, ``x: m.T``, ``x: "T"``,
    ``x: Optional[T]``, ``x: T | None``), when that parameter is the
    binding of ``x`` the call sees and the function binds or imports
    nothing else under that name. None otherwise."""
    parts = callee.split(".")
    if len(parts) != 2:
        return None
    head = parts[0]
    child, scope = node, node.parent
    while scope is not None:
        inside = False
        if scope.type in {"function_definition", "lambda"}:
            inside = child == scope.child_by_field_name("body")
        elif scope.type in _PYTHON_COMPREHENSIONS:
            first = next(
                (c for c in scope.named_children if c.type == "for_in_clause"), None
            )
            inside = first is None or child != first
        if inside:
            key = (scope.start_byte, scope.end_byte, scope.type)
            if key not in cache:
                cache[key] = _python_bindings(scope, content)
            bound, declared = cache[key]
            if head in declared:
                return None
            if head in bound:
                break
        child, scope = scope, scope.parent
    else:
        return None
    # A lambda's parameters carry no annotation, and a comprehension binds
    # only its loop targets: neither gives a type below.
    annotation = None
    parameters = scope.child_by_field_name("parameters")
    for item in parameters.named_children if parameters is not None else ():
        if item.type == "typed_parameter":
            name = item.named_children[0]
        elif item.type == "typed_default_parameter":
            name = item.child_by_field_name("name")
        else:
            continue
        if (
            name is not None
            and name.type == "identifier"
            and _text(name, content) == head
        ):
            annotation = item.child_by_field_name("type")
    key = ("body", scope.start_byte, scope.end_byte)
    if key not in cache:
        cache[key] = (
            _python_bindings(scope, content, parameters=False)[0],
            _python_body_imports(scope),
        )
    rebound, imports = cache[key]
    if imports:
        return None
    if annotation is not None:
        return None if head in rebound else _python_annotation(annotation, content)
    names = set()
    _python_parameters(parameters, content, names)
    if head in names:
        return None  # an unannotated parameter, whatever it is rebound to
    bound = cache[(scope.start_byte, scope.end_byte, scope.type)][0]
    binders = _python_binders(scope, head, content)
    if not binders or any(b.type != "assignment" for b in binders):
        return None
    # Each assignment names the class: `x: T = ...` or `x = T(...)`; an
    # assignment of None (`x: T | None = None`, `x = None`) adds none. With
    # several, they must all name the same one.
    names = set()
    for assignment in binders:
        left, right = (
            assignment.child_by_field_name("left"),
            assignment.child_by_field_name("right"),
        )
        if left is None or left.type != "identifier":
            return None
        written = assignment.child_by_field_name("type")
        if written is not None:
            names.add(_python_annotation(written, content))
        elif right is not None and right.type == "call":
            # `x = T(...)`: a class called is an instance of it; `x =
            # f(...)`: what the function returns, when its return
            # annotation names it.
            function = right.child_by_field_name("function")
            names.add(
                _python_dotted(function, content) if function is not None else None
            )
            if calls is not None and len(binders) == 1:
                calls.append(right)
        elif right is None or right.type != "none":
            return None
    if len(names) != 1:
        return None
    (name,) = names
    # The type is named in the function: it must not be a local there.
    if name is None or name.split(".")[0] in bound:
        return None
    return name


def _python_self(node, content, head, cache):
    """Whether ``head`` at a Python call is the instance an instance method
    receives: the first parameter of a ``def`` directly in a class body,
    not a ``staticmethod`` or ``classmethod``, which binds nothing else
    under that name, and the binding the call sees."""
    child, scope = node, node.parent
    while scope is not None:
        if scope.type == "class_definition":
            return False
        if scope.type in {"function_definition", "lambda"} or (
            scope.type in _PYTHON_COMPREHENSIONS
        ):
            if scope.type in _PYTHON_COMPREHENSIONS:
                first = next(
                    (c for c in scope.named_children if c.type == "for_in_clause"),
                    None,
                )
                inside = first is None or child != first
            else:
                inside = child == scope.child_by_field_name("body")
            if inside:
                key = (scope.start_byte, scope.end_byte, scope.type)
                if key not in cache:
                    cache[key] = _python_bindings(scope, content)
                bound, declared = cache[key]
                if head in declared:
                    return False
                if head in bound:
                    break
        child, scope = scope, scope.parent
    else:
        return False
    if scope.type != "function_definition":
        return False
    parameters = scope.child_by_field_name("parameters")
    if parameters is None or not parameters.named_children:
        return False
    first = parameters.named_children[0]
    if first.type == "typed_parameter":
        first = first.named_children[0]
    if first.type != "identifier" or _text(first, content) != head:
        return False
    key = ("body", scope.start_byte, scope.end_byte)
    if key not in cache:
        cache[key] = (
            _python_bindings(scope, content, parameters=False)[0],
            _python_body_imports(scope),
        )
    if head in cache[key][0]:
        return False
    return _python_instance_method(scope, content)


def _python_instance_method(function, content):
    """Whether a Python ``def`` sits directly in a class body without a
    ``staticmethod`` or ``classmethod`` decorator."""
    holder = function.parent
    decorators = []
    if holder is not None and holder.type == "decorated_definition":
        decorators = [
            _text(c, content).lstrip("@").strip()
            for c in holder.children
            if c.type == "decorator"
        ]
        holder = holder.parent
    return (
        holder is not None
        and holder.type == "block"
        and holder.parent is not None
        and holder.parent.type == "class_definition"
        and not any(
            d.rpartition(".")[2] in {"staticmethod", "classmethod"} for d in decorators
        )
    )


def _python_fields(node, content):
    """``fields`` of a Python class: (name, class as written) for each
    instance attribute whose declared type names one class.

    An annotation in the class body (``a: T``, ``a: T = v``) or on an
    assignment in a method (``self.a: T = v``) declares the attribute's
    type; those must agree. Without one, the type is inferred from the
    assignments its instance methods make (``self.a = p`` from a parameter
    ``p: T`` of that method that it does not rebind, or ``self.a = T(...)``),
    ignoring ``None``, as a type checker infers a member variable from the
    class's own assignments: they must all name the same class. Any other
    assignment to the attribute in the class, or an unannotated class-body
    assignment of that name, leaves it out."""
    body = node.child_by_field_name("body")
    if body is None:
        return None
    declared, inferred, unknown = {}, {}, set()

    def note(table, name, written):
        # An annotation that names no single class still declares the
        # attribute: it is kept as None and leaves the attribute out.
        if written is None and table is inferred:
            unknown.add(name)
        else:
            table.setdefault(name, set()).add(written)

    functions = []
    for statement in body.named_children:
        target = statement
        if target.type == "decorated_definition":
            target = target.child_by_field_name("definition")
        if target is not None and target.type == "function_definition":
            functions.append(target)
            continue
        if statement.type != "expression_statement":
            continue
        for assignment in statement.named_children:
            if assignment.type != "assignment":
                continue
            left = assignment.child_by_field_name("left")
            if left is None or left.type != "identifier":
                continue
            name = _text(left, content)
            written = assignment.child_by_field_name("type")
            if written is not None:
                note(declared, name, _python_annotation(written, content))
            else:
                unknown.add(name)
    for function in functions:
        if not _python_instance_method(function, content):
            continue
        parameters = function.child_by_field_name("parameters")
        items = parameters.named_children if parameters is not None else []
        if not items:
            continue
        first = items[0]
        if first.type == "typed_parameter":
            first = first.named_children[0]
        if first.type != "identifier":
            continue
        instance = _text(first, content)
        rebound = _python_bindings(function, content, parameters=False)[0]
        if instance in rebound:
            # The name may hold another object there: its attribute
            # assignments say nothing certain, so they count as unknown.
            unknown.update(
                _python_nested_attribute_targets(function, instance, content)
            )
            continue
        typed = {}
        for item in items[1:]:
            if item.type == "typed_parameter":
                name = item.named_children[0]
            elif item.type == "typed_default_parameter":
                name = item.child_by_field_name("name")
            else:
                continue
            if name is not None and name.type == "identifier":
                written = _python_annotation(item.child_by_field_name("type"), content)
                if written is not None:
                    typed[_text(name, content)] = written
        stack = [function.child_by_field_name("body")]
        while stack:
            current = stack.pop()
            if current is None:
                continue
            nested = current.type in _PYTHON_SCOPES
            if current.type in {
                "assignment",
                "augmented_assignment",
                "for_statement",
                "delete_statement",
                "named_expression",
                "as_pattern",
            }:
                for target in _python_attribute_targets(current, instance, content):
                    left = current.child_by_field_name("left")
                    right = current.child_by_field_name("right")
                    written = current.child_by_field_name("type")
                    if (
                        current.type != "assignment"
                        or left is None
                        or left.type != "attribute"
                    ):
                        unknown.add(target)
                    elif written is not None:
                        note(declared, target, _python_annotation(written, content))
                    elif right is None:
                        unknown.add(target)
                    elif right.type == "none":
                        pass
                    elif right.type == "identifier" and _text(right, content) in typed:
                        name = _text(right, content)
                        note(
                            inferred,
                            target,
                            None if name in rebound else typed[name],
                        )
                    elif right.type == "call":
                        function_node = right.child_by_field_name("function")
                        note(
                            inferred,
                            target,
                            _python_dotted(function_node, content)
                            if function_node is not None
                            else None,
                        )
                    else:
                        unknown.add(target)
            if not nested:
                stack.extend(current.named_children)
            else:
                # A nested scope may assign through the instance too; its
                # own parameters say nothing about the method's.
                for inner in _python_nested_attribute_targets(
                    current, instance, content
                ):
                    unknown.add(inner)
    fields = []
    for name in sorted(set(declared) | set(inferred)):
        # A declaration decides the type whatever is assigned; without one,
        # every assignment must name the same class.
        written = declared.get(name)
        if written is None:
            if name in unknown:
                continue
            written = inferred[name]
        if len(written) == 1 and None not in written:
            fields.append((name, next(iter(written))))
    return tuple(fields) or None


def _python_attribute_targets(statement, instance, content):
    """The attribute names a binding statement assigns on ``instance``
    (``instance.a = ...``, ``instance.a, b = ...``, ``del instance.a``)."""
    if statement.type == "delete_statement":
        roots = statement.named_children
    elif statement.type == "named_expression":
        roots = [statement.child_by_field_name("name")]
    elif statement.type == "as_pattern":
        roots = [statement.child_by_field_name("alias")]
    else:
        roots = [statement.child_by_field_name("left")]
    found, stack = [], [r for r in roots if r is not None]
    while stack:
        node = stack.pop()
        if node.type == "attribute":
            target = node.child_by_field_name("object")
            attribute = node.child_by_field_name("attribute")
            if (
                target is not None
                and target.type == "identifier"
                and _text(target, content) == instance
                and attribute is not None
            ):
                found.append(_text(attribute, content))
        elif node.type in _PYTHON_PATTERNS or node.type == "expression_list":
            stack.extend(node.named_children)
    return found


def _python_nested_attribute_targets(scope, instance, content):
    found, stack = [], list(scope.named_children)
    while stack:
        node = stack.pop()
        if node.type in {
            "assignment",
            "augmented_assignment",
            "for_statement",
            "delete_statement",
            "named_expression",
            "as_pattern",
        }:
            found += _python_attribute_targets(node, instance, content)
        stack.extend(node.named_children)
    return found


def _python_binders(scope, name, content):
    """The statements of a function body (outside its nested scopes) that
    bind ``name``: assignments, loops, ``with``/``except``/``case`` captures,
    ``del`` and ``:=``. A ``global`` or ``nonlocal`` declaration of it makes
    the list unusable, so it counts twice."""
    found = []
    stack = [scope.child_by_field_name("body")]
    while stack:
        node = stack.pop()
        names = set()
        if node.type == "named_expression":
            _python_targets(node.child_by_field_name("name"), content, names)
        elif node.type in {"assignment", "augmented_assignment", "for_statement"}:
            _python_targets(node.child_by_field_name("left"), content, names)
        elif node.type == "as_pattern":
            _python_targets(node.child_by_field_name("alias"), content, names)
        elif node.type == "delete_statement":
            for child in node.named_children:
                _python_targets(child, content, names)
        elif node.type in {"global_statement", "nonlocal_statement"}:
            if name in {_text(c, content) for c in node.named_children}:
                found += [node, node]
        elif node.type == "dotted_name" and node.parent.type == "case_pattern":
            names.add(_text(node, content))
        if name in names:
            found.append(node)
        if node.type not in _PYTHON_SCOPES:
            stack.extend(node.named_children)
        elif (
            node.type != "lambda"
            and _text(node.child_by_field_name("name"), content) == name
        ):
            found += [node, node]  # a nested def or class of that name
    return found


def _java_anonymous(node, content, spans, symbols):
    """Anonymous classes around a Java call, innermost first; None when
    there are none or for other languages.

    Each is (base as written, symbol of the scope its methods are named in,
    first and last line): a class body's methods are named in the
    declaration enclosing the ``new`` (an enum constant's body: the enum).
    """
    if node.type not in {"method_invocation", "object_creation_expression"}:
        return None
    found = []
    child, parent = node, node.parent
    while parent is not None:
        if child.type == "class_body" and parent.type in {
            "object_creation_expression",
            "enum_constant",
        }:
            start = (parent.start_point.row + 1, parent.start_point.column)
            end = (parent.end_point.row + 1, parent.end_point.column)
            owner = next((i for s, e, i in spans if s <= start and end <= e), None)
            if parent.type == "enum_constant":
                base = owner and symbols[owner].rpartition(".")[2]
            else:
                target = parent.child_by_field_name("type")
                base = _java_dotted(target, content) if target is not None else None
            if base and owner is not None:
                found.append((base, symbols[owner], start[0], end[0]))
        child, parent = parent, parent.parent
    return tuple(found) or None


_JAVA_CLASS_BODIES = {
    "class_body",
    "interface_body",
    "enum_body",
    "annotation_type_body",
}
_JAVA_METHODS = {
    "method_declaration",
    "constructor_declaration",
    "compact_constructor_declaration",
}


def _java_private(node, content):
    """Whether a Java method or constructor is declared ``private``."""
    modifiers = next((c for c in node.children if c.type == "modifiers"), None)
    return modifiers is not None and any(
        c.type == "private" for c in modifiers.children
    )


_JAVA_LITERALS = {
    "string_literal": "String",
    "text_block": "String",
    "character_literal": "char",
    "true": "boolean",
    "false": "boolean",
    "null_literal": "null",
    "class_literal": "Class",
}
_JAVA_PRIMITIVES = {"integral_type", "floating_point_type", "boolean_type"}
_JAVA_INTEGRAL = {"byte", "short", "char", "int", "long"}
_JAVA_NUMERIC = _JAVA_INTEGRAL | {"float", "double"}
_JAVA_COMPARISONS = {"==", "!=", "<", ">", "<=", ">=", "&&", "||"}


def _java_promoted(*types):
    """The type numeric promotion gives operands of primitive numeric types
    (JLS 5.6)."""
    for wide in ("double", "float", "long"):
        if wide in types:
            return wide
    return "int"


def _java_argument_type(node, content, cache):
    """The static type a Java expression writes: see
    ``CallSite.argument_types``; None for any other expression."""
    while node.type == "parenthesized_expression" and node.named_children:
        node = node.named_children[0]
    kind = node.type
    if kind in _JAVA_LITERALS:
        return _JAVA_LITERALS[kind]
    if kind in {
        "decimal_integer_literal",
        "hex_integer_literal",
        "octal_integer_literal",
        "binary_integer_literal",
    }:
        return "long" if _text(node, content)[-1] in "lL" else "int"
    if kind in {"decimal_floating_point_literal", "hex_floating_point_literal"}:
        return "float" if _text(node, content)[-1] in "fF" else "double"
    if kind == "object_creation_expression":
        return _java_type_name(node.child_by_field_name("type"), content)
    if kind == "binary_expression" and node.child_by_field_name("operator") is not None:
        operator = _text(node.child_by_field_name("operator"), content)
        sides = [
            _java_argument_type(side, content, cache)
            for side in (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            )
            if side is not None
        ]
        if operator == "+" and "String" in sides:
            # String concatenation (JLS 15.18.1).
            return "String"
        if operator in _JAVA_COMPARISONS:
            return "boolean"  # JLS 15.20, 15.21, 15.23, 15.24
        if not all(t in _JAVA_NUMERIC for t in sides):
            if operator in {"&", "|", "^"} and sides == ["boolean", "boolean"]:
                return "boolean"  # JLS 15.22.2
            return None
        if operator in {"<<", ">>", ">>>"}:
            return _java_promoted(sides[0])  # JLS 15.19
        if operator in {"&", "|", "^"} and not set(sides) <= _JAVA_INTEGRAL:
            return None
        return _java_promoted(*sides)  # JLS 15.17, 15.18.2, 15.22.1
    if kind == "unary_expression" and node.child_by_field_name("operator") is not None:
        operator = _text(node.child_by_field_name("operator"), content)
        if operator == "!":
            return "boolean"  # JLS 15.15.6
        operand = node.child_by_field_name("operand")
        typed = (
            _java_argument_type(operand, content, cache)
            if operand is not None
            else None
        )
        if typed not in _JAVA_NUMERIC or (
            operator == "~" and typed not in _JAVA_INTEGRAL
        ):
            return None
        return _java_promoted(typed)  # JLS 15.15.3-15.15.5
    if kind == "instanceof_expression":
        return "boolean"  # JLS 15.20.2
    if kind == "ternary_expression":
        branches = {
            _java_argument_type(node.child_by_field_name(field), content, cache)
            for field in ("consequence", "alternative")
            if node.child_by_field_name(field) is not None
        }
        if len(branches) == 1 and None not in branches and "null" not in branches:
            # Both operands of one type: the conditional's type (JLS 15.25).
            return branches.pop()
        return None
    if kind == "cast_expression":
        written = node.child_by_field_name("type")
        if written is not None and written.type in _JAVA_PRIMITIVES:
            return _text(written, content)
        typed = _java_type_name(written, content)
        if typed is not None and typed.split(".")[0] in _java_type_variables(
            node, content
        ):
            return None
        return typed
    if kind == "identifier":
        return _java_receiver_type(
            node, content, f"{_text(node, content)}.m", cache, primitives=True
        )
    return None


def _java_field_names(node, content):
    """Names of every field a Java type declaration declares: its fields and
    constants (static, private or not), enum constants and record
    components. None when there is none."""
    found = []
    parameters = node.child_by_field_name("parameters")
    if node.type == "record_declaration" and parameters is not None:
        for component in parameters.named_children:
            name = component.child_by_field_name("name")
            if name is not None:
                found.append(_text(name, content))
    body = node.child_by_field_name("body")
    members = list(body.named_children) if body is not None else []
    for member in list(members):
        if member.type == "enum_body_declarations":
            members.extend(member.named_children)
    for member in members:
        if member.type == "enum_constant":
            name = member.child_by_field_name("name")
            if name is not None:
                found.append(_text(name, content))
        elif member.type in {"field_declaration", "constant_declaration"}:
            for declarator in member.children_by_field_name("declarator"):
                name = declarator.child_by_field_name("name")
                if name is not None:
                    found.append(_text(name, content))
    return tuple(dict.fromkeys(found)) or None


def _java_static_fields(node, content):
    """(name, type) for each static field of a Java type declaration whose
    type ``_java_declared_type`` writes (an interface's fields are static,
    and an enum constant has its enum's type); None when there is none."""
    body = node.child_by_field_name("body")
    if body is None:
        return None
    interface = node.type == "interface_declaration"
    found = []
    members = list(body.named_children)
    for member in body.named_children:
        if member.type == "enum_body_declarations":
            members.extend(member.named_children)
    for member in members:
        if member.type == "enum_constant":
            name = member.child_by_field_name("name")
            if name is not None:
                found.append(
                    (
                        _text(name, content),
                        _text(node.child_by_field_name("name"), content),
                    )
                )
            continue
        if member.type not in {"field_declaration", "constant_declaration"}:
            continue
        modifiers = next((c for c in member.children if c.type == "modifiers"), None)
        if not interface and not (
            modifiers is not None
            and any(c.type == "static" for c in modifiers.children)
        ):
            continue
        written = member.child_by_field_name("type")
        for declarator in member.children_by_field_name("declarator"):
            name = declarator.child_by_field_name("name")
            if name is None or declarator.child_by_field_name("dimensions") is not None:
                continue
            typed = _java_declared_type(written, None, content)
            if typed is not None:
                found.append((_text(name, content), typed))
    return tuple(found) or None


def _java_argument_fields(node, content):
    """``CallSite.argument_fields`` of a Java call or ``new``."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None or node.type not in {
        "method_invocation",
        "object_creation_expression",
    }:
        return None
    found = []
    for child in arguments.named_children:
        if child.type in {"line_comment", "block_comment"}:
            continue
        while child.type == "parenthesized_expression" and child.named_children:
            child = child.named_children[0]
        qualifier = child.child_by_field_name("object")
        field = child.child_by_field_name("field")
        if (
            child.type != "field_access"
            or qualifier is None
            or qualifier.type != "identifier"
            or field is None
            or field.type != "identifier"
            or _java_names_variable(child, _text(qualifier, content), content)
        ):
            found.append(None)
            continue
        found.append((_text(qualifier, content), _text(field, content)))
    return tuple(found) if any(found) else None


def _java_names_variable(node, name, content):
    """Whether a declaration around ``node`` in its file declares a variable
    or field ``name``, which a simple name in an expression denotes before a
    type (JLS 6.5.2)."""
    before = (node.start_point.row, node.start_point.column)
    ancestor = node.parent
    while ancestor is not None:
        if _java_declared_here(ancestor, name, content, before):
            return True
        ancestor = ancestor.parent
    return False


def _java_argument_calls(node):
    """``CallSite.argument_calls`` of a Java call or ``new``."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None or node.type not in {
        "method_invocation",
        "object_creation_expression",
    }:
        return None
    spans = []
    for child in arguments.named_children:
        if child.type in {"line_comment", "block_comment"}:
            continue
        while child.type == "parenthesized_expression" and child.named_children:
            child = child.named_children[0]
        spans.append(
            (
                child.start_point.row + 1,
                child.start_point.column,
                child.end_point.row + 1,
                child.end_point.column,
            )
            if child.type == "method_invocation"
            else None
        )
    return tuple(spans) if any(spans) else None


def _java_argument_types(node, content, cache):
    """``CallSite.argument_types`` of a Java call or ``new``."""
    if node.type not in {"method_invocation", "object_creation_expression"}:
        return None
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return None
    found = tuple(
        _java_argument_type(c, content, cache)
        for c in arguments.named_children
        if c.type not in {"line_comment", "block_comment"}
    )
    return found if any(t is not None for t in found) else None


def _java_type_variables(node, content, depth=None):
    """Names of the type parameters declared by ``node`` and the
    declarations around it (``<T>`` of a method or class), or only by the
    ``depth`` innermost of them."""
    names = set()
    while node is not None and depth != 0:
        depth = None if depth is None else depth - 1
        parameters = node.child_by_field_name("type_parameters")
        for child in parameters.named_children if parameters else ():
            # A comment between the brackets is a named child too.
            if child.type == "type_parameter" and child.named_children:
                names.add(_text(child.named_children[0], content))
        node = node.parent
    return names


def _java_parameter_type(parameter, content, variables=None):
    """A Java parameter's type as written, without type arguments,
    annotations or spaces (``List``, ``int[]``, ``String...``). A type
    parameter is written as ``variables`` maps it: ``*`` for one of a
    class around the method, ``?`` for the method's own (``T[]`` is
    ``*[]``)."""
    if parameter.type == "spread_parameter":
        written = next(
            (
                c
                for c in parameter.named_children
                if c.type not in {"modifiers", "variable_declarator"}
            ),
            None,
        )
        suffix = "..."
    else:
        written, suffix = parameter.child_by_field_name("type"), ""
        if parameter.child_by_field_name("dimensions") is not None:
            suffix = "[]"
    if written is None:
        return "?"
    dims = ""
    while written.type == "array_type":
        dims += "[]"
        written = written.child_by_field_name("element")
    if written.type == "generic_type":
        written = next(
            (c for c in written.named_children if c.type != "type_arguments"),
            written,
        )
    if written.type == "scoped_type_identifier":
        # `java.util.List` nests as ((java . util) . List); annotations on a
        # part (`java.util.@A List`) are dropped.
        names, stack = [], [written]
        while stack:
            current = stack.pop()
            if current.type == "type_identifier":
                names.append(_text(current, content))
            elif current.type == "scoped_type_identifier":
                stack.extend(reversed(current.named_children))
        text = ".".join(names)
    else:
        text = _text(written, content)
    text = "".join(text.split())
    text = (variables or {}).get(text, text)
    return text + dims + suffix


def _java_type_name(node, content):
    """A Java class or interface type as written (``Foo``, ``Map.Entry``),
    without type arguments; None for primitive, array and other types."""
    if node is not None and node.type == "generic_type":
        node = next(
            (c for c in node.named_children if c.type != "type_arguments"), None
        )
    if node is None or node.type not in {"type_identifier", "scoped_type_identifier"}:
        return None
    text = _text(node, content)
    return None if text == "var" else text


def _java_written_type(type_node, value, content):
    """The type a Java declaration writes: its declared type, or for ``var``
    the class it creates (``var x = new Foo()``)."""
    if type_node is not None and _text(type_node, content) == "var":
        if value is not None and value.type == "object_creation_expression":
            return _java_type_name(value.child_by_field_name("type"), content)
        return None
    return _java_type_name(type_node, content)


_JAVA_PRIMITIVE_NAMES = frozenset(
    {"boolean", "byte", "short", "char", "int", "long", "float", "double"}
)


def _java_declared_type(type_node, value, content):
    """The type a Java declaration writes, a primitive (``int``) included."""
    return _java_declared_type_of(type_node, value, content)


def _java_declared_type_of(type_node, value, content):
    if type_node is not None and type_node.type in _JAVA_PRIMITIVES:
        return _text(type_node, content)
    return _java_written_type(type_node, value, content)


def _java_array_type(type_node, content):
    """An array type as written, ``int[]`` or ``Foo[][]`` (element without
    type arguments); None for any other type or element."""
    dims = 0
    while type_node is not None and type_node.type == "array_type":
        dims += _text(type_node.child_by_field_name("dimensions"), content).count("[")
        type_node = type_node.child_by_field_name("element")
    if not dims or type_node is None:
        return None
    if type_node.type in _JAVA_PRIMITIVES:
        element = _text(type_node, content)
    else:
        element = _java_type_name(type_node, content)
    return None if element is None else element + "[]" * dims


def _java_declared_here(node, name, content, before, arrays=False):
    """Declarations of ``name`` that ``node`` brings into scope for what it
    holds, as a list of written types (None for one with no usable type).
    Statements of a block count when they end before ``before``. With
    ``arrays``, a declaration of an array type gives it (``int[]``)."""
    found = []

    def _java_declared_type(type_node, value, content):
        if arrays and type_node is not None and type_node.type == "array_type":
            return _java_array_type(type_node, content)
        return _java_declared_type_of(type_node, value, content)

    def declarators(declaration):
        written = declaration.child_by_field_name("type")
        for declarator in declaration.children_by_field_name("declarator"):
            declared = declarator.child_by_field_name("name")
            if declared is not None and _text(declared, content) == name:
                if declarator.child_by_field_name("dimensions") is not None:
                    found.append(None)  # `Foo x[]` is an array
                else:
                    value = declarator.child_by_field_name("value")
                    found.append(_java_declared_type(written, value, content))

    def parameter(child):
        declared = child.child_by_field_name("name")
        if child.type == "spread_parameter":
            for c in child.named_children:
                if c.type == "variable_declarator":
                    inner = c.child_by_field_name("name")
                    if inner is not None and _text(inner, content) == name:
                        found.append(None)  # `Foo... xs` is an array
        elif declared is not None and _text(declared, content) == name:
            if child.child_by_field_name("dimensions") is not None:
                found.append(None)
            else:
                found.append(
                    _java_declared_type(
                        child.child_by_field_name("type"), None, content
                    )
                )

    kind = node.type
    if kind in _JAVA_CLASS_BODIES or kind == "enum_body_declarations":
        for child in node.named_children:
            if child.type in {"field_declaration", "constant_declaration"}:
                declarators(child)
            elif child.type == "enum_body_declarations":
                found.extend(_java_declared_here(child, name, content, before, arrays))
            elif child.type == "enum_constant":
                declared = child.child_by_field_name("name")
                if declared is not None and _text(declared, content) == name:
                    found.append(None)
        owner = node.parent
        if owner is not None and owner.type == "record_declaration":
            components = owner.child_by_field_name("parameters")
            for child in components.named_children if components else ():
                parameter(child)
    elif kind in {"block", "switch_block_statement_group", "constructor_body"}:
        for child in node.named_children:
            if (
                child.type == "local_variable_declaration"
                and (child.end_point.row, child.end_point.column) <= before
            ):
                declarators(child)
    elif kind == "for_statement":
        for child in node.children_by_field_name("init"):
            if child.type == "local_variable_declaration":
                declarators(child)
    elif kind == "enhanced_for_statement":
        declared = node.child_by_field_name("name")
        if declared is not None and _text(declared, content) == name:
            if node.child_by_field_name("dimensions") is not None:
                found.append(None)
            else:
                found.append(
                    _java_declared_type(node.child_by_field_name("type"), None, content)
                )
    elif kind == "try_with_resources_statement":
        resources = node.child_by_field_name("resources")
        for child in resources.named_children if resources else ():
            declared = child.child_by_field_name("name")
            if declared is not None and _text(declared, content) == name:
                found.append(
                    _java_written_type(
                        child.child_by_field_name("type"),
                        child.child_by_field_name("value"),
                        content,
                    )
                )
    elif kind == "catch_clause":
        for child in node.named_children:
            if child.type == "catch_formal_parameter":
                declared = child.child_by_field_name("name")
                if declared is not None and _text(declared, content) == name:
                    types = [c for c in child.named_children if c.type == "catch_type"]
                    alternatives = types[0].named_children if types else []
                    found.append(
                        _java_type_name(alternatives[0], content)
                        if len(alternatives) == 1
                        else None
                    )
    elif kind == "lambda_expression":
        parameters = node.child_by_field_name("parameters")
        if parameters is not None and parameters.type == "identifier":
            if _text(parameters, content) == name:
                found.append(None)
        elif parameters is not None:
            for child in parameters.named_children:
                if child.type == "identifier":
                    if _text(child, content) == name:
                        found.append(None)
                elif child.type in {"formal_parameter", "spread_parameter"}:
                    parameter(child)
    elif kind in _JAVA_METHODS:
        parameters = node.child_by_field_name("parameters")
        for child in parameters.named_children if parameters else ():
            if child.type in {"formal_parameter", "spread_parameter"}:
                parameter(child)
    return found


def _java_may_inherit_fields(owner):
    """Whether the type whose body is under ``owner`` may inherit fields: an
    anonymous class or enum constant body, or a type with a superclass or superinterfaces (an
    interface's constants are inherited by its implementations)."""
    if owner is None or owner.type in {"object_creation_expression", "enum_constant"}:
        return True
    return any(
        owner.child_by_field_name(field) is not None
        for field in ("superclass", "interfaces")
    ) or any(c.type == "extends_interfaces" for c in owner.named_children)


def _java_receiver(node, content, callee, cache):
    """``receiver_type`` of a Java call, and ``receiver_inherits`` when the
    variable's declaration is outside a type around the call that may
    inherit a field of that name."""
    written = _java_receiver_type(node, content, callee, cache)
    if written is not None:
        return {"receiver_type": written}
    crossed = []
    written = _java_receiver_type(node, content, callee, cache, crossed=crossed)
    if written is None or not crossed:
        return {"receiver_type": None}
    return {"receiver_type": written, "receiver_inherits": True}


def _java_names_no_variable(node, content, callee):
    """For a Java call ``X.f.m()``: True when no variable or field named
    ``X`` can be in scope at the call, so that ``X`` names a type or
    package (JLS 6.5.2); None for any other callee or when one may be: a
    declaration of ``X`` around the call, or a type around it that may
    inherit a field ``X``."""
    parts = callee.split(".")
    if len(parts) < 3 or parts[0] in {"this", "super"}:
        return None
    name = parts[0]
    end = (float("inf"), float("inf"))
    ancestor = node.parent
    while ancestor is not None:
        if _java_declared_here(ancestor, name, content, end):
            return None
        if ancestor.type in _JAVA_CLASS_BODIES and _java_may_inherit_fields(
            ancestor.parent
        ):
            return None
        if ancestor.type in _JAVA_METHODS and _java_binds_pattern(
            ancestor, name, content
        ):
            return None
        ancestor = ancestor.parent
    return True


def _java_binds_pattern(node, name, content):
    """Whether a pattern (``o instanceof Foo x``, ``case Foo x``) in ``node``
    binds ``name``: such a variable's scope depends on control flow."""
    stack = [node]
    while stack:
        current = stack.pop()
        declared = None
        if current.type == "instanceof_expression":
            declared = current.child_by_field_name("name")
        elif current.type == "type_pattern":
            declared = next(
                (c for c in current.named_children if c.type == "identifier"), None
            )
        if declared is not None and _text(declared, content) == name:
            return True
        stack.extend(current.named_children)
    return False


def _java_receiver_type(node, content, callee, cache, primitives=False, crossed=None):
    """For a Java call ``x.m()`` or ``this.x.m()``, the type that the
    declaration of the variable or field ``x`` in scope writes (``Foo``,
    ``Map.Entry``); None when no such declaration is in scope or it writes
    no class type (``var`` without ``new``, a lambda's inferred parameter,
    an array, a primitive, a type parameter). A type between the call and
    that declaration that may inherit a field ``x`` gives None, unless
    ``crossed`` is a list: then each such type's body is appended to it."""
    parts = callee.split(".")
    if len(parts) == 2:
        name, fields_only = parts[0], False
    elif len(parts) == 3 and parts[0] == "this":
        name, fields_only = parts[1], True
    else:
        return None
    before = (node.start_point.row, node.start_point.column)
    found, method = None, None
    # Methods around the call inside the types it crosses: a pattern there
    # may bind the name too.
    outer = []
    ancestor = node.parent
    while ancestor is not None:
        body = ancestor.type in _JAVA_CLASS_BODIES
        if (
            found is None
            and crossed
            and ancestor.type in _JAVA_METHODS
            and ancestor is not method
        ):
            outer.append(ancestor)
        if found is None and (body or not fields_only):
            here = _java_declared_here(ancestor, name, content, before, primitives)
            if here:
                found = here
            elif body:
                owner = ancestor.parent
                if fields_only:
                    # `this.x` names a field of the innermost class.
                    return None
                if _java_may_inherit_fields(owner):
                    # A field a type inherits may be the one named.
                    if crossed is None:
                        return None
                    crossed.append(ancestor)
        if ancestor.type in _JAVA_METHODS and method is None:
            method = ancestor
        ancestor = ancestor.parent
    if not found or found[0] is None:
        return None
    for around in [method, *outer] if method is not None else outer:
        key = ("patterns", around.id, name)
        if key not in cache:
            cache[key] = _java_binds_pattern(around, name, content)
        if cache[key]:
            return None
    written = found[0]
    if written in _JAVA_PRIMITIVE_NAMES or written.endswith("[]"):
        # A primitive or array has no methods to call here; as an argument
        # it selects an overload.
        if not primitives:
            return None
    if written.rstrip("[]").split(".")[0] in _java_type_variables(node, content):
        return None
    return written


_GO_FUNCTIONS = {"function_declaration", "method_declaration", "func_literal"}
_GO_PREDECLARED = {"nil", "true", "false", "iota"}
# Nodes that bound the scope of what is declared directly in them.
_GO_SCOPES = _GO_FUNCTIONS | {
    "block",
    "if_statement",
    "for_statement",
    "expression_switch_statement",
    "type_switch_statement",
    "expression_case",
    "type_case",
    "default_case",
    "communication_case",
}


def _go_type(node, content, generic=frozenset()):
    """A Go type as ``T`` or ``pkg.T``, with ``[]`` before it for each slice
    or array around it, through pointers and type arguments; None for any
    other type, or a type parameter in ``generic``."""
    prefix = ""
    while node is not None:
        if node.type == "pointer_type":
            node = next(
                (c for c in node.named_children if c.type != "type_arguments"), None
            )
        elif node.type == "generic_type":
            node = node.child_by_field_name("type")
        elif node.type in {"slice_type", "array_type"}:
            prefix += "[]"
            node = node.child_by_field_name("element")
        else:
            break
    if node is None:
        return None
    if node.type == "type_identifier":
        name = _text(node, content)
        return None if name in generic else prefix + name
    if node.type == "qualified_type":
        package = node.child_by_field_name("package")
        name = node.child_by_field_name("name")
        if package is not None and name is not None:
            return f"{prefix}{_text(package, content)}.{_text(name, content)}"
    return None


def _go_type_parameters(node, content):
    """Names of the type parameters a Go function, type, method (its
    receiver's type arguments) or interface method (its type's) declares."""
    while node is not None and node.type == "method_elem":
        node = node.parent
        while node is not None and node.type != "type_spec":
            node = node.parent
    if node is None:
        return frozenset()
    names = set()
    parameters = node.child_by_field_name("type_parameters")
    for declaration in parameters.named_children if parameters is not None else ():
        names.update(
            _text(name, content) for name in declaration.children_by_field_name("name")
        )
    receiver = node.child_by_field_name("receiver")
    stack = [receiver] if node.type == "method_declaration" and receiver else []
    while stack:
        current = stack.pop()
        if current.type == "type_arguments":
            names.update(
                _text(item, content)
                for item in current.named_children
                for item in [item.named_children[0] if item.named_children else item]
                if item.type == "type_identifier"
            )
        else:
            stack.extend(current.named_children)
    return frozenset(names)


def _go_type_text(node, content):
    """A Go type written without spaces or names (``[]*pkg.T``,
    ``map[string]func(int)error``, ``<-chan T``); None for a type parameter
    instantiation, a struct type or a non-empty interface type, and for an
    array whose length is not an integer literal."""
    if node is None:
        return None
    kind = node.type
    if kind == "type_identifier":
        return _text(node, content)
    if kind == "qualified_type":
        package = node.child_by_field_name("package")
        name = node.child_by_field_name("name")
        if package is None or name is None:
            return None
        return f"{_text(package, content)}.{_text(name, content)}"
    if kind == "parenthesized_type":
        return _go_type_text(node.named_children[0], content)
    if kind == "pointer_type":
        inner = _go_type_text(node.named_children[0], content)
        return None if inner is None else "*" + inner
    if kind == "slice_type":
        inner = _go_type_text(node.child_by_field_name("element"), content)
        return None if inner is None else "[]" + inner
    if kind == "array_type":
        length = node.child_by_field_name("length")
        inner = _go_type_text(node.child_by_field_name("element"), content)
        if length is None or length.type != "int_literal" or inner is None:
            return None
        return f"[{_text(length, content)}]{inner}"
    if kind == "map_type":
        key = _go_type_text(node.child_by_field_name("key"), content)
        value = _go_type_text(node.child_by_field_name("value"), content)
        return None if key is None or value is None else f"map[{key}]{value}"
    if kind == "channel_type":
        value = _go_type_text(node.child_by_field_name("value"), content)
        if value is None:
            return None
        arrows = [c.type for c in node.children if not c.is_named]
        prefix = {
            ("chan",): "chan ",
            ("chan", "<-"): "chan<- ",
            ("<-", "chan"): "<-chan ",
        }.get(tuple(arrows))
        return None if prefix is None else prefix + value
    if kind == "function_type":
        written = _go_signature_of(node, content)
        return None if written is None else "func" + written
    if kind == "interface_type" and not node.named_children:
        return "interface{}"
    return None


def _go_parameter_types(node, content):
    """The types of a Go parameter or result list, one per parameter; None
    when one is not written by ``_go_type_text``."""
    found = []
    for item in node.named_children:
        if item.type not in {
            "parameter_declaration",
            "variadic_parameter_declaration",
        }:
            continue
        written = _go_type_text(item.child_by_field_name("type"), content)
        if written is None:
            return None
        if item.type == "variadic_parameter_declaration":
            written = "..." + written
        found.extend([written] * max(1, len(item.children_by_field_name("name"))))
    return found


def _go_signature_of(node, content):
    """``(params)(results)`` of a Go function, method, interface method or
    function type, as ``Definition.signature`` writes it."""
    parameters = node.child_by_field_name("parameters")
    written = (
        _go_parameter_types(parameters, content) if parameters is not None else None
    )
    result = node.child_by_field_name("result")
    if result is None:
        results = []
    elif result.type == "parameter_list":
        results = _go_parameter_types(result, content)
    else:
        single = _go_type_text(result, content)
        results = None if single is None else [single]
    if written is None or results is None:
        return None
    return "(" + ",".join(written) + ")(" + ",".join(results) + ")"


def _go_signature(node, content):
    """``Definition.signature`` of a Go function, method or interface method:
    None when it names a type parameter (its own, its receiver's or its
    interface's)."""
    written = _go_signature_of(node, content)
    generic = _go_type_parameters(node, content)
    if written is None or generic & set(re.findall(r"(?<![.\w])\w+", written)):
        return None
    return written


def _go_embeds(node, content):
    """``Definition.embeds`` of a Go interface type spec."""
    interface = node.child_by_field_name("type")
    found = [
        "".join(_text(item, content).split())
        for item in interface.named_children
        if item.type == "type_elem"
    ]
    return tuple(found) or None


def _go_result_type(node, content):
    """The type of the first result of a Go function, method or interface
    method, as ``_go_type`` writes it."""
    result = node.child_by_field_name("result")
    if result is not None and result.type == "parameter_list":
        first = next(
            (c for c in result.named_children if c.type == "parameter_declaration"),
            None,
        )
        result = first.child_by_field_name("type") if first is not None else None
    return _go_type(result, content, _go_type_parameters(node, content))


def _go_fields(node, content):
    """(name, type) for each field of a Go struct type spec whose type
    ``_go_type`` writes; an embedded field is named by its type. None when
    there is none."""
    struct = node.child_by_field_name("type")
    generic = _go_type_parameters(node, content)
    found = []
    for declarations in struct.named_children:
        for field in declarations.named_children:
            if field.type != "field_declaration":
                continue
            typed = _go_type(field.child_by_field_name("type"), content, generic)
            if typed is None:
                continue
            names = field.children_by_field_name("name")
            if names:
                found.extend((_text(name, content), typed) for name in names)
            else:
                found.append((typed.split(".")[-1], typed))
    return tuple(found) or None


def _go_declarations(function, content):
    """{name: each declaration of the name in a Go function and the
    functions nested in it}, read in one walk, as (scope node, visible
    from, type or None, value or None): parameters, receivers and named
    results are visible in the whole function; any other declaration is
    visible after it, in the innermost scope around it. The type is the
    one the declaration writes; without one, the value is the expression
    it takes its type from, with ``[]`` for an element of a ``range`` over
    it."""
    found = {}
    stack = [function]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        names, kind, values = [], None, []
        if node.type in {"parameter_declaration", "variadic_parameter_declaration"}:
            # A function type's parameters (`func(c T)`) enclose no call.
            owner = node.parent.parent if node.parent is not None else None
            if owner is None:
                continue
            names = node.children_by_field_name("name")
            kind = _go_type(node.child_by_field_name("type"), content)
            if kind is not None and node.type == "variadic_parameter_declaration":
                kind = "[]" + kind
            for declared in names:
                found.setdefault(_text(declared, content), []).append(
                    (owner, (0, 0), kind, None)
                )
            continue
        if node.type in {"var_spec", "const_spec"}:
            names = node.children_by_field_name("name")
            written = node.child_by_field_name("type")
            value = node.child_by_field_name("value")
            values = value.named_children if value is not None else []
            kind = _go_type(written, content) if written is not None else None
        elif node.type in {
            "short_var_declaration",
            "range_clause",
            "receive_statement",
        }:
            left = node.child_by_field_name("left")
            names = left.named_children if left is not None else []
            right = node.child_by_field_name("right")
            if node.type == "short_var_declaration" and right is not None:
                values = right.named_children
        elif node.type == "type_switch_statement":
            alias = node.child_by_field_name("alias")
            names = alias.named_children if alias is not None else []
        else:
            continue
        for index, declared in enumerate(names):
            value = None
            if len(values) == len(names):
                value = values[index]
            elif len(values) == 1 and index == 0:
                # `x, err := c.M()`: x is the first result.
                value = values[0]
            elif node.type == "range_clause" and index == 1:
                value = ("[]", node.child_by_field_name("right"))
            scope = node.parent
            while scope is not None and scope.type not in _GO_SCOPES:
                scope = scope.parent
            if node.type == "type_switch_statement":
                scope = node
            visible = (
                (node.start_point.row, node.start_point.column)
                if node.type in {"range_clause", "type_switch_statement"}
                else (node.end_point.row, node.end_point.column)
            )
            found.setdefault(_text(declared, content), []).append(
                (scope, visible, kind, value)
            )
    return found


def _go_local_types(function, content):
    """Names of the types declared in a Go function."""
    names, stack = set(), [function]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type == "type_spec":
            name = node.child_by_field_name("name")
            if name is not None:
                names.add(_text(name, content))
    return names


def _go_step(found, step):
    """``found`` (a type and the steps after it) followed by one more step;
    an element of a written slice type is taken at once."""
    if found is None:
        return None
    typed, steps = found
    # A type with steps after it is never a slice: `[]` is taken at once.
    if typed.startswith("[]"):
        return (typed[2:], ()) if step == "[]" else None
    return typed, (*steps, step)


def _go_variable_type(name, node, outer, content, cache, depth):
    """(type, steps) of the variable ``name`` the Go expression ``node``
    sees, from its innermost visible declaration in ``outer``; None when
    there is none or it gives no type."""
    best = _go_visible(name, node, outer, content, cache)
    if best is None:
        # Not declared in the function or as a top-level name of this file:
        # a package variable of another file, or an imported package, for
        # the resolver to tell apart (``$name``).
        if name in _GO_PREDECLARED or _go_file_declares(name, node, content, cache):
            return None
        return f"${name}", ()
    kind, value = best
    if kind is not None:
        return kind, ()
    if isinstance(value, tuple):
        return _go_step(
            _go_expression_type(value[1], outer, content, cache, depth + 1), "[]"
        )
    return _go_expression_type(value, outer, content, cache, depth + 1)


def _go_visible(name, node, outer, content, cache):
    """(type, value) of the innermost declaration of ``name`` in ``outer``
    that the Go expression ``node`` sees; None when it sees none."""
    key = ("declarations", outer.id)
    if key not in cache:
        cache[key] = _go_declarations(outer, content)
    at = (node.start_point.row, node.start_point.column)
    best, depth_seen = None, -1
    for scope, visible, kind, value in cache[key].get(name, ()):
        if not (
            scope.start_byte <= node.start_byte and node.end_byte <= scope.end_byte
        ):
            continue
        if visible > at:
            continue
        level, up = 0, scope
        while up is not None:
            level, up = level + 1, up.parent
        # In one scope, a later `x, err :=` reuses the first x.
        if level > depth_seen:
            best, depth_seen = (kind, value), level
    if best is None:
        best = _go_package_variable(name, outer, content, cache)
    return best


def _go_file_variables(root, content):
    """{name: (type, value)} for each package-level ``var`` of a Go file;
    None for a name the file declares twice (a compile error)."""
    found = {}
    for declaration in root.named_children:
        if declaration.type != "var_declaration":
            continue
        specs = [
            spec
            for child in declaration.named_children
            for spec in (
                child.named_children if child.type == "var_spec_list" else [child]
            )
            if spec.type == "var_spec"
        ]
        for spec in specs:
            names = spec.children_by_field_name("name")
            written = spec.child_by_field_name("type")
            value = spec.child_by_field_name("value")
            values = value.named_children if value is not None else []
            kind = _go_type(written, content) if written is not None else None
            for index, declared in enumerate(names):
                entry = (
                    kind,
                    values[index] if len(values) == len(names) else None,
                )
                text = _text(declared, content)
                if text != "_":
                    found[text] = None if text in found else entry
    return found


def _go_file_root(node):
    while node.parent is not None:
        node = node.parent
    return node


def _go_package_variable(name, node, content, cache):
    """(type, value) of a package-level ``var`` of this file named
    ``name``, or None. Other files of the package are not read here: a
    name this file does not declare is left to the resolver
    (``_go_variable_type``)."""
    root = _go_file_root(node)
    key = ("package", root.id)
    if key not in cache:
        cache[key] = _go_file_variables(root, content)
    entry = cache[key].get(name)
    return None if entry is None or entry == (None, None) else entry


def _go_file_declares(name, node, content, cache):
    """Whether the Go file of ``node`` declares ``name`` at top level: a
    ``var``, ``const``, function or type."""
    root = _go_file_root(node)
    key = ("toplevel", root.id)
    if key not in cache:
        names = set(
            cache.get(("package", root.id)) or _go_file_variables(root, content)
        )
        for declaration in root.named_children:
            if declaration.type == "function_declaration":
                found = declaration.child_by_field_name("name")
                if found is not None:
                    names.add(_text(found, content))
            elif declaration.type in {"const_declaration", "type_declaration"}:
                stack = list(declaration.named_children)
                while stack:
                    spec = stack.pop()
                    if spec.type in {"type_spec_list", "const_spec_list"}:
                        stack.extend(spec.named_children)
                    elif spec.type in {"const_spec", "type_spec", "type_alias"}:
                        names.update(
                            _text(n, content)
                            for n in spec.children_by_field_name("name")
                        )
        cache[key] = names
    return name in cache[key]


def _go_import_names(node, content, cache):
    """The names a Go file's imports may bind: each alias, and for an
    import without one the last element of its path (before a ``/vN``
    major version, without a ``.vN`` suffix). An unaliased import's real
    name is declared by the imported package, so this set is used only to
    leave out a hint, never to resolve."""
    root = _go_file_root(node)
    key = ("imports", root.id)
    if key not in cache:
        names = set()
        stack = [c for c in root.named_children if c.type == "import_declaration"]
        while stack:
            spec = stack.pop()
            if spec.type in {"import_declaration", "import_spec_list"}:
                stack.extend(spec.named_children)
                continue
            for path, _, _, local in _go_imports(spec, content):
                names.update(local)
                parts = path.split("/")
                if len(parts) > 1 and re.fullmatch(r"v[0-9]+", parts[-1]):
                    parts = parts[:-1]
                names.add(re.sub(r"\.v[0-9]+$", "", parts[-1]))
        cache[key] = names
    return cache[key]


def _go_package_value_type(kind, value, content):
    """The type a package-level Go ``var`` declaration gives its variable
    from what is written there alone: its type, or a value ``T{...}``,
    ``&T{...}``, ``new(T)``, ``F()`` or ``pkg.F()`` (as ``F()``, the first
    result of that function). None otherwise."""
    if kind is not None:
        return kind
    while value is not None and value.type in {
        "parenthesized_expression",
        "unary_expression",
    }:
        value = (
            value.child_by_field_name("operand")
            if value.type == "unary_expression"
            else (value.named_children or [None])[0]
        )
    if value is None:
        return None
    if value.type == "composite_literal":
        return _go_type(value.child_by_field_name("type"), content)
    if value.type != "call_expression":
        return None
    function = value.child_by_field_name("function")
    arguments = value.child_by_field_name("arguments")
    if function is None or arguments is None:
        return None
    if _text(function, content) == "new" and arguments.named_children:
        return _go_type(arguments.named_children[0], content)
    if function.type == "identifier":
        return f"{_text(function, content)}()"
    operand = function.child_by_field_name("operand")
    field = function.child_by_field_name("field")
    if (
        function.type == "selector_expression"
        and operand is not None
        and operand.type == "identifier"
        and field is not None
    ):
        return f"{_text(operand, content)}.{_text(field, content)}()"
    return None


def _go_expression_type(node, outer, content, cache, depth=0):
    """(type, steps) of a Go expression whose type follows from what is
    written in it and in the declarations of the variables it names: a
    variable, ``T{...}``, ``&x`` (any unary operator), ``new(T)``, ``make(T, ...)``, ``x.(T)``,
    and ``x.f``, ``x.M()`` and ``x[i]`` on such an expression, as steps for
    the resolver to follow. A call ``F()`` or ``pkg.F()`` gives the type
    ``F()`` or ``pkg.F()``: the first result of that function, for the
    resolver to look up. None for any other expression."""
    if node is None or depth > 16:
        return None
    if node.type == "parenthesized_expression":
        return _go_expression_type(
            node.named_children[0], outer, content, cache, depth + 1
        )
    if node.type == "unary_expression":
        # `&e`, `*e`, `-e`: the operand's type, pointers aside. A `<-e`
        # operand is a channel, whose type is never recorded.
        return _go_expression_type(
            node.child_by_field_name("operand"), outer, content, cache, depth + 1
        )
    if node.type in {"composite_literal", "type_assertion_expression"}:
        typed = _go_type(node.child_by_field_name("type"), content)
        return None if typed is None else (typed, ())
    if node.type == "identifier":
        return _go_variable_type(
            _text(node, content), node, outer, content, cache, depth
        )
    if node.type == "selector_expression":
        field = node.child_by_field_name("field")
        return _go_step(
            _go_expression_type(
                node.child_by_field_name("operand"), outer, content, cache, depth + 1
            ),
            _text(field, content),
        )
    if node.type == "index_expression":
        return _go_step(
            _go_expression_type(
                node.child_by_field_name("operand"), outer, content, cache, depth + 1
            ),
            "[]",
        )
    if node.type == "call_expression":
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None or arguments is None:
            return None
        if (
            _text(function, content) in {"new", "make"}
            and arguments.named_children
            and _go_visible(_text(function, content), function, outer, content, cache)
            is None
        ):
            typed = _go_type(arguments.named_children[0], content)
            return None if typed is None else (typed, ())
        if function.type == "identifier":
            # `F()`: a function of the package, unless a declaration in
            # the function (a func literal, a parameter) is named F.
            name = _text(function, content)
            visible = _go_visible(name, function, outer, content, cache)
            if visible is not None:
                # `f := func() *T {...}; f()`: the literal's first result.
                kind, value = visible
                if kind is None and getattr(value, "type", None) == "func_literal":
                    typed = _go_result_type(value, content)
                    return None if typed is None else (typed, ())
                return None
            if name in {"new", "make"}:
                return None
            return f"{name}()", ()
        operand = function.child_by_field_name("operand")
        if (
            function.type == "selector_expression"
            and operand is not None
            and operand.type == "identifier"
            and _go_visible(_text(operand, content), operand, outer, content, cache)
            is None
        ):
            # `pkg.F()`, where no variable is named pkg: an imported function.
            method = function.child_by_field_name("field")
            return f"{_text(operand, content)}.{_text(method, content)}()", ()
        if function.type == "selector_expression":
            method = function.child_by_field_name("field")
            return _go_step(
                _go_expression_type(
                    function.child_by_field_name("operand"),
                    outer,
                    content,
                    cache,
                    depth + 1,
                ),
                f"{_text(method, content)}()",
            )
    return None


def _go_receiver_type(node, content, callee, cache):
    """For a Go call ``x.M()`` or ``x.f.M()`` where ``x`` is declared in the
    outermost function around it (a function literal at package level too),
    the receiver's type as ``_go_expression_type`` gives it, as CallSite
    fields: ``receiver_type`` or ``receiver_function``, and
    ``receiver_steps``; None when that gives no type."""
    parts = callee.split(".")
    if len(parts) < 2:
        return None
    outer, ancestor = None, node.parent
    while ancestor is not None:
        if ancestor.type in _GO_FUNCTIONS:
            outer = ancestor
        ancestor = ancestor.parent
    if outer is None:
        return None
    found = _go_variable_type(parts[0], node, outer, content, cache, 0)
    for field in parts[1:-1]:
        found = _go_step(found, field)
    return _go_receiver_result(found, node, outer, content, cache)


# Member access, call, subscript and grouping nodes of JavaScript,
# TypeScript and Python receivers: (receiver field, name field).
_SCRIPT_CHAIN = {
    "member_expression": ("object", "property"),
    "attribute": ("object", "attribute"),
}


def _receiver_chain_callee(node, content):
    """``a.b().c``, ``new T().m``, ``x[].m`` for a JavaScript, TypeScript or
    Python callee built of names, member accesses, calls (arguments
    dropped), ``new`` (JavaScript and TypeScript) and subscripts (index
    dropped) whose receiver is a call, ``new``, subscript, ``super`` or an
    optional chain (written ``a?.m`` and ``f?.()``, which no name-binding
    rule reads); None for any other shape."""

    def chain(node):
        if node is None:
            return None
        if node.type in _CHAIN_PARTS or node.type == "super":
            return _text(node, content)
        if node.type in _SCRIPT_CHAIN:
            receiver, name = _SCRIPT_CHAIN[node.type]
            head = chain(node.child_by_field_name(receiver))
            field = node.child_by_field_name(name)
            if head is None or field is None or field.type not in _CHAIN_PARTS:
                return None
            optional = any(child.type == "optional_chain" for child in node.children)
            return f"{head}{'?.' if optional else '.'}{_text(field, content)}"
        if node.type in {"call_expression", "call"}:
            head = chain(node.child_by_field_name("function"))
            optional = any(child.type == "?." for child in node.children)
            return None if head is None else f"{head}{'?.()' if optional else '()'}"
        if node.type == "new_expression":
            written = node.child_by_field_name("constructor")
            typed = None if written is None else _dotted(written, content)
            return None if typed is None else f"new {typed}()"
        if node.type in {"subscript_expression", "subscript"}:
            head = chain(
                node.child_by_field_name(
                    "object" if node.type == "subscript_expression" else "value"
                )
            )
            return None if head is None else f"{head}[]"
        if node.type in {"parenthesized_expression", "non_null_expression"}:
            inner = [c for c in node.named_children if c.type != "comment"]
            head = chain(inner[0]) if len(inner) == 1 else None
            if head is None and node.type == "parenthesized_expression":
                # `(a ? b : c).m()`, `(x as T).m()`: a receiver no name
                # describes. Only an index can link the call.
                return "(…)"
            return head
        return None

    if node is None or node.type not in _SCRIPT_CHAIN:
        return None
    return chain(node)


def _go_chain_callee(node, content):
    """``a.M().f.N`` or ``a[].N`` for a Go callee built of names,
    selectors, calls (arguments dropped) and index expressions (index
    dropped) whose receiver is a call or index; None for any other
    shape."""

    def chain(node):
        if node is None:
            return None
        if node.type == "identifier":
            return _text(node, content)
        if node.type == "selector_expression":
            head = chain(node.child_by_field_name("operand"))
            field = node.child_by_field_name("field")
            return (
                None
                if head is None or field is None
                else f"{head}.{_text(field, content)}"
            )
        if node.type == "call_expression":
            head = chain(node.child_by_field_name("function"))
            return None if head is None else f"{head}()"
        if node.type == "index_expression":
            head = chain(node.child_by_field_name("operand"))
            return None if head is None else f"{head}[]"
        if node.type == "parenthesized_expression" and node.named_children:
            return chain(node.named_children[0])
        return None

    if node.type != "selector_expression":
        return None
    operand = node.child_by_field_name("operand")
    if operand is None or operand.type not in {"call_expression", "index_expression"}:
        return None
    return chain(node)


def _go_chain_receiver(node, content, cache):
    """CallSite fields for a Go call ``e.M()`` whose receiver ``e`` is a
    call or index (``c.Parent().M()``, ``F().M()``, ``c[i].M()``): the type
    ``_go_expression_type`` gives ``e``, as ``_go_receiver_type`` does."""
    function = node.child_by_field_name("function")
    outer, ancestor = None, node.parent
    while ancestor is not None:
        if ancestor.type in _GO_FUNCTIONS:
            outer = ancestor
        ancestor = ancestor.parent
    if outer is None or function is None:
        return {}
    found = _go_expression_type(
        function.child_by_field_name("operand"), outer, content, cache
    )
    return _go_receiver_result(found, node, outer, content, cache) or {}


def _go_receiver_result(found, node, outer, content, cache):
    """CallSite receiver fields of a (type, steps) pair, or None."""
    if found is None:
        return None
    typed, steps = found
    if typed.startswith("$"):
        if not steps and typed[1:] in _go_import_names(node, content, cache):
            # `pkg.F()`: an imported function, not a variable's method.
            return None
        return {"receiver_variable": typed[1:], "receiver_steps": steps or None}
    if typed.endswith("()"):
        return {"receiver_function": typed[:-2], "receiver_steps": steps or None}
    if not steps and typed.startswith("[]"):
        return None
    base = typed.lstrip("[]")
    if "." not in base:
        # A type declared in the function, or a type parameter, is not the
        # package's type of that name.
        types = ("types", outer.id)
        if types not in cache:
            cache[types] = _go_local_types(outer, content) | {
                name
                for function in _go_enclosing_functions(node)
                for name in _go_type_parameters(function, content)
            }
        if base in cache[types]:
            return None
    return {"receiver_type": typed, "receiver_steps": steps or None}


def _go_receiver_fields(node, content, callee, cache):
    """CallSite fields for the receiver type of a Go call."""
    return _go_receiver_type(node, content, callee, cache) or {}


def _go_enclosing_functions(node):
    """The Go function and method declarations around ``node``."""
    while node is not None:
        if node.type in {"function_declaration", "method_declaration"}:
            yield node
        node = node.parent


def extract_call_sites(
    tree,
    content: bytes,
    repository_id: str,
    file: str,
    definitions,
    *,
    expander: "RustExpander | None" = None,
    held: dict | None = None,
) -> list[CallSite]:
    """Named call sites with their innermost enclosing declaration.

    Calls whose callee is not a plain or dotted name (for example ``f()()`` or
    ``x[0]()``) are not recorded. A Rust callee is a path joined by ``::`` or
    a method call ``receiver.name`` on a dotted receiver; an ``expander``
    reads Rust items written in item macro invocations.
    """
    rust = expander is not None
    children = expander.children if expander else (lambda node: node.named_children)
    spans = sorted(
        (
            ((d.line, d.column), (d.end_line, d.end_column), d.id)
            for d in definitions
            if d.file == file
        ),
        reverse=True,
    )
    symbols = {d.id: d.symbol for d in definitions if d.file == file}
    lines = {d.id: d.line for d in definitions if d.file == file}
    tests = {d.id for d in definitions if d.file == file and d.kind in TEST_KINDS}
    named = frozenset(
        (d.line, d.column) for d in definitions if d.file == file and d.function_value
    )
    python = tree.root_node.type == "module"
    java = tree.root_node.type == "program"
    go = not rust and any(
        c.type == "package_clause" for c in tree.root_node.named_children
    )
    script = file.endswith((*LANGUAGES["javascript"][0], *LANGUAGES["typescript"][0]))
    sites, ordinals, bindings, receivers, scopes = [], {}, {}, {}, {}
    value_sources = {} if held is None else held
    decisions = {}
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        found = _callee(node, content, rust)
        chained = False
        if go and found is not None and found[0] is None:
            # `c.Parent().M()`: a method called on a call's result.
            target = node.child_by_field_name("function")
            callee = None if target is None else _go_chain_callee(target, content)
            if callee is not None:
                found, chained = (callee, found[1]), True
        if java and found is not None and found[0] is None:
            # `a.b().c()`, `new T().m()`: a method of the receiver call's
            # result.
            span = _java_receiver_call(node)
            name = node.child_by_field_name("name")
            head = (
                None
                if span is None or name is None
                else _java_chain(node.child_by_field_name("object"), content)
            )
            if head is not None:
                found = (f"{head}.{_text(name, content)}", found[1])
        if python and found is not None and found[0] is None:
            # `super().m()`: a method of the enclosing class's bases.
            target = node.child_by_field_name("function")
            receiver = (
                target.child_by_field_name("object")
                if target is not None and target.type == "attribute"
                else None
            )
            attribute = (
                target.child_by_field_name("attribute")
                if receiver is not None
                else None
            )
            arguments = (
                receiver.child_by_field_name("arguments")
                if receiver is not None and receiver.type == "call"
                else None
            )
            if (
                arguments is not None
                and not arguments.named_children
                and _text(receiver.child_by_field_name("function"), content) == "super"
                and attribute is not None
                and attribute.type == "identifier"
            ):
                found = (f"super().{_text(attribute, content)}", found[1])
        if (script or python) and found is not None and found[0] is None:
            # `f().m()`, `new T().m()`, `xs[0].m()`: a method of a call's,
            # construction's or element's result.
            callee = _receiver_chain_callee(
                node.child_by_field_name(
                    "constructor" if node.type == "new_expression" else "function"
                ),
                content,
            )
            if callee is not None:
                found = (callee, found[1])
        if found is not None:
            callee, kind = found
            if callee is not None:
                start = (node.start_point.row + 1, node.start_point.column)
                end = (node.end_point.row + 1, node.end_point.column)
                # Latest-starting enclosing span is the innermost declaration.
                # A test case's own call (`it("x", fn)`, and `it.each(rows)`
                # in `it.each(rows)("x", fn)`) is not inside it.
                caller = next(
                    (
                        i
                        for s, e, i in spans
                        if s <= start and end <= e and not (i in tests and s == start)
                    ),
                    None,
                )
                ordinal = ordinals.get(callee, 0)
                ordinals[callee] = ordinal + 1
                decides, stops_with = (
                    _tested(node, content, go, decisions)
                    if script or python or go
                    else (None, None)
                )
                sites.append(
                    CallSite(
                        id=identifier(repository_id, file, callee, "Call", ordinal),
                        file=file,
                        callee=callee,
                        kind=kind,
                        line=start[0],
                        column=start[1],
                        end_line=end[0],
                        end_column=end[1],
                        caller_id=caller,
                        arguments=_java_arguments(node),
                        argument_types=_java_argument_types(node, content, receivers)
                        if java
                        else None,
                        argument_calls=_java_argument_calls(node) if java else None,
                        argument_fields=_java_argument_fields(node, content)
                        if java
                        else None,
                        anonymous=_java_anonymous(node, content, spans, symbols),
                        shadowed=_python_shadowed(node, content, callee, bindings)
                        if python
                        else None,
                        binding=_js_binding(node, content, callee, scopes)
                        if script
                        else None,
                        callee_at=_callee_at(node) if script or python or go else None,
                        result_use=_result_use(node)
                        if script or python or go
                        else None,
                        decides=decides,
                        stops_with=stops_with,
                        callee_read=_callee_read(node)
                        if script or python or go
                        else None,
                        forwards=_forwards(node, content, lines.get(caller))
                        if script or python or go
                        else None,
                        runs_in=_runs_in(node, lines.get(caller), named)
                        if (script or python or go) and caller is not None
                        else None,
                        caught=_caught(node) if script or python or go else None,
                        value_from=_value_from(
                            node, content, lines.get(caller), value_sources
                        )
                        if script or python or go
                        else None,
                        receiver_from=_receiver_from(
                            node, content, lines.get(caller), value_sources
                        )
                        if script or python or go
                        else None,
                        passes=_passes(node, content, lines.get(caller))
                        if script or python or go
                        else None,
                        catch_handling=_catch_handling(node)
                        if script or python or go
                        else None,
                        **(
                            _js_receiver(node, content, callee, scopes, tree.root_node)
                            if script
                            else {}
                        ),
                        **(
                            {
                                **_java_receiver(node, content, callee, receivers),
                                "receiver_call": _java_receiver_call(node),
                                "type_qualified": _java_names_no_variable(
                                    node, content, callee
                                ),
                            }
                            if java
                            else _python_receiver(node, content, callee, bindings)
                            if python
                            else _go_chain_receiver(node, content, receivers)
                            if chained
                            else _go_receiver_fields(node, content, callee, receivers)
                            if go
                            else _rust_receiver_type(
                                node, content, callee, expander.parent
                            )
                            if rust
                            else {}
                        )
                        if not script
                        else {},
                    )
                )
        stack.extend(reversed(children(node)))
    return sites


_TYPE_DECLARATIONS = {
    "class_definition",
    "class_declaration",
    "abstract_class_declaration",
    "interface_declaration",
    "enum_declaration",
    "record_declaration",
    "trait_item",
}
# Java heritage clauses: the node holding each list, and its kind.
_JAVA_HERITAGE = {
    "superclass": "extends",
    "super_interfaces": "implements",
    "extends_interfaces": "extends",
}


def _base_name(node, content):
    """Dotted name of one heritage entry, without type arguments; else None.

    Calls, splats, keyword arguments (``metaclass=``) and other expressions
    name no declaration syntactically and are not recorded.
    """
    if node.type in {"scoped_type_identifier"} or (
        node.type == "generic_type" and node.child_by_field_name("name") is None
    ):
        # Java: a.b.Base and Base<T>.
        return _java_dotted(node, content)
    if node.type in {"subscript", "generic_type"}:
        # Generic[T] and Base<T> name Generic and Base.
        node = node.child_by_field_name("value" if node.type == "subscript" else "name")
        if node is None:
            return None
    if node.type in {"type_identifier", "identifier"}:
        return _text(node, content)
    if node.type == "nested_type_identifier":
        module = node.child_by_field_name("module")
        name = node.child_by_field_name("name")
        if module is None or name is None:
            return None
        head = (
            _text(module, content)
            if module.type == "identifier"
            else _base_name(module, content)
            if module.type == "nested_type_identifier"
            else None
        )
        if head is None and module.type == "nested_identifier":
            parts = [_text(part, content) for part in module.named_children]
            head = ".".join(parts) if all(parts) else None
        return None if head is None else head + "." + _text(name, content)
    if node.type in {"attribute", "member_expression"}:
        name = _dotted(node, content)
        return None if name is None or "this" in name.split(".") else name
    return None


def _heritage(node):
    """(entry node, kind) for each base a type declaration names, in order."""
    if node.type == "class_definition":
        bases = node.child_by_field_name("superclasses")
        return [(child, "extends") for child in bases.named_children] if bases else []
    entries = []
    for child in node.named_children:
        if child.type in _JAVA_HERITAGE:
            kind = _JAVA_HERITAGE[child.type]
            lists = [c for c in child.named_children if c.type == "type_list"]
            types = lists[0].named_children if lists else child.named_children
            entries.extend((t, kind) for t in types)
            continue
        if child.type == "class_heritage":
            clauses = child.named_children
            if clauses and clauses[0].type not in {
                "extends_clause",
                "implements_clause",
            }:
                # JavaScript: class_heritage holds the extended expression.
                entries.extend((clause, "extends") for clause in clauses[:1])
                continue
            for clause in clauses:
                if clause.type == "extends_clause":
                    value = clause.child_by_field_name("value")
                    if value is not None:
                        entries.append((value, "extends"))
                elif clause.type == "implements_clause":
                    entries.extend((t, "implements") for t in clause.named_children)
        elif child.type == "extends_type_clause":
            entries.extend((t, "extends") for t in child.named_children)
    return entries


def _rust_supertraits(node, content):
    """(bound node, path) for each supertrait a Rust trait names: its bounds
    and the bounds of ``where Self: ...``, without lifetimes, ``?Sized`` or
    type arguments."""
    lists = [node.child_by_field_name("bounds")]
    for clause in node.named_children:
        if clause.type == "where_clause":
            lists.extend(
                p.child_by_field_name("bounds")
                for p in clause.named_children
                if p.type == "where_predicate"
                and (left := p.child_by_field_name("left")) is not None
                and _text(left, content) == "Self"
            )
    entries = []
    for bounds in lists:
        for bound in bounds.named_children if bounds is not None else ():
            if bound.type == "higher_ranked_trait_bound":
                bound = bound.child_by_field_name("type")
            path = None if bound is None else _rust_type_path(bound, content)
            if path is not None:
                entries.append((bound, path))
    return entries


def extract_supertypes(
    tree, content: bytes, repository_id: str, file: str, definitions, *, expander=None
) -> list[Supertype]:
    """Bases named by each class and interface declaration, as written.

    Python bases, TypeScript ``extends`` and JavaScript ``extends`` are
    ``extends``; TypeScript ``implements`` entries are ``implements``. Only
    plain or dotted names are recorded; type arguments are dropped. A Rust
    trait's supertraits (its bounds and ``where Self:`` bounds) are
    ``extends``, their paths joined by ``::``; an ``expander`` reads the
    items of item macros.
    """
    owners = {
        (d.line, d.column, d.end_line, d.end_column): d.id
        for d in definitions
        if d.file == file
        and d.kind in {"Class", "Interface", "Enum", "Record", "Trait"}
    }
    children = expander.children if expander else (lambda node: node.named_children)
    found, ordinals = [], {}
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in _TYPE_DECLARATIONS:
            owner = owners.get(
                (
                    node.start_point.row + 1,
                    node.start_point.column,
                    node.end_point.row + 1,
                    node.end_point.column,
                )
            )
            entries = (
                [(e, "extends", name) for e, name in _rust_supertraits(node, content)]
                if node.type == "trait_item"
                else [(e, kind, None) for e, kind in _heritage(node)]
            )
            for entry, kind, name in entries if owner else ():
                name = name or _base_name(entry, content)
                if name is None:
                    continue
                key = (owner, name, kind)
                ordinal = ordinals.get(key, 0)
                ordinals[key] = ordinal + 1
                found.append(
                    Supertype(
                        id=identifier(
                            repository_id, file, f"{owner}:{name}", kind, ordinal
                        ),
                        file=file,
                        owner_id=owner,
                        name=name,
                        kind=kind,
                        line=entry.start_point.row + 1,
                        column=entry.start_point.column,
                        end_line=entry.end_point.row + 1,
                        end_column=entry.end_point.column,
                    )
                )
        stack.extend(reversed(children(node)))
    return found


def _rust_type_path(node, content):
    """A Rust type written as a path, joined by ``::``, without references,
    pointers or type arguments; None for any other type (``dyn T``, ``[T]``,
    tuples, primitive types)."""
    while node is not None and node.type in {
        "reference_type",
        "pointer_type",
        "generic_type",
    }:
        node = node.child_by_field_name("type")
    if node is None:
        return None
    if node.type == "type_identifier":
        return _text(node, content).removeprefix("r#")
    if node.type != "scoped_type_identifier":
        return None
    path = node.child_by_field_name("path")
    name = node.child_by_field_name("name")
    prefix = [""] if path is None else _rust_call_path(path, content)
    if prefix is None or name is None:
        return None
    return "::".join(prefix + [_text(name, content).removeprefix("r#")])


def extract_impls(
    tree, content: bytes, repository_id: str, file: str, *, expander
) -> list[ImplBlock]:
    """Rust impl blocks whose type is a path, in source order, with the items
    pass-through macros hold (see RustExpander). A negative impl
    (``impl !Send for T``) implements nothing and is left out."""
    found, ordinals = [], {}
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(expander.children(node)))
        if node.type != "impl_item" or any(c.type == "!" for c in node.children):
            continue
        kind = _rust_type_path(node.child_by_field_name("type"), content)
        trait = node.child_by_field_name("trait")
        if trait is not None:
            trait = _rust_type_path(trait, content)
            if trait is None:
                continue
        if kind is None:
            continue
        parameters = node.child_by_field_name("type_parameters")
        generics = tuple(
            _text(name, content)
            for c in (parameters.named_children if parameters is not None else ())
            if c.type == "type_parameter"
            and (name := c.child_by_field_name("name")) is not None
        )
        key = (kind, trait)
        ordinal = ordinals.get(key, 0)
        ordinals[key] = ordinal + 1
        found.append(
            ImplBlock(
                id=identifier(
                    repository_id, file, f"{kind}:{trait or ''}", "impl", ordinal
                ),
                file=file,
                type=kind,
                trait=trait,
                generics=generics,
                line=node.start_point.row + 1,
                column=node.start_point.column,
                end_line=node.end_point.row + 1,
                end_column=node.end_point.column,
            )
        )
    return found


def extract_packages(
    tree, content: bytes, repository_id: str, file: str
) -> list[PackageClause]:
    """The package a Go or Java file declares: its first top-level declaration."""
    for node in tree.root_node.named_children:
        if node.type not in {"package_clause", "package_declaration"}:
            continue
        name = next(
            (
                c
                for c in node.named_children
                if c.type in {"package_identifier", "scoped_identifier", "identifier"}
            ),
            None,
        )
        text = _java_name(name, content) if name is not None else None
        variables = None
        if name is not None and name.type == "package_identifier":
            text = _text(name, content)
            declared = _go_file_variables(tree.root_node, content)
            variables = (
                tuple(
                    (
                        variable,
                        None
                        if entry is None
                        else _go_package_value_type(*entry, content),
                    )
                    for variable, entry in sorted(declared.items())
                )
                or None
            )
        if text is None:
            return []
        return [
            PackageClause(
                id=identifier(repository_id, file, text, "Package", 0),
                file=file,
                name=text,
                line=name.start_point.row + 1,
                column=name.start_point.column,
                end_line=name.end_point.row + 1,
                end_column=name.end_point.column,
                variables=variables,
            )
        ]
    return []


_GO_MOD_TOKEN = re.compile(rb'"(?:[^"\\\n]|\\.)*"|`[^`]*`|[()]|[^\s()"`]+')


def _go_mod_path(token: bytes):
    text = token.decode("utf-8")
    if text.startswith("`"):
        return text[1:-1]
    if text.startswith('"'):
        try:
            return json.loads(text)
        except ValueError:
            return None
    return text


def extract_go_module(
    content: bytes, repository_id: str, file: str
) -> list[PackageClause]:
    """The module path a go.mod ``module`` directive declares, or nothing.

    Reads the first ``module`` directive, in line or block form; ``//``
    comments are ignored. Other directives are not facts.
    """
    in_block = False
    for row, raw in enumerate(content.split(b"\n")):
        tokens = [
            (match.start(), match.group())
            for match in _GO_MOD_TOKEN.finditer(raw.split(b"//", 1)[0])
        ]
        if not tokens:
            continue
        if in_block:
            if tokens[0][1] == b")":
                return []
            token = tokens[0]
        elif tokens[0][1] != b"module":
            continue
        elif len(tokens) > 2 and tokens[1][1] == b"(":
            token = tokens[2]
        elif len(tokens) == 2 and tokens[1][1] == b"(":
            in_block = True
            continue
        elif len(tokens) == 2:
            token = tokens[1]
        else:
            return []
        column, text = token
        path = _go_mod_path(text)
        if not path or text in {b"(", b")"}:
            return []
        return [
            PackageClause(
                id=identifier(repository_id, file, path, "Module", 0),
                file=file,
                name=path,
                line=row + 1,
                column=column,
                end_line=row + 1,
                end_column=column + len(text),
                kind="module",
            )
        ]
    return []


# Cargo target tables whose `path` names a crate root file; `lib` is a table,
# the others arrays of tables.
_CARGO_TARGETS = ("lib", "bin", "test", "example", "bench")


def _cargo_header(lines, table, index):
    """Row and span of the index-th ``[table]`` or ``[[table]]`` header."""
    pattern = re.compile(
        rb"^\s*(\[\[\s*"
        + table.encode()
        + rb"\s*\]\]|\[\s*"
        + table.encode()
        + rb"\s*\])"
    )
    seen = 0
    for row, raw in enumerate(lines):
        match = pattern.match(raw)
        if match:
            if seen == index:
                return row, match.start(1), match.end(1)
            seen += 1
    return None


def _strip_jsonc(text):
    """JSON text of a JSON-with-comments file (tsconfig.json): comments and
    trailing commas outside strings removed."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _repository_path(directory, *parts):
    """A path joined below ``directory`` and normalized, ``.`` for the
    repository root; None when it is absolute or leaves the repository."""
    if any(part.startswith("/") or "\\" in part for part in parts):
        return None
    joined = posixpath.normpath(posixpath.join(directory or ".", *parts))
    if joined == ".." or joined.startswith("../"):
        return None
    return joined


def _script_fact(repository_id, file, kind, specifier, names, ordinal):
    return Import(
        id=identifier(repository_id, file, f"{kind}:{specifier}", "Import", ordinal),
        file=file,
        specifier=specifier,
        kind=kind,
        line=1,
        column=0,
        end_line=1,
        end_column=0,
        names=names,
    )


def extract_script_config(
    content: bytes, repository_id: str, file: str
) -> tuple[list[Import], bool]:
    """The module resolution facts of a ``tsconfig.json`` or
    ``jsconfig.json``, and whether it could be read.

    One ``script_config`` fact names the file. Its ``names`` hold
    ``inherited`` when the file ``extends`` another and its own options do
    not settle ``paths`` (no ``paths``, or ``paths`` without ``baseUrl``,
    which an extended file may set), and ``unreadable`` when it is not JSON
    with comments. Each ``compilerOptions.paths`` entry is a ``path_alias``
    fact: the pattern, and its targets joined below ``baseUrl`` (else the
    file's directory) as repository paths, ``.`` for the root. Targets that
    leave the repository are dropped. ``include``, ``exclude``,
    ``references`` and ``baseUrl`` lookups without ``paths`` are not read.
    """
    directory = posixpath.dirname(file)
    name = posixpath.basename(file)
    try:
        config = json.loads(_strip_jsonc(content.decode("utf-8")))
    except (ValueError, UnicodeDecodeError):
        config = None
    if not isinstance(config, dict):
        return [
            _script_fact(repository_id, file, "script_config", name, ("unreadable",), 0)
        ], False
    options = config.get("compilerOptions")
    options = options if isinstance(options, dict) else {}
    paths = options.get("paths")
    base = options.get("baseUrl")
    flags = ()
    if "extends" in config and (
        not isinstance(paths, dict) or not isinstance(base, str)
    ):
        flags = ("inherited",)
    facts = [_script_fact(repository_id, file, "script_config", name, flags, 0)]
    if not isinstance(paths, dict):
        return facts, True
    base = (
        _repository_path(directory, base) if isinstance(base, str) else directory or "."
    )
    if base is None:
        return facts, True
    for ordinal, (pattern, targets) in enumerate(paths.items()):
        if not pattern or not isinstance(targets, list) or pattern.count("*") > 1:
            continue
        joined = tuple(
            path
            for target in targets
            if isinstance(target, str) and target and target.count("*") <= 1
            for path in [_repository_path(base, target)]
            if path is not None
        )
        facts.append(
            _script_fact(repository_id, file, "path_alias", pattern, joined, ordinal)
        )
    return facts, True


# The package.json fields TypeScript reads for a directory, in its order.
_PACKAGE_ENTRY_FIELDS = ("typings", "types", "main")


def extract_package_entries(
    content: bytes, repository_id: str, file: str
) -> tuple[list[Import], bool]:
    """The entry files a ``package.json`` names for a directory import, and
    whether it could be read: one ``package_entry`` fact per ``typings``,
    ``types`` and ``main`` field, in that order, with the field as its name
    and the entry as a repository path. ``exports`` is not read: TypeScript
    applies it to package lookups, not to a path a ``paths`` alias names."""
    directory = posixpath.dirname(file)
    try:
        manifest = json.loads(content.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return [], False
    if not isinstance(manifest, dict):
        return [], False
    facts = []
    for ordinal, field in enumerate(_PACKAGE_ENTRY_FIELDS):
        entry = manifest.get(field)
        path = (
            _repository_path(directory, entry)
            if isinstance(entry, str) and entry
            else None
        )
        if path is not None:
            facts.append(
                _script_fact(
                    repository_id, file, "package_entry", path, (field,), ordinal
                )
            )
    return facts, True


def extract_cargo_manifest(
    content: bytes, repository_id: str, file: str
) -> list[Import] | None:
    """The crate roots a ``Cargo.toml`` package declares, or None if it is not
    valid TOML.

    The library is ``[lib]`` (``path`` defaults to ``src/lib.rs``, ``name`` to
    the package name with ``-`` as ``_``), kind ``crate_library``, even when
    the table is absent. Each ``[[bin]]``, ``[[test]]``, ``[[example]]`` and
    ``[[bench]]`` that gives a ``path`` is a ``crate_target``; targets Cargo
    discovers by layout are not written here. The specifier is the root file's
    path from the manifest's directory, ``names`` the package name and target
    kind, ``local_names`` the crate name. A manifest without ``[package]`` (a
    virtual workspace) declares no crates.
    """
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        import tomli as tomllib
    try:
        manifest = tomllib.loads(content.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None
    package = manifest.get("package")
    if not isinstance(package, dict) or not isinstance(package.get("name"), str):
        return []
    lines = content.split(b"\n")
    targets = []
    library = manifest.get("lib", {})
    if isinstance(library, dict):
        targets.append(("lib", 0, library, "src/lib.rs"))
    for kind in _CARGO_TARGETS[1:]:
        entries = manifest.get(kind, [])
        for index, entry in enumerate(entries if isinstance(entries, list) else []):
            if isinstance(entry, dict):
                targets.append((kind, index, entry, None))
    facts, ordinals = [], {}
    for kind, index, table, default in targets:
        path = table.get("path", default)
        name = table.get("name", package["name"] if kind == "lib" else None)
        if not isinstance(path, str) or not path or not isinstance(name, str):
            continue
        name = name.replace("-", "_")
        header = _cargo_header(lines, kind, index) or _cargo_header(lines, "package", 0)
        row, start, end = header or (0, 0, 0)
        specifier = path.replace("\\", "/")
        ordinal = ordinals.get(specifier, 0)
        ordinals[specifier] = ordinal + 1
        facts.append(
            Import(
                id=identifier(repository_id, file, specifier, "Import", ordinal),
                file=file,
                specifier=specifier,
                kind="crate_library" if kind == "lib" else "crate_target",
                line=row + 1,
                column=start,
                end_line=row + 1,
                end_column=end,
                names=(package["name"], kind),
                local_names=(name,),
            )
        )
    return facts


# Wrappers whose text belongs to the declaration they hold: decorators and
# the export keyword.
_SOURCE_WRAPPERS = {"decorated_definition", "export_statement", "template_declaration"}


# Statements whose keyword belongs to the one declaration they hold.
_SINGLE_DECLARATIONS = {
    "lexical_declaration",
    "variable_declaration",
    "type_declaration",
}
# A signature keeps at most this many lines and characters of the head.
_SIGNATURE_LINES = 5
_SIGNATURE_CHARACTERS = 400


def _declaration_body(node):
    """The block a declaration's head ends at: its ``body`` field, or that of
    the function a variable or field holds (``const f = () => {}``); None
    for a declaration with no body, whose whole text is its head."""
    body = node.child_by_field_name("body")
    if body is not None:
        return body
    value = node.child_by_field_name("value")
    if value is not None and value.child_by_field_name("body") is not None:
        return value.child_by_field_name("body")
    return None


def _end_before_comments(node):
    """Where a declaration ends, without the comments its node ends with."""
    children = node.children
    while children and children[-1].type == "comment":
        children = children[:-1]
    return children[-1].end_byte if children else node.end_byte


def _head_end(body):
    """Where a declaration's head ends: before its body, and before the
    comments the parser puts ahead of it (Python keeps a body's leading
    comments outside its block)."""
    before = body.prev_sibling
    while before is not None and before.type == "comment":
        before = before.prev_sibling
    return before.end_byte if before is not None else body.start_byte


def _signature(head, own=0):
    """A declaration's head as written, from its decorators or ``export`` to
    where its body starts, trailing space removed, bounded to
    ``_SIGNATURE_LINES`` lines and ``_SIGNATURE_CHARACTERS`` characters (a
    cut head ends with ``…``). ``own`` is where the declaration itself starts
    after its decorators: when those would push it past the bound, the first
    decorator is kept, the others become a ``…`` line, and the declaration
    follows, so a head always shows the name it declares."""
    text = head.rstrip()
    prefix = text[:own]
    if prefix.count("\n") >= 2 and (
        text.count("\n") >= _SIGNATURE_LINES or len(text) > _SIGNATURE_CHARACTERS
    ):
        first = prefix.split("\n", 1)[0].rstrip()
        text = first + "\n…\n" + text[own:]
    lines = text.split("\n")
    cut = "\n".join(lines[:_SIGNATURE_LINES])
    if len(cut) > _SIGNATURE_CHARACTERS:
        cut = cut[:_SIGNATURE_CHARACTERS]
    return cut if cut == text else cut.rstrip() + "…"


def _columns(line: bytes, column: int):
    prefix = line[:column].decode("utf-8")
    return {
        "utf-8": column,
        "utf-16": len(prefix.encode("utf-16-le")) // 2,
        "utf-32": len(prefix),
    }


def declaration_sources(
    tree,
    content: bytes,
    repository_id: str,
    file: str,
    *,
    expander: "RustExpander | None" = None,
    language: str | None = None,
) -> dict:
    """Each declaration's source text, its span and its name's position, by id.

    The text runs from the declaration's decorators or ``export`` keyword to its
    end. Name positions ``[line, column, end line, end column]`` are given with
    UTF-8, UTF-16 and UTF-32 code-unit columns (1-based lines), so clients and
    indexes using any encoding can find them.
    """
    nodes = {}
    if language == "c":
        extract_c(tree, content, repository_id, file, nodes=nodes)
    elif language == "cpp":
        extract_cpp(tree, content, repository_id, file, nodes=nodes)
    elif language == "ruby":
        extract_ruby(tree, content, repository_id, file, nodes=nodes)
    elif language == "php":
        extract_php(tree, content, repository_id, file, nodes=nodes)
    elif language == "csharp":
        extract_csharp(tree, content, repository_id, file, nodes=nodes)
    else:
        extract(tree, content, repository_id, file, nodes=nodes, expander=expander)
    return sources_of_declarations(nodes, content)


def sources_of_declarations(nodes: dict, content: bytes, held=None) -> dict:
    """``declaration_sources`` for the declarations an extractor recorded
    in ``nodes`` (id -> (node, name)) while reading ``content``. ``held``
    ({function node id: _value_sources}) keeps what call-site extraction
    already found in the same tree."""
    lines = content.split(b"\n")
    sources = {}
    for definition_id, (node, name) in nodes.items():
        body = _declaration_body(node)
        # Without a body the head ends at the declaration's last part; a line
        # comment after it (``type R = [A, B] // ...``) is not part of it.
        end = _end_before_comments(node)
        declared = node.start_byte
        declared_node = node
        while node.parent is not None and node.parent.type in _SOURCE_WRAPPERS:
            node = node.parent
        text = content[node.start_byte : node.end_byte].decode("utf-8")
        # The head includes TypeScript's ``declare`` and the keyword of a
        # statement that declares only this (``const f = ...``, Go's
        # ``type R struct``); comments in the statement are not declarations.
        start = node
        while start.parent is not None and (
            start.parent.type in _SOURCE_WRAPPERS
            or start.parent.type == "ambient_declaration"
            or (
                start.parent.type in _SINGLE_DECLARATIONS
                and sum(c.type != "comment" for c in start.parent.named_children) == 1
            )
        ):
            start = start.parent
        start_byte = start.start_byte
        head = content[
            start_byte : _head_end(body) if body is not None else end
        ].decode("utf-8")
        start = _columns(lines[name.start_point.row], name.start_point.column)
        end = _columns(lines[name.end_point.row], name.end_point.column)
        function = declared_node
        if function.type not in _FUNCTION_NODES:
            function = function.child_by_field_name("value")
        used = parts = returned = stores = stored = copies = None
        if function is not None and function.type in _FUNCTION_NODES:
            if held is not None and function.id in held:
                values = held[function.id]
            else:
                values = _value_sources(function, content)
                if held is not None:
                    held[function.id] = values
            used, parts = _parameter_line_kinds(function, content, values)
            returned = _return_sources(function, content, values)
            stores = _field_store_lines(function, content, values)
            stored = _field_store_sources(function, content, values)
            copies = _member_copies(function, content)
        sources[definition_id] = {
            **({"parameter_lines": used} if used else {}),
            **({"parameter_part_lines": parts} if parts else {}),
            **({"return_sources": returned} if returned else {}),
            **({"field_store_lines": stores} if stores else {}),
            **({"field_store_sources": stored} if stored else {}),
            **({"member_copies": copies} if copies else {}),
            # Where the declaration starts after its decorators, in characters.
            "signature": _signature(
                head,
                len(content[start_byte:declared].decode("utf-8")),
            ),
            "source_code": text,
            "source_sha256": sha256(text.encode()).hexdigest(),
            "source_start_line": node.start_point.row + 1,
            "source_start_column": node.start_point.column,
            "source_end_line": node.end_point.row + 1,
            "source_end_column": node.end_point.column,
            **{
                "name_range_" + encoding.replace("-", ""): [
                    name.start_point.row + 1,
                    start[encoding],
                    name.end_point.row + 1,
                    end[encoding],
                ]
                for encoding in ("utf-8", "utf-16", "utf-32")
            },
        }
    return sources
