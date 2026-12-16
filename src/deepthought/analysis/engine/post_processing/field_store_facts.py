"""Add ``field_store_lines`` to the declarations of a snapshot that is
already in the graph, without extracting the snapshot again.

``field_store_lines`` (``syntax._field_store_lines``) says, for each line of
a function that stores into a field, whose object the store goes into. It is
read from the function's own file alone, so a stored snapshot gets it by
parsing its files again and setting it on the ``Symbol`` nodes it already
has, matched by ``definition_id`` (the id a declaration has from its file
and position, the same in every run). Nothing else changes: no node or link
is added or removed. Files whose bytes differ from the snapshot's
(``File.file_sha256``) are left as they are and named in the report.
"""

from hashlib import sha256
from pathlib import Path

from deepthought.analysis.tools.tree_sitter.syntax import (
    declaration_sources,
    make_parser,
    parse_source,
    script_source,
)

# Languages whose functions carry the property.
LANGUAGES = ("go", "javascript", "python", "typescript")
KEY = "field_store_lines"

_SNAPSHOT = """
MATCH (s:AnalysisSnapshot {repo_url: $repo, snapshot_id: $snapshot})
RETURN count(s) AS found
"""

_FILES = """
MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot})
WHERE f.language IN $languages
RETURN f.path AS path, f.file_sha256 AS digest, f.language AS language
"""

# Every declaration of the files gets the value it would get from ``index``,
# null where it has none, so a run over an index that already has the
# property gives the same graph.
_WRITE = """
UNWIND $rows AS row
MATCH (n:Symbol {repo_url: $repo, snapshot_id: $snapshot, file_path: row.file})
WHERE n.definition_id IS NOT NULL
SET n.field_store_lines = row.stores[n.definition_id]
RETURN count(n) AS seen, count(n.field_store_lines) AS written
"""

_MARK = """
MATCH (s:AnalysisSnapshot {repo_url: $repo, snapshot_id: $snapshot})
SET s.field_store_engine = $engine
"""


def read_stores(workspace, repository_id, files):
    """``{file: {definition_id: field_store_lines}}`` for the ``files``
    (``{path: language}``) under ``workspace``, read as ``index`` reads
    them."""
    found, parsers = {}, {}
    for file, language in files.items():
        content = (Path(workspace) / file).read_bytes()
        suffix, content = script_source(file, content)
        key = (language, suffix)
        if key not in parsers:
            parsers[key] = make_parser(language, suffix)
        sources = declaration_sources(
            parse_source(parsers[key], language, suffix, content),
            content,
            repository_id,
            file,
            language=language,
        )
        found[file] = {
            definition: details[KEY]
            for definition, details in sources.items()
            if details.get(KEY)
        }
    return found


async def add_field_stores(
    driver, repository_id, snapshot_id, workspace, *, database="neo4j", batch=200
):
    """Set ``field_store_lines`` on the declarations of the stored snapshot,
    from its source in ``workspace``. Returns counts: files read, files left
    as they were (bytes differ or missing), declarations seen and
    declarations given the property."""
    from deepthought._version import __version__

    workspace = Path(workspace).resolve(strict=True)
    params = {"repo": repository_id, "snapshot": snapshot_id}
    async with driver.session(database=database) as session:
        result = await session.run(_SNAPSHOT, params)
        if (await result.single())["found"] != 1:
            raise ValueError("No such snapshot: " + snapshot_id)
        result = await session.run(_FILES, {**params, "languages": list(LANGUAGES)})
        stored = [record async for record in result]
    same, differ = {}, []
    for record in stored:
        path = workspace / record["path"]
        try:
            content = path.read_bytes()
        except OSError:
            differ.append(record["path"])
            continue
        if record["digest"] is None or sha256(content).hexdigest() != record["digest"]:
            differ.append(record["path"])
            continue
        same[record["path"]] = record["language"]
    stores = read_stores(workspace, repository_id, same) if same else {}
    rows = [{"file": file, "stores": stores[file]} for file in sorted(stores)]
    seen = written = 0
    async with driver.session(database=database) as session:
        for start in range(0, len(rows), batch):
            result = await session.run(
                _WRITE, {**params, "rows": rows[start : start + batch]}
            )
            record = await result.single()
            seen += record["seen"]
            written += record["written"]
        await (await session.run(_MARK, {**params, "engine": __version__})).consume()
    return {
        "snapshot_id": snapshot_id,
        "files_read": len(same),
        "files_left_as_they_were": len(differ),
        "first_files_left": sorted(differ)[:20],
        "declarations_seen": seen,
        "declarations_with_field_stores": written,
    }
