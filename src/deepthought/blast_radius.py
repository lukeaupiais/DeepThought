"""Everything a change can reach, up to the entry points that run it.

``blast_radius`` walks the stored graph backwards from a declaration, a file
or a contract, breadth first. One hop is a caller (CALLS), an interface or
base method whose calls can run it (DISPATCHES_TO), a declaration that passes
it as a value (REFERENCES_FUNCTION), a pytest test or fixture requesting it
(USES_FIXTURE) or a FastAPI endpoint depending on it (USES_DEPENDENCY). Across
services, a handler's route and its clients (HANDLES, then REQUESTS), a
publisher's destination and its consumers (PUBLISHES, then CONSUMES) and a
writer's table and its readers (WRITES, then READS) are hops too, so a change
behind an HTTP or gRPC handler reaches the code in other services that calls
it. Breadth first, each declaration is reached once, by a shortest chain, so
the walk is linear in what it reaches and can go far deeper than a
path-enumerating query.

The answer is compact on purpose. It counts what depends on the change, by
depth and by kind of entry point, and lists the entry points with the chain
from each to the change: the handlers of routes and RPCs, message consumers,
tests, ``main`` functions, UI component files, module-level code, and
declarations nothing in the graph calls (an exported API, a framework
callback). Its ``completeness`` says what the walk could not see: calls that
name a declaration on these chains but that no rule linked (ambiguous ones
listing it as a candidate, and unresolved ones with its name), and whether
the depth or size limit cut the walk.
"""

from collections import defaultdict
import json
import re
from pathlib import PurePosixPath

from .edge_coverage import EXTERNAL_REASONS
from .source_roles import source_roles

# From the dependent's side to what it depends on.
BACKWARD = (
    "CALLS",
    "DISPATCHES_TO",
    "REFERENCES_FUNCTION",
    "USES_FIXTURE",
    "USES_DEPENDENCY",
    "REQUESTS",
    "CONSUMES",
    "READS",
)
# From the changed side to what then depends on it: a handler's route, a
# publisher's destination, a writer's table.
FORWARD = ("HANDLES", "PUBLISHES", "WRITES")
# Contracts whose handler is an API entry point.
_API = ("HttpRoute", "GrpcMethod", "GraphqlField")
_UI_SUFFIXES = (".tsx", ".jsx", ".vue", ".svelte")
_PLACE = re.compile(r"(?P<file>[^:]+):(?P<line>[1-9][0-9]*)")
# Entry point kinds, in the order they are listed.
KINDS = ("api", "consumer", "main", "ui", "module", "uncalled", "test")

_STEP = (
    "UNWIND $frontier AS id "
    "MATCH (t) WHERE elementId(t) = id "
    "CALL { WITH t "
    "MATCH (d)-[r:" + "|".join(BACKWARD) + "]->(t) RETURN d, r "
    "UNION WITH t "
    "MATCH (t)-[r:" + "|".join(FORWARD) + "]->(d) RETURN d, r } "
    "WITH t, d, r WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "RETURN elementId(t) AS target, elementId(d) AS dependent, type(r) AS type, "
    "r.line AS line, r.evidence_type AS evidence, "
    "d {.qualified_name, .name, .kind, file: coalesce(d.file_path, d.path), "
    ".start_line, file_node: d:File, contract: d:Contract, "
    "contract_kind: [l IN labels(d) WHERE l IN $contract_kinds][0]} AS node "
    "ORDER BY target, node.qualified_name, type, line"
)
_NODE = (
    "{.qualified_name, .name, .kind, file: coalesce(s.file_path, s.path), "
    ".start_line, file_node: s:File, contract: s:Contract, "
    "contract_kind: [l IN labels(s) WHERE l IN $contract_kinds][0]}"
)
_CONTRACT_KINDS = [
    "DbColumn",
    "DbTable",
    "GraphqlField",
    "GrpcMethod",
    "HttpRoute",
    "MessageDestination",
]


def _short(node):
    """``Name (file:line)``; a file's top level is ``file (top level)``; a
    contract is its name."""
    if node.get("contract"):
        return f"{node.get('contract_kind') or 'Contract'} {node.get('name')}"
    if node.get("file_node"):
        return f"{node.get('file')} (top level)"
    place = node.get("file") or "?"
    if node.get("start_line") is not None:
        place += f":{node['start_line']}"
    return f"{node.get('name') or node.get('qualified_name')} ({place})"


def _hop_name(node):
    if node.get("contract"):
        return f"[{node.get('contract_kind') or 'Contract'} {node.get('name')}]"
    if node.get("file_node"):
        return f"{PurePosixPath(node.get('file') or '?').name} (top level)"
    return node.get("name") or node.get("qualified_name") or "?"


def _is_test(path):
    return "test" in source_roles(path)


async def blast_radius(
    service,
    subject,
    repo_url,
    *,
    snapshot_id,
    max_depth=12,
    max_nodes=20000,
    max_entries=25,
    exclude_tests=False,
    timeout=30,
):
    """What depends on ``subject``, transitively, grouped by entry point.

    ``subject`` is a qualified name, a place (``file:line``: the declaration
    there), a file path (every declaration in it) or a contract's qualified
    name or name (``GET /api/x``, a gRPC method, a table). Returns counts by
    depth and by entry point kind, up to ``max_entries`` entry points with
    the chain from each to the change, and ``completeness``.
    """
    if type(max_depth) is not int or not 1 <= max_depth <= 30:
        raise ValueError("max_depth must be an integer from 1 to 30")
    if type(max_nodes) is not int or not 1 <= max_nodes <= 100_000:
        raise ValueError("max_nodes must be an integer from 1 to 100000")
    if type(max_entries) is not int or not 0 <= max_entries <= 200:
        raise ValueError("max_entries must be an integer from 0 to 200")
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("subject must be a nonempty string")
    if _PLACE.fullmatch(subject):
        subject = await service._anchor(subject, repo_url, snapshot_id, 5)
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        # Relationship types a snapshot has none of (CONSUMES in a repository
        # without queues) are expected, not mistakes.
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
            return await _walk(
                tx,
                subject,
                repo_url,
                snapshot_id,
                max_depth,
                max_nodes,
                max_entries,
                exclude_tests,
            )
        finally:
            await tx.rollback()


async def _rows(tx, query, **parameters):
    result = await tx.run(query, parameters)
    return [record.data() async for record in result]


async def _seeds(tx, subject, repo_url, snapshot_id):
    scope = dict(
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        subject=subject,
        contract_kinds=_CONTRACT_KINDS,
    )
    found = await _rows(
        tx,
        "MATCH (s {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE (s:Symbol AND s.qualified_name = $subject) "
        "OR (s:Contract AND (s.qualified_name = $subject OR s.name = $subject)) "
        "OR (s:File AND s.path = $subject) "
        "RETURN elementId(s) AS id, s " + _NODE + " AS node "
        "ORDER BY s.qualified_name LIMIT 20",
        **scope,
    )
    if not found:
        raise ValueError(f"nothing named {subject} in this snapshot")
    contracts = [row for row in found if row["node"]["contract"]]
    if len(contracts) > 1 and len(contracts) == len(found):
        raise ValueError(
            f"several contracts are named {subject}: "
            + ", ".join(sorted(row["node"]["qualified_name"] for row in contracts))
            + "; pass one's qualified name"
        )
    seeds = {row["id"]: row["node"] for row in found}
    # A declaration's members, and a file's declarations, change with it.
    members = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
        "MATCH (s)-[:CONTAINS|DEFINES*1..10]->(m:Symbol) "
        "WHERE m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
        "AND m.source_definition_id IS NULL "
        "WITH DISTINCT m AS s "
        "RETURN elementId(s) AS id, s " + _NODE + " AS node",
        ids=list(seeds),
        **scope,
    )
    for row in members:
        seeds.setdefault(row["id"], row["node"])
    return found[0]["node"], seeds


async def _walk(
    tx, subject, repo_url, snapshot_id, max_depth, max_nodes, max_entries, exclude
):
    root, seeds = await _seeds(tx, subject, repo_url, snapshot_id)
    nodes = dict(seeds)
    # How each reached node was first reached: (the node it depends on, the
    # edge type, its line).
    parent = {}
    depth = {node: 0 for node in seeds}
    called = set()
    handles = defaultdict(list)
    frontier = sorted(seeds)
    level = 0
    cut = 0
    capped = False
    while frontier and level < max_depth:
        level += 1
        rows = []
        for start in range(0, len(frontier), 2000):
            rows += await _rows(
                tx,
                _STEP,
                frontier=frontier[start : start + 2000],
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                contract_kinds=_CONTRACT_KINDS,
            )
        found = []
        for row in rows:
            target, dependent = row["target"], row["dependent"]
            if row["type"] in FORWARD:
                if row["type"] == "HANDLES" and row["node"].get("contract_kind"):
                    handles[target].append(row["node"])
            else:
                called.add(target)
            if dependent in depth:
                continue
            if exclude and _is_test(row["node"].get("file")):
                continue
            if len(depth) >= max_nodes:
                capped = True
                break
            depth[dependent] = level
            nodes[dependent] = row["node"]
            parent[dependent] = (target, row["type"], row["line"], row["evidence"])
            found.append(dependent)
        if capped:
            break
        frontier = sorted(found)
    if frontier and level >= max_depth and not capped:
        # Whether the last level still had dependents the limit left out.
        rows = await _rows(
            tx,
            "UNWIND $frontier AS id MATCH (t) WHERE elementId(t) = id "
            "MATCH (d)-[:" + "|".join(BACKWARD) + "]->(t) "
            "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
            "RETURN DISTINCT elementId(t) AS id",
            frontier=frontier,
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
        # They are called, so not entry points.
        called.update(row["id"] for row in rows)
        cut = len(rows)
    consumes = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
        "MATCH (n)-[:CONSUMES]->(c:Contract) "
        "RETURN elementId(n) AS id, collect(DISTINCT c.name) AS destinations",
        ids=[n for n in depth if not nodes[n].get("contract")],
    )
    consumers = {row["id"]: row["destinations"] for row in consumes}
    entries = []
    for node, info in nodes.items():
        if info.get("contract"):
            continue
        kind, label = _entry(node, info, handles, consumers, called)
        if kind is None:
            continue
        entries.append((kind, label, node))
    completeness = await _completeness(
        tx, nodes, depth, seeds, repo_url, snapshot_id, capped, cut, max_depth
    )
    return _answer(
        root, seeds, nodes, depth, parent, entries, completeness, max_entries
    )


def _entry(node, info, handles, consumers, called):
    """The kind of entry point ``node`` is, and its label, or (None, None)."""
    routes = [c for c in handles.get(node, ()) if c.get("contract_kind") in _API]
    if routes:
        return "api", ", ".join(sorted({c["name"] for c in routes}))
    if node in consumers:
        return "consumer", ", ".join(sorted(consumers[node]))
    path = info.get("file") or ""
    if _is_test(path):
        return ("test", None) if node not in called else (None, None)
    if node in called:
        return None, None
    if info.get("file_node"):
        return "module", None
    if (info.get("name") or "").split(".")[-1] == "main":
        return "main", None
    if path.endswith(_UI_SUFFIXES):
        return "ui", None
    return "uncalled", None


async def _completeness(
    tx, nodes, depth, seeds, repo_url, snapshot_id, capped, cut, max_depth
):
    """What the walk could not see."""
    targets = [
        n
        for n in depth
        if not nodes[n].get("contract") and not nodes[n].get("file_node")
    ]
    names = sorted(
        {
            (nodes[n].get("name") or "").split(".")[-1]
            for n in targets
            if (nodes[n].get("name") or "")
        }
    )
    qualified = sorted({nodes[n]["qualified_name"] for n in targets})
    ambiguous = await _rows(
        tx,
        "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE u.candidates IS NOT NULL "
        "AND any(c IN u.candidates WHERE c IN $qualified) "
        "RETURN count(u) AS n",
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        qualified=qualified,
    )
    named = await _rows(
        tx,
        "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        # A call the resolver placed outside the repository is decided: it
        # runs a library, not one of these.
        "WHERE u.candidates IS NULL AND u.name IS NOT NULL "
        "AND NOT coalesce(u.reason, '') IN $external "
        "WITH u, last(split(u.name, '.')) AS last WHERE last IN $names "
        "RETURN last AS name, count(u) AS n ORDER BY n DESC, name",
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        names=names,
        external=sorted(EXTERNAL_REASONS),
    )
    coverage = await _rows(
        tx,
        "MATCH (c:EdgeCoverage {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE c.family = 'CALLS' AND NOT c.status IN ['linked', 'no_sites'] "
        "RETURN c.language AS language, c.status AS status ORDER BY language",
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    unresolved = sum(row["n"] for row in named)
    return {
        "walk": (
            f"cut: more than {len(depth)} declarations"
            if capped
            else (
                f"cut at depth {max_depth}: {cut} declarations there have callers"
                if cut
                else "complete over the stored links"
            )
        ),
        "ambiguous_calls_naming_these": ambiguous[0]["n"] if ambiguous else 0,
        "unresolved_calls_with_these_names": unresolved,
        "unresolved_by_name": {row["name"]: row["n"] for row in named[:8]},
        **(
            {
                "calls_not_compiler_linked": {
                    r["language"]: r["status"] for r in coverage
                }
            }
            if coverage
            else {}
        ),
    }


def _chain(node, nodes, parent, shown):
    """``entry > ... > changed``, by name, crossing contracts in brackets.
    A chain that joins one listed before stops there, at ``name ...``: the
    rest is as that chain has it."""
    hops = [_hop_name(nodes[node])]
    while node in parent:
        node = parent[node][0]
        if node in shown and node in parent:
            hops.append(_hop_name(nodes[node]) + " ...")
            break
        shown.add(node)
        hops.append(_hop_name(nodes[node]))
    return " > ".join(hops)


def _owner(info):
    """The class a method belongs to, else the file a function is in."""
    name = info.get("name") or ""
    if "." in name and not name.startswith(("describe(", "it(", "test(")):
        return name.rsplit(".", 1)[0]
    return info.get("file") or "?"


def _answer(root, seeds, nodes, depth, parent, entries, completeness, max_entries):
    code = [n for n in depth if depth[n] > 0 and not nodes[n].get("contract")]
    by_depth = defaultdict(int)
    for n in code:
        by_depth[depth[n]] += 1
    files = {nodes[n].get("file") for n in code if nodes[n].get("file")}
    contracts = sorted(
        {
            f"{nodes[n].get('contract_kind') or 'Contract'} {nodes[n].get('name')}"
            for n in depth
            if depth[n] > 0 and nodes[n].get("contract")
        }
    )
    order = {kind: i for i, kind in enumerate(KINDS)}
    entries.sort(
        key=lambda e: (
            order[e[0]],
            depth[e[2]],
            nodes[e[2]].get("file") or "",
            nodes[e[2]].get("start_line") or 0,
        )
    )
    counts = defaultdict(int)
    for kind, _, _ in entries:
        counts[kind] += 1
    listed = []
    shown = set()
    for kind, label, node in entries[:max_entries]:
        item = {"kind": kind, "entry": _short(nodes[node]), "hops": depth[node]}
        if label:
            item["serves"] = label
        if depth[node]:
            item["chain"] = _chain(node, nodes, parent, shown)
        listed.append(item)
    # Where the entry points are, by the class (or file) holding them: an
    # API surface shows as one class with many uncalled methods.
    owners = defaultdict(int)
    for kind, _, node in entries:
        if kind not in ("module", "test"):
            owners[_owner(nodes[node])] += 1
    answer = {
        "subject": _short(root),
        "changed_declarations": len(seeds),
        "dependents": len(code),
        "files": len(files),
        "by_depth": {str(k): by_depth[k] for k in sorted(by_depth)},
        "entry_points": {kind: counts[kind] for kind in KINDS if counts[kind]},
        "entry_points_by_owner": dict(
            sorted(owners.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        ),
        "listed": listed,
        "completeness": completeness,
    }
    if contracts:
        answer["crosses_contracts"] = contracts[:20]
        if len(contracts) > 20:
            answer["crosses_contracts_total"] = len(contracts)
    if len(entries) > max_entries:
        answer["more_entry_points"] = len(entries) - max_entries
    answer["reading"] = (
        "chain: entry > ... > change, shortest; 'X ...' continues as an "
        "earlier chain; [brackets] are routes, messages or tables between "
        "services. uncalled: nothing in the graph calls it (an API served by "
        "a framework, an exported function, a callback, a dynamic call)."
    )
    return json.loads(json.dumps(answer))
