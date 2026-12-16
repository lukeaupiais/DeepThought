"""A short map of what a snapshot's graph holds, read before the first question.

The tools' descriptions say what the graph can hold in general. An agent also
needs to know what this repository's graph does hold: which languages were
analysed, how many of each kind of declaration and edge there are, whether
calls were linked by a compiler, which services, contracts and entry points
were found, and which files were not analysed. Without that, it cannot tell
an empty answer ("nothing calls this") from a fact the graph never had
("no HTTP routes were extracted"). ``graph_map`` collects those facts for the
latest complete snapshot of each repository, and ``render`` writes them as a
few hundred tokens of text, which the MCP server sends as its instructions.
"""

from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import PurePosixPath
import subprocess

from .analysis.engine.edge_coverage import EXTERNAL_REASONS
from .graph_queries import CONTRACT_KINDS, INTERNAL_LABEL
from .storage.graph.encoding import decode_properties

# Labels that every node of a kind carries beside a more specific one, and
# bookkeeping nodes the text describes in its own words.
_GROUP_LABELS = [
    INTERNAL_LABEL,
    "Symbol",
    "Contract",
    "EdgeCoverage",
    "Repository",
    "UnresolvedCall",
]
# Edges to bookkeeping nodes.
_BOOKKEEPING_EDGES = ["HAS_UNRESOLVED_CALL"]
# Contracts a request handler serves; the rest are messages and tables.
_API = ["HttpRoute", "GrpcMethod", "GraphqlField", "JsonRpcMethod"]
# How many entries a list in the text names before "and N more".
_TOP = 12
# Deployed services listed by name in the startup map.
_SERVICES_LISTED = 80


async def _rows(tx, query, **parameters):
    result = await tx.run(query, **parameters)
    return [record.data() async for record in result]


async def latest_snapshots(tx):
    """The latest complete snapshot of each repository, newest first, with
    how many complete snapshots the repository has."""
    return await _rows(
        tx,
        "MATCH (s:AnalysisSnapshot {status:'complete'}) "
        "WITH s ORDER BY s.completed_at DESC, s.snapshot_id "
        "WITH s.repo_url AS repo_url, collect(s) AS found "
        "RETURN repo_url, found[0].snapshot_id AS snapshot_id, size(found) AS snapshots, "
        "found[0].completed_at AS completed_at "
        "ORDER BY completed_at DESC, repo_url",
    )


async def snapshot_facts(tx, repo_url, snapshot_id):
    """What one complete snapshot holds, as plain data (see ``render``)."""
    scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}
    (snapshot,) = await _rows(
        tx,
        "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id,"
        "status:'complete'}) RETURN s.metadata_json AS metadata, "
        "s.completed_at AS completed_at, coalesce(s.source_commits, []) AS commits",
        **scope,
    )
    metrics = json.loads(snapshot["metadata"] or "{}").get("custom_metrics", {})
    declared = await _rows(
        tx,
        "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "UNWIND labels(n) AS label WITH label WHERE NOT label IN $group "
        "RETURN label, count(*) AS n ORDER BY n DESC, label",
        group=_GROUP_LABELS,
        **scope,
    )
    edges = await _rows(
        tx,
        "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})-[r]->() "
        "WITH type(r) AS type WHERE NOT type IN $bookkeeping "
        "RETURN type, count(*) AS n ORDER BY n DESC, type",
        bookkeeping=_BOOKKEEPING_EDGES,
        **scope,
    )
    files = await _rows(
        tx,
        "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "RETURN coalesce(f.language, 'unknown') AS language, count(*) AS n "
        "ORDER BY n DESC, language",
        **scope,
    )
    components = await _rows(
        tx,
        "MATCH (c:Component {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "WITH c ORDER BY c.name "
        "RETURN coalesce(c.kind, 'component') AS kind, count(*) AS n, "
        "collect(DISTINCT c.name)[..$top] AS names ORDER BY n DESC, kind",
        top=_TOP,
        **scope,
    )
    deployed = await _rows(
        tx,
        "MATCH (c:Component {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "WHERE c.kind IN ['k8s_workload', 'compose_service'] AND c.name IS NOT NULL "
        "RETURN DISTINCT c.name AS name",
        **scope,
    )
    contracts = await _rows(
        tx,
        "MATCH (c:Contract {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "WITH c, [label IN labels(c) WHERE label IN $kinds][0] AS kind "
        "RETURN kind, count(*) AS n, "
        "sum(CASE WHEN EXISTS { ()-[:HANDLES|PUBLISHES|WRITES|MAPS_TO|DECLARES|RAISES]->(c) } "
        "THEN 1 ELSE 0 END) AS provided, "
        "sum(CASE WHEN EXISTS { ()-[:REQUESTS|CONSUMES|READS|USES_DATASTORE|CATCHES]->(c) } "
        "THEN 1 ELSE 0 END) AS used ORDER BY n DESC, kind",
        kinds=list(CONTRACT_KINDS),
        **scope,
    )
    (entries,) = await _rows(
        tx,
        "CALL { MATCH (h:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})"
        "-[:HANDLES]->(c:Contract) WHERE any(label IN labels(c) WHERE label IN $api) "
        "RETURN count(DISTINCT h) AS api } "
        "CALL { MATCH (h:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})"
        "-[:CONSUMES]->(:Contract) RETURN count(DISTINCT h) AS consumers } "
        "CALL { MATCH (m:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "WHERE (m:Function OR m:Method) AND (m.name = 'main' OR m.name ENDS WITH '.main') "
        "RETURN count(m) AS main } "
        "RETURN api, consumers, main",
        api=_API,
        **scope,
    )
    coverage = await _rows(
        tx,
        "MATCH (c:EdgeCoverage {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "RETURN properties(c) AS c ORDER BY c.family, c.language",
        **scope,
    )
    (configuration,) = await _rows(
        tx,
        "CALL { MATCH (k:ConfigKey {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "RETURN count(k) AS keys, "
        "sum(CASE WHEN EXISTS { ()-[:SETS_CONFIG]->(k) } THEN 1 ELSE 0 END) "
        "AS deployed, "
        "sum(CASE WHEN EXISTS { ()-[:SETS_CONFIG]->(k) } "
        "AND EXISTS { ()-[:READS_CONFIG]->(k) } THEN 1 ELSE 0 END) AS read } "
        "CALL { MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "WHERE f.deployment_config RETURN count(f) AS files } "
        "RETURN keys, deployed, read, files",
        **scope,
    )
    # Shared resources: the subjects one getBlastRadius call walks from to
    # every place that uses them, across files and services.
    shared = await _rows(
        tx,
        "MATCH (c {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "WHERE c:Datastore OR c:MessageDestination OR c:ConfigKey "
        "WITH c, [l IN labels(c) WHERE l IN ['Datastore','MessageDestination',"
        "'ConfigKey']][0] AS kind "
        # A store's users are those of its Datastores at each address.
        "CALL { WITH c OPTIONAL MATCH (x)-[:INSTANCE_OF]->(c) "
        "WITH c, [c] + collect(x) AS at UNWIND at AS x "
        "MATCH (u)-[:USES_DATASTORE|PUBLISHES|CONSUMES|READS_CONFIG]"
        "->(x) RETURN count(DISTINCT u) AS users } "
        # A configuration key counts when the deployment sets it and code
        # reads it; a key only code reads (id, hosturl) is a code name.
        "WITH kind, c, users WHERE users > 0 "
        "AND (NOT c:ConfigKey OR EXISTS { ()-[:SETS_CONFIG]->(c) }) "
        "ORDER BY users DESC, c.name "
        "RETURN kind, count(c) AS n, collect({name: c.name, users: users})[..3] "
        "AS top ORDER BY kind",
        **scope,
    )
    services = await _rows(
        tx,
        "MATCH (k {repo_url:$repo_url,snapshot_id:$snapshot_id})-[n:NAMES_SERVICE]"
        "->(v:Component) "
        # A bare word names a service only for a client built from it.
        "WHERE NOT n.rule_id ENDS WITH '-bare-service-name' "
        "OR EXISTS { (:Datastore)-[:ADDRESSED_BY]->(k) } "
        "WITH DISTINCT k, v "
        "RETURN v.qualified_name AS name, count(DISTINCT k) AS keys, "
        # Infrastructure: a service a datastore client's address names.
        "EXISTS { (:Datastore)-[:ADDRESSED_BY]->(:GraphNode)-[:NAMES_SERVICE]->(v) } "
        "AS datastore ORDER BY datastore DESC, keys DESC, name",
        **scope,
    )
    unresolved = await _rows(
        tx,
        "MATCH (u:UnresolvedCall {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "RETURN coalesce(u.reason, 'unknown') AS reason, count(*) AS n",
        **scope,
    )
    statuses = Counter()
    not_analysed = []
    for item in metrics.get("coverage", []):
        statuses[item.get("status")] += 1
        if item.get("status") != "analyzed":
            not_analysed.append(item.get("file"))
    return {
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "completed_at": snapshot["completed_at"],
        "commits": list(snapshot["commits"]),
        "files": {row["language"]: row["n"] for row in files},
        "file_statuses": dict(statuses),
        "not_analysed": sorted(not_analysed),
        "diagnostics": dict(
            Counter(d.get("code") for d in metrics.get("diagnostics", []))
        ),
        "declarations": {row["label"]: row["n"] for row in declared},
        "edges": {row["type"]: row["n"] for row in edges},
        "components": components,
        # Every deployed service by its bare name (``bridge`` for
        # ``Deployment/bridge``), which getBlastRadius takes as a subject.
        "deployed_services": sorted(
            {row["name"].rsplit("/", 1)[-1] for row in deployed}
        ),
        "contracts": contracts,
        "entry_points": entries,
        "coverage": [decode_properties(row["c"]) for row in coverage],
        "unresolved_calls": {row["reason"]: row["n"] for row in unresolved},
        "configuration": dict(configuration),
        "shared": shared,
        "named_services": services,
        "go_dynamic_calls": metrics.get("go_dynamic_calls"),
        "failed_tools": metrics.get("failed_tools", []),
    }


def outside_graph(workspace, analysed):
    """Files git tracks in ``workspace`` that are not File nodes, counted by
    extension (or by name when they have none), or None without git."""
    try:
        listed = subprocess.run(
            ["git", "-C", str(workspace), "ls-files", "-z"],
            capture_output=True,
            check=True,
            timeout=20,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    counts = Counter()
    for raw in listed.split(b"\0"):
        path = raw.decode("utf-8", "replace")
        if path and path not in analysed:
            name = PurePosixPath(path)
            counts[name.suffix.lower() or name.name] += 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


async def analysed_paths(tx, repo_url, snapshot_id):
    rows = await _rows(
        tx,
        "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "RETURN f.path AS path",
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    return {row["path"] for row in rows}


def _n(value):
    return f"{value:,}"


def _counts(counts, top=_TOP):
    items = list(counts.items())
    text = ", ".join(f"{key} {_n(value)}" for key, value in items[:top])
    if len(items) > top:
        text += f" and {len(items) - top} more"
    return text


def _names(names, total):
    text = ", ".join(names)
    return text + (f" and {total - len(names)} more" if total > len(names) else "")


def render(facts):
    """The facts of ``snapshot_facts`` as compact text for an agent."""
    lines = [
        f"repository_id: {facts['repo_url']}",
        f"snapshot_id: {facts['snapshot_id']}",
    ]
    when = facts["completed_at"]
    analysed = (
        datetime.fromtimestamp(when / 1000, timezone.utc).strftime("%Y-%m-%d")
        if isinstance(when, int)
        else "at an unrecorded time"
    )
    commit = facts["commits"][0][:12] if facts["commits"] else "not recorded"
    lines.append(f"Analysed {analysed}; commit {commit}.")
    files = facts["files"]
    total = sum(files.values())
    statuses = {k: v for k, v in facts["file_statuses"].items() if k != "analyzed"}
    text = f"Files: {_n(total)} ({_counts(files)})"
    if statuses:
        text += "; not fully analysed: " + _counts(statuses)
        text += " (" + _names(facts["not_analysed"][:5], len(facts["not_analysed"]))
        text += ")"
    else:
        text += ", all analysed"
    outside = facts.get("outside_graph")
    if outside is None:
        lines.append(
            text + ". Source in other languages, and files no tool reads, "
            "are not in the graph: search those as text."
        )
    else:
        lines.append(text + ".")
        lines.append(
            f"Tracked files not in the graph, none of them read as deployed "
            f"configuration (CI, build and lint files among them), so search "
            f"them as text: {_n(sum(outside.values()))} ({_counts(outside, 10)})."
        )
    configuration = facts.get("configuration")
    if configuration and (configuration.get("keys") or configuration.get("files")):
        lines.append(
            f"Deployed configuration: {_n(configuration.get('files', 0))} files "
            f"(manifests, Helm values and templates, Compose and .env files); "
            f"{_n(configuration.get('deployed', 0))} ConfigKey nodes set by the "
            f"workloads that mount them (SETS_CONFIG), "
            f"{_n(configuration.get('read', 0))} of them read by code "
            f"(READS_CONFIG); {_n(configuration.get('keys', 0))} ConfigKey "
            f"nodes in all."
        )
    for failed in facts.get("failed_tools", []):
        lines.append(
            f"Tool {failed.get('tool')} failed, so its facts are missing from "
            f"this snapshot: search for them as text "
            f"({(failed.get('error') or '').strip()[:200]})."
        )
    if facts["diagnostics"]:
        lines.append("Analysis diagnostics: " + _counts(facts["diagnostics"]) + ".")
    lines.append("Nodes: " + _counts(facts["declarations"], 16) + ".")
    lines.append("Edges: " + _counts(facts["edges"], 20) + ".")
    lines.extend(_link_lines(facts))
    lines.extend(_go_dynamic_lines(facts.get("go_dynamic_calls")))
    lines.extend(_system_lines(facts))
    return "\n".join(lines)


def _go_dynamic_lines(metric):
    """Go calls through interfaces and function values, which only the call
    graph analysis links, and the packages it could not load."""
    if not metric or not metric.get("packages", metric.get("failed_packages")):
        return []
    failed = metric.get("failed_packages") or {}
    text = (
        "Go calls through interfaces and function values (call graph "
        f"analysis): {_n(metric.get('edges', 0))} edges at "
        f"{_n(metric.get('sites', 0))} sites"
    )
    if failed:
        first = next(iter(sorted(failed.items())))
        reason = (first[1] or "").strip().splitlines()
        text += (
            f"; {_n(len(failed))}"
            + (f" of {_n(metric['packages'])}" if metric.get("packages") else "")
            + " packages not loaded, so their dynamic calls are missing: search "
            "those as text ("
            + _names(sorted(failed)[:5], len(failed))
            + (f"; first error: {reason[0][:160]}" if reason else "")
            + ")"
        )
        # Marked as the indexer's untyped calls are: a reader (or a gate)
        # must not take the Go call graph as whole.
        text = "INCOMPLETE GO CALL GRAPH: " + text
    return [text + "."]


def _link_lines(facts):
    """How each family of edges was linked, per language."""
    lines = []
    calls, other = [], []
    for c in facts["coverage"]:
        if c.get("status") == "no_sites" or c.get("protocol"):
            continue
        resolver = ", ".join(c.get("resolver") or []) or "no resolver"
        files = f"{_n(c.get('files_linked', 0))}/{_n(c.get('files', 0))} files"
        if c.get("family") == "CALLS":
            text = (
                f"{c.get('language')} {c.get('status')} by {resolver} in {files} "
                f"({_n(c.get('linked', 0))} linked, {_n(c.get('unresolved', 0))} "
                f"unresolved, {_n(c.get('ambiguous', 0))} ambiguous)"
            )
            calls.append(text)
        elif c.get("status") != "linked":
            reason = f", {c['reason']}" if c.get("reason") else ""
            other.append(
                f"{c.get('family')} {c.get('language')} {c.get('status')} "
                f"({resolver}{reason})"
            )
    if calls:
        lines.append("Calls: " + "; ".join(calls) + ".")
    if other:
        lines.append(
            "Not compiler-linked, so read as candidates: " + "; ".join(other) + "."
        )
    lines.extend(_contract_site_lines(facts["coverage"]))
    unresolved = facts["unresolved_calls"]
    if unresolved:
        external = sum(v for k, v in unresolved.items() if k in EXTERNAL_REASONS)
        inside = {k: v for k, v in unresolved.items() if k not in EXTERNAL_REASONS}
        text = (
            f"Unresolved call sites (UnresolvedCall nodes): {_n(external)} into "
            "code outside the repository"
        )
        if inside:
            text += "; " + _counts(dict(sorted(inside.items(), key=lambda i: -i[1])))
        lines.append(text + ".")
        missing = unresolved.get("scip_dependencies_unavailable", 0)
        unloaded = unresolved.get("scip_package_not_loaded", 0)
        if missing or unloaded:
            causes = []
            if missing:
                causes.append(
                    f"{_n(missing)} because the indexer ran without the "
                    "project's dependencies (diagnostic dependencies_unavailable)"
                )
            if unloaded:
                causes.append(
                    f"{_n(unloaded)} because the indexer could not load the "
                    "called package"
                )
            lines.append(
                "INCOMPLETE CALL GRAPH: call sites the indexer could not type, "
                + "; ".join(causes)
                + ". Their targets may be in this repository: search those "
                "as text, and re-index once the dependencies load."
            )
    return lines


def _contract_site_lines(coverage):
    """Where contract sites were read (by the engine's parser rules), and
    which protocols no reader covers in a language present."""
    read, unread, missing = Counter(), Counter(), {}
    for c in coverage:
        protocol = c.get("protocol")
        if not protocol:
            continue
        key = f"{c.get('family')} {protocol}"
        if c.get("reason") == "not_supported":
            missing.setdefault(protocol, set()).add(c.get("language"))
            continue
        read[key] += c.get("sites", 0)
        unread[key] += c.get("unread", 0)
    lines = []
    found = {k: v for k, v in read.items() if v}
    if found:
        text = "Contract sites, read by parser rules: " + _counts(
            dict(sorted(found.items(), key=lambda i: (-i[1], i[0])))
        )
        skipped = {k: v for k, v in unread.items() if v}
        if skipped:
            text += "; seen but not read (a non-literal path or name): " + _counts(
                dict(sorted(skipped.items(), key=lambda i: (-i[1], i[0])))
            )
        lines.append(text + ".")
    requests = Counter()
    for c in coverage:
        if c.get("family") == "REQUESTS" and c.get("protocol") == "http":
            for key in ("sites", "linked", "ambiguous", "no_path", "external"):
                requests[key] += c.get(key, 0)
    if requests["sites"]:
        called = requests["sites"] - requests["no_path"] - requests["external"]
        text = (
            f"HTTP requests with a literal path, called in the repository: "
            f"{_n(called)}, linked to a route: {_n(requests['linked'])}"
        )
        if requests["ambiguous"]:
            text += f", ambiguous: {_n(requests['ambiguous'])}"
        unlinked = called - requests["linked"] - requests["ambiguous"]
        if unlinked:
            text += f", no route found: {_n(unlinked)}"
        text += (
            f"; besides, {_n(requests['external'])} go to outside hosts and "
            f"{_n(requests['no_path'])} build their whole URL at run time."
        )
        lines.append(text)
    if missing:
        lines.append(
            "No contract reader: "
            + "; ".join(
                f"{protocol} in {', '.join(sorted(languages))}"
                for protocol, languages in sorted(missing.items())
            )
            + "."
        )
    return lines


def _system_lines(facts):
    """Services, contracts and entry points, and saying so when there are none."""
    lines = []
    components = facts["components"]
    if components:
        lines.append(
            "Components: "
            + "; ".join(
                f"{_n(c['n'])} {c['kind']} ({_names(c['names'], c['n'])})"
                for c in components
            )
            + ". Each name is a getBlastRadius subject as written; a bare "
            "service name (the part after a slash) takes all its units."
        )
    else:
        lines.append("Components: none declared by manifests or deploy files.")
    services = facts.get("deployed_services") or []
    if services:
        lines.append(
            "Deployed services, each a getBlastRadius subject that takes the "
            "service's package and every unit that deploys it: "
            + _names(services[:_SERVICES_LISTED], len(services))
            + "."
        )
    contracts = facts["contracts"]
    if contracts:
        lines.append(
            "Contracts: "
            + "; ".join(
                f"{c['kind']} {_n(c['n'])} ({_n(c['provided'])} with a provider, "
                f"{_n(c['used'])} with a client)"
                for c in contracts
            )
            + "."
        )
    present = {c["kind"] for c in contracts}
    absent = [
        k
        for k in CONTRACT_KINDS
        if k not in present and k not in ("DbColumn", "Datastore", "ErrorCode")
    ]
    if absent:
        lines.append(
            "None extracted: "
            + ", ".join(absent)
            + ". Links of those kinds between services are not in the graph."
        )
    lines.extend(_shared_lines(facts))
    e = facts["entry_points"]
    tests = facts["declarations"].get("Test", 0)
    lines.append(
        f"Entry points: API handlers {_n(e['api'])}, message consumers "
        f"{_n(e['consumers'])}, main functions {_n(e['main'])}, tests {_n(tests)}."
    )
    return lines


# Shared resources in the order the map names them: infrastructure first.
_SHARED_ORDER = ("Datastore", "MessageDestination", "ConfigKey")
_SERVICES_SHOWN = 8


def _shared_lines(facts):
    """The shared resources, each a getBlastRadius subject that reaches
    every place using it in one call."""
    shared = sorted(
        facts.get("shared", []),
        key=lambda row: (
            _SHARED_ORDER.index(row["kind"])
            if row["kind"] in _SHARED_ORDER
            else len(_SHARED_ORDER)
        ),
    )
    parts = []
    for row in shared:
        name = row["kind"]
        if name == "ConfigKey":
            name = "ConfigKey set by the deployment and read by code"
        parts.append(
            f"{name} {_n(row['n'])} ("
            + ", ".join(f"{t['name']} used by {_n(t['users'])}" for t in row["top"])
            + ")"
        )
    services = facts.get("named_services", [])
    if services:
        shown = [s["name"] for s in services[:_SERVICES_SHOWN]]
        parts.insert(
            sum(1 for row in shared if row["kind"] != "ConfigKey"),
            "deployed Service named by a client address ("
            + _names(shown, len(services))
            + ")",
        )
    if not parts:
        return []
    # The example is infrastructure when there is any: a datastore, then a
    # message destination, then a deployed service, then a key.
    tops = {row["kind"]: row["top"][0]["name"] for row in shared if row["top"]}
    example = (
        tops.get("Datastore")
        or tops.get("MessageDestination")
        or (services[0]["name"] if services else None)
        or tops.get("ConfigKey")
    )
    return [
        "Shared resources (a getBlastRadius subject that reaches every place "
        "using it, across files and services, in one call, instead of one "
        "call per file): "
        + "; ".join(parts)
        + "."
        + (f' Example: getBlastRadius(subject="{example}").' if example else "")
    ]


def guidance(*, query_tool=False):
    """Which tool answers which kind of question."""
    text = (
        "For what a change can reach, call getBlastRadius first: it walks "
        "callers transitively, across contracts, to the entry points that run "
        "the change, with chains and what the walk could not see. When the "
        "change is to something many places share (a datastore, a message "
        "destination, a configuration key, a deployed service), pass that "
        "as the subject: one call reaches every user; a file subject's answer "
        "names the shared resources it uses under shared_resources. getImpact, "
        "getContractImpact and getFileImpact list direct dependents and what "
        "each must do. describeSnapshot has the full coverage record."
    )
    if os.environ.get("DEEPTHOUGHT_PLAN_TOOLS") == "legacy":
        text += (
            "\n\nTo plan a change, open a plan (openPlan) and add one edit at a "
            "time (addPlanEdit); each answer says what the edit forces, what is "
            "still uncovered and what to do next. Go down the layers: first the "
            "contracts and services that change (routes, RPCs, topics, tables), "
            "then the files and components, then the declarations, closing each "
            "layer's open items before the next. Finish with reviewPlan."
        )
    else:
        text += (
            "\n\nTo plan a change of any size, refine a plan in rounds with "
            "editPlan: open it with the intent, add a first step at the level "
            "the change is thought about, read what it reaches, then add the "
            "preparations and consumer work that impact needs and decide the "
            "rest (change, covered by a step, or not_affected with a reason). "
            "checkPlan shows what is new since the last check; stop when the "
            "wider impact is covered, then checkPlan(report=true) lists the "
            "whole plan. The plan and its history are kept in the graph."
        )
    if query_tool:
        text += " queryGraph runs read-only Cypher; its description holds the schema."
    return text


def instructions(maps, *, query_tool=False, more=()):
    """The MCP server's instructions: the maps, then the guidance."""
    if not maps:
        return (
            "DeepThought answers questions from a code graph. No complete "
            "snapshot is stored yet.\n" + guidance(query_tool=query_tool)
        )
    head = (
        "DeepThought answers questions from the code graph of "
        + ("this repository" if len(maps) == 1 else f"{len(maps)} repositories")
        + ". Every tool takes the repository_id and snapshot_id below. "
        "What the graph holds:"
    )
    parts = [head] + [render(m) for m in maps]
    if more:
        parts.append("Other repositories with complete snapshots: " + ", ".join(more))
    parts.append(guidance(query_tool=query_tool))
    return "\n\n".join(parts)


async def graph_map(service, *, query_tool=False, max_repositories=3, timeout=30):
    """The instructions text for every repository the database holds."""
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        # Labels and types a snapshot has none of are expected here.
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            latest = await latest_snapshots(tx)
            maps = [
                await snapshot_facts(tx, row["repo_url"], row["snapshot_id"])
                for row in latest[:max_repositories]
            ]
            if service.workspace is not None and len(latest) == 1:
                # The working copy is the one repository's.
                (facts,) = maps
                facts["outside_graph"] = outside_graph(
                    service.workspace,
                    await analysed_paths(tx, facts["repo_url"], facts["snapshot_id"]),
                )
        finally:
            await tx.close()
    more = [row["repo_url"] for row in latest[max_repositories:]]
    return instructions(maps, query_tool=query_tool, more=more)
