"""Places an answer cannot vouch for: code that names what the answer
reaches (a route's path, a table, a message destination, a setting) the
way a link would, but that no reader linked.

The analysis keeps such places as ``SuspectSite`` nodes (a path-shaped
string handed to a call, a name handed to method calls in several files,
the whole environment read at once). An answer lists those that match the
contracts it reaches, so a link the graph does not hold is a line to read,
not a silent miss.
"""

import re

LIMIT = 20

_REACHED = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "OPTIONAL MATCH (d)-[:HANDLES|REQUESTS|PUBLISHES|CONSUMES|READS|WRITES"
    "|READS_ENV|SETS_ENV]->(c) "
    "WITH collect(d) + collect(c) AS found UNWIND found AS n "
    "WITH DISTINCT n WHERE n:HttpRoute OR n:MessageDestination OR n:DbTable "
    "OR n:EnvironmentVariable "
    "RETURN labels(n) AS labels, coalesce(n.path, n.display_name, n.name) AS path, "
    "n.name AS name"
)
_MATCHING = (
    "MATCH (s:SuspectSite {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE (s.kind = 'shared_key' AND s.text IN $names) "
    "OR (s.kind = 'path' AND s.text IS NOT NULL) "
    "OR (s.kind = 'environment_whole' AND $environment AND s.file_path IN $files) "
    "RETURN s.kind AS kind, s.text AS text, s.file_path AS file, s.line AS line "
    "ORDER BY file, line"
)
_FILES = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "RETURN DISTINCT coalesce(d.file_path, d.path) AS file"
)
_VARIABLE = re.compile(r"^(?:\{.*\}|:.+|\$\{.*\}|\*)$")


def segments(path):
    """A path's segments, each part the code fills in as ``*``: the same
    for a route template (``{id}``, ``:id``) and the text a client writes
    (``${id}``, a part no fold could fix)."""
    path = re.sub(r"^[a-z]+://[^/]+", "", path or "")
    path = path.split("?", 1)[0].split("#", 1)[0]
    found = []
    for part in path.strip("/").split("/"):
        if not part:
            continue
        found.append("*" if _VARIABLE.match(part) or "{}" in part else part)
    return tuple(found)


def path_matches(route, written):
    """Whether text written in code names the route's path: the same
    segments, or (a base address joined in front elsewhere) the route's
    last two or more segments, one of them written out."""
    if not route or not written:
        return False
    if route == written:
        return True
    if len(written) < 2 or len(written) > len(route):
        return False
    tail = route[-len(written) :]
    same = all(a == b or "*" in (a, b) for a, b in zip(tail, written))
    return same and any(w != "*" for w in written)


async def look_here(tx, ids, repo_url, snapshot_id, rows=None, limit=LIMIT):
    """The suspect places that name what the declarations ``ids`` (element
    ids) are or link to: ``[{kind, text, file, line, names}]``, at most
    ``limit`` and how many more."""
    run = rows or _rows
    reached = await run(tx, _REACHED, ids=sorted(ids))
    routes, names, environment = set(), set(), False
    for row in reached:
        labels = set(row["labels"] or ())
        if "HttpRoute" in labels:
            path = (row["path"] or "").split(" ")[-1]
            if segments(path):
                routes.add(segments(path))
        else:
            if row["name"]:
                names.add(row["name"])
            environment = environment or "EnvironmentVariable" in labels
    if not routes and not names:
        return [], 0
    files = [r["file"] for r in await run(tx, _FILES, ids=sorted(ids)) if r["file"]]
    found = []
    for row in await run(
        tx,
        _MATCHING,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        names=sorted(names),
        environment=environment,
        files=files,
    ):
        if row["kind"] == "path":
            written = segments(row["text"])
            hit = [r for r in routes if path_matches(r, written)]
            if not hit:
                continue
            row = {**row, "names": "/" + "/".join(sorted(hit)[0])}
        elif row["kind"] == "shared_key":
            row = {**row, "names": row["text"]}
        else:
            row = {**row, "names": "settings read from the whole environment"}
        found.append(row)
    return found[:limit], max(0, len(found) - limit)


def lines(found, more):
    """``file:line`` lines to read, saying what each names."""
    out = [
        f"{r['file']}:{r['line']} writes {r['text']!r}, naming {r['names']}, "
        "with no link the graph holds"
        if r["kind"] != "environment_whole"
        else f"{r['file']}:{r['line']} reads the whole environment: the "
        "settings it matches have no name the graph can link"
        for r in found
    ]
    if more:
        out.append(f"and {more} more: read them with queryGraph (SuspectSite)")
    return out


async def _rows(tx, query, **parameters):
    result = await tx.run(query, parameters)
    return [record.data() async for record in result]
