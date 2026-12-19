"""Bind compiler-backed SCIP references to the call sites the parser records.

A call site in a file an index covers takes its target from that index: the
SCIP reference at the start of the callee's last name (``CallSite.callee_at``)
names a symbol, and the symbol's SCIP definition is read back to the parsed
declaration whose name starts there. Call sites in files no index covers keep
the parser's name-binding rules
(``deepthought.analysis.tools.tree_sitter.calls``), which also run in shadow
over covered files so that the two can be compared.

Where scip-python 0.6.8 is known to be wrong (a name re-exported through a star
import gets another name's symbol; a method named like a builtin is recorded as
the builtin; same-named functions nested in different methods of one class
share one symbol, so a call to one has several targets) or records no
occurrence (code it treats as unreachable), the Python call is answered by
pinned pyright's go-to-definition (``pyright_calls``), never by the parser.
"""

import ast
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
import re
import weakref

from deepthought.analysis.tools.tree_sitter.calls import (
    CALL_IMPORTED_NAME,
    CALL_MODULE_ATTRIBUTE,
    CALL_TS_COMPILER_EXPORT,
    CALL_TS_DECLARATION_FILE,
    CallResolution,
    resolve_calls,
)
from deepthought.analysis.tools.tree_sitter.inheritance import resolve_supertypes
from deepthought.core.models import AnalysisResult

SCIP_CALL_OCCURRENCE = "scip.call-occurrence"
SCIP_CALL_CONSTRUCTOR = "scip.call-constructor"
SCIP_CALL_OVERLOAD_IMPLEMENTATION = "scip.call-overload-implementation"
SCIP_CALL_LOCAL_SYMBOL = "scip.call-local-symbol"
SCIP_CALL_WRAPPED = "scip.call-wrapped-function"

# Why a call site in a covered file has no target.
NO_OCCURRENCE = "scip_no_occurrence"
EXTERNAL = "scip_external"
NOT_DECLARATION = "scip_target_not_declaration"
# A Go call of a predeclared function or type (``len``, ``append``,
# ``string(b)``), of the predeclared ``error`` interface's ``Error``
# method, or of the compiler-implemented ``unsafe`` package
# (``unsafe.Pointer(p)``, ``unsafe.Slice``): the universe scope has no package, so scip-go records no
# occurrence there. A declaration of the same name in the package or a
# function would have one, so a written name with none is the builtin.
GO_BUILTIN = "go_builtin"
# No occurrence in a file whose indexer ran without some of the project's
# dependencies (``indexers.DEPENDENCIES_UNAVAILABLE``): the indexer could not
# type the expression, so where the call goes is not known.
DEPENDENCIES_UNAVAILABLE = "scip_dependencies_unavailable"
# No occurrence at a Go call ``pkg.Name`` whose ``pkg`` the index names as a
# package: the indexer could not load that package's types.
PACKAGE_NOT_LOADED = "scip_package_not_loaded"
_GO_PREDECLARED = frozenset(
    {
        # functions
        "append", "cap", "clear", "close", "complex", "copy", "delete",
        "imag", "len", "make", "max", "min", "new", "panic", "print",
        "println", "real", "recover",
        # types, called as conversions
        "any", "bool", "byte", "complex64", "complex128", "error", "float32",
        "float64", "int", "int8", "int16", "int32", "int64", "rune",
        "string", "uint", "uint8", "uint16", "uint32", "uint64", "uintptr",
    }
)  # fmt: skip
SUSPECT = "scip_suspect_target"
# A Python call pyright answered: linked to the declaration it names.
PYRIGHT_CALL_DEFINITION = "pyright.call-definition"
PYRIGHT_CALL_ALIAS = "pyright.call-alias"
PYRIGHT_CALL_CLASS_PARAMETER = "pyright.call-class-parameter"
# Local aliases followed (``f = obj.m``, ``g = f``) before a call is left as
# the index's local.
_ALIAS_HOPS = 3
PYRIGHT_NO_DEFINITION = "pyright_no_definition"
PYRIGHT_EXTERNAL = "pyright_external"
PYRIGHT_NOT_DECLARATION = "pyright_target_not_declaration"

# Calls bound through an import as the TypeScript compiler resolves it and says
# what the module exports
# (``deepthought.analysis.adapters.languages.typescript.modules``).
_COMPILER_IMPORT_RULES = frozenset(
    {
        CALL_IMPORTED_NAME,
        CALL_MODULE_ATTRIBUTE,
        CALL_TS_COMPILER_EXPORT,
        CALL_TS_DECLARATION_FILE,
    }
)
_SCRIPT_LANGUAGES = frozenset({"javascript", "typescript"})

# The columns an indexer writes when its documents leave the encoding
# unspecified: scip-python counts UTF-16 code units, as the language server
# protocol does, and scip-go counts bytes (both checked on lines with
# non-ASCII text before a name).
_UNSPECIFIED = {"scip-python": "utf-16", "scip-typescript": "utf-16"}

# Constructors by language: what `new C()` or `C()` runs.
_CONSTRUCTORS = {"constructor", "__init__"}


@dataclass(frozen=True)
class Disagreement:
    """A covered call site whose SCIP target and parser target differ."""

    file: str
    line: int
    callee: str
    scip_target: tuple[str, int] | None
    parser_target: tuple[str, int] | None
    reason: str
    rule: str

    def row(self) -> str:
        """The site as a tab-separated line: file, line, callee, SCIP target
        file and line, parser target file and line ("-" and 0 when there is
        none), reason and rule."""
        scip = self.scip_target or ("-", 0)
        parser = self.parser_target or ("-", 0)
        return "\t".join(
            str(v)
            for v in (
                self.file,
                self.line,
                self.callee,
                *scip,
                *parser,
                self.reason,
                self.rule,
            )
        )


@dataclass(frozen=True)
class CallBinding:
    """Every call site's resolution, in identity order, and for each one an
    index decided, the producing indexer (``name@version``) and the digest of
    the receipt it came with."""

    resolutions: tuple[CallResolution, ...]
    producers: dict
    disagreements: tuple[Disagreement, ...]
    # Calls in covered files whose index target was suspect, so the
    # parser's link was kept (JavaScript, TypeScript and Go; pyright answers
    # Python ones).
    parser_kept: frozenset = frozenset()
    # JavaScript and TypeScript calls in covered files that the index calls
    # external, or binds to a local it does not follow, while the TypeScript
    # compiler binds them in the workspace.
    compiler_kept: frozenset = frozenset()

    def resolver(self, call_id) -> str:
        """Who decided a call: ``scip`` (the index), ``pyright`` (a Python
        call the index named wrongly or recorded no occurrence for),
        ``scip_suspect_parser`` (a covered call whose parser link was kept),
        ``typescript`` (a covered call the compiler binds) or
        ``tree-sitter`` (a file no index covers)."""
        producer = self.producers.get(call_id)
        if producer is not None:
            return "pyright" if producer[0].startswith("pyright@") else "scip"
        if call_id in self.parser_kept:
            return "scip_suspect_parser"
        if call_id in self.compiler_kept:
            return "typescript"
        return "tree-sitter"


def bind_calls(
    result: AnalysisResult,
    indexes,
    root: str | Path,
    python_definitions=None,
) -> CallBinding:
    """Resolve ``result``'s call sites from ``indexes``: pairs of an ingested
    SCIP index (``deepthought.ingest_scip``, with the same file paths) and its
    receipt digest. ``root`` holds the sources both were made from, which the
    binder reads to convert columns and to read declared names.

    A Python call whose index target is suspect, or that the index records
    no occurrence for, is answered by ``python_definitions`` (a running
    ``pyright_calls.PyrightDefinitions`` over ``root``), which is required
    when there is such a call."""
    parsed = resolve_calls(result)
    if not indexes:
        return CallBinding(tuple(parsed), {}, ())
    root = Path(root)
    by_call = {r.call_id: r for r in parsed}
    sites = {s.id: s for s in result.call_sites}
    definitions = {d.id: d for d in result.definitions}
    in_file = defaultdict(list)
    for d in result.definitions:
        in_file[d.file].append(d)
    by_symbol = defaultdict(list)
    for d in result.definitions:
        by_symbol[(d.file, d.symbol)].append(d)
    lines = _Lines(root)
    covering, definitions_by_indexer = {}, {}
    for index, receipt in indexes:
        tool = next(
            (f"{n}@{v}" for n, v in index.analyzer_versions if n.startswith("scip-")),
            "scip",
        )
        view = _IndexView(index, tool, receipt)
        # Indexes of one indexer (a second pass, one per Go module) name
        # their global symbols by package, so a symbol one defines is the
        # one another references; local symbols stay keyed by document.
        shared = definitions_by_indexer.setdefault(
            tool.split("@", 1)[0], SharedDefinitions(root)
        )
        for key, found in view.definitions.items():
            shared[key].extend(found)
        view.definitions = shared
        for coverage in index.coverage:
            covering.setdefault(coverage.file, view)
    # The packages each indexer's indexes define, as (scheme, manager,
    # name): a call into a package of none of them leaves the workspace.
    defined = {
        tool: {tuple(key[0].split(" ", 3)[:3]) for key in shared if len(key) == 1}
        for tool, shared in definitions_by_indexer.items()
    }
    for view in set(covering.values()):
        view.defined_packages = defined.get(view.tool.split("@", 1)[0], set())
    bases = _Bases(result, definitions)
    languages = {c.file: c.language for c in result.coverage}
    resolutions, producers, disagreements, kept = [], {}, [], set()
    compiler_kept = set()
    wrappers = _parameter_callers(result.call_sites, covering, lines, in_file)
    bound_by_index = {
        resolution.call_id: _bind(
            sites[resolution.call_id],
            covering[sites[resolution.call_id].file],
            lines,
            in_file,
            by_symbol,
            wrappers,
            covering,
        )
        for resolution in parsed
        if sites[resolution.call_id].file in covering
    }
    ask_ahead = getattr(python_definitions, "ask_ahead", None)
    if ask_ahead is not None:
        # The Python calls pyright binds below, asked about all at once.
        ask_ahead(
            _pyright_position(sites[call], lines)
            for call, bound in bound_by_index.items()
            if bound.reason in {SUSPECT, NO_OCCURRENCE, NOT_DECLARATION}
            and sites[call].file.endswith((".py", ".pyi"))
            and sites[call].callee_at is not None
        )
    for resolution in parsed:
        site = sites[resolution.call_id]
        view = covering.get(site.file)
        if view is None:
            resolutions.append(resolution)
            continue
        bound = bound_by_index[site.id]
        if (
            bound.status != "linked"
            and bound.reason == EXTERNAL
            and (_self_declares(site, bases, by_symbol, definitions))
        ):
            bound = CallResolution(site.id, "unresolved", reason=SUSPECT)
        elif bound.status == "linked" and _renamed(
            site, definitions[bound.target_id], result
        ):
            bound = CallResolution(site.id, "unresolved", reason=SUSPECT)
        elif bound.status == "ambiguous" and site.file.endswith((".py", ".pyi")):
            # scip-python names a function nested in a method by the class
            # alone (``C#inner().``), so same-named nested functions of one
            # class share a symbol.
            bound = CallResolution(site.id, "unresolved", reason=SUSPECT)
        chosen = bound
        parser = by_call[site.id]
        if bound.reason in {SUSPECT, NO_OCCURRENCE, NOT_DECLARATION} and (
            site.file.endswith((".py", ".pyi"))
        ):
            if python_definitions is None:
                raise ValueError("binding Python calls requires pyright")
            bound = chosen = _bind_pyright(
                site, python_definitions, lines, in_file, by_symbol
            )
            producers[site.id] = (python_definitions.tool, view.receipt)
        elif bound.reason == SUSPECT and parser.status == "linked":
            # A target the index may have wrong: the parser's stands.
            chosen = parser
            kept.add(site.id)
        elif (
            bound.reason in {EXTERNAL, NOT_DECLARATION}
            and parser.rule_id in _COMPILER_IMPORT_RULES
            and languages.get(site.file) in _SCRIPT_LANGUAGES
        ):
            # The index names a symbol it does not define, such as a
            # package importing itself by name, which scip-typescript leaves
            # to node_modules; the TypeScript compiler resolves that import
            # to a workspace file and binds the call there. Or the index
            # names a local it does not follow, such as a name destructured
            # from require(), which scip-typescript records as a variable of
            # its own and the compiler as an alias of the module's export.
            chosen = parser
            compiler_kept.add(site.id)
        else:
            producers[site.id] = (view.tool, view.receipt)
        resolutions.append(chosen)
        disagreement = _compare(site, bound, by_call[site.id], definitions)
        if disagreement is not None:
            disagreements.append(disagreement)
    return CallBinding(
        tuple(resolutions),
        producers,
        tuple(disagreements),
        frozenset(kept),
        frozenset(compiler_kept),
    )


def _bind_pyright(site, pyright, lines, in_file, by_symbol) -> CallResolution:
    """A Python call bound by where pyright says its callee is defined."""
    if site.callee_at is None:
        return CallResolution(site.id, "unresolved", reason=PYRIGHT_NO_DEFINITION)
    places = pyright.definitions(*_pyright_position(site, lines))
    rule = PYRIGHT_CALL_DEFINITION
    for _ in range(_ALIAS_HOPS):
        targets, external = _pyright_targets(places, lines, in_file)
        if targets or len(places) != 1 or places[0][0] is None:
            break
        # One definition that is no declaration: a local. Pyright gives a
        # local's own assignment, so a call through an alias (``get =
        # console.get_style``; ``S = Segment``) asks again at the value, and
        # a classmethod's ``cls``, which pyright types as the class itself
        # without a place, is that class.
        (file, target_line, target_column) = places[0]
        found = _python_local(lines, file, target_line, target_column)
        if found is None:
            break
        kind, (value_line, value_column) = found
        if kind == "class":
            places = [(file, value_line, value_column)]
            rule = PYRIGHT_CALL_CLASS_PARAMETER
            continue
        value_text = lines.get(file, value_line)
        places = pyright.definitions(
            file, value_line, _to_index(value_text, value_column, "utf-16")
        )
        rule = PYRIGHT_CALL_ALIAS
    if not targets:
        return CallResolution(
            site.id,
            "unresolved",
            reason=PYRIGHT_EXTERNAL
            if external
            else PYRIGHT_NOT_DECLARATION
            if places
            else PYRIGHT_NO_DEFINITION,
        )
    chosen = _choose(site, list(targets.values()), False, by_symbol)
    if chosen.rule_id == SCIP_CALL_OCCURRENCE:
        return replace(chosen, rule_id=rule)
    return chosen


def _pyright_position(site, lines):
    """(file, line, UTF-16 column) pyright is asked about for the call's
    callee."""
    line, column = site.callee_at
    return site.file, line, _to_index(lines.get(site.file, line), column, "utf-16")


def _pyright_targets(places, lines, in_file):
    """({id: parsed declaration} at pyright's places, whether one is outside
    the workspace)."""
    targets, external = {}, False
    for file, target_line, target_column in places:
        if file is None:
            external = True
            continue
        target_text = lines.get(file, target_line)
        start = _to_utf8(target_text, target_column, "utf-16")
        name = re.match(rb"\w*", target_text[start:]).group().decode("utf-8")
        parsed = _innermost(in_file, file, (target_line, start), name)
        if parsed is not None:
            targets[parsed.id] = parsed
    return targets, external


def _python_local(lines, file, line, column):
    """What the Python local pyright places at ``line`` and UTF-16 ``column``
    of ``file`` stands for, read with Python's own parser: ("value", (line,
    UTF-8 column)) of the last name of a dotted name a function's local is
    alone assigned (``x = a.b``, ``x: T = b``), ("class", (line, UTF-8 column)) of the
    class name when it is a classmethod's first parameter; None otherwise."""
    column = _to_utf8(lines.get(file, line), column, "utf-16")
    return lines.python_locals(file).get((line, column))


def _python_locals(tree, lines, file):
    """{(line, UTF-8 column) of a local: what ``_python_local`` reads it as}."""
    found = {}
    # Only a function's own locals: a class attribute (``context_class =
    # Context``) or a module global can be replaced from elsewhere.
    assignments = [
        node
        for function in ast.walk(tree)
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        for node in _function_statements(function)
        if isinstance(node, (ast.Assign, ast.AnnAssign))
    ]
    for node in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)] + (
        assignments
    ):
        if isinstance(node, ast.ClassDef):
            text = lines.get(file, node.lineno)
            named = re.search(rb"\bclass\s+" + re.escape(node.name.encode()), text)
            for method in node.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                arguments = method.args.posonlyargs + method.args.args
                if (
                    named is not None
                    and arguments
                    and any(
                        isinstance(d, ast.Name) and d.id == "classmethod"
                        for d in method.decorator_list
                    )
                ):
                    found[(arguments[0].lineno, arguments[0].col_offset)] = (
                        "class",
                        (node.lineno, named.end() - len(node.name.encode())),
                    )
            continue
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            continue
        place = (targets[0].lineno, targets[0].col_offset)
        if isinstance(value, ast.Name):
            found[place] = ("value", (value.lineno, value.col_offset))
        elif isinstance(value, ast.Attribute) and _dotted_name(value):
            # The attribute's name ends the expression.
            found[place] = (
                "value",
                (value.end_lineno, value.end_col_offset - len(value.attr.encode())),
            )
    return found


def _function_statements(function):
    """The nodes in a function's body, without those of the classes and
    functions it declares."""
    stack = list(function.body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(
            node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        ):
            stack.extend(ast.iter_child_nodes(node))


def _dotted_name(node):
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


class ScipReferences:
    """The parsed declarations that SCIP references at written names resolve
    to, for rules other than call binding
    (``deepthought.analysis.tools.data_contracts.tables``).

    ``indexes`` are pairs of an ingested SCIP index and its receipt digest,
    as ``bind_calls`` takes them, and ``root`` holds the sources."""

    def __init__(self, result: AnalysisResult, indexes, root: str | Path, tests=()):
        self.lines = _Lines(Path(root))
        # Test files: their classes implementing a Protocol do not keep a
        # call through it from the one installed class it has.
        self.tests = frozenset(tests)
        self._sole_installed = None
        self.in_file = defaultdict(list)
        for d in result.definitions:
            self.in_file[d.file].append(d)
        self.covering, shared_by_indexer = {}, {}
        for index, receipt in indexes:
            tool = next(
                (
                    f"{n}@{v}"
                    for n, v in index.analyzer_versions
                    if n.startswith("scip-")
                ),
                "scip",
            )
            view = _IndexView(index, tool, receipt)
            shared = shared_by_indexer.setdefault(
                tool.split("@", 1)[0], SharedDefinitions(root)
            )
            for key, found in view.definitions.items():
                shared[key].extend(found)
            view.definitions = shared
            for coverage in index.coverage:
                self.covering.setdefault(coverage.file, view)

    def covers(self, file) -> bool:
        return file in self.covering

    def tool(self, file):
        """(indexer ``name@version``, receipt digest) of the index covering
        ``file``, or None."""
        view = self.covering.get(file)
        return None if view is None else (view.tool, view.receipt)

    def symbols(self, file, line, column):
        """The SCIP symbols referenced at ``line`` and UTF-8 byte ``column``
        of ``file``: None when no index covers the file, else a tuple (empty
        when the index records no reference there)."""
        view = self.covering.get(file)
        if view is None:
            return None
        text = self.lines.get(file, line)
        found = {
            r.native_id
            for encoding in sorted(view.encodings.get(file, ()))
            for r in view.references.get(
                (file, line, _to_index(text, column, encoding)), ()
            )
            if view.encoding(r) == encoding
        }
        return tuple(sorted(found | self._installed(found)))

    def _installed(self, symbols):
        """For a Protocol of the repository (or one of its methods) whose one
        implementation outside ``tests`` is an installed class, as
        ``deepthought.analysis.adapters.languages.python.protocols`` records
        it: that class (or its method of the same name), which is what a call
        through the Protocol runs."""
        if self._sole_installed is None:
            implemented, installed = defaultdict(set), {}
            for view in set(self.covering.values()):
                for found in view.definitions.values():
                    for d in found:
                        if d.file not in self.tests:
                            for name in d.implements or ():
                                implemented[name].add(d.native_id)
                        if d.implemented_by:
                            installed[d.native_id] = d.implemented_by
            self._sole_installed = {
                symbol: classes[0]
                for symbol, classes in installed.items()
                if len(classes) == 1 and not implemented.get(symbol)
            }
        added = set()
        for symbol in symbols:
            owner, hash_, member = symbol.rpartition("#")
            installed = self._sole_installed.get(owner + hash_) if hash_ else None
            if installed is not None:
                added.add(installed + member)
        return added

    def definition_places(self, file, line, column):
        """(file, line, UTF-8 byte column) of where the symbols referenced
        at ``line`` and UTF-8 byte ``column`` of ``file`` are defined, a
        variable's included: None when no index covers the file, else a
        tuple (empty for a symbol defined outside the repository)."""
        view = self.covering.get(file)
        if view is None:
            return None
        return tuple(
            sorted(
                {
                    (
                        d.file,
                        d.line,
                        _to_utf8(
                            self.lines.get(d.file, d.line), d.column, view.encoding(d)
                        ),
                    )
                    for native in self.symbols(file, line, column)
                    for d in view.definitions.get(_key(file, native), ())
                }
            )
        )

    def value_classes(self, file, line, column):
        """The parsed classes of the inferred types (``value_type``) of the
        local variables referenced at ``line`` and UTF-8 byte ``column`` of
        ``file``: None when no index covers the file or it records no such
        local there, else a tuple (empty for a type declared outside the
        repository)."""
        view = self.covering.get(file)
        if view is None:
            return None
        types = {
            d.value_type
            for native in self.symbols(file, line, column)
            for d in view.definitions.get(_key(file, native), ())
            if native.startswith("local ") and d.value_type
        }
        if not types:
            return None
        targets = {}
        for qualified in types:
            for scip in view.python_classes.get(qualified, ()):
                parsed = _declaration(scip, view, self.lines, self.in_file)
                if parsed is not None:
                    targets[parsed.id] = parsed
        return tuple(sorted(targets.values(), key=lambda d: d.id))

    def definition_sites(self, file, line, column):
        """(file, line, UTF-8 byte column) of where the index defines the
        symbols referenced at ``line`` and ``column`` of ``file``: None when
        no index covers the file, else a tuple."""
        view = self.covering.get(file)
        if view is None:
            return None
        sites = set()
        for native in self.symbols(file, line, column):
            for d in view.definitions.get(_key(file, native), ()):
                text = self.lines.get(d.file, d.line)
                sites.add((d.file, d.line, _to_utf8(text, d.column, view.encoding(d))))
        return tuple(sorted(sites))

    def implementation_sites(self, file, line, column):
        """(file, line, UTF-8 byte column) of the definitions the index
        records as implementing or overriding, directly or through others,
        the symbols referenced at ``line`` and ``column`` of ``file``
        (``is_implementation`` relationships: a class method implementing an
        interface method or overriding a base class method): None when no
        index covers the file, else a tuple."""
        view = self.covering.get(file)
        if view is None:
            return None
        by = getattr(view, "implemented_by", None)
        if by is None:
            by = view.implemented_by = defaultdict(list)
            for found in view.definitions.values():
                for d in found:
                    for native in d.implements or ():
                        by[_key(d.file, native)].append(d)
        sites, seen = set(), set()
        stack = [_key(file, n) for n in self.symbols(file, line, column)]
        while stack:
            key = stack.pop()
            if key in seen:
                continue
            seen.add(key)
            for d in by.get(key, ()):
                text = self.lines.get(d.file, d.line)
                sites.add((d.file, d.line, _to_utf8(text, d.column, view.encoding(d))))
                if d.native_id is not None:
                    stack.append(_key(d.file, d.native_id))
        return tuple(sorted(sites))

    def implemented(self, file, line, column):
        """The SCIP symbols that the definitions of the symbols referenced
        at ``line`` and UTF-8 byte ``column`` of ``file`` implement or
        override, directly or through others (``is_implementation``
        relationships): None when no index covers the file, else a tuple."""
        view = self.covering.get(file)
        if view is None:
            return None
        found, seen = set(), set()
        stack = [_key(file, n) for n in self.symbols(file, line, column)]
        while stack:
            key = stack.pop()
            if key in seen:
                continue
            seen.add(key)
            for d in view.definitions.get(key, ()):
                for native in d.implements or ():
                    found.add(native)
                    stack.append(_key(d.file, native))
        return tuple(sorted(found))

    def defined(self, file, line, column):
        """The SCIP symbols the index defines at ``line`` and UTF-8 byte
        ``column`` of ``file``: None when no index covers the file, else a
        tuple."""
        view = self.covering.get(file)
        if view is None:
            return None
        at = getattr(view, "defined_at", None)
        if at is None:
            at = view.defined_at = defaultdict(set)
            for found in view.definitions.values():
                for d in found:
                    if d.native_id is not None:
                        at[(d.file, d.line, d.column, view.encoding(d))].add(
                            d.native_id
                        )
        text = self.lines.get(file, line)
        return tuple(
            sorted(
                {
                    native
                    for encoding in sorted({*view.encodings.get(file, ()), "utf-8"})
                    for native in at.get(
                        (file, line, _to_index(text, column, encoding), encoding), ()
                    )
                }
            )
        )

    def references_matching(self, wanted):
        """(file, line, UTF-8 byte column, symbol) of each reference, in the
        files the indexes cover, to a symbol ``wanted(symbol)`` is true of,
        definitions left out; sorted."""
        found = set()
        for view in {id(v): v for v in self.covering.values()}.values():
            for (file, _, _), occurrences in view.references.items():
                if self.covering.get(file) is not view:
                    continue
                for reference in occurrences:
                    if reference.symbol_roles & 1 or not wanted(reference.native_id):
                        continue
                    line = self.lines.get(file, reference.line)
                    found.add(
                        (
                            file,
                            reference.line,
                            _to_utf8(line, reference.column, view.encoding(reference)),
                            reference.native_id,
                        )
                    )
        return sorted(found)

    def references_to(self, sites):
        """(file, line, UTF-8 byte column, definition site) of each
        reference, in the files the indexes cover, to a symbol an index
        defines at one of ``sites`` ((file, line, UTF-8 byte column)),
        definitions themselves left out; sorted."""
        by_site = self._references_by_site()
        found = set()
        for site in set(sites):
            entries = by_site.get(site)
            if entries is None:
                entries = [
                    (file, line, column, site)
                    for earlier in self._earlier_definitions(site)
                    for file, line, column, _ in by_site.get(earlier, ())
                    if (file, line, column) != site
                ]
            found.update(entries)
        return sorted(found)

    def _earlier_definitions(self, site):
        """The definition sites, in the same file, of the symbol an index
        records only a mention of at ``site``. An indexer can give names
        declared again in one scope one symbol, defined where the name is
        first declared (scip-python: each ``@overload`` stub and the
        implementation after them); a declaration written later is then a
        mention, and its references are those of the first."""
        file, line, column = site
        view = self.covering.get(file)
        if view is None:
            return ()
        text = self.lines.get(file, line)
        earlier = set()
        for encoding in sorted(view.encodings.get(file, ())):
            for reference in view.references.get(
                (file, line, _to_index(text, column, encoding)), ()
            ):
                if view.encoding(reference) != encoding or reference.symbol_roles & 1:
                    continue
                for d in view.definitions.get(_key(file, reference.native_id), ()):
                    if d.file != file or d.line > line:
                        continue
                    written = self.lines.get(d.file, d.line)
                    earlier.add(
                        (d.file, d.line, _to_utf8(written, d.column, view.encoding(d)))
                    )
        return tuple(sorted(earlier))

    def _references_by_site(self):
        """Every reference ``references_to`` reports, grouped by the
        definition site it resolves to: built in one pass over the indexes
        the first time it is asked for, and again only if a view's
        definitions were replaced since."""
        views = {id(v): v for v in self.covering.values()}.values()
        stamp = tuple((id(v), id(v.definitions)) for v in views)
        cached = getattr(self, "_by_site", None)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        by_site = {}
        for view in views:
            for (file, _, _), occurrences in view.references.items():
                if self.covering.get(file) is not view:
                    continue
                for reference in occurrences:
                    if reference.symbol_roles & 1:
                        continue
                    definitions = view.definitions.get(
                        _key(file, reference.native_id), ()
                    )
                    if not definitions:
                        continue
                    line = self.lines.get(file, reference.line)
                    column = _to_utf8(line, reference.column, view.encoding(reference))
                    for d in definitions:
                        text = self.lines.get(d.file, d.line)
                        site = (
                            d.file,
                            d.line,
                            _to_utf8(text, d.column, view.encoding(d)),
                        )
                        entries = by_site.get(site)
                        if entries is None:
                            entries = by_site[site] = []
                        else:
                            site = entries[0][3]  # one tuple per site
                        entries.append((file, reference.line, column, site))
        self._by_site = (stamp, by_site)
        return by_site

    def declarations(self, file, line, column, name):
        """The parsed declarations named ``name`` that the reference written
        at ``line`` and UTF-8 byte ``column`` of ``file`` resolves to: None
        when no index covers the file or it records no reference there, else
        a tuple (empty for a symbol declared outside the repository). A
        declaration of another name is dropped, since an index may follow a
        star re-export to a wrong one; a ``name`` of None keeps every one."""
        view = self.covering.get(file)
        if view is None:
            return None
        text = self.lines.get(file, line)
        found = [
            r
            for encoding in sorted(view.encodings.get(file, ()))
            for r in view.references.get(
                (file, line, _to_index(text, column, encoding)), ()
            )
            if view.encoding(r) == encoding
        ]
        if not found:
            return None
        targets = {}
        for reference in found:
            for scip in view.definitions.get(_key(file, reference.native_id), ()):
                parsed = _declaration(scip, view, self.lines, self.in_file)
                if parsed is not None and (
                    name is None or parsed.symbol.rsplit(".", 1)[-1] == name
                ):
                    targets[parsed.id] = parsed
        return tuple(sorted(targets.values(), key=lambda d: d.id))


class _Lines:
    """Source lines of the analyzed files, read when first needed."""

    def __init__(self, root):
        self.root, self.cache, self.trees = root, {}, {}

    def python_locals(self, file):
        """``_python_locals`` of the file, parsed by Python's own parser
        (empty if it does not parse)."""
        if file not in self.trees:
            try:
                tree = ast.parse((self.root / file).read_bytes())
            except (OSError, SyntaxError, ValueError):
                tree = None
            self.trees[file] = {} if tree is None else _python_locals(tree, self, file)
        return self.trees[file]

    def names_module(self, file, packages):
        """Whether the file imports from one of ``packages``
        (``indexers.names_module``), read once."""
        key = (file, packages)
        if key not in self.trees:
            from .indexers import names_module

            self.trees[key] = names_module(self.root / file, packages)
        return self.trees[key]

    def get(self, file, line):
        if file not in self.cache:
            try:
                self.cache[file] = (self.root / file).read_bytes().split(b"\n")
            except OSError:
                self.cache[file] = []
        text = self.cache[file]
        return text[line - 1] if 0 < line <= len(text) else b""


def _to_index(text: bytes, column: int, encoding: str) -> int:
    """A UTF-8 byte column of ``text`` in the index's ``encoding``."""
    if encoding == "utf-8":
        return column
    prefix = text[:column].decode("utf-8", "replace")
    if encoding == "utf-16":
        return len(prefix.encode("utf-16-le")) // 2
    return len(prefix)


def _to_utf8(text: bytes, column: int, encoding: str) -> int:
    """A column of ``text`` in ``encoding`` as a UTF-8 byte column."""
    if encoding == "utf-8":
        return column
    decoded = text.decode("utf-8", "replace")
    if encoding == "utf-16":
        units = decoded.encode("utf-16-le")[: column * 2]
        return len(units.decode("utf-16-le", "replace").encode("utf-8"))
    return len(decoded[:column].encode("utf-8"))


class _IndexView:
    """One ingested index: its references by position and definitions by
    symbol (local symbols by file too)."""

    def __init__(self, index, tool, receipt):
        self.tool, self.receipt = tool, receipt
        # The method symbols the index's receipt keeps as putting their
        # argument into the object they are called on (scip_uses).
        self.put_methods = getattr(index, "put_methods", None)
        # (scheme, manager, name) of the packages defined beside it
        # (bind_calls fills it in).
        self.defined_packages = set()
        self.unspecified = _UNSPECIFIED.get(tool.split("@", 1)[0], "utf-8")
        self.dependencies_unavailable = any(
            d.code == "dependencies_unavailable" for d in index.diagnostics
        )
        # The packages the install left out, when they are all it missed
        # (``indexers.DEPENDENCY_LEFT_OUT``): only files importing one of
        # them were typed without their dependencies.
        self.left_out = frozenset(
            d.message for d in index.diagnostics if d.code == "dependency_left_out"
        )
        (
            self.references,
            self.encodings,
            self.definitions,
            self.python_classes,
        ) = _index_tables(index, tool, self.encoding)

    def encoding(self, fact):
        """The encoding of a fact's columns."""
        found = fact.coordinate_encoding
        return self.unspecified if found == "unspecified" else found


# Each index's lookup tables, built once and shared by the views of it
# (binding calls, imports, uses and signature types each take a view).
# Views only read them; a view's ``definitions`` is replaced, never changed.
_TABLES = {}


def _index_tables(index, tool, encoding):
    """An index's references by position, encodings by file, definitions by
    symbol, and scip-python classes by qualified name."""
    key = (id(index), tool)
    found = _TABLES.get(key)
    if found is not None and found[0]() is index:
        return found[1]
    references, encodings = defaultdict(list), defaultdict(set)
    for r in index.references:
        references[(r.file, r.line, r.column)].append(r)
        encodings[r.file].add(encoding(r))
    definitions = defaultdict(list)
    for d in index.definitions:
        if d.native_id is not None:
            definitions[_key(d.file, d.native_id)].append(d)
    # scip-python classes by qualified name (``a.b.C``), from their
    # symbols' descriptors (`` `a.b`/C# ``).
    python_classes = defaultdict(list)
    if tool.startswith("scip-python@"):
        for d in index.definitions:
            qualified = _python_class_name(d.native_id or "")
            if qualified is not None:
                python_classes[qualified].append(d)
    tables = (references, encodings, definitions, python_classes)
    try:
        held = weakref.ref(index, lambda _, key=key: _TABLES.pop(key, None))
    except TypeError:
        return tables
    _TABLES[key] = (held, tables)
    return tables


def _python_class_name(native):
    """``a.b.C`` for a scip-python class symbol whose descriptors are a
    module (`` `a.b`/ ``, or ``a/`` without a dot) and type descriptors
    (``C#``), else None."""
    parts = native.split(" ", 4)
    if len(parts) != 5 or parts[0] != "scip-python":
        return None
    descriptor = parts[4]
    if descriptor.startswith("`"):
        module, separator, rest = descriptor[1:].partition("`/")
    else:
        module, separator, rest = descriptor.partition("/")
        if not module.isidentifier():
            return None
    if not separator:
        return None
    names = rest.split("#")
    if len(names) < 2 or names[-1] or not all(n.isidentifier() for n in names[:-1]):
        return None
    return ".".join((module, *names[:-1]))


# A scip-typescript global symbol's package (``scip-typescript npm name``),
# version and descriptor: the path to its document, the document
# (backquoted when it has a dot) and the symbol within it.
_DOCUMENT_SYMBOL = re.compile(
    r"^(scip-typescript \S+ \S+) (\S+) ((?:[^`/ ]+/)*)`([^`]+)`/(.+)$"
)
# Source documents and the declaration documents the compiler emits for
# them (``tsc --declaration``), by extension.
_SOURCE_EXTENSIONS = (".tsx", ".ts", ".mts", ".cts", ".jsx", ".js", ".mjs", ".cjs")
_DECLARATION_EXTENSIONS = (".d.ts", ".d.mts", ".d.cts")


def _stem(document, extensions):
    """The document's name without the first of ``extensions`` it has."""
    return next((document[: -len(e)] for e in extensions if document.endswith(e)), None)


class SharedDefinitions(defaultdict):
    """The definitions of one indexer's indexes by symbol key.

    A symbol no index defines, in a declaration file (``lib/client.d.ts``)
    the workspace does not hold, of a package the repository defines in
    source, is the symbol of the same name in the package's source
    document whose path below the output and source directories is the
    same (``src/client.ts``), when exactly one shares the longest path
    suffix: a workspace package whose ``types`` point at build output made
    outside the workspace, or the repository's package installed from the
    registry, resolves to the code the repository holds. The package is
    matched by name, as ``defined_packages`` are, whatever version the
    installed copy has. A declaration file the workspace holds (hand
    written beside its implementation) keeps the compiler's binding."""

    def __init__(self, root=None):
        super().__init__(list)
        # The workspace: a declaration file in it is the repository's own
        # (hand-written beside its implementation) and binds as the
        # compiler binds it.
        self.root = None if root is None else Path(root)
        self._sources, self._indexed = None, -1

    def get(self, key, default=None):
        found = super().get(key)
        if not found and len(key) == 1:
            # A declaration file the repository holds keeps its own
            # definitions (a hand-written .d.ts beside its implementation
            # binds as the compiler binds it).
            source = self.source_key(key[0])
            if source is not None:
                return super().get(source, default)
        return default if found is None else found

    def source_key(self, native):
        """The key of the source definition ``native`` (a symbol in a
        declaration file of a package the repository defines) stands for,
        or None."""
        parsed = _DOCUMENT_SYMBOL.match(native)
        if parsed is None:
            return None
        package, _, directory, document, rest = parsed.groups()
        stem = _stem(document, _DECLARATION_EXTENSIONS)
        if stem is None:
            return None
        if self._sources is None or self._indexed != len(self):
            # Built again when more indexes have added definitions.
            self._sources, self._indexed = defaultdict(list), len(self)
            for symbol, *local in list(self.keys()):
                found = None if local else _DOCUMENT_SYMBOL.match(symbol)
                if found is None or not super().get((symbol,)):
                    continue
                other, _, source_directory, source, source_rest = found.groups()
                source_stem = (
                    None
                    if _stem(source, _DECLARATION_EXTENSIONS)
                    else _stem(source, _SOURCE_EXTENSIONS)
                )
                if source_stem is not None:
                    path = tuple(p for p in source_directory.split("/") if p)
                    self._sources[(other, source_stem, source_rest)].append(
                        (path, symbol, source_directory + source)
                    )
        candidates = self._sources.get((package, stem, rest), ())
        if not candidates:
            return None
        path = tuple(p for p in directory.split("/") if p)

        def shared(other):
            count = 0
            while (
                count < min(len(path), len(other))
                and path[-1 - count] == other[-1 - count]
            ):
                count += 1
            return count

        best = max(shared(p) for p, _, _ in candidates)
        chosen = {(symbol, rel) for p, symbol, rel in candidates if shared(p) == best}
        if len(chosen) != 1:
            return None
        symbol, rel = chosen.pop()
        for d in super().get((symbol,)) or ():
            if d.file.endswith(rel):
                declared = d.file[: -len(rel)] + directory + document
                if self.root is not None and (self.root / declared).is_file():
                    return None
        return (symbol,)


def _key(file, native):
    # SCIP local symbols are scoped to their document.
    return (file, native) if native.startswith("local ") else (native,)


def _bind(
    site, view, lines, in_file, by_symbol, wrappers=frozenset(), covering=None
) -> CallResolution:
    if site.callee_at is None:
        return CallResolution(site.id, "unresolved", reason=NO_OCCURRENCE)
    line, column = site.callee_at
    text = lines.get(site.file, line)
    found = [
        r
        for encoding in sorted(view.encodings.get(site.file, ()))
        for r in view.references.get(
            (site.file, line, _to_index(text, column, encoding)), ()
        )
        if view.encoding(r) == encoding
    ]
    if not found:
        reason = _no_occurrence(site, view, lines)
        package = _package_unloaded(site, view, text)
        if package is not None and _is_go_unsafe(package):
            # unsafe is the compiler's own: no source declares its members,
            # so no indexer has a symbol for them, whatever it loaded.
            reason = GO_BUILTIN
        elif reason == NO_OCCURRENCE and package is not None:
            # A package of a module the workspace does not define is outside
            # its code, loaded or not.
            reason = (
                PACKAGE_NOT_LOADED
                if tuple(package.split(" ", 3)[:3]) in view.defined_packages
                else EXTERNAL
            )
        return CallResolution(site.id, "unresolved", reason=reason)
    targets, local, external, undeclared = {}, False, False, []
    for reference in found:
        declared = view.definitions.get(_key(site.file, reference.native_id))
        if not declared:
            external = True
            continue
        for scip in declared:
            parsed = _declaration(scip, view, lines, in_file)
            if parsed is not None:
                targets[parsed.id] = parsed
                local = local or reference.native_id.startswith("local ")
            else:
                undeclared.append((scip, reference))
    if not targets:
        # Only when nothing the index names is a declaration: a shorthand
        # property's value.
        for scip, reference in undeclared:
            for held, other in _shorthand_values(scip, reference, view, lines, in_file):
                targets[held.id] = held
                local = local or other.startswith("local ")
    if not targets:
        # A property or variable set by a wrapper call: what it is passed,
        # read in the index covering the file that sets it (another
        # project's, where the call crosses into a package of the
        # workspace indexed apart).
        wrapped = {
            held.id: held
            for scip, _ in undeclared
            for held in _wrapped_values(
                scip, (covering or {}).get(scip.file, view), lines, in_file, wrappers
            )
        }
        if len(wrapped) == 1:
            (held,) = wrapped.values()
            return CallResolution(site.id, "linked", held.id, SCIP_CALL_WRAPPED)
    if not targets:
        return CallResolution(
            site.id, "unresolved", reason=EXTERNAL if external else NOT_DECLARATION
        )
    return _choose(site, list(targets.values()), local, by_symbol)


def _no_occurrence(site, view, lines):
    """Why the index has no symbol where ``site``'s callee is written."""
    if site.file.endswith(".go") and site.callee in _GO_PREDECLARED:
        return GO_BUILTIN
    if (
        view.dependencies_unavailable
        and not site.file.endswith((".py", ".pyi"))
        and (not view.left_out or lines.names_module(site.file, view.left_out))
    ):
        return DEPENDENCIES_UNAVAILABLE
    if site.file.endswith(".go") and site.callee.endswith(".Error"):
        return GO_BUILTIN
    return NO_OCCURRENCE


def _package_unloaded(site, view, text):
    """The package symbol of a Go call ``pkg.Name`` where the index names
    the package at ``pkg``
    but records nothing at ``Name``: scip-go resolved the import but could
    not load the package's types (the module missing from the module
    cache, a package that does not build)."""
    qualifier, dot, name = site.callee.rpartition(".")
    if not site.file.endswith(".go") or not dot or not qualifier.isidentifier():
        return None
    line, column = site.callee_at
    start = column - len(qualifier.encode("utf-8")) - 1
    if start < 0 or text[start:column] != f"{qualifier}.".encode("utf-8"):
        return None
    return next(
        (
            r.native_id
            for encoding in sorted(view.encodings.get(site.file, ()))
            for r in view.references.get(
                (site.file, line, _to_index(text, start, encoding)), ()
            )
            if view.encoding(r) == encoding
            and r.native_id.endswith("/")
            and not r.native_id.startswith("local ")
        ),
        None,
    )


def _is_go_unsafe(package):
    """Whether a scip-go package symbol names the standard library's
    ``unsafe`` (``scip-go gomod github.com/golang/go/src <version> unsafe/``),
    the package the Go compiler itself implements."""
    parts = package.split(" ")
    return (
        len(parts) == 5
        and parts[:3] == ["scip-go", "gomod", "github.com/golang/go/src"]
        and parts[4] == "unsafe/"
    )


def _shorthand_values(scip, reference, view, lines, in_file):
    """(declaration, symbol) of what a property defined without a
    declaration of its own holds: an index defines the property of a
    shorthand ``{ name }`` where the same text also uses the name, so a
    call of that property runs what the name is bound to. One step only.
    A call of a local is left alone: a local defined where a property is
    named is a destructured name (``({ onSave }) => onSave()``), whose
    value comes from the caller, not from the property's declaration."""
    found = []
    if reference.native_id.startswith("local "):
        return found
    for other in view.references.get((scip.file, scip.line, scip.column), ()):
        if other.native_id == reference.native_id:
            continue
        for held in view.definitions.get(_key(scip.file, other.native_id), ()):
            parsed = _declaration(held, view, lines, in_file)
            if parsed is not None:
                found.append((parsed, other.native_id))
    return found


_CALLABLE_KINDS = frozenset({"Function", "Method"})
# Where a function defined inside another starts, in the languages bound.
_INNER_FUNCTION = re.compile(rb"=>|\bfunction\b|\bfunc\b|\blambda\b|\bdef\b")
_IDENTIFIER = re.compile(rb"[A-Za-z_$][A-Za-z0-9_$]*")
# A SCIP symbol naming a parameter of a declaration (``f().(fn)``); some
# indexers name parameters as locals instead.
_PARAMETER_DESCRIPTOR = re.compile(r"\([^()]+\)$")
# What follows a name an initializer gives a value: ``= ``, ``: T = ``
# (TypeScript, Python annotations) or ``:= `` (Go).
_ASSIGNED = re.compile(rb"\s*(?::=|(?::[^=]*)?=(?!=))\s*")


def _text_between(lines, file, start, end):
    """The source of ``file`` from (line, UTF-8 column) ``start`` to
    ``end``, at most 40 lines."""
    (line, column), (last, stop) = start, end
    if last < line or last - line > 40:
        return None
    parts = []
    for at in range(line, last + 1):
        text = lines.get(file, at)
        parts.append(
            text[column if at == line else 0 : stop if at == last else len(text)]
        )
    return b"\n".join(parts)


def _parameter_callers(call_sites, covering, lines, in_file):
    """Ids of declarations that call one of their own parameters inside a
    function they define (a wrapper: ``w(fn) { return (...a) => fn(...a) }``,
    ``def w(fn): def inner(*a): return fn(*a)``, ``func w(fn F) F {
    return func(...) { fn(...) } }``). A parameter is a name the index
    defines inside the declaration's parameter list (an open parenthesis
    before it, no body yet), as a local or a parameter symbol; the call is
    a bare call of that name."""
    found = set()
    for site in call_sites:
        view = covering.get(site.file)
        if view is None or site.callee_at is None or "." in site.callee:
            continue
        line, column = site.callee_at
        text = lines.get(site.file, line)
        for encoding in sorted(view.encodings.get(site.file, ())):
            for reference in view.references.get(
                (site.file, line, _to_index(text, column, encoding)), ()
            ):
                if not (
                    reference.native_id.startswith("local ")
                    or _PARAMETER_DESCRIPTOR.search(reference.native_id)
                ):
                    continue
                for scip in view.definitions.get(
                    _key(site.file, reference.native_id), ()
                ):
                    if scip.file != site.file:
                        continue
                    at = (
                        scip.line,
                        _to_utf8(
                            lines.get(scip.file, scip.line), scip.column, encoding
                        ),
                    )
                    for d in in_file.get(site.file, ()):
                        if d.kind not in _CALLABLE_KINDS or d.id in found:
                            continue
                        if not (
                            (d.line, d.column) <= at <= (d.end_line, d.end_column)
                            and at < (line, column) <= (d.end_line, d.end_column)
                        ):
                            continue
                        head = _text_between(lines, site.file, (d.line, d.column), at)
                        body = _text_between(lines, site.file, at, (line, column))
                        if (
                            head is not None
                            and body is not None
                            and head.count(b"(") > head.count(b")")
                            and b"{" not in head
                            and _INNER_FUNCTION.search(body)
                        ):
                            found.add(d.id)
    return found


def _wrapped_values(scip, view, lines, in_file, wrappers):
    """The function a property or variable without a declaration of its
    own holds when its initializer, on its line, calls a wrapper
    (``_parameter_callers``) with exactly one function named, not written,
    in its arguments: ``find = this.withContext(find.findById)``. A call of it runs what the wrapper
    returns, which calls that function."""
    if not wrappers or scip.end_line != scip.line:
        return []
    text = lines.get(scip.file, scip.line)
    encoding = view.encoding(scip)
    end = _to_utf8(text, scip.end_column, encoding)
    assigned = _ASSIGNED.match(text, end)
    if assigned is None:
        return []
    callee, functions, depth = None, {}, 0
    for match in _IDENTIFIER.finditer(text, assigned.end()):
        before = text[assigned.end() : match.start()]
        depth += before.count(b"(") - before.count(b")")
        if callee is not None and depth <= 0:
            break
        if callee is not None and _INNER_FUNCTION.search(
            text, callee.end(), match.start()
        ):
            # A function written in the arguments is what is passed, not a
            # function it names.
            return []
        after = text[match.end() :].lstrip()
        parsed = [
            d
            for r in view.references.get(
                (scip.file, scip.line, _to_index(text, match.start(), encoding)), ()
            )
            if view.encoding(r) == encoding
            for held in view.definitions.get(_key(scip.file, r.native_id), ())
            for d in [_declaration(held, view, lines, in_file)]
            if d is not None
        ]
        if callee is None:
            if after.startswith((b"(", b"<")) and any(d.id in wrappers for d in parsed):
                callee = match
            continue
        if not after.startswith(b"("):
            for d in parsed:
                if d.kind in _CALLABLE_KINDS:
                    functions[d.id] = d
    return (
        list(functions.values()) if callee is not None and len(functions) == 1 else []
    )


def _declaration(scip, view, lines, in_file):
    """The innermost parsed declaration whose span holds the SCIP
    definition and whose own name is the one written there."""
    text = lines.get(scip.file, scip.line)
    encoding = view.encoding(scip)
    start = _to_utf8(text, scip.column, encoding)
    end = (
        _to_utf8(text, scip.end_column, encoding)
        if scip.end_line == scip.line
        else len(text)
    )
    name = text[start:end].decode("utf-8", "replace")
    return _innermost(in_file, scip.file, (scip.line, start), name)


def _innermost(in_file, file, point, name):
    """The innermost parsed declaration of ``file`` whose span holds
    ``point`` (line, UTF-8 column) and whose own name is ``name``."""
    holding = [
        d
        for d in in_file.get(file, ())
        if (d.line, d.column) <= point <= (d.end_line, d.end_column)
        and d.symbol.rsplit(".", 1)[-1] == name
    ]
    return min(
        holding,
        key=lambda d: (d.end_line - d.line, d.end_column - d.column, d.id),
        default=None,
    )


def _choose(site, targets, local, by_symbol) -> CallResolution:
    rule = SCIP_CALL_LOCAL_SYMBOL if local else SCIP_CALL_OCCURRENCE
    # A TypeScript namespace merged with a class, function or enum of the same
    # name shares its symbol, but a namespace is never what a call runs.
    callable_targets = [d for d in targets if d.kind != "Namespace"]
    if callable_targets:
        targets = callable_targets
    if len(targets) == 1:
        (target,) = targets
        if target.kind == "Class" and site.kind == "new":
            # `new C()` runs the constructor C declares.
            # Of overloaded constructors, the one implementation.
            found = [
                d
                for d in by_symbol.get(
                    (target.file, f"{target.symbol}.constructor"), ()
                )
                if not d.overload
            ]
            if len(found) == 1:
                return CallResolution(
                    site.id, "linked", found[0].id, SCIP_CALL_CONSTRUCTOR
                )
        if target.overload:
            # scip-python names an @overload group by its first signature:
            # the call runs the one implementation beside them.
            runs = [
                d
                for d in by_symbol.get((target.file, target.symbol), ())
                if not d.overload
            ]
            if len(runs) == 1:
                return CallResolution(
                    site.id, "linked", runs[0].id, SCIP_CALL_OVERLOAD_IMPLEMENTATION
                )
        return CallResolution(site.id, "linked", target.id, rule)
    classes = [d for d in targets if d.kind == "Class"]
    if len(classes) == 1:
        constructors = [
            d
            for d in targets
            if d is not classes[0]
            and d.symbol.rsplit(".", 1)[0] == classes[0].symbol
            and d.symbol.rsplit(".", 1)[-1] in _CONSTRUCTORS
        ]
        if len(constructors) == 1 and len(targets) == 2:
            return CallResolution(
                site.id, "linked", constructors[0].id, SCIP_CALL_CONSTRUCTOR
            )
    runs = [d for d in targets if not d.overload]
    if len(runs) == 1:
        return CallResolution(
            site.id, "linked", runs[0].id, SCIP_CALL_OVERLOAD_IMPLEMENTATION
        )
    return CallResolution(
        site.id,
        "ambiguous",
        reason="multiple_declarations",
        candidates=tuple(sorted(d.id for d in targets)),
    )


class _Bases:
    """The repository classes each class's declared bases link to."""

    def __init__(self, result, definitions):
        facts = {item.id: item for item in result.supertypes}
        self.of = defaultdict(list)
        for resolution in resolve_supertypes(result):
            if resolution.status == "linked":
                item = facts[resolution.call_id]
                self.of[item.owner_id].append(definitions[resolution.target_id])


def _self_declares(site, bases, by_symbol, definitions):
    """Python ``self.x()``: whether the class around the call, or a
    repository class it inherits from, declares ``x``."""
    parts = site.callee.split(".")
    caller = definitions.get(site.caller_id)
    if len(parts) != 2 or parts[0] != "self" or caller is None:
        return False
    scope = caller.symbol.split(".")[:-1]
    owner = next(
        (
            d
            for depth in range(len(scope), 0, -1)
            for d in by_symbol.get((site.file, ".".join(scope[:depth])), ())
            if d.kind == "Class"
        ),
        None,
    )
    seen, stack = set(), [owner] if owner is not None else []
    while stack:
        cls = stack.pop()
        if cls.id in seen:
            continue
        seen.add(cls.id)
        if by_symbol.get((cls.file, f"{cls.symbol}.{parts[1]}")):
            return True
        stack.extend(bases.of.get(cls.id, ()))
    return False


def _renamed(site, target, result):
    """Python: whether the target's name is not the name the call writes and
    no import in the file binds that name to it (an index may follow a star
    re-export to a wrong declaration)."""
    if not site.file.endswith((".py", ".pyi")):
        return False
    written = site.callee.rsplit(".", 1)[-1]
    name = target.symbol.rsplit(".", 1)
    declared = {name[-1]}
    if name[-1] in _CONSTRUCTORS and len(name) == 2:
        # `C()` runs `C.__init__`.
        declared.add(name[0].rsplit(".", 1)[-1])
    if written in declared:
        return False
    return not any(
        local == written and imported.rsplit(".", 1)[-1] in declared
        for item in result.imports
        if item.file == site.file
        for imported, local in zip(item.names, item.local_names)
    )


def _compare(site, bound, parser, definitions):
    def target(resolution):
        if resolution.status != "linked":
            return None
        d = definitions[resolution.target_id]
        return (d.file, d.line)

    scip, ours = target(bound), target(parser)
    if scip == ours:
        return None
    if scip is not None and ours is not None:
        reason = "different_target"
    elif scip is not None:
        reason = "parser_" + (parser.reason or parser.status)
    else:
        reason = bound.reason or bound.status
    return Disagreement(
        site.file,
        site.line,
        site.callee,
        scip,
        ours,
        reason,
        parser.rule_id if ours is not None else bound.rule_id,
    )
