"""Flows: what each entry point runs, read as its signature.

A flow starts where something outside the code starts it: a handler that
serves a contract (an HTTP route, an RPC method, a GraphQL field) or
consumes a message destination. Code that has effects (it writes data or
sends to a contract) but that no entry point reaches starts a flow of its
own, marked as having no known caller: nothing in the code that was read
calls it, so something outside starts it (a screen, a job, a command line)
or nothing does.

From its start a flow runs every declaration reached through calls and
interface dispatch, test code left out. Its *signature* is what those
declarations do that another part of the system can see:

- reads: tables, columns, environment variables, configuration keys,
  metadata and datastores (``READS``, ``READS_COLUMN``, ``READS_ENV``,
  ``READS_CONFIG``, ``READS_METADATA``, ``USES_DATASTORE``);
- checks: calls whose answer or failure a branch tests (``CALLS.decides``),
  with what the handler then does (``CALLS.catch_handling``);
- writes: tables, columns and metadata (``WRITES``, ``WRITES_COLUMN``,
  ``SETS_METADATA``);
- sends: requests and messages to contracts (``REQUESTS``, ``PUBLISHES``);
- answers: the types its contract carries back (``CARRIES``, response side),
  and takes: what it carries in (request side);
- blind: calls inside the flow that no resolver linked, for reasons other
  than leaving the repository for a library (``HAS_UNRESOLVED_CALL``).

Every element names the place it comes from and the evidence of the link
that holds it. Flows join each other across services: a send continues in
the flows that serve or consume the same contract, and a write is shared
with the flows that read the same table or column.

The walk and the facts are plain reads over one snapshot. They run through
``checkout_cypher.rewrite``, so the same code reads a plan layer's checkout
when the caller passes that layer's parameters.
"""

from __future__ import annotations

from collections import defaultdict

from ...analysis.engine.edge_coverage import EXTERNAL_REASONS
from .walk import Reader, hops, is_test, per_node, processes, reach, snapshot_reader

__all__ = ["Reader", "flow_cards", "select", "snapshot_reader"]

READ_LINKS = (
    "READS",
    "READS_COLUMN",
    "READS_ENV",
    "READS_CONFIG",
    "READS_METADATA",
    "USES_DATASTORE",
)
WRITE_LINKS = ("WRITES", "WRITES_COLUMN", "SETS_METADATA")
SEND_LINKS = ("REQUESTS", "PUBLISHES")
# Reads of a field or module value a branch tests (``decides``): a check
# on a value, as a CALLS link with ``decides`` is a check on an answer.
VALUE_CHECK_LINKS = ("READS_FIELD", "READS_VALUE")
CHECK_LINKS = ("CALLS", *VALUE_CHECK_LINKS)
ENTRY_LINKS = ("HANDLES", "CONSUMES")
WALK_LINKS = ("CALLS", "DISPATCHES_TO")
# Links that start a flow from outside the code base: what calls or names a
# declaration as a value. A declaration none of these reach is a root.
CALLER_LINKS = ("CALLS", "DISPATCHES_TO", "REFERENCES_FUNCTION", "USES_FIXTURE")

KINDS = ("reads", "checks", "writes", "sends", "answers", "takes", "blind")

_ENTRIES = (
    "MATCH (h:Symbol)-[r:HANDLES|CONSUMES]->(c:Contract) "
    "RETURN elementId(h) AS id, elementId(c) AS contract_id, h.name AS name, "
    "h.file_path AS file, h.start_line AS line, type(r) AS how, "
    "r.line AS at, r.evidence_type AS evidence, c.name AS contract, "
    "r.middleware AS middleware, "
    "[l IN labels(c) WHERE NOT l IN ['GraphNode', 'Contract']] AS kinds"
)

# The declarations a route reader names as the route's middleware: code a
# request runs before the handler (an auth check, a logger, a recovery).
_MIDDLEWARE = (
    "MATCH (m) WHERE m.qualified_name IN $names "
    "RETURN elementId(m) AS id, m.qualified_name AS qualified_name, "
    "m.name AS name, coalesce(m.file_path, m.path) AS file, m.start_line AS line"
)

_CALLERS = (
    "MATCH (a)-[r:CALLS|DISPATCHES_TO|REFERENCES_FUNCTION|USES_FIXTURE]->(b) "
    "WHERE elementId(b) IN $ids "
    "RETURN elementId(b) AS id, elementId(a) AS src, a.name AS name, "
    "coalesce(a.file_path, a.path) AS file, a.start_line AS line"
)

_EFFECTS = (
    "MATCH (d)-[r:WRITES|WRITES_COLUMN|SETS_METADATA|REQUESTS|PUBLISHES]->(x) "
    "RETURN DISTINCT elementId(d) AS id, d.name AS name, "
    "coalesce(d.file_path, d.path) AS file, d.start_line AS line"
)

_FACTS = (
    "MATCH (d)-[r]->(x) WHERE elementId(d) IN $ids AND type(r) IN $links "
    "AND (NOT type(r) IN $checks OR r.decides IS NOT NULL) "
    "RETURN elementId(d) AS id, d.name AS within, "
    "coalesce(d.file_path, d.path) AS file, type(r) AS how, r.line AS line, "
    "r.evidence_type AS evidence, r.decides AS decides, r.dispatch AS dispatch, "
    "r.stops_with AS stops_with, r.payload_keys AS payload_keys, "
    "r.catch_handling AS handling, "
    "coalesce(x.callee, x.name) AS target, x.reason AS reason, "
    "x.literal_in AS literal_in, x.literal_lines AS literal_lines, "
    "x.callee_read_line AS callee_read_line, x.callee_read_name AS callee_read_name, "
    "x.call_id AS call_id, "
    "[l IN labels(x) WHERE NOT l IN ['GraphNode', 'Contract']] AS kinds"
)

_CARRIES = (
    "MATCH (c)-[r:CARRIES]->(t) WHERE elementId(c) IN $ids "
    "RETURN elementId(c) AS contract_id, r.direction AS direction, "
    "t.name AS target, r.file_path AS file, r.line AS line, "
    "r.evidence_type AS evidence"
)

_CONTRACT_USERS = (
    "MATCH (d)-[r:REQUESTS|PUBLISHES]->(c) WHERE elementId(c) IN $ids "
    "RETURN elementId(c) AS contract_id, elementId(d) AS id, d.name AS name, "
    "coalesce(d.file_path, d.path) AS file, r.line AS line, type(r) AS how"
)

_FACT_LINKS = list(READ_LINKS + WRITE_LINKS + SEND_LINKS + CHECK_LINKS) + [
    "HAS_UNRESOLVED_CALL",
]


per_node(_MIDDLEWARE, "names", "qualified_name", "key")
per_node(_CALLERS, "ids", "id")
per_node(_FACTS, "ids", "id")


def _place(file, line):
    return f"{file}:{line}" if line is not None else (file or "?")


async def _roots(read, holders, max_depth):
    """The declarations and files nothing calls or names as a value that
    reach ``holders`` through callers, tests left out: code only tests
    call is neither a root nor climbed from. ({root}, {node: info})."""
    seen = set(holders)
    callers = defaultdict(set)
    info = {}
    frontier = sorted(holders)
    for _ in range(max_depth):
        if not frontier:
            break
        found = set()
        for chunk in range(0, len(frontier), 500):
            for row in await read(_CALLERS, ids=frontier[chunk : chunk + 500]):
                callers[row["id"]].add(row["src"])
                # Called from a test is called, but the walk does not climb
                # into the test: it starts nothing outside it.
                if is_test(row["file"]):
                    continue
                info[row["src"]] = (row["name"], row["file"], row["line"])
                if row["src"] not in seen:
                    seen.add(row["src"])
                    found.add(row["src"])
        frontier = sorted(found)
    return {n for n in seen if not callers.get(n)}, info


def _element(kind, row):
    """One signature element from a fact row, or None."""
    how, target = row["how"], row["target"]
    place = _place(row["file"], row["line"])
    if kind == "checks":
        return {
            "what": target,
            "link": how,
            "decides": row["decides"],
            "stops_with": row.get("stops_with"),
            "handling": row["handling"],
            "within": row["within"],
            "at": place,
            "evidence": row["evidence"],
        }
    if kind == "blind":
        return {
            "what": target,
            "reason": row["reason"],
            "within": row["within"],
            "at": place,
        }
    element = {
        "what": target,
        "kind": (row["kinds"] or ["?"])[0],
        "link": how,
        "within": row["within"],
        "at": place,
        "evidence": row["evidence"],
    }
    if row.get("payload_keys"):
        # The keys of the literal the message is built from.
        element["keys"] = list(row["payload_keys"])
    return element


def _kind_of(row):
    how = row["how"]
    if how in READ_LINKS:
        return "reads"
    if how in WRITE_LINKS:
        return "writes"
    if how in SEND_LINKS:
        return "sends"
    if how in CHECK_LINKS:
        return "checks"
    if how == "HAS_UNRESOLVED_CALL":
        # A library's call whose answer a branch tests is a check; any
        # other call nothing linked is a blind spot.
        if row["reason"] in EXTERNAL_REASONS:
            return "checks" if row["decides"] else None
        return "blind"
    return None


def _fact_order(row):
    """Facts in a fixed order, so the element that stands for several at
    one key (an interface call and the implementations a value analysis
    resolved it to, at one line) is the same in every read: the call as it
    is written first, then by link, target and line."""
    return (
        row.get("dispatch") is not None,
        row["how"] or "",
        row["target"] or "",
        row["line"] or 0,
    )


def _key(kind, element):
    """What makes two elements the same part of a signature: what it is and
    how it is used, not where. Interface and implementation calls at one
    line test the same answer, so a check is keyed by its place too."""
    if kind == "checks":
        if element.get("link") in VALUE_CHECK_LINKS:
            return (element["at"], element["decides"], element["what"])
        return (element["at"], element["decides"])
    if kind == "blind":
        return (element["what"], element["at"])
    if kind in ("answers", "takes"):
        return (element["what"],)
    return (element["link"], element["what"], tuple(element.get("keys") or ()))


def signature(card):
    """The card's signature as a set of plain strings, for comparing two
    versions of one flow: what it reads, checks, writes, sends, answers and
    takes. Places are left out, so moving code does not change it."""
    out = set()
    for kind in KINDS:
        if kind == "blind":
            continue
        for e in card[kind]:
            if kind == "checks":
                words = [e["what"], e["decides"], e["handling"], e.get("stops_with")]
                out.add(" ".join(["checks", *(str(w) for w in words if w)]))
            elif kind in ("answers", "takes"):
                out.add(f"{kind} {e['what']}")
            elif e.get("keys"):
                out.add(f"{kind} {e['kind']} {e['what']} keys {', '.join(e['keys'])}")
            else:
                out.add(f"{kind} {e['kind']} {e['what']}")
    return out


def build_cards(
    entries, roots, reach, facts, carries, users, truncated, left=None, before=None
):
    """Flow cards from what the reads returned (pure: the unit under test).

    ``entries``: rows of ``_ENTRIES``; ``roots``: {node: (name, file, line)}
    of effect-holding roots no entry reaches; ``reach``: {start: {node:
    depth}}; ``left``: {start: hops not followed out of its process};
    ``facts``: {node: [fact rows]}; ``carries``: {(start, contract_id):
    [rows]}, the types carried as the start's process sees them; ``users``: {contract_id: [rows of _CONTRACT_USERS]};
    ``before``: {(start, contract_id): [node]}, the middleware a request to
    the contract runs before the start, walked as part of its flow."""
    before = before or {}
    cards = []
    for e in entries:
        cards.append(
            {
                "flow": e["contract"],
                "id": e["contract"],
                "start": {
                    "how": e["how"].lower(),
                    "contract": e["contract"],
                    "contract_kind": (e["kinds"] or ["?"])[0],
                    "by": e["name"],
                    "at": _place(e["file"], e["at"] or e["line"]),
                    "evidence": e["evidence"],
                },
                "_node": e["id"],
                "_contract": e["contract_id"],
            }
        )
    for node, (name, file, line) in sorted(
        roots.items(), key=lambda x: (x[1][1] or "", x[1][2] or 0)
    ):
        cards.append(
            {
                "flow": name or file,
                "id": f"{file}:{name}" if name else file,
                "start": {
                    "how": "no known caller",
                    "by": name,
                    "at": _place(file, line),
                },
                "_node": node,
                "_contract": None,
            }
        )
    for card in cards:
        seen = {kind: {} for kind in KINDS}
        ahead = before.get((card["_node"], card["_contract"]), ())
        depth = {}
        for node in ahead:
            for inner, order in reach.get(node, {node: []}).items():
                depth.setdefault(inner, order)
        for inner, order in reach.get(card["_node"], {card["_node"]: 0}).items():
            depth.setdefault(inner, order)
        for node in depth:
            for row in sorted(facts.get(node, ()), key=_fact_order):
                kind = _kind_of(row)
                if kind is None:
                    continue
                if kind == "blind" and row.get("runs_nothing"):
                    # Its function comes from a field nothing ever fills.
                    continue
                if kind == "blind" and row.get("literal_in"):
                    if any(holder in depth for holder in row["literal_in"]):
                        # Code this flow runs (see below).
                        continue
                    if row.get("literal_facts") is not None:
                        # It runs literals written in code the flow does not
                        # otherwise run (a callback set up at startup): their
                        # own lines' facts go on the card instead.
                        for fact in row["literal_facts"]:
                            more = _kind_of(fact)
                            if more is not None:
                                element = _element(more, fact)
                                seen[more].setdefault(_key(more, element), element)
                        continue
                if (
                    kind == "blind"
                    and row.get("literal_in")
                    and any(holder in depth for holder in row["literal_in"])
                ):
                    # It runs a function literal written in code this flow
                    # already runs, whose facts are on the card. The call
                    # graph lists the literals of every caller; the one
                    # this flow passes is the one written in code it runs.
                    continue
                element = _element(kind, row)
                seen[kind].setdefault(_key(kind, element), element)
        # A compiler-resolved carrier first: the handler's own type rather
        # than a client's copy of it.
        for row in sorted(
            carries.get((card["_node"], card["_contract"]), ()),
            key=lambda r: (
                r["evidence"] != "resolved",
                r["file"] or "",
                r["line"] or 0,
            ),
        ):
            kind = "takes" if row["direction"] == "request" else "answers"
            element = {
                "what": row["target"],
                "at": _place(row["file"], row["line"]),
                "evidence": row["evidence"],
            }
            seen[kind].setdefault(_key(kind, element), element)
        for kind in KINDS:
            card[kind] = sorted(
                seen[kind].values(), key=lambda x: (x["what"] or "", x["at"])
            )
        card["runs"] = len(depth)
        card["_nodes"] = sorted(depth)
        card["_start"] = card["_node"]
        card["complete"] = not truncated & {card["_node"], *ahead}
        card["left_process"] = sum(
            (left or {}).get(node, 0) for node in (card["_node"], *ahead)
        )
        card["started_by"] = sorted(
            (
                {
                    "by": u["name"],
                    "at": _place(u["file"], u["line"]),
                    "how": u["how"].lower(),
                }
                for u in users.get(card["_contract"], ())
            ),
            key=lambda x: x["at"],
        )
    _join(cards)
    for card in cards:
        del card["_node"], card["_contract"]
    cards.sort(key=_card_order)
    return cards


def _card_order(card):
    return (
        card["start"]["how"] == "no known caller",
        card["flow"] or "",
        card["start"]["at"],
    )


def _join(cards):
    """Data journeys: a send continues in the flows that serve or consume
    its contract; a write is shared with the flows reading the same table
    or column (a column write also reaches readers of its table)."""
    serving = defaultdict(list)
    reading = defaultdict(list)
    for card in cards:
        if card["start"].get("contract"):
            serving[card["start"]["contract"]].append(card["id"])
        for e in card["reads"]:
            if e["kind"] in ("DbTable", "DbColumn"):
                reading[e["what"]].append(card["id"])
    for card in cards:
        nxt = set()
        for e in card["sends"]:
            nxt.update(serving.get(e["what"], ()))
        shared = set()
        for e in card["writes"]:
            names = {e["what"]}
            if e["kind"] == "DbColumn" and "." in e["what"]:
                names.add(e["what"].rsplit(".", 1)[0])
            for name in names:
                shared.update(reading.get(name, ()))
        nxt.discard(card["id"])
        shared.discard(card["id"])
        card["continues_in"] = sorted(nxt)
        card["shares_data_with"] = sorted(shared)


_LINKED_SITES = (
    "MATCH (d)-[c:CALLS]->() WHERE elementId(d) IN $ids AND c.call_id IS NOT NULL "
    "RETURN elementId(d) AS id, collect(DISTINCT c.call_id) AS sites"
)
per_node(_LINKED_SITES, "ids", "id")


async def _drop_linked(read, ids, facts):
    """Drop the unlinked-call rows of the call sites another resolver
    linked after all (a call graph's CALLS of the same site): the walk
    follows that link, so the call is no blind spot."""
    linked = {}
    for at in range(0, len(ids), 500):
        for row in await read(_LINKED_SITES, ids=ids[at : at + 500]):
            linked[row["id"]] = set(row["sites"])
    for node, rows in facts.items():
        sites = linked.get(node)
        if sites:
            rows[:] = [
                r
                for r in rows
                if r["how"] != "HAS_UNRESOLVED_CALL" or r.get("call_id") not in sites
            ]


_KEYED = (
    "MATCH (n) WHERE n.qualified_name IN $keys "
    "RETURN n.qualified_name AS key, elementId(n) AS id"
)
per_node(_KEYED, "keys", "key", "key")


_HOLDER_CALLS = (
    "MATCH (d)-[r:CALLS|DISPATCHES_TO]->(x) WHERE elementId(d) IN $ids "
    "RETURN elementId(d) AS id, r.line AS line, elementId(x) AS callee"
)
per_node(_HOLDER_CALLS, "ids", "id")


async def _facts_of(read, ids):
    found = defaultdict(list)
    ids = sorted(ids)
    for at in range(0, len(ids), 500):
        for row in await read(
            _FACTS, ids=ids[at : at + 500], links=_FACT_LINKS, checks=list(CHECK_LINKS)
        ):
            found[row["id"]].append(row)
    return found


async def _literal_holders(read, facts, max_depth, max_nodes, deps=None):
    """Turn each unlinked call's ``literal_in`` (keys of the declarations
    holding the function literals it runs) into those declarations' ids,
    and give it ``literal_facts``: what its literals do, for a flow that
    does not run the declarations holding them (a callback set up at
    startup): the facts on the literals' own lines, and those of the code
    the literals call, walked as a flow's is. None where a literal's lines
    are unknown. ``deps`` ({node: set}) gets, for each node, the keys and
    nodes its rows' answer read beyond the node itself."""
    keys = sorted(
        {k for rows in facts.values() for r in rows for k in r.get("literal_in") or ()}
    )
    ids = {}
    for at in range(0, len(keys), 500):
        for row in await read(_KEYED, keys=keys[at : at + 500]):
            ids[row["key"]] = row["id"]
    holders = set()
    for node, rows in facts.items():
        for r in rows:
            if r.get("literal_in"):
                if deps is not None:
                    deps[node].update(r["literal_in"])
                r["literal_in"] = [ids.get(k, k) for k in r["literal_in"]]
                holders.update(r["literal_in"])
                if deps is not None:
                    deps[node].update(r["literal_in"])
    if not holders:
        return
    held = await _facts_of(read, holders)
    calls = defaultdict(list)
    ask = sorted(holders)
    for at in range(0, len(ask), 500):
        for row in await read(_HOLDER_CALLS, ids=ask[at : at + 500]):
            if row["line"] is not None:
                calls[row["id"]].append((row["line"], row["callee"]))
    spans = {}
    starts = set()
    for rows in facts.values():
        for r in rows:
            if r.get("literal_in"):
                spans[id(r)] = _spans(r)
                for holder, first, last in spans[id(r)] or ():
                    starts.update(
                        c for line, c in calls[holder] if first <= line <= last
                    )
    walked, more = {}, {}
    if starts:
        callees, info = await hops(read, sorted(starts), max_depth)
        bounds = await processes(read, {i[1] for i in info.values()})
        walked, _, _ = reach(
            sorted(starts), callees, info, bounds, max_depth, max_nodes
        )
        more = await _facts_of(read, {n for order in walked.values() for n in order})
    for node, rows in facts.items():
        for r in rows:
            if not r.get("literal_in"):
                continue
            found = spans[id(r)]
            if found is None:
                r["literal_facts"] = None
                continue
            out = []
            for holder, first, last in found:
                if deps is not None:
                    for line, callee in calls[holder]:
                        if first <= line <= last:
                            deps[node].update(walked.get(callee, {callee: []}))
                out += [
                    f
                    for f in held.get(holder, ())
                    if f["line"] is not None and first <= f["line"] <= last
                ]
                for line, callee in calls[holder]:
                    if first <= line <= last:
                        for node in walked.get(callee, {callee: []}):
                            out += more.get(node, ())
            r["literal_facts"] = out


def _spans(row):
    """[(holder, first line, last line)] of an unlinked call's literals;
    None where any literal's lines are unknown."""
    lines = row.get("literal_lines") or ()
    if len(lines) != len(row["literal_in"]):
        return None
    out = []
    for holder, span in zip(row["literal_in"], lines):
        first, _, last = span.partition("-")
        first, last = int(first or 0), int(last or 0)
        if not first or last < first:
            return None
        out.append((holder, first, last))
    return out


_FIELD_READS = (
    "MATCH (d)-[r:READS_FIELD]->(f:Field) WHERE elementId(d) IN $ids "
    "RETURN elementId(d) AS id, r.line AS line, r.lines AS lines, f.name AS name, "
    "elementId(f) AS field"
)
per_node(_FIELD_READS, "ids", "id")

_FIELD_WRITES = (
    "MATCH (f:Field) WHERE elementId(f) IN $ids "
    "OPTIONAL MATCH ()-[w:WRITES_FIELD]->(f) "
    "WITH f, collect(w {.file_path, .line, .sites, .empty_sites}) AS writes "
    "OPTIONAL MATCH (g:Field)-[c:COPIES_FIELD]->(f) "
    "RETURN elementId(f) AS id, f.writes_complete AS complete, writes, "
    "collect(c {.file_path, .line, .sites, source: elementId(g)}) AS copies"
)
per_node(_FIELD_WRITES, "ids", "id")


async def _empty_fields(read, fields, rows=None):
    """The ``fields`` (element ids) that never hold a value: the index has
    all their writes (``writes_complete``) and each write assigns a null
    literal (``empty_sites``) or copies a field that never holds one
    (``COPIES_FIELD`` at the same place), or there is none. A write the index counts more than once at one place is not
    matched, so the field holds a value."""
    info = {}
    ask = set(fields)
    while ask:
        batch = sorted(ask - set(info))
        ask = set()
        for at in range(0, len(batch), 500):
            for row in await read(_FIELD_WRITES, ids=batch[at : at + 500]):
                info[row["id"]] = row
                ask |= {c["source"] for c in row["copies"] if c.get("source")}
        ask -= set(info)
    if rows is not None:
        rows.update(info)

    empty = {}

    def holds_nothing(field, seen):
        if field in empty:
            return empty[field]
        row = info.get(field)
        if row is None or not row["complete"] or field in seen:
            # A cycle of copies holds what enters it from elsewhere, which
            # the other writes decide; on its own, it is left undecided.
            return field in seen and row is not None and row["complete"]
        seen = seen | {field}
        copies = {}
        for c in row["copies"]:
            if c.get("source") and (c.get("sites") or 1) == 1:
                copies.setdefault((c["file_path"], c["line"]), []).append(c["source"])
        result = True
        for w in row["writes"]:
            if (w.get("empty_sites") or 0) == (w.get("sites") or 1):
                # Every site assigns a null literal.
                continue
            sources = copies.get((w["file_path"], w["line"]))
            if (
                w.get("line") is None
                or (w.get("sites") or 1) != 1
                or not sources
                or not all(holds_nothing(g, seen) for g in sources)
            ):
                result = False
                break
        empty[field] = result
        return result

    return {f for f in fields if holds_nothing(f, frozenset())}


async def _runs_nothing(read, facts, deps=None):
    # ``deps`` ({node: set}) gets the fields each node's answer read.
    """Mark the unlinked calls whose callee is read from a field that never
    holds a value (``runs_nothing``): the call, or the loop over the field
    it sits in, never runs a function."""
    asked = {
        node
        for node, rows in facts.items()
        for r in rows
        if r["how"] == "HAS_UNRESOLVED_CALL" and r.get("callee_read_name")
    }
    if not asked:
        return
    reads = defaultdict(list)
    ids = sorted(asked)
    for at in range(0, len(ids), 500):
        for row in await read(_FIELD_READS, ids=ids[at : at + 500]):
            for line in {row["line"], *(row.get("lines") or ())}:
                reads[(row["id"], line)].append(row)
    candidates = {}
    for node in asked:
        for r in facts[node]:
            if r["how"] != "HAS_UNRESOLVED_CALL" or not r.get("callee_read_name"):
                continue
            name = r["callee_read_name"]
            matched = [
                x["field"]
                for x in reads.get((node, r["callee_read_line"]), ())
                if (x["name"] or "").rsplit(".", 1)[-1] == name
            ]
            if len(matched) == 1:
                candidates[id(r)] = (r, matched[0])
    info = {}
    empty = await _empty_fields(read, {f for _, f in candidates.values()}, info)
    if deps is not None:
        for node in asked:
            for r in facts[node]:
                held = candidates.get(id(r))
                if held is None:
                    continue
                # The field and every field it copies, however far.
                todo = [held[1]]
                while todo:
                    field = todo.pop()
                    if field in deps[node]:
                        continue
                    deps[node].add(field)
                    todo += [
                        c["source"]
                        for c in (info.get(field) or {}).get("copies") or ()
                        if c.get("source")
                    ]
    for r, field in candidates.values():
        if field in empty:
            r["runs_nothing"] = True


async def flow_cards(
    read, *, max_depth=12, max_nodes=5000, max_roots=500, keep_nodes=False
):
    """Every flow of the graph ``read`` reads, as cards (``build_cards``).

    Returns {"flows": [...], "uncalled_omitted": N}: flows that nothing
    calls past ``max_roots`` are counted, not built. With ``keep_nodes``
    each card names the declarations it runs (``nodes``) and the one it
    starts at (``start_node``), as element ids.

    A stored snapshot read as it is (``walk.snapshot_reader``) is walked
    once and kept while it stays complete (``snapshot_cached``): every
    plan change compares its checkout with the same snapshot's flows. The
    result is shared, so callers read it and never change it. A checkout
    read over a snapshot (``walk.OverlayReader``) takes from the
    snapshot's walk every flow its layer cannot reach (``_walk_flows``)."""
    return (await _flow_parts(read, max_depth, max_nodes, max_roots, keep_nodes))[0]


async def _flow_parts(read, max_depth, max_nodes, max_roots, keep_nodes):
    """``(flow_cards result, parts)``, the parts what ``_walk_flows`` takes
    from an earlier walk of the snapshot under a checkout."""
    options = (max_depth, max_nodes, max_roots, keep_nodes)
    snapshot = getattr(read, "snapshot", None)
    if snapshot is not None:
        from ..blast_radius import snapshot_cached

        return await snapshot_cached(
            read.tx,
            *snapshot,
            ("flow parts", *options),
            lambda: _walk_flows(read, *options, None),
        )
    base = getattr(read, "base", None)
    prior = None
    if getattr(base, "snapshot", None) is not None:
        prior = (await _flow_parts(base, *options))[1]
    return await _walk_flows(read, *options, prior)


async def _walk_flows(read, max_depth, max_nodes, max_roots, keep_nodes, prior):
    """``(flow_cards result, parts)`` of the graph ``read`` reads.

    ``prior``: the parts of a walk of the snapshot under the checkout
    ``read`` reads (an ``OverlayReader``, whose ``changed`` names the nodes
    its layer can change, links of nodes it touches included). A start
    whose walk there met no changed node walks the same here; a flow whose
    start, middleware and contract are unchanged and all walk the same is
    the snapshot's card. Facts a card takes from beyond its own nodes (the
    code holding function literals it runs, the fields a call's function is
    read from) are kept per node with the parts (``deps``): a node whose
    any of them the layer changes counts as changed for its cards."""
    changed = getattr(read, "changed", None)
    if prior is not None and changed is None:
        prior = None
    stale = set()
    if prior is not None:
        touched = getattr(read, "touched", set())
        stale = {
            node
            for node, used in prior["deps"].items()
            if not changed.isdisjoint(used) or not touched.isdisjoint(used)
        }
    entries = [e for e in await read(_ENTRIES) if not is_test(e["file"])]
    names = sorted({n for e in entries for n in e.get("middleware") or ()})
    found = defaultdict(list)
    for row in await read(_MIDDLEWARE, names=names) if names else ():
        found[row["qualified_name"]].append(row)
    before = {}
    for e in entries:
        rows = [r for n in e.get("middleware") or () for r in found.get(n, ())]
        if rows:
            before[(e["id"], e["contract_id"])] = [r["id"] for r in rows]
    starts = sorted(
        {e["id"] for e in entries} | {n for ids in before.values() for n in ids}
    )
    reached_by, truncated, left = {}, set(), {}

    def same_walk(start):
        # The snapshot's walk from ``start``, when it met nothing changed.
        if prior is None or start in changed:
            return None
        order = prior["reach"].get(start)
        if order is None or not changed.isdisjoint(order):
            return None
        return order

    def walk_from_prior(nodes):
        fresh = []
        for start in nodes:
            order = same_walk(start)
            if order is None:
                fresh.append(start)
                continue
            reached_by[start] = order
            if start in prior["truncated"]:
                truncated.add(start)
            left[start] = prior["left"].get(start, 0)
        return fresh

    fresh = walk_from_prior(starts)
    callees, info = await hops(read, fresh, max_depth)
    for e in entries:
        info.setdefault(e["id"], (e["name"], e["file"], e["line"]))
    for rows in found.values():
        for r in rows:
            info.setdefault(r["id"], (r["name"], r["file"], r["line"]))
    bounds = await processes(read, {i[1] for i in info.values()})
    more, more_truncated, more_left = reach(
        fresh, callees, info, bounds, max_depth, max_nodes
    )
    reached_by.update(more)
    truncated |= more_truncated
    left.update(more_left)
    reached = set()
    for order in reached_by.values():
        reached.update(order)
    holders = {
        row["id"]: (row["name"], row["file"], row["line"])
        for row in await read(_EFFECTS)
        if not is_test(row["file"]) and row["id"] not in reached
    }
    roots, root_info = await _roots(read, holders, max_depth)
    roots = {n: root_info.get(n) or holders.get(n) for n in roots if n not in reached}
    ordered = sorted(roots, key=lambda n: (roots[n][1] or "", roots[n][2] or 0))
    omitted = max(0, len(ordered) - max_roots)
    roots = {n: roots[n] for n in ordered[:max_roots]}
    fresh_roots = walk_from_prior(sorted(roots))
    more_callees, more_info = await hops(read, fresh_roots, max_depth)
    callees.update(more_callees)
    info.update(more_info)
    info.update(roots)
    bounds = await processes(read, {i[1] for i in info.values()})
    more, more_truncated, more_left = reach(
        fresh_roots, callees, info, bounds, max_depth, max_nodes
    )
    reached_by.update(more)
    truncated |= more_truncated
    left.update(more_left)
    # Cards the snapshot's walk made that this one makes the same.
    kept = []
    walked = set(fresh) | set(fresh_roots)
    if prior is not None:
        moved = {e["contract"] for e in entries if e["contract_id"] in changed}

        def same_card(start, flow, ahead):
            card = prior["cards"].get((start, flow))
            if card is None or flow in moved or start in walked:
                return None
            if stale and not stale.isdisjoint(card["_nodes"]):
                return None
            if prior["before"].get((start, flow), []) != list(ahead):
                return None
            if any(n in walked for n in ahead):
                return None
            return card

        fresh_entries = []
        for e in entries:
            ahead = before.get((e["id"], e["contract_id"]), ())
            card = same_card(e["id"], e["contract"], ahead)
            if card is None:
                fresh_entries.append(e)
            else:
                kept.append(card)
        fresh_root_nodes = {}
        for n, place in roots.items():
            name, file, _ = place
            card = same_card(n, f"{file}:{name}" if name else file, ())
            if card is None:
                fresh_root_nodes[n] = place
            else:
                kept.append(card)
    else:
        fresh_entries, fresh_root_nodes = entries, roots
    nodes = set()
    for e in fresh_entries:
        for start in (e["id"], *before.get((e["id"], e["contract_id"]), ())):
            nodes.update(reached_by.get(start, {start: []}))
    for n in fresh_root_nodes:
        nodes.update(reached_by.get(n, {n: []}))
    facts = defaultdict(list)
    ids = sorted(nodes)
    for chunk in range(0, len(ids), 500):
        for row in await read(
            _FACTS,
            ids=ids[chunk : chunk + 500],
            links=_FACT_LINKS,
            checks=list(CHECK_LINKS),
        ):
            facts[row["id"]].append(row)
    deps = defaultdict(set)
    await _drop_linked(read, ids, facts)
    await _literal_holders(read, facts, max_depth, max_nodes, deps)
    await _runs_nothing(read, facts, deps)
    contracts = sorted({e["contract_id"] for e in fresh_entries})
    carries, users = defaultdict(list), defaultdict(list)
    for row in await read(_CONTRACT_USERS, ids=contracts):
        if not is_test(row["file"]):
            users[row["contract_id"]].append(row)
    carried = defaultdict(list)
    for row in await read(_CARRIES, ids=contracts):
        carried[row["contract_id"]].append(row)
    bounds = await processes(
        read,
        {i[1] for i in info.values()}
        | {r["file"] for rows in carried.values() for r in rows}
        | {r["file"] for rows in users.values() for r in rows},
    )
    for e in fresh_entries:
        home = bounds.component_of.get(e["file"])
        clients = [u["file"] for u in users[e["contract_id"]]]
        carries[(e["id"], e["contract_id"])] = [
            row
            for row in carried[e["contract_id"]]
            if bounds.serves(home, row["file"], clients)
        ]
    cards = build_cards(
        fresh_entries,
        fresh_root_nodes,
        reached_by,
        facts,
        carries,
        users,
        truncated,
        left,
        before,
    )
    parts = None
    if prior is None:
        ahead_of = {
            (e["id"], e["contract"]): before.get((e["id"], e["contract_id"]), [])
            for e in entries
        }
        parts = {
            "reach": reached_by,
            "truncated": truncated,
            "left": left,
            "cards": {(c["_start"], c["id"]): dict(c) for c in cards},
            "before": ahead_of,
            "deps": dict(deps),
        }
    if kept:
        cards += [dict(card) for card in kept]
        _join(cards)
        cards.sort(key=_card_order)
    for card in cards:
        nodes = card.pop("_nodes")
        start = card.pop("_start")
        if keep_nodes:
            card["start_node"] = start
            # The declarations the flow runs, for comparing two checkouts.
            card["nodes"] = nodes
    return {"flows": cards, "uncalled_omitted": omitted}, parts


def select(result, subject):
    """``result`` with only the flows whose contract, starting declaration
    or starting file contains ``subject`` (all of them when it is empty)."""
    if not subject:
        return result
    kept = [
        c
        for c in result["flows"]
        if subject in (c["id"] or "")
        or subject in (c["start"].get("by") or "")
        or subject in c["start"]["at"]
    ]
    return {
        **result,
        "flows": kept,
        "selected": subject,
        "flows_in_total": len(result["flows"]),
    }
