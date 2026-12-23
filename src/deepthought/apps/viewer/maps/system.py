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

import asyncio
import copy
import hashlib
import re
from collections import OrderedDict

from deepthought.query.service import GraphQueryService, _text
from deepthought.storage.graph.encoding import decode_properties
from ..source import read_source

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


_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
_PORT = re.compile(r":(\d{1,5})$")


def wire_words(value):
    """How a configured address says it is reached, from the address alone:
    its URL scheme and port (``HTTP :8080``), its scheme, or its port
    (``port 4317``). None when it names neither. User names, passwords,
    hosts and paths are never repeated."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    scheme = None
    found = _SCHEME.match(text)
    if found:
        scheme = found.group(1).upper()
        text = text[found.end() :]
    text = text.split("/", 1)[0].split("?", 1)[0].rsplit("@", 1)[-1]
    port = _PORT.search(text)
    port = port.group(1) if port else None
    if scheme and port:
        return f"{scheme} :{port}"
    return scheme or (f"port {port}" if port else None)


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
                **(
                    {"dockerfile": component["dockerfile"]}
                    if component.get("dockerfile")
                    else {}
                ),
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
        wire = wire_words(properties.get("value"))
        if wire:
            line.setdefault("wire", [])
            if wire not in line["wire"]:
                line["wire"].append(wire)
        # The setting that holds the address: what a reader looks up to see
        # how the two are connected, when the address names no scheme or port.
        setting = properties.get("environment_variable")
        if isinstance(setting, str) and setting:
            line.setdefault("settings", [])
            if setting not in line["settings"]:
                line["settings"].append(setting)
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
        for key in ("wire", "settings"):
            if key in line:
                line[key].sort()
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


def parsed_declarations(rows):
    """The declarations a file is drawn with.

    A file can hold two layers of symbols: the declarations its syntax tree
    names, and the symbols a code indexer (SCIP) reports, marked analyzed_by scip, which repeat the
    same declarations (bound to them) and add locals, parameters and
    fields. Where the file has parsed declarations only those are drawn,
    so each declaration is one box; links of indexer symbols still land
    in the declaration whose lines hold them. A file only an indexer read
    keeps its indexer symbols.
    """
    parsed = [row for row in rows if not row.get("indexed")]
    kept = parsed or rows
    return [{k: v for k, v in row.items() if k != "indexed"} for row in kept]


class SystemViews:
    """Whole-snapshot reads for viewers, over the same driver the tools use."""

    def __init__(
        self,
        driver,
        database="neo4j",
        *,
        timeout=30,
        plans=None,
        merging=False,
        sources=None,
    ):
        self.driver = driver
        # Where each repository's source is read from (``--source``); the
        # key None is every repository's.
        self.sources = dict(sources or {})
        # Whether a person at this viewer may merge a graph plan's draft
        # (``deepthought-graph view --allow-merge``). Off: every read only.
        self.merging = bool(merging)
        self.database = _text(database, "database")
        self.timeout = timeout
        # The directory plans are read from (``changes.plan``), if one was given.
        self.plans_dir = plans
        self._checked = {}
        # Graph plans checked against the live snapshot (``_live_conformance``).
        self._conformed = {}
        # The watched workspace (``live.LiveWorkspace``), with ``view --live``.
        self.live = None
        # A graph plan's proposed code, as places and lines, per plan.
        self._planned = {}
        # What a graph plan's layer does to the flows
        # (``query.shape.compare``), per plan head.
        self._flow_marks = {}
        # Graph plans are replayed on one query service, which keeps their
        # sessions in memory between reads.
        self._plan_service = None
        # Inside views of a stored snapshot never change: the last few are
        # kept, since a large component can take a minute to read.
        self._inside_views = OrderedDict()
        # What changed between two snapshots, for the last few pairs.
        self._changes = OrderedDict()
        # The same for Lens impact walks, which take up to a minute there.
        self._impacts = OrderedDict()

    def plans(self):
        """The plans the viewer can draw."""
        from ..changes.plan import plan_files

        return plan_files(self.plans_dir)

    async def graph_plans(self, repo_url):
        """The plans kept in the graph for this repository (``plan_loop``),
        newest first. Read only."""
        from ..changes.plan import graph_plan_entry

        _text(repo_url, "repo_url")
        from deepthought.planning import layer as plan_layer

        rows = await plan_layer.plans(self._plans_service(), repo_url)
        return [graph_plan_entry(row) for row in rows]

    def _plans_service(self):
        if self._plan_service is None:
            self._plan_service = GraphQueryService(self.driver, self.database)
        return self._plan_service

    async def _graph_plan_in(self, repo_url, name):
        from ..changes.plan import graph_plan_id

        _text(repo_url, "repo_url")
        plan_id = graph_plan_id(name)
        entry = next(
            (p for p in await self.graph_plans(repo_url) if p["name"] == name), None
        )
        if plan_id is None or entry is None:
            raise ValueError("no such plan")
        return plan_id

    async def plan_history(self, repo_url, name):
        """A graph plan's commits on its draft, and what the draft changes
        from what a person last merged (``main``): steps added or removed and
        decisions changed. Read only."""
        from deepthought.planning import loop as plan_loop

        plan_id = await self._graph_plan_in(repo_url, name)
        service = self._plans_service()
        return {
            "plan": name,
            "commits": await plan_loop.log_plan(service, plan_id),
            "unmerged": await plan_loop.diff_plan(service, plan_id),
            "can_merge": self.merging,
        }

    async def merge_plan(self, repo_url, name, person):
        """A person accepts the draft: the plan's ``main`` moves to the
        draft's head, recorded with their name. Only when the viewer was
        started with merging allowed; agents never reach this."""
        from deepthought.planning import loop as plan_loop

        if not self.merging:
            raise PermissionError(
                "this viewer was started read only; start it with --allow-merge"
            )
        person = _text(person, "person").strip()
        if not person or len(person) > 100:
            raise ValueError("person must name who merges (at most 100 characters)")
        plan_id = await self._graph_plan_in(repo_url, name)
        merged = await plan_loop.merge_plan(self._plans_service(), plan_id, person)
        return {**merged, "plan": name}

    async def _graph_plan(self, repo_url, snapshot_id, name, plan_id):
        """A graph plan's places with the decision in force for each. The
        plan's steps are replayed in memory once per head commit; nothing is
        written."""
        from deepthought.planning import layer as pl
        from deepthought.planning import loop as plan_loop
        from ..changes.plan import (
            PLANNED_ROLES,
            graph_plan_places,
            graph_plan_summary,
            layer_places,
            overlay_places,
        )

        entry = next(
            (p for p in await self.graph_plans(repo_url) if p["name"] == name), None
        )
        if entry is None or entry["error"]:
            raise ValueError("no such plan")
        key = (repo_url, snapshot_id, name, entry["branch"], entry["head"])
        if key not in self._checked:
            service = self._plans_service()
            # A newer head means new commits: read the plan again.
            plan_loop._plans(service).pop(plan_id, None)
            export = await plan_loop.export_plan(service, plan_id, entry["branch"])
            places = graph_plan_places(export)
            await self._name_parts(repo_url, snapshot_id, places)
            summary = graph_plan_summary(name, export, places, snapshot_id)
            layer = export.get("layer") or {}
            if layer.get("nodes") or layer.get("decisions"):
                # The plan's layer holds what it changes: its changed, new
                # and deleted code, the places it decided must change, and
                # its decisions. The pictures draw those from the layer.
                await self._layer_files(repo_url, snapshot_id, layer)
                overlay = []
                planned, planned_lines = layer_places(layer)
                _place_new_code(planned, export.get("overlay") or ())
            else:
                overlay = await self._anchor_overlay(
                    repo_url, snapshot_id, export.get("overlay") or []
                )
                planned, planned_lines = overlay_places(overlay)
            summary["planned"] = {role: 0 for role in PLANNED_ROLES}
            for place in planned:
                if place["role"] in summary["planned"]:
                    summary["planned"][place["role"]] += 1
            report = {
                "title": export.get("intent"),
                "plan": plan_id,
                "branch": export.get("branch"),
                "snapshot": export.get("snapshot"),
                "steps": export.get("steps") or [],
                "overlay": overlay,
                "from_layer": not overlay and bool(planned),
                "layer": (
                    pl.layer_id(plan_id, entry["branch"])
                    if layer.get("nodes")
                    else None
                ),
                "summary": summary,
            }
            self._checked = {k: v for k, v in self._checked.items() if k[:3] != key[:3]}
            self._checked[key] = (report, None, places)
            self._planned[key[:3]] = (planned, planned_lines)
        return key

    async def _layer_files(self, repo_url, snapshot_id, layer):
        """Fill in the file and line of layer nodes and decision targets
        that do not carry them (tombstones, code a decision is about that
        the layer does not change) from the snapshot, by key."""
        nodes = {n["key"]: n for n in layer.get("nodes") or ()}
        keys = {k for k, n in nodes.items() if not n.get("file")}
        for d in layer.get("decisions") or ():
            keys |= {k for k in d.get("about") or () if k not in nodes}
        if not keys:
            return
        found = {
            row["key"]: row
            for row in await self._rows(
                "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})"
                " WHERE n.qualified_name IN $keys"
                " RETURN n.qualified_name AS key, n.name AS name,"
                " coalesce(n.file_path, n.path) AS file,"
                " coalesce(n.start_line, n.line) AS line",
                repo_url,
                snapshot_id,
                keys=sorted(keys),
            )
        }
        for key, row in found.items():
            node = nodes.get(key)
            if node is None:
                node = {"key": key, "role": None}
                layer.setdefault("nodes", []).append(node)
                nodes[key] = node
            for field in ("file", "line", "name"):
                if not node.get(field):
                    node[field] = row[field]

    async def _anchor_overlay(self, repo_url, snapshot_id, overlay):
        """Each proposed change with the file it is drawn at (``anchor``) and
        the part of the system holding it: the code it is about, or, for new
        code, the file or folder it goes in (the first file under a folder,
        or the file declaring a name). A link's resolved end gets its part
        the same way."""
        from .scope import home_component

        overlay = [dict(e) for e in overlay]
        wanted = {
            e["target"]
            for e in overlay
            if not (e.get("node") or {}).get("file") and e.get("target")
        }
        found = {}
        for target in sorted(wanted):
            folder = target.rstrip("/") + "/"
            rows = await self._rows(
                "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "WHERE f.file_path = $t OR f.file_path STARTS WITH $folder "
                "RETURN f.file_path AS file ORDER BY size(f.file_path), file "
                "LIMIT 1",
                repo_url,
                snapshot_id,
                t=target,
                folder=folder,
            ) or await self._rows(
                "MATCH (s:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "WHERE s.qualified_name = $t OR s.name = $t "
                "RETURN s.file_path AS file ORDER BY file LIMIT 1",
                repo_url,
                snapshot_id,
                t=target,
            )
            if rows and rows[0]["file"]:
                found[target] = rows[0]["file"]
        for entry in overlay:
            entry["anchor"] = (entry.get("node") or {}).get("file") or found.get(
                entry.get("target")
            )
        files = {e["anchor"] for e in overlay if e["anchor"]} | {
            link["resolved"]["file"]
            for e in overlay
            for link in e.get("links") or ()
            if isinstance(link.get("resolved"), dict) and link["resolved"].get("file")
        }
        homes = await self._homes(repo_url, snapshot_id, files)

        def part(file):
            home = home_component(homes.get(file, [])) if file else None
            return (home.get("display_name") or home.get("name")) if home else None

        for entry in overlay:
            entry["component_name"] = part(entry["anchor"])
            links = []
            for link in entry.get("links") or ():
                link = dict(link)
                if isinstance(link.get("resolved"), dict):
                    link["component_name"] = part(link["resolved"].get("file"))
                links.append(link)
            entry["links"] = links
        return overlay

    async def _name_parts(self, repo_url, snapshot_id, places):
        """Each place's part of the system (its file's component), by name,
        so a plan can be read part by part."""
        from .scope import home_component

        homes = await self._homes(
            repo_url, snapshot_id, {p["file"] for p in places if p["file"]}
        )
        for place in places:
            home = home_component(homes.get(place["file"], []))
            place["component"] = home["qualified_name"] if home else None
            place["component_name"] = (
                (home.get("display_name") or home.get("name")) if home else None
            )

    async def plan(self, repo_url, snapshot_id, name):
        """Plan ``name`` checked against the snapshot: the check's answer
        and the places it names. With a diff beside the plan, also the
        review of that change against the plan. Kept until a file changes.
        A ``graph:PLAN_ID`` name reads a plan kept in the graph instead."""
        from ..changes.plan import (
            PLAN_PLACES,
            graph_plan_id,
            plan_places,
            read_diff,
            read_plan,
            review_places,
        )

        _text(repo_url, "repo_url")
        _text(snapshot_id, "snapshot_id")
        plan_id = graph_plan_id(name)
        if plan_id is not None:
            key = await self._graph_plan(repo_url, snapshot_id, name, plan_id)
            report, _, places = self._checked[key]
            conformance = await self._live_conformance(key, plan_id)
            return {
                "format": VIEW_FORMAT,
                "level": "plan",
                "repo_url": repo_url,
                "snapshot_id": snapshot_id,
                "name": name,
                "report": report,
                "review": None,
                **({"conformance": conformance} if conformance else {}),
                "places": [
                    {k: v for k, v in p.items() if k != "endpoint"} for p in places
                ],
            }
        text = read_plan(self.plans_dir, name)
        diff = read_diff(self.plans_dir, name)
        checked_on, against = snapshot_id, None
        if diff is None:
            # On the live picture a plan is reviewed against the edits made
            # since the base, on every save (``live.py``).
            against = await self._live_edits(repo_url, snapshot_id)
            if against is not None:
                diff, checked_on = against.pop("diff"), against["snapshot_id"]
        key = (repo_url, snapshot_id, name, text, diff, checked_on)
        if key not in self._checked:
            service = GraphQueryService(self.driver, self.database)
            report = await service.check_plan(
                text, repo_url, snapshot_id=checked_on, max_sites=PLAN_PLACES
            )
            review = None
            places = plan_places(report)
            if diff is not None:
                review = await service.gate_plan(
                    text,
                    diff,
                    repo_url,
                    snapshot_id=checked_on,
                    max_items=PLAN_PLACES,
                    timeout=self.timeout,
                )
                places = review_places(report, review)
            # One check per plan and snapshot is kept.
            self._checked = {k: v for k, v in self._checked.items() if k[:3] != key[:3]}
            self._checked[key] = (report, review, places)
        report, review, places = self._checked[key]
        return {
            "format": VIEW_FORMAT,
            "level": "plan",
            "repo_url": repo_url,
            "snapshot_id": snapshot_id,
            "name": name,
            "report": report,
            "review": review,
            **({"reviewed_against": against} if against else {}),
            "places": [{k: v for k, v in p.items() if k != "endpoint"} for p in places],
        }

    async def _live_conformance(self, key, plan_id):
        """On the live picture, a graph plan checked against the working
        copy on every save: the code of the live snapshot compared with the
        snapshot the plan was made on (``plan_loop.conform_plan``): each
        proposed change done or missing, declarations added or removed that
        no step proposes, and each place the plan decided on. None off the
        live picture. Kept per plan head and live snapshot."""
        repo_url, snapshot_id, _, branch, _ = key
        live = self.live
        if live is None or live.repo_url != repo_url or live.snapshot_id != snapshot_id:
            return None
        report = self._checked[key][0]
        if not report.get("snapshot") or report["snapshot"] == snapshot_id:
            return None
        if key not in self._conformed:
            from deepthought.planning import loop as plan_loop

            out = await plan_loop.conform_plan(
                self._plans_service(), plan_id, snapshot_id, branch
            )
            # One check per plan is kept: the last save's.
            self._conformed = {
                k: v
                for k, v in self._conformed.items()
                if (k[0], k[2]) != (key[0], key[2])
            }
            self._conformed[key] = {
                **out,
                "reviewed_against": {
                    "plan_snapshot": report["snapshot"],
                    "snapshot_id": snapshot_id,
                },
            }
        return self._conformed[key]

    async def _live_edits(self, repo_url, snapshot_id):
        """When ``snapshot_id`` is the live snapshot of the watched workspace
        and its base is ready: the base (``ref``, ``commit``,
        ``snapshot_id``) and the working copy's edits since it as ``diff``.
        None otherwise, or when nothing was edited."""
        live = self.live
        if (
            live is None
            or live.repo_url != repo_url
            or live.snapshot_id != snapshot_id
            or live.base.get("state") != "ready"
            or not live.base.get("commit")
            or not live.base.get("snapshot_id")
        ):
            return None
        from deepthought.planning.edit_check import working_copy_diff

        base = dict(live.base)
        diff = await asyncio.to_thread(
            working_copy_diff, live.workspace, base=base["commit"]
        )
        if not diff.strip():
            return None
        return {
            "ref": base["ref"],
            "commit": base["commit"],
            "snapshot_id": base["snapshot_id"],
            "diff": diff,
        }

    async def _plan_marks(self, repo_url, snapshot_id, name):
        from ..changes.plan import graph_plan_id, plan_summary

        await self.plan(repo_url, snapshot_id, name)
        report, review, places = next(
            v
            for k, v in self._checked.items()
            if k[:3] == (repo_url, snapshot_id, name)
        )
        if graph_plan_id(name) is not None:
            planned, lines = self._planned.get((repo_url, snapshot_id, name), ([], []))
            from ..changes.plan import one_change_each

            if report.get("from_layer"):
                # The layer holds the places decided to change: draw those
                # from there, once. A place a step forces to change that
                # nobody decided yet is not in the layer, so it is drawn
                # from the plan's places.
                held = set()
                for p in planned:
                    if p.get("role") == "change" and p.get("file"):
                        held.add((p["file"], p.get("line")))
                        held.add((p["file"], _tail(p.get("name"))))
                places = [
                    p
                    for p in places
                    if p["role"] != "change"
                    or (p.get("file"), p.get("line")) not in held
                    and (p.get("file"), _tail(p.get("name"))) not in held
                ]
            return report["summary"], one_change_each(places, planned), lines
        return plan_summary(name, report, review), places, []

    async def _homes(self, repo_url, snapshot_id, files):
        """Each file's components, for files drawn outside a component."""
        homes = {}
        if not files:
            return homes
        for row in await self._rows(
            "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[:PART_OF]->(c:Component {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id}) WHERE f.file_path IN $files "
            "RETURN f.file_path AS file, properties(c) AS component",
            repo_url,
            snapshot_id,
            files=sorted(files),
        ):
            homes.setdefault(row["file"], []).append(
                decode_properties(row["component"])
            )
        return homes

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

    async def _read(self, repo_url, snapshot_id, reads):
        """``reads(read)`` over one complete snapshot, rolled back after;
        ``read`` is a ``query.shape.walk.Reader``."""
        from deepthought.query.shape.walk import snapshot_reader

        _text(repo_url, "repo_url")
        _text(snapshot_id, "snapshot_id")
        async with self.driver.session(
            database=self.database,
            default_access_mode="READ",
            notifications_min_severity="OFF",
        ) as session:
            tx = await session.begin_transaction(timeout=self.timeout)
            try:
                await GraphQueryService._marker(tx, repo_url, snapshot_id)
                return await reads(snapshot_reader(tx, repo_url, snapshot_id))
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

    async def service_map(self, repo_url, snapshot_id, plan=None):
        view = await self._service_map(repo_url, snapshot_id)
        if plan is None:
            return view
        from .scope import home_component

        summary, places, lines = await self._plan_marks(repo_url, snapshot_id, plan)
        homes = await self._homes(repo_url, snapshot_id, _plan_files(places, lines))
        from ..changes.plan import (
            new_part_id,
            plan_decisions,
            plan_notes,
            planned_boxes,
        )

        marks, placed = {}, []
        for place in places:
            home = home_component(homes.get(place.get("file"), []))
            key = (
                new_part_id(place["new_part"])
                if place.get("new_part")
                else home["qualified_name"]
                if home
                else "outside:none"
            )
            counts = marks.setdefault(key, {})
            counts[place["role"]] = counts.get(place["role"], 0) + 1
            placed.append((key, place))
        view["plan"] = summary
        view["marks"] = {key: marks[key] for key in sorted(marks)}
        view["planned_lines"] = _drawn_planned(lines, homes, {})
        view["plan_notes"] = plan_notes(placed)
        view["decisions"] = plan_decisions(placed)
        view["planned_boxes"] = planned_boxes(places, lines)
        return view

    async def _service_map(self, repo_url, snapshot_id):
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
        # The groups the repository declares above its parts (see
        # declared_areas): owners, namespaces, Compose profiles.
        groups = await self._rows(
            "MATCH (g:Area {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[:GROUPS]->(c:Component {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "RETURN g.grouped_by AS grouped_by, g.name AS name, "
            "g.declared_in AS declared_in, c.qualified_name AS component "
            "ORDER BY grouped_by, name, component",
            repo_url,
            snapshot_id,
        )
        service_map = assemble_service_map(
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
        service_map["groups"] = groups
        return service_map

    INSIDE_VIEWS_KEPT = 16

    async def inside(
        self,
        repo_url,
        snapshot_id,
        component,
        path=None,
        symbol=None,
        line=None,
        plan=None,
    ):
        """The inside view of one component (see ``maps.scope``); with
        ``line``, the stored links behind that line of it."""
        if plan is not None:
            # A plan file can change between reads, so its marks are not kept.
            return await self._inside(
                repo_url, snapshot_id, component, path, symbol, line, plan
            )
        key = (repo_url, snapshot_id, component, path, symbol, line)
        if key not in self._inside_views:
            view = await self._inside(
                repo_url, snapshot_id, component, path, symbol, line, None
            )
            self._inside_views[key] = view
            while len(self._inside_views) > self.INSIDE_VIEWS_KEPT:
                self._inside_views.popitem(last=False)
        self._inside_views.move_to_end(key)
        return copy.deepcopy(self._inside_views[key])

    async def _inside(self, repo_url, snapshot_id, component, path, symbol, line, plan):
        from .architecture import contract_ends
        from .scope import CODE_LINKS, assemble_inside

        _text(component, "component")
        found = await self._rows(
            "MATCH (c:Component {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$component}) "
            "OPTIONAL MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[:PART_OF]->(c) "
            "RETURN properties(c) AS component, collect(f.file_path) AS files",
            repo_url,
            snapshot_id,
            component=component,
        )
        if not found:
            raise ValueError("no such component in this snapshot")
        properties = decode_properties(found[0]["component"])
        files = [f for f in found[0]["files"] if f]
        root = properties.get("root") or ""
        scope_path = path if path is not None else root
        is_file = scope_path in set(files)
        if symbol is not None and not is_file:
            raise ValueError("symbol needs the path of its file")
        scoped = (
            [scope_path]
            if is_file
            else [f for f in files if not scope_path or f.startswith(scope_path + "/")]
        )
        declarations = []
        if is_file:
            declarations = await self._rows(
                "MATCH (s:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
                "file_path:$file}) "
                "OPTIONAL MATCH (p:Symbol {repo_url:$repo_url,"
                "snapshot_id:$snapshot_id,file_path:$file})-[:CONTAINS]->(s) "
                "WITH s, collect(p.qualified_name)[0] AS parent "
                "RETURN s.qualified_name AS id, "
                "coalesce(s.display_name, s.name) AS name, s.kind AS kind, "
                "s.start_line AS line, parent, "
                "'scip' IN coalesce(s.analyzed_by, []) AS indexed",
                repo_url,
                snapshot_id,
                file=scope_path,
            )
            declarations = parsed_declarations(declarations)
        # Every link is counted per file pair in the query above a file,
        # where boxes are files and folders; a file in view, or the links
        # behind one line, need each link with its declarations.
        detailed = is_file or line is not None
        entries = _shown_files(scoped, scope_path, detailed)
        code_links = await self._code_links(
            repo_url, snapshot_id, entries, sorted(CODE_LINKS), detailed
        )
        contract_links = await self._contract_links(
            repo_url, snapshot_id, entries, detailed
        )
        summary, marks, planned_lines = None, [], []
        if plan is not None:
            summary, marks, planned_lines = await self._plan_marks(
                repo_url, snapshot_id, plan
            )
        own = set(files)
        others = {
            link[side]["file"]
            for link in code_links
            for side in ("source", "target")
            if link[side]["file"] not in own
        } | {f for f in _plan_files(marks, planned_lines) if f not in own}
        memberships = await self._homes(repo_url, snapshot_id, others)
        service_map, role_rows = await self._architecture_inputs(repo_url, snapshot_id)
        ends = contract_ends(service_map, role_rows, component)
        view = assemble_inside(
            repo_url,
            snapshot_id,
            properties,
            files,
            path=path,
            symbol=symbol,
            declarations=declarations,
            code_links=code_links,
            contract_links=contract_links,
            memberships=memberships,
            keep_links_of=line,
            marks=marks,
            planned_lines=planned_lines,
            ends=ends,
        )
        if summary is not None and line is None:
            view["plan"] = summary
        _mark_tests(view, files)
        return view

    async def flows(self, repo_url, snapshot_id, component, plan=None):
        """The flows of one component, step by step (``flows.flow``); with
        ``plan``, each step and flow in the plan's colour."""
        from deepthought.query.shape.steps import component_rows
        from ..flows.flow import assemble_flows

        _text(component, "component")
        found = await self._rows(
            "MATCH (c:Component {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$component}) "
            "OPTIONAL MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[:PART_OF]->(c) "
            "RETURN properties(c) AS component, collect(f.file_path) AS files",
            repo_url,
            snapshot_id,
            component=component,
        )
        if not found:
            raise ValueError("no such component in this snapshot")
        properties = decode_properties(found[0]["component"])
        files = sorted(f for f in found[0]["files"] if f)
        rows = await self._read(
            repo_url, snapshot_id, lambda read: component_rows(read, files)
        )
        places = changes = None
        if plan is not None:
            _, places, _ = await self._plan_marks(repo_url, snapshot_id, plan)
            changes = await self._flow_changes(repo_url, snapshot_id, plan)
        view = assemble_flows(
            repo_url,
            snapshot_id,
            {
                "id": component,
                "name": properties.get("display_name") or properties.get("name"),
            },
            rows,
            places,
            changes,
        )
        # Name the part that answers each request or message, so a flow
        # leads on into the flow on the other side.
        answers = [
            step["to"]
            for flow in view["flows"]
            for step in flow["steps"]
            if isinstance(step.get("to"), dict)
        ]
        homes = await self._homes(
            repo_url, snapshot_id, {a["file"] for a in answers if a.get("file")}
        )
        from ..flows.lens import _component

        for answer in answers:
            answer["component"] = _component(homes, answer.get("file"))
        return view

    async def _flow_changes(self, repo_url, snapshot_id, name):
        """The flows a graph plan's layer changes, marked
        (``planning.layer_checks.flow_changes``); None for a plan without
        a layer. Read once per plan head."""
        key = next(
            (k for k in self._checked if k[:3] == (repo_url, snapshot_id, name)),
            None,
        )
        layer = key and self._checked[key][0].get("layer")
        if not layer:
            return None
        if key not in self._flow_marks:
            from deepthought.planning.layer_checks import flow_changes

            found = await flow_changes(self._plans_service(), layer)
            self._flow_marks = {
                k: v for k, v in self._flow_marks.items() if k[:3] != key[:3]
            }
            self._flow_marks[key] = found["flows"]
        return self._flow_marks[key]

    async def changes(self, repo_url, snapshot_id, base_snapshot_id):
        """What changed from ``base_snapshot_id`` to ``snapshot_id``
        (``changes.diff``), as marks keyed by the ids views give boxes, and
        the links between parts that were added, removed or changed.
        Kept: two snapshots never change. On the live snapshot, files saved
        since it was indexed are read alone and marked at once
        (``changes.quick``); the view lists them as ``read_since``, and its
        links follow with the re-index."""
        from ..changes.diff import read_changes, with_lines

        _text(base_snapshot_id, "base_snapshot_id")
        live = self.live
        saved, version = {}, None
        if live is not None and live.repo_url == repo_url:
            if live.snapshot_id == snapshot_id:
                saved, version = live.reads(), live.read_version
        key = (repo_url, snapshot_id, base_snapshot_id, version if saved else None)
        if key not in self._changes:
            view = await read_changes(
                self._rows, repo_url, snapshot_id, base_snapshot_id, saved=saved
            )
            self._changes[key] = with_lines(
                view,
                await self._service_map(repo_url, base_snapshot_id),
                await self._service_map(repo_url, snapshot_id),
            )
            while len(self._changes) > 8:
                self._changes.popitem(last=False)
        return self._changes[key]

    async def source(self, repo_url, snapshot_id, path, first=None, last=None):
        """The text of a file of the snapshot (``source.read_source``)."""
        _text(path, "path")
        found = await self._rows(
            "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "WHERE f.path = $path OR f.file_path = $path "
            "RETURN f.file_sha256 AS sha LIMIT 1",
            repo_url,
            snapshot_id,
            path=path,
        )
        if not found:
            raise ValueError(f"{path} is not a file of this snapshot")
        root = self.sources.get(repo_url, self.sources.get(None))
        return read_source(root, path, found[0]["sha"], first, last)

    async def source_links(self, repo_url, snapshot_id, path):
        """What each line of a file links to, for chips beside the code:
        ``{"path", "links": [{"line", "relation", "name", "kind", ...}]}``.
        A contract link (a request, a handled route, a table read, a topic
        published) names the contract and its kind; a call names the
        declaration it reaches, with its file and line. Column-level links
        are left to the Lens: the table already has a chip on that line."""
        from ..flows.lens import FLOW_RELATIONS

        _text(path, "path")
        contracts = await self._rows(
            "MATCH (s:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "file_path:$path})-[r]->(k:Contract {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id}) "
            "WHERE r.line IS NOT NULL AND NOT type(r) ENDS WITH '_COLUMN' "
            "RETURN DISTINCT r.line AS line, type(r) AS relation, "
            "k.qualified_name AS id, coalesce(k.display_name, k.name) AS name, "
            "[l IN labels(k) WHERE NOT l IN ['Contract', $internal]][0] AS kind",
            repo_url,
            snapshot_id,
            path=path,
            internal=_internal_label(),
        )
        calls = await self._rows(
            "MATCH (s:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "file_path:$path})-[r]->(o:Symbol {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id}) "
            "WHERE type(r) IN $relations AND r.line IS NOT NULL "
            "AND NOT (o.file_path = $path AND o.start_line <= r.line "
            "AND coalesce(o.end_line, o.start_line) >= r.line) "
            "RETURN DISTINCT r.line AS line, type(r) AS relation, "
            "o.qualified_name AS id, coalesce(o.display_name, o.name) AS name, "
            "o.kind AS kind, o.file_path AS file, o.start_line AS target_line",
            repo_url,
            snapshot_id,
            path=path,
            relations=list(FLOW_RELATIONS),
        )
        links = [row | {"contract": True} for row in contracts] + [
            row | {"contract": False} for row in calls
        ]
        links.sort(
            key=lambda row: (row["line"], not row["contract"], row["name"] or "")
        )
        return {"path": path, "links": links}

    async def search(self, repo_url, snapshot_id, text, limit=40):
        """Everything in a snapshot whose name holds ``text``, for the
        go-to-anything box: services, contracts (routes, topics, tables,
        columns, settings: any contract kind), files and declarations.
        ``{"text", "results": [{"kind", "group", "name", "id", ...}]}``.
        Each result says how many declarations use it and carries what
        opens it: a component, a file and line, or a contract with the
        first line of code that uses it (its picture is drawn from there).
        Results come in that order of kinds; within a kind, exact names come
        first, then names starting with the text, then the rest."""
        _text(text, "text")
        needle = text.strip().lower()
        if not needle:
            return {"text": text, "results": []}
        each = max(limit, 10)
        scope = "{repo_url:$repo_url,snapshot_id:$snapshot_id}"
        services = await self._rows(
            f"MATCH (c:Component {scope}) "
            "WHERE toLower(c.name) CONTAINS $needle "
            f"OPTIONAL MATCH (f:File {scope})-[:PART_OF]->(c) "
            "RETURN c.qualified_name AS id, c.name AS name, c.kind AS kind, "
            "count(f) AS uses ORDER BY size(c.name) LIMIT $each",
            repo_url,
            snapshot_id,
            needle=needle,
            each=each,
        )
        contracts = await self._rows(
            f"MATCH (k:Contract {scope}) "
            "WITH k, coalesce(k.display_name, k.name) AS name "
            "WHERE toLower(name) CONTAINS $needle "
            "OPTIONAL MATCH (s:Symbol)-[r]-(k) "
            "WITH k, name, count(DISTINCT s) AS uses, "
            "collect(CASE WHEN r.line IS NOT NULL AND s.file_path "
            "IS NOT NULL THEN [s.file_path, r.line] END) AS places "
            "RETURN k.qualified_name AS id, name, "
            "[l IN labels(k) WHERE NOT l IN ['Contract', $internal]][0] AS kind, "
            "uses, places ORDER BY size(name) LIMIT $each",
            repo_url,
            snapshot_id,
            needle=needle,
            each=each,
            internal=_internal_label(),
        )
        files = await self._rows(
            f"MATCH (f:File {scope}) "
            "WITH f, coalesce(f.file_path, f.path) AS path "
            "WHERE toLower(path) CONTAINS $needle "
            "RETURN path AS id, path AS name, path AS file "
            "ORDER BY size(path) LIMIT $each",
            repo_url,
            snapshot_id,
            needle=needle,
            each=each,
        )
        symbols = await self._rows(
            f"MATCH (s:Symbol {scope}) "
            "WITH s, coalesce(s.display_name, s.name) AS name "
            "WHERE s.file_path IS NOT NULL AND s.start_line IS NOT NULL "
            "AND toLower(name) CONTAINS $needle "
            f"OPTIONAL MATCH (u:Symbol {scope})-[r]->(s) "
            "WHERE type(r) IN $relations "
            "RETURN s.qualified_name AS id, name, s.kind AS kind, "
            "s.file_path AS file, s.start_line AS line, "
            "count(DISTINCT u) AS uses ORDER BY size(name) LIMIT $each",
            repo_url,
            snapshot_id,
            needle=needle,
            each=each,
            relations=list(_flow_relations()),
        )
        results = (
            [row | {"group": "service"} for row in services]
            + [_first_place(row) | {"group": "contract"} for row in contracts]
            + [row | {"group": "file", "kind": "file", "uses": None} for row in files]
            + [row | {"group": "code"} for row in _one_per_place(symbols)]
        )
        order = {"service": 0, "contract": 1, "file": 2, "code": 3}

        def rank(row):
            name = (row["name"] or "").lower()
            last = name.rsplit("/", 1)[-1]
            closeness = (
                0
                if needle in (name, last)
                else 1
                if name.startswith(needle) or last.startswith(needle)
                else 2
            )
            return (order[row["group"]], closeness, len(name), name)

        results.sort(key=rank)
        return {"text": text, "results": results[:limit]}

    async def locate(self, repo_url, snapshot_id, path, line=None):
        """Where a file, and the declaration at a line of it, sit in the
        inside view: the component it is drawn in, the file, and the
        top-level declaration holding the line (the box to select)."""
        from .scope import home_component

        _text(path, "path")
        rows = await self._rows(
            "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "file_path:$path})-[:PART_OF]->(c:Component {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id}) RETURN properties(c) AS component",
            repo_url,
            snapshot_id,
            path=path,
        )
        home = home_component([decode_properties(r["component"]) for r in rows])
        if home is None:
            raise ValueError(f"{path} is not part of any component in this snapshot")
        box = None
        if line is not None:
            found = await self._rows(
                "MATCH (s:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
                "file_path:$path}) "
                "WHERE s.start_line <= $line AND coalesce(s.end_line, s.start_line) >= $line "
                "AND NOT EXISTS { MATCH (:Symbol {repo_url:$repo_url,"
                "snapshot_id:$snapshot_id,file_path:$path})-[:CONTAINS]->(s) } "
                "RETURN s.qualified_name AS id "
                "ORDER BY 'scip' IN coalesce(s.analyzed_by, []), "
                "s.start_line DESC, s.qualified_name LIMIT 1",
                repo_url,
                snapshot_id,
                path=path,
                line=line,
            )
            box = found[0]["id"] if found else None
        return {"component": home["qualified_name"], "path": path, "box": box}

    # The nodes of a list of files: their declarations and the files
    # themselves, each found through its index.
    # ``$files`` holds {path, shown}: the file read, and the file its links
    # are reported from (a file standing for the box it is drawn in, so
    # links are counted per box rather than per file).
    _FILE_NODES = (
        "UNWIND $files AS entry "
        "WITH entry.path AS path, entry.shown AS shown "
        "CALL (path) { "
        "MATCH (a:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
        "file_path:path}) RETURN a "
        "UNION "
        "MATCH (a:File {repo_url:$repo_url,snapshot_id:$snapshot_id,path:path}) "
        "RETURN a } "
    )
    _ENDPOINT = (
        "{{id: {n}.qualified_name, file: {n}.file_path, "
        "name: coalesce({n}.display_name, {n}.name), "
        "line: coalesce({n}.start_line, {n}.line), kind: {n}.kind, "
        "is_file: {n}:File}}"
    )

    async def _code_links(self, repo_url, snapshot_id, files, kinds, detailed):
        """Code links with at least one end in ``files``: each link with its
        ends, or with ``detailed`` false, one row per file pair, kind,
        evidence type and rule with its ``count``."""
        inside = {entry["path"] for entry in files}
        rows = []
        for arrow, near, far in (
            ("-[r]->", "source", "target"),
            ("<-[r]-", "target", "source"),
        ):
            match = (
                self._FILE_NODES + f"MATCH (a){arrow}(b:GraphNode) "
                "WHERE type(r) IN $kinds AND NOT b:Contract "
                "AND b.file_path IS NOT NULL AND b.repo_url = $repo_url "
                "AND b.snapshot_id = $snapshot_id "
            )
            if detailed:
                query = match + (
                    "RETURN type(r) AS type, properties(r) AS properties, "
                    f"{self._ENDPOINT.format(n='a')} AS near, "
                    f"{self._ENDPOINT.format(n='b')} AS far"
                )
            else:
                query = match + (
                    "RETURN type(r) AS type, shown AS near_file, "
                    "coalesce($shown_of[b.file_path], b.file_path) AS far_file, "
                    "r.evidence_type AS evidence_type, "
                    "r.rule_id AS rule_id, count(*) AS count"
                )
            for row in await self._rows(
                query,
                repo_url,
                snapshot_id,
                files=files,
                kinds=kinds,
                shown_of={e["path"]: e["shown"] for e in files},
            ):
                if detailed:
                    near_end, far_end = row["near"], row["far"]
                    properties = decode_properties(row["properties"])
                    count = 1
                else:
                    near_end = {"id": None, "file": row["near_file"], "is_file": False}
                    far_end = {"id": None, "file": row["far_file"], "is_file": False}
                    properties = {
                        "evidence_type": row["evidence_type"],
                        "rule_id": row["rule_id"],
                    }
                    count = row["count"]
                # A link with both ends in view is read once, going out.
                if near == "target" and far_end["file"] in inside:
                    continue
                rows.append(
                    {
                        "type": row["type"],
                        "properties": properties,
                        near: near_end,
                        far: far_end,
                        "count": count,
                    }
                )
        return rows

    async def _contract_links(self, repo_url, snapshot_id, files, detailed):
        """Links from code in ``files`` to contracts, each one or counted
        per file, contract, kind, evidence type and rule."""
        contract = (
            "{id: k.qualified_name, name: coalesce(k.display_name, k.name), "
            "kind: [l IN labels(k) WHERE NOT l IN ['Contract', $internal]][0], "
            "owner: CASE WHEN t IS NULL THEN null ELSE {id: t.qualified_name, "
            "name: coalesce(t.display_name, t.name), "
            "kind: [l IN labels(t) WHERE NOT l IN ['Contract', $internal]][0]} "
            "END} AS contract"
        )
        match = (
            self._FILE_NODES + "MATCH (a)-[r]->(k:Contract) "
            "WHERE k.repo_url = $repo_url AND k.snapshot_id = $snapshot_id "
            "OPTIONAL MATCH (t:Contract {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id})-[:HAS_COLUMN]->(k) "
            "WITH shown, a, r, k, collect(t)[0] AS t "
        )
        if detailed:
            query = match + (
                "RETURN type(r) AS type, properties(r) AS properties, "
                f"{self._ENDPOINT.format(n='a')} AS source, " + contract
            )
        else:
            query = match + (
                "RETURN type(r) AS type, shown AS file, "
                "r.evidence_type AS evidence_type, r.rule_id AS rule_id, "
                f"{contract}, count(*) AS count"
            )
        rows = []
        for row in await self._rows(
            query, repo_url, snapshot_id, files=files, internal=_internal_label()
        ):
            if detailed:
                rows.append(
                    row
                    | {"properties": decode_properties(row["properties"]), "count": 1}
                )
            else:
                rows.append(
                    {
                        "type": row["type"],
                        "properties": {
                            "evidence_type": row["evidence_type"],
                            "rule_id": row["rule_id"],
                        },
                        "source": {"id": None, "file": row["file"], "is_file": False},
                        "contract": row["contract"],
                        "count": row["count"],
                    }
                )
        return rows

    async def _lens_here(self, repo_url, snapshot_id, path, line):
        """The innermost declaration at ``path:line``."""
        _text(path, "path")
        if type(line) is not int or line < 1:
            raise ValueError("line must be a positive integer")
        found = await self._rows(
            "MATCH (s:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "file_path:$path}) "
            "WHERE s.start_line <= $line AND coalesce(s.end_line, s.start_line) >= $line "
            "RETURN s.qualified_name AS id, coalesce(s.display_name, s.name) AS name, "
            "s.kind AS kind, s.file_path AS file, s.start_line AS line, "
            "s.end_line AS end_line "
            # A parsed declaration wins over a code indexer's symbol at the
            # same line: the indexer repeats declarations and adds locals,
            # and the links are stored on the parsed one.
            "ORDER BY 'scip' IN coalesce(s.analyzed_by, []), "
            "s.start_line DESC, coalesce(s.end_line, s.start_line), "
            "s.qualified_name LIMIT 1",
            repo_url,
            snapshot_id,
            path=path,
            line=line,
        )
        if not found:
            raise ValueError(f"no declaration at {path}:{line} in this snapshot")
        return found[0]

    async def _architecture_inputs(self, repo_url, snapshot_id):
        """The service map and each component's contract roles, read once
        per snapshot (a stored snapshot never changes)."""
        from .architecture import ROLE_TYPES
        from .scope import home_component

        key = (repo_url, snapshot_id)
        kept = getattr(self, "_architecture", None)
        if kept is None:
            kept = self._architecture = OrderedDict()
        if key not in kept:
            service_map = await self._service_map(repo_url, snapshot_id)
            rows = await self._rows(
                "MATCH (a:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})"
                "-[r]->(k:Contract {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "WHERE type(r) IN $roles AND NOT a:Contract AND a.file_path IS NOT NULL "
                "RETURN DISTINCT a.file_path AS file, type(r) AS relation, "
                "k.qualified_name AS contract, "
                "[l IN labels(k) WHERE NOT l IN ['Contract', $internal]][0] AS kind",
                repo_url,
                snapshot_id,
                roles=list(ROLE_TYPES),
                internal=_internal_label(),
            )
            homes = await self._homes(repo_url, snapshot_id, {r["file"] for r in rows})
            role_rows = []
            for row in rows:
                home = home_component(homes.get(row["file"], []))
                if home is not None:
                    role_rows.append({**row, "component": home["qualified_name"]})
            kept[key] = (service_map, role_rows)
            while len(kept) > 4:
                kept.popitem(last=False)
        kept.move_to_end(key)
        return kept[key]

    async def architecture(
        self, repo_url, snapshot_id, area=None, plan=None, group_by=None
    ):
        """The drawn architecture (see ``maps.architecture``): the system's
        areas, or the boxes of one area. With ``plan``, the places it names
        counted by role on the drawn box each falls in."""
        from .architecture import assemble_architecture

        service_map, role_rows = await self._architecture_inputs(repo_url, snapshot_id)
        view = assemble_architecture(
            repo_url, snapshot_id, service_map, role_rows, area=area, group_by=group_by
        )
        if plan is None:
            return view
        from .scope import home_component

        summary, places, lines = await self._plan_marks(repo_url, snapshot_id, plan)
        homes = await self._homes(repo_url, snapshot_id, _plan_files(places, lines))
        drawn_of = {}
        for box in view["boxes"]:
            for member in box.get("members") or [box["id"]]:
                drawn_of.setdefault(member, box["id"])
        from ..changes.plan import (
            new_part_id,
            plan_decisions,
            plan_notes,
            planned_boxes,
        )

        marks, placed = {}, []
        for place in places:
            home = home_component(homes.get(place.get("file"), []))
            key = (
                new_part_id(place["new_part"])
                if place.get("new_part")
                else drawn_of.get(home["qualified_name"])
                if home
                else None
            )
            counts = marks.setdefault(key or "outside:none", {})
            counts[place["role"]] = counts.get(place["role"], 0) + 1
            placed.append((key, place))
        view["plan"] = summary
        view["marks"] = {key: marks[key] for key in sorted(marks)}
        view["planned_lines"] = _drawn_planned(lines, homes, drawn_of)
        view["plan_notes"] = plan_notes(placed)
        view["decisions"] = plan_decisions(placed)
        view["planned_boxes"] = planned_boxes(places, lines)
        return view

    async def open_at(self, repo_url, snapshot_id, path, line, group_by=None):
        """The view the code at ``path:line`` opens (see
        ``maps.architecture.choose_opening``)."""
        from .architecture import area_of, choose_opening, library_ids, toward_box
        from .scope import home_component

        _text(path, "path")
        if type(line) is not int or line < 1:
            raise ValueError("line must be a positive integer")
        rows = await self._rows(
            "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "file_path:$path})-[:PART_OF]->(c:Component {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id}) RETURN properties(c) AS component",
            repo_url,
            snapshot_id,
            path=path,
        )
        home = home_component([decode_properties(r["component"]) for r in rows])
        home_id = home["qualified_name"] if home else None
        try:
            here = await self._lens_here(repo_url, snapshot_id, path, line)
        except ValueError:
            here = None
        links = []
        if here is not None and line != here.get("line"):
            found = await self._rows(
                "MATCH (s:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
                "qualified_name:$id})-[r]->(t:GraphNode) WHERE r.line = $line "
                "RETURN type(r) AS type, t.qualified_name AS target, "
                "coalesce(t.display_name, t.name) AS target_name, t.file_path AS file, "
                "CASE WHEN t:Contract THEN [l IN labels(t) WHERE NOT l IN "
                "['Contract', $internal]][0] ELSE null END AS target_kind",
                repo_url,
                snapshot_id,
                id=here["id"],
                line=line,
                internal=_internal_label(),
            )
            homes = await self._homes(
                repo_url, snapshot_id, {r["file"] for r in found if r["file"]}
            )
            for row in found:
                other = home_component(homes.get(row["file"], []))
                links.append(
                    {
                        **row,
                        "target_component": other["qualified_name"] if other else None,
                    }
                )
        drawn = area = None
        if home_id is not None:
            service_map, role_rows = await self._architecture_inputs(
                repo_url, snapshot_id
            )
            drawn, area = area_of(service_map, role_rows, home_id, group_by)
        answer = choose_opening(here, line, links, home_id, drawn, area)
        if home_id is not None and answer.get("level") == "area":
            called = answer.get("toward")
            answer["toward"] = toward_box(
                service_map, role_rows, answer.get("contract"), called, drawn
            )
            if (
                called
                and not answer.get("contract")
                and answer["toward"] in library_ids(service_map, role_rows)
            ):
                # A library is built into the code calling it: the call
                # stays in that code.
                answer.update(
                    level="code",
                    toward=None,
                    reason="this line calls a library built into this part of the system",
                )
            elif answer.get("contract") and answer["toward"] is None:
                # Served by the same box (or by nothing drawn): the request
                # does not leave the component, so the code is the picture.
                answer.update(
                    level="code",
                    reason=answer["reason"]
                    + ", which is served in this same part or nowhere in this repository",
                )
        return {"format": VIEW_FORMAT, "level_for": f"{path}:{line}", **answer}

    async def lens(self, repo_url, snapshot_id, path, line):
        """The Lens for the code at ``path:line`` (see ``flows.lens``):
        flow and coupling. Its impact is a separate, slower read
        (``lens_impact``)."""
        from ..flows.lens import FLOW_RELATIONS, assemble_lens

        here = await self._lens_here(repo_url, snapshot_id, path, line)
        scope = (
            "MATCH (h:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$id}) "
            "MATCH (h)-[:CONTAINS*0..3]->(s:Symbol) "
            "WITH collect(DISTINCT s) AS scope "
        )
        flow = (
            "UNWIND scope AS s "
            "MATCH (s)ARROW(o:Symbol) "
            "WHERE type(r) IN $relations AND NOT o IN scope "
            "RETURN type(r) AS type, properties(r) AS properties, "
            "{id: o.qualified_name, name: coalesce(o.display_name, o.name), "
            "kind: o.kind, file: o.file_path, line: o.start_line} AS other "
            "LIMIT 2000"
        )
        callers = await self._rows(
            scope + flow.replace("ARROW", "<-[r]-"),
            repo_url,
            snapshot_id,
            id=here["id"],
            relations=list(FLOW_RELATIONS),
        )
        callees = await self._rows(
            scope + flow.replace("ARROW", "-[r]->"),
            repo_url,
            snapshot_id,
            id=here["id"],
            relations=list(FLOW_RELATIONS),
        )
        members = await self._rows(
            scope + "RETURN size(scope) - 1 AS members",
            repo_url,
            snapshot_id,
            id=here["id"],
        )
        # Fields of this code whose values travel elsewhere (copied into
        # other fields, mapped to columns, or the same wire field): each can
        # be followed as a field path.
        fields = await self._rows(
            scope + "UNWIND scope AS s "
            "MATCH (s) WHERE s:Field "
            "OPTIONAL MATCH (s)-[r:COPIES_FIELD|MAPS_COLUMN|SAME_FIELD]-() "
            "WITH s, count(r) AS links WHERE links > 0 "
            "RETURN s.qualified_name AS id, coalesce(s.display_name, s.name) AS name, "
            "coalesce(s.start_line, s.line) AS line, links "
            "ORDER BY links DESC, name LIMIT 12",
            repo_url,
            snapshot_id,
            id=here["id"],
        )
        contracts = await self._rows(
            scope + "UNWIND scope AS s "
            "MATCH (s)-[r]->(k:Contract {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "OPTIONAL MATCH (t:Contract {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id})-[:HAS_COLUMN]->(k) "
            "WITH scope, r, k, coalesce(collect(t)[0], k) AS owner "
            "OPTIONAL MATCH (owner)-[:HAS_COLUMN*0..1]->(c:Contract) "
            "WITH scope, r, k, owner, collect(DISTINCT c) AS parts "
            "UNWIND parts AS part "
            "OPTIONAL MATCH (o:GraphNode)-[r2]->(part) "
            "WHERE NOT o:Contract AND o.file_path IS NOT NULL AND NOT o IN scope "
            "RETURN type(r) AS type, "
            "{id: owner.qualified_name, name: coalesce(owner.display_name, owner.name), "
            "kind: [l IN labels(owner) WHERE NOT l IN ['Contract', $internal]][0]} "
            "AS contract, CASE WHEN o IS NULL THEN null ELSE "
            "{id: o.qualified_name, name: coalesce(o.display_name, o.name), "
            "kind: o.kind, file: o.file_path, line: coalesce(o.start_line, o.line), "
            "relation: type(r2), evidence_type: r2.evidence_type, "
            "via: CASE WHEN part = owner THEN null ELSE "
            "coalesce(part.display_name, part.name) END} END AS other "
            "LIMIT 5000",
            repo_url,
            snapshot_id,
            id=here["id"],
            internal=_internal_label(),
        )
        files = {here["file"]}
        files |= {row["other"]["file"] for row in callers + callees}
        files |= {row["other"]["file"] for row in contracts if row["other"]}
        homes = await self._homes(repo_url, snapshot_id, {f for f in files if f})
        return assemble_lens(
            repo_url,
            snapshot_id,
            here,
            homes=homes,
            callers=[
                r | {"properties": decode_properties(r["properties"])} for r in callers
            ],
            callees=[
                r | {"properties": decode_properties(r["properties"])} for r in callees
            ],
            contracts=contracts,
            members=members[0]["members"] if members else 0,
            fields=fields,
        )

    async def lens_impact(self, repo_url, snapshot_id, path, line):
        """What depends on the declaration at ``path:line``, up to the entry
        points that run it: ``blast_radius`` cut to what the Lens shows."""
        from deepthought.query.blast_radius import blast_radius
        from ..flows.lens import lens_impact

        here = await self._lens_here(repo_url, snapshot_id, path, line)
        key = (repo_url, snapshot_id, here["id"])
        if key in self._impacts:
            self._impacts.move_to_end(key)
            return copy.deepcopy(self._impacts[key])
        radius = await blast_radius(
            GraphQueryService(self.driver, self.database),
            here["id"],
            repo_url,
            snapshot_id=snapshot_id,
            view="entry_points",
            max_entries=36,
            max_groups=12,
            timeout=self.timeout,
        )
        answer = lens_impact(repo_url, snapshot_id, here, radius)
        self._impacts[key] = answer
        while len(self._impacts) > self.INSIDE_VIEWS_KEPT:
            self._impacts.popitem(last=False)
        return copy.deepcopy(answer)

    async def request_path(self, repo_url, snapshot_id, path, line):
        """The request path from the declaration at ``path:line`` (see
        ``flows.lens.assemble_request_path``): what it requests, publishes
        and writes, itself or through code it calls in its own component,
        followed into the code that answers each request, depth first."""
        from ..flows.lens import (
            PATH_ANSWERED_BY,
            PATH_CALL_DEPTH,
            PATH_ENDS,
            PATH_HOPS,
            PATH_LEGS,
            assemble_request_path,
            path_box,
            path_legs,
        )
        from .scope import home_component

        here = await self._lens_here(repo_url, snapshot_id, path, line)
        homes = await self._homes(repo_url, snapshot_id, {here["file"]})
        relations = "|".join(sorted(set(PATH_ANSWERED_BY) | set(PATH_ENDS)))
        answers = "|".join(sorted(set(PATH_ANSWERED_BY.values())))
        walk = (
            "MATCH (h:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$id}) "
            "MATCH (h)-[:CONTAINS*0..3]->(s0:Symbol) "
            "MATCH p=(s0)-[:CALLS|DISPATCHES_TO|REFERENCES_FUNCTION*0.."
            f"{PATH_CALL_DEPTH}]->(s:Symbol) "
            "WHERE all(n IN nodes(p) WHERE n.file_path STARTS WITH $root) "
            "WITH s, min(length(p)) AS depth, "
            "min([x IN relationships(p) | coalesce(x.line, 0)]) AS calls "
            f"MATCH (s)-[r:{relations}]->(k:Contract "
            "{repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "OPTIONAL MATCH (t:Contract {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id})-[:HAS_COLUMN]->(k) "
            "WITH s, depth, calls, r, k, collect(t)[0] AS t "
            "WITH s, depth, calls, r, coalesce(t, k) AS owner "
            f"OPTIONAL MATCH (o:Symbol)-[r2:{answers}]->(owner) "
            "WHERE $answered[type(r)] = type(r2) "
            "RETURN depth, calls + [coalesce(r.line, s.start_line, 0)] AS calls, "
            "s.file_path AS file, s.start_line AS line, "
            "type(r) AS type, "
            "{id: owner.qualified_name, name: coalesce(owner.display_name, "
            "owner.name), kind: [l IN labels(owner) WHERE NOT l IN "
            "['Contract', $internal]][0]} AS contract, "
            "CASE WHEN o IS NULL THEN null ELSE {id: o.qualified_name, "
            "name: coalesce(o.display_name, o.name), kind: o.kind, "
            "file: o.file_path, line: o.start_line} END AS handler "
            "LIMIT 2000"
        )
        legs = []
        left_out = 0
        seen = {here["id"]}

        def root_of(file):
            home = home_component(homes.get(file, []))
            return (home or {}).get("root") or ""

        async def follow(code, box, hop):
            nonlocal left_out
            root = root_of(code["file"])
            rows = await self._rows(
                walk,
                repo_url,
                snapshot_id,
                id=code["id"],
                root=f"{root}/" if root else "",
                answered=PATH_ANSWERED_BY,
                internal=_internal_label(),
            )
            found = path_legs(rows)
            handler_files = {
                h["file"] for leg in found for h in leg["handlers"] if h.get("file")
            }
            homes.update(
                await self._homes(repo_url, snapshot_id, handler_files - set(homes))
            )
            for leg in found:
                if len(legs) >= PATH_LEGS:
                    left_out += 1
                    continue
                handler = next(
                    (h for h in leg["handlers"] if h["id"] not in seen), None
                )
                step = {
                    "number": len(legs) + 1,
                    "relation": leg["relation"],
                    "contract": leg["contract"],
                    "from": box,
                    "at": {"file": leg["from_file"], "line": leg["from_line"]},
                    "handlers": len(leg["handlers"]),
                    "handler": handler,
                    "followed": False,
                }
                if leg["relation"] in PATH_ENDS or not leg["handlers"]:
                    step["to"] = {
                        "id": leg["contract"]["id"],
                        "name": leg["contract"]["name"],
                        "kind": leg["contract"]["kind"],
                        "contract": True,
                    }
                    legs.append(step)
                    continue
                target = handler or leg["handlers"][0]
                step["to"] = path_box(homes, target.get("file"))
                step["followed"] = False
                legs.append(step)
                if handler and hop + 1 < PATH_HOPS:
                    seen.add(handler["id"])
                    before = len(legs)
                    await follow(handler, step["to"], hop + 1)
                    step["followed"] = len(legs) > before

        start = path_box(homes, here["file"])
        await follow(here, start, 0)
        drawn = await self._drawn_boxes(repo_url, snapshot_id)
        for leg in legs:
            leg["from"] = drawn(leg["from"])
            leg["to"] = drawn(leg["to"])
        return assemble_request_path(
            repo_url, snapshot_id, here, drawn(start), legs, left_out
        )

    async def _drawn_boxes(self, repo_url, snapshot_id):
        """A function naming a component box as the drawn views do: the box
        a component is drawn as (a deploy unit folded into the package it
        runs) and its short name. Contract boxes are kept as they are."""
        from .architecture import runnable, short_name

        service_map, role_rows = await self._architecture_inputs(repo_url, snapshot_id)
        boxes, fold, _ = runnable(service_map, role_rows)

        def drawn(box):
            if box.get("contract"):
                return box
            box_id = fold.get(box["id"], box["id"])
            found = boxes.get(box_id)
            if found is None:
                return box
            return {"id": box_id, "name": short_name(found), "kind": found.get("kind")}

        return drawn

    async def journey(self, repo_url, snapshot_id, subject):
        """The journey of one datum (see ``flows.journey``): the code that
        writes it, where it is kept, and each hop its value takes from
        there, from the graph's walk of what depends on it."""
        from deepthought.query.blast_radius import blast_radius
        from ..flows.journey import WRITES, assemble_journey
        from ..flows.lens import path_box

        _text(subject, "subject")
        found = await self._rows(
            "MATCH (d {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$id}) "
            "OPTIONAL MATCH (f:File)-[r:DECLARES]->(d) "
            "WITH d, collect({file: f.file_path, line: r.line})[0] AS declared "
            "RETURN {id: d.qualified_name, "
            "name: coalesce(d.display_name, d.name), "
            "kind: [l IN labels(d) WHERE NOT l IN "
            "['GraphNode', 'Symbol', 'Contract', $internal]][0], "
            "file: coalesce(declared.file, d.file_path), "
            "line: coalesce(declared.line, d.start_line, d.line)} AS subject",
            repo_url,
            snapshot_id,
            id=subject,
            internal=_internal_label(),
        )
        if not found:
            raise ValueError("no such field, column or contract in this snapshot")
        datum = found[0]["subject"]
        writers = await self._rows(
            "MATCH (d {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$id}) "
            "MATCH (c)-[r]->(d) WHERE type(r) IN $writes "
            "AND c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
            "AND c.file_path IS NOT NULL "
            "RETURN type(r) AS type, r.line AS at, r.evidence_type AS evidence_type, "
            "{id: c.qualified_name, name: coalesce(c.display_name, c.name), "
            "kind: c.kind, file: c.file_path, line: c.start_line} AS code",
            repo_url,
            snapshot_id,
            id=subject,
            writes=list(WRITES),
        )
        held = await self._rows(
            "MATCH (d {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$id}) "
            "OPTIONAL MATCH (t:DbTable)-[:HAS_COLUMN]->(d) "
            "WITH coalesce(t, d) AS t "
            "MATCH (c:Component {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[:HOSTS_TABLE]->(t) "
            "RETURN {id: c.qualified_name, name: c.name, kind: c.kind} AS host "
            "ORDER BY host.id",
            repo_url,
            snapshot_id,
            id=subject,
        )
        fills = await self._rows(
            "MATCH (s {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$id}) "
            "MATCH (h {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[m:MAPS_COLUMN]->(d) WHERE m.scan_file IS NOT NULL "
            "AND (d = s OR (s)-[:HAS_COLUMN]->(d)) "
            "RETURN coalesce(h.display_name, h.name) + '.' + m.field AS name, "
            "h.file_path AS file, m.line AS line, m.scan_file AS scan_file, "
            "m.scan_line AS scan_line ORDER BY name, scan_file, scan_line",
            repo_url,
            snapshot_id,
            id=subject,
        )
        trace = {}
        answer = await blast_radius(
            GraphQueryService(self.driver, self.database),
            subject,
            repo_url,
            snapshot_id=snapshot_id,
            view="entry_points",
            max_entries=0,
            failure=False,
            timeout=self.timeout,
            trace=trace,
        )
        nodes = trace.get("nodes") or {}
        files = {n.get("file") for n in nodes.values() if n.get("file")}
        files |= {w["code"]["file"] for w in writers} | {datum.get("file")} - {None}
        homes = await self._homes(repo_url, snapshot_id, files)
        drawn = await self._drawn_boxes(repo_url, snapshot_id)

        def part_of(file):
            if not file:
                return None
            box = path_box(homes, file)
            return None if box.get("kind") == "file" else drawn(box)

        walk = (answer.get("completeness") or {}).get("walk")
        return assemble_journey(
            repo_url,
            snapshot_id,
            datum,
            writers,
            nodes,
            trace.get("parent") or {},
            part_of,
            complete=walk is None or walk.startswith("complete"),
            host=drawn(held[0]["host"]) if held else None,
            fills=fills,
        )

    async def contract_uses(self, repo_url, snapshot_id):
        """Every stored link from code to a contract, and the components of
        the files those links start in: ``(links, homes)``."""
        links = await self._rows(
            "MATCH (a:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})"
            "-[r]->(k:Contract {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "WHERE NOT a:Contract AND a.file_path IS NOT NULL "
            "OPTIONAL MATCH (t:Contract {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id})-[:HAS_COLUMN]->(k) "
            "WITH a, r, k, collect(t)[0] AS t "
            "RETURN type(r) AS type, properties(r) AS properties, "
            "{id: a.qualified_name, file: a.file_path, "
            "name: coalesce(a.display_name, a.name), "
            "line: coalesce(a.start_line, a.line), kind: a.kind} AS source, "
            "{id: k.qualified_name, name: coalesce(k.display_name, k.name), "
            "file: k.file_path, line: k.line, "
            "kind: [l IN labels(k) WHERE NOT l IN ['Contract', $internal]][0], "
            "owner: CASE WHEN t IS NULL THEN null ELSE {id: t.qualified_name, "
            "name: coalesce(t.display_name, t.name), "
            "kind: [l IN labels(t) WHERE NOT l IN ['Contract', $internal]][0]} "
            "END} AS contract",
            repo_url,
            snapshot_id,
            internal=_internal_label(),
        )
        homes = await self._homes(
            repo_url, snapshot_id, {link["source"]["file"] for link in links}
        )
        return (
            [{**x, "properties": decode_properties(x["properties"])} for x in links],
            homes,
        )

    async def data_map(self, repo_url, snapshot_id, line=None):
        """The data-flow view (see ``maps.data``); with ``line``, the stored
        links behind that line of it."""
        from .data import assemble_data_map

        links, homes = await self.contract_uses(repo_url, snapshot_id)
        return assemble_data_map(
            repo_url, snapshot_id, links, homes, keep_links_of=line
        )

    _PLACE = (
        "{id: d.qualified_name, name: coalesce(d.display_name, d.name), "
        "kind: CASE WHEN d:Field THEN 'field' ELSE 'column' END, "
        "file: coalesce(d.file_path, t.file_path, t.path), "
        "line: coalesce(d.start_line, d.line, t.line)}"
    )

    async def field_path(self, repo_url, snapshot_id, start, line=None, plan=None):
        """The path of one field or column (see ``maps.field``); with
        ``line``, the stored links behind that line of it. With ``plan``,
        the plan's decisions sit on the fields, columns and parts drawn."""
        view = await self._field_path(repo_url, snapshot_id, start, line)
        if plan is None or line is not None:
            return view
        from ..changes.plan import plan_decisions, plan_notes
        from .scope import home_component

        summary, places, _ = await self._plan_marks(repo_url, snapshot_id, plan)
        drawn = {box["id"] for box in view["boxes"]}
        homes = await self._homes(
            repo_url, snapshot_id, {p["file"] for p in places if p.get("file")}
        )
        marks, placed = {}, []
        for place in places:
            # The field or column itself, else the part its code is in.
            key = place.get("id") if place.get("id") in drawn else None
            if key is None:
                home = home_component(homes.get(place.get("file"), []))
                if home and home["qualified_name"] in drawn:
                    key = home["qualified_name"]
            if key is None:
                continue
            counts = marks.setdefault(key, {})
            counts[place["role"]] = counts.get(place["role"], 0) + 1
            placed.append((key, place))
        view["plan"] = summary
        view["marks"] = {key: marks[key] for key in sorted(marks)}
        view["plan_notes"] = plan_notes(placed)
        view["decisions"] = plan_decisions(placed)
        return view

    async def _field_path(self, repo_url, snapshot_id, start, line=None):
        from .field import MAX_PLACES, MAX_STEPS, assemble_field_path

        _text(start, "field")
        found = await self._rows(
            "MATCH (d {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:$start}) WHERE d:Field OR d:DbColumn "
            "OPTIONAL MATCH (t:DbTable)-[:HAS_COLUMN]->(d) "
            "WITH d, collect(t)[0] AS t RETURN " + self._PLACE + " AS place",
            repo_url,
            snapshot_id,
            start=start,
        )
        if not found:
            raise ValueError("no such field or column in this snapshot")
        places = {start: {**found[0]["place"], "step": 0}}
        hops, seen_hops = [], set()
        frontier = [start]
        for step in range(1, MAX_STEPS + 1):
            if not frontier or len(places) >= MAX_PLACES:
                break
            rows = await self._rows(
                "UNWIND $ids AS id "
                "MATCH (s {repo_url:$repo_url,snapshot_id:$snapshot_id,"
                "qualified_name:id}) "
                "CALL (s) { "
                "MATCH (s)-[r:COPIES_FIELD]->(d:Field) "
                "RETURN d, r, 'COPIES' AS kind, true AS out "
                "UNION MATCH (d:Field)-[r:COPIES_FIELD]->(s) "
                "RETURN d, r, 'COPIES' AS kind, false AS out "
                "UNION MATCH (o)-[:CONTAINS]->(s:Field) "
                "MATCH (o)-[r:MAPS_COLUMN]->(d:DbColumn) "
                "WHERE s.name = o.name + '.' + r.field "
                "RETURN d, r, 'STORED_AS' AS kind, true AS out "
                "UNION MATCH (o)-[r:MAPS_COLUMN]->(s:DbColumn) "
                "MATCH (o)-[:CONTAINS]->(d:Field) WHERE d.name = o.name + '.' + r.field "
                "RETURN d, r, 'STORED_AS' AS kind, false AS out "
                "UNION MATCH (o:Symbol)-[:CONTAINS]->(s:Field) "
                "MATCH (o)-[:GENERATED_FROM]->(:ProtoMessage)-[:HAS_FIELD]->"
                "(p:ProtoField)<-[r:GENERATED_FROM]-(d:Field) "
                "WHERE s.name = o.name + '.' + p.go_name AND d <> s "
                "RETURN d, r, 'SAME_FIELD' AS kind, true AS out "
                "UNION MATCH (d:Field)<-[:CONTAINS]-(o:Symbol)-[:GENERATED_FROM]->"
                "(:ProtoMessage)-[:HAS_FIELD]->(p:ProtoField)<-[r:GENERATED_FROM]-(s) "
                "WHERE d.name = o.name + '.' + p.go_name AND d <> s "
                "RETURN d, r, 'SAME_FIELD' AS kind, false AS out } "
                "WITH s, d, r, kind, out "
                "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
                "OPTIONAL MATCH (t:DbTable)-[:HAS_COLUMN]->(d) "
                "WITH s, d, r, kind, out, collect(t)[0] AS t "
                "RETURN s.qualified_name AS here, kind, out, "
                + self._PLACE
                + " AS place, r.evidence_type AS evidence_type, "
                "r.rule_id AS rule_id, coalesce(r.line, r.start_line) AS at, "
                "r.file_path AS file",
                repo_url,
                snapshot_id,
                ids=frontier,
            )
            found_now = []
            for row in sorted(
                rows,
                key=lambda r: (r["here"], r["kind"], r["place"]["id"], r["at"] or 0),
            ):
                there = row["place"]["id"]
                ends = (row["here"], there) if row["out"] else (there, row["here"])
                key = (row["kind"], *ends, row["at"], row["file"])
                if key not in seen_hops:
                    seen_hops.add(key)
                    hops.append(
                        {
                            "from": ends[0],
                            "to": ends[1],
                            "kind": row["kind"],
                            "evidence_type": row["evidence_type"],
                            "rule_id": row["rule_id"],
                            "at": row["at"],
                            "file": row["file"],
                        }
                    )
                if there not in places and len(places) < MAX_PLACES:
                    places[there] = {**row["place"], "step": step}
                    found_now.append(there)
            frontier = found_now
        sites = await self._rows(
            "UNWIND $ids AS id "
            "MATCH (d {repo_url:$repo_url,snapshot_id:$snapshot_id,qualified_name:id}) "
            "MATCH (c)-[r:READS_FIELD|WRITES_FIELD|READS_COLUMN|WRITES_COLUMN]->(d) "
            "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
            "RETURN id AS place, type(r) AS type, r.evidence_type AS evidence_type, "
            "r.rule_id AS rule_id, r.line AS at, "
            "{id: c.qualified_name, name: coalesce(c.display_name, c.name), "
            "file: coalesce(c.file_path, c.path), "
            "line: coalesce(c.start_line, c.line), kind: c.kind} AS code",
            repo_url,
            snapshot_id,
            ids=sorted(places),
        )
        homes = await self._homes(
            repo_url,
            snapshot_id,
            {p["file"] for p in places.values() if p.get("file")}
            | {x["code"]["file"] for x in sites if x["code"].get("file")},
        )
        return assemble_field_path(
            repo_url,
            snapshot_id,
            start,
            places,
            hops,
            sites,
            homes,
            keep_links_of=line,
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


def _tail(name):
    """The last part of a dotted or slashed name."""
    return (name or "").replace("/", ".").split(".")[-1]


def _place_new_code(planned, overlay):
    """Give new code from a plan's layer the line it goes at (``at``): the
    line its add step names in the file, else the line of the declaration
    it goes into. The layer keeps only the file; a flow draws the new code
    as a step inside the declaration at that line."""
    where = {}
    for entry in overlay:
        if entry.get("op") != "add" or not entry.get("name"):
            continue
        node = entry.get("node") or {}
        path, _, line = (entry.get("target") or "").rpartition(":")
        if line.isdigit() and path == node.get("file", path):
            where[entry["name"]] = (path, int(line))
        elif node.get("file") and node.get("line"):
            where[entry["name"]] = (node["file"], node["line"])
    for place in planned:
        found = where.get(place.get("name"))
        if place.get("role") == "added" and found and found[0] == place.get("file"):
            place["at"] = found[1]


def _mark_tests(view, files):
    """Mark the boxes inside a component that hold only test files, so a
    picture of how the code runs can leave them out (``test``)."""
    from deepthought.core.source_roles import source_roles

    for box in view.get("boxes", ()):
        target = (box.get("open") or {}).get("path")
        if box.get("group") != "inside" or not target:
            continue
        held = [f for f in files if f == target or f.startswith(target + "/")]
        box["test"] = bool(held) and all("test" in source_roles(f) for f in held)


def _first_place(row):
    """A contract result with the first line of code that uses it."""
    places = sorted(tuple(p) for p in row.pop("places", None) or [])
    file, line = places[0] if places else (None, None)
    return row | {"file": file, "line": line}


def _one_per_place(symbols):
    """One result per declaration: the indexers can each store a symbol for
    the same name at the same place. Keeps the one with the most uses, then
    the one with a declared kind. Module symbols are left to the file."""
    best = {}
    for row in symbols:
        if row["kind"] in ("File", "Module"):
            continue
        key = (row["name"], row["file"], row["line"])
        held = best.get(key)
        score = (row["uses"] or 0, row["kind"] not in (None, "Symbol"))
        if held is None or score > held[0]:
            best[key] = (score, row)
    return [row for _, row in best.values()]


def _flow_relations():
    from ..flows.lens import FLOW_RELATIONS

    return FLOW_RELATIONS


def _internal_label():
    from deepthought.query.service import INTERNAL_LABEL

    return INTERNAL_LABEL


def _shown_files(files, scope_path, detailed):
    """Each file of an inside view with the file its links are reported
    from. Above a single file, boxes are the folders and files right under
    the scope, so every file stands in for the first file of its box and
    the database counts links per box instead of per file."""
    if detailed:
        return [{"path": f, "shown": f} for f in files]
    first = {}
    entries = []
    for f in files:
        rest = f[len(scope_path) + 1 :] if scope_path else f
        head = rest.split("/", 1)[0]
        entries.append({"path": f, "shown": first.setdefault(head, f)})
    return entries


def _plan_files(places, lines):
    """The files a plan's places and proposed links are drawn at."""
    return {p["file"] for p in places if p.get("file")} | {
        end["file"]
        for line in lines
        for end in (line["from"], line["to"])
        if end.get("file")
    }


def _drawn_planned(lines, homes, drawn_of):
    """A plan's proposed links between the boxes drawn: one line per pair,
    direction, link type and whether it is added or taken away. Links within
    one box are not drawn."""
    from .scope import home_component

    from ..changes.plan import new_part_id

    def box(end):
        if end.get("new_part"):
            return new_part_id(end["new_part"])
        home = home_component(homes.get(end["file"], []))
        if not home:
            return None
        return drawn_of.get(home["qualified_name"], home["qualified_name"])

    out = {}
    for line in lines:
        a, b = box(line["from"]), box(line["to"])
        if not a or not b or a == b:
            continue
        key = (a, b, line["type"], line["removes"])
        drawn = out.setdefault(
            key,
            {
                "from": a,
                "to": b,
                "type": line["type"],
                "removes": line["removes"],
                "new_from": line["new_from"],
                "new_to": line["new_to"],
                "steps": [],
            },
        )
        if line.get("step") and line["step"] not in drawn["steps"]:
            drawn["steps"].append(line["step"])
    return [out[k] for k in sorted(out, key=lambda k: (k[0], k[1], k[2] or "", k[3]))]
