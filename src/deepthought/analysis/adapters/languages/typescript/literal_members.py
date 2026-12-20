"""Global symbols for the members of object type literals an alias writes
inside an intersection or union.

scip-typescript gives an object type literal a global symbol only where it
is a type alias's whole type (``Alias#typeLiteral0:name.``). A literal
inside an intersection or union (``type Row = Base & { name: string }``)
has its members named with a symbol local to each file: the declaration
gets one, and each file reading the member gets another, so nothing joins
a read to the member it reads and the member is no field of the graph.

The TypeScript checker knows which member each name resolves to
(``facts.literal_members``). For every occurrence of a local symbol that the
checker resolves to such a member, this pass writes the global symbol the
member would have as a member of its alias (``Alias#name.``, the alias's
own symbol and a term descriptor), so the declaration becomes a field of
the alias and every read or write of it, in any file, names it. Occurrences
the indexer did not write are not added, and a name the indexer gave a
global symbol is left as it is.

A key of an object literal the checker finds naming a member as a
condition on it (a query filter: the literal's type maps the member to a
value type it could not hold) is marked as reading the member, SCIP's
ReadAccess role (``_mark_conditions``), so it is not taken for a write.

A property of an object literal that the checker makes a member of a
type (a class built from a schema object, ``type T = Infer<typeof s>``)
and every name resolving to it take the symbol the property would have as
that type's member (``Type#name.``) the same way (``_name_derived``).
"""

from collections import defaultdict
import re
import subprocess

from deepthought.analysis.tools.scip.contributions import IndexPass

from .facts import TypeScriptMissing, literal_members, sharing_literal_members

# SCIP descriptor names outside this set are written in backticks.
_SIMPLE = re.compile(r"[A-Za-z0-9_+$-]+")


def _term(name):
    if _SIMPLE.fullmatch(name):
        return f"{name}."
    return "`" + name.replace("`", "``") + "`."


# A scip-typescript symbol of a file's declaration: the package, the
# file's path in it (its directories, then the file name in backticks).
_FILE_SYMBOL = re.compile(r"^(scip-typescript \S+ \S+ \S+ )((?:[^ `/]+/)*)`([^`]+)`/")


def _files_named(documents):
    """{(directories, file name): {symbol prefix}} of the files the
    occurrences' symbols name: a file of another run of the indexer is
    named under that run's package, as this run refers to it."""
    found = {}
    for document in documents.values():
        for occurrence in document.occurrences:
            match = _FILE_SYMBOL.match(occurrence.symbol)
            if match:
                found.setdefault((match[2], match[3]), set()).add(match[1])
    return found


def _alias_symbol(files, declaring, alias):
    """The symbol this run names ``alias`` of the file ``declaring`` by: of
    the files its symbols name, the one whose path is the longest suffix
    of ``declaring``, under one package."""
    best = None
    for (directories, name), prefixes in files.items():
        path = directories + name
        if (declaring == path or declaring.endswith("/" + path)) and len(prefixes) == 1:
            if best is None or len(path) > len(best[0]):
                best = (path, next(iter(prefixes)), directories, name)
    if best is None:
        return None
    _, prefix, directories, name = best
    return f"{prefix}{directories}`{name}`/{alias}#"


def _start(occurrence):
    return occurrence.range[0], occurrence.range[1]


def _end(occurrence):
    rng = occurrence.range
    return (rng[0], rng[2]) if len(rng) == 3 else (rng[2], rng[3])


def name_members(index, directory, prefix, *, timeout=1800):
    """Rewrite, in the parsed SCIP ``index`` scip-typescript made in
    ``directory`` (its document paths under ``prefix``, "" for none), the
    local symbols of literal members to global ones. Returns the counts
    for the run's receipt."""
    lead = f"{prefix}/" if prefix not in ("", ".", None) else ""
    documents = {
        d.relative_path[len(lead) :]: d
        for d in index.documents
        if d.relative_path.startswith(lead)
    }
    found, derived, reads, conditions = literal_members(
        directory, list(documents), timeout=timeout
    )
    aliases = {}
    for document_path, document in documents.items():
        for occurrence in document.occurrences:
            if occurrence.symbol_roles & 1 and occurrence.symbol.endswith("#"):
                aliases[(document_path, *_start(occurrence))] = occurrence.symbol
    files = None
    renamed = declared = 0
    added = {}
    for file, line, character, end, member, declares in found:
        declaring, alias_name, alias_line, alias_character, name = member
        alias = aliases.get((declaring, alias_line, alias_character))
        if alias is None:
            # Declared in a file another run of the indexer reads.
            if files is None:
                files = _files_named(documents)
            alias = _alias_symbol(files, declaring, alias_name)
        document = documents.get(file)
        if alias is None or document is None:
            continue
        symbol = alias + _term(name)
        for occurrence in document.occurrences:
            if (
                _start(occurrence) == (line, character)
                and _end(occurrence) == (line, end)
                and occurrence.symbol.startswith("local ")
                # A shorthand destructuring name is both the member read
                # and the variable it declares: the read is the member.
                and bool(occurrence.symbol_roles & 1) == declares
            ):
                local = occurrence.symbol
                occurrence.symbol = symbol
                renamed += 1
                if declares:
                    declared += 1
                    for information in document.symbols:
                        if information.symbol == local:
                            information.symbol = symbol
                            added[symbol] = True
                    if symbol not in added:
                        document.symbols.add(symbol=symbol)
                        added[symbol] = True
                break
    fields = _name_derived(documents, derived, reads, aliases)
    marked = _mark_conditions(documents, conditions)
    return {
        "members": declared,
        "occurrences": renamed,
        **fields,
        "condition_keys": marked,
    }


# SCIP's role of an occurrence that reads the symbol.
_READ_ACCESS = 8


def _mark_conditions(documents, conditions):
    """Mark the occurrence of each object literal key the checker finds
    naming a member as a condition on it (``conditionKeys``: a query
    filter's key) as reading the member, SCIP's ReadAccess role, which
    scip-typescript sets on no occurrence itself: syntax alone takes a key
    for the member it writes. Returns how many were marked."""
    wanted = defaultdict(set)
    for item in conditions:
        wanted[item["file"]].add((item["line"], item["character"], item["end"]))
    marked = 0
    for file, places in wanted.items():
        document = documents.get(file)
        if document is None:
            continue
        for occurrence in document.occurrences:
            start, end = _start(occurrence), _end(occurrence)
            if (
                start[0] == end[0]
                and (*start, end[1]) in places
                and not occurrence.symbol_roles & 1
                and not occurrence.symbol.startswith("local ")
            ):
                occurrence.symbol_roles |= _READ_ACCESS
                marked += 1
    return marked


def _name_derived(documents, derived, reads, aliases):
    """Give each object literal property the checker makes a member of a
    type (``derivedMembers``), and each name it resolves to that property,
    the symbol the property would have as that type's member
    (``Type#name.``), so the property becomes a field of the type and every
    read of it names it. Occurrences are renamed by place: the indexer may
    give properties of one name in several literals of a file one symbol.
    A property several types take their members from is named under the
    one declared in the property's own module (the schema's), else the
    first of them by file and line: a type built from the schema where it
    is written, not a form or view elsewhere that reuses it."""
    owners = {}
    for item in derived:
        owner = item["owner"]
        key = (item["file"], item["line"], item["character"])
        place = (owner["file"], owner["line"], owner["character"])
        owners.setdefault(key, (item["name"], item["end"], set()))[2].add(place)
    symbols = {}
    for key, (name, end, places) in owners.items():
        owner = aliases.get(min(places, key=lambda p: (p[0] != key[0], p)))
        if owner is not None:
            symbols[key] = (owner + _term(name), end)
    places = defaultdict(list)
    for (file, line, character), (symbol, end) in symbols.items():
        places[file].append((line, character, end, symbol, True))
    for item in reads:
        found = symbols.get(
            (item["of"]["file"], item["of"]["line"], item["of"]["character"])
        )
        if found is not None:
            places[item["file"]].append(
                (item["line"], item["character"], item["end"], found[0], False)
            )
    renamed = 0
    for file, wanted in places.items():
        document = documents.get(file)
        if document is None:
            continue
        at = {}
        for occurrence in document.occurrences:
            if _start(occurrence)[0] == _end(occurrence)[0]:
                at.setdefault((*_start(occurrence), _end(occurrence)[1]), []).append(
                    occurrence
                )
        known = {information.symbol for information in document.symbols}
        for line, character, end, symbol, declares in wanted:
            for occurrence in at.get((line, character, end), ()):
                if bool(occurrence.symbol_roles & 1) != declares:
                    continue
                if occurrence.symbol.endswith("#") or occurrence.symbol == symbol:
                    continue
                occurrence.symbol = symbol
                renamed += 1
                if declares and symbol not in known:
                    document.symbols.add(symbol=symbol)
                    known.add(symbol)
    return {"derived_members": len(symbols), "derived_occurrences": renamed}


def _run(index, directory, prefix, timeout):
    """``name_members``, or the reason the checker could not run."""
    try:
        return name_members(index, directory, prefix, timeout=timeout)
    except TypeScriptMissing:
        return {"status": "failed", "reason": "typescript_missing"}
    except subprocess.TimeoutExpired:
        return {"status": "failed", "reason": "timeout"}
    except (OSError, subprocess.CalledProcessError, ValueError):
        return {"status": "failed", "reason": "checker_failed"}


# Raise the version when the pass names more or other members.
INDEX_PASS = IndexPass(
    "typescript.literal_members",
    "scip-typescript",
    _run,
    7,
    share=sharing_literal_members,
)
