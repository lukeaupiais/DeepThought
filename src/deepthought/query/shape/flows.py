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
from ...core.source_roles import source_roles
from .. import checkout_cypher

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
    "[l IN labels(c) WHERE NOT l IN ['GraphNode', 'Contract']] AS kinds"
)

_HOPS = (
    "MATCH (a)-[r:CALLS|DISPATCHES_TO]->(b:Symbol) WHERE elementId(a) IN $ids "
    "RETURN elementId(a) AS src, elementId(b) AS id, b.name AS name, "
    "b.file_path AS file, b.start_line AS line, r.call_id AS call_id, "
    "r.dispatch AS dispatch, r.instances AS instances"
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
    "AND (type(r) <> 'CALLS' OR r.decides IS NOT NULL) "
    "RETURN elementId(d) AS id, d.name AS within, "
    "coalesce(d.file_path, d.path) AS file, type(r) AS how, r.line AS line, "
    "r.evidence_type AS evidence, r.decides AS decides, "
    "r.catch_handling AS handling, x.name AS target, x.reason AS reason, "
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

_FILE_COMPONENTS = (
    "MATCH (f:File)-[:PART_OF]->(c:Component) WHERE f.path IN $files "
    "WITH f.path AS path, c ORDER BY size(coalesce(c.root, '')) DESC, c.name "
    "RETURN path, collect(c.name)[0] AS component"
)

_REQUIRES = (
    "MATCH (c:Component) OPTIONAL MATCH (c)-[:REQUIRES*1..12]->(d:Component) "
    "RETURN c.name AS name, collect(DISTINCT d.name) AS required"
)

_FACT_LINKS = list(READ_LINKS + WRITE_LINKS + SEND_LINKS) + [
    "CALLS",
    "HAS_UNRESOLVED_CALL",
]


def _is_test(path):
    return bool(path) and "test" in source_roles(path)


def _place(file, line):
    return f"{file}:{line}" if line is not None else (file or "?")


class Reader:
    """Runs one read query at a time on a snapshot or a checkout."""

    def __init__(self, tx, params):
        self.tx = tx
        self.params = params

    async def __call__(self, query, **parameters):
        result = await self.tx.run(
            checkout_cypher.rewrite(query), {**self.params, **parameters}
        )
        return [record.data() async for record in result]


def snapshot_reader(tx, repo_url, snapshot_id):
    """A ``Reader`` over one stored snapshot."""
    return Reader(tx, checkout_cypher.checkout_params(repo_url, snapshot_id, [], []))


async def _walk(read, starts, max_depth):
    """({node: [Hop]}, {node: (name, file, line)}) for everything within
    ``max_depth`` calls or dispatches of ``starts``, test code left out.

    Where a value-flow analysis resolved a call site (``CALLS.dispatch``:
    the implementations a value reaching that site can hold), the site's
    other links (to the interface method, and from it every implementation
    by type) are dropped: the analysis is the narrower answer."""
    callees = {}
    info = {}
    frontier = set(starts)
    for _ in range(max_depth):
        ask = sorted(n for n in frontier if n not in callees)
        if not ask:
            break
        rows = defaultdict(list)
        for chunk in range(0, len(ask), 500):
            for row in await read(_HOPS, ids=ask[chunk : chunk + 500]):
                if not _is_test(row["file"]):
                    rows[row["src"]].append(row)
        found = set()
        for n in ask:
            resolved = {r["call_id"] for r in rows[n] if r["dispatch"] and r["call_id"]}
            callees[n] = [
                (r["id"], tuple(r["instances"] or ()))
                for r in rows[n]
                if r["dispatch"] or r["call_id"] is None or r["call_id"] not in resolved
            ]
            for r in rows[n]:
                info[r["id"]] = (r["name"], r["file"], r["line"])
            found.update(c for c, _ in callees[n])
        frontier = found
    return callees, info


def _instances(pairs, context):
    """The instantiations a hop leads to from ``context`` (the type
    arguments the caller runs with; None when unknown), or None when the
    hop does not happen in that instantiation.

    ``pairs`` are the hop's "caller|callee" type arguments (none for a hop
    between code that is not generic). A hop into code whose instantiation
    is not known continues with an unknown one."""
    if not pairs:
        return {None}
    out = set()
    for pair in pairs:
        caller, _, callee = pair.partition("|")
        if context is None or not caller or caller == context:
            out.add(callee or None)
    return out or None


class Processes:
    """Which code can run in one process, from the build manifests.

    A file belongs to the innermost component a manifest declares around it
    (a Go module, a Python project, a Node package). Code of a component, or
    of a component it requires (transitively), runs in that component's
    process; so does code of a component that requires it, when it is a
    library that component uses. A call or interface dispatch into any
    other component is a compile-time possibility, not something the
    process can do: the walk does not follow it. A file no manifest
    declares bounds nothing."""

    def __init__(self, component_of, allowed):
        self.component_of = component_of
        self.allowed = allowed

    def runs_in(self, home, file):
        if home is None or self.allowed.get(home) is None:
            return True
        component = self.component_of.get(file)
        if component is None or component in self.allowed[home]:
            return True
        return home in (self.allowed.get(component) or ())


async def _processes(read, files):
    component_of = {}
    files = sorted(f for f in files if f)
    for chunk in range(0, len(files), 500):
        for row in await read(_FILE_COMPONENTS, files=files[chunk : chunk + 500]):
            component_of[row["path"]] = row["component"]
    allowed = {
        row["name"]: {row["name"], *row["required"]} for row in await read(_REQUIRES)
    }
    return Processes(component_of, allowed)


def _reach(starts, callees, info, processes, max_depth, max_nodes):
    """{start: {node: depth}} over ``callees``, kept inside the process of
    the start's component and, through generic code, inside the
    instantiation the walk entered it with (``_instances``); ``truncated``
    names the starts whose walk hit ``max_nodes`` and ``left`` counts, per
    start, the hops not followed because they leave its process."""
    reach, truncated, left = {}, set(), {}
    for start in starts:
        home = processes.component_of.get((info.get(start) or (None, None))[1])
        depth = {start: 0}
        seen = {(start, None)}
        crossed = set()
        level = [(start, None)]
        while level:
            nxt = []
            for node, context in level:
                if depth[node] >= max_depth:
                    continue
                for callee, pairs in sorted(callees.get(node, ()), key=str):
                    contexts = _instances(pairs, context)
                    if contexts is None:
                        continue
                    if not processes.runs_in(home, info.get(callee, (None, None))[1]):
                        crossed.add(callee)
                        continue
                    for inner in sorted(contexts, key=str):
                        if (callee, inner) in seen:
                            continue
                        seen.add((callee, inner))
                        depth.setdefault(callee, depth[node] + 1)
                        nxt.append((callee, inner))
            if len(depth) >= max_nodes:
                truncated.add(start)
                break
            level = nxt
        reach[start] = depth
        left[start] = len(crossed - set(depth))
    return reach, truncated, left


async def _roots(read, holders, max_depth):
    """The declarations and files nothing calls or names as a value that
    reach ``holders`` through callers, test code left out: {root: info}."""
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
                if _is_test(row["file"]):
                    continue
                callers[row["id"]].add(row["src"])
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
            "decides": row["decides"],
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
    return {
        "what": target,
        "kind": (row["kinds"] or ["?"])[0],
        "link": how,
        "within": row["within"],
        "at": place,
        "evidence": row["evidence"],
    }


def _kind_of(row):
    how = row["how"]
    if how in READ_LINKS:
        return "reads"
    if how in WRITE_LINKS:
        return "writes"
    if how in SEND_LINKS:
        return "sends"
    if how == "CALLS":
        return "checks"
    if how == "HAS_UNRESOLVED_CALL":
        return None if row["reason"] in EXTERNAL_REASONS else "blind"
    return None


def _key(kind, element):
    """What makes two elements the same part of a signature: what it is and
    how it is used, not where. Interface and implementation calls at one
    line test the same answer, so a check is keyed by its place too."""
    if kind == "checks":
        return (element["at"], element["decides"])
    if kind == "blind":
        return (element["what"], element["at"])
    if kind in ("answers", "takes"):
        return (element["what"],)
    return (element["link"], element["what"])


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
                out.add(
                    f"checks {e['what']} {e['decides']} {e['handling'] or ''}".strip()
                )
            elif kind in ("answers", "takes"):
                out.add(f"{kind} {e['what']}")
            else:
                out.add(f"{kind} {e['kind']} {e['what']}")
    return out


def build_cards(entries, roots, reach, facts, carries, users, truncated, left=None):
    """Flow cards from what the reads returned (pure: the unit under test).

    ``entries``: rows of ``_ENTRIES``; ``roots``: {node: (name, file, line)}
    of effect-holding roots no entry reaches; ``reach``: {start: {node:
    depth}}; ``left``: {start: hops not followed out of its process};
    ``facts``: {node: [fact rows]}; ``carries``: {(start, contract_id):
    [rows]}, the types carried as the start's process sees them; ``users``: {contract_id: [rows of _CONTRACT_USERS]}."""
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
        depth = reach.get(card["_node"], {card["_node"]: 0})
        for node in depth:
            for row in facts.get(node, ()):
                kind = _kind_of(row)
                if kind is None:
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
        card["complete"] = card["_node"] not in truncated
        card["left_process"] = (left or {}).get(card["_node"], 0)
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
    cards.sort(
        key=lambda c: (
            c["start"]["how"] == "no known caller",
            c["flow"] or "",
            c["start"]["at"],
        )
    )
    return cards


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


async def flow_cards(read, *, max_depth=12, max_nodes=5000, max_roots=500):
    """Every flow of the graph ``read`` reads, as cards (``build_cards``).

    Returns {"flows": [...], "uncalled_omitted": N}: flows that nothing
    calls past ``max_roots`` are counted, not built."""
    entries = [e for e in await read(_ENTRIES) if not _is_test(e["file"])]
    starts = sorted({e["id"] for e in entries})
    callees, info = await _walk(read, starts, max_depth)
    for e in entries:
        info.setdefault(e["id"], (e["name"], e["file"], e["line"]))
    processes = await _processes(read, {i[1] for i in info.values()})
    reach, truncated, left = _reach(
        starts, callees, info, processes, max_depth, max_nodes
    )
    reached = set()
    for depth in reach.values():
        reached.update(depth)
    holders = {
        row["id"]: (row["name"], row["file"], row["line"])
        for row in await read(_EFFECTS)
        if not _is_test(row["file"]) and row["id"] not in reached
    }
    roots, root_info = await _roots(read, holders, max_depth)
    roots = {n: root_info.get(n) or holders.get(n) for n in roots if n not in reached}
    ordered = sorted(roots, key=lambda n: (roots[n][1] or "", roots[n][2] or 0))
    omitted = max(0, len(ordered) - max_roots)
    roots = {n: roots[n] for n in ordered[:max_roots]}
    more_callees, more_info = await _walk(read, sorted(roots), max_depth)
    callees.update(more_callees)
    info.update(more_info)
    info.update(roots)
    processes = await _processes(read, {i[1] for i in info.values()})
    more, more_truncated, more_left = _reach(
        sorted(roots), callees, info, processes, max_depth, max_nodes
    )
    reach.update(more)
    truncated |= more_truncated
    left.update(more_left)
    nodes = set()
    for depth in reach.values():
        nodes.update(depth)
    facts = defaultdict(list)
    ids = sorted(nodes)
    for chunk in range(0, len(ids), 500):
        for row in await read(_FACTS, ids=ids[chunk : chunk + 500], links=_FACT_LINKS):
            facts[row["id"]].append(row)
    contracts = sorted({e["contract_id"] for e in entries})
    carries, users = defaultdict(list), defaultdict(list)
    carried = defaultdict(list)
    for row in await read(_CARRIES, ids=contracts):
        carried[row["contract_id"]].append(row)
    # A contract's type as the handler's process builds it: a client's
    # copy of the type (a generated SDK's response type) is the client's.
    for e in entries:
        home = processes.component_of.get(e["file"])
        carries[(e["id"], e["contract_id"])] = [
            row
            for row in carried[e["contract_id"]]
            if not row["file"] or processes.runs_in(home, row["file"])
        ]
    for row in await read(_CONTRACT_USERS, ids=contracts):
        if not _is_test(row["file"]):
            users[row["contract_id"]].append(row)
    cards = build_cards(entries, roots, reach, facts, carries, users, truncated, left)
    return {"flows": cards, "uncalled_omitted": omitted}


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
