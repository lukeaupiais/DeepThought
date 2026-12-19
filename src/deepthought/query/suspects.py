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


# Lists a new or changed route or setting may belong in.
#
# The analysis keeps ``Listing`` nodes: literal collections (and deployment
# files) whose entries name routes or environment variables, linked to what
# they name by ``LISTS``. A route or setting an answer reaches that a list
# leaves out, while the list names its siblings, is a place to decide: add
# it to the list, or keep it out on purpose. Forgetting such a list is a
# common follow-up fix, and nothing calls through a list, so no other walk
# reaches it.
#
# Siblings are found from the graph alone. A route's siblings are the routes
# of its service that share its first path segment. A setting's siblings are
# the settings read in the same files that read it; for a deployment file,
# which configures a whole component, the settings read anywhere in the
# innermost component of those files.
LIST_LIMIT = 10

_LIST_REACHED = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "OPTIONAL MATCH (d)-[:HANDLES|READS_ENV]->(c) "
    # A route whose file is its handler (routing by file path) is handled by
    # every declaration the file holds.
    "OPTIONAL MATCH (f:File {repo_url: d.repo_url, snapshot_id: d.snapshot_id, "
    "path: d.file_path})-[:HANDLES]->(h) "
    "WITH d, collect(c) + collect(h) AS linked "
    "WITH [d] + linked AS found UNWIND found AS n "
    "WITH DISTINCT n WHERE n:HttpRoute OR n:EnvironmentVariable "
    "RETURN elementId(n) AS id, n:HttpRoute AS route, "
    "coalesce(n.path, n.name) AS name, n.service AS service"
)
# Every list of routes, read once per question whatever number of routes
# it is asked about: each route's lists are the ones naming routes of its
# service but not it.
_ROUTE_LISTINGS = (
    "MATCH (l:Listing {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "kind: 'route'})-[e:LISTS]->(s:HttpRoute) "
    "RETURN l.file_path AS file, l.line AS line, "
    "collect({id: elementId(s), path: s.path, service: s.service, "
    "entry: e.entry}) AS members"
)


def _route_lists(route, listings):
    """The lists naming other routes of ``route``'s service but not it."""
    service = route.get("service") or ""
    out = []
    for listing in listings:
        members = listing["members"]
        if any(m["id"] == route["id"] for m in members):
            continue
        same = [m for m in members if (m["service"] or "") == service]
        if not same:
            continue
        out.append(
            {
                "file": listing["file"],
                "line": listing["line"],
                "siblings": list(
                    dict.fromkeys(m["path"] for m in same if m["path"] is not None)
                ),
                "entries": list(
                    dict.fromkeys(m["entry"] for m in same if m["entry"] is not None)
                ),
            }
        )
    return out


_VARIABLE_LISTS = (
    "MATCH (v) WHERE elementId(v) = $id "
    "MATCH ()-[read:READS_ENV]->(v) "
    "WITH v, collect(DISTINCT read.file_path) AS files "
    "OPTIONAL MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id})"
    "-[:PART_OF]->(c:Component) WHERE f.path IN files "
    "WITH v, files, c ORDER BY size(coalesce(c.root, '')) DESC "
    "WITH v, files, collect(c)[0] AS component "
    "OPTIONAL MATCH (g:File)-[:PART_OF]->(component) "
    "WITH v, files, collect(DISTINCT g.path) AS near "
    "MATCH ()-[o:READS_ENV]->(s:EnvironmentVariable) "
    "WHERE s <> v AND (o.file_path IN files OR o.file_path IN near) "
    "WITH v, s, max(CASE WHEN o.file_path IN files THEN 1 ELSE 0 END) AS same "
    "MATCH (l:Listing {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "kind: 'environment'})-[:LISTS]->(s) "
    "WHERE NOT (l)-[:LISTS]->(v) AND NOT v.name IN l.entries "
    "AND (same = 1 OR l.source = 'deployment') "
    "RETURN l.file_path AS file, l.line AS line, "
    "collect(DISTINCT s.name) AS siblings, [] AS entries"
)

# A package beside the changed one that its workspace's member list leaves
# out (the components analysis marks it ``left_out_of``).
_PACKAGE_LISTS = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (f:File {repo_url: d.repo_url, snapshot_id: d.snapshot_id, "
    "path: d.file_path})-[:PART_OF]->(c:Component) WHERE c.root IS NOT NULL "
    "WITH DISTINCT c "
    "MATCH (o:Component {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE o.left_out_of IS NOT NULL AND c.root IN o.listed_siblings "
    "RETURN DISTINCT o.left_out_of AS file, o.root AS subject, "
    "collect(DISTINCT c.root) AS siblings"
)


def _first_segment(path):
    for part in (path or "").split(" ")[-1].strip("/").split("/"):
        if part:
            return part
    return None


async def belongs_in(tx, ids, repo_url, snapshot_id, rows=None, limit=LIST_LIMIT):
    """The lists that name siblings of the routes and settings the
    declarations ``ids`` (element ids) handle or read, but not them, and the
    workspace lists that name their package but leave out a package beside
    it:
    ``[{file, line, subject, siblings, entries}]``, at most ``limit``, and
    how many more."""
    run = rows or _rows
    found = {}
    listings = None
    for row in await run(tx, _LIST_REACHED, ids=sorted(ids)):
        if row["route"]:
            first = _first_segment(row["name"])
            if first is None:
                continue
            if listings is None:
                listings = await run(
                    tx, _ROUTE_LISTINGS, repo_url=repo_url, snapshot_id=snapshot_id
                )
            listed = [
                {
                    **r,
                    "siblings": sorted(
                        s for s in r["siblings"] if _first_segment(s) == first
                    ),
                }
                for r in _route_lists(row, listings)
            ]
        else:
            listed = await run(
                tx,
                _VARIABLE_LISTS,
                id=row["id"],
                repo_url=repo_url,
                snapshot_id=snapshot_id,
            )
        for r in listed:
            if not r["siblings"]:
                continue
            key = (r["file"], r["line"], row["name"])
            found.setdefault(
                key,
                {
                    "file": r["file"],
                    "line": r["line"],
                    "subject": row["name"],
                    "siblings": sorted(r["siblings"]),
                    "entries": sorted(r["entries"]),
                },
            )
    for r in await run(
        tx, _PACKAGE_LISTS, ids=sorted(ids), repo_url=repo_url, snapshot_id=snapshot_id
    ):
        found.setdefault(
            (r["file"], 1, r["subject"]),
            {
                "file": r["file"],
                "line": 1,
                "subject": r["subject"],
                "siblings": sorted(r["siblings"]),
                "entries": [],
            },
        )
    out = sorted(found.values(), key=lambda r: (r["file"], r["line"], r["subject"]))
    return out[:limit], max(0, len(out) - limit)


def belongs_in_lines(found, more):
    """``file:line`` lines to decide, saying what each list names."""
    out = []
    for r in found:
        shown = ", ".join(r["siblings"][:3])
        others = len(r["siblings"]) - 3
        tail = f" and {others} more" if others > 0 else ""
        out.append(
            f"{r['file']}:{r['line']} lists {shown}{tail} but not "
            f"{r['subject']}: decide whether it belongs there"
        )
    if more:
        out.append(f"and {more} more: read them with queryGraph (Listing)")
    return out


async def _rows(tx, query, **parameters):
    result = await tx.run(query, parameters)
    return [record.data() async for record in result]
