"""Everything a change can reach, up to the entry points that run it.

``blast_radius`` walks the stored graph backwards from a declaration, a file
or a contract, breadth first. One hop is a caller (CALLS), an interface or
base method whose calls can run it (DISPATCHES_TO), a declaration that passes
it as a value (REFERENCES_FUNCTION), a pytest test or fixture requesting it
(USES_FIXTURE) or a FastAPI endpoint depending on it (USES_DEPENDENCY). Across
services, a handler's route and its clients (HANDLES, then REQUESTS), a
publisher's destination and its consumers (PUBLISHES, then CONSUMES) and a
writer's table and its readers (WRITES, then READS) are hops too, and a
datastore's users (USES_DATASTORE) and the client address that points it at
a deployed service (ADDRESSED_BY a configuration key or environment
variable, which NAMES_SERVICE), and the code that raises a typed error code
and the code that reacts to it (RAISES, then CATCHES), so a change
behind an HTTP or gRPC handler reaches the code in other services that calls
it. Forwards, a caller that passes a function literal to a reached
declaration runs what the literal calls inside it (``lock.using(k, () =>
job.run())``): an interface method called there reaches the
implementations it dispatches to (RUNS), the jobs run inside a lock.
Breadth first, each declaration is reached once, by a shortest chain, so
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
    "USES_DATASTORE",
    # A pub/sub channel on a datastore: its subscribers (CONSUMES) and,
    # from the datastore, its publishers (PUBLISHES_ON) depend on it.
    "ON_DATASTORE",
    # The store's Datastore at one address, or of unknown address: from the
    # store, every one of them.
    "INSTANCE_OF",
    # A datastore client built from a configuration key or an environment
    # variable, whose deployed value names a service.
    "ADDRESSED_BY",
    "NAMES_SERVICE",
    # Code that reads a configuration key the deployment sets.
    "READS_CONFIG",
    # Code that reacts to a typed error code (err.code === Codes.X).
    "CATCHES",
)
# Nodes that are not code: never entry points, listed as crossed.
_NOT_CODE = "(n:Contract OR n:Component OR n:ConfigKey OR n:EnvironmentVariable)"
# From the changed side to what then depends on it: a handler's route, a
# publisher's destination, a writer's table.
FORWARD = ("HANDLES", "PUBLISHES", "WRITES", "RAISES")
# Contracts whose handler is an API entry point.
_API = ("HttpRoute", "GrpcMethod", "GraphqlField")
_UI_SUFFIXES = (".tsx", ".jsx", ".vue", ".svelte")
_PLACE = re.compile(r"(?P<file>[^:]+):(?P<line>[1-9][0-9]*)")
# Entry point roles, in the order they are listed. ``interface``: a method an
# interface declares, that nothing in the graph calls (its implementations
# run through it). ``managed``: an uncalled method of a class that a
# framework, a container or an interface's caller can run: the class carries
# decorators or names a base type.
KINDS = (
    "api",
    "consumer",
    "run",
    "interface",
    "managed",
    "main",
    "ui",
    "module",
    "uncalled",
    "test",
)
# Roles grouped by the class (or file) holding the entry point; the others
# by component.
_BY_OWNER = ("api", "consumer", "run", "interface", "managed")
# A declaration header's decorators or annotations (``@injectable()``), and
# its named base types: the text the parser stored for the declaration.
_DECORATOR = re.compile(r"^\s*@([A-Za-z_][\w.]*)", re.MULTILINE)
_HERITAGE = re.compile(r"\b(?:extends|implements)\b")

# A caller of a reached declaration that passes it a function literal runs
# what the literal calls under it (``lock.using(k, async () => job.run())``):
# an interface method called there reaches each implementation it
# dispatches to, the jobs that run inside the lock.
RUNS = "RUNS"
# A publisher on a channel that lives on a reached datastore: down with it.
PUBLISHES_ON = "PUBLISHES_ON"
# The other methods of a class that subscribes to a destination: what it
# receives reaches their callers through them (a listener registry's
# listen and on-message methods), so they depend on the subscription.
DELIVERS = "DELIVERS"
_STEP = (
    "UNWIND $frontier AS id "
    "MATCH (t) WHERE elementId(t) = id "
    "CALL { WITH t "
    "MATCH (d)-[r:" + "|".join(BACKWARD) + "]->(t) RETURN d, r, type(r) AS kind "
    "UNION WITH t "
    "MATCH (t)-[r:" + "|".join(FORWARD) + "]->(d) RETURN d, r, type(r) AS kind "
    "UNION WITH t "
    "MATCH (t:Datastore)<-[:ON_DATASTORE]-(:MessageDestination)<-[r:PUBLISHES]-(d) "
    "RETURN d, r, '" + PUBLISHES_ON + "' AS kind "
    "UNION WITH t "
    "MATCH (t)-[:CONSUMES]->(:MessageDestination) "
    "MATCH (o:Symbol)-[:CONTAINS]->(t) WHERE o:Class OR o:Struct "
    "MATCH (o)-[:CONTAINS]->(d:Method) WHERE d <> t "
    "RETURN d, null AS r, '" + DELIVERS + "' AS kind "
    "UNION WITH t "
    "MATCH (c)-[k:CALLS]->(t) "
    "MATCH (c)-[r:CALLS]->(i)-[:DISPATCHES_TO]->(d) "
    "WHERE toString(k.line) + ':' + toString(k.column) IN coalesce(r.runs_in, []) "
    "RETURN d, r, '" + RUNS + "' AS kind } "
    "WITH t, d, r, kind "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "RETURN elementId(t) AS target, elementId(d) AS dependent, kind AS type, "
    "r.line AS line, r.evidence_type AS evidence, r.caught AS caught, "
    "r.catch_handling AS handling, "
    "d {.qualified_name, .name, .kind, file: coalesce(d.file_path, d.path), "
    ".start_line, file_node: d:File, contract: " + _NOT_CODE.replace("n:", "d:") + ", "
    "contract_kind: [l IN labels(d) WHERE l IN $contract_kinds][0]} AS node "
    "ORDER BY target, node.qualified_name, type, line"
)
_NODE = (
    "{.qualified_name, .name, .kind, file: coalesce(s.file_path, s.path), "
    ".start_line, file_node: s:File, contract: " + _NOT_CODE.replace("n:", "s:") + ", "
    "contract_kind: [l IN labels(s) WHERE l IN $contract_kinds][0]}"
)
_CONTRACT_KINDS = [
    "Datastore",
    "DbColumn",
    "DbTable",
    "GraphqlField",
    "GrpcMethod",
    "HttpRoute",
    "MessageDestination",
    "ErrorCode",
    "Component",
    "ConfigKey",
    "EnvironmentVariable",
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
    max_groups=12,
    group=None,
    offset=0,
    timeout=30,
    view="units",
    max_declarations=None,
):
    """What depends on ``subject``, transitively, grouped by entry point.

    ``subject`` is a qualified name, a place (``file:line``: the declaration
    there), a file path (every declaration in it), a contract's qualified
    name or name (``GET /api/x``, a gRPC method, a table, the ``redis``
    datastore) or a deployment unit's qualified name (a Kubernetes Service:
    the code whose datastore client the deployment points at it, through
    the configuration key or environment variable it is built from).
    Returns counts by
    depth, by entry point role and by component; the groups of entry points
    (role and the class, file or component holding them), each with its
    count and examples with their chains to the change (``max_entries`` in
    all, at least one per group shown while they last); and ``completeness``.

    ``group`` (an id from ``groups`` or ``by_component``) lists that group's
    entry points instead, ``max_entries`` from ``offset``.

    ``view`` "units" (the default) answers with the reviewable units the
    change reaches outside tests (a class, a handler, a job, a top-level
    function or UI component), one line each, ranked by where behaviour
    changes (``max_declarations`` units from ``offset``); "digest" with
    every affected declaration once, tests included (``max_declarations``
    from ``offset``); "chains" with the groups of entry points and their
    chains.
    """
    if view not in ("units", "digest", "chains"):
        raise ValueError('view must be "units", "digest" or "chains"')
    if max_declarations is None:
        max_declarations = 100 if view == "units" else 200
    if type(max_declarations) is not int or not 1 <= max_declarations <= 2000:
        raise ValueError("max_declarations must be an integer from 1 to 2000")
    if type(max_depth) is not int or not 1 <= max_depth <= 30:
        raise ValueError("max_depth must be an integer from 1 to 30")
    if type(max_nodes) is not int or not 1 <= max_nodes <= 100_000:
        raise ValueError("max_nodes must be an integer from 1 to 100000")
    if type(max_entries) is not int or not 0 <= max_entries <= 200:
        raise ValueError("max_entries must be an integer from 0 to 200")
    if type(max_groups) is not int or not 1 <= max_groups <= 200:
        raise ValueError("max_groups must be an integer from 1 to 200")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a nonnegative integer")
    if group is not None and (not isinstance(group, str) or not group):
        raise ValueError("group must be a group id from an earlier answer")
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
                max_groups,
                group,
                offset,
                view,
                max_declarations,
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
        "OR (s:Component AND s.qualified_name = $subject) "
        "OR ((s:ConfigKey OR s:EnvironmentVariable) "
        "AND (s.qualified_name = $subject OR s.name = $subject)) "
        "OR (s:File AND s.path = $subject) "
        "RETURN elementId(s) AS id, s " + _NODE + " AS node "
        "ORDER BY s.qualified_name LIMIT 20",
        **scope,
    )
    if not found:
        raise ValueError(f"nothing named {subject} in this snapshot")
    # A short name several contracts share (the redis Datastore and the
    # redis ConfigKey) names all of them: the walk starts from every one,
    # and the answer's subject is the most infrastructural (the
    # _CONTRACT_KINDS order), the others listed as also matching.
    found.sort(
        key=lambda row: (
            row["node"].get("qualified_name") != subject,
            _CONTRACT_KINDS.index(row["node"]["contract_kind"])
            if row["node"].get("contract_kind") in _CONTRACT_KINDS
            else len(_CONTRACT_KINDS),
            row["node"].get("qualified_name") or "",
        )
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
    root = dict(found[0]["node"])
    root["also_matches"] = [_short(row["node"]) for row in found[1:]]
    return root, seeds


async def _walk(
    tx,
    subject,
    repo_url,
    snapshot_id,
    max_depth,
    max_nodes,
    max_entries,
    exclude,
    max_groups,
    group,
    offset,
    view="chains",
    max_declarations=200,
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
            if row["type"] == "RAISES" and depth.get(target) != 0:
                # Only the changed code's own raises: a caller's other error
                # codes do not change with it.
                continue
            if row["type"] in FORWARD or row["type"] == RUNS:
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
            parent[dependent] = (
                target,
                row["type"],
                row["line"],
                row["evidence"],
                row["caught"],
                row["handling"],
            )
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
        kind, label = _entry(node, info, handles, consumers, called, parent.get(node))
        if kind is None:
            continue
        entries.append((kind, label, node))
    owners = await _owners(
        tx,
        [
            node
            for kind, _, node in entries
            if kind in ("api", "consumer", "run", "uncalled")
        ],
        repo_url,
        snapshot_id,
    )
    entries = [
        (_owned_role(owners.get(node)) if kind == "uncalled" else kind, label, node)
        for kind, label, node in entries
    ]
    components = await _components(
        tx,
        sorted({info["file"] for info in nodes.values() if info.get("file")}),
        repo_url,
        snapshot_id,
    )
    completeness = await _completeness(
        tx, nodes, depth, seeds, repo_url, snapshot_id, capped, cut, max_depth
    )
    if view == "units" and group is None:
        # Every reached declaration's class, to roll methods up into it.
        rest = [
            n
            for n in depth
            if n not in owners
            and depth[n] > 0
            and not nodes[n].get("contract")
            and not nodes[n].get("file_node")
        ]
        for start in range(0, len(rest), 5000):
            owners.update(
                await _owners(tx, rest[start : start + 5000], repo_url, snapshot_id)
            )
    view_of = _View(nodes, depth, parent, owners, components)
    if view == "units" and group is None:
        answer = view_of.units(
            root, seeds, entries, completeness, max_declarations, offset
        )
    elif view == "digest" and group is None:
        answer = view_of.digest(
            root, seeds, entries, completeness, max_declarations, offset
        )
    else:
        answer = view_of.answer(
            root, seeds, entries, completeness, max_entries, max_groups, group, offset
        )
    if group is None:
        shared = await _shared_resources(tx, seeds, repo_url, snapshot_id)
        if shared:
            answer["shared_resources"] = [
                {
                    "kind": row["kind"],
                    "subject": row["subject"],
                    "users": row["users"],
                    "used_by_change_as": sorted(row["how"]),
                    **(
                        {"services": sorted(row["services"])} if row["services"] else {}
                    ),
                }
                for row in shared
            ]
    return answer


# What code uses that many places share: one call on it reaches them all.
_SHARED_USES = ("USES_DATASTORE", "PUBLISHES", "CONSUMES", "READS_CONFIG")
_SHARED_KINDS = ["Datastore", "MessageDestination", "ConfigKey"]


async def _shared_resources(tx, seeds, repo_url, snapshot_id):
    """The datastores, message destinations and configuration keys the
    changed code itself uses: each with how many places in the graph use it,
    the deployed services its address names, and the subject that walks from
    it (its name when no other contract or key has that name)."""
    uses = "|".join(_SHARED_USES)
    return await _rows(
        tx,
        "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
        "MATCH (s)-[r:" + uses + "]->(c) "
        "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
        "AND any(l IN labels(c) WHERE l IN $kinds) "
        "WITH c, collect(DISTINCT type(r)) AS how "
        "CALL { WITH c MATCH (u)-[:" + uses + "]->(c) "
        "RETURN count(DISTINCT u) AS users } "
        "CALL { WITH c OPTIONAL MATCH (c)-[:ADDRESSED_BY]->()-[:NAMES_SERVICE]->(v) "
        "RETURN [q IN collect(DISTINCT v.qualified_name) WHERE q IS NOT NULL] "
        "AS services } "
        "CALL { WITH c MATCH (o {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE (o:Contract OR o:ConfigKey OR o:EnvironmentVariable) "
        "AND o.name = c.name RETURN count(o) AS same } "
        "RETURN [l IN labels(c) WHERE l IN $kinds][0] AS kind, "
        "CASE WHEN same = 1 THEN c.name ELSE c.qualified_name END AS subject, "
        "users, how, services "
        "ORDER BY users DESC, kind, subject LIMIT 10",
        ids=list(seeds),
        kinds=_SHARED_KINDS,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )


async def _owners(tx, ids, repo_url, snapshot_id):
    """The class or interface holding each of these declarations: its name,
    file, whether it is an interface, its header and named base types."""
    rows = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (m) WHERE elementId(m) = id "
        "MATCH (o:Symbol)-[:CONTAINS]->(m) "
        "WHERE o.repo_url = $repo_url AND o.snapshot_id = $snapshot_id "
        "AND (o:Class OR o:Interface OR o:Struct OR o:Trait OR o:Enum) "
        "OPTIONAL MATCH (o)-[:INHERITS_FROM|IMPLEMENTS]->(b) "
        "RETURN id, o.name AS name, o.file_path AS file, o:Interface AS interface, "
        "o.start_line AS line, o.qualified_name AS qualified_name, "
        "o.signature AS header, collect(DISTINCT b.name) AS bases",
        ids=ids,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    return {row.pop("id"): row for row in rows}


def _owned_role(owner):
    """The role of an uncalled declaration from the type holding it."""
    if owner is None:
        return "uncalled"
    if owner["interface"]:
        return "interface"
    header = owner.get("header") or ""
    if owner["bases"] or _DECORATOR.search(header) or _HERITAGE.search(header):
        return "managed"
    return "uncalled"


async def _components(tx, files, repo_url, snapshot_id):
    """Each file's component: the innermost one a manifest declares, else
    its directory (two levels down)."""
    rows = await _rows(
        tx,
        "UNWIND $files AS path "
        "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: path})"
        "-[:PART_OF]->(c:Component) "
        "WITH path, c ORDER BY size(coalesce(c.root, '')) DESC, c.name "
        "RETURN path, collect(c.name)[0] AS component",
        files=files,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    declared = {row["path"]: row["component"] for row in rows}
    found = {}
    for path in files:
        if path in declared:
            found[path] = declared[path]
            continue
        parts = PurePosixPath(path).parts[:-1][:2]
        found[path] = "/".join(parts) + "/" if parts else "./"
    return found


def _entry(node, info, handles, consumers, called, parent=None):
    """The kind of entry point ``node`` is, and its label, or (None, None)."""
    if parent is not None and parent[1] == RUNS:
        # A job or callback the change runs: listed whoever calls it.
        return "run", None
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


def _header(owner):
    """A class header on one line, cut short."""
    text = " ".join((owner.get("header") or "").split())
    return text if len(text) <= 100 else text[:97] + "..."


# The "via" layer: declarations up to this many code hops from the change,
# at most this many listed.
_VIA_HOPS = 3
_VIA_LISTED = 40


def _span(units, view):
    """``h<fewest>-h<most>`` code hops of these units' nearest members."""
    hops = sorted(min(view.code_hops(n) for n in unit["members"]) for unit in units)
    return f"h{hops[0]}" if hops[0] == hops[-1] else f"h{hops[0]}-h{hops[-1]}"


class _View:
    """The answer: counts, groups of entry points with examples, and
    components, or one group's entry points."""

    def __init__(self, nodes, depth, parent, owners, components):
        self.nodes, self.depth, self.parent = nodes, depth, parent
        self.owners, self.components = owners, components
        self.shown = set()
        self._hops = {}

    def component(self, node):
        return self.components.get(self.nodes[node].get("file"), "?")

    def group_key(self, kind, node):
        """(where, header) of the group an entry point belongs to."""
        info = self.nodes[node]
        if kind not in _BY_OWNER:
            return (None, self.component(node)), None
        owner = self.owners.get(node)
        if owner is not None:
            return (owner["name"], owner["file"]), _header(owner)
        name = info.get("name") or ""
        if "." in name and not name.startswith(("describe(", "it(", "test(")):
            return (name.rsplit(".", 1)[0], info.get("file")), None
        return (None, info.get("file") or "?"), None

    def caught_at(self, node):
        """The declaration on ``node``'s chain that handles a failure of the
        change (a try with a catch or except clause around its call, or a
        promise ``.catch``), nearest the change; None when the failure
        reaches ``node``."""
        found = None
        while node in self.parent:
            if self.catches(node):
                found = node
            node = self.parent[node][0]
        return found

    def code_hops(self, node):
        """How many code declarations lie on ``node``'s chain from the
        change, itself included; contracts on the way are not hops."""
        hop = self._hops
        if node not in hop:
            chain, current = [], node
            while current in self.parent and current not in hop:
                chain.append(current)
                current = self.parent[current][0]
            base = hop.get(current, 0)
            for n in reversed(chain):
                base += 0 if self.nodes[n].get("contract") else 1
                hop[n] = base
        return hop.get(node, 0)

    def catches(self, node):
        """Whether ``node`` calls the next declaration toward the change
        inside a try with a catch (or chains .catch)."""
        hop = self.parent.get(node)
        return bool(hop and len(hop) > 4 and hop[4]) and not (
            self.handling(node) or ""
        ).startswith("rethrows")

    def handling(self, node):
        """What ``node``'s handler does with the failure of the call toward
        the change (``returns nothing (silent)``, ``rethrows as X``...), or
        None when it is not caught there or the index predates it."""
        hop = self.parent.get(node)
        return hop[5] if hop and len(hop) > 5 and hop[4] else None

    def silent(self, node):
        return "(silent)" in (self.handling(node) or "")

    def effect_text(self, n):
        """The effect with what the handler does: ``catches: logs and
        continues (silent)``, ``fallback from f: returns nothing (silent)``,
        ``propagates (rethrows as X)``."""
        effect = self.effect(n)
        if effect == "catches":
            how = self.handling(n)
            return f"catches: {how}" if how else effect
        if effect == "fallback":
            at = self.caught_at(n)
            how = self.handling(at)
            return f"fallback from {_hop_name(self.nodes[at])}" + (
                f": {how}" if how else ""
            )
        how = self.handling(n)
        return f"propagates ({how})" if how else effect

    def tier(self, n, roles):
        """Where behaviour changes, most first."""
        if self.code_hops(n) <= 1:
            return 0  # uses the change or the resource itself
        if self.catches(n):
            return 1  # turns a failure into a fallback
        if n in roles:
            return 4  # the other entry points last
        if self.code_hops(n) <= _VIA_HOPS:
            return 2  # the wrappers callers reach it through
        return 3

    def effect(self, n):
        if self.catches(n):
            return "catches"
        return "fallback" if self.caught_at(n) is not None else "propagates"

    def crossed(self, node):
        """The contracts on ``node``'s chain from the change, nearest the
        change first."""
        memo = self.__dict__.setdefault("_crossed", {})
        chain, current = [], node
        while current in self.parent and current not in memo:
            chain.append(current)
            current = self.parent[current][0]
        found = memo.get(current, ())
        for n in reversed(chain):
            up = self.parent[n][0]
            if (
                self.nodes[up].get("contract")
                and self.depth.get(up)
                and up not in found
            ):
                found = found + (up,)
            memo[n] = found
        return memo.get(node, found)

    def unit_of(self, n, roles):
        """(key, kind, name, file) of the reviewable unit ``n`` belongs to:
        a handler, consumer or job is its own; a method rolls up into its
        class; a file's top level into the file; anything else is its own."""
        info = self.nodes[n]
        path = info.get("file") or "?"
        role = roles.get(n, (None, None))[0]
        if role in ("api", "consumer", "run", "main"):
            return ("decl", n), role, None, path
        owner = self.owners.get(n)
        if owner is not None:
            kind = "interface" if owner.get("interface") else "class"
            key = owner.get("qualified_name") or (owner["name"], owner["file"])
            return ("owner", key), kind, owner, owner.get("file") or path
        if info.get("file_node"):
            return ("file", path), "module", None, path
        name = info.get("name") or ""
        if "." in name and not name.startswith(("describe(", "it(", "test(")):
            # A method whose type the graph does not hold (a Go receiver).
            owner = {"name": name.rsplit(".", 1)[0], "file": path}
            return ("owner", (owner["name"], path)), "type", owner, path
        if path.endswith(_UI_SUFFIXES):
            return ("decl", n), "ui", None, path
        return ("decl", n), "function", None, path

    def units(self, root, seeds, entries, completeness, limit, offset):
        """The reviewable units the change reaches outside tests, one line
        each, ranked by where behaviour changes, with stable totals."""
        nodes, depth = self.nodes, self.depth
        code = [n for n in depth if depth[n] > 0 and not nodes[n].get("contract")]
        roles = {node: (kind, label) for kind, label, node in entries}
        order = {kind: i for i, kind in enumerate(KINDS)}
        tests = [n for n in code if _is_test(nodes[n].get("file"))]
        test_files = {nodes[n].get("file") for n in tests}
        units = {}
        for n in code:
            if _is_test(nodes[n].get("file")):
                continue
            key, kind, owner, path = self.unit_of(n, roles)
            unit = units.get(key)
            if unit is None:
                unit = units[key] = {
                    "kind": kind,
                    "owner": owner,
                    "file": path,
                    "members": [],
                }
            unit["members"].append(n)
        effects = ("propagates", "catches", "fallback")
        # Components with UI files: their units reach the change through a
        # client of an API, so a failure there is what a page shows.
        frontend = {
            self.component(n)
            for n in code
            if (nodes[n].get("file") or "").endswith(_UI_SUFFIXES)
        }
        for unit in units.values():
            found = {self.effect(n) for n in unit["members"]}
            unit["effect"] = next(e for e in effects if e in found)
            unit["effects"] = found
            unit["contracts"] = list(
                dict.fromkeys(c for n in unit["members"] for c in self.crossed(n))
            )

        def strength(unit, component):
            """0: a handler, consumer or job, or code that propagates or
            catches the failure; 1: frontend code that propagates it over an
            API or swallows it silently; 2: code that only sees a fallback;
            3: other frontend code that only catches it or sees a fallback,
            rolled up per component."""
            if any(
                roles.get(n, ("",))[0] in ("api", "consumer", "run", "main")
                for n in unit["members"]
            ):
                return 0
            if component in frontend:
                if unit["effect"] != "propagates":
                    # A failure a page swallows is still what users see.
                    silent = any(self.silent(n) for n in unit["members"])
                    return 1 if silent else 3
                remote = any(
                    nodes[c].get("contract_kind") in _API for c in unit["contracts"]
                )
                return 1 if remote else 0
            return 2 if unit["effect"] == "fallback" else 0

        def consequence(unit, component):
            """What the change does at ``unit``, as a report theme."""
            members = unit["members"]
            kinds = {roles[n][0] for n in members if n in roles}
            handled = [self.handling(n) or "" for n in members if self.catches(n)]
            silent = [h for h in handled if "(silent)" in h]
            if component in frontend or unit["kind"] == "ui":
                return _CONSEQUENCES[7]
            if unit["effect"] == "propagates" and "api" in kinds:
                return _CONSEQUENCES[0]
            if unit["effect"] == "propagates" and "main" in kinds:
                return _CONSEQUENCES[1]
            if silent:
                if any(h.startswith(("skips", "stops the loop")) for h in silent):
                    return _CONSEQUENCES[3]
                if "consumer" in kinds:
                    return _CONSEQUENCES[4]
                if "run" in kinds:
                    return _CONSEQUENCES[3]
                return _CONSEQUENCES[5]
            if any(h.startswith("falls back") for h in handled):
                return _CONSEQUENCES[6]
            if unit["effect"] == "fallback":
                return _CONSEQUENCES[6]
            if unit["effect"] == "catches":
                return _CONSEQUENCES[8]
            if "api" in kinds:
                return _CONSEQUENCES[0]
            if "main" in kinds:
                return _CONSEQUENCES[1]
            if kinds & {"consumer", "run"}:
                return _CONSEQUENCES[2]
            return _CONSEQUENCES[9]

        def rank(unit):
            members = unit["members"]
            best = min(
                members,
                key=lambda n: (
                    self.tier(n, roles),
                    self.code_hops(n),
                    nodes[n].get("start_line") or 0,
                ),
            )
            unit["best"] = best
            role = min((order[roles[n][0]] for n in members if n in roles), default=-1)
            unit["strength"] = strength(unit, self.component(best))
            unit["consequence"] = consequence(unit, self.component(best))
            return (
                unit["strength"],
                self.tier(best, roles),
                role,
                self.code_hops(best),
                self.component(best),
                unit["file"],
                self.line(unit),
                self.name(unit),
            )

        ranked = sorted(units.values(), key=rank)
        totals, themes = defaultdict(int), defaultdict(int)
        for unit in ranked:
            totals[self.component(unit["best"])] += 1
            themes[unit["consequence"]] += 1
        # A page stops where the rolled-up units start; a page from inside
        # them lists them.
        rolled_from = next(
            (i for i, unit in enumerate(ranked) if unit["strength"] == 3),
            len(ranked),
        )

        def page_end(start):
            end = start + limit
            return min(end, rolled_from) if start < rolled_from else end

        # Pages from the first: where this one sits among them.
        starts = [0]
        while page_end(starts[-1]) < len(ranked):
            starts.append(page_end(starts[-1]))
        end = page_end(offset)
        page = ranked[offset:end]
        number = sum(1 for start in starts if start <= offset)
        rolled = defaultdict(list)
        if offset < rolled_from <= end:
            for unit in ranked[rolled_from:]:
                rolled[self.component(unit["best"])].append(unit)
        listed = {}
        for unit in page:
            members = sorted(
                unit["members"],
                key=lambda n: (
                    nodes[n].get("start_line") or 0,
                    nodes[n]["qualified_name"],
                ),
            )
            found, effect = unit["effects"], unit["effect"]
            catching = list(
                dict.fromkeys(
                    (nodes[n].get("name") or "?").split(".")[-1]
                    + (f" {self.handling(n)}" if self.handling(n) else "")
                    for n in members
                    if self.catches(n)
                )
            )
            if len(members) == 1:
                effect = self.effect_text(members[0])
            elif effect == "propagates":
                rethrown = [self.handling(n) for n in members if self.handling(n)]
                rethrown = [h for h in rethrown if h.startswith("rethrows")]
                if rethrown:
                    effect += f" ({rethrown[0]})"
                if catching:
                    effect += f" (catches in {'; '.join(catching[:3])})"
            elif effect == "catches":
                effect += ": " + "; ".join(catching[:3])
                if len(catching) > 3:
                    effect += f" +{len(catching) - 3}"
            else:
                effect = self.effect_text(unit["best"])
            line = (
                f"{self.name(unit)} ({unit['file']}:{self.line(unit)}) "
                f"{unit['kind']} h{self.code_hops(unit['best'])} {effect}"
            )
            labels = sorted({roles[n][1] for n in members if roles.get(n, ("", ""))[1]})
            if labels:
                line += " serves " + ", ".join(labels[:3])
                if len(labels) > 3:
                    line += f" +{len(labels) - 3}"
            kinds = sorted(
                {roles[n][0] for n in members if n in roles} - {unit["kind"]},
                key=order.get,
            )
            if kinds:
                line += " entry " + "/".join(kinds)
            contracts = unit["contracts"]
            if contracts:
                line += " crosses " + "; ".join(_short(nodes[c]) for c in contracts[:3])
                if len(contracts) > 3:
                    line += f" +{len(contracts) - 3}"
            if unit["owner"] is not None:
                names = [(nodes[n].get("name") or "?").split(".")[-1] for n in members]
                names = list(dict.fromkeys(names))
                line += ": " + ", ".join(names[:6])
                if len(names) > 6:
                    line += f" +{len(names) - 6}"
            listed.setdefault(unit["consequence"], []).append(line)
        counts = defaultdict(int)
        for kind, _, _ in entries:
            counts[kind] += 1
        files = {nodes[n].get("file") for n in code if nodes[n].get("file")}
        answer = {
            "subject": _short(root),
            **(
                {"also_matches": root["also_matches"]}
                if root.get("also_matches")
                else {}
            ),
            "changed_declarations": len(seeds),
            "dependents": len(code),
            "files": len(files),
            "entry_points": {kind: counts[kind] for kind in KINDS if counts[kind]},
            "totals": (
                f"{len(ranked)} unit{'' if len(ranked) == 1 else 's'} "
                f"({len(code) - len(tests)} declarations) in "
                f"{len(totals)} component{'' if len(totals) == 1 else 's'} "
                f"outside tests; this page shows {len(page)}"
                + (f" from {offset + 1}" if offset else "")
                + (f", {len(ranked) - rolled_from} rolled up" if rolled else "")
                + (
                    f"; page {number} of {len(starts)}, "
                    f"next offset={offset + len(page)}"
                    if offset + len(page) < len(ranked)
                    else f"; complete: all {len(ranked)} units shown"
                    + (f" across pages 1-{len(starts)}" if len(starts) > 1 else "")
                )
            ),
            "consequences": {c: themes[c] for c in _CONSEQUENCES if themes.get(c)},
            "affected": [
                {
                    "consequence": c,
                    "units": themes[c],
                    "listed": listed[c],
                }
                for c in _CONSEQUENCES
                if c in listed
            ],
            **(
                {
                    "rolled_up": [
                        f"{name}: {len(group)} more unit"
                        f"{'' if len(group) == 1 else 's'} in UI code that only "
                        f"handle the failure, none silently, or see a fallback ({_span(group, self)}); "
                        f"offset={rolled_from} lists them"
                        for name, group in sorted(
                            rolled.items(), key=lambda kv: (-len(kv[1]), kv[0])
                        )
                    ]
                }
                if rolled
                else {}
            ),
            "components": dict(sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))),
        }
        if tests:
            answer["tests"] = (
                f"{len(tests)} test declaration{'' if len(tests) == 1 else 's'} in "
                f"{len(test_files)} file{'' if len(test_files) == 1 else 's'}, "
                'not listed (view="digest" lists them)'
            )
        if offset + len(page) < len(ranked):
            answer["next_offset"] = offset + len(page)
        answer["completeness"] = completeness
        contracts = sorted(
            {
                _short(nodes[n])
                for n in depth
                if depth[n] > 0 and nodes[n].get("contract")
            }
        )
        if contracts:
            answer["crosses_contracts"] = contracts[:20]
            if len(contracts) > 20:
                answer["crosses_contracts_total"] = len(contracts)
        answer["reading"] = _UNITS_READING
        return json.loads(json.dumps(answer))

    def name(self, unit):
        if unit["owner"] is not None:
            return unit["owner"]["name"]
        n = unit["members"][0]
        if unit["kind"] == "module":
            return f"{unit['file']} (top level)"
        return self.nodes[n].get("name") or self.nodes[n].get("qualified_name")

    def line(self, unit):
        if unit["owner"] is not None and unit["owner"].get("line") is not None:
            return unit["owner"]["line"]
        return min(
            (self.nodes[n].get("start_line") or 0 for n in unit["members"]), default=0
        )

    def digest(self, root, seeds, entries, completeness, limit, offset):
        """Every affected declaration once, ranked by where behaviour
        changes, a page of them by component, with stable totals."""
        nodes, depth = self.nodes, self.depth
        code = [n for n in depth if depth[n] > 0 and not nodes[n].get("contract")]
        roles = {node: (kind, label) for kind, label, node in entries}
        order = {kind: i for i, kind in enumerate(KINDS)}

        def tier(n):
            return self.tier(n, roles)

        effect = self.effect

        ranked = sorted(
            code,
            key=lambda n: (
                tier(n),
                order[roles[n][0]] if n in roles else -1,
                self.code_hops(n),
                self.component(n),
                nodes[n].get("file") or "",
                nodes[n].get("start_line") or 0,
                nodes[n].get("qualified_name") or "",
            ),
        )
        totals = defaultdict(int)
        for n in code:
            totals[self.component(n)] += 1
        page = ranked[offset : offset + limit]
        listed = {}
        for n in page:
            line = f"{_short(nodes[n])} h{self.code_hops(n)} {self.effect_text(n)}"
            if n in roles:
                kind, label = roles[n]
                line += f" {kind}" + (f" {label}" if label else "")
            listed.setdefault(self.component(n), []).append(line)
        files = {nodes[n].get("file") for n in code if nodes[n].get("file")}
        counts = defaultdict(int)
        for kind, _, _ in entries:
            counts[kind] += 1
        answer = {
            "subject": _short(root),
            **(
                {"also_matches": root["also_matches"]}
                if root.get("also_matches")
                else {}
            ),
            "changed_declarations": len(seeds),
            "dependents": len(code),
            "files": len(files),
            "entry_points": {kind: counts[kind] for kind in KINDS if counts[kind]},
            "totals": (
                f"{len(code)} declaration{'' if len(code) == 1 else 's'} in "
                f"{len(totals)} component{'' if len(totals) == 1 else 's'}; "
                f"this page shows {len(page)}"
                + (f" from {offset + 1}" if offset else "")
                + (
                    f"; next offset={offset + len(page)}"
                    if offset + len(page) < len(code)
                    else "; that is all of them"
                )
            ),
            "affected": [
                {
                    "component": name,
                    "declarations": totals[name],
                    "listed": lines,
                }
                for name, lines in listed.items()
            ],
            "components": dict(sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))),
        }
        caught = sum(1 for n in code if effect(n) != "propagates")
        if caught:
            answer["failure"] = {
                "catch_or_fall_back": caught,
                "propagates": len(code) - caught,
            }
        if offset + len(page) < len(code):
            answer["next_offset"] = offset + len(page)
        answer["completeness"] = completeness
        contracts = sorted(
            {
                f"{nodes[n].get('contract_kind') or 'Contract'} {nodes[n].get('name')}"
                for n in depth
                if depth[n] > 0 and nodes[n].get("contract")
            }
        )
        if contracts:
            answer["crosses_contracts"] = contracts[:20]
            if len(contracts) > 20:
                answer["crosses_contracts_total"] = len(contracts)
        answer["reading"] = _DIGEST_READING
        return json.loads(json.dumps(answer))

    def via(self, entries, hops=_VIA_HOPS, limit=_VIA_LISTED):
        """The code between the change and its entry points: each
        declaration one to ``hops`` code hops from the change (contracts on
        the way are not hops) that is not itself an entry point, with how
        many entry points reach the change through it. The most used of
        each hop are listed, nearest first."""
        entry_nodes = {node for _, _, node in entries}
        through = defaultdict(int)
        for node in entry_nodes:
            seen = set()
            current = self.parent.get(node, (None,))[0]
            while current is not None and current not in seen:
                seen.add(current)
                through[current] += 1
                current = self.parent.get(current, (None,))[0]
        code_hops = self.code_hops
        found = [
            (code_hops(n), -count, _short(self.nodes[n]))
            for n, count in through.items()
            if self.depth.get(n)
            and n not in entry_nodes
            and not self.nodes[n].get("contract")
            and 1 <= code_hops(n) <= hops
        ]
        # The most used of each hop in turn, so the first hop's many users
        # do not crowd out the wrappers further up.
        by_hop = defaultdict(list)
        for item in sorted(found):
            by_hop[item[0]].append(item)
        chosen, rank = [], 0
        while len(chosen) < limit and any(rank < len(v) for v in by_hop.values()):
            for h in sorted(by_hop):
                if rank < len(by_hop[h]) and len(chosen) < limit:
                    chosen.append(by_hop[h][rank])
            rank += 1
        listed = [
            {"at": name, "hop": h, "entry_points": -count}
            for h, count, name in sorted(chosen)
        ]
        return listed, len(found) - len(listed)

    def item(self, kind, label, node, in_file=False):
        """An entry point and its chain. In a group of one file, the line
        says where it is (the chain starts with its name)."""
        info = self.nodes[node]
        if in_file and self.depth[node] and info.get("start_line") is not None:
            item = {"line": info["start_line"], "hops": self.depth[node]}
        else:
            item = {"entry": _short(info), "hops": self.depth[node]}
        if label:
            item["serves"] = label
        if self.depth[node]:
            item["chain"] = _chain(node, self.nodes, self.parent, self.shown)
        caught = self.caught_at(node)
        if caught is not None:
            item["caught_at"] = _hop_name(self.nodes[caught])
        return item

    def groups(self, entries):
        """Groups in role order, the larger first, with readable unique ids."""
        grouped = {}
        for kind, label, node in entries:
            where, header = self.group_key(kind, node)
            owner, place = where
            group = grouped.setdefault(
                (kind, where),
                {"role": kind, "owner": owner, "where": place, "members": []},
            )
            if header:
                group["header"] = header
            group["members"].append((kind, label, node))
        order = {kind: i for i, kind in enumerate(KINDS)}
        ordered = sorted(
            grouped.values(),
            key=lambda g: (
                order[g["role"]],
                -len(g["members"]),
                g["owner"] or "",
                g["where"],
            ),
        )
        taken = set()
        for group in ordered:
            short = group["owner"] or group["where"]
            ident = f"{group['role']}:{short}"
            n = 2
            while ident in taken:
                ident, n = f"{group['role']}:{short}#{n}", n + 1
            taken.add(ident)
            group["id"] = ident
            group["members"].sort(
                key=lambda e: (
                    self.depth[e[2]],
                    self.nodes[e[2]].get("file") or "",
                    self.nodes[e[2]].get("start_line") or 0,
                )
            )
        return ordered

    def group_component(self, group):
        """The component holding most of a group's entry points."""
        counts = defaultdict(int)
        for _, _, node in group["members"]:
            counts[self.component(node)] += 1
        return max(sorted(counts), key=lambda c: counts[c])

    def by_component(self, entries):
        code = [
            n
            for n in self.depth
            if self.depth[n] > 0 and not self.nodes[n].get("contract")
        ]
        table = defaultdict(
            lambda: {"dependents": 0, "files": set(), "entry_points": defaultdict(int)}
        )
        for n in code:
            row = table[self.component(n)]
            row["dependents"] += 1
            row["files"].add(self.nodes[n].get("file"))
        for kind, _, node in entries:
            table[self.component(node)]["entry_points"][kind] += 1
        order = {kind: i for i, kind in enumerate(KINDS)}
        rows = [
            {
                "id": "component:" + name,
                "dependents": row["dependents"],
                "files": len(row["files"]),
                "entry_points": dict(
                    sorted(row["entry_points"].items(), key=lambda kv: order[kv[0]])
                ),
            }
            for name, row in table.items()
        ]
        rows.sort(
            key=lambda r: (-r["dependents"], -sum(r["entry_points"].values()), r["id"])
        )
        return rows

    def answer(
        self, root, seeds, entries, completeness, max_entries, max_groups, group, offset
    ):
        nodes, depth = self.nodes, self.depth
        code = [n for n in depth if depth[n] > 0 and not nodes[n].get("contract")]
        by_depth = defaultdict(int)
        for n in code:
            by_depth[depth[n]] += 1
        files = {nodes[n].get("file") for n in code if nodes[n].get("file")}
        counts = defaultdict(int)
        for kind, _, _ in entries:
            counts[kind] += 1
        groups = self.groups(entries)
        components = self.by_component(entries)
        answer = {
            "subject": _short(root),
            **(
                {"also_matches": root["also_matches"]}
                if root.get("also_matches")
                else {}
            ),
            "changed_declarations": len(seeds),
            "dependents": len(code),
            "files": len(files),
            "by_depth": {str(k): by_depth[k] for k in sorted(by_depth)},
            "entry_points": {kind: counts[kind] for kind in KINDS if counts[kind]},
        }
        # How a failure of the change reaches each entry point, on its
        # chain: handled on the way (a try/catch or .catch around a call),
        # or not.
        caught = sum(1 for _, _, node in entries if self.caught_at(node) is not None)
        if caught:
            answer["failure"] = {
                "caught_on_chain": caught,
                "propagates": len(entries) - caught,
            }
        if group is not None:
            return json.loads(
                json.dumps(
                    {
                        **answer,
                        **self.expand(group, groups, entries, max_entries, offset),
                        "reading": _READING,
                    }
                )
            )
        # The largest group of every role first, so no role is hidden, then
        # the rest in order.
        # Then one group per component and role before a second of the same
        # role from one component, so generic groups of one service do not
        # crowd out the others.
        first = {}
        for g in groups:
            first.setdefault(g["role"], g["id"])
        picked = set(first.values())
        covered = {
            (g["role"], self.group_component(g)) for g in groups if g["id"] in picked
        }
        for g in groups:
            if len(picked) >= max_groups:
                break
            where = (g["role"], self.group_component(g))
            if where not in covered:
                covered.add(where)
                picked.add(g["id"])
        for g in groups:
            if len(picked) >= max_groups:
                break
            picked.add(g["id"])
        shown = [g for g in groups if g["id"] in picked]
        # Examples round robin, so a small max_entries still shows every
        # group listed.
        examples = [[] for _ in shown]
        budget, rank = max_entries, 0
        while budget > 0:
            added = False
            for i, g in enumerate(shown):
                if budget and rank < len(g["members"]):
                    examples[i].append(g["members"][rank])
                    budget -= 1
                    added = True
            if not added:
                break
            rank += 1
        answer["groups"] = []
        for g, chosen in zip(shown, examples):
            out = {"id": g["id"], "role": g["role"], "count": len(g["members"])}
            if g["owner"]:
                out["file"] = g["where"]
            if g.get("header"):
                out["header"] = g["header"]
            if chosen:
                out["examples"] = [
                    self.item(*e, in_file=bool(g["owner"])) for e in chosen
                ]
            answer["groups"].append(out)
        rest = [g for g in groups if g["id"] not in picked]
        if rest:
            by_role = defaultdict(int)
            for g in rest:
                by_role[g["role"]] += len(g["members"])
            answer["more_groups"] = {
                "groups": len(rest),
                "entry_points": dict(
                    sorted(by_role.items(), key=lambda kv: KINDS.index(kv[0]))
                ),
            }
        # The wrappers between the change and the entry points: the
        # functions that callers reach the resource through.
        via, unlisted = self.via(entries)
        if via:
            answer["via"] = via
            if unlisted:
                answer["more_via"] = unlisted
        # Every component, so no service the change reaches goes unseen.
        answer["by_component"] = components
        answer["completeness"] = completeness
        contracts = sorted(
            {
                f"{nodes[n].get('contract_kind') or 'Contract'} {nodes[n].get('name')}"
                for n in depth
                if depth[n] > 0 and nodes[n].get("contract")
            }
        )
        if contracts:
            answer["crosses_contracts"] = contracts[:20]
            if len(contracts) > 20:
                answer["crosses_contracts_total"] = len(contracts)
        answer["reading"] = _READING
        return json.loads(json.dumps(answer))

    def expand(self, ident, groups, entries, max_entries, offset):
        if ident.startswith("component:"):
            name = ident[len("component:") :]
            members = [e for e in entries if self.component(e[2]) == name]
            order = {kind: i for i, kind in enumerate(KINDS)}
            members.sort(
                key=lambda e: (
                    order[e[0]],
                    self.depth[e[2]],
                    self.nodes[e[2]].get("file") or "",
                    self.nodes[e[2]].get("start_line") or 0,
                )
            )
            head = {"id": ident}
        else:
            found = [g for g in groups if g["id"] == ident]
            if not found:
                raise ValueError(
                    f"no group {ident}; pass an id from groups or by_component"
                )
            (g,) = found
            members = g["members"]
            head = {"id": g["id"], "role": g["role"]}
            if g["owner"]:
                head["file"] = g["where"]
            if g.get("header"):
                head["header"] = g["header"]
        page = members[offset : offset + max_entries]
        listed = []
        for kind, label, node in page:
            item = self.item(kind, label, node, in_file="file" in head)
            if ident.startswith("component:"):
                item = {"role": kind, **item}
            listed.append(item)
        return {
            "group": {**head, "count": len(members)},
            "entries": listed,
            "remaining": max(0, len(members) - offset - len(page)),
        }


_READING = (
    "chain: entry > ... > change, shortest; 'X ...' continues as an earlier "
    "chain; [brackets] are routes, messages or tables between services. "
    "Roles: api handles a route, RPC or GraphQL field; consumer reads a "
    "queue; run is a job or callback that runs inside the change (an "
    "implementation of an interface method a caller calls in a function it "
    "passes to the change, such as a job inside a lock); interface is an interface method nothing calls, run through it; "
    "managed is an uncalled method of a class with decorators or base types "
    "(header shows them), run by a framework, container or interface caller; "
    "uncalled: nothing in the graph calls it. Pass group=<id> for all of a "
    "group's entry points. shared_resources: datastores, message "
    "destinations and configuration keys the change itself uses; "
    "getBlastRadius with one's subject reaches every place that uses it, "
    "across files and services, in one call. "
    "caught_at: a declaration on the chain calls the "
    "next one inside a try with a catch (or chains .catch), so a failure of "
    "the change is handled there and the entry point sees a fallback, not "
    "the error; failure counts the entry points each way. via: the "
    "declarations 1 to 3 code hops from the change that are not entry "
    "points (the wrappers callers reach it through), nearest first, with "
    "how many entry points reach the change through each."
)

# What a change does at a unit, the themes of a report, most severe first.
_CONSEQUENCES = (
    "requests fail (API handlers)",
    "startup fails (mains)",
    "jobs or message handling fail",
    "silent: work skipped (jobs, loops)",
    "silent: messages or updates dropped (consumers)",
    "silent: failure swallowed, data missing",
    "degraded: falls back to a default or another provider",
    "UI shows errors or stale data",
    "failure caught and handled",
    "callers fail (propagates)",
)

_UNITS_READING = (
    "consequences counts every unit by what the change does there. "
    "affected: the reviewable units the change reaches outside tests, one "
    "line each, grouped by that consequence: a class (its affected methods after the "
    "colon), an API handler, a message consumer, a job the change runs, a "
    "main, a UI component or hook, or a top-level function. Units are ranked "
    "by where behaviour changes: first those that use the change or resource "
    "itself (h1), then those that catch its failure, then the wrappers 2 to "
    "3 hops out, then the rest, entry points last. Each line: name "
    "(file:line), kind, h<fewest code hops from the change>, effect "
    "(propagates: the failure reaches at least one of its declarations; "
    "catches: <what the handler does>: a try/catch or .catch in it handles "
    "the failure; fallback from <f>: <what f's handler does>: code between "
    "it and the change catches, so it sees that instead). A catch is still "
    "an impact: the behaviour changes there. What the handler does: "
    "rethrows [as X] (counted as propagates), falls back to <value>, "
    "handles with <call>, passes to <handler>, or, marked (silent), returns "
    "nothing, returns an empty or false value, logs and continues, ignores "
    "it, skips this iteration: the failure is swallowed, so the work is "
    "skipped or the data is missing with no error shown: report those as "
    "silent failures, not as safe. "
    "what it serves (routes, destinations, roles) and the contracts its "
    "chain crosses. totals counts every unit and the pages; when a page "
    "does not show them all, call again with offset=next_offset, until "
    "totals says complete. Every unit listed is "
    "affected: report each one, with its file:line. tests counts test code "
    'reached. view="digest" lists every declaration, tests included; '
    'view="chains" groups the entry points with the chain from each to the '
    "change. shared_resources: datastores, message destinations and "
    "configuration keys the change itself uses; getBlastRadius with one's "
    "subject reaches every place that uses it, across files and services, "
    "in one call."
)

_DIGEST_READING = (
    "affected: every declaration the change reaches, once, by component, "
    "ranked by where behaviour changes: first the code that uses the change "
    "or resource itself (h1), then the code that catches its failure, then "
    "the wrappers 2 to 3 hops out, then the rest, entry points last. Each "
    "line: name (file:line), h<code hops from the change>, effect (catches: "
    "<what the handler does; (silent) when it swallows the failure, a "
    "silent failure, not safe>: a try/catch or .catch around its call "
    "handles the failure here; "
    "fallback: a declaration between it and the change catches, so it sees "
    "a fallback value; propagates: the failure reaches it), and for an "
    "entry point its role (api, consumer, run, interface, managed, main, "
    "ui, module, uncalled, test) and what it serves. totals and components "
    "count every affected declaration; when a page does not show them all, "
    "call again with offset=next_offset. Every declaration listed is "
    'affected: report each one. view="chains" gives the entry points '
    "grouped, with the chain from each to the change. shared_resources: "
    "datastores, message destinations and configuration keys the change "
    "itself uses; getBlastRadius with one's subject reaches every place "
    "that uses it, across files and services, in one call."
)
