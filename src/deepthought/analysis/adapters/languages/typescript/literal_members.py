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
"""

import re
import subprocess

from deepthought.analysis.tools.scip.contributions import IndexPass

from .facts import TypeScriptMissing, literal_members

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
    found = literal_members(directory, list(documents), timeout=timeout)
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
    return {"members": declared, "occurrences": renamed}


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
INDEX_PASS = IndexPass("typescript.literal_members", "scip-typescript", _run, 1)
