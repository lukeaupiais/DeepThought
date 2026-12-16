"""Ground-truth corpus: compiler-derived expected call edges and scoring.

Expected edges come from a compiler or language server's SCIP index, never
from the engine's own extraction, so a regression in a rule cannot move its
own yardstick.

A *call* in the ground truth is a reference occurrence that the source text
shows is applied to an argument list: the occurrence is followed, on the same
line, by ``(``, optionally after a ``::<...>`` or ``<...>`` generic argument
list. The key ``(file, line, name)`` is a source position with the name as
written, so any extractor's call site can be judged against it. Its targets
are where the oracle says the name leads, with a kind:

  callable   an in-repository function, method or type (descriptor ending
             ``().`` or ``#``): each line that defines it
  value      another in-repository symbol (``const f = () => ...``, a
             field): each line that defines it
  external   a symbol defined outside the repository (library, builtin)
  local      a local binding (parameter, loop variable, local function):
             the line that binds it
  alias      an in-repository function, method or type reached through a
             Python local bound once to a plain name (``f = obj.m``,
             ``g = f``), or through a classmethod's ``cls``: each line that
             defines it, followed through the index's own occurrences

Only calls with a callable target are *expected* (the recall denominator);
the others let a link at that position be judged right or wrong.

Subcommands:
  derive WORKSPACE INDEX                   write expected calls (TSV) to stdout
  derive-imports WORKSPACE INDEX --language L [--directory]
                                           expected import targets (TSV)
  derive-java WORKSPACE                    the same from javac's attribution
                                           (tools/JavaCallTruth.java)
  score WORKSPACE TRUTH --language L       score the engine against a TSV
  check [--corpus NAME ...] [--cache DIR]  fetch each pinned corpus, score it
                                           and compare with the baseline; the
                                           manifest's ``contracts`` corpora
                                           (labelled cross-service links) and
                                           ``declarations`` corpora (C, C++,
                                           Ruby and PHP declarations from
                                           each language's own parser) and
                                           ``routes`` corpora (HTTP routes
                                           and GraphQL fields labelled from
                                           a spec) too

Scores (calls):
  confirmed     linked, and the target is one the oracle names
  contradicted  linked, the oracle judges the position, names other targets
  unjudged      linked at a position the oracle records no call at
  missed        an expected call with no confirmed engine link
  precision = confirmed / (confirmed + contradicted)
  recall    = expected calls with a confirmed link / expected calls
"""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "evals" / "ground_truth"
HEADER = "# file\tline\tname\ttarget_file\ttarget_line\tkind"
_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_DECLARES = re.compile(
    r"(?:\b(?:def|fn|func|function|class|struct|trait)|\bfunc\s*\([^)]*\))\s+$"
)
_GENERIC = re.compile(r"(?:::)?<[^<>()]*(?:<[^<>()]*>[^<>()]*)*>")


def _descriptor_name(native_id):
    names = _NAME.findall(native_id.split(" ", 4)[-1])
    return names[-1] if names else None


# An attribute (``x.set``, ``self.set``, ``f().set``) bound to a top-level
# builtin. Only the ``builtins`` module itself has those as attributes.
_ATTRIBUTE_BUILTIN = re.compile(
    r"(?<![\w.])(?!builtins\s*\.\s*\0)[\w.()\[\]'\"]*[\w)\]]\s*\.\s*"
    r"\0scip-python python python-stdlib \S+ builtins/[^#/]+(?:#|\(\)\.)$"
)
_ALL = re.compile(r"^__all__\s*=\s*[\[(]([^\])]*)[\])]", re.M)


def _star_export(native_id, written, file, defined, text_of):
    """The symbol a name re-exported by ``from .m import *`` really names.

    scip-python 0.6.8 gives every name that a package re-exports from a
    module through ``from .m import *`` one symbol of that module, whatever
    the name: ``httpx.Response(...)`` is recorded as ``_models/Request#``.
    When the written name differs from the symbol's, the module lists the
    written name in ``__all__`` and the index defines that name as a
    sibling symbol of the same module, the sibling is the one Python binds.
    A name the referencing file binds with ``import ... as`` is an alias and
    keeps its symbol. A differing name that cannot be placed otherwise (a
    re-export through two star imports) returns None: the row is unjudged.
    """
    if (
        not native_id.startswith("scip-python ")
        or native_id not in defined
        or not _NAME.fullmatch(written)
    ):
        return native_id
    match = re.search(r"(`?)([A-Za-z_]\w*)\1(#|\(\)\.)$", native_id)
    if not match or match.group(2) == written or "#" in native_id[: match.start()]:
        return native_id
    alias = re.compile(r"\bimport\b.*\bas\s+" + re.escape(written) + r"\b")
    if any(alias.search(line) for line in text_of(file)):
        return native_id
    files = {file for file, _, _ in defined.get(native_id, ())}
    if len(files) != 1:
        return None
    exported = _ALL.search("\n".join(text_of(next(iter(files)))))
    if not exported or not re.search(
        r"[\"']" + re.escape(written) + r"[\"']", exported.group(1)
    ):
        return None
    prefix = native_id[: match.start()]
    for suffix in ("#", "()."):
        sibling = prefix + written + suffix
        if sibling in defined:
            return sibling
    return None


def _callable(native_id):
    return native_id.endswith(("().", "#")) and not native_id.startswith("local ")


def _slice(text, start, end, encoding):
    """Characters ``start:end`` of a line in the index's coordinate units."""
    if encoding == "utf-8":
        return text.encode("utf-8")[start:end].decode("utf-8", "replace")
    if encoding == "utf-16":
        stop = None if end is None else 2 * end
        return text.encode("utf-16-le")[2 * start : stop].decode("utf-16-le", "replace")
    return text[start:end]


def _applied(rest, template=False):
    """Whether the text after a name occurrence opens an argument list, or
    with ``template`` (JavaScript and TypeScript) a tagged template, which
    calls the tag: ``html`<p>${x}</p>` ``."""
    generic = _GENERIC.match(rest)
    if generic:
        rest = rest[generic.end() :]
    rest = rest.lstrip(" \t")
    return rest.startswith("(") or (template and rest.startswith("`"))


def _rust_pattern_paths(source):
    """Rust names that open a tuple-struct or struct pattern, as
    ``{(line, byte_column)}`` (1-based line): ``Error::Io(e) =>`` destructures
    a value, it calls nothing."""
    import tree_sitter
    import tree_sitter_rust

    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_rust.language()))
    found = set()
    stack = [parser.parse(source).root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if node.type not in {"tuple_struct_pattern", "struct_pattern"}:
            continue
        path = node.child_by_field_name("type")
        if path is None:
            continue
        last = path.child_by_field_name("name") or path
        found.add((last.start_point[0] + 1, last.start_point[1]))
    return found


_CONSTRUCTOR = re.compile(r"\s*constructor\s*\(")


def _local_constructor(lines, line):
    """The line of the constructor declared directly in the class body that
    starts at ``line`` (1-based), or None. Braces inside strings, template
    literals and comments are skipped."""
    depth, opened, quote = 0, False, None
    for number in range(line, len(lines) + 1):
        text = lines[number - 1]
        if opened and depth == 1 and quote is None and _CONSTRUCTOR.match(text):
            return number
        i = 0
        while i < len(text):
            ch = text[i]
            if quote:
                if ch == "\\":
                    i += 1
                elif ch == quote:
                    quote = None
            elif ch in "'\"`":
                quote = ch
            elif text.startswith("//", i):
                break
            elif ch == "{":
                depth, opened = depth + 1, True
            elif ch == "}":
                depth -= 1
                if opened and depth == 0:
                    return None
            i += 1
        if quote and quote in "'\"":
            quote = None
    return None


def derive(workspace, index):
    """Expected calls and the files the oracle indexed.

    Returns ``({(file, line, name): {(target_file, target_line)}}, files)``.
    The name is the one written at the occurrence. A constructor's targets
    include its class, since a call that names a class is a construction.
    """
    import deepthought

    source = deepthought.ingest_scip(index, repository_id="ground-truth")
    workspace = Path(workspace)
    indexed = {c.file for c in source.coverage}
    defined, bound = {}, {}
    for d in source.definitions:
        if d.native_id.startswith("local "):
            # Local symbols are scoped to their document.
            bound.setdefault((d.file, d.native_id), set()).add(
                (d.file, d.line, "local")
            )
        elif d.native_id:
            kind = "callable" if _callable(d.native_id) else "value"
            defined.setdefault(d.native_id, set()).add((d.file, d.line, kind))
    lines = {}

    patterns = {}

    def rust_patterns(file):
        if file not in patterns:
            try:
                patterns[file] = _rust_pattern_paths((workspace / file).read_bytes())
            except OSError:
                patterns[file] = set()
        return patterns[file]

    def text_of(file):
        if file not in lines:
            try:
                lines[file] = (workspace / file).read_text("utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                lines[file] = []
        return lines[file]

    # scip-python gives the other declarations of an @overload group (the
    # implementation too), and a redefinition in the same scope, the first
    # one's symbol as a reference on a `def` line. Each is a declaration of
    # that symbol, so a call to it may link to any of them.
    for r in source.references:
        locations = defined.get(r.native_id)
        if not locations or r.line != r.end_line or not _callable(r.native_id):
            continue
        if not r.native_id.startswith("scip-python "):
            continue
        text = text_of(r.file)
        if r.line <= len(text) and _DECLARES.search(
            _slice(text[r.line - 1], 0, r.column, r.coordinate_encoding)
        ):
            locations.add((r.file, r.line, "callable"))
    for native, locations in list(defined.items()):
        if native.endswith("`<constructor>`()."):
            owner = native[: -len("`<constructor>`().")]
            locations |= {
                (file, line, "callable") for file, line, _ in defined.get(owner, ())
            }
    follow = _alias_follower(source, defined, text_of)
    expected = {}
    for r in source.references:
        if r.line != r.end_line:
            continue
        text = text_of(r.file)
        if r.line > len(text):
            continue
        line = text[r.line - 1]
        encoding = r.coordinate_encoding
        written = _slice(line, r.column, r.end_column, encoding)
        name = written if _NAME.fullmatch(written) else _descriptor_name(r.native_id)
        template = r.native_id.startswith("scip-typescript ")
        rest = _slice(line, r.end_column, None, encoding)
        if not name or not _applied(rest, template):
            continue
        if _DECLARES.search(_slice(line, 0, r.column, encoding)):
            # A declaration the index records as a reference (scip-python
            # marks each @overload this way), not a call.
            continue
        if template and _method_shorthand(_slice(line, 0, r.column, encoding), rest):
            # An object-literal method `close(ws) { ... }` that implements
            # an interface member: scip-typescript records the member as a
            # reference there, but nothing is called.
            continue
        if r.native_id.startswith("rust-analyzer ") and (
            r.line,
            len(_slice(line, 0, r.column, encoding).encode("utf-8")),
        ) in rust_patterns(r.file):
            # A tuple-struct pattern names a variant or struct before an
            # opening parenthesis without calling it.
            continue
        native = _star_export(r.native_id, written, r.file, defined, text_of)
        if native is None or _ATTRIBUTE_BUILTIN.search(
            _slice(line, 0, r.column, encoding) + "\0" + r.native_id
        ):
            # scip-python binds `self.set(...)` in a class that defines
            # `set`, and `cookies.set(...)` on a typed receiver, to the
            # builtin `set`: an attribute is never a top-level builtin
            # (except on the `builtins` module), so the row is unjudged.
            continue
        if followed := follow.cls(native):
            targets = followed
        elif native in defined:
            targets = defined[native]
        elif r.native_id.startswith("local ") and (
            followed := follow(r.file, r.native_id)
        ):
            targets = followed
        elif r.native_id.startswith("local "):
            # scip-typescript names a local class's constructor
            # `local N`<constructor>`().` without defining it: the call
            # creates the class bound at `local N`.
            owner = r.native_id.removesuffix("`<constructor>`().")
            targets = bound.get((r.file, r.native_id))
            if not targets and owner != r.native_id and (r.file, owner) in bound:
                # The constructor it leaves undefined is the one the class
                # declares, if any: a construction targets either.
                targets = set(bound[(r.file, owner)])
                for _, line, _ in list(targets):
                    found = _local_constructor(text_of(r.file), line)
                    if found:
                        targets.add((r.file, found, "local"))
            targets = targets or bound.get((r.file, owner), {("-", 0, "local")})
        else:
            targets = {("-", 0, "external")}
        expected.setdefault((r.file, r.line, name), set()).update(targets)
    return expected, indexed


_ALIAS = re.compile(r"\s*=\s*([A-Za-z_][\w.]*)\s*(?:#.*)?$")
_CLS = re.compile(r"\s*(?:async\s+)?def\s+(\w+)\s*\(\s*$")


def _alias_follower(source, defined, text_of):
    """``follow(file, local)``: where a scip-python local leads when it is
    bound once, either to a plain name (``_Span = Span``, ``f = obj.m``,
    ``g = f``) or as a classmethod's (or ``__new__``'s) ``cls``. Returns
    ``{(file, line, "alias")}``, ``{("-", 0, "external")}``, or None when
    the local is rebound or bound to anything else. Only the index's own
    occurrences are used: the reference that ends the right-hand side, and
    the method defined on the ``def`` line for ``cls``."""
    binds, refs, methods = {}, {}, {}
    for d in source.definitions:
        if d.native_id and d.file.endswith(".py"):
            if d.native_id.startswith("local "):
                binds.setdefault((d.file, d.native_id), []).append(d)
            elif d.native_id.endswith(")."):
                methods.setdefault((d.file, d.line), []).append(d.native_id)
    for r in source.references:
        if r.line == r.end_line and r.file.endswith(".py"):
            refs.setdefault((r.file, r.line), []).append(r)

    def located(native):
        if native not in defined:
            return None
        return {(f, line, "alias") for f, line, _ in defined[native]}

    def follow(file, local, depth=0):
        bound = binds.get((file, local), [])
        if len(bound) != 1 or depth > 8:
            return None
        d = bound[0]
        lines = text_of(file)
        if d.line > len(lines) or not lines[d.line - 1].isascii():
            return None
        text = lines[d.line - 1]
        before, name = text[: d.column], text[d.column : d.end_column]
        if not before.strip():
            match = _ALIAS.match(text, d.end_column)
            if not match:
                return None
            end = match.end(1)
            for r in refs.get((file, d.line), ()):
                if r.end_column == end and r.column >= match.start(1):
                    if r.native_id.startswith("local "):
                        return follow(file, r.native_id, depth + 1)
                    return located(r.native_id) or {("-", 0, "external")}
            return None
        header = _CLS.match(before)
        if name != "cls" or not header:
            return None
        if header.group(1) != "__new__" and "@classmethod" not in decorators(
            file, d.line
        ):
            return None
        for native in methods.get((file, d.line), ()):
            owner = native[: native.rfind("#") + 1]
            if owner and native[len(owner) :] == header.group(1) + "().":
                return located(owner)
        return None

    def cls(native):
        """A classmethod's (or ``__new__``'s) ``cls`` parameter, which
        scip-python names ``C#m().(cls)``: the class ``C#``."""
        match = _CLS_PARAMETER.fullmatch(native)
        if not match or not match.group(1).startswith("scip-python "):
            return None
        owner, method = match.group(1), match.group(2)
        if method != "__new__" and not any(
            "@classmethod" in decorators(file, line)
            for file, line, _ in defined.get(f"{owner}{method}().", ())
        ):
            return None
        return located(owner)

    def decorators(file, line):
        lines, found = text_of(file), []
        for number in range(line - 1, 0, -1):
            above = lines[number - 1].strip() if number <= len(lines) else ""
            if not above.startswith("@"):
                break
            found.append(above)
        return found

    follow.cls = cls
    return follow


_CLS_PARAMETER = re.compile(r"(.*#)(\w+)\(\)\.\(cls\)")


_MODIFIERS = re.compile(
    r"^\s*(?:(?:async|get|set|static|public|private|protected)\s+)*\*?\s*$"
)


def _method_shorthand(before, rest):
    """Whether a name with ``before`` ahead of it and ``rest`` after it
    starts a method definition: nothing but modifiers before it, then a
    balanced parameter list (type parameters allowed), an optional return
    type and an opening brace that ends the line."""
    if not _MODIFIERS.match(before):
        return False
    text = rest.lstrip()
    if text.startswith("<"):
        depth = 0
        for i, ch in enumerate(text):
            depth += {"<": 1, ">": -1}.get(ch, 0)
            if depth == 0:
                text = text[i + 1 :].lstrip()
                break
        else:
            return False
    if not text.startswith("("):
        return False
    depth = 0
    for i, ch in enumerate(text):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0:
            tail = text[i + 1 :].strip()
            break
    else:
        return False
    if tail.startswith(":"):
        tail = tail.rstrip()
        return tail.endswith("{") and "=>" not in tail
    return tail == "{"


_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)


def java_source_roots(workspace):
    """Directories a file's package declaration places it under."""
    roots = set()
    for path in sorted(Path(workspace).rglob("*.java")):
        if ".git" in path.parts or not path.is_file():
            continue
        match = _PACKAGE.search(path.read_text("utf-8", "replace"))
        depth = len(match.group(1).split(".")) if match else 0
        parent = path.parent.relative_to(workspace)
        if depth <= len(parent.parts):
            roots.add(Path(*parent.parts[: len(parent.parts) - depth]).as_posix())
    return sorted(roots)


def derive_java(workspace, java="java", bases=False, chains=False, recovered=False):
    """Expected calls (or, with ``bases``, declared supertypes; with
    ``chains``, explicit constructor invocations; with ``recovered``, the
    calls javac bound by error recovery, to each overload it could have
    chosen) from javac, attributing one source root at a time."""
    workspace = Path(workspace).resolve()
    roots = java_source_roots(workspace)
    oracle = Path(__file__).with_name("JavaCallTruth.java")
    expected, indexed = {}, set()
    for root in roots:
        others = [r for r in roots if r != root]
        output = subprocess.run(
            [
                java,
                "--add-exports",
                "jdk.compiler/com.sun.tools.javac.tree=ALL-UNNAMED",
                "--add-exports",
                "jdk.compiler/com.sun.tools.javac.code=ALL-UNNAMED",
                "--add-exports",
                "jdk.compiler/com.sun.tools.javac.util=ALL-UNNAMED",
                str(oracle),
                *(["--bases"] if bases else []),
                *(["--chains"] if chains else []),
                *(["--recovered"] if recovered else []),
                str(workspace),
                root,
                *others,
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        for row in output.splitlines():
            file, line, name, target_file, target_line, kind = row.split("\t")
            expected.setdefault((file, int(line), name), set()).add(
                (target_file, int(target_line), kind)
            )
    for root in roots:
        for path in (workspace / root).rglob("*.java"):
            indexed.add(path.relative_to(workspace).as_posix())
    return expected, indexed


def _package(symbol):
    """A SCIP symbol's scheme, manager, package name and version."""
    return tuple(symbol.split(" ", 4)[:4])


def derive_inherits(workspace, index):
    """Expected direct supertypes from an index's implementation relationships.

    Returns truth in the calls format, keyed by each subtype's defining
    position and name: ``{(file, line, name): {(file, line, kind)}}`` with
    kind ``type`` (an in-repository supertype, at each defining line),
    ``external``, or ``unknown`` (a symbol of the repository's own package
    the index never defines, such as a class local to a function: the
    oracle names no line, so a link to it is not judged). Indexers differ in whether they list every ancestor or only
    direct ones, so the relation is reduced to its direct edges first: a
    supertype also reachable through another listed supertype is dropped.
    """
    from deepthought.analysis.tools.scip.proto import scip_pb2

    index_data = scip_pb2.Index()
    index_data.ParseFromString(Path(index).read_bytes())
    defined, supers = {}, {}
    for document in index_data.documents:
        for occurrence in document.occurrences:
            if occurrence.symbol_roles & 1 and occurrence.symbol.endswith("#"):
                defined.setdefault(occurrence.symbol, set()).add(
                    (document.relative_path, occurrence.range[0] + 1)
                )
        for info in document.symbols:
            if not info.symbol.endswith("#"):
                continue
            for relation in info.relationships:
                if relation.is_implementation and relation.symbol.endswith("#"):
                    supers.setdefault(info.symbol, set()).add(relation.symbol)
    expected = {}
    for sub, targets in supers.items():
        indirect = {
            far for near in targets for far in supers.get(near, ()) if far != near
        }
        name = _descriptor_name(sub)
        for file, line in defined.get(sub, ()):
            for target in sorted(targets - indirect):
                expected.setdefault((file, line, name), set()).update(
                    {(f, n, "type") for f, n in defined[target]}
                    if target in defined
                    else {("-", 0, "unknown")}
                    if _package(target) == _package(sub)
                    else {("-", 0, "external")}
                )
    indexed = {document.relative_path for document in index_data.documents}
    return expected, indexed


def write_truth(expected, indexed, stream):
    stream.write(HEADER + "\n")
    for file in sorted(indexed):
        stream.write(f"# indexed\t{file}\n")
    for (file, line, name), targets in sorted(expected.items()):
        for target in sorted(targets):
            stream.write("\t".join(map(str, (file, line, name, *target))) + "\n")


def read_truth(path):
    expected, indexed = {}, set()
    for row in Path(path).read_text("utf-8").splitlines():
        if row.startswith("# indexed\t"):
            indexed.add(row.split("\t", 1)[1])
        if not row or row.startswith("#"):
            continue
        file, line, name, target_file, target_line, kind = row.split("\t")
        expected.setdefault((file, int(line), name), set()).add(
            (target_file, int(target_line), kind)
        )
    return expected, indexed


def _at(definition):
    return (definition.file, definition.line) if definition else None


# Columns of ``score --disagreements``: covered call sites whose SCIP and
# parser targets differ ("-" and 0 where a side has none).
DISAGREEMENT_COLUMNS = (
    "file",
    "line",
    "callee",
    "scip_target_file",
    "scip_target_line",
    "ts_target_file",
    "ts_target_line",
    "reason",
    "rule",
)


def score(result, truth, examples=10, resolutions=None):
    """Judge every engine call resolution (``resolutions``, by default the
    parser's) against expected calls."""
    from deepthought.analysis.tools.tree_sitter.calls import (
        CALL_TS_DECLARATION_FILE,
        resolve_calls,
    )

    positions, indexed = truth
    expected = {
        k
        for k, targets in positions.items()
        if any(kind == "callable" for _, _, kind in targets)
    }
    by_id = {d.id: d for d in result.definitions}
    in_file = {}
    for d in result.definitions:
        in_file.setdefault(d.file, []).append(d)
    cache = {}

    def innermost(file, line):
        """The narrowest declaration whose span holds ``line`` of ``file``."""
        if (file, line) not in cache:
            spans = [d for d in in_file.get(file, ()) if d.line <= line <= d.end_line]
            cache[(file, line)] = min(
                spans, key=lambda d: (d.end_line - d.line, -d.line, d.id), default=None
            )
        return cache[(file, line)]

    sites = {s.id: s for s in result.call_sites}
    outcomes = Counter()
    by_rule = {}
    found = set()
    samples = {}
    # Why each expected call has no confirmed link, by engine outcome.
    near = {}
    for resolution in resolve_calls(result) if resolutions is None else resolutions:
        site = sites[resolution.call_id]
        # TypeScript private names: the index names `#m` as `m`. PHP callees
        # are written `$this->m`, `C::m` and `A\f`.
        name = re.split(r"::|\.|->|\\", site.callee)[-1].lstrip("#")
        keys = [
            (site.file, line, name)
            for line in range(site.line, site.end_line + 1)
            if (site.file, line, name) in positions
        ]
        ids = [i for i in (resolution.target_id, *resolution.candidates) if i]
        ours = [(by_id[i].file, by_id[i].line) for i in ids]
        targets = {t[:2] for k in keys for t in positions[k]}
        # A declaration's line can be that of its annotations or modifiers,
        # an oracle's that of its name: one inside the other is a match.
        targets |= {(d.file, d.line) for t in targets if (d := innermost(*t))}
        if resolution.rule_id == CALL_TS_DECLARATION_FILE and not (
            keys and ours[0] not in targets
        ):
            # A declaration file with no implementation analyzed beside it:
            # the call binds to what it declares, which is never confirmed.
            # A link the oracle names other targets for is contradicted.
            outcome = "declaration_file"
        elif resolution.status == "linked":
            if not keys:
                outcome = "unjudged" if site.file in indexed else "not_indexed"
            elif ours[0] in targets:
                outcome = "confirmed"
                found.update(
                    k
                    for k in keys
                    if any(
                        ours[0] == t[:2] or ours[0] == _at(innermost(*t[:2]))
                        for t in positions[k]
                    )
                )
            else:
                outcome = "contradicted"
        elif resolution.status == "ambiguous":
            outcome = (
                "ambiguous_unjudged"
                if not keys or not set(keys) & expected
                else "ambiguous_no_candidates"
                if not ours
                else "ambiguous_includes"
                if targets & set(ours)
                else "ambiguous_excludes"
            )
        else:
            outcome = (
                "unresolved_expected" if set(keys) & expected else "unresolved_unjudged"
            )
        outcomes[outcome] += 1
        if resolution.status == "linked":
            by_rule.setdefault(resolution.rule_id, Counter())[outcome] += 1
        for key in set(keys) & expected:
            near.setdefault(key, f"{resolution.status}:{resolution.reason or 'linked'}")
        if outcome in {"contradicted", "ambiguous_excludes", "unjudged"}:
            samples.setdefault(outcome, []).append(
                [site.file, site.line, site.callee, ours[:3], sorted(targets)[:3]]
            )
    found &= expected
    missed = sorted(expected - found)
    why = Counter(near.get(k, "no_call_site") for k in missed)
    judged = outcomes["confirmed"] + outcomes["contradicted"]
    report = {
        "expected": len(expected),
        **{k: outcomes[k] for k in sorted({"confirmed", "contradicted", *outcomes})},
        "missed": len(missed),
        "missed_by_engine_outcome": dict(sorted(why.items())),
        "precision": round(outcomes["confirmed"] / judged, 4) if judged else None,
        "recall": round(len(found) / len(expected), 4) if expected else None,
        "by_rule": {r: dict(sorted(c.items())) for r, c in sorted(by_rule.items())},
    }
    samples["missed"] = [[*k, near.get(k, "no_call_site")] for k in missed]
    return report, {k: v[:examples] for k, v in sorted(samples.items())}


def analyze(workspace, languages, exclude=()):
    import deepthought
    from deepthought.analysis.adapters.languages.typescript.modules import (
        with_compiler_modules,
    )

    result = deepthought.analyze_repository(
        Path(workspace).resolve(),
        repository_id="ground-truth",
        languages=tuple(languages),
        exclude=tuple(exclude),
        max_files=100_000,
        max_total_bytes=1_000_000_000,
    )
    # Imports, and the calls bound through them, as the engine resolves
    # them: JavaScript and TypeScript by the TypeScript compiler.
    return with_compiler_modules(result, Path(workspace).resolve())


def fetch(corpus, cache):
    """A clean checkout of the corpus's pinned commit under ``cache``."""
    target = Path(cache) / corpus["name"]
    if not (target / ".git").is_dir():
        target.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(target)], check=True)
        subprocess.run(
            ["git", "-C", str(target), "remote", "add", "origin", corpus["url"]],
            check=True,
        )
    head = subprocess.run(
        ["git", "-C", str(target), "rev-parse", "-q", "--verify", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if head != corpus["commit"]:
        subprocess.run(
            ["git", "-C", str(target), "fetch", "-q", "--depth", "1", "origin"]
            + [corpus["commit"]],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(target), "checkout", "-q", "--detach", "FETCH_HEAD"],
            check=True,
        )
    subprocess.run(
        ["git", "-C", str(target), "clean", "-qfdx"], check=True
    )  # Nothing but the pinned tree is analyzed.
    return target


def regressions(report, baseline):
    """Ways ``report`` is worse than ``baseline``; empty when no worse."""
    problems = []
    if report["contradicted"] > baseline["contradicted"]:
        problems.append(
            f"contradicted {baseline['contradicted']} -> {report['contradicted']}"
        )
    if report["confirmed"] < baseline["confirmed"]:
        problems.append(f"confirmed {baseline['confirmed']} -> {report['confirmed']}")
    for rule, counts in sorted(baseline.get("by_rule", {}).items()):
        now = report.get("by_rule", {}).get(rule, {})
        for outcome, worse in (("contradicted", int.__gt__), ("confirmed", int.__lt__)):
            before, after = counts.get(outcome, 0), now.get(outcome, 0)
            if worse(after, before):
                problems.append(f"{rule} {outcome} {before} -> {after}")
    if report["expected"] != baseline["expected"]:
        problems.append(
            f"expected {baseline['expected']} -> {report['expected']} "
            "(the truth file changed; update the baseline in the same commit)"
        )
    return problems


def impact_regressions(report, baseline):
    """Fewer oracle dependents reached, more wrong ones, or a changed truth."""
    problems = []
    if report["confirmed"] < baseline["confirmed"]:
        problems.append(f"confirmed {baseline['confirmed']} -> {report['confirmed']}")
    if report["extra"] > baseline["extra"]:
        problems.append(f"extra {baseline['extra']} -> {report['extra']}")
    if (report["seeds"], report["expected"]) != (
        baseline["seeds"],
        baseline["expected"],
    ):
        problems.append(
            f"seeds/expected {baseline['seeds']}/{baseline['expected']} -> "
            f"{report['seeds']}/{report['expected']} "
            "(the truth file changed; update the baseline in the same commit)"
        )
    return problems


CONTRACT_COUNTS = ("true_positive", "predicted", "labelled_in_scope")


def score_contracts(corpus, workspace):
    """Counts per link kind and level for one labelled contract corpus.

    Uses the ``all`` scope of tools/check_contracts_ground_truth.py (direct
    and gateway hops), with its false positives and negatives as examples.
    """
    import check_contracts_ground_truth

    labels = json.loads((CORPUS / corpus["labels"]).read_text("utf-8"))
    # A corpus can be one project of a repository holding several (a book's
    # chapters): it is analyzed on its own and its paths are relative to it.
    workspace = Path(workspace) / corpus.get("root", ".")
    report, samples = {}, {}
    for kind in corpus["kinds"]:
        scored = check_contracts_ground_truth.score(labels, workspace, kind=kind)
        report[kind] = {
            level: {k: scored["all"][level][k] for k in CONTRACT_COUNTS}
            for level in ("call_sites", "service_pairs")
        }
        samples[kind] = {
            level: {
                "false_positive": scored["all"][level]["false_positive"],
                "false_negative": scored["all"][level]["false_negative"],
            }
            for level in ("call_sites", "service_pairs")
        }
        if kind == "grpc":
            # Servers: labelled server locations with a HANDLES edge.
            # Streaming: labelled rpcs whose GrpcMethod carries the kind;
            # one read with another kind is wrong, one with none unread.
            servers, streaming = scored["servers"], scored["streaming"]
            report[kind]["servers"] = {
                "true_positive": servers["true_positive"],
                "predicted": servers["true_positive"],
                "labelled_in_scope": servers["labelled_in_scope"],
            }
            report[kind]["streaming"] = {
                "true_positive": streaming["true_positive"],
                "predicted": streaming["labelled"] - len(streaming["unread"]),
                "labelled_in_scope": streaming["labelled"],
            }
            samples[kind]["servers"] = {"false_negative": servers["false_negative"]}
            samples[kind]["streaming"] = {
                "wrong": streaming["wrong"],
                "unread": streaming["unread"],
            }
    return report, samples


def score_routes(corpus, workspace, examples=10):
    """The routes and GraphQL root fields the engine reads, against labels
    taken from a source the code does not produce (an API spec, a committed
    generated schema).

    HTTP routes match on method and path (``{var}`` for any parameter); a
    GraphQL field is found only when a resolver ``HANDLES`` it. *extra* is
    what the engine reads that the labels do not list, apart from
    ``neutral_http`` entries (real routes beyond the spec).
    """
    import asyncio

    from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

    labels = json.loads((CORPUS / corpus["labels"]).read_text("utf-8"))
    tool = ServiceContractTool(Path(workspace))
    output = asyncio.run(tool.analyze("routes"))
    _, routes, _, _, _ = tool.last_facts
    read_http = {(m, r.path) for r in routes for m in r.methods}
    fields = {
        n.properties["qualified_name"]: n.properties["name"]
        for n in output.nodes
        if "GraphqlField" in n.labels
    }
    handled = {
        fields[r.target_match["qualified_name"]]
        for r in output.relationships
        if r.type == "HANDLES" and r.target_match.get("qualified_name") in fields
    }
    report, samples = {}, {}
    for kind, expected, read, neutral in (
        (
            "http",
            {tuple(x) for x in labels.get("http", ())},
            read_http,
            {tuple(x) for x in labels.get("neutral_http", ())},
        ),
        ("graphql", set(labels.get("graphql", ())), handled, set()),
    ):
        if not expected:
            continue
        extra = read - expected - neutral
        report[kind] = {
            "expected": len(expected),
            "found": len(expected & read),
            "extra": len(extra),
        }
        samples[kind] = {
            "missed": sorted(expected - read)[:examples],
            "extra": sorted(extra)[:examples],
        }
    return report, samples


def route_regressions(report, baseline):
    """Fewer labelled routes or fields read, more unlabelled ones, or
    changed labels, per kind."""
    problems = []
    for kind, before in sorted(baseline.items()):
        after = report.get(kind)
        if after is None:
            problems.append(f"{kind}: no longer scored")
            continue
        if after["found"] < before["found"]:
            problems.append(f"{kind} found {before['found']} -> {after['found']}")
        if after["extra"] > before["extra"]:
            problems.append(f"{kind} extra {before['extra']} -> {after['extra']}")
        if after["expected"] != before["expected"]:
            problems.append(
                f"{kind} expected {before['expected']} -> {after['expected']} "
                "(the labels changed; update the baseline in the same commit)"
            )
    return problems


TABLE_LANGUAGES = {"ruby": (".rb", "::"), "php": (".php", "\\")}
# Mongoose models have no class: a model is ``file::Name``, the file that
# declares it and the name it is declared under.
MONGOOSE_LANGUAGES = ("javascript", "typescript")


def score_tables(corpus, workspace, examples=10, cache=None):
    """The table each model class maps to, against labels from the ORM's own
    rules: ActiveRecord's (tools/rails_table_oracle.rb) or, for Doctrine,
    the entity metadata checked against the schema its migrations build
    (tools/doctrine_table_oracle.php).

    A model is *found* when the engine maps it to the labelled table and to
    no other but its labelled join tables, *wrong* when it maps it to any
    other table, and *missed* when it does not map it to its table. *extra*
    is a model the engine maps that the labels neither list nor set aside
    under ``not_counted``. The engine runs with its defaults, file limit
    included, on the corpus's language only (``language``, Ruby by default).
    ``language: mongoose`` scores Mongoose models (tools/mongoose_collection_oracle.cjs)
    on JavaScript and TypeScript, each named ``file::Model``.
    """
    import asyncio

    from deepthought.analysis.tools.data_contracts.tool import DataContractTool

    labels = json.loads((CORPUS / corpus["labels"]).read_text("utf-8"))
    language = corpus.get("language", "ruby")
    if language == "sql-statements":
        return score_sql_statements(labels, examples)
    if language == "mongodb":
        return score_driver_collections(labels, workspace, examples)
    if language == "knex":
        return score_knex_tables(labels, workspace, examples)
    if language == "go-sql":
        return score_go_sql_tables(labels, workspace, examples)
    if language == "python-orm":
        return score_line_tables(
            labels,
            workspace,
            examples,
            "data-contracts.",
            ["python"],
            table_indexes(corpus, workspace, cache),
        )
    if language in ("typeorm", "drizzle"):
        return score_line_tables(
            labels, workspace, examples, "data-contracts.", ["typescript"]
        )
    mongoose = language == "mongoose"
    languages = list(MONGOOSE_LANGUAGES) if mongoose else [language]
    suffix, separator = (None, None) if mongoose else TABLE_LANGUAGES[language]
    output = asyncio.run(
        DataContractTool(Path(workspace)).analyze("tables", languages=languages)
    )
    nodes = {n.properties.get("qualified_name"): n for n in output.nodes}
    mapped = {}
    for r in output.relationships:
        if mongoose:
            source = nodes.get(r.source_match.get("qualified_name"))
            target = nodes.get(r.target_match.get("qualified_name"))
            rule = str(r.properties.get("rule_id", ""))
            if (
                r.type == "MAPS_TO"
                and rule.startswith("data-contracts.mongoose")
                and source is not None
                and target is not None
            ):
                path = source.properties.get("file_path") or source.properties.get(
                    "path"
                )
                name = f"{path}::{r.properties.get('model')}"
                mapped.setdefault(name, set()).add(target.properties.get("name"))
            continue
        source = nodes.get(r.source_match.get("qualified_name"))
        target = nodes.get(r.target_match.get("qualified_name"))
        if (
            r.type != "MAPS_TO"
            or r.properties.get("member")
            or source is None
            or target is None
            or "Class" not in source.labels
            or not str(source.properties.get("file_path", "")).endswith(suffix)
        ):
            continue
        name = source.properties["name"].replace(".", separator)
        mapped.setdefault(name, set()).add(target.properties.get("name"))
    expected = {m["class"]: m["table"] for m in labels["models"]}
    allowed = {
        m["class"]: {m["table"], *m.get("join_tables", ())} for m in labels["models"]
    }
    ignored = {m["class"] for m in labels.get("not_counted", ())}
    found = sorted(
        c
        for c, t in expected.items()
        if t in mapped.get(c, ()) and not mapped[c] - allowed[c]
    )
    wrong = sorted(c for c in expected if mapped.get(c, set()) - allowed[c])
    # Mapped to nothing but its join tables.
    missed = sorted(
        c for c, t in expected.items() if not mapped.get(c, set()) - (allowed[c] - {t})
    )
    extra = sorted(c for c in mapped if c not in expected and c not in ignored)
    report = {
        "expected": len(expected),
        "found": len(found),
        "wrong": len(wrong),
        "missed": len(missed),
        "extra": len(extra),
    }
    samples = {
        "wrong": [[c, expected[c], sorted(mapped[c])] for c in wrong][:examples],
        "missed": [[c, expected[c]] for c in missed][:examples],
        "extra": [[c, sorted(mapped[c])] for c in extra][:examples],
    }
    return report, samples


def score_driver_collections(labels, workspace, examples=10):
    """MongoDB driver accesses, ``<handle>.collection('name')``, against
    labels read by hand (tools/mongodb_driver_labels.py).

    A labelled line is *found* when the engine's READS/WRITES edges made at
    that line name the labelled collection with exactly the labelled
    accesses, *wrong* when they name another collection or other accesses,
    and *missed* when there are none. *extra* is a line the engine reads
    that the labels neither list nor set aside under ``not_counted``.
    """
    import asyncio

    from deepthought.analysis.tools.data_contracts.tool import DataContractTool

    output = asyncio.run(
        DataContractTool(Path(workspace)).analyze(
            "tables", languages=list(MONGOOSE_LANGUAGES)
        )
    )
    nodes = {n.properties.get("qualified_name"): n for n in output.nodes}
    read = defaultdict(set)
    for r in output.relationships:
        if r.properties.get("rule_id") != "data-contracts.mongodb-collection":
            continue
        source = nodes.get(r.source_match.get("qualified_name"))
        if source is None:
            continue
        path = source.properties.get("file_path") or source.properties.get("path")
        line = r.properties.get("line")
        read[(path, line)].add((r.properties.get("collection"), r.type))
    expected = {
        (a["file"], a["line"]): {(a["collection"], kind) for kind in a["access"]}
        for a in labels["accesses"]
    }
    ignored = {(a["file"], a["line"]) for a in labels.get("not_counted", ())}
    found = sorted(k for k, v in expected.items() if read.get(k) == v)
    wrong = sorted(k for k, v in expected.items() if read.get(k) and read[k] != v)
    missed = sorted(k for k in expected if not read.get(k))
    extra = sorted(
        k
        for k in read
        if k not in expected and k not in ignored and labels.get("scope") != "labelled"
    )
    report = {
        "expected": len(expected),
        "found": len(found),
        "wrong": len(wrong),
        "missed": len(missed),
        "extra": len(extra),
    }
    samples = {
        "wrong": [[*k, sorted(expected[k]), sorted(read[k])] for k in wrong][:examples],
        "missed": [[*k, sorted(expected[k])] for k in missed][:examples],
        "extra": [[*k, sorted(read[k])] for k in extra][:examples],
    }
    return report, samples


def score_sql_statements(labels, examples=10):
    """The engine's SQL reader against labels from the database engines' own
    parsers (tools/sql_statement_truth.py), per statement.

    A statement is *found* when the reader gives exactly the labelled read
    and written tables (a table it writes is not also counted as read),
    *missed* when it gives none, and *wrong* otherwise. SQLite labels come
    from SQLite's authorizer, which does not report a table the query
    planner drops (an unused LEFT JOIN), so for SQLite a read the labels do
    not name is not judged.
    """
    from deepthought.analysis.tools.data_contracts.tables import (
        statement_tables,
        table_key,
    )

    found = wrong = missed = 0
    samples = {"wrong": [], "missed": [], "extra": []}
    for row in labels["statements"]:
        result = statement_tables(row["sql"])
        writes = {table_key(t) for t in result.writes}
        reads = {table_key(t) for t in result.reads} - writes
        expected_reads, expected_writes = set(row["reads"]), set(row["writes"])
        if row["engine"] == "sqlite":
            reads &= expected_reads | expected_writes
        where = f"{row['case']}:{row['name']}"
        if (reads, writes) == (expected_reads, expected_writes):
            found += 1
        elif not reads and not writes:
            missed += 1
            samples["missed"].append([where, row["reads"], row["writes"]])
        else:
            wrong += 1
            samples["wrong"].append(
                [where, row["reads"], row["writes"], sorted(reads), sorted(writes)]
            )
    report = {
        "expected": len(labels["statements"]),
        "found": found,
        "wrong": wrong,
        "missed": missed,
        "extra": 0,
    }
    return report, {k: v[:examples] for k, v in samples.items()}


def score_knex_tables(labels, workspace, examples=10):
    """Knex query-builder table accesses against labels read by hand
    (tools/knex_labels.py), per line: see ``score_line_tables``."""
    return score_line_tables(
        labels, workspace, examples, "data-contracts.knex", list(MONGOOSE_LANGUAGES)
    )


_TABLE_EDGES = frozenset({"READS", "WRITES", "DECLARES"})


def score_go_sql_tables(labels, workspace, examples=10):
    """SQL that Go code runs, against labels from sqlc's own analysis
    (tools/sqlc_table_labels.py) or read by hand, per line: see
    ``score_line_tables``. The module's dependencies are downloaded first
    (``go mod download``, which builds and runs nothing), because the
    engine types calls against them."""
    for mod in sorted(Path(workspace).rglob("go.mod")):
        subprocess.run(
            ["go", "mod", "download"],
            cwd=mod.parent,
            env={**os.environ, "GOFLAGS": "-mod=mod", "GOWORK": "off"},
            check=True,
            capture_output=True,
        )
    return score_line_tables(
        labels, workspace, examples, "data-contracts.go-sql", ["go"]
    )


def engine_indexes(corpus, workspace, cache, languages, repository_id="ground-truth"):
    """The corpus's SCIP indexes for ``languages``, built by the engine's own
    pinned indexers (``deepthought index-scip``'s ``index_workspace``) and
    ingested as ``deepthought index`` ingests them. They are kept under
    ``cache``, keyed by the corpus commit and the indexer versions, and
    checked against their receipts when reused. A missing or failing indexer
    stops the check: scores would otherwise drop as if the engine had
    regressed."""
    from deepthought.analysis.tools.scip.indexers import (
        LANGUAGE_INDEXERS,
        failed_files,
        index_workspace,
        ingest_indexed,
    )

    versions = "-".join(
        sorted(
            {
                f"{LANGUAGE_INDEXERS[lang].name}-{LANGUAGE_INDEXERS[lang].version}"
                for lang in languages
            }
        )
    )
    directory = (
        Path(cache).resolve()
        / "scip"
        / f"{corpus['name']}-{corpus['commit']}-{versions}"
    )
    saved = directory / "report.json"
    if saved.is_file():
        report = json.loads(saved.read_text("utf-8"))
    else:
        report = index_workspace(workspace, directory, languages=tuple(languages))
        failed = failed_files(report)
        if failed:
            raise RuntimeError(
                f"{corpus['name']}: {len(failed)} files have no SCIP index "
                f"because an indexer is missing or failed ({sorted(set(failed.values()))})"
            )
        staged = saved.with_suffix(".tmp")
        staged.write_text(json.dumps(report), "utf-8")
        staged.replace(saved)
    return ingest_indexed(report, repository_id, workspace)


def scip_languages(corpus):
    """The languages of a calls corpus that the engine indexes with SCIP."""
    from deepthought.analysis.tools.scip.indexers import LANGUAGE_INDEXERS

    return tuple(lang for lang in corpus["languages"] if lang in LANGUAGE_INDEXERS)


# Table corpora whose engine rules read names through SCIP indexes, and the
# languages to index: the scorer runs the engine as `deepthought index` does.
SCIP_TABLE_LANGUAGES = {"python-orm": ("python",)}


def table_indexes(corpus, workspace, cache):
    """The table corpus's SCIP indexes (``engine_indexes``), or () for a
    corpus whose rules read none."""
    languages = SCIP_TABLE_LANGUAGES.get(corpus.get("language"), ())
    if not languages or cache is None:
        return ()
    return engine_indexes(corpus, workspace, cache, languages, "tables")


def score_line_tables(
    labels, workspace, examples, rule_prefix, languages, scip_indexes=()
):
    """Table accesses per line against labels.

    A labelled line is *found* when the engine's READS/WRITES/DECLARES edges
    of rules starting with ``rule_prefix`` made at that line name exactly
    the labelled (table, access) pairs, *wrong* when they name any other,
    and *missed* when there are none. *extra* is a line the engine reads
    that the labels neither list nor set aside under ``not_counted``; labels
    with ``"scope": "labelled"`` are a sample, so they count no extra.
    """
    import asyncio

    from deepthought.analysis.tools.data_contracts.tool import DataContractTool

    output = asyncio.run(
        DataContractTool(Path(workspace)).analyze(
            "tables", languages=languages, scip_indexes=scip_indexes
        )
    )
    nodes = {n.properties.get("qualified_name"): n for n in output.nodes}
    read = defaultdict(set)
    for r in output.relationships:
        if not str(r.properties.get("rule_id", "")).startswith(rule_prefix):
            continue
        # Only table edges: the labels give each line's tables, and column
        # edges (READS_COLUMN, WRITES_COLUMN) are scored on their own.
        if r.type not in _TABLE_EDGES:
            continue
        source = nodes.get(r.source_match.get("qualified_name"))
        target = nodes.get(r.target_match.get("qualified_name"))
        if source is None or target is None:
            continue
        path = source.properties.get("file_path") or source.properties.get("path")
        table = r.properties.get("table") or target.properties.get("name")
        read[(path, r.properties.get("line"))].add((table, r.type))
    expected = {
        (a["file"], a["line"]): {tuple(t) for t in a["tables"]}
        for a in labels["accesses"]
    }
    ignored = {tuple(x) for x in labels.get("not_counted", ())}
    found = sorted(k for k, v in expected.items() if read.get(k) == v)
    wrong = sorted(k for k, v in expected.items() if read.get(k) and read[k] != v)
    missed = sorted(k for k in expected if not read.get(k))
    extra = sorted(
        k
        for k in read
        if k not in expected and k not in ignored and labels.get("scope") != "labelled"
    )
    report = {
        "expected": len(expected),
        "found": len(found),
        "wrong": len(wrong),
        "missed": len(missed),
        "extra": len(extra),
    }
    samples = {
        "wrong": [[*k, sorted(expected[k]), sorted(read[k])] for k in wrong][:examples],
        "missed": [[*k, sorted(expected[k])] for k in missed][:examples],
        "extra": [[*k, sorted(read[k])] for k in extra][:examples],
    }
    return report, samples


def score_messages(corpus, workspace, examples=10):
    """Message destinations against hand labels (evals/ground_truth/messages).

    Each label is one publish or consume site: the destinations it names
    (``destinations``), or ``unresolved`` when no static reading can name
    one (a flag, the environment, a server-named queue), or ``none`` when
    the line sends and receives nothing (a TopicPartition given to an offset
    call). A label may accept the site at nearby lines (``also_at``), where
    the call and its literal start on different lines.

    *found* counts the labelled (site, destination) pairs the engine reports.
    *wrong* is an endpoint at a labelled line that names a destination the
    label does not, or any endpoint at an ``unresolved`` or ``none`` line.
    *extra* is an endpoint at a line the labels do not list (outside
    ``not_counted``): every broker site under the corpus root is labelled.
    """
    import asyncio

    from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

    tool = ServiceContractTool(Path(workspace))
    asyncio.run(tool.analyze("messages"))
    endpoints, _unread = tool.last_messages
    labels = json.loads((CORPUS / corpus["labels"]).read_text("utf-8"))
    at = {}
    for site in labels["sites"]:
        for line in [site["line"], *site.get("also_at", ())]:
            at[(site["file"], line)] = site

    def counted(file, line):
        for entry in labels.get("not_counted", ()):
            if entry["line"] is None:
                if file == entry["file"] or file.startswith(entry["file"] + "/"):
                    return False
            elif (file, line) == (entry["file"], entry["line"]):
                return False
        return True

    expected = {
        (site["file"], site["line"], site["role"], site["broker"], d)
        for site in labels["sites"]
        for d in site.get("destinations", ())
    }
    found, wrong, extra = set(), [], []
    for e in endpoints:
        if not counted(e.file, e.line):
            continue
        site = at.get((e.file, e.line))
        got = [e.file, e.line, e.role, e.broker, e.destination]
        if site is None:
            extra.append(got)
            continue
        key = (site["file"], site["line"], e.role, e.broker, e.destination)
        if key in expected:
            found.add(key)
        else:
            reason = (
                "none"
                if "none" in site
                else "unresolved"
                if "unresolved" in site
                else "other destination"
            )
            wrong.append(got + [reason])
    missed = sorted(expected - found)
    report = {
        "expected": len(expected),
        "found": len(found),
        "wrong": len(wrong),
        "extra": len(extra),
        "unresolved_sites": sum("unresolved" in s for s in labels["sites"]),
    }
    samples = {
        "missed": [list(m) for m in missed[:examples]],
        "wrong": sorted(wrong)[:examples],
        "extra": sorted(extra)[:examples],
    }
    return report, samples


def table_regressions(report, before):
    """Fewer models found, more wrong or extra ones, or changed labels."""
    problems = [
        f"{metric} {before[metric]} -> {report[metric]}"
        for metric, higher in (("found", True), ("wrong", False), ("extra", False))
        if (
            report[metric] < before[metric]
            if higher
            else report[metric] > before[metric]
        )
    ]
    if report["expected"] != before["expected"]:
        problems.append(
            f"expected {before['expected']} -> {report['expected']} (the labels "
            "changed; update the baseline in the same commit)"
        )
    return problems


def contract_regressions(report, baseline):
    """Fewer correct links, more wrong ones, or changed labels, per kind."""
    problems = []
    for kind, levels in sorted(baseline.items()):
        for level, before in sorted(levels.items()):
            after = report.get(kind, {}).get(level)
            if after is None:
                problems.append(f"{kind} {level}: no longer scored")
                continue
            wrong = (
                before["predicted"] - before["true_positive"],
                after["predicted"] - after["true_positive"],
            )
            if after["true_positive"] < before["true_positive"]:
                problems.append(
                    f"{kind} {level} correct "
                    f"{before['true_positive']} -> {after['true_positive']}"
                )
            if wrong[1] > wrong[0]:
                problems.append(f"{kind} {level} wrong {wrong[0]} -> {wrong[1]}")
            if after["labelled_in_scope"] != before["labelled_in_scope"]:
                problems.append(
                    f"{kind} {level} labelled {before['labelled_in_scope']} -> "
                    f"{after['labelled_in_scope']} (the labels changed; update "
                    "the baseline in the same commit)"
                )
    return problems


# What the contract scorer needs beyond the grammars: gateway routes in YAML.
CONTRACT_MODULES = ("yaml",)
CONTRACT_LANGUAGES = ("python", "typescript", "javascript", "go", "java")


def missing_requirements(manifest, names=(), scip=False):
    """Modules the selected corpora need that are not installed.

    A missing grammar or YAML reader does not fail analysis: files are
    reported unavailable and gateway routes unread, so scores drop as if the
    engine had regressed. ``check`` refuses to score instead.
    """
    import importlib.util

    from deepthought.analysis.tools.tree_sitter.syntax import LANGUAGES

    def selected(corpus):
        return not names or corpus["name"] in names

    modules = set()
    for corpus in manifest["corpora"] + manifest.get("declarations", []):
        if selected(corpus):
            modules.update(
                LANGUAGES[lang][1]
                for lang in corpus["languages"] + corpus.get("import_languages", [])
            )
    if any(
        selected(c)
        for c in [
            *manifest.get("contracts", ()),
            *manifest.get("routes", ()),
            *manifest.get("messages", ()),
        ]
    ):
        modules.update(CONTRACT_MODULES)
        modules.update(LANGUAGES[lang][1] for lang in CONTRACT_LANGUAGES)
    for corpus in manifest.get("tables", ()):
        if selected(corpus):
            language = corpus.get("language", "ruby")
            for lang in (
                MONGOOSE_LANGUAGES
                if language in {"mongoose", "mongodb", "knex"}
                else ("go",)
                if language == "go-sql"
                else ("python",)
                if language == "python-orm"
                else ("typescript",)
                if language in ("typeorm", "drizzle")
                else ()
                if language == "sql-statements"
                else (language,)
            ):
                modules.add(LANGUAGES[lang][1])
    from deepthought.analysis.tools.scip.indexers import LANGUAGE_INDEXERS, locate

    indexers = {
        LANGUAGE_INDEXERS[lang]
        for corpus in manifest.get("tables", ())
        if selected(corpus)
        for lang in SCIP_TABLE_LANGUAGES.get(corpus.get("language"), ())
    }
    if scip:
        indexers |= {
            LANGUAGE_INDEXERS[lang]
            for corpus in manifest["corpora"]
            if selected(corpus)
            for lang in scip_languages(corpus)
        }
    return sorted(m for m in modules if importlib.util.find_spec(m) is None) + sorted(
        f"{spec.name} {spec.version} (set {spec.environment_variable} or put it on PATH)"
        for spec in indexers
        if locate(spec) is None
    )


def declaration_regressions(report, baseline):
    """Fewer declarations found, more misread ones, or a changed truth."""
    problems = []
    for key, worse in (
        ("found", int.__lt__),
        ("kind_mismatch", int.__gt__),
        ("extra", int.__gt__),
    ):
        if worse(report[key], baseline[key]):
            problems.append(f"{key} {baseline[key]} -> {report[key]}")
    if report["expected"] != baseline["expected"]:
        problems.append(
            f"expected {baseline['expected']} -> {report['expected']} "
            "(the truth file changed; update the baseline in the same commit)"
        )
    return problems


def score_scip_calls(corpus, workspace, cache, result, expected, examples=10):
    """Calls as the engine binds them in production: TreeSitterTool's
    ``bind_calls`` over the corpus's SCIP indexes from the engine's own
    pinned indexers (``engine_indexes``), scored like the parser's, with
    impact over the same calls when the corpus has impact truth. Truth that
    the same indexer derived checks the binding, not the indexer; the
    compile oracles (go_compile_truth.py, ts_compile_truth.py,
    py_check_truth.py) judge the indexer."""
    # As TreeSitterTool binds them: pyright answers the Python calls the
    # index gets wrong.
    from deepthought.analysis.tools.tree_sitter.tool import _bind

    indexes = engine_indexes(corpus, workspace, cache, scip_languages(corpus))
    binding = _bind(result, indexes, workspace)
    report, samples = score(result, expected, examples, binding.resolutions)
    if "impact" in corpus:
        import impact_truth

        path = CORPUS / corpus["impact"]
        report["impact"], samples["impact"] = impact_truth.score(
            result,
            impact_truth.read(path),
            examples=examples,
            aliases=impact_truth.read_aliases(path),
            nodes=impact_truth.read_nodes(path),
            unjudged=impact_truth.read_unjudged(path),
            indexed=expected[1],
            fold_nested=bool({"typescript", "javascript"} & set(corpus["languages"])),
            resolutions=binding.resolutions,
        )
    return report, samples


def scip_regressions(report, baseline):
    """``regressions`` of the SCIP-bound calls, and of their impact."""
    problems = regressions(report, baseline)
    if "impact" in baseline and "impact" in report:
        problems += [
            "impact: " + p
            for p in impact_regressions(report["impact"], baseline["impact"])
        ]
    return problems


def check(names, cache, update=False, examples=10, scip=False):
    manifest = json.loads((CORPUS / "manifest.json").read_text("utf-8"))
    known = {
        entry["name"]
        for entries in manifest.values()
        if isinstance(entries, list)
        for entry in entries
        if isinstance(entry, dict) and "name" in entry
    }
    unknown = sorted(set(names) - known)
    if unknown:
        # A misspelled name would otherwise check nothing and pass.
        raise ValueError("no such corpus: " + ", ".join(unknown))
    missing = missing_requirements(manifest, names, scip)
    if missing:
        raise RuntimeError(
            "not installed: "
            + ", ".join(missing)
            + " (install the package with its `languages` extra); scores "
            "without them would read as regressions"
        )
    baseline_path = CORPUS / "baseline.json"
    baseline = json.loads(baseline_path.read_text("utf-8"))
    reports, failed = {}, False
    for corpus in manifest["corpora"]:
        if names and corpus["name"] not in names:
            continue
        workspace = fetch(corpus, cache)
        expected = read_truth(CORPUS / corpus["truth"])
        result = analyze(workspace, corpus["languages"], corpus.get("exclude", ()))
        report, samples = score(result, expected, examples)
        problems = (
            regressions(report, baseline[corpus["name"]])
            if (corpus["name"] in baseline and not update)
            else []
        )
        if "inherits" in corpus:
            inherits, inherit_samples = score_inherits(
                result, read_truth(CORPUS / corpus["inherits"]), examples
            )
            report["inherits"] = inherits
            samples["inherits"] = inherit_samples
            if not update and "inherits" in baseline.get(corpus["name"], {}):
                problems += [
                    "inherits: " + p
                    for p in regressions(inherits, baseline[corpus["name"]]["inherits"])
                ]
        if "imports" in corpus:
            # Imports may resolve to files of a language the call truth
            # leaves out (preact's hand-written .d.ts files).
            imports_of = result
            if "import_languages" in corpus:
                imports_of = analyze(
                    workspace, corpus["import_languages"], corpus.get("exclude", ())
                )
            imported, import_samples = score_imports(
                imports_of,
                read_truth(CORPUS / corpus["imports"]),
                workspace,
                corpus.get("imports_granularity") == "directory",
                examples,
            )
            report["imports"] = imported
            samples["imports"] = import_samples
            if not update and "imports" in baseline.get(corpus["name"], {}):
                problems += [
                    "imports: " + p
                    for p in regressions(imported, baseline[corpus["name"]]["imports"])
                ]
        if "impact" in corpus:
            import impact_truth

            path = CORPUS / corpus["impact"]
            impact, impact_samples = impact_truth.score(
                result,
                impact_truth.read(path),
                examples=examples,
                aliases=impact_truth.read_aliases(path),
                nodes=impact_truth.read_nodes(path),
                unjudged=impact_truth.read_unjudged(path),
                indexed=expected[1],
                fold_nested=bool(
                    {"typescript", "javascript"} & set(corpus["languages"])
                ),
            )
            report["impact"] = impact
            samples["impact"] = impact_samples
            if not update and "impact" in baseline.get(corpus["name"], {}):
                problems += [
                    "impact: " + p
                    for p in impact_regressions(
                        impact, baseline[corpus["name"]]["impact"]
                    )
                ]
        before = baseline.get(corpus["name"], {}).get("scip")
        if scip and scip_languages(corpus):
            report["scip"], samples["scip"] = score_scip_calls(
                corpus, workspace, cache, result, expected, examples
            )
            if not update and before is not None:
                problems += [
                    "scip: " + p for p in scip_regressions(report["scip"], before)
                ]
        failed |= bool(problems)
        reports[corpus["name"]] = {
            "commit": corpus["commit"],
            **report,
            "regressions": problems,
            "examples": samples,
        }
        if update:
            # Scored without the indexers, the SCIP baseline stays as it was.
            baseline[corpus["name"]] = (
                report
                if "scip" in report or before is None
                else {**report, "scip": before}
            )
    declared = baseline.setdefault("declarations", {})
    for corpus in manifest.get("declarations", ()):
        if names and corpus["name"] not in names:
            continue
        import c_declaration_truth

        workspace = fetch(corpus, cache)
        result = analyze(workspace, corpus["languages"])
        report, samples = c_declaration_truth.score(
            result, c_declaration_truth.read(CORPUS / corpus["truth"]), examples
        )
        problems = (
            declaration_regressions(report, declared[corpus["name"]])
            if (corpus["name"] in declared and not update)
            else []
        )
        if "imports" in corpus:
            # Imports may resolve to files of a language the call truth
            # leaves out (preact's hand-written .d.ts files).
            imports_of = result
            if "import_languages" in corpus:
                imports_of = analyze(
                    workspace, corpus["import_languages"], corpus.get("exclude", ())
                )
            imported, import_samples = score_imports(
                imports_of,
                read_truth(CORPUS / corpus["imports"]),
                workspace,
                examples=examples,
            )
            report["imports"] = imported
            samples = {"declarations": samples, "imports": import_samples}
            if not update and "imports" in declared.get(corpus["name"], {}):
                problems += [
                    "imports: " + p
                    for p in regressions(imported, declared[corpus["name"]]["imports"])
                ]
        if "calls" in corpus:
            called, call_samples = score(
                result, read_truth(CORPUS / corpus["calls"]), examples
            )
            report["calls"] = called
            samples = {
                **(samples if "declarations" in samples else {"declarations": samples}),
                "calls": call_samples,
            }
            if not update and "calls" in declared.get(corpus["name"], {}):
                problems += [
                    "calls: " + p
                    for p in regressions(called, declared[corpus["name"]]["calls"])
                ]
        failed |= bool(problems)
        reports[corpus["name"]] = {
            "commit": corpus["commit"],
            "declarations": report,
            "regressions": problems,
            "examples": samples,
        }
        if update:
            declared[corpus["name"]] = report
    contracts = baseline.setdefault("contracts", {})
    for corpus in manifest.get("contracts", ()):
        if names and corpus["name"] not in names:
            continue
        report, samples = score_contracts(corpus, fetch(corpus, cache))
        problems = (
            contract_regressions(report, contracts[corpus["name"]])
            if (corpus["name"] in contracts and not update)
            else []
        )
        failed |= bool(problems)
        reports[corpus["name"]] = {
            "commit": corpus["commit"],
            "contracts": report,
            "regressions": problems,
            "examples": samples,
        }
        if update:
            contracts[corpus["name"]] = report
    routed = baseline.setdefault("routes", {})
    for corpus in manifest.get("routes", ()):
        if names and corpus["name"] not in names:
            continue
        report, samples = score_routes(corpus, fetch(corpus, cache), examples)
        problems = (
            route_regressions(report, routed[corpus["name"]])
            if (corpus["name"] in routed and not update)
            else []
        )
        failed |= bool(problems)
        reports[corpus["name"]] = {
            "commit": corpus["commit"],
            "routes": report,
            "regressions": problems,
            "examples": samples,
        }
        if update:
            routed[corpus["name"]] = report
    tabled = baseline.setdefault("tables", {})
    for corpus in manifest.get("tables", ()):
        if names and corpus["name"] not in names:
            continue
        workspace = (
            None
            if corpus.get("language") == "sql-statements"
            # A corpus can be one package of a repository: it is analyzed
            # on its own and its paths are relative to it.
            else fetch(corpus, cache) / corpus.get("root", ".")
        )
        report, samples = score_tables(corpus, workspace, examples, cache)
        problems = (
            table_regressions(report, tabled[corpus["name"]])
            if (corpus["name"] in tabled and not update)
            else []
        )
        failed |= bool(problems)
        reports[corpus["name"]] = {
            "commit": corpus["commit"],
            "tables": report,
            "regressions": problems,
            "examples": samples,
        }
        if update:
            tabled[corpus["name"]] = report
    messaged = baseline.setdefault("messages", {})
    for corpus in manifest.get("messages", ()):
        if names and corpus["name"] not in names:
            continue
        workspace = fetch(corpus, cache) / corpus.get("root", ".")
        report, samples = score_messages(corpus, workspace, examples)
        problems = (
            table_regressions(report, messaged[corpus["name"]])
            if (corpus["name"] in messaged and not update)
            else []
        )
        failed |= bool(problems)
        reports[corpus["name"]] = {
            "commit": corpus["commit"],
            "messages": report,
            "regressions": problems,
            "examples": samples,
        }
        if update:
            messaged[corpus["name"]] = report
    if update:
        baseline_path.write_text(json.dumps(baseline, indent=2, sort_keys=True) + "\n")
    return reports, failed


# Lines that can hold an import's module: a module named elsewhere (a
# Python `click.echo(...)`) is a use, not an import.
_IMPORT_LINE = {
    "python": re.compile(r"^\s*(?:from|import)\s"),
    "typescript": re.compile(r"\b(?:from|import|require)\b"),
    "javascript": re.compile(r"\b(?:from|import|require)\b"),
    "go": re.compile(r"^\s*(?:import\s+)?(?:[\w.]+\s+)?\"[^\"]*\"\s*(?://.*)?$"),
}
_RELATIVE_IMPORT = re.compile(r"^\s*from\s+(\.+)([\w.]*)\s+import\b")


def _without_version(symbol):
    """A SCIP symbol without backticks or its package version: an indexer can
    name one package with two versions (scip-python: the installed version
    for some references, the commit for definitions)."""
    parts = symbol.replace("`", "").split(" ", 4)
    if len(parts) == 5:
        del parts[3]
    return " ".join(parts)


def derive_imports(workspace, index, language, directory=False):
    """Expected import targets from an index's module references.

    On each line holding a reference to a module or package symbol, the
    rightmost such reference (the innermost module of a dotted path) names
    what the import statement imports: the files that define that symbol
    (their directories when ``directory``, as for Go packages), or
    ``external`` when the repository defines none. scip-python names a
    relative import's module without its package, so for Python the module
    is rebuilt from the leading dots and the importing module's own name.

    Returns calls-format truth keyed by ``(file, line, "import")``.
    """
    from deepthought.analysis.tools.scip.proto import scip_pb2

    workspace = Path(workspace)
    index_data = scip_pb2.Index()
    index_data.ParseFromString(Path(index).read_bytes())
    defined, own = {}, {}
    for document in index_data.documents:
        for occurrence in document.occurrences:
            if occurrence.symbol_roles & 1:
                symbol = _without_version(occurrence.symbol)
                defined.setdefault(symbol, set()).add(document.relative_path)
                if symbol.endswith("/__init__:"):
                    own.setdefault(document.relative_path, symbol)

    def module(symbol):
        return not symbol.startswith("local ") and symbol.endswith(("/", ":"))

    def absolute(symbol, file, text):
        match = _RELATIVE_IMPORT.match(text)
        if not match or file not in own:
            return symbol
        head, tail = own[file].rsplit(" ", 1)
        package = tail[: -len("/__init__:")].split(".")
        if not file.endswith("__init__.py"):
            package = package[:-1]
        package = package[: len(package) - (len(match.group(1)) - 1)]
        name = ".".join(package + ([match.group(2)] if match.group(2) else []))
        return f"{head} {name}/__init__:"

    statement = _IMPORT_LINE[language]
    expected = {}
    for document in index_data.documents:
        file = document.relative_path
        if file.startswith("../"):
            continue  # Generated outside the repository (scip-go's build cache).
        rightmost = {}
        for occurrence in document.occurrences:
            if occurrence.symbol_roles & 1 or not module(occurrence.symbol):
                continue
            line = occurrence.range[0] + 1
            column = occurrence.range[1]
            if line not in rightmost or column > rightmost[line][0]:
                rightmost[line] = (column, occurrence.symbol)
        if not rightmost:
            continue
        try:
            text = (workspace / file).read_text("utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            text = []
        for line, (_, symbol) in rightmost.items():
            if line > len(text) or not statement.search(text[line - 1]):
                continue  # A module named in code, not in an import.
            symbol = _without_version(symbol)
            if language == "python" and line <= len(text):
                symbol = absolute(symbol, file, text[line - 1])
            targets = defined.get(symbol, set())
            if directory:
                targets = {Path(t).parent.as_posix() for t in targets}
            expected[(file, line, "import")] = (
                {(t, 0, "module") for t in targets}
                if targets
                else {("-", 0, "external")}
            )
    indexed = {
        document.relative_path
        for document in index_data.documents
        if not document.relative_path.startswith("../")
    }
    return expected, indexed


def score_imports(result, truth, workspace, directory=False, examples=10):
    """Import resolutions judged against module-reference truth.

    An import statement is judged by the truth lines it spans. It is
    *confirmed* when it links to an expected target, *contradicted* when it
    links only elsewhere while the truth names a repository target,
    *linked_external* when it links but the oracle says the module is
    outside the repository. Recall is over truth lines with a repository
    target: found when an import spanning the line links to one of them.
    """
    from deepthought.analysis.tools.tree_sitter.imports import resolve_imports

    expected, indexed = truth
    # JavaScript and TypeScript imports as the engine resolves them: by the
    # TypeScript compiler (deepthought.analysis.adapters.languages.typescript.modules).
    resolutions = resolve_imports(result)
    imports = {i.id: i for i in result.imports}
    counts = Counter()
    found = set()
    samples = {"contradicted": [], "linked_external": [], "missed": []}
    for resolution in resolutions:
        item = imports[resolution.import_id]
        if item.file not in indexed:
            counts["not_indexed"] += 1
            continue
        keys = [
            (item.file, n, "import")
            for n in range(item.line, item.end_line + 1)
            if (item.file, n, "import") in expected
        ]
        if not keys:
            counts[f"{resolution.status}_unjudged"] += 1
            continue
        want = {t[0] for key in keys for t in expected[key] if t[2] == "module"}
        got = {link.target_file for link in resolution.links}
        if directory:
            got = {Path(t).parent.as_posix() for t in got}
        if resolution.status != "linked":
            counts[f"{resolution.status}_{'expected' if want else 'external'}"] += 1
        elif not want:
            counts["linked_external"] += 1
            samples["linked_external"].append([item.file, item.line, item.specifier])
        elif got & want:
            counts["confirmed"] += 1
            found.update(k for k in keys if {t[0] for t in expected[k]} & got)
        else:
            counts["contradicted"] += 1
            samples["contradicted"].append(
                [item.file, item.line, item.specifier, sorted(got), sorted(want)]
            )
    repository = {
        key
        for key, targets in expected.items()
        if any(t[2] == "module" for t in targets)
    }
    samples["missed"] = [list(k[:2]) for k in sorted(repository - found)]
    for name in samples:
        samples[name] = samples[name][:examples]
    judged = counts["confirmed"] + counts["contradicted"] + counts["linked_external"]
    report = {
        "expected": len(repository),
        "confirmed": counts["confirmed"],
        "contradicted": counts["contradicted"] + counts["linked_external"],
        **{
            k: v
            for k, v in sorted(counts.items())
            if k not in {"confirmed", "contradicted"}
        },
        "precision": round(counts["confirmed"] / judged, 4) if judged else None,
        "recall": round(len(found) / len(repository), 4) if repository else None,
    }
    return report, samples


def score_inherits(result, truth, examples=10):
    """Judge every INHERITS_FROM link (declared bases; not Rust impls).

    A link is judged when its subtype is a subtype in the truth: confirmed
    when its target is one of the truth's supertypes, contradicted
    otherwise. Recall is the share of in-repository truth edges the links
    reach.
    """
    from deepthought.analysis.tools.tree_sitter.inheritance import resolve_supertypes

    positions, _ = truth
    by_id = {d.id: d for d in result.definitions}
    in_file = {}
    for d in result.definitions:
        in_file.setdefault(d.file, []).append(d)

    def innermost(file, line, name=None):
        """The narrowest declaration spanning the line, preferring ``name``."""
        spans = [d for d in in_file.get(file, ()) if d.line <= line <= d.end_line]
        named = [d for d in spans if d.symbol.split(".")[-1] == name]
        return min(
            named or spans,
            key=lambda d: (d.end_line - d.line, -d.line, d.id),
            default=None,
        )

    def matches(definition, file, line):
        return (definition.file, definition.line) == (file, line) or (
            innermost(file, line) is definition
        )

    subtype_key = {}
    for key in positions:
        owner = innermost(*key)
        if owner is not None:
            subtype_key[owner.id] = key
    expected = {
        (key, target[:2])
        for key, targets in positions.items()
        for target in targets
        if target[2] == "type"
    }
    bases = {b.id: b for b in result.supertypes}
    outcomes, found, samples = Counter(), set(), {}
    for resolution in resolve_supertypes(result):
        if resolution.status != "linked":
            outcomes[f"{resolution.status}"] += 1
            continue
        item = bases[resolution.call_id]
        key = subtype_key.get(item.owner_id)
        target = by_id[resolution.target_id]
        hits = [
            t
            for t in positions.get(key, ())
            if t[2] == "type" and matches(target, *t[:2])
        ]
        if key is None or (not hits and any(t[2] == "unknown" for t in positions[key])):
            outcome = "unjudged"
        elif hits:
            outcome = "confirmed"
            found.update((key, t[:2]) for t in hits)
        else:
            outcome = "contradicted"
            samples.setdefault(outcome, []).append(
                [item.file, item.line, item.name, [target.file, target.line]]
            )
        outcomes[outcome] += 1
    # An indexer may omit an intermediate edge (scip-typescript records no
    # interface `extends`), leaving an ancestor that looks direct: it counts
    # as found when the engine's own links reach it.
    links = {}
    for resolution in resolve_supertypes(result):
        if resolution.status == "linked":
            owner = bases[resolution.call_id].owner_id
            links.setdefault(owner, set()).add(resolution.target_id)
    owners = {key: owner for owner, key in subtype_key.items()}
    for key, target in expected - found:
        reached, frontier = set(), [owners.get(key)]
        while frontier:
            for nxt in links.get(frontier.pop(), ()):
                if nxt not in reached:
                    reached.add(nxt)
                    frontier.append(nxt)
        if any(matches(by_id[d], *target) for d in reached):
            found.add((key, target))
    judged = outcomes["confirmed"] + outcomes["contradicted"]
    missed = sorted(expected - found)
    samples["missed"] = [[*k, list(t)] for k, t in missed]
    report = {
        "expected": len(expected),
        **{k: outcomes[k] for k in sorted({"confirmed", "contradicted", *outcomes})},
        "missed": len(missed),
        "precision": round(outcomes["confirmed"] / judged, 4) if judged else None,
        "recall": round(len(found) / len(expected), 4) if expected else None,
    }
    return report, {k: v[:examples] for k, v in sorted(samples.items())}


def call_rules():
    """The evidence rules call resolution can name."""
    from deepthought.analysis.tools.tree_sitter import calls
    from deepthought.core.tools.evidence import registered_rules

    rules = registered_rules()
    return sorted(
        {
            value
            for name, value in vars(calls).items()
            if name.isupper() and isinstance(value, str) and value in rules
        }
        # Imported for use, or rules of impls, not of calls.
        - {
            calls.PYTHON_FROM_IMPORT_SUBMODULE,
            calls.RUST_IMPL_TYPE,
            calls.RUST_IMPL_TRAIT,
        }
    )


def rule_coverage(reports):
    """Confirmed and contradicted links per call rule across all corpora.

    A rule with no confirmed link is not verified by the corpus: breaking it
    would go unnoticed here.
    """
    totals = {rule: Counter() for rule in call_rules()}
    for report in reports.values():
        for rule, counts in report.get("by_rule", {}).items():
            totals.setdefault(rule, Counter()).update(counts)
        for rule, counts in report.get("scip", {}).get("by_rule", {}).items():
            totals.setdefault(rule, Counter()).update(counts)
    return {
        "rules": {
            rule: {k: c.get(k, 0) for k in ("confirmed", "contradicted")}
            for rule, c in sorted(totals.items())
        },
        "unverified": sorted(r for r, c in totals.items() if not c.get("confirmed")),
    }


# Per layer, the counts a PR summary shows: (metric, higher is better).
SUMMARY_METRICS = {
    "calls": (("confirmed", True), ("contradicted", False), ("recall", True)),
    "inherits": (("confirmed", True), ("contradicted", False)),
    "imports": (("confirmed", True), ("contradicted", False)),
    "impact": (
        ("confirmed", True),
        ("extra", False),
        ("recall", True),
        ("precision", True),
    ),
    "declarations": (("found", True), ("kind_mismatch", False), ("extra", False)),
    "contracts": (("true_positive", True), ("false_positive", False)),
    "routes": (("found", True), ("extra", False), ("expected", True)),
    "tables": (("found", True), ("wrong", False), ("extra", False)),
    "messages": (("found", True), ("wrong", False), ("extra", False)),
}


def _contract_totals(report):
    """Call-site links summed over link kinds: (true positives, false ones)."""
    true = predicted = 0
    for levels in report.values():
        counts = levels.get("call_sites", {})
        true += counts.get("true_positive", 0)
        predicted += counts.get("predicted", 0)
    return {"true_positive": true, "false_positive": predicted - true}


def summary(reports, baseline):
    """A Markdown table of every layer's scores against the baseline.

    ``check`` writes it to ``$GITHUB_STEP_SUMMARY`` when that is set, so each
    PR's run shows how call, impact and other scores moved, not only whether
    the gate passed. A changed value is shown with its difference in bold.
    """

    def layers(name, report, base):
        if "declarations" in report:
            before = base.get("declarations", {}).get(name) or {}
            yield "declarations", report["declarations"], before or None
            if "imports" in report["declarations"]:
                yield (
                    "imports",
                    report["declarations"]["imports"],
                    before.get("imports"),
                )
        elif "tables" in report:
            yield "tables", report["tables"], base.get("tables", {}).get(name)
        elif "messages" in report:
            yield "messages", report["messages"], base.get("messages", {}).get(name)
        elif "routes" in report:
            before = base.get("routes", {}).get(name, {})
            for kind, counts in sorted(report["routes"].items()):
                yield f"routes ({kind})", counts, before.get(kind)
        elif "contracts" in report:
            before = base.get("contracts", {}).get(name)
            yield (
                "contracts",
                _contract_totals(report["contracts"]),
                _contract_totals(before) if before else None,
            )
        else:
            yield "calls", report, base.get(name)
            for layer in ("inherits", "imports", "impact"):
                if layer in report:
                    yield layer, report[layer], base.get(name, {}).get(layer)
            if "scip" in report:
                before = base.get(name, {}).get("scip") or {}
                yield "calls (scip)", report["scip"], before or None
                if "impact" in report["scip"]:
                    yield (
                        "impact (scip)",
                        report["scip"]["impact"],
                        before.get("impact"),
                    )

    def cell(now, before):
        if now is None:
            return "–"
        if before is None or now == before:
            return f"{now}"
        delta = round(now - before, 4)
        return f"{now} (**{delta:+}**)"

    lines = [
        "### Ground truth against the baseline",
        "",
        "| Corpus | Layer | Scores |",
        "|---|---|---|",
    ]
    for name, report in reports.items():
        for layer, now, before in layers(name, report, baseline):
            values = ", ".join(
                f"{metric} {cell(now.get(metric), (before or {}).get(metric))}"
                for metric, _ in SUMMARY_METRICS[layer.split(" ")[0]]
            )
            lines.append(f"| {name} | {layer} | {values} |")
        if report.get("regressions"):
            lines.append(
                f"| {name} | **regressions** | "
                + "; ".join(report["regressions"])
                + " |"
            )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("derive")
    d.add_argument("workspace", type=Path)
    d.add_argument("index", type=Path)
    i = sub.add_parser("derive-inherits")
    i.add_argument("workspace", type=Path)
    i.add_argument("index", type=Path)
    m = sub.add_parser("derive-imports")
    m.add_argument("workspace", type=Path)
    m.add_argument("index", type=Path)
    m.add_argument("--language", required=True)
    m.add_argument("--directory", action="store_true", help="targets are packages")
    j = sub.add_parser("derive-java")
    j.add_argument("workspace", type=Path)
    j.add_argument("--java", default="java")
    j.add_argument("--bases", action="store_true")
    j.add_argument(
        "--chains", action="store_true", help="this(...) and super(...) only"
    )
    j.add_argument(
        "--recovered",
        action="store_true",
        help="calls bound by error recovery, to every overload they could take",
    )
    s = sub.add_parser("score")
    s.add_argument("workspace", type=Path)
    s.add_argument("truth", type=Path)
    s.add_argument("--language", action="append", required=True)
    s.add_argument("--exclude", action="append", default=[])
    s.add_argument(
        "--scip",
        action="append",
        type=Path,
        default=[],
        help="Bind calls from this SCIP index of the workspace (repeatable)",
    )
    s.add_argument(
        "--disagreements",
        type=Path,
        help="With --scip: write call sites where SCIP and parser targets differ",
    )
    s.add_argument(
        "--impact",
        type=Path,
        help="Also score impact against this impact truth (impact_truth.py)",
    )
    c = sub.add_parser("check")
    c.add_argument("--corpus", action="append", default=[])
    c.add_argument("--cache", type=Path, default=Path(".ground-truth-cache"))
    c.add_argument("--update-baseline", action="store_true")
    c.add_argument(
        "--scip",
        action="store_true",
        help="also score calls as the engine binds them from its own SCIP "
        "indexes (needs the pinned indexers)",
    )
    for p in (s, c):
        p.add_argument("--examples", type=int, default=10)
    args = parser.parse_args(argv)
    if args.command == "derive":
        write_truth(*derive(args.workspace, args.index), sys.stdout)
        return 0
    if args.command == "derive-inherits":
        write_truth(*derive_inherits(args.workspace, args.index), sys.stdout)
        return 0
    if args.command == "derive-imports":
        write_truth(
            *derive_imports(args.workspace, args.index, args.language, args.directory),
            sys.stdout,
        )
        return 0
    if args.command == "derive-java":
        write_truth(
            *derive_java(
                args.workspace, args.java, args.bases, args.chains, args.recovered
            ),
            sys.stdout,
        )
        return 0
    if args.command == "score":
        result = analyze(args.workspace, args.language, args.exclude)
        resolutions = None
        if args.scip:
            # Calls bound from SCIP indexes of the workspace. Truth derived
            # from the same indexer checks the binding, not the indexer.
            import deepthought
            from deepthought.analysis.tools.tree_sitter.tool import _bind

            binding = _bind(
                result,
                [
                    (deepthought.ingest_scip(path, repository_id="truth"), "-")
                    for path in args.scip
                ],
                args.workspace,
            )
            resolutions = binding.resolutions
            if args.disagreements is not None:
                args.disagreements.write_text(
                    "".join(
                        row + "\n"
                        for row in (
                            "# " + "\t".join(DISAGREEMENT_COLUMNS),
                            *(d.row() for d in binding.disagreements),
                        )
                    ),
                    "utf-8",
                )
        truth = read_truth(args.truth)
        report, samples = score(result, truth, args.examples, resolutions)
        if args.impact is not None:
            import impact_truth

            report["impact"], samples["impact"] = impact_truth.score(
                result,
                impact_truth.read(args.impact),
                examples=args.examples,
                aliases=impact_truth.read_aliases(args.impact),
                nodes=impact_truth.read_nodes(args.impact),
                unjudged=impact_truth.read_unjudged(args.impact),
                indexed=truth[1],
                fold_nested=bool({"typescript", "javascript"} & set(args.language)),
                resolutions=resolutions,
            )
        print(json.dumps({**report, "examples": samples}, indent=2))
        return 0
    baseline = json.loads((CORPUS / "baseline.json").read_text("utf-8"))
    try:
        reports, failed = check(
            set(args.corpus),
            args.cache,
            args.update_baseline,
            args.examples,
            args.scip,
        )
    except (RuntimeError, ValueError) as error:
        print(f"ground_truth check: {error}", file=sys.stderr)
        return 2
    coverage = rule_coverage(reports)
    print(json.dumps({"corpora": reports, "rule_coverage": coverage}, indent=2))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write(summary(reports, baseline))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
