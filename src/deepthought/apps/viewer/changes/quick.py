"""Mark the code a save changed within seconds, before the re-index lands.

Re-indexing a large repository after a save takes minutes: the route,
setting and contract finders read across files. What a person looks for
first is which declarations they changed, and that needs only the saved
files. ``read_saved`` reads each saved file with the indexer's own parse
and extraction (``orchestrator.read_source_file``), so declaration ids,
qualified names and text digests equal the ones the index will store;
``overlay`` puts those reads over the live snapshot's rows, and
``diff.assemble_changes`` marks them as it marks two snapshots.

What needs other files (links between parts, contracts, calls) comes only
with the re-index; the view says which files were read this way, so the
picture can say its links are catching up. Nothing here knows a language:
every language the indexer reads is read the same way.
"""

from deepthought.analysis.engine.orchestrator import read_source_file
from deepthought.analysis.tools.tree_sitter.syntax import declaration_owners


def read_saved(root, repo_url, files, *, kept=None):
    """``{path: read}`` for ``files`` of the workspace ``root``: ``read`` is
    ``{"sha", "declarations": {qualified_name: row}, "contains": [(holder,
    held)]}`` as ``diff.read_changes`` reads a snapshot's rows, None for a
    file that is gone, or left out for a file the indexer does not read as
    source. ``kept`` ({path: (stamp, read)}) holds earlier reads, keyed by
    the caller's stamp of the file (its size and modification time); pass
    ``(path, stamp)`` pairs as ``files`` to use it."""
    found = {}
    for entry in files:
        path, stamp = entry if isinstance(entry, tuple) else (entry, None)
        if kept is not None and stamp is not None and path in kept:
            if kept[path][0] == stamp:
                if kept[path][1] is not False:
                    found[path] = kept[path][1]
                continue
        if stamp is None and not (root / path).exists():
            found[path] = None
            continue
        read = _read(root, repo_url, path)
        if kept is not None and stamp is not None:
            kept[path] = (stamp, False if read is None else read)
        if read is not None:
            found[path] = read
    return found


def _read(root, repo_url, path):
    got = read_source_file(root, path, repository_id=repo_url)
    if got is None:
        return None
    digest, definitions, sources = got

    def name(d):
        return f"{repo_url}::{d.file}::{d.symbol}::{d.id}"

    declarations = {}
    for d in definitions:
        sha = sources.get(d.id, {}).get("source_sha256")
        if sha is None:
            continue
        declarations[name(d)] = {
            "qualified_name": name(d),
            "name": d.symbol,
            "kind": d.kind,
            "file": d.file,
            "line": d.line,
            "sha": sha,
        }
    contains = [
        (name(owner), name(inner))
        for inner, owner in declaration_owners(definitions)
        if owner is not None
    ]
    return {"sha": digest, "declarations": declarations, "contains": contains}


def overlay(repo_url, files, declarations, contains, reads):
    """The head side of ``diff.read_changes`` with ``reads`` (``read_saved``)
    over a snapshot's rows: ``files`` ({path: sha}), ``declarations``
    ({qualified_name: row} of the files read) and ``contains`` ((holder,
    held) pairs). A read file's own rows replace the snapshot's. Returns
    the three, changed."""
    files = dict(files)
    for path, read in reads.items():
        if read is None:
            files.pop(path, None)
        else:
            files[path] = read["sha"]
    declarations = {
        name: row for name, row in declarations.items() if row["file"] not in reads
    }
    for read in reads.values():
        if read:
            declarations.update(read["declarations"])
    # A pair the snapshot read across declarations (a Go method held by its
    # receiver's type) stays while both still exist; nesting in a read
    # file is read again.
    prefixes = tuple(f"{repo_url}::{path}::" for path in reads)
    kept = [
        pair
        for pair in contains
        if not pair[1].startswith(prefixes)
        or (
            pair[1] in declarations
            and (pair[0] in declarations or not pair[0].startswith(prefixes))
        )
    ]
    for read in reads.values():
        if read:
            kept.extend(read["contains"])
    return files, declarations, list(dict.fromkeys(kept))
