"""Places an answer cannot vouch for: code that names what the answer
reaches (a route's path, a table, a message destination, a setting) the
way a link would, but that no reader linked.

The analysis keeps such places as ``SuspectSite`` nodes (a path-shaped
string handed to a call, a name handed to method calls in several files,
the whole environment read at once, two files of a numbered sequence
taking one number). An answer lists those that match the
contracts it reaches, so a link the graph does not hold is a line to read,
not a silent miss.
"""

from fnmatch import fnmatchcase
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
    "OR (s.kind = 'sequence_number' AND s.file_path IN $files) "
    "RETURN s.kind AS kind, s.text AS text, s.file_path AS file, s.line AS line "
    "ORDER BY file, line"
)
_FILES = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "RETURN DISTINCT coalesce(d.file_path, d.path) AS file"
)
_ROUTES = (
    "MATCH (r:HttpRoute {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "RETURN DISTINCT coalesce(r.path, r.display_name) AS path"
)
_VARIABLE = re.compile(r"^(?:\{.*\}|:.+|\$\{.*\}|\*)$")


def segments(path):
    """A path's segments: ``*`` for a part the code fills in (a route
    template's ``{id}`` or ``:id``, a client's ``${id}`` or a part no fold
    could fix), a pattern (``funnels*``) for a segment only partly written
    out, else the segment."""
    path = re.sub(r"^[a-z]+://[^/]+", "", path or "")
    path = path.split("?", 1)[0].split("#", 1)[0]
    found = []
    for part in path.strip("/").split("/"):
        if not part:
            continue
        if _VARIABLE.match(part):
            found.append("*")
        else:
            found.append(re.sub(r"(?:\{\})+", "*", part))
    return tuple(found)


def path_score(route, written):
    """How closely text written in code names the route's path: the count
    of segments written out the same, over the same segments or (a base
    address joined in front elsewhere) the route's last two or more; None
    when a written-out part differs or no segment is written out the
    same."""
    if not route or not written:
        return None
    if len(written) > len(route) or (len(written) < 2 and route != written):
        return None
    score = 0
    for a, b in zip(route[-len(written) :], written):
        if a == b and a != "*":
            score += 1
        elif a == "*" or b == "*" or ("*" in b and fnmatchcase(a, b)):
            continue
        else:
            return None
    return score or None


def path_matches(route, written):
    """Whether text written in code may name the route's path."""
    return path_score(route, written) is not None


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
    files = [r["file"] for r in await run(tx, _FILES, ids=sorted(ids)) if r["file"]]
    found = []
    every = None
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
            if not routes:
                continue
            # Text names the routes it matches best: one that writes out
            # more of another route's path names that route, not these.
            written = segments(row["text"])
            if every is None:
                every = {
                    segments((r["path"] or "").split(" ")[-1])
                    for r in await run(
                        tx, _ROUTES, repo_url=repo_url, snapshot_id=snapshot_id
                    )
                } | routes
            scores = {r: path_score(r, written) for r in every}
            best = max((v for v in scores.values() if v is not None), default=None)
            hit = sorted(r for r in routes if best and scores.get(r) == best)
            if not hit:
                continue
            row = {**row, "names": "/" + "/".join(hit[0])}
        elif row["kind"] == "shared_key":
            row = {**row, "names": row["text"]}
        elif row["kind"] == "sequence_number":
            row = {**row, "names": "its place in a numbered sequence"}
        else:
            row = {**row, "names": "settings read from the whole environment"}
        found.append(row)
    return found[:limit], max(0, len(found) - limit)


def lines(found, more):
    """``file:line`` lines to read, saying what each names."""
    out = [_line(r) for r in found]
    if more:
        out.append(f"and {more} more: read them with queryGraph (SuspectSite)")
    return out


def _line(r):
    if r["kind"] == "environment_whole":
        return (
            f"{r['file']}:{r['line']} reads the whole environment: the "
            "settings it matches have no name the graph can link"
        )
    if r["kind"] == "sequence_number":
        return (
            f"{r['file']} is numbered like the files beside it, but its "
            f"{r['text']}: whatever runs them in order refuses or misorders "
            "them; give one the next free number"
        )
    return (
        f"{r['file']}:{r['line']} writes {r['text']!r}, naming {r['names']}, "
        "with no link the graph holds"
    )


async def _rows(tx, query, **parameters):
    result = await tx.run(query, parameters)
    return [record.data() async for record in result]
