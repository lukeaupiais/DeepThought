"""Planning in rounds: what a plan's replies show, the way a developer
designs a change.

A plan opens with the goal and what it is about. The first reply is a
picture of each thing the goal is about: who writes it, who reads it, who
calls it, and the entry points (routes, RPCs, consumers) above each. Every
later reply answers the plan as it stands, in piles:

- must change: places a step provably breaks;
- same job elsewhere?: places doing what a step's code does with no step
  of their own (the same data the goal is about, read or written the same
  way; another implementation of the same interface method);
- ask: the other questions the graph cannot settle;
- recheck: places whose code still fits but may now behave differently,
  folded to the entry points above them, never asked;
- decide: boundaries other code depends on (stored data, a served
  contract).

Every rule reads graph links only (reads, writes, calls, dispatch,
handles), the same in every language. Replies are short text: names,
places and pages, no ids.
"""

from __future__ import annotations

import re

from ...query import answer_format as fmt
from ...query import blast_radius as br

# Places listed per section of the first picture before the rest is cut.
_PICTURE_MOST = 6

FUNCTION_KINDS = ["Function", "Method", "Constructor", "StaticMethod"]

# Direct users of a node: who reads, writes or calls it (and, for a table
# or a type, its columns, fields and members).
_USERS = (
    "UNWIND $ids AS sid MATCH (s) WHERE elementId(s) = sid "
    "CALL (s) { "
    "MATCH (u)-[r:READS|WRITES|READS_COLUMN|WRITES_COLUMN|READS_FIELD|WRITES_FIELD"
    "|READS_VALUE|WRITES_VALUE|CALLS|REFERENCES_FUNCTION|USES_DEPENDENCY]->(s) "
    "RETURN u, type(r) AS rel "
    "UNION MATCH (s)-[:HAS_COLUMN|CONTAINS]->(m)"
    "<-[r:READS|WRITES|READS_COLUMN|WRITES_COLUMN|READS_FIELD|WRITES_FIELD|CALLS]-(u) "
    "RETURN u, type(r) AS rel "
    # A type stored in a table: code reading or writing the table uses it.
    "UNION MATCH (s)-[:MAPS_TO]->(:DbTable)<-[r:READS|WRITES]-(u) "
    "RETURN u, type(r) AS rel } "
    "WITH u, rel WHERE u.kind IN $kinds AND u.file_path IS NOT NULL "
    "RETURN DISTINCT elementId(u) AS id, u.name AS name, u.file_path AS file, "
    "u.start_line AS line, rel"
)
# The entry points above a declaration: a contract it (or code calling it,
# a few calls up) serves, or one its file registers at the line that
# refers to it.
_ENTRIES = (
    "UNWIND $ids AS uid MATCH (u) WHERE elementId(u) = uid "
    "OPTIONAL MATCH (h)-[:CALLS|USES_DEPENDENCY|DISPATCHES_TO*0..6]->(u) "
    "WHERE h.repo_url = u.repo_url AND h.snapshot_id = u.snapshot_id "
    "WITH uid, h WHERE h IS NOT NULL "
    "CALL (h) { MATCH (h)-[:HANDLES|CONSUMES]->(c:Contract) RETURN c "
    "UNION MATCH (h)<-[ref:REFERENCES_FUNCTION]-() "
    "MATCH (f:File {repo_url: h.repo_url, snapshot_id: h.snapshot_id, "
    "path: ref.file_path})-[k:HANDLES|CONSUMES]->(c:Contract) "
    "WHERE ref.line >= k.line AND ref.line <= coalesce(k.end_line, k.line) "
    "RETURN c } "
    "RETURN uid, collect(DISTINCT c.name) AS serves"
)
# Users that only serve other users of the same thing: helpers, folded.
# A user touching stored data itself is never folded.
_INNER = (
    "UNWIND $ids AS uid MATCH (u) WHERE elementId(u) = uid "
    "AND NOT (u)-[:READS|WRITES|READS_COLUMN|WRITES_COLUMN]->() "
    "MATCH (o)-[:CALLS*1..3]->(u) WHERE elementId(o) IN $ids AND o <> u "
    "RETURN DISTINCT uid"
)
# Stored data and contracts among nodes.
_KINDS = (
    "UNWIND $ids AS i MATCH (n) WHERE elementId(n) = i "
    "RETURN i AS id, n:DbTable OR n:DbColumn AS stored, n:Contract AS contract, "
    "coalesce(n.name, n.qualified_name) AS name, "
    # Declared by a schema file a step itself changes: that step is the
    # schema change, not a table that still needs one.
    "EXISTS { MATCH (f:File)-[:DECLARES]->(n) WHERE f.path IN $files "
    "OR any(t IN $files WHERE f.path ENDS WITH '/' + t) } AS made_here"
)
# Tables a type among nodes is stored in: mapped to the table, or to some
# of its columns (an ORM model, a struct a query fills by column).
_STORED_AS = (
    "UNWIND $ids AS i MATCH (n) WHERE elementId(n) = i "
    "MATCH (n)-[:MAPS_TO|MAPS_COLUMN]->(d) "
    "OPTIONAL MATCH (t:DbTable)-[:HAS_COLUMN]->(d) "
    "WITH n, CASE WHEN d:DbTable THEN d.name ELSE t.name END AS table "
    "WHERE table IS NOT NULL "
    "RETURN n.name AS type, collect(DISTINCT table) AS tables"
)
_WHOLE_TYPES = (
    "UNWIND $ids AS i MATCH (t) WHERE elementId(t) = i "
    "AND (t:Class OR t:Struct OR t:Type) RETURN i AS id"
)
_TYPE_NAMES = (
    "UNWIND $ids AS i MATCH (t) WHERE elementId(t) = i "
    "AND (t:Class OR t:Struct OR t:Interface OR t:Type) RETURN t.name AS name"
)
# The type a member belongs to.
_FIELD_OWNERS = (
    "UNWIND $ids AS i MATCH (o)-[:CONTAINS]->(m:Field) WHERE elementId(m) = i "
    "AND NOT o:File RETURN DISTINCT elementId(o) AS id"
)
# Types holding one of the types: a member of that type (an embedded
# struct, a field of a response model) or inheriting from it.
_HOLDERS = (
    "UNWIND $ids AS i MATCH (t) WHERE elementId(t) = i "
    "CALL (t) { MATCH (h)-[:CONTAINS]->(:Field)-[:USES_TYPE]->(t) RETURN h "
    "UNION MATCH (h)-[:INHERITS_FROM]->(t) RETURN h } "
    # A holder stored in a table of its own is another record that links
    # to this one, not a view of it.
    "WITH h WHERE NOT (h)-[:MAPS_TO|MAPS_COLUMN]->() "
    "RETURN DISTINCT elementId(h) AS id, h.name AS name, h.file_path AS file"
)
# Entry points whose handler takes or answers one of the types (its
# header uses it), or gets one back from code it calls (a Go handler
# writing what a call returned).
_CONTRACT_TYPES = (
    "UNWIND $ids AS i MATCH (t) WHERE elementId(t) = i "
    "CALL (t) { MATCH (h)-[:SIGNATURE_USES]->(t) RETURN h, null AS g "
    "UNION MATCH (h)-[:CALLS]->(g)-[:SIGNATURE_USES]->(t) RETURN h, g } "
    "CALL (h) { MATCH (h)-[:HANDLES|CONSUMES]->(c:Contract) RETURN c "
    "UNION MATCH (h)<-[ref:REFERENCES_FUNCTION]-() "
    "MATCH (f:File {repo_url: h.repo_url, snapshot_id: h.snapshot_id, "
    "path: ref.file_path})-[k:HANDLES|CONSUMES]->(c:Contract) "
    "WHERE ref.line >= k.line AND ref.line <= coalesce(k.end_line, k.line) "
    "RETURN c } "
    "RETURN DISTINCT t.name AS type, c.name AS contract, "
    "g.source_code AS code, g.file_path AS file"
)
# Same data, same way: declarations reading or writing a node a step's
# code reads or writes, where the node is (or is part of) what the goal is
# about.
_SAME_DATA = (
    "UNWIND $seeds AS sid MATCH (s) WHERE elementId(s) = sid "
    "MATCH (s)-[r:READS|WRITES|READS_COLUMN|WRITES_COLUMN|READS_FIELD|WRITES_FIELD]->(d) "
    "WHERE elementId(d) IN $about "
    "MATCH (p)-[r2]->(d) WHERE type(r2) = type(r) AND p <> s "
    "AND p.kind IN $kinds AND p.file_path IS NOT NULL "
    "RETURN DISTINCT elementId(p) AS id, p.name AS name, p.file_path AS file, "
    "p.start_line AS line, s.name AS like, coalesce(d.name, d.qualified_name) AS data, "
    "type(r) AS rel"
)
# The tables code reads: itself or code it calls a call or two down, or
# through query text it uses (a constant whose file reads the table at a
# line inside the constant).
_TABLES_READ = (
    "CALL (s) { MATCH (s)-[:CALLS*0..2]->()-[:READS]->(d:DbTable) RETURN d "
    "UNION MATCH (s)-[:CALLS*0..2]->()-[:READS_VALUE]->(v:Value)"
    "<-[:DEFINES]-(:File)-[r:READS]->(d:DbTable) "
    "WHERE r.line >= v.start_line AND r.line <= coalesce(v.end_line, v.start_line) "
    "RETURN d } "
)
# Same read, same result: code that, like a step's code, reads stored data
# and hands back the same type, writing nothing. It answers the same kind
# of request over the same tables, so a change to how one of them reads
# (what it loads, how fast) is a question for the others.
_SAME_READ = (
    "UNWIND $seeds AS sid MATCH (s) WHERE elementId(s) = sid "
    + _TABLES_READ
    + "WITH s, collect(DISTINCT d) AS data WHERE size(data) > 0 "
    "MATCH (s)-[rs:SIGNATURE_USES]->(t) WHERE 'returns' IN rs.roles "
    "MATCH (p)-[rp:SIGNATURE_USES]->(t) WHERE 'returns' IN rp.roles AND p <> s "
    "AND p.kind IN $kinds AND p.file_path IS NOT NULL "
    "AND NOT EXISTS { MATCH (p)-[:CALLS*0..2]->()-[:WRITES]->() } "
    "AND NOT EXISTS { MATCH (p)-[:CALLS*1..3]->(s) } "
    "CALL (p) { MATCH (p)-[:READS]->(e:DbTable) RETURN e "
    "UNION MATCH (p)-[:READS_VALUE]->(v:Value)<-[:DEFINES]-(:File)-[r:READS]->(e:DbTable) "
    "WHERE r.line >= v.start_line AND r.line <= coalesce(v.end_line, v.start_line) "
    "RETURN e } "
    "WITH s, p, t, data, e WHERE e IN data "
    "RETURN elementId(p) AS id, p.name AS name, p.file_path AS file, "
    "p.start_line AS line, s.name AS like, t.name AS type, "
    "p.signature AS sig, s.signature AS like_sig, "
    "substring(p.source_code, 0, 600) AS src, substring(s.source_code, 0, 600) AS like_src, "
    "collect(DISTINCT e.name) AS data"
)
# Query text doing the same read: a constant (or a query file) reading
# every table a step's code reads, that the step's code does not use. Only
# for code that reads and writes nothing, over more than one table: one
# table alone is read by too much to be the same job.
_SAME_TEXT = (
    "UNWIND $seeds AS sid MATCH (s) WHERE elementId(s) = sid "
    + _TABLES_READ
    + "WITH s, collect(DISTINCT d) AS data WHERE size(data) > 1 "
    "AND NOT EXISTS { MATCH (s)-[:CALLS*0..2]->()-[:WRITES]->() } "
    "MATCH (f:File)-[r:READS]->(e:DbTable) WHERE e IN data "
    "OPTIONAL MATCH (f)-[:DEFINES]->(v:Value) "
    "WHERE r.line >= v.start_line AND r.line <= coalesce(v.end_line, v.start_line) "
    "WITH s, data, f, coalesce(v, f) AS h, collect(DISTINCT e) AS read "
    "WHERE size(read) = size(data) AND f.file_path <> s.file_path "
    "AND NOT EXISTS { MATCH (s)-[:CALLS*0..2]->()-[:READS_VALUE]->(h) } "
    "AND NOT EXISTS { MATCH (f)-[:DECLARES]->() } "
    "RETURN elementId(h) AS id, coalesce(h.name, f.file_path) AS name, "
    "f.file_path AS file, coalesce(h.start_line, 1) AS line, s.name AS like, "
    "[x IN read | x.name] AS data, h:Value AS constant, "
    "[(c)-[:READS_VALUE]->(h) | elementId(c)] AS users"
)
# Peers a step's code calls a few calls down: its own helpers, which the
# step already covers.
_CALLED_BY_SEEDS = (
    "UNWIND $ids AS pid MATCH (p) WHERE elementId(p) = pid "
    "MATCH (s)-[:CALLS*1..3]->(p) WHERE elementId(s) IN $seeds "
    "RETURN DISTINCT pid"
)
# Of the given places, those reading or writing the goal's data (or a
# column or field of it), themselves or a call or two down, that do not
# call a step's code (a caller is reached by the change, not a peer).
_ON_GOAL_DATA = (
    "UNWIND $ids AS pid MATCH (p) WHERE elementId(p) = pid "
    "AND NOT EXISTS { MATCH (p)-[:CALLS|USES_DEPENDENCY*1..3]->(s) "
    "WHERE elementId(s) IN $seeds } "
    "MATCH (p)-[:CALLS*0..2]->()-[:READS|WRITES|READS_COLUMN|WRITES_COLUMN"
    "|READS_FIELD|WRITES_FIELD]->(d) "
    "WHERE elementId(d) IN $about "
    "OR EXISTS { MATCH (a)-[:HAS_COLUMN|CONTAINS]->(d) WHERE elementId(a) IN $about } "
    "RETURN DISTINCT pid"
)
# What a name the goal is about names: declarations, tables, columns and
# fields called that, or whose name ends with it after a dot
# (``Repo.get``, ``articles.title``).
_NAMED = (
    "MATCH (n) WHERE n.repo_url = $repo AND n.snapshot_id = $snapshot "
    "AND NOT n:File "
    "AND (n.name = $name OR n.qualified_name = $name "
    "OR n.name ENDS WITH $dotted OR n.qualified_name ENDS WITH $dotted) "
    "AND (n.file_path IS NULL OR NOT n.file_path CONTAINS '/node_modules/') "
    "RETURN elementId(n) AS id, (n.name = $name OR n.qualified_name = $name) AS exact "
    "LIMIT 50"
)
# Code that loads a value of a type (or of a type holding it) from stored
# data, where one caller loads it and then hands a value of the type to
# code that writes stored data: a load-then-save round trip. When the
# type gains a member, a loader that does not load it makes the save
# drop it.
_ROUND_TRIPS = (
    "UNWIND $types AS tid MATCH (t) WHERE elementId(t) = tid "
    "AND (t:Struct OR t:Class OR t:Interface OR t:TypeAlias OR t:Type) "
    "OPTIONAL MATCH (hd)-[:CONTAINS]->(:Symbol)-[:USES_TYPE|SIGNATURE_USES]->(t) "
    "WITH t, collect(DISTINCT hd) AS hs WITH hs + [t] AS ts "
    "MATCH (h)-[:CALLS|USES_DEPENDENCY*1..2]->(l0)-[rl:SIGNATURE_USES]->(x) "
    "WHERE x IN ts AND 'returns' IN rl.roles "
    "MATCH (h)-[:CALLS*1..2]->(w0)-[rw:SIGNATURE_USES]->(y) "
    "WHERE y IN ts AND 'takes' IN rw.roles AND w0 <> l0 "
    "MATCH (w0)-[:CALLS|DISPATCHES_TO*0..3]->()-[:WRITES|WRITES_COLUMN]->(wd) "
    "WHERE wd:DbTable OR wd:DbColumn "
    "OPTIONAL MATCH (wt:DbTable)-[:HAS_COLUMN]->(wd) "
    "WITH ts, h, l0, w0, collect(DISTINCT coalesce(wt, wd)) AS saved "
    "MATCH (l0)-[:CALLS|DISPATCHES_TO*0..3]->(l)-[rr:SIGNATURE_USES]->(z) "
    "WHERE z IN ts AND 'returns' IN rr.roles "
    "AND EXISTS { MATCH (l)-[:READS|READS_COLUMN]->(d) "
    "WHERE d IN saved OR EXISTS { MATCH (s)-[:HAS_COLUMN]->(d) WHERE s IN saved } } "
    "AND NOT EXISTS { MATCH (l)-[:WRITES|WRITES_COLUMN]->(d) WHERE d:DbTable OR d:DbColumn } "
    "AND l.file_path IS NOT NULL "
    "RETURN elementId(l) AS id, l.name AS name, l.file_path AS file, "
    "l.start_line AS line, h.name AS via, h.file_path AS via_file, "
    "w0.name AS saves, [x IN ts WHERE x = z][0].name AS type, "
    "[s IN saved | s.name] AS saved"
)
# Other implementations of the interface method a place implements.
_SAME_METHOD = (
    "UNWIND $ids AS uid MATCH (i)-[:DISPATCHES_TO]->(u) WHERE elementId(u) = uid "
    "MATCH (i)-[:DISPATCHES_TO]->(s) WHERE s <> u AND s.file_path IS NOT NULL "
    "RETURN DISTINCT elementId(s) AS id, s.name AS name, s.file_path AS file, "
    "s.start_line AS line, u.name AS like, i.name AS method"
)

_ROLE = {
    "READS": "reads",
    "READS_COLUMN": "reads",
    "READS_FIELD": "reads",
    "WRITES": "writes",
    "WRITES_COLUMN": "writes",
    "WRITES_FIELD": "writes",
}


async def _read(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as s:
        return await (await s.run(query, **params)).data()


def _plain(why):
    """An engine reason as a short line: without its tier word ("exact:",
    "grouped:") or the folder it was grouped in."""
    why = re.sub(r"^(?:exact|grouped): ", "", why or "")
    return re.sub(r", in [\w./-]+(?=,|$)", "", why)


def _short_why(why, most=200):
    """A reason cut at a word boundary, never mid-word."""
    if len(why) <= most:
        return why
    return why[:most].rsplit(" ", 1)[0] + " ..."


def fold(names, most=3):
    """Entry points in a short line: up to ``most`` as they are; past that,
    those sharing a path folded into one ``N under /api/articles``."""
    names = sorted(set(names or ()))
    if len(names) <= most:
        return ", ".join(names)
    groups = {}
    for n in names:
        path = n.split(" ", 1)[-1]
        parts = [p for p in path.split("/") if p]
        groups.setdefault(
            "/" + "/".join(parts[:2]) if len(parts) >= 2 else n, []
        ).append(path)
    pieces = []
    for key, paths in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(paths) == 1:
            pieces.append(next(n for n in names if n.endswith(paths[0])))
            continue
        common = paths[0].split("/")
        for p in paths[1:]:
            q = p.split("/")
            i = 0
            while i < min(len(common), len(q)) and common[i] == q[i]:
                i += 1
            common = common[:i]
        base = "/".join(common) or key
        # Each route under the shared path, as method and the rest of its
        # path, so the folded line still says what it holds.
        tails = []
        for n in names:
            verb, _, path = n.rpartition(" ")
            if path in paths and path.startswith(base):
                rest = path[len(base):]
                tails.append(" ".join(x for x in (verb, rest) if x))
        shown = ", ".join(tails[:6]) + (f" +{len(tails) - 6}" if len(tails) > 6 else "")
        pieces.append(f"{len(paths)} under {base} ({shown})")
    more = f" +{len(pieces) - most}" if len(pieces) > most else ""
    return ", ".join(pieces[:most]) + more


def said_once(lines):
    """Lines with an entry point list already printed above shortened to
    a pointer: a long list said once reads; said fifteen times it is noise."""
    seen, out = set(), []
    for line in lines:
        head, sep, tail = line.partition("  <- ")
        if sep and len(tail) > 40:
            if tail in seen:
                line = f"{head}  <- the same entry points as above"
            seen.add(tail)
        out.append(line)
    return out


def _entries_text(serves, most=3):
    s = sorted(serves or ())
    if not s:
        return ""
    return "  <- " + fold(s, most)


def _alike(users, serving):
    """Users as picture rows: methods of one name on several types (the
    implementations of one interface: a store per database, a handler per
    API version) folded into one row naming the types, the first one's
    place, and the entry points above any of them."""
    groups = {}
    for u in users:
        name = fmt.short_name(u["name"]) or u["name"]
        owner, _, method = name.rpartition(".")
        groups.setdefault(method if owner else name, []).append((owner, u))
    out = []
    for key, members in groups.items():
        owners = sorted({o for o, _ in members if o})
        first = members[0][1]
        serves = sorted({c for _, u in members for c in serving.get(u["id"]) or ()})
        if len(owners) < 2:
            out += [u | {"serves": serving.get(u["id"])} for _, u in members]
            continue
        shown = ", ".join(owners[:3]) + (
            f" +{len(owners) - 3}" if len(owners) > 3 else ""
        )
        out.append(
            first | {"name": f"{key} x{len(owners)} ({shown})", "serves": serves}
        )
    return out


def _line(name, file, line, why="", serves=()):
    at = f"{file}:{line}" if line else file
    return (
        f"  {fmt.short_name(name) or name}  {at}"
        + (f"  {why}" if why else "")
        + _entries_text(serves)
    )


async def named(service, repo_url, snapshot_id, name):
    """Element ids of what ``name`` names in the snapshot (``_NAMED``)."""
    rows = await _read(
        service,
        _NAMED,
        repo=repo_url,
        snapshot=snapshot_id,
        name=name,
        dotted="." + name,
    )
    # A bare name (``addComment``) means every declaration called that,
    # owner-qualified or not: the agent names code the way it reads it.
    # A qualified name or a path that names something exactly means that.
    if not re.search(r"[./:\s]", name):
        return [r["id"] for r in rows]
    exact = [r["id"] for r in rows if r["exact"]]
    return exact or [r["id"] for r in rows]


# A file named as a subject: what it declares, and the entry points above
# its declarations, as a developer opening the file would see it.
_FILE_DECLS = (
    "MATCH (f:File) WHERE f.repo_url = $repo AND f.snapshot_id = $snapshot "
    "AND (f.file_path = $name OR f.file_path ENDS WITH $slashed) "
    "MATCH (f)-[:DEFINES]->(d) WHERE d.name IS NOT NULL AND NOT d:Value "
    "WITH f, d, coalesce(d.line, d.start_line) AS line "
    "RETURN f.file_path AS file, elementId(d) AS id, d.name AS name, line "
    "ORDER BY line LIMIT 400"
)


# Declarations whose name holds a name the graph lacks (``Tag`` ->
# ``TagEntity``), shortest first: what the subject could have meant.
_NEAR_NAMES = (
    "MATCH (d) WHERE d.repo_url = $repo AND d.snapshot_id = $snapshot "
    "AND d.file_path IS NOT NULL AND d.kind IS NOT NULL AND NOT d:Value "
    "AND NOT d:Field AND size($word) > 2 AND toLower(d.name) CONTAINS $word "
    "WITH d.name AS name, min(d.file_path) AS file "
    "ORDER BY size(name), name LIMIT 12 RETURN name, file"
)


async def _file_picture(service, repo_url, snapshot_id, subject):
    rows = await _read(
        service,
        _FILE_DECLS,
        repo=repo_url,
        snapshot=snapshot_id,
        name=subject,
        slashed="/" + subject.lstrip("/"),
    )
    if not rows:
        near = await _read(
            service,
            _NEAR_NAMES,
            repo=repo_url,
            snapshot=snapshot_id,
            word=subject.rsplit(".", 1)[-1].lower(),
        )
        near = [r["name"] for r in near if not br._is_test(r["file"])][:4]
        if near:
            return [
                (
                    f"{subject}: nothing in the graph has this name; "
                    f"near it: {', '.join(near)}"
                )
            ]
        return [f"{subject}: nothing in the graph has this name"]
    files = sorted({r["file"] for r in rows})
    names = list(dict.fromkeys(r["name"] for r in rows))
    more = f" +{len(names) - 8}" if len(names) > 8 else ""
    out = [", ".join(files), f"  declares {len(names)}: {', '.join(names[:8])}{more}"]
    serving = await entries(service, [r["id"] for r in rows])
    served = sorted({c for cs in serving.values() for c in cs})
    if served:
        out.append(f"  entry points above it  {fold(served)}")
    return out


async def entries(service, ids):
    """``{element id: [contract names]}``: the entry points above each."""
    ids = sorted(i for i in ids if i)
    if not ids:
        return {}
    return {r["uid"]: r["serves"] for r in await _read(service, _ENTRIES, ids=ids)}


async def picture(service, repo_url, snapshot_id, subjects, lookup):
    """Round 0: who writes, reads and calls each subject, with the entry
    points above each. ``lookup(spec)`` resolves a subject to element
    ids."""
    lines, routes = [], set()
    for subject in subjects:
        ids = await lookup(subject)
        lines.append("")
        if not ids:
            lines += await _file_picture(service, repo_url, snapshot_id, subject)
            continue
        lines.append(subject)
        lines += await _holds(service, ids)
        lines += await _named_as(service, ids)
        lines += await _data_of(service, ids)
        users = [
            u
            for u in await _read(service, _USERS, ids=sorted(ids), kinds=FUNCTION_KINDS)
            if not br._is_test(u["file"])
        ]
        serving = await entries(service, [u["id"] for u in users])
        inner = {
            r["uid"] for r in await _read(service, _INNER, ids=[u["id"] for u in users])
        }
        served = sorted({r["c"] for r in await _read(service, _SERVES, ids=sorted(ids))})
        if served:
            # An entry point's caller is outside the repository.
            lines.append(f"  serves  {fold(served)}  (called from outside)")
        if not users and not served:
            lines.append("  nothing in the graph writes, reads or calls it")
        lookups = await record_lookups(
            service, [u["id"] for u in users if u["rel"].startswith("READS")]
        )
        written = {u["id"] for u in users if u["rel"].startswith("WRITES")}
        for title, roles in (
            ("written by", ("WRITES",)),
            ("read by", ("READS",)),
            ("called by", ("CALLS", "REFERENCES_FUNCTION", "USES_DEPENDENCY")),
        ):
            mine = {u["id"]: u for u in users if u["rel"].startswith(roles)}
            if not mine:
                continue
            lines.append(f"  {title}")
            outer = sorted(
                (u for i, u in mine.items() if i not in inner),
                key=lambda x: (not serving.get(x["id"]), x["file"], x["line"] or 0),
            )
            # Places with an entry point above them first; a long list is
            # cut, naming the files of the rest.
            if title == "read by":
                # A writer that also reads is said once, under written by.
                outer = [u for u in outer if u["id"] not in written]
            outer = _alike(outer, serving)
            rest = outer[_PICTURE_MOST:]
            for u in outer[:_PICTURE_MOST]:
                lines.append(
                    "  " + _line(u["name"], u["file"], u["line"], "", u["serves"])
                )
            if rest:
                files = sorted({u["file"] for u in rest})
                lines.append(
                    f"    +{len(rest)} more in {len(files)} file(s): "
                    + ", ".join(files[:6])
                    + (" ..." if len(files) > 6 else "")
                )
            helpers = sorted(
                {
                    fmt.short_name(u["name"]) or u["name"]
                    for i, u in mine.items()
                    if i in inner
                }
            )
            if helpers:
                more = f" +{len(helpers) - 8}" if len(helpers) > 8 else ""
                lines.append(
                    f"    (+ helpers they call: {', '.join(helpers[:8])}{more})"
                )
        lines += await _sent_whole(service, ids, serving)
        lines += await _shown_in(service, ids)
        lines += _ways_in(users, serving, lookups)
        lines += await _stored(service, repo_url, snapshot_id, ids)
        lines += await _links(service, ids)
        lines += await _child_reads(service, ids)
        routes |= {c for u in users for c in serving.get(u["id"]) or ()}
        lines += await _unseen(service, ids, users, serving)
    # The checks on the way are said once, for the entry points above all
    # the subjects together.
    checks = await _checks_on_way(service, repo_url, snapshot_id, routes)
    if checks:
        lines += [""] + [c[2:] for c in checks]
    return said_once(lines)


async def _sent_whole(service, ids, serving):
    """For a field: the entry points that answer or take its whole record
    (or a type holding it) beyond those whose code is listed reading it.
    A record sent out whole carries every field without code naming one."""
    owners = {r["id"] for r in await _read(service, _FIELD_OWNERS, ids=sorted(ids))}
    if not owners:
        return []
    served, holders = await _served_types(service, owners)
    listed = {c for cs in serving.values() for c in cs}
    more = sorted(served - listed)
    if not more:
        return []
    named = sorted(
        {
            fmt.short_name(r["name"]) or r["name"]
            for r in await _read(service, _TYPE_NAMES, ids=sorted(owners))
            if r["name"]
        }
    )
    held = f" (through {_listed(holders, 3)})" if holders else ""
    return [
        (
            f"  sent whole  {len(more)} more entry point(s) take or answer "
            f"{_listed(named, 2)}{held}, carrying it with no code naming it: "
            f"{fold(more)}"
        )
    ]


# The table a subject is, or the table its type maps to, with the files
# that create it (a migration, a schema file) and where else migrations
# live in the snapshot: how a change to the table ships.
_STORED = (
    "UNWIND $ids AS i MATCH (x) WHERE elementId(x) = i "
    "OPTIONAL MATCH (x)-[:MAPS_TO]->(m:DbTable) "
    "WITH x, m UNWIND [t IN [x, m] WHERE t:DbTable] AS t "
    "WITH DISTINCT t "
    "OPTIONAL MATCH (f:File)-[d:DECLARES]->(t) "
    "OPTIONAL MATCH (c)-[:MAPS_TO]->(t) "
    "RETURN t.name AS table, collect(DISTINCT [f.path, d.rule_id]) AS made, "
    "collect(DISTINCT [c.name, coalesce(c.file_path, c.path)]) AS mapped"
)
# How a subject's table stands to other tables: the tables its rows point
# at (an owner, a parent row), the tables pointing at it, and related rows
# read together with it (on every read, or where code asks for them).
_LINKS = (
    "UNWIND $ids AS i MATCH (x) WHERE elementId(x) = i "
    "OPTIONAL MATCH (x)-[:MAPS_TO]->(m:DbTable) "
    "OPTIONAL MATCH (x)-[:MAPS_COLUMN]->(:DbColumn)<-[:HAS_COLUMN]-(c:DbTable) "
    "WITH x, m, collect(DISTINCT c) AS cs "
    "UNWIND [t IN [x, m] + cs WHERE t:DbTable] AS t "
    "WITH DISTINCT t "
    "OPTIONAL MATCH (t)-[o:REFERENCES_TABLE]->(b:DbTable) WHERE b <> t "
    "WITH t, collect(DISTINCT [b.name, o.columns]) AS out "
    "OPTIONAL MATCH (a:DbTable)-[n:REFERENCES_TABLE]->(t) WHERE a <> t "
    "WITH t, out, collect(DISTINCT [a.name, n.columns]) AS into "
    "OPTIONAL MATCH (u)-[l:READS]->(r:DbTable) "
    "WHERE l.loaded_with = t.qualified_name AND r <> t "
    "WITH t, out, into, collect(DISTINCT [r.name, l.eager, u.name]) AS loads "
    "OPTIONAL MATCH (:DbTable {repo_url: t.repo_url, snapshot_id: t.snapshot_id})"
    "-[k:REFERENCES_TABLE]->() "
    "RETURN t.name AS table, out, into, loads, count(k) > 0 AS keys_known"
)
# Tables whose rows point at a subject's table (child rows keyed by a
# parent's id), with the key columns.
_CHILDREN = (
    "UNWIND $ids AS i MATCH (x) WHERE elementId(x) = i "
    "OPTIONAL MATCH (x)-[:MAPS_TO]->(m:DbTable) "
    "WITH x, m UNWIND [t IN [x, m] WHERE t:DbTable] AS p "
    "MATCH (c:DbTable)-[k:REFERENCES_TABLE]->(p) WHERE c <> p "
    "RETURN DISTINCT elementId(p) AS p, p.name AS parent, elementId(c) AS c, "
    "c.name AS child, k.columns AS cols"
)
_SCHEMA_FILES = (
    "MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot})-[:DECLARES]->"
    "(:DbTable) RETURN DISTINCT f.path AS path"
)


def _pairs(rows):
    seen = {}
    for name, cols in rows:
        if name:
            seen.setdefault(name, set()).update(c for c in cols or () if c)
    return ", ".join(
        f"{n} ({', '.join(sorted(c))})" if c else n for n, c in sorted(seen.items())
    )


async def _links(service, ids):
    """Lines on how each table a subject is or maps to stands to the
    others: what its rows point at (or that they point at none: no owner
    or parent row is stored), what points at it, and the related rows
    read with it, on every read or where code asks for them."""
    out = []
    for r in await _read(service, _LINKS, ids=sorted(ids)):
        points = _pairs(r["out"])
        if points:
            out.append(f"  rows of {r['table']} point at  {points}")
        elif r["keys_known"]:
            # Said only where the graph holds the snapshot's foreign keys:
            # elsewhere no link is not the same as none.
            out.append(f"  rows of {r['table']} point at no other table")
        into = _pairs(r["into"])
        if into:
            out.append(f"  pointed at by  {into}")
        always = sorted({t for t, eager, _ in r["loads"] if t and eager})
        asked = {}
        for t, eager, who in r["loads"]:
            if t and not eager and who:
                asked.setdefault(t, set()).add(fmt.short_name(who) or who)
        if always:
            out.append(f"  read with it every time  {', '.join(always)} rows")
        for t, who in sorted(asked.items()):
            names = sorted(who)
            more = f" +{len(names) - 3}" if len(names) > 3 else ""
            out.append(f"  read with it on request  {t} rows, in {', '.join(names[:3])}{more}")
    return out


async def _child_reads(service, ids):
    """``read without`` lines: entry points that read rows pointing at a
    subject's table (child rows, found by the parent's id) and never read
    the parent table itself on the way. A rule on the parent row does not
    run there unless something else carries it."""
    kids = await _read(service, _CHILDREN, ids=sorted(ids))
    if not kids:
        return []

    async def routes(table_ids, rels):
        users = [
            u
            for u in await _read(service, _USERS, ids=table_ids, kinds=FUNCTION_KINDS)
            if u["rel"].startswith(rels) and not br._is_test(u["file"])
        ]
        found = await entries(service, [u["id"] for u in users])
        return set().union(*found.values()) if found else set()

    out = []
    for parent in sorted({k["p"] for k in kids}):
        mine = [k for k in kids if k["p"] == parent]
        past = await routes([parent], ("READS", "WRITES"))
        bare = []
        for k in sorted(mine, key=lambda k: k["child"]):
            alone = sorted(await routes([k["c"]], ("READS",)) - past)
            if alone:
                bare.append((k, alone))
        if not bare:
            continue
        out.append(
            f"  child rows read without {mine[0]['parent']}  "
            "(entry points reading rows that point at it, never reading it)"
        )
        bare.sort(key=lambda kr: (-len(kr[1]), kr[0]["child"]))
        for k, alone in bare[:_CHILDREN_SHOWN]:
            cols = ", ".join(sorted(c for c in k["cols"] or () if c))
            key = f" by {cols}" if cols else ""
            out.append(f"    {k['child']}{key}: {len(alone)}  {fold(alone)}")
        if len(bare) > _CHILDREN_SHOWN:
            rest = sorted(k["child"] for k, _ in bare[_CHILDREN_SHOWN:])
            out.append(f"    +{len(rest)} more tables: {', '.join(rest[:6])}")
    return out


_CHILDREN_SHOWN = 4


async def _stored(service, repo_url, snapshot_id, ids):
    """``table`` lines: what creates each table a subject is or maps to,
    and the folders the snapshot's table-creating files are in."""
    rows = await _read(service, _STORED, ids=sorted(ids))
    if not rows:
        return []
    folders = {}
    for r in await _read(service, _SCHEMA_FILES, repo=repo_url, snapshot=snapshot_id):
        folder = r["path"].rsplit("/", 1)[0] if "/" in r["path"] else "."
        folders[folder] = folders.get(folder, 0) + 1
    out = []
    for r in rows:
        made = [(f, rule) for f, rule in r["made"] if f]
        mapped = [f"{fmt.short_name(n) or n} ({f})" for n, f in r["mapped"] if n]
        if made:
            how = ", ".join(
                f"{f} ({str(rule or '').rsplit('.', 1)[-1] or 'declared'})"
                for f, rule in made[:3]
            )
            out.append(f"  table {r['table']}  created by {how}")
        else:
            out.append(
                f"  table {r['table']}  no file in the graph creates it"
                + (f"; mapped from {', '.join(mapped[:2])}" if mapped else "")
            )
        if folders:
            shown = sorted(folders.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
            out.append(
                "    tables are created in: "
                + ", ".join(f"{d} ({n} file(s))" for d, n in shown)
                + (f" +{len(folders) - 4}" if len(folders) > 4 else "")
            )
    return out


# Route handlers of the snapshot with the routes each serves: functions
# linked to a route, and functions a route-registering file names on the
# route's lines (handlers registered in place).
_HANDLERS = (
    "MATCH (h)-[k:HANDLES]->(c:Contract) "
    "WHERE h.repo_url = $repo AND h.snapshot_id = $snapshot AND NOT h:File "
    "RETURN elementId(h) AS h, c.name AS route, k.middleware AS middleware "
    "UNION MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot})"
    "-[k:HANDLES]->(c:Contract) "
    "MATCH ()-[ref:REFERENCES_FUNCTION]->(h) "
    "WHERE ref.file_path = f.path AND ref.line >= k.line "
    "AND ref.line <= coalesce(k.end_line, k.line) "
    "AND h.repo_url = $repo AND h.snapshot_id = $snapshot AND NOT h:File "
    "AND h.file_path <> f.path "
    "RETURN elementId(h) AS h, c.name AS route, k.middleware AS middleware"
)
# What each handler runs within three calls (dependencies and functions it
# hands on included): where a check on the request sits.
_ON_THE_WAY = (
    "UNWIND $ids AS i MATCH (h) WHERE elementId(h) = i "
    "MATCH (h)-[:CALLS|USES_DEPENDENCY|REFERENCES_FUNCTION*1..3]->(g) "
    "WHERE g.repo_url = h.repo_url AND g.snapshot_id = h.snapshot_id "
    "AND NOT g:File AND NOT g:Contract "
    "RETURN DISTINCT i AS h, elementId(g) AS g, g.name AS name"
)
_CHECKS_SHOWN = 4


async def _checks_on_way(service, repo_url, snapshot_id, routes):
    """``checks on the way`` lines: of the entry points above a subject,
    which run each check found in the graph (code that can stop the
    request, or whose answer the caller branches on: ``br._is_check``),
    and which run none of them."""
    if len(routes) < 2:
        return []

    async def read(tx):
        handled, found = {}, {}
        for r in await br._rows(tx, _HANDLERS, repo=repo_url, snapshot=snapshot_id):
            if r["route"] in routes:
                handled.setdefault(r["h"], set()).add(r["route"])
                # Middleware the route registration applies runs before
                # the handler: a check on the way whatever it calls.
                for m in r["middleware"] or ():
                    found.setdefault(fmt.short_name(m) or m, set()).add(r["route"])
        if not handled:
            return {}, {}
        on, names = {}, {}
        for r in await br._rows(tx, _ON_THE_WAY, ids=sorted(handled)):
            on.setdefault(r["g"], set()).update(handled[r["h"]])
            names[r["g"]] = r["name"]
        for g, served in on.items():
            if len(served) < 2 or names[g] in found:
                continue
            if await br._is_check(tx, [g], True, repo_url, snapshot_id):
                found[names[g]] = found.get(names[g], set()) | served
        return found, handled

    found, handled = await br._in_read(service, 20, read)
    if not handled:
        return []
    seen = set().union(*handled.values())
    if not found:
        return [
            f"  checks on the way  none found in the graph on {len(seen)} entry points"
        ]
    ranked = sorted(found.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    out = ["  checks on the way  (code that can stop the request, found in the graph)"]
    for name, served in ranked[:_CHECKS_SHOWN]:
        out.append(
            f"    {fmt.short_name(name) or name}: {len(served)} of {len(seen)} entry points"
        )
    if len(ranked) > _CHECKS_SHOWN:
        out.append(f"    +{len(ranked) - _CHECKS_SHOWN} more")
    bare = seen - set().union(*found.values())
    if bare:
        out.append(f"    no check found on: {fold(bare)}")
    return out


# What a record or table holds: the fields a type declares, the columns a
# table has. The first thing a developer reads before changing its data.
_HOLDS = (
    "UNWIND $ids AS i MATCH (t) WHERE elementId(t) = i "
    "AND (t:Class OR t:Struct OR t:Interface OR t:TypeAlias OR t:DbTable) "
    "OPTIONAL MATCH (t)-[:CONTAINS]->(f:Field) "
    "OPTIONAL MATCH (t)-[:HAS_COLUMN]->(c:DbColumn) "
    "WITH t, collect(DISTINCT f.name) + collect(DISTINCT c.name) AS members "
    "WHERE size(members) > 0 "
    "RETURN [l IN labels(t) WHERE l IN ['Class','Struct','Interface','TypeAlias','DbTable']][0] AS kind, "
    "t.file_path AS file, t.start_line AS line, members "
    "ORDER BY coalesce(t.file_path, '')"
)


# Field names that differ on the wire (JSON) or in the table (column).
_NAMED_AS = (
    "UNWIND $ids AS i MATCH (t) WHERE elementId(t) = i "
    "MATCH (t)-[:CONTAINS]->(f:Field) "
    "OPTIONAL MATCH (t)-[m:MAPS_COLUMN]->(c:DbColumn) WHERE m.field = f.name "
    "OR f.name ENDS WITH '.' + m.field "
    "RETURN f.name AS field, f.wire_name AS wire, collect(DISTINCT c.name) AS cols"
)


async def _named_as(service, ids):
    """``sent as`` / ``stored as`` lines: members whose JSON or column name
    is not their own name."""
    wire, cols, same = [], [], 0
    for r in await _read(service, _NAMED_AS, ids=sorted(ids)):
        short = (r["field"] or "").rsplit(".", 1)[-1]
        if r["wire"] and r["wire"] != short:
            wire.append(f"{short}->{r['wire']}")
        elif r["wire"]:
            same += 1
        for c in r["cols"]:
            col = (c or "").rsplit(".", 1)[-1]
            if col and col != short:
                cols.append(f"{short}->{col}")
    out = [] if wire or not same else ["  sent as  its own field names"]
    for title, pairs in (("sent as", wire), ("stored as", cols)):
        if pairs:
            pairs = sorted(set(pairs))
            more = f" +{len(pairs) - 10}" if len(pairs) > 10 else ""
            out.append(f"  {title}  {', '.join(pairs[:10])}{more}")
    return out


async def _holds(service, ids):
    """``holds`` lines: the members of each record or table a subject
    names, with where it is declared."""
    out = []
    for r in await _read(service, _HOLDS, ids=sorted(ids)):
        if r["file"] and br._is_test(r["file"]):
            continue
        names = sorted({m.rsplit(".", 1)[-1] for m in r["members"] if m})
        where = (
            f"{r['file']}:{r['line']}" if r["file"] and r["line"] else r["file"] or ""
        )
        kind = "table" if r["kind"] == "DbTable" else (r["kind"] or "").lower()
        more = f" +{len(names) - 16}" if len(names) > 16 else ""
        out.append(
            f"  holds  {', '.join(names[:16])}{more}  ({kind}"
            + (f", {where}" if where else "")
            + ")"
        )
    return out


# The entry points a subject itself serves: it handles the route, or a
# route table names it within the route's lines.
_SERVES = (
    "UNWIND $ids AS i MATCH (h) WHERE elementId(h) = i "
    "CALL (h) { MATCH (h)-[:HANDLES|CONSUMES]->(c:Contract) RETURN c "
    "UNION MATCH (h)<-[ref:REFERENCES_FUNCTION]-() "
    "MATCH (f:File {repo_url: h.repo_url, snapshot_id: h.snapshot_id, "
    "path: ref.file_path})-[k:HANDLES|CONSUMES]->(c:Contract) "
    "WHERE ref.line >= k.line AND ref.line <= coalesce(k.end_line, k.line) "
    "RETURN c } RETURN DISTINCT c.name AS c"
)


# Pages (template files) that show a subject or one of its members, and
# the code rendering each page.
_SHOWN = (
    "UNWIND $ids AS i MATCH (x) WHERE elementId(x) = i "
    "CALL (x) { MATCH (p:File)-[:READS_FIELD|CALLS]->(x) RETURN p "
    "UNION MATCH (x)-[:CONTAINS]->(m) MATCH (p:File)-[:READS_FIELD|CALLS]->(m) "
    "RETURN p } "
    "OPTIONAL MATCH (h)-[:CALLS]->(p) WHERE NOT h:File "
    "RETURN p.path AS page, collect(DISTINCT elementId(h)) AS by, "
    "collect(DISTINCT h.name) AS names ORDER BY page"
)


async def _shown_in(service, ids):
    """``shown in`` lines: the pages showing the subject and what renders
    each, with the entry points above it."""
    rows = [r for r in await _read(service, _SHOWN, ids=sorted(ids)) if r["page"]]
    if not rows:
        return []
    serving = await entries(service, sorted({i for r in rows for i in r["by"]}))
    out = ["  shown in"]
    for r in rows[:_PICTURE_MOST]:
        routes = sorted({c for i in r["by"] for c in serving.get(i) or ()})
        by = ", ".join(fmt.short_name(n) or n for n in sorted(r["names"])[:2])
        out.append(
            f"    {r['page']}"
            + (f"  rendered by {by}" if by else "  (nothing in the graph renders it)")
            + (f"  <- {fold(routes)}" if routes else "")
        )
    if len(rows) > _PICTURE_MOST:
        out.append(f"    +{len(rows) - _PICTURE_MOST} more page(s)")
    return out


# The tables code reads or writes itself, with their columns: the data a
# function subject works on.
_DATA_OF = (
    "UNWIND $ids AS i MATCH (f) WHERE elementId(f) = i "
    "AND (f:Function OR f:Method) "
    "MATCH (f)-[r:READS|WRITES]->(t:DbTable) "
    "OPTIONAL MATCH (t)-[:HAS_COLUMN]->(c) "
    "WITH t, collect(DISTINCT type(r)) AS how, collect(DISTINCT c.name) AS cols "
    "RETURN t.name AS table, how, cols ORDER BY t.name"
)


async def _data_of(service, ids):
    """``reads``/``writes`` lines: the tables a function subject touches
    and what each holds."""
    out = []
    for r in await _read(service, _DATA_OF, ids=sorted(ids)):
        how = " and ".join(
            w for w in ("reads", "writes") if w.upper() in r["how"]
        )
        cols = sorted({c.rsplit(".", 1)[-1] for c in r["cols"] if c})
        more = f" +{len(cols) - 16}" if len(cols) > 16 else ""
        held = f"  holds {', '.join(cols[:16])}{more}" if cols else ""
        out.append(f"  {how} table {r['table']}{held}")
    return out


# The members of a type and the project types they hold: what code added
# to the type can reach through it.
_HAS = (
    "UNWIND $ids AS i MATCH (t) WHERE elementId(t) = i "
    "AND (t:Class OR t:Struct) "
    "MATCH (t)-[:CONTAINS]->(m:Field) "
    "OPTIONAL MATCH (m)-[:USES_TYPE]->(u) "
    "WITH t, m, collect(DISTINCT u.name) AS types ORDER BY m.name "
    "RETURN t.name AS type, collect([m.name, types]) AS members"
)


_UNPLACED_SAME_NAME = (
    "UNWIND $ids AS i MATCH (d) WHERE elementId(d) = i "
    "WITH collect(DISTINCT d.file_path) AS files, "
    "collect(DISTINCT d.repo_url)[0] AS repo, "
    "collect(DISTINCT d.snapshot_id)[0] AS snap "
    "MATCH (c:UnresolvedCall {repo_url: repo, snapshot_id: snap, name: $name}) "
    "WHERE NOT c.file_path IN files "
    "RETURN c.file_path AS file, c.line AS line, c.callee AS callee "
    "ORDER BY file, line LIMIT 4"
)


async def _unplaced_same_name(service, step, ids):
    """For a step whose target is a bare name: where it was bound, and the
    calls elsewhere to something of that name the index could not place
    (the agent may have meant that)."""
    target = str(step.get("target") or "").strip()
    if not ids or not target or re.search(r"[./:\s]", target):
        return []
    rows = await _read(service, _UNPLACED_SAME_NAME, ids=sorted(ids), name=target)
    if not rows:
        return []
    files = sorted({r["file"] for r in await _read(service, _FILES_OF, ids=sorted(ids))})
    calls = ", ".join(
        f"{r['file']}:{r['line']}" + (f" ({r['callee']})" if r.get("callee") else "")
        for r in rows
    )
    return [
        (
            f"      {target} is bound to the declaration in {', '.join(files)}; "
            f"also called, unplaced by the index, at {calls}"
        )
    ]


_NAMES_FOLDER = (
    "MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot}) "
    "WHERE f.path STARTS WITH $folder + '/' "
    "AND NOT substring(f.path, size($folder) + 1) CONTAINS '/' "
    "MATCH (x)-[r:NAMES_FILE]->(f) "
    "WITH coalesce(x.file_path, x.path) AS file, "
    "CASE WHEN x:File THEN null ELSE x.name END AS name, r, f "
    "RETURN file, name, collect(DISTINCT r.line) AS lines, "
    "collect(DISTINCT r.text)[0] AS text, count(DISTINCT f) AS files "
    "ORDER BY file LIMIT 6"
)


async def _named_beside(service, plan, step):
    """For a step that adds a new file: the code that names the files
    already in that folder (a list of migrations, an embed pattern, a
    loader), which a new file there may need to join."""
    note = str(step.get("note") or "")
    if not note.startswith("in new file "):
        return []
    path = note[len("in new file "):].split(":", 1)[0].strip()
    folder = path.rpartition("/")[0]
    if not folder:
        return []
    rows = await _read(
        service,
        _NAMES_FOLDER,
        repo=plan.get("repo_url"),
        snapshot=plan.get("snapshot_id"),
        folder=folder,
    )
    if not rows:
        return []
    shown = []
    for r in rows:
        lines = sorted(x for x in r["lines"] if x)
        at = f"{r['file']}:{lines[0]}" if lines else r["file"]
        if len(lines) > 1:
            at += f"-{lines[-1]}"
        what = f" {r['name']}" if r.get("name") else ""
        how = (
            f" (\"{r['text']}\")" if r.get("text") and r["files"] > 1 and len(lines) == 1
            else f" (names {r['files']} of them)" if r["files"] > 1 else ""
        )
        shown.append(f"{at}{what}{how}")
    return [f"      files beside it in {folder} are named in code at: " + "; ".join(shown)]


_FILES_OF = (
    "UNWIND $ids AS i MATCH (d) WHERE elementId(d) = i AND d.file_path IS NOT NULL "
    "RETURN DISTINCT d.file_path AS file"
)


_IMPLEMENTED_BY = (
    "UNWIND $ids AS i MATCH (t:Interface) WHERE elementId(t) = i "
    "MATCH (x)-[:IMPLEMENTS]->(t) "
    "RETURN t.name AS type, collect(DISTINCT [x.name, x.file_path]) AS by"
)


async def _has(service, ids, owner=""):
    """``has`` lines for steps adding code to a type: its members and the
    types they hold, so what the new code can reach is in view; for an
    interface, the types implementing it, which the new member reaches.
    ``owner``: the type a ``Type.member`` name adds to, when the target
    holds several."""
    out = []

    def mine(name):
        return not owner or (name or "").rsplit(".", 1)[-1] == owner

    for r in await _read(service, _IMPLEMENTED_BY, ids=sorted(ids)):
        if not mine(r["type"]):
            continue
        by = sorted(
            n for n, f in r["by"] if n and not br._is_test(f or "")
        )
        if by:
            out.append(f"      {r['type']} is implemented by: {', '.join(by[:8])}")
    for r in await _read(service, _HAS, ids=sorted(ids)):
        if not mine(r["type"]):
            continue
        held = [
            (m.rsplit(".", 1)[-1], [t for t in types if t])
            for m, types in r["members"]
            if m
        ]
        held.sort(key=lambda h: not h[1])
        shown = [f"{n} ({', '.join(t)})" if t else n for n, t in held[:8]]
        more = f" +{len(held) - 8}" if len(held) > 8 else ""
        out.append(f"      {r['type']} has: {', '.join(shown)}{more}")
    return out


# Types stored in the tables or columns among ids (an ORM model, a struct
# filled by column), and the ids that are types themselves.
_TYPES_OF = (
    "UNWIND $ids AS i MATCH (d) WHERE elementId(d) = i "
    "CALL (d) { MATCH (t)-[:MAPS_TO|MAPS_COLUMN]->(d) RETURN t "
    "UNION MATCH (d)-[:HAS_COLUMN]->(:DbColumn)<-[:MAPS_COLUMN]-(t) RETURN t "
    "UNION MATCH (t) WHERE t = d AND (t:Class OR t:Struct OR t:Interface) RETURN t } "
    "RETURN DISTINCT elementId(t) AS id"
)


async def _unseen(service, ids, users, serving):
    """Entry points that take or answer the subject's type but have no
    read or write of it under them in the graph: a link it may miss."""
    types = [r["id"] for r in await _read(service, _TYPES_OF, ids=sorted(ids))]
    if not types:
        return []
    served, _ = await _served_types(service, set(types))
    seen = set()
    for u in users:
        seen |= set(serving.get(u["id"]) or ())
    unseen = sorted(served - seen)
    if not unseen:
        return []
    head = (
        "  not on this map  (take or answer its type, but no read or write of "
        "it is found under them; the graph may miss a link)"
    )
    return [head, "    " + fold(unseen)]


# The code and the declared types of declarations: read for what each
# hands back.
_SIGNATURE_TYPES = (
    "UNWIND $ids AS uid MATCH (u) WHERE elementId(u) = uid "
    "OPTIONAL MATCH (u)-[:SIGNATURE_USES]->(t) "
    "RETURN uid, u.source_code AS code, u.file_path AS file, "
    "collect(DISTINCT t.name) AS types, "
    "EXISTS { (u)-[:WRITES|WRITES_COLUMN]->() } AS writes"
)
_OPEN = {"(": ")", "[": "]", "{": "}"}


def _returns_text(code, path):
    """What a declaration's header says it hands back: the text after its
    parameter list, up to its body (``-> Article``, ``: Promise<ArticleRO>``,
    ``([]model.BookmarkDTO, error)``)."""
    code = code or ""
    start = code.find("(")
    if start < 0:
        return ""
    if path.endswith(".go") and code.lstrip().startswith("func ("):
        start = code.find("(", _close(code, start) + 1)
        if start < 0:
            return ""
    end = _close(code, start)
    if end < 0:
        return ""
    python = path.endswith(".py")
    depth, out = 0, []
    for ch in code[end + 1 :]:
        if depth == 0 and (ch == "{" and not python or ch == ":" and python and out):
            break
        if depth == 0 and ch == "=" and not python:
            break
        if ch in _OPEN:
            depth += 1
        elif ch in _OPEN.values():
            depth -= 1
        out.append(ch)
    return "".join(out)


def _close(text, i):
    depth = 0
    for j in range(i, len(text)):
        if text[j] in _OPEN:
            depth += 1
        elif text[j] in _OPEN.values():
            depth -= 1
            if depth == 0:
                return j
    return -1


async def record_lookups(service, ids):
    """Of ``ids``, those handing back a type of the repository (a record,
    a list of them), not a count, a flag or plain values: where the data
    leaves for the code that shows it."""
    out = set()
    for r in await _read(service, _SIGNATURE_TYPES, ids=sorted(ids)):
        if r["writes"]:
            continue
        back = _returns_text(r["code"], r["file"] or "")
        if any(
            re.search(rf"(?<![\w]){re.escape(t)}(?![\w])", back)
            for t in r["types"]
            if t
        ):
            out.add(r["uid"])
    return out


def _ways_in(users, serving, lookups):
    """Lines saying which lookups hand the data out and to which entry
    points, then the entry points reaching the data past all of them: a
    rule on reading it belongs where most of them pass."""
    writers = {u["id"] for u in users if u["rel"].startswith("WRITES")}
    readers = [
        u for u in users if u["rel"].startswith("READS") and u["id"] not in writers
    ]
    reached = (
        set().union(*(serving.get(u["id"]) or () for u in readers))
        if readers
        else set()
    )
    found = sorted(
        (u for u in readers if u["id"] in lookups and serving.get(u["id"])),
        key=lambda u: (-len(serving[u["id"]]), u["name"]),
    )
    if not found or not reached:
        return []
    if max(len(serving[u["id"]]) for u in found) < 2:
        return [
            (
                f"  handed out by  no shared lookup: each of the {len(reached)} "
                "entry points reading it reads it in its own code"
            )
        ]
    lines = [
        "  handed out by  (lookups returning it, with the entry points above each)"
    ]
    covered = set()
    # Fewest lookups that reach the most entry points: each next one adds
    # entry points the ones before it do not reach.
    while found:
        u = max(
            found,
            key=lambda x: (len(set(serving[x["id"]]) - covered), -(x["line"] or 0)),
        )
        new = set(serving[u["id"]]) - covered
        if not new or (covered and len(new) < 2 and len(found) > 3):
            break
        found = [x for x in found if x["id"] != u["id"]]
        covered |= new
        lines.append(
            f"    {u['name']}  {u['file']}:{u['line']}  {len(new)} of "
            f"{len(reached)}" + _entries_text(new)
        )
    past = sorted(reached - covered)
    if past:
        lines.append("    reading it past all of these: " + fold(past, 4))
    else:
        lines.append("    every entry point reading it passes one of these")
    return lines


# What a place does with stored data, read for a same-job reason: the
# other tables it uses beside the goal's, the columns of the goal's data
# and the members it reads, and its code (for what it hands back).
_PEER_FACTS = (
    "UNWIND $ids AS pid MATCH (p) WHERE elementId(p) = pid "
    "OPTIONAL MATCH (p)-[:READS|WRITES]->(o:DbTable) WHERE NOT elementId(o) IN $about "
    "WITH p, pid, collect(DISTINCT o.name) AS others "
    "OPTIONAL MATCH (p)-[:READS_COLUMN]->(c)<-[:HAS_COLUMN]-(t) "
    "WHERE elementId(t) IN $about OR elementId(c) IN $about "
    "WITH p, pid, others, collect(DISTINCT c.name) AS columns "
    "OPTIONAL MATCH (p)-[:READS_FIELD]->(f) "
    "RETURN pid, p.source_code AS code, p.file_path AS file, others, columns, "
    "collect(DISTINCT f.name) AS fields"
)


def _returns_short(code, file):
    back = _returns_text(code, file).strip()
    back = re.sub(r"^(->|:)\s*", "", back)
    back = re.sub(r"\s+", " ", back).strip()
    return back if len(back) <= 40 else back[:40].rsplit(" ", 1)[0] + " ..."


def _listed(names, most=4):
    names = sorted(n for n in names if n)
    more = f" +{len(names) - most}" if len(names) > most else ""
    return ", ".join(names[:most]) + more


async def peer_facts(service, about, ids):
    """``{id: text}``: what each place does with the data, as facts the
    agent judges a same job by (``reads articles.id, articles.slug; with
    users; returns Comment``)."""
    out = {}
    for r in await _read(service, _PEER_FACTS, ids=sorted(ids), about=sorted(about)):
        bits = []
        if r["columns"]:
            bits.append("reads " + _listed(r["columns"]))
        elif r["fields"]:
            bits.append("reads " + _listed(r["fields"]))
        if r["others"]:
            bits.append("with " + _listed(r["others"]))
        back = _returns_short(r["code"], r["file"] or "")
        if back:
            bits.append("returns " + back)
        out[r["pid"]] = "; ".join(bits)
    return out


def _few(names, most=3):
    return ", ".join(names[:most]) + (f" +{len(names) - most}" if len(names) > most else "")


# A return type that is a collection: an array or slice, or a generic
# list, sequence, set or iterable of something.
_MANY = re.compile(
    r"\[\]|\w\[\]|\b(?:list|List|Sequence|Iterable|Iterator|AsyncIterator|"
    r"set|Set|frozenset|tuple|Array|ReadonlyArray|Collection)\s*[\[<]"
)


def _header(signature, source):
    """A declaration's whole header: its signature, or where that was cut
    short, the source up to where the body starts."""
    signature = str(signature or "")
    if not signature.endswith("…") or not source:
        return signature
    found = re.search(r"\)\s*(?:->[^\n]*?)?:\s*\n|\{", source)
    return source[: found.end()] if found else signature


def _returns_many(signature):
    """Whether a declaration's header returns a collection: True, False,
    or None when the header shows no return type."""
    text = re.sub(r"\s+", " ", str(signature or "")).rstrip("…").strip()
    if not text:
        return None
    if "->" in text:
        ret = text.rsplit("->", 1)[1]
    else:
        # The text after the parameter list closes.
        depth, end = 0, None
        for i, ch in enumerate(text):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end = i
                    # A Go receiver comes before the name: keep looking.
                    rest = text[i + 1 :].lstrip()
                    if rest[:1].isalpha() and "(" in rest.split(" ", 1)[0]:
                        continue
                    break
        if end is None:
            return None
        ret = text[end + 1 :].lstrip(" :")
    ret = ret.strip().rstrip("{:").strip()
    if not ret:
        return None
    return bool(_MANY.search(ret))


async def peers(service, repo_url, snapshot_id, about, seeds, listed):
    """Places doing the same job as a step's code with no step of their
    own: code reading or writing, the same way, the data the goal is about
    that a step's code reads or writes; and other implementations of the
    interface method a step's code or a listed place implements. Rows
    ``{id, file, line, name, why}``."""
    out = {}
    seeds = sorted(seeds)
    if about and seeds:
        rows = await _read(
            service, _SAME_DATA, seeds=seeds, about=sorted(about), kinds=FUNCTION_KINDS
        )
        # Code that writes the data does the writing job: its peers are the
        # other writers, not every reader.
        writers = {r["like"] for r in rows if _ROLE.get(r["rel"]) == "writes"}
        for r in rows:
            if r["like"] in writers and _ROLE.get(r["rel"]) != "writes":
                continue
            out.setdefault(
                r["id"],
                {
                    **r,
                    "why": f"also {_ROLE.get(r['rel'], 'uses')} {r['data']}, "
                    f"like {fmt.short_name(r['like']) or r['like']}",
                },
            )
    if out and about:
        facts = await peer_facts(service, about, list(out))
        for ident, row in out.items():
            if facts.get(ident):
                row["why"] += f" ({facts[ident]})"
    ids = sorted(set(seeds) | set(listed))
    if ids:
        for r in await _read(service, _SAME_METHOD, ids=ids):
            out.setdefault(
                r["id"],
                {
                    **r,
                    "why": f"implements {r['method']} like "
                    f"{fmt.short_name(r['like']) or r['like']}",
                },
            )
    if seeds:
        for r in await _read(service, _SAME_READ, seeds=seeds, kinds=FUNCTION_KINDS):
            data = sorted(r["data"])
            like = fmt.short_name(r["like"]) or r["like"]
            many = _returns_many(_header(r["sig"], r["src"]))
            like_many = _returns_many(_header(r["like_sig"], r["like_src"]))
            what = (
                f"returns {'a list of' if many else 'one'} {r['type']}"
                if many is not None
                else f"returns {r['type']}"
            )
            also = (
                f", like {like}"
                if many is None or like_many is None or many == like_many
                else f"; {like} returns {'a list' if like_many else 'one'}"
            )
            out.setdefault(
                r["id"],
                {
                    **r,
                    "data": ", ".join(data),
                    "why": "also reads " + _few(data) + f" and {what}{also}",
                },
            )
        for r in await _read(service, _SAME_TEXT, seeds=seeds):
            # Query text a peer already listed uses is that peer's.
            if r["id"] in out or set(r["users"]) & set(out):
                continue
            like = fmt.short_name(r["like"]) or r["like"]
            out.setdefault(
                r["id"],
                {
                    **r,
                    "data": ", ".join(sorted(r["data"])),
                    "why": ("query text that also reads " if r["constant"] else "also reads ")
                    + _few(sorted(r["data"]))
                    + f", like {like}"
                    + (
                        f" (used by {len(r['users'])} place(s))"
                        if r["constant"] and r["users"]
                        else ""
                    ),
                },
            )
    out = {
        i: r
        for i, r in out.items()
        if i not in set(seeds) and not br._is_test(r["file"])
    }
    if out:
        helpers = {
            r["pid"]
            for r in await _read(
                service, _CALLED_BY_SEEDS, ids=sorted(out), seeds=seeds
            )
        }
        out = {i: r for i, r in out.items() if i not in helpers}
    return list(out.values())


# The stored data a new rule names: the fields, columns and tables its
# step says it uses, or what a used accessor reads (a function reading one
# or two fields; one reading more does work of its own, not one datum).
_RULE_DATA = (
    "UNWIND $ids AS uid MATCH (u) WHERE elementId(u) = uid "
    "CALL (u) { WITH u WHERE u:Field OR u:DbColumn OR u:DbTable OR u:Property "
    "RETURN u AS d "
    "UNION WITH u WHERE COUNT { (u)-[:READS_FIELD|READS_COLUMN]->() } <= 2 "
    "MATCH (u)-[:READS_FIELD|READS_COLUMN]->(d) RETURN d } "
    # The fields an accessor reads on its own object (what it was built
    # with) are its state, not data a rule decides about.
    "WITH u, d WHERE u = d OR NOT EXISTS { MATCH (o)-[:CONTAINS]->(u) "
    "WHERE (o)-[:CONTAINS]->(d) } "
    "RETURN DISTINCT elementId(d) AS id, d.name AS name"
)
# Code reading that data directly, outside the code the rule uses.
_READ_BY = (
    "UNWIND $data AS did MATCH (d) WHERE elementId(d) = did "
    "MATCH (p)-[:READS_FIELD|READS_COLUMN|READS]->(d) "
    "WHERE p.kind IN $kinds AND p.file_path IS NOT NULL "
    "AND NOT elementId(p) IN $used "
    "RETURN elementId(p) AS id, p.name AS name, p.file_path AS file, "
    "p.start_line AS line, collect(DISTINCT d.name) AS data"
)
# How many readers of a rule's data are tried for being a check.
_RULE_READERS = 40


async def rule_peers(service, repo_url, snapshot_id, rules):
    """Code already deciding with the data a new rule decides with: for
    each add step ``{step, uses}`` (element ids its ``uses`` name), the
    checks (``blast_radius._is_check``) reading the same stored fields,
    columns or tables. A new rule about when data may be used leaves them
    as they are unless they change too. Rows ``{id, file, line, name,
    why}``."""
    out = {}
    for rule in rules:
        used = sorted(rule.get("uses") or ())
        if not used:
            continue
        data = await _read(service, _RULE_DATA, ids=used)
        if not data:
            continue
        readers = await _read(
            service,
            _READ_BY,
            data=[d["id"] for d in data],
            kinds=FUNCTION_KINDS,
            used=used,
        )
        readers = [r for r in readers if not br._is_test(r["file"]) and r["id"] not in out]
        async with service.driver.session(
            database=service.database, default_access_mode="READ"
        ) as session:
            for r in readers[:_RULE_READERS]:
                why = await session.execute_read(
                    lambda tx, i=r["id"]: br._is_check(
                        tx, {i}, set(), repo_url, snapshot_id
                    )
                )
                if not why:
                    continue
                names = sorted(r["data"])
                out[r["id"]] = {
                    **r,
                    "steps": [rule["step"]],
                    "why": f"also decides with {_few(names, 2)} ({why}), "
                    f"like the rule {rule['step']} adds",
                }
    return list(out.values())


async def on_goal_data(service, ids, about, seeds):
    """Of ``ids``, those working on the data the goal is about (see
    ``_ON_GOAL_DATA``). With nothing the goal is about, all of them."""
    ids = sorted(ids)
    if not about or not ids:
        return set(ids)
    rows = await _read(
        service, _ON_GOAL_DATA, ids=ids, about=sorted(about), seeds=sorted(seeds)
    )
    return {r["pid"] for r in rows}


async def round_trips(service, types, seeds, kept_out=()):
    """Loaders a type's new member must reach (``_ROUND_TRIPS``), for the
    types among ``types`` a step changes the shape of; places a step
    already changes are left out. Rows ``{id, file, line, name, why}``."""
    if not types:
        return []
    out = {}
    for r in await _read(service, _ROUND_TRIPS, types=sorted(types)):
        if (
            r["id"] in seeds
            or br._is_test(r["file"])
            or br._is_test(r["via_file"] or "")
            # Saved to a table the new member stays out of: the member is
            # never stored, so no save drops it.
            or set(r["saved"] or ()) & set(kept_out)
        ):
            continue
        out.setdefault(
            r["id"],
            {
                **r,
                "why": f"loads {r['type']} that {fmt.short_name(r['via']) or r['via']} "
                f"then saves through {fmt.short_name(r['saves']) or r['saves']}: "
                "load the new member too, or the save drops it",
            },
        )
    return list(out.values())


def boundary_decisions(plan):
    """``{name: decision}``: DECIDE lines answered by the name they print."""
    out = {}
    for commit in plan.get("commits") or ():
        if commit["commit_id"] in (plan.get("reverted") or ()):
            continue
        change = commit["change"]
        if change.get("kind") != "decide_boundary":
            continue
        for name in change.get("names") or ():
            out[name] = change
        # A decision given as a whole DECIDE line also answers by that line.
        for line in change.get("lines") or ():
            out[line] = change
    return out


def boundary_commits(plan):
    """Every decision given by name, in the order given: two decisions on
    one name (a migration answer, then a contract answer) both stand."""
    out = []
    for commit in plan.get("commits") or ():
        if commit["commit_id"] in (plan.get("reverted") or ()):
            continue
        change = commit["change"]
        if change.get("kind") == "decide_boundary":
            out.append(change)
    return out


def line_names(boundary):
    """The names a DECIDE line is about: those before its colon."""
    head = boundary.split(":", 1)[0]
    return [n.split(" +")[0] for n in head.split(", ") if n and not n.startswith("+")]


def _answers(boundary, answered):
    """The decision answering a DECIDE line, when every name it is about
    (``Bookmark, Options +1: ...``) is decided; else None."""
    names = line_names(boundary)
    if not names:
        return None
    low = boundary.lower()
    for key, decision in answered.items():
        if ":" in key and low.startswith(key.lower()):
            return decision
    # A decision given as another whole line answers only that line.
    made = [answered.get(n) for n in names]
    made = [
        None
        if isinstance(m, dict) and any(n in line_names(x) for x in m.get("lines") or ())
        else m
        for n, m in zip(names, made)
    ]
    if all(made):
        return made[0]
    # Or a decision on the contract it names: the route is the boundary.
    for name, decision in answered.items():
        if (" " in name or "/" in name) and name in boundary:
            return decision
    return None


def recorded(reply):
    """``RECORDED`` lines: what a decision call wrote into the plan."""
    return [f"RECORDED  {line}" for line in (reply or {}).get("recorded") or ()]


# Reply keys that say a change was refused or needs more.
_REFUSALS = (
    "not_added",
    "not_decided",
    "not_found",
    "not_removed",
    "refused",
    "error",
    "unknown",
)


def refusals(reply):
    """``REFUSED`` lines, one per refused step or decision, each whole:
    what was refused and what to do instead."""
    out = []
    for key in _REFUSALS:
        value = (reply or {}).get(key)
        items = value if isinstance(value, list) else [value] if value else []
        for item in items:
            if isinstance(item, dict):
                what = item.get("target") or item.get("place") or ""
                says = item.get("says") or item.get("why") or item.get("reason")
                text = f"{what}: {says}" if what and says else str(says or item)
                picks = item.get("did_you_mean") or ()
                if picks:
                    text += " Did you mean: " + ", ".join(picks[:5])
                    # The words in brackets describe a pick; the target to
                    # send is what comes before them.
                    text += f" (send the part before the brackets, e.g. {picks[0].split(' (')[0]})"
            else:
                text = str(item)
            if f"REFUSED  {text}" not in out:
                out.append(f"REFUSED  {text}")
    return out


async def render(
    plan, reply, *, reached, decisions, steps, step_nodes, blocking=(), whole=False
):
    """One round as text: the goal, the plan's steps, and the piles of
    what the steps reach. ``reached`` and ``decisions`` are the planner's
    (``loop._reached``, ``loop._decisions``), ``steps`` its steps and
    ``step_nodes`` ``{step id: (element ids, op)}``."""
    service = plan["service"]
    # The goal is said when the plan opens and in the whole view; a reply
    # to one call says what that call changed.
    out = [f"GOAL  {plan.get('title') or ''}"] if whole else []
    out += recorded(reply)
    refused = refusals(reply)
    says = str((reply or {}).get("says") or "")
    # A call that only named places not open says so once, as refused.
    if refused and not re.sub(r"(?:\S+: )?Nothing recorded\.\s*", "", says).strip():
        says = ""
    if not whole and not (reply or {}).get("recorded") and says:
        out.append(f"DONE  {_short_why(says, 300)}")
    out += refused
    out += [f"NOTE  {line}" for line in (reply or {}).get("facts") or ()]
    if not steps:
        return out
    # Steps this call made or changed (``e3: ...`` in what the reply says).
    new_ids = set(
        re.findall(r"(?:^|; )(e[\w.]+): ", str((reply or {}).get("says") or ""))
    ) & set(steps)
    # A reply says what this call changed: the steps it made, and what they
    # reach. The whole plan is one call away (checkPlan(report=true)).
    delta = not whole
    out += [
        "",
        f"STEPS  {len(steps)}"
        + (f"; this call: {', '.join(sorted(new_ids))}" if new_ids else ""),
    ]
    for ident, s in steps.items():
        if delta and ident not in new_ids:
            continue
        if ident not in new_ids:
            # The whole view: a step made earlier is one short line.
            text = _step_line(s)
            out.append(f"  {ident}  " + (text if len(text) <= 120 else text[:119] + "…"))
            continue
        # The agent just wrote this step's note: it is not said back.
        out.append(f"  {ident}  {_step_line({**s, 'note': None} if delta else s)}")
        if ident in step_nodes and ident in new_ids:
            out += await _unplaced_same_name(service, s, step_nodes[ident][0])
        if ident in new_ids:
            out += await _named_beside(service, plan, s)
        if s.get("op") == "add" and ident in step_nodes:
            owner = str(s.get("name") or "").rpartition(".")[0].rsplit(".", 1)[-1]
            out += await _has(service, step_nodes[ident][0], owner)
    must, same, ask, recheck, decided, earlier = [], [], [], [], [], []
    # A step's own code, reached again at a line inside it, is the step.
    own = {
        (row["place"].file, fmt.short_name(row["place"].name) or row["place"].name)
        for row in reached.values()
        if row["kind"] == "step"
    }
    own_nodes = {i for nodes, _ in step_nodes.values() for i in nodes}
    # Questions that keep the plan from green come first, as the engine
    # words them; their places are not listed again.
    held_back = {a for _, anchors in blocking for a in anchors}
    # A decision on a step's own code answers a DECIDE line about it (its
    # stored table, the contracts it is served through).
    answered = {}
    for anchor, row in reached.items():
        if decisions.get(anchor):
            name = fmt.short_name(row["place"].name) or row["place"].name
            answered.setdefault(name, decisions[anchor])
    answered.update(boundary_decisions(plan))
    for anchor, row in reached.items():
        place = row["place"]
        if place.test or row["kind"] == "step" or anchor in held_back:
            continue
        if (
            row.get("node") in own_nodes
            or (place.file, fmt.short_name(place.name) or place.name) in own
        ):
            continue
        made = decisions.get(anchor)
        if made:
            decided.append((place, made))
            continue
        if delta and not (set(row.get("steps") or ()) & new_ids):
            # Reached by steps an earlier reply showed: counted, not shown
            # (only what was asked; what is only to re-test is not).
            if (
                row["kind"] in ("forced", "member", "sibling", "exit")
                and row.get("auto") is None
            ) or (row["kind"] == "stated" and row.get("asked")):
                earlier.append(place)
            continue
        why = _plain(row.get("why") or row.get("group_label") or place.mechanism or "")
        item = (place, why, row.get("node"), row)
        if row["kind"] in ("forced", "member"):
            must.append(item)
        elif row["kind"] == "sibling":
            same.append(item)
        elif row["kind"] in ("stated", "exit"):
            if row.get("asked") or row["kind"] == "exit":
                ask.append(item)
            else:
                recheck.append(item)
        else:
            recheck.append(item)
    # One line per function: a place reached at several lines, or by two
    # rules, is listed once, in the strongest pile.
    seen = {(p.file, fmt.short_name(p.name) or p.name) for p, _ in decided}
    for items in (must, same, ask, recheck):
        kept = []
        for item in sorted(items, key=lambda x: (x[0].file, x[0].line or 0)):
            key = (item[0].file, fmt.short_name(item[0].name) or item[0].name)
            if key not in seen:
                seen.add(key)
                kept.append(item)
        items[:] = kept
    serving = await entries(
        service, [n for _, _, n, _ in must + same + ask + recheck if isinstance(n, str)]
    )

    def pile(title, items, most):
        if not items:
            return
        out.extend(["", title])
        items = sorted(items, key=lambda x: (x[0].file, x[0].line or 0))
        # Places asked as one group (one answer for all) are one line.
        by_group = {}
        for item in items:
            if item[3].get("tier") == "grouped" and item[3].get("group"):
                by_group.setdefault(item[3]["group"], []).append(item)
        folded = {g: xs for g, xs in by_group.items() if len(xs) > 2}
        for group, xs in folded.items():
            names = sorted({fmt.short_name(p.name) or p.name for p, *_ in xs})
            out.append(
                f"  [{group}] {len(xs)} places, one answer: "
                + ", ".join(names[:5])
                + (f" +{len(names) - 5}" if len(names) > 5 else "")
                + f": {_short_why(xs[0][1])}"
            )
        items = [x for x in items if x[3].get("group") not in folded or x[3].get("tier") != "grouped"]
        for place, why, node, row in items[:most]:
            tag = (
                "  (changes with the step)"
                if row.get("auto") == "suggested"
                else ""
            )
            # A place asked as part of a group is answered by the group's id.
            group = row.get("group") if row.get("tier") == "grouped" else None
            why = (f"[{group}] " if group else "") + _short_why(why)
            out.append(
                _line(place.name, place.file, place.line, why, serving.get(node)) + tag
            )
        if len(items) > most:
            files = sorted({p.file for p, *_ in items[most:]})
            out.append(
                f"  +{len(items) - most} more in {len(files)} file(s): "
                + ", ".join(files[:5])
            )

    if delta:
        blocking = [
            (text, anchors)
            for text, anchors in blocking
            if any(set((reached.get(a) or {}).get("steps") or ()) & new_ids for a in anchors)
        ]
    if blocking:
        out.extend(["", "QUESTIONS"])
        out.extend(f"  {_plain(text)}" for text, _ in list(blocking)[:8])
        if len(blocking) > 8:
            out.append(f"  +{len(blocking) - 8} more")
    pile("MUST CHANGE", must, 20)
    pile("SAME JOB ELSEWHERE?", same, 10)
    pile("ASK", ask, 8)
    # Recheck places are folded to their entry points: a page or API to
    # try once, not functions to read.
    # Callers leaving out an input the step said what to do without: the
    # step's words answer for them, named once.
    without = {}
    for item in recheck:
        key = item[3].get("input_of")
        if key and str((steps.get(key[0]) or {}).get("without") or "").strip():
            without.setdefault(key, []).append(item)
    recheck = [i for i in recheck if not any(i in v for v in without.values())]
    if recheck or without:
        out.extend(["", "RECHECK  (not asked)"])
    for (step, part), items in sorted(without.items(), key=lambda kv: str(kv[0])):
        names = sorted({fmt.short_name(p.name) or p.name for p, *_ in items})
        said = str(steps[step]["without"]).strip()
        out.append(
            f"  reach {step} without {part} ({step}: {said[:80]}): "
            + ", ".join(names[:4])
            + (f" +{len(names) - 4}" if len(names) > 4 else "")
        )
    if recheck:
        by_entry = {}
        for place, why, node, row in recheck:
            key = tuple(sorted(serving.get(node) or ())) or ("(no entry point found)",)
            by_entry.setdefault(key, []).append(place)
        # A reply to one call names the biggest few; the whole view more.
        most = 8 if whole else 3
        for key, places in sorted(by_entry.items(), key=lambda kv: -len(kv[1]))[:most]:
            names = sorted({fmt.short_name(p.name) or p.name for p in places})
            shown = fold(key)
            out.append(
                f"  {shown}: {', '.join(names[:4])}"
                + (f" +{len(names) - 4}" if len(names) > 4 else "")
            )
        if len(by_entry) > most:
            out.append(f"  +{len(by_entry) - most} more entry point group(s)")
    bounds, answered_bounds = [], []
    for b in await _boundaries(service, step_nodes, steps):
        made = _answers(b, answered)
        if made:
            answered_bounds.append((b.split(":", 1)[0], made))
        else:
            bounds.append(b)
    if bounds:
        out.extend(
            [
                "",
                "DECIDE",
            ]
            + [f"  {b}" for b in bounds]
        )
    settled = []
    checked = await goal_check(
        service,
        plan.get("about") or (),
        step_nodes,
        steps,
        answered=answered,
        settled=settled,
    )
    answered_bounds += settled
    if (decided or answered_bounds) and not delta:
        shown = [
            (fmt.short_name(place.name) or place.name, made) for place, made in decided
        ]
        # A boundary answered by a decision already listed is not repeated.
        shown += [
            (name, made)
            for name, made in answered_bounds
            if not any(m is made for _, m in shown)
        ]
        out.extend(["", f"DECIDED  {len(shown)}"])
        for name, made in shown[:8]:
            reason = (made.get("reason") or "")[:100]
            out.append(
                f"  {name}: "
                + (
                    "no change needed"
                    if made["verdict"] == "not_same" or made.get("no_change")
                    else made["verdict"]
                )
                + (f" ({reason})" if reason else "")
            )
        if len(shown) > 8:
            out.append(f"  +{len(shown) - 8} more")
    out.extend(checked)
    # A goal name the agent said something about is answered: not repeated.
    spoken = {n.lower() for n in boundary_decisions(plan)}
    for a in decisions:
        if a in reached:
            name = (fmt.short_name(reached[a]["place"].name) or reached[a]["place"].name).lower()
            spoken |= {name, name.rsplit(".", 1)[-1]}
    out += await untouched(
        service, plan.get("about_ids") or {}, step_nodes, steps, said=spoken
    )
    earlier_names = sorted({fmt.short_name(p.name) or p.name for p in earlier})
    if earlier_names:
        out.extend(
            [
                "",
                f"EARLIER  {len(earlier_names)} place(s) earlier steps reach, "
                "not decided yet: "
                + ", ".join(earlier_names[:5])
                + (f" +{len(earlier_names) - 5}" if len(earlier_names) > 5 else "")
                + " (checkPlan shows them)",
            ]
        )
    out.extend(
        [
            "",
            (
                "NEXT  add or change a step, or say what you decide about any "
                "line above in your own words: "
                'decide=[{"places": [name], "reason": ...}]. '
                "checkPlan(report=true) is the plan to hand on."
            ),
        ]
    )
    return out


# Steps' code and the code it calls a few calls down: whether a step
# changes how a user of the goal's data works.
_STEP_REACH = (
    "UNWIND $seeds AS sid MATCH (s) WHERE elementId(s) = sid "
    "MATCH (s)-[:CALLS|DISPATCHES_TO*0..3]->(u) WHERE elementId(u) IN $users "
    "RETURN DISTINCT elementId(u) AS id"
)


# Ops whose step rewrites the code it targets, header included: an entry
# point above such code has a step on its way. A rename keeps the code.
_CODE_OPS = ("change_behaviour", "change_signature", "remove", "replace", "move")


# Subjects a step is on: a step's code is the subject, inside it, holds
# it, or reads, writes or calls it directly; or the subject calls or takes
# the step's code directly, so it gets what the step changes.
_TOUCHED = (
    "UNWIND $subjects AS a MATCH (x) WHERE elementId(x) = a "
    "MATCH (s) WHERE elementId(s) IN $steps "
    "AND (s = x OR (x)-[:CONTAINS]->(s) OR (s)-[:CONTAINS]->(x) "
    "OR (s)-[:READS|WRITES|CALLS|READS_FIELD|WRITES_FIELD|USES_TYPE]->(x) "
    "OR (s)-[:READS|WRITES|CALLS|READS_FIELD|WRITES_FIELD]->()<-[:CONTAINS]-(x) "
    "OR (x)-[:CALLS|REFERENCES_FUNCTION]->(s)) "
    "RETURN DISTINCT a"
)


async def untouched(service, about_ids, step_nodes, steps=None, said=()):
    """The names the goal is about that no step is on yet, as a fact. A
    step adding a member (``Owner.member``) is on its owner."""
    nodes = sorted({i for ids, _ in step_nodes.values() for i in ids})
    owners = {
        str(step.get("name") or "").split(":", 1)[0].rsplit(".", 1)[0].strip()
        for step in (steps or {}).values()
        if step.get("op") == "add" and "." in str(step.get("name") or "").split(":", 1)[0]
    }
    named = {n: ids for n, ids in about_ids.items() if ids}
    if not named:
        return []
    every = sorted({i for ids in named.values() for i in ids})
    hit = (
        {r["a"] for r in await _read(service, _TOUCHED, subjects=every, steps=nodes)}
        if nodes
        else set()
    )
    left = [
        n
        for n, ids in named.items()
        if not hit & set(ids)
        and n not in owners
        and n.lower() not in said
        and n.rsplit(".", 1)[-1].lower() not in said
    ]
    if not left:
        return []
    return [
        "",
        f"GOAL NAMES NO STEP IS ON  {len(left)} of {len(named)}: " + ", ".join(left),
    ]


async def goal_check(
    service, about, step_nodes, steps, answered=None, settled=None, names=None
):
    """Lines walking the plan against the goal: the entry points reading or
    writing the goal's data with no step on their way, and, when no step
    yet changes any code using that data (only its shape), the places
    handing it out where a rule could go. Empty when every entry point
    passes a step. An entry point decided by name (``answered``: the route
    or the code under it) is left out and added to ``settled`` as
    ``(name, decision)``; ``names`` collects every name the lines print,
    so a decision can name them."""
    answered = answered or {}
    if not about:
        return []
    users = [
        u
        for u in await _read(service, _USERS, ids=sorted(about), kinds=FUNCTION_KINDS)
        if not br._is_test(u["file"])
    ]
    if not users:
        return []
    serving = await entries(service, [u["id"] for u in users])
    behaviour = sorted(
        {i for sid, (nodes, op) in step_nodes.items() if op in _CODE_OPS for i in nodes}
    )
    touched = (
        {
            r["id"]
            for r in await _read(
                service,
                _STEP_REACH,
                seeds=behaviour,
                users=[u["id"] for u in users],
            )
        }
        if behaviour
        else set()
    )
    on_way = set()
    step_entries = await entries(service, behaviour) if behaviour else {}
    for routes in step_entries.values():
        on_way |= set(routes)
    out, shown = [], set()
    for title, prefix in (("reading", "READS"), ("writing", "WRITES")):
        mine = set()
        for u in users:
            if u["rel"].startswith(prefix):
                mine |= set(serving.get(u["id"]) or ())
        left = []
        for e in sorted(mine - on_way - shown):
            under = _under(e, users, serving, prefix)
            if names is not None:
                names.update([e, *under])
            made = answered.get(e) or next(
                (answered[n] for n in under if answered.get(n)), None
            )
            if made:
                if settled is not None:
                    settled.append((e, made))
                shown.add(e)
                continue
            left.append(e)
        shown |= set(left)
        if left:
            out.append(
                f"  {title} it: "
                + (
                    ", ".join(_by(e, users, serving, prefix) for e in left)
                    if len(left) <= 3
                    else fold(left)
                )
            )
    if not out:
        return []
    head = ["", "NO STEP ON THE WAY  (entry points using it that no step's code is on)"]
    if not touched:
        # Only its shape changes: where the data is handed out says more
        # than every entry point above it.
        head.append("  no step changes code that reads or writes it, only its shape")
        lookups = await record_lookups(
            service, [u["id"] for u in users if u["rel"].startswith("READS")]
        )
        ways = _ways_in(users, serving, lookups)
        if ways:
            return head + ways
    return head + out


def _under(entry, users, serving, prefix):
    """The short names of the code under an entry point that uses the data."""
    return sorted(
        {
            fmt.short_name(u["name"]) or u["name"]
            for u in users
            if u["rel"].startswith(prefix) and entry in (serving.get(u["id"]) or ())
        }
    )


def _by(entry, users, serving, prefix):
    """An entry point with the code under it that uses the data:
    ``GET /api/articles (filter_articles)``."""
    names = _under(entry, users, serving, prefix)
    if not names or len(names) > 2:
        return entry
    return f"{entry} ({', '.join(names)})"


_ASPECT = {
    "behaviour": "change behaviour",
    "signature": "change header",
    "name": "rename",
    "location": "move",
}


def _step_line(step):
    """``op target[.name] [parts]: what``: a step as a developer says it."""
    op = step.get("op") or ""
    if op == "modify":
        op = _ASPECT.get(step.get("aspect"), "change")
    target = step.get("target") or ""
    if "::" in target:
        # A step the engine derived names its target by qualified name.
        target = fmt.short_name(target) or target
    if step.get("op") == "add" and step.get("name"):
        kind = f"{step['kind']} " if step.get("kind") else ""
        target = (
            f"{kind}{step['name']} to {target}" if target else f"{kind}{step['name']}"
        )
    elif step.get("name") or step.get("to"):
        target += f" -> {step.get('name') or step.get('to')}"
    parts = f" [{', '.join(step['parts'])}]" if step.get("parts") else ""
    what = step.get("note") or step.get("signature") or ""
    return f"{op} {target}{parts}" + (f": {what}" if what else "")


_SHAPE_OPS = frozenset({"add", "change_signature", "remove", "rename"})


async def _boundaries(service, step_nodes, steps=None):
    """What a step changes that other code depends on: stored data (its
    rows need a migration) and served contracts (their callers outside)."""
    ids = sorted({i for nodes, _ in step_nodes.values() for i in nodes})
    if not ids:
        return []
    files = sorted(
        {
            str(s.get("target") or "").split(":", 1)[0]
            for s in (steps or {}).values()
            if s.get("target")
        }
    )
    lines = []
    for r in await _read(service, _KINDS, ids=ids, files=files):
        if r["made_here"]:
            continue
        if r["stored"]:
            lines.append(
                f"{r['name']}: stored data changes; existing rows need a migration"
            )
        elif r["contract"]:
            lines.append(f"{r['name']}: served contract changes; its outside callers")
    # A step adding or reshaping members of a type stored in a table: the
    # table needs the column too, or the member stays out of it on purpose.
    shaped = sorted(
        {
            i
            for sid, (nodes, op) in step_nodes.items()
            if op in _SHAPE_OPS
            or (steps or {}).get(sid, {}).get("aspect") in ("signature", "name")
            for i in nodes
        }
    )
    # A step on a whole record type may change what it holds even when it
    # names no member, so its tables are said too.
    shaped = sorted(
        set(shaped)
        | {r["id"] for r in await _read(service, _WHOLE_TYPES, ids=ids)}
    )
    for r in await _read(service, _STORED_AS, ids=shaped) if shaped else ():
        tables = ", ".join(sorted(r["tables"]))
        lines.append(
            f"{r['type']}: stored in {tables}; a new or changed member needs "
            "its column and a migration, or stays out of the table on purpose"
        )
    lines += await _contracts(service, shaped)
    return list(dict.fromkeys(lines))


async def _served_types(service, start):
    """``(entry points, holder names)``: the entry points that take or
    answer one of the types ``start``, or a type holding one of them."""
    via, seen, frontier = {}, set(start), set(start)
    for _ in range(3):
        if not frontier:
            break
        nxt = set()
        for r in await _read(service, _HOLDERS, ids=sorted(frontier)):
            if r["id"] not in seen and not br._is_test(r["file"] or ""):
                seen.add(r["id"])
                nxt.add(r["id"])
                via[r["name"]] = True
        frontier = nxt
    served, holders = set(), set()
    for r in await _read(service, _CONTRACT_TYPES, ids=sorted(seen)):
        # A call counts when what it returns is the type.
        if r["code"] is not None and not re.search(
            rf"(?<![\w]){re.escape(r['type'] or '')}(?![\w])",
            _returns_text(r["code"], r["file"] or ""),
        ):
            continue
        served.add(r["contract"])
        if r["type"] in via:
            holders.add(r["type"])
    return served, holders


async def _contracts(service, shaped):
    """Entry points that take or answer a reshaped type, or a type holding
    it, with the holder named: what their outside callers send or get may
    change."""
    if not shaped:
        return []
    # A field's record is reshaped with it; a method's class is not (its
    # header changes, not the data the class carries).
    start = set(shaped) | {
        r["id"] for r in await _read(service, _FIELD_OWNERS, ids=shaped)
    }
    served, holders = await _served_types(service, start)
    if not served:
        return []
    names = sorted(served)
    held = f" (through {_listed(holders, 3)})" if holders else ""
    named = sorted(
        {
            fmt.short_name(r["name"]) or r["name"]
            for r in await _read(service, _TYPE_NAMES, ids=sorted(start))
            if r["name"]
        }
    )
    line = (
        f"{_listed(named, 2)}: {len(names)} entry point(s) take or answer it{held}: "
        f"{fold(names)}; their outside callers see the change"
    )
    return [line]
