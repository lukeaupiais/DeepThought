"""Names of stored data given as text, followed to where a library takes
them.

Libraries let code name a table or an entity as text: TypeORM's
``getRepository('Order')``, xorm's and GORM's ``Table("repository")``,
Django's ``apps.get_model("app", "Model")``. Projects wrap these in their
own helpers (``IsTableNotEmpty(name)``, ``connection.getRepository(ctx,
name)``), so the text is written at the helper's callers, not where the
library reads it.

``name_texts`` finds those texts. A library input is a position of a
library function (``library``, from the symbols an index resolves at the
call) or of a declared function (``declared``) that takes a name. A
parameter of the project's own function takes a name too when its value
reaches such an input in its body (``CallSite.value_from``), followed to a
fixpoint, every call resolved through the indexes. A string literal given
at such a position is a name text.

Each input carries what the code does with the named data there: the
kinds (``READS``, ``WRITES``) of the methods called on the library call's
result (``family.chain``), or ``result`` when the call's value is handed
back (a helper returning the repository it fetched), which its callers'
own chains then decide.
"""

from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Family:
    """A library's name inputs: ``positions(symbols)`` gives the argument
    positions that take a name at a call resolved to ``symbols`` (empty for
    another call), and ``chain(language, content, call, file=, resolve=)``
    the kinds of the methods called on the result of ``call``: empty when
    none is. ``resolve(file, node)`` gives [(file, function node)] of the
    project's functions a callee written at ``node`` is, for a chain that
    follows the result into them. ``markers``: byte strings one of which a
    source file holds when it can use the library."""

    name: str
    positions: object
    chain: object
    markers: tuple = ()


@dataclass(frozen=True)
class NameText:
    """A name given as text: ``text`` at the call ``node`` (its callee
    written at ``line``, ``column``) in ``caller_id``, with what the code
    does with the named data (``kinds``) for ``family``."""

    file: str
    caller_id: str | None
    text: str
    family: str
    kinds: frozenset
    node: object
    line: int
    column: int


def _string(language, node, content):
    from .tables import _go_string, _script_string, _string as _python

    if node is None:
        return None
    if language == "go":
        text = _go_string(node, content)
        if text is None or node.type not in (
            "interpreted_string_literal",
            "raw_string_literal",
        ):
            return None
        return text
    if language == "python":
        return _python(node, content)
    return _script_string(node, content)


_CALLS = {"call_expression", "call"}
# Function declarations a callee resolves to (Go).
_FUNCTIONS = {"function_declaration", "method_declaration"}


def call_at(tree, line, column):
    """The call whose callee is written at ``line`` and UTF-8 byte
    ``column``."""
    point = (line - 1, column)
    node = tree.root_node.descendant_for_point_range(point, point)
    while node is not None and node.type not in _CALLS:
        node = node.parent
    if node is None:
        return None
    function = node.child_by_field_name("function")
    if function is None or not (function.start_point <= point <= function.end_point):
        return None
    return node


def call_arguments(node):
    """The arguments of a call node, by position (not keyword ones)."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return []
    return [
        a
        for a in arguments.named_children
        if a.type
        not in ("comment", "type_arguments", "keyword_argument", "spread_element")
    ]


def name_texts(result, references, trees, families, declared=None):
    """(texts, counts): the NameTexts of ``result``'s call sites.

    ``trees`` maps a file to (language, content, tree); ``families`` are
    the libraries' Families; ``declared`` maps (file, symbol) of a
    declaration to {family name: positions} of its parameters that take a
    name (with ``result`` kinds)."""
    definitions = {d.id: d for d in result.definitions}
    by_file = defaultdict(list)
    for d in result.definitions:
        by_file[d.file].append(d)

    def key(definition_id):
        d = definitions.get(definition_id)
        return None if d is None else (d.file, d.symbol)

    def at(file, line, column):
        best = None
        for d in by_file.get(file, ()):
            if (d.line, d.column) <= (line, column) <= (d.end_line, d.end_column):
                size = (d.end_line - d.line, d.end_column - d.column)
                if best is None or size < best[0]:
                    best = (size, d)
        return None if best is None else best[1]

    # inputs[(file, symbol)][position] = {(family, kind)}
    inputs = defaultdict(lambda: defaultdict(set))
    for owner, found in (declared or {}).items():
        for family, positions in found.items():
            for position in positions:
                inputs[owner][position].add((family, "result"))
    counts = {"declared_inputs": sum(len(v) for v in inputs.values())}
    by_name = {f.name: f for f in families}
    sites, nodes = [], {}
    for site in result.call_sites:
        entry = trees.get(site.file)
        if entry is None or site.callee_at is None:
            continue
        line, column = site.callee_at
        called = references.symbols(site.file, line, column)
        if called is None:
            continue
        library = {}
        for family in families:
            positions = family.positions(called)
            if positions:
                library[family.name] = set(positions)
        callees = set()
        for place in references.definition_places(site.file, line, column) or ():
            found = at(*place)
            if found is not None:
                callees.add((found.file, found.symbol))
        if not library and not callees:
            continue
        sites.append((site, library, callees))

    def node_of(site):
        if site.id not in nodes:
            language, content, tree = trees[site.file]
            nodes[site.id] = call_at(tree, *site.callee_at)
        return nodes[site.id]

    functions = {}

    def resolve(file, node):
        """[(file, function node)] of the project's functions that the
        callee written at ``node`` in ``file`` is."""
        place = (file, node.start_point[0] + 1, node.start_point[1])
        if place not in functions:
            found = []
            for where in references.definition_places(*place[:3]) or ():
                entry = trees.get(where[0])
                if entry is None:
                    continue
                point = (where[1] - 1, where[2])
                definition = entry[2].root_node.descendant_for_point_range(point, point)
                while definition is not None and definition.type not in _FUNCTIONS:
                    definition = definition.parent
                if definition is not None:
                    found.append((where[0], definition))
            functions[place] = found
        return functions[place]

    def chained(site, family):
        language, content, _ = trees[site.file]
        node = node_of(site)
        if node is None:
            return set()
        return set(
            by_name[family].chain(
                language, content, node, file=site.file, resolve=resolve
            )
        )

    def kinds_at(site, library, callees):
        """{position: {(family, kind)}} the call's arguments feed."""
        found = defaultdict(set)
        for family, positions in library.items():
            kinds = chained(site, family) or {"result"}
            for position in positions:
                found[position] |= {(family, k) for k in kinds}
        for callee in callees:
            for position, kinds in inputs.get(callee, {}).items():
                for family, kind in kinds:
                    if kind == "result":
                        # The helper hands the library's result back: what
                        # this call's own chain does with it decides.
                        found[position] |= {
                            (family, k) for k in chained(site, family) or {"result"}
                        }
                    else:
                        found[position].add((family, kind))
        return found

    changed = True
    while changed:
        changed = False
        for site, library, callees in sites:
            caller = key(site.caller_id) if site.caller_id else None
            if caller is None or not site.value_from:
                continue
            fed = kinds_at(site, library, callees)
            if not fed:
                continue
            for entry in site.value_from:
                position, _, tokens = entry.partition(":")
                if not position.isdigit() or int(position) not in fed:
                    continue
                kinds = fed[int(position)]
                # A result the caller does not hand back is used where it is
                # held: unknown, both.
                if (
                    any(k == "result" for _, k in kinds)
                    and site.result_use != "returned"
                ):
                    kinds = {
                        (f, k)
                        for f, kind in kinds
                        for k in (("READS", "WRITES") if kind == "result" else (kind,))
                    }
                for token in tokens.split(","):
                    if token[:1] == "p" and token[1:].isdigit():
                        held = inputs[caller][int(token[1:])]
                        if not kinds <= held:
                            held |= kinds
                            changed = True
    texts = []
    for site, library, callees in sites:
        fed = kinds_at(site, library, callees)
        if not fed:
            continue
        node = node_of(site)
        if node is None:
            continue
        language, content, _ = trees[site.file]
        items = call_arguments(node)
        for position, kinds in sorted(fed.items()):
            if position >= len(items):
                continue
            text = _string(language, items[position], content)
            if not text:
                continue
            for family in sorted({f for f, _ in kinds}):
                found = frozenset(k for f, k in kinds if f == family)
                if "result" in found:
                    # Held, not chained: unknown use, both.
                    found = (found - {"result"}) | {"READS", "WRITES"}
                texts.append(
                    NameText(
                        site.file,
                        site.caller_id,
                        text,
                        family,
                        found,
                        node,
                        *site.callee_at,
                    )
                )
    counts["inputs"] = sum(len(v) for v in inputs.values())
    counts["texts"] = len(texts)
    return texts, counts
