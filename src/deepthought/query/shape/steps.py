"""The code a component's flows run, one row per declaration reached.

A component's flows start at its functions and methods that handle a
contract (a route, an RPC, a message) or that nothing calls, tests
included. Each is walked the way every flow is (``walk``): down calls and
dispatches, inside its process and its instantiation. A row holds one
declaration a start reaches, the call lines that lead to it and its own
effects, for a view to lay out as steps.

Row fields: ``entry``, ``entry_name``, ``entry_file``, ``entry_line``,
``triggers`` [{relation, id, name, line, carries [{direction, name, file,
line}]}], ``code`` {id, name, file, start, end}, ``order`` (call lines on
the first path that reaches it), ``effects`` [{relation, line, decides,
stops_with, payload_keys, id, name, table {id, name}, answer {id, name, file, line}}] and ``unresolved``
(calls the analysis could not link).
"""

from __future__ import annotations

from collections import defaultdict

from .walk import hops, is_test, processes, reach

# The links a step is drawn from; a call (linked, or to a library), or a
# read of a field or module value, is a step only where a branch tests
# what it gives (``decides``).
CHECK_LINKS = ("CALLS", "HAS_UNRESOLVED_CALL", "READS_FIELD", "READS_VALUE")
EFFECT_LINKS = (
    "READS",
    "WRITES",
    "READS_COLUMN",
    "WRITES_COLUMN",
    "REQUESTS",
    "PUBLISHES",
    "READS_ENV",
    *CHECK_LINKS,
)
# What answers a request or a message on the other side.
ANSWERED_BY = {"REQUESTS": "HANDLES", "PUBLISHES": "CONSUMES"}

_DECLARATIONS = (
    "MATCH (e:Symbol) WHERE e.file_path IN $files AND (e:Function OR e:Method) "
    "RETURN elementId(e) AS node, e.qualified_name AS entry, "
    "coalesce(e.display_name, e.name) AS entry_name, "
    "e.file_path AS entry_file, e.start_line AS entry_line"
)

_CALLED = (
    "MATCH (a)-[:CALLS|DISPATCHES_TO|REFERENCES_FUNCTION|USES_FIXTURE]->(e) "
    "WHERE elementId(e) IN $ids "
    "RETURN DISTINCT elementId(e) AS node"
)

_TRIGGERS = (
    "MATCH (e)-[h:HANDLES|CONSUMES]->(k:Contract) WHERE elementId(e) IN $ids "
    "RETURN elementId(e) AS node, elementId(k) AS contract, type(h) AS relation, "
    "k.qualified_name AS id, coalesce(k.display_name, k.name) AS name, "
    "h.line AS line"
)

_CARRIES = (
    "MATCH (k:Contract)-[c:CARRIES]->(ty) WHERE elementId(k) IN $ids "
    "RETURN elementId(k) AS contract, c.direction AS direction, "
    "coalesce(ty.display_name, ty.name) AS name, ty.file_path AS file, "
    "ty.start_line AS line"
)

_CLIENTS = (
    "MATCH (d)-[:REQUESTS|PUBLISHES]->(k:Contract) WHERE elementId(k) IN $ids "
    "RETURN elementId(k) AS contract, coalesce(d.file_path, d.path) AS file"
)

_CODE = (
    "MATCH (s) WHERE elementId(s) IN $ids "
    "OPTIONAL MATCH (s)-[:HAS_UNRESOLVED_CALL]->(u) "
    "RETURN elementId(s) AS node, s.qualified_name AS id, "
    "coalesce(s.display_name, s.name) AS name, s.file_path AS file, "
    "s.start_line AS start, s.end_line AS end, count(u) AS unresolved"
)

_EFFECTS = (
    "MATCH (s)-[r:" + "|".join(EFFECT_LINKS) + "]->(x) WHERE elementId(s) IN $ids "
    "AND (NOT type(r) IN $checks OR r.decides IS NOT NULL) "
    "OPTIONAL MATCH (t:Contract)-[:HAS_COLUMN]->(x) "
    "RETURN elementId(s) AS node, elementId(x) AS target, type(r) AS relation, "
    "r.line AS line, r.decides AS decides, r.stops_with AS stops_with, "
    "r.payload_keys AS payload_keys, "
    "x.qualified_name AS id, "
    "coalesce(x.callee, x.display_name, x.name) AS name, "
    "t.qualified_name AS table_id, "
    "coalesce(t.display_name, t.name) AS table_name"
)

_ANSWERS = (
    "MATCH (o:Symbol)-[a:HANDLES|CONSUMES]->(x) WHERE elementId(x) IN $ids "
    "RETURN elementId(x) AS target, type(a) AS how, o.qualified_name AS id, "
    "coalesce(o.display_name, o.name) AS name, o.file_path AS file, "
    "o.start_line AS line"
)


async def _chunked(read, query, ids, **parameters):
    rows = []
    ids = sorted(ids)
    for at in range(0, len(ids), 500):
        rows.extend(await read(query, ids=ids[at : at + 500], **parameters))
    return rows


async def component_rows(read, files, *, max_depth=12, max_nodes=5000):
    """The rows (see the module) of the flows that start in ``files``."""
    declarations = {
        row["node"]: row
        for at in range(0, len(files), 500)
        for row in await read(_DECLARATIONS, files=sorted(files)[at : at + 500])
        if not is_test(row["entry_file"])
    }
    # Called from tests only is still called: such code is a helper or a
    # factory a test drives, not something started from outside.
    called = {row["node"] for row in await _chunked(read, _CALLED, declarations)}
    triggers = defaultdict(list)
    for row in await _chunked(read, _TRIGGERS, declarations):
        triggers[row["node"]].append(row)
    starts = sorted(n for n in declarations if triggers[n] or n not in called)
    callees, info = await hops(read, starts, max_depth)
    for n in starts:
        row = declarations[n]
        info[n] = (row["entry_name"], row["entry_file"], row["entry_line"])
    bounds = await processes(read, {i[1] for i in info.values()})
    reached_by, _, _ = reach(starts, callees, info, bounds, max_depth, max_nodes)

    contracts = {t["contract"] for rows in triggers.values() for t in rows}
    carried = defaultdict(list)
    for row in await _chunked(read, _CARRIES, contracts):
        carried[row["contract"]].append(row)
    clients = defaultdict(list)
    for row in await _chunked(read, _CLIENTS, contracts):
        if row["file"] and not is_test(row["file"]):
            clients[row["contract"]].append(row["file"])
    bounds = await processes(
        read,
        {i[1] for i in info.values()}
        | {r["file"] for rows in carried.values() for r in rows}
        | {f for files in clients.values() for f in files},
    )
    nodes = {n for order in reached_by.values() for n in order}
    code = {row["node"]: row for row in await _chunked(read, _CODE, nodes)}
    effects = defaultdict(list)
    for row in await _chunked(read, _EFFECTS, nodes, checks=list(CHECK_LINKS)):
        effects[row["node"]].append(row)
    answers = {}
    targets = {e["target"] for rows in effects.values() for e in rows}
    for row in sorted(
        await _chunked(read, _ANSWERS, targets),
        key=lambda r: (r["file"] or "", r["line"] or 0, r["id"] or ""),
    ):
        answers.setdefault((row["target"], row["how"]), row)

    out = []
    for start in starts:
        entry = declarations[start]
        home = bounds.component_of.get(entry["entry_file"])
        row_triggers = [
            {
                **{k: t[k] for k in ("relation", "id", "name", "line")},
                # The contract's types as this process answers with them,
                # not a client's copy of them.
                "carries": [
                    {k: c[k] for k in ("direction", "name", "file", "line")}
                    for c in carried[t["contract"]]
                    if bounds.serves(home, c["file"], clients[t["contract"]])
                ],
            }
            for t in sorted(
                triggers[start], key=lambda t: (t["id"] or "", t["line"] or 0)
            )
        ]
        for node, order in reached_by[start].items():
            found = code.get(node)
            if found is None:
                continue
            out.append(
                {
                    "entry": entry["entry"],
                    "entry_name": entry["entry_name"],
                    "entry_file": entry["entry_file"],
                    "entry_line": entry["entry_line"],
                    "triggers": row_triggers,
                    "code": {
                        k: found[k] for k in ("id", "name", "file", "start", "end")
                    },
                    "order": order,
                    "effects": [_effect(e, answers) for e in effects.get(node, ())],
                    "unresolved": found["unresolved"],
                }
            )
    return out


def _effect(row, answers):
    table = (
        {"id": row["table_id"], "name": row["table_name"]}
        if row["table_id"] is not None
        else None
    )
    answer = answers.get((row["target"], ANSWERED_BY.get(row["relation"])))
    return {
        "relation": row["relation"],
        "line": row["line"],
        "decides": row["decides"],
        "stops_with": row["stops_with"],
        "payload_keys": row["payload_keys"],
        "id": row["id"],
        "name": row["name"],
        "table": table,
        "answer": (
            {k: answer[k] for k in ("id", "name", "file", "line")} if answer else None
        ),
    }
