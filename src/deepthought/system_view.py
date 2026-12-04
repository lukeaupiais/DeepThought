"""Views of a snapshot for people: the service map and the evidence behind it.

The agent tools answer one question at a time within a token budget. A person
looking at a system wants the whole picture at once, then the proof behind any
one line of it. This module reads both from the same graph the tools read:

- ``service_map`` returns every component of a snapshot (packages that build
  manifests declare, and the Compose services and Kubernetes units that deploy
  them) as boxes, and the component links between them as lines. Links of one
  kind between the same two components become one line that keeps the count
  of each evidence type, the rules that produced them and, for links through a
  contract, the contracts' names.
- ``line_evidence`` returns what stands behind one such line: each stored
  link with its rule, and for a contract link the code on both sides of each
  contract with its file and line.

Both are plain JSON in one versioned shape (``VIEW_FORMAT``), so any viewer
can draw them and a view can be saved and opened later without a database.
Nothing here is specific to a language, framework or repository: boxes and
lines come only from the generic Component nodes and component relationships
the analysis tools write.
"""

import hashlib

from .graph_queries import GraphQueryService, _text
from .storage.graph.encoding import decode_properties

VIEW_FORMAT = "deepthought.view/1"

# Component relationships drawn on the service map, with the words a line of
# each kind is read as (``from`` ... ``to``).
LINE_KINDS = {
    "REQUIRES": "depends on",
    "USES_CONTRACT_OF": "uses",
    "DEPLOYS": "deploys",
    "SELECTS": "routes to",
    "CONNECTS_TO": "connects to",
}
# Strongest first: a line drawn from several links shows its strongest.
EVIDENCE_ORDER = ("resolved", "pattern_matched", "name_matched")
# Contract roles: the side that provides a contract and the side that uses it.
PROVIDER_ROLES = ("HANDLES", "PUBLISHES", "WRITES")
CONSUMER_ROLES = ("REQUESTS", "CONSUMES", "READS")
DEPLOYMENT_KINDS = ("compose_service", "k8s_workload", "k8s_service")
# Code places listed per side of one contract; the totals are always given.
SITES_PER_SIDE = 50


def line_id(kind, source, target):
    """A stable id for the line of ``kind`` from ``source`` to ``target``."""
    digest = hashlib.sha256("\0".join((kind, source, target)).encode())
    return "line:" + digest.hexdigest()[:24]


def strongest(counts):
    for evidence in EVIDENCE_ORDER:
        if counts.get(evidence):
            return evidence
    return next(iter(sorted(counts)), "unknown")


def assemble_service_map(repo_url, snapshot_id, components, links, contracts):
    """Build the service-map view from rows already read.

    ``components``: Component node properties with a ``files`` count.
    ``links``: dicts with ``type``, ``source``, ``target`` (qualified names)
    and the stored relationship ``properties``.
    ``contracts``: contract qualified name -> {"name", "kind"}.
    """
    boxes = []
    known = set()
    for component in sorted(
        components,
        key=lambda c: (c.get("root") or "", c.get("kind") or "", c["qualified_name"]),
    ):
        name = component.get("display_name") or component.get("name")
        kind = component.get("kind") or "component"
        known.add(component["qualified_name"])
        boxes.append(
            {
                "id": component["qualified_name"],
                "name": name or component.get("root") or kind,
                "kind": kind,
                "group": "deployment" if kind in DEPLOYMENT_KINDS else "package",
                "root": component.get("root"),
                "manifest": component.get("manifest"),
                "files": component.get("files", 0),
            }
        )
    # Boxes of one name (the same service in several Compose files, say)
    # are told apart by the file that declares each.
    named = {}
    for box in boxes:
        named[(box["name"], box["kind"])] = named.get((box["name"], box["kind"]), 0) + 1
    for box in boxes:
        box["shared_name"] = named[(box["name"], box["kind"])] > 1
    lines = {}
    left_out = 0
    for link in links:
        kind, source, target = link["type"], link["source"], link["target"]
        if kind not in LINE_KINDS or source not in known or target not in known:
            left_out += 1
            continue
        properties = link["properties"]
        key = (kind, source, target)
        line = lines.get(key)
        if line is None:
            line = lines[key] = {
                "id": line_id(*key),
                "from": source,
                "to": target,
                "kind": kind,
                "reads_as": LINE_KINDS[kind],
                "links": 0,
                "evidence_counts": {},
                "rules": [],
                "contracts": [],
            }
        line["links"] += 1
        evidence = properties.get("evidence_type") or "unknown"
        line["evidence_counts"][evidence] = line["evidence_counts"].get(evidence, 0) + 1
        rule = properties.get("rule_id")
        if rule and rule not in line["rules"]:
            line["rules"].append(rule)
        contract = properties.get("contract")
        if contract:
            described = contracts.get(contract, {})
            line["contracts"].append(
                {
                    "id": contract,
                    "name": described.get("name") or contract.rsplit("::", 2)[0],
                    "kind": described.get("kind") or "contract",
                }
            )
    ordered = []
    for key in sorted(lines):
        line = lines[key]
        line["evidence_type"] = strongest(line["evidence_counts"])
        line["rules"].sort()
        line["contracts"].sort(key=lambda c: (c["kind"], c["name"], c["id"]))
        ordered.append(line)
    connected = {line["from"] for line in ordered} | {line["to"] for line in ordered}
    return {
        "format": VIEW_FORMAT,
        "level": "services",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "boxes": boxes,
        "lines": ordered,
        "summary": {
            "boxes": len(boxes),
            "lines": len(ordered),
            "links": sum(line["links"] for line in ordered),
            "unconnected_boxes": sum(1 for b in boxes if b["id"] not in connected),
            "links_left_out": left_out,
        },
        "complete": True,
        "reading": (
            "Boxes are the components build manifests and deploy files "
            "declare; lines are the stored links between them, one per kind "
            "and direction, drawn in the style of their strongest evidence. "
            "Code that no manifest or deploy file declares is not shown."
        ),
    }


class SystemViews:
    """Whole-snapshot reads for viewers, over the same driver the tools use."""

    def __init__(self, driver, database="neo4j", *, timeout=30):
        self.driver = driver
        self.database = _text(database, "database")
        self.timeout = timeout

    async def _rows(self, query, repo_url, snapshot_id, **parameters):
        """Every row of a read on one complete snapshot, rolled back after."""
        _text(repo_url, "repo_url")
        _text(snapshot_id, "snapshot_id")
        async with self.driver.session(
            database=self.database, default_access_mode="READ"
        ) as session:
            tx = await session.begin_transaction(timeout=self.timeout)
            try:
                await GraphQueryService._marker(tx, repo_url, snapshot_id)
                result = await tx.run(
                    query, repo_url=repo_url, snapshot_id=snapshot_id, **parameters
                )
                return [record.data() async for record in result]
            finally:
                await tx.rollback()

    async def repositories(self):
        """Each repository's latest complete snapshot, newest first."""
        async with self.driver.session(
            database=self.database, default_access_mode="READ"
        ) as session:
            tx = await session.begin_transaction(timeout=self.timeout)
            try:
                result = await tx.run(
                    "MATCH (s:AnalysisSnapshot {status:'complete'}) "
                    "WITH s ORDER BY s.completed_at DESC, s.snapshot_id "
                    "WITH s.repo_url AS repo_url, collect(s)[0] AS latest "
                    "RETURN repo_url, latest.snapshot_id AS snapshot_id, "
                    "toString(latest.completed_at) AS completed_at, "
                    "coalesce(latest.source_commits, []) AS commits "
                    "ORDER BY completed_at DESC, repo_url"
                )
                return [record.data() async for record in result]
            finally:
                await tx.rollback()

    async def service_map(self, repo_url, snapshot_id):
        components = await self._rows(
            "MATCH (c:Component {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "OPTIONAL MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[:PART_OF]->(c) "
            "RETURN properties(c) AS component, count(f) AS files",
            repo_url,
            snapshot_id,
        )
        links = await self._rows(
            "MATCH (a:Component {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[r]->(b:Component {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "WHERE type(r) IN $kinds "
            "RETURN type(r) AS type, a.qualified_name AS source, "
            "b.qualified_name AS target, properties(r) AS properties",
            repo_url,
            snapshot_id,
            kinds=sorted(LINE_KINDS),
        )
        named = sorted(
            {
                link["properties"]["contract"]
                for link in links
                if link["properties"].get("contract")
            }
        )
        contracts = {}
        if named:
            for row in await self._rows(
                "MATCH (k:Contract {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "WHERE k.qualified_name IN $names "
                "RETURN k.qualified_name AS id, "
                "coalesce(k.display_name, k.name) AS name, "
                "[l IN labels(k) WHERE NOT l IN ['Contract', $internal]] AS kinds",
                repo_url,
                snapshot_id,
                names=named,
                internal=_internal_label(),
            ):
                contracts[row["id"]] = {
                    "name": row["name"],
                    "kind": (sorted(row["kinds"]) or ["contract"])[0],
                }
        return assemble_service_map(
            repo_url,
            snapshot_id,
            [
                {**decode_properties(row["component"]), "files": row["files"]}
                for row in components
            ],
            [
                {
                    "type": link["type"],
                    "source": link["source"],
                    "target": link["target"],
                    "properties": decode_properties(link["properties"]),
                }
                for link in links
            ],
            contracts,
        )

    async def line_evidence(self, repo_url, snapshot_id, kind, source, target):
        """Every stored link behind one service-map line, with code places."""
        if kind not in LINE_KINDS:
            raise ValueError("kind must be one of " + ", ".join(sorted(LINE_KINDS)))
        _text(source, "from")
        _text(target, "to")
        rows = await self._rows(
            "MATCH (a:Component {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$source})-[r]->(b:Component {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id,qualified_name:$target}) "
            "WHERE type(r) = $kind "
            "RETURN properties(r) AS properties, a.manifest AS from_manifest, "
            "b.manifest AS to_manifest ORDER BY r._dt_edge_id",
            repo_url,
            snapshot_id,
            kind=kind,
            source=source,
            target=target,
        )
        links = []
        for row in rows:
            properties = decode_properties(row["properties"])
            entry = {
                "evidence_type": properties.pop("evidence_type", None),
                "rule_id": properties.pop("rule_id", None),
                "declared_in": row["from_manifest"],
                "details": properties,
            }
            contract = properties.get("contract")
            if contract:
                entry["contract"] = await self._contract_sites(
                    repo_url, snapshot_id, contract, source, target
                )
            links.append(entry)
        return {
            "format": VIEW_FORMAT,
            "level": "line-evidence",
            "repo_url": repo_url,
            "snapshot_id": snapshot_id,
            "line": {
                "id": line_id(kind, source, target),
                "kind": kind,
                "reads_as": LINE_KINDS[kind],
                "from": source,
                "to": target,
            },
            "links": links,
            "status": "succeeded" if links else "not_found",
        }

    async def _contract_sites(self, repo_url, snapshot_id, contract, user, provider):
        """The contract and its code on each side: the user's consumer code
        and the provider's provider code, each with file and line. A file
        counts on a side when it is part of that side's component and not
        of the other (one may enclose the other)."""
        described = await self._rows(
            "MATCH (k:Contract {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$contract}) RETURN coalesce(k.display_name, k.name) "
            "AS name, k.file_path AS file_path, k.line AS line, "
            "[l IN labels(k) WHERE NOT l IN ['Contract', $internal]] AS kinds",
            repo_url,
            snapshot_id,
            contract=contract,
            internal=_internal_label(),
        )
        sides = {}
        for side, component, other, roles in (
            ("uses", user, provider, CONSUMER_ROLES),
            ("provides", provider, user, PROVIDER_ROLES),
        ):
            places = await self._rows(
                "MATCH (code)-[r]->(k:Contract {repo_url:$repo_url,"
                "snapshot_id:$snapshot_id,qualified_name:$contract}) "
                "WHERE type(r) IN $roles AND code.repo_url = $repo_url "
                "AND code.snapshot_id = $snapshot_id "
                "WITH code, r, coalesce(code.file_path, code.path) AS path "
                "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id,"
                "path:path})-[:PART_OF]->(:Component {qualified_name:$component,"
                "repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "WHERE NOT (f)-[:PART_OF]->(:Component {qualified_name:$other,"
                "repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "RETURN DISTINCT type(r) AS role, path AS file_path, "
                "coalesce(r.line, code.start_line) AS line, "
                "coalesce(code.display_name, code.name) AS code, "
                "r.evidence_type AS evidence_type, r.rule_id AS rule_id "
                "ORDER BY file_path, line, code, role",
                repo_url,
                snapshot_id,
                contract=contract,
                roles=list(roles),
                component=component,
                other=other,
            )
            sides[side] = {
                "total": len(places),
                "places": places[:SITES_PER_SIDE],
                "complete": len(places) <= SITES_PER_SIDE,
            }
        found = described[0] if described else {}
        return {
            "id": contract,
            "name": found.get("name") or contract,
            "kind": (sorted(found.get("kinds") or []) or ["contract"])[0],
            "declared_at": {
                "file_path": found.get("file_path"),
                "line": found.get("line"),
            },
            **sides,
        }


def _internal_label():
    from .graph_queries import INTERNAL_LABEL

    return INTERNAL_LABEL
