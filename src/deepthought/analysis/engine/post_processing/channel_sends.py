"""Add Go channel sends as field writes to a snapshot already in the graph,
without extracting the snapshot again.

A Go send (``h.queue <- v``) puts a value in the channel a field holds, and
the code taking from that channel (``<-h.queue``) gets it: since the engine
reads a send as a write of the field (``scip_uses._Writes``), the field's
readers are reached from the code that sends, as they are from an
assignment. A snapshot indexed before that has the send as a read of the
field (``READS_FIELD``). This adds the ``WRITES_FIELD`` link ``index`` now
makes, with the read's properties and the send's line, and removes the read
when the send was its only site. Files whose bytes differ from the
snapshot's (``File.file_sha256``) are left as they are and named in the
report.
"""

from hashlib import sha256
from pathlib import Path

from deepthought.analysis.tools.tree_sitter.syntax import make_parser, parse_source

_FILES = """
MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot, language: 'go'})
RETURN f.path AS path, f.file_sha256 AS digest
"""

# The field reads in the files whose site lines include a send line.
_READS = """
UNWIND $sends AS send
MATCH (s {repo_url: $repo, snapshot_id: $snapshot, file_path: send.file})
      -[r:READS_FIELD]->(f:Field)
WHERE (f.name = send.field OR f.name ENDS WITH '.' + send.field)
  AND (r.line = send.line OR send.line IN coalesce(r.lines, []))
RETURN elementId(s) AS source, elementId(f) AS field, elementId(r) AS id,
       properties(r) AS props, collect(DISTINCT send.line) AS lines
"""

_WRITE = """
UNWIND $rows AS row
MATCH (s) WHERE elementId(s) = row.source
MATCH (f) WHERE elementId(f) = row.field
MERGE (s)-[w:WRITES_FIELD]->(f)
SET w += row.props
WITH row
OPTIONAL MATCH ()-[r]->() WHERE elementId(r) = row.drop
DELETE r
RETURN count(*) AS written
"""

_MARK = """
MATCH (s:AnalysisSnapshot {repo_url: $repo, snapshot_id: $snapshot})
SET s.channel_sends_engine = $engine
"""


def read_sends(path, content):
    """``[(line, field name)]`` of the sends in Go source ``content`` whose
    channel is a field (``x.f <- v``, ``x.y.f <- v``)."""
    parser = make_parser("go", ".go")
    tree = parse_source(parser, "go", ".go", content)
    found, stack = [], [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "send_statement":
            channel = node.child_by_field_name("channel")
            while channel is not None and channel.type == "parenthesized_expression":
                channel = channel.named_children[0] if channel.named_children else None
            if channel is not None and channel.type == "selector_expression":
                field = channel.child_by_field_name("field")
                if field is not None:
                    found.append(
                        (
                            field.start_point[0] + 1,
                            content[field.start_byte : field.end_byte].decode(),
                        )
                    )
        stack.extend(node.children)
    return sorted(found)


async def add_channel_sends(
    driver, repository_id, snapshot_id, workspace, *, database="neo4j", batch=500
):
    """Write ``WRITES_FIELD`` for the Go channel sends of the stored
    snapshot, from its source in ``workspace``. Returns counts."""
    from deepthought._version import __version__

    workspace = Path(workspace).resolve(strict=True)
    params = {"repo": repository_id, "snapshot": snapshot_id}
    async with driver.session(database=database) as session:
        result = await session.run(_FILES, params)
        stored = [record async for record in result]
    sends, differ = [], []
    for record in stored:
        try:
            content = (workspace / record["path"]).read_bytes()
        except OSError:
            differ.append(record["path"])
            continue
        if record["digest"] is None or sha256(content).hexdigest() != record["digest"]:
            differ.append(record["path"])
            continue
        sends += [
            {"file": record["path"], "line": line, "field": field}
            for line, field in read_sends(record["path"], content)
        ]
    rows = []
    async with driver.session(database=database) as session:
        for start in range(0, len(sends), batch):
            result = await session.run(
                _READS, {**params, "sends": sends[start : start + batch]}
            )
            async for record in result:
                props = dict(record["props"])
                sent = sorted(record["lines"])
                sites = sorted(set(props.get("lines") or [props.get("line")]) - {None})
                props.update({"line": sent[0], "sites": len(sent)})
                props.pop("lines", None)
                if len(sent) > 1:
                    props["lines"] = sent
                props.pop("column", None)
                rows.append(
                    {
                        "source": record["source"],
                        "field": record["field"],
                        "props": props,
                        # The read stays where the field is also read
                        # (``len(h.queue)``, a receive) on other lines.
                        "drop": record["id"] if set(sites) <= set(sent) else None,
                    }
                )
        written = 0
        for start in range(0, len(rows), 1000):
            result = await session.run(_WRITE, {"rows": rows[start : start + 1000]})
            written += (await result.single())["written"]
        await (await session.run(_MARK, {**params, "engine": __version__})).consume()
    return {
        "snapshot_id": snapshot_id,
        "sends_read": len(sends),
        "files_left_as_they_were": len(differ),
        "first_files_left": sorted(differ)[:20],
        "writes_added": written,
        "reads_removed": sum(1 for r in rows if r["drop"]),
    }
