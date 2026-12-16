"""The types a function's signature names, from compiler-backed SCIP references.

A function or method's signature is its declaration up to its body: the
parameters with their annotations and defaults, the result type, type
parameters and, for a function assigned to a variable, the variable's
annotation. The parser gives that span (the tree-sitter node of the
declaration, up to its ``body``; all of it for a signature without a body).
Every SCIP reference an index records inside the span is read back to the
parsed declaration its symbol is defined at (``deepthought.analysis.tools.scip.calls``),
and the declarations that are types (classes, interfaces, structs, type
aliases, enums) are the types the signature names. A function's own name
and its parameters are definitions, not references, and are skipped.

Each fact also says the part of the signature that names the type
(``roles``): ``returns`` inside the result type (the grammar's ``result``
or ``return_type`` field), ``receiver`` inside a Go method's receiver, and
``takes`` anywhere else (parameters, their defaults, type parameters, a
variable's annotation). A type named in several parts has every role.

Only files an index covers are read; a type declared outside the
repository (a library's) has no parsed declaration and is not reported.
"""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .calls import _IndexView, _Lines, _declaration, _key, _to_utf8
from deepthought.analysis.tools.tree_sitter.syntax import (
    LANGUAGES,
    make_parser,
    parse_source,
    script_source,
)

# Declarations whose signatures are read, and the ones that are types.
FUNCTION_KINDS = frozenset({"Function", "Method", "Constructor"})
TYPE_KINDS = frozenset(
    {
        "Class",
        "Interface",
        "Struct",
        "Type",
        "TypeAlias",
        "Enum",
        "Record",
        "Trait",
        "Union",
    }
)
# The SCIP role bit of a definition occurrence.
_DEFINITION = 1
# Grammar fields of a signature that are not what the declaration takes.
_PART_FIELDS = (
    ("result", "returns"),
    ("return_type", "returns"),
    ("receiver", "receiver"),
)


@dataclass(frozen=True)
class SignatureType:
    """A type a declaration's signature names, at its first reference."""

    definition_id: str
    type_id: str
    line: int
    column: int  # UTF-8 bytes
    roles: tuple = ("takes",)  # sorted: receiver, returns, takes


def _language(file):
    for language, (suffixes, _, _) in LANGUAGES.items():
        if file.endswith(suffixes):
            return language
    return None


def signature_spans(root, file, definitions):
    """{definition id: (start, end, parts)}: the signature of each
    function-like definition of ``file`` up to its body, as (1-based line,
    UTF-8 byte column) points, and ``parts``, the (role, start, end) of its
    result type and receiver (``_PART_FIELDS``)."""
    language = _language(file)
    wanted = wanted_signatures(definitions)
    if language is None or not wanted:
        return {}
    try:
        content = (Path(root) / file).read_bytes()
    except OSError:
        return {}
    # A Vue component is read as its script blocks.
    suffix, content = script_source(file, content)
    tree = parse_source(_parser(language, suffix), language, suffix, content)
    return spans_in_tree(tree.root_node, wanted)


def wanted_signatures(definitions):
    """The function-like definitions signature_spans finds, by start."""
    return {(d.line, d.column): d for d in definitions if d.kind in FUNCTION_KINDS}


def signature_key(wanted):
    """What signature spans found for ``wanted`` (wanted_signatures) depend
    on besides the file's tree."""
    return tuple(
        (d.id, d.line, d.column, d.end_line, d.end_column) for d in wanted.values()
    )


def spans_in_tree(root_node, wanted):
    """signature_spans of the definitions ``wanted`` in a parsed tree."""
    spans = {}
    for found in wanted.values():
        start = (found.line - 1, found.column)
        end = (found.end_line - 1, found.end_column)
        # The innermost named node with the declaration's span: a function
        # that is a block's only statement shares the block's span.
        node = root_node.named_descendant_for_point_range(start, end)
        if node is None or (node.start_point, node.end_point) != (start, end):
            # The lookup can stop at a node that holds the span with more
            # around it: walk the tree as a whole for that file.
            return _walked_spans(root_node, wanted)
        spans[found.id] = _span(node)
    return spans


def _walked_spans(root_node, wanted):
    spans = {}
    stack = [root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        found = wanted.get((node.start_point.row + 1, node.start_point.column))
        if found is None:
            continue
        if (node.end_point.row + 1, node.end_point.column) != (
            found.end_line,
            found.end_column,
        ):
            continue
        # A node's children are visited after it, so the innermost node
        # with the declaration's span wins.
        spans[found.id] = _span(node)
    return spans


_PARSERS = {}


def _parser(language, suffix):
    if (language, suffix) not in _PARSERS:
        _PARSERS[(language, suffix)] = make_parser(language, suffix)
    return _PARSERS[(language, suffix)]


def _span(node):
    """(start, end, parts) of the signature a declaration's node holds."""
    holder = node
    if node.type == "variable_declarator":
        holder = node.child_by_field_name("value") or node
    body = holder.child_by_field_name("body")
    end = body.start_point if body is not None else node.end_point
    parts = tuple(
        (
            role,
            (part.start_point.row + 1, part.start_point.column),
            (part.end_point.row + 1, part.end_point.column),
        )
        for field, role in _PART_FIELDS
        if (part := holder.child_by_field_name(field)) is not None
    )
    return (
        (node.start_point.row + 1, node.start_point.column),
        (end.row + 1, end.column),
        parts,
    )


def signature_types(result, indexes, root, read=None):
    """The ``SignatureType`` facts of ``result``'s definitions in the files
    ``indexes`` (pairs of an ingested SCIP index and its receipt digest, as
    ``bind_calls`` takes them) cover, sorted. ``read``: {file:
    (signature_key, spans)} the analysis found from the same bytes
    (analyze_repository's ``signatures``); a file's spans are taken from it
    while its definitions give the same key."""
    read = {} if read is None else read
    if not indexes:
        return []
    root = Path(root)
    lines = _Lines(root)
    in_file = defaultdict(list)
    for d in result.definitions:
        in_file[d.file].append(d)
    covering, shared_by_indexer = {}, {}
    for index, receipt in indexes:
        tool = next(
            (f"{n}@{v}" for n, v in index.analyzer_versions if n.startswith("scip-")),
            "scip",
        )
        view = _IndexView(index, tool, receipt)
        shared = shared_by_indexer.setdefault(tool.split("@", 1)[0], defaultdict(list))
        for key, found in view.definitions.items():
            shared[key].extend(found)
        view.definitions = shared
        for coverage in index.coverage:
            covering.setdefault(coverage.file, view)
    references = defaultdict(list)
    for view in {id(v): v for v in covering.values()}.values():
        for (file, _, _), found in view.references.items():
            if covering.get(file) is view:
                references[file].extend(found)
    facts, roles = {}, defaultdict(set)
    for file in sorted(references):
        view = covering[file]
        known = read.get(file)
        if known is not None and known[0] == signature_key(
            wanted_signatures(in_file[file])
        ):
            spans = known[1]
        else:
            spans = signature_spans(root, file, in_file[file])
        if not spans:
            continue
        ordered = sorted(spans.items(), key=lambda item: item[1])
        for reference in references[file]:
            if reference.symbol_roles & _DEFINITION:
                continue
            text = lines.get(file, reference.line)
            point = (
                reference.line,
                _to_utf8(text, reference.column, view.encoding(reference)),
            )
            # The innermost signature holding it: a nested function's
            # signature lies inside its parent's body, never its signature.
            holders = [
                definition_id
                for definition_id, (start, end, _) in ordered
                if start <= point < end
            ]
            if not holders:
                continue
            owner = holders[-1]
            role = next(
                (r for r, start, end in spans[owner][2] if start <= point < end),
                "takes",
            )
            for scip in view.definitions.get(_key(file, reference.native_id), ()):
                parsed = _declaration(scip, view, lines, in_file)
                if parsed is None or parsed.kind not in TYPE_KINDS:
                    continue
                key = (owner, parsed.id)
                roles[key].add(role)
                if key not in facts or point < (facts[key].line, facts[key].column):
                    facts[key] = SignatureType(owner, parsed.id, *point)
    return sorted(
        (
            SignatureType(
                f.definition_id, f.type_id, f.line, f.column, tuple(sorted(roles[k]))
            )
            for k, f in facts.items()
        ),
        key=lambda f: (f.definition_id, f.type_id),
    )
