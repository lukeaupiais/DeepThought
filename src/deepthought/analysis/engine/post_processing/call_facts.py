"""Add the facts read from the syntax around each call to a snapshot that is
already in the graph, without extracting the snapshot again.

What a caller does with a call (``result_use``, ``decides``, ``forwards`` and
the other ``CALLS`` properties of ``tree_sitter._flow``) is read from the
caller's own file alone. When the engine learns to read a new one of these
facts, a stored snapshot gets it by parsing its files again and writing the
facts onto the ``CALLS`` links it already has, matched by ``call_id`` (the
id a call has from its file, callee and position among calls of that callee,
the same in every run). Nothing else in the snapshot changes: no node or link
is added or removed. Files whose bytes differ from the snapshot's
(``File.file_sha256``) are left as they are and named in the report.

A full ``index`` is still needed when the extraction itself changes: new
nodes, new links, or links resolved differently.
"""

from hashlib import sha256
from pathlib import Path

from deepthought.analysis.tools.tree_sitter.tool import FLOW_KEYS, _flow
from deepthought.storage.graph.encoding import encode_properties

# Languages whose calls carry these facts (``syntax.extract_call_sites``).
LANGUAGES = ("go", "javascript", "python", "typescript")

_SNAPSHOT = """
MATCH (s:AnalysisSnapshot {repo_url: $repo, snapshot_id: $snapshot})
RETURN count(s) AS found
"""

_FILES = """
MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot})
WHERE f.language IN $languages
RETURN f.path AS path, f.file_sha256 AS digest, f.language AS language
"""

# The CALLS links leaving declarations in the files and the files
# themselves, with the JSON-encoded keys each one stores now.
_LINKS = """
UNWIND $files AS file
CALL (file) {
  MATCH (:Symbol {repo_url: $repo, snapshot_id: $snapshot,
                  file_path: file})-[r:CALLS]->()
  RETURN r
  UNION
  MATCH (:File {repo_url: $repo, snapshot_id: $snapshot,
                path: file})-[r:CALLS]->()
  RETURN r
}
WITH file, r WHERE r.call_id IS NOT NULL
RETURN file, elementId(r) AS id, r.call_id AS call_id,
       r._dt_json_fields AS json
"""

# One small write per link, found by its id: no join, so a transaction
# holds only the properties it sets.
_WRITE = """
UNWIND $rows AS row
MATCH ()-[r]->() WHERE elementId(r) = row.id
SET r += row.props
RETURN count(r) AS written
"""

_MARK = """
MATCH (s:AnalysisSnapshot {repo_url: $repo, snapshot_id: $snapshot})
SET s.call_facts_engine = $engine
"""


def _encoded(site):
    """``{"values": {key: stored value or None}, "json": [keys stored as
    JSON text]}`` for every key of ``FLOW_KEYS``: the values ``index``
    would store for the call ``site``, null for the ones it leaves out."""
    stored = encode_properties(_flow(site))
    return {
        "values": {key: stored.get(key) for key in FLOW_KEYS},
        "json": [k for k in stored.get("_dt_json_fields", []) if k in FLOW_KEYS],
    }


def read_facts(workspace, repository_id, files):
    """``{file: {call_id: encoded facts}}`` for the ``files`` (``{path:
    language}``) under ``workspace``, read as ``index`` reads them."""
    from deepthought.analysis.engine.orchestrator import analyze_repository

    languages = tuple(sorted(set(files.values()) & set(LANGUAGES)))
    if not languages:
        return {}
    result = analyze_repository(
        workspace, repository_id=repository_id, languages=languages
    )
    found = {}
    for site in result.call_sites:
        if site.file in files:
            found.setdefault(site.file, {})[site.id] = _encoded(site)
    return found


async def add_call_facts(
    driver,
    repository_id,
    snapshot_id,
    workspace,
    *,
    database="neo4j",
    batch=200,
    links_per_write=2000,
):
    """Write the call facts this engine reads onto the ``CALLS`` links of
    the stored snapshot, from its source in ``workspace``. Returns counts:
    files read, files left as they were (bytes differ or missing), links
    written and links in the read files that no call matched."""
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
    facts = read_facts(workspace, repository_id, same) if same else {}
    files = sorted(facts)
    rows, links = [], 0
    async with driver.session(database=database) as session:
        for start in range(0, len(files), batch):
            result = await session.run(
                _LINKS, {**params, "files": files[start : start + batch]}
            )
            async for record in result:
                links += 1
                found = facts[record["file"]].get(record["call_id"])
                if found is None:
                    continue
                kept = [k for k in record["json"] or () if k not in FLOW_KEYS]
                json_fields = kept + found["json"]
                rows.append(
                    {
                        "id": record["id"],
                        "props": {
                            **found["values"],
                            "_dt_json_fields": json_fields or None,
                        },
                    }
                )
        written = 0
        for start in range(0, len(rows), links_per_write):
            result = await session.run(
                _WRITE, {"rows": rows[start : start + links_per_write]}
            )
            written += (await result.single())["written"]
        await (await session.run(_MARK, {**params, "engine": __version__})).consume()
    return {
        "snapshot_id": snapshot_id,
        "files_read": len(same),
        "files_left_as_they_were": len(differ),
        "first_files_left": sorted(differ)[:20],
        "links_written": written,
        "links_not_matched": links - written,
        "facts": list(FLOW_KEYS),
    }
