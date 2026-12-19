"""Check a proposed change plan against a stored snapshot.

A plan is a list of typed edits to things the graph holds: declarations,
files and contracts. It is checked against one complete snapshot and never
written into it, so the snapshot stays the truth and the plan is what would
change on top of it.

For each edit that breaks its users (``change_signature``, ``remove``,
``rename``, ``move``), the places that must change with it are its direct
dependents over the same relations ``get_impact`` follows: callers, users of
its types and fields, subtypes, the clients and readers of a changed
contract and the providers that serve it; and, for a removed handler, the
clients of a route or RPC that nothing else serves. A place is **covered**
when another edit of the plan changes it (the place itself, or a declaration
or file that holds it); otherwise it is in the plan's **scope gap**. The
first place of the gap, by strongest evidence and then by file and line, is
the plan's first unplanned break.

Every edit except ``add`` also gets its retest scope from ``blast_radius``:
the dependents it can reach, the entry points by role, and what the walk
could not see. The verdict never reads as "nothing missing" when something
was not checked: ``gaps`` (the scope gap is not empty), ``not_fully_checked``
(no gap was found, but calls naming the changed declarations were not linked
or a limit cut a walk), ``no_known_gaps``, or ``invalid_plan`` (an edit names
nothing in the snapshot).
"""

from __future__ import annotations

import asyncio
import re
import json

from ..query.blast_radius import _CONTRACT_KINDS, _NODE, _rows, _seeds, blast_radius

# Edits whose users must change with them; ``change_behaviour`` only needs
# its users re-tested, and ``add`` creates something nothing uses yet.
# ``replace`` is an intent: every user of the target moves to its
# ``replacement``, then the target goes. ``deprecate`` keeps the target, and its users are to move
# later: they are listed, not forced.
BREAKING = ("change_signature", "remove", "rename", "move", "replace")
OPS = BREAKING + ("change_behaviour", "deprecate", "add")
# Edits that may name the parts of their target that change; a move or a
# replace takes the whole target with it.
PART_OPS = ("change_signature", "remove", "rename", "change_behaviour", "deprecate")
_EVIDENCE = ("resolved", "pattern_matched", "name_matched")
_EVIDENCE_WORDS = {
    "resolved": "linked by a compiler or indexer",
    "pattern_matched": "matched by a pattern",
    "name_matched": "matched by name only",
}
# Re-test walks run at once, at most this many.
_WALKS = 8
# From a dependent to what it depends on (as ``get_impact`` follows them).
_USES = (
    "CALLS|INHERITS_FROM|IMPLEMENTS|DISPATCHES_TO|USES_FIXTURE|USES_DEPENDENCY"
    "|REQUESTS|CONSUMES|READS|REFERENCES_TABLE|CARRIES|READS_COLUMN|USES_TYPE"
    "|REFERENCES_FUNCTION|READS_FIELD|WRITES_FIELD|READS_VALUE|WRITES_VALUE"
    "|USES_PACKAGE|GENERATED_FROM"
)
# What serves a contract: a changed contract changes its providers too.
_PROVIDES = "HANDLES|PUBLISHES|WRITES|WRITES_COLUMN|MAPS_TO|DECLARES"
_DEPENDENT = (
    "d {.qualified_name, .name, .kind, file: coalesce(d.file_path, d.path), "
    ".start_line, file_node: d:File, contract: d:Contract, "
    "contract_kind: [l IN labels(d) WHERE l IN $contract_kinds][0]}"
)
_EDGE = (
    "type(r) AS type, r.line AS line, r.evidence_type AS evidence, r.rule_id AS rule"
)
_DIRECT = (
    "UNWIND $ids AS id MATCH (t) WHERE elementId(t) = id "
    "CALL { WITH t "
    "MATCH (d)-[r:" + _USES + "]->(t) RETURN d, " + _EDGE + ", null AS via "
    "UNION WITH t "
    "MATCH (d)-[r:" + _PROVIDES + "]->(t:Contract) "
    "RETURN d, " + _EDGE + ", null AS via "
    "UNION WITH t "
    # A removed handler takes its route or RPC with it, unless something
    # else the plan keeps also serves it.
    "MATCH (t)-[:HANDLES]->(c:Contract)<-[r:REQUESTS]-(d) "
    "WHERE $removes AND NOT EXISTS { MATCH (o)-[:HANDLES]->(c) "
    "WHERE NOT elementId(o) IN $ids } "
    "RETURN d, " + _EDGE + ", c.name AS via "
    "UNION WITH t "
    # A changed behaviour is what the other side of a contract the target
    # serves observes: a route's or RPC's clients, a destination's
    # consumers. They are re-tested, not forced.
    "MATCH (t)-[:HANDLES|PUBLISHES]->(c:Contract)<-[r:REQUESTS|CONSUMES]-(d) "
    "WHERE $observes "
    "RETURN d, " + _EDGE + ", c.name AS via "
    "UNION WITH t "
    # A field whose type changes changes the type of every field its value
    # is copied into: the copy holds the same datum.
    # With parts named, only the copies of those parts.
    "MATCH (t)-[r:COPIES_FIELD]->(d) WHERE $retypes "
    "AND ($parts = [] OR last(split(t.name, '.')) IN $parts) "
    "RETURN d, 'HOLDS_COPY' AS type, d.start_line AS line, "
    "r.evidence_type AS evidence, r.rule_id AS rule, null AS via "
    "UNION WITH t "
    # A constructor whose signature changes, or that goes, changes every
    # instantiation of its class. Where an indexer links an instantiation
    # to the class rather than to its constructor (Python's __init__), the
    # class's callers are the constructor's.
    "MATCH (k:Class)-[:CONTAINS]->(t) "
    "WHERE ($retypes OR $removes) AND last(split(t.name, '.')) IN $constructors "
    "MATCH (d)-[r:CALLS]->(k) "
    "RETURN d, " + _EDGE + ", k.name AS via "
    "UNION WITH t "
    # Replacing the target with what its other users obtain by constructor
    # injection ($injected, see ``injected_replacement``): a class whose
    # code uses the target must inject the replacement in its constructor
    # (its own, else the nearest one it inherits) unless that constructor
    # already does. A class whose constructor takes nothing (a static
    # helper) is not injected into.
    "MATCH (m)-[r:" + _USES + "]->(t) WHERE $injected <> [] "
    "MATCH (k:Class)-[:CONTAINS]->(m) "
    "CALL { WITH k MATCH p = (k)-[:INHERITS_FROM*0..3]->(:Class)"
    "-[:CONTAINS]->(c:Method) WHERE last(split(c.name, '.')) IN $constructors "
    "RETURN c ORDER BY length(p) LIMIT 1 } "
    "WITH c AS d, r WHERE EXISTS { MATCH (d)-[:SIGNATURE_USES]->() } "
    "AND NOT EXISTS { MATCH (d)-[:SIGNATURE_USES]->(u) "
    "WHERE elementId(u) IN $injected } "
    "RETURN d, 'INJECTS' AS type, d.start_line AS line, "
    "r.evidence_type AS evidence, r.rule_id AS rule, $replacement AS via "
    "UNION WITH t "
    # A wrapper of the same interface method (a cache, decorator or
    # authorization layer) implements it and calls through it to the next
    # implementation: it changes with what it wraps, unless that goes.
    "MATCH (i)-[:DISPATCHES_TO]->(t) "
    "MATCH (i)-[r:DISPATCHES_TO]->(d)-[:CALLS]->(i) WHERE NOT $removes "
    "RETURN d, 'WRAPS' AS type, d.start_line AS line, "
    "r.evidence_type AS evidence, r.rule_id AS rule, i.name AS via "
    "UNION WITH t "
    # A method whose signature or name changes changes with every method
    # a call to it dispatches to (an interface method's implementations, a
    # method's overrides): they declare the same signature. With parts
    # named, only those parts'.
    "MATCH (t)-[r:DISPATCHES_TO]->(d) WHERE $overrides "
    "AND ($parts = [] OR last(split(t.name, '.')) IN $parts) "
    "RETURN d, 'IMPLEMENTS' AS type, d.start_line AS line, "
    "r.evidence_type AS evidence, r.rule_id AS rule, null AS via } "
    "WITH t, d, type, line, evidence, rule, via WHERE d.repo_url = $repo_url "
    "AND d.snapshot_id = $snapshot_id AND NOT elementId(d) IN $ids "
    "RETURN elementId(t) AS target, t.qualified_name AS changed, "
    "elementId(d) AS dependent, type, line, evidence, rule, via, "
    + _DEPENDENT
    + " AS node ORDER BY dependent, type, line"
)


# Constructors by their name in each language: TypeScript and JavaScript
# classes', Python's __init__.
CONSTRUCTORS = ["constructor", "__init__"]
_INJECTORS = (
    "UNWIND $ids AS id MATCH (u) WHERE elementId(u) = id "
    "MATCH (c:Method)-[:SIGNATURE_USES]->(u) "
    "WHERE last(split(c.name, '.')) IN $constructors "
    "AND c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
    "RETURN count(DISTINCT c) AS injectors"
)


async def injected_replacement(tx, edit, repo_url, snapshot_id):
    """The ``_DIRECT`` parameters of an edit's replacement: for a replace
    whose replacement is in the snapshot and some constructor takes
    (injects) it, its nodes (its declaration and members) and its name;
    otherwise none."""
    none = {"injected": [], "replacement": None, "constructors": CONSTRUCTORS}
    if edit["op"] != "replace" or not edit.get("replacement"):
        return none
    try:
        root, seeds = await _seeds(tx, edit["replacement"], repo_url, snapshot_id)
    except ValueError:
        return none
    rows = await _rows(
        tx,
        _INJECTORS,
        ids=sorted(seeds),
        constructors=CONSTRUCTORS,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    if not rows or not rows[0]["injectors"]:
        return none
    return {
        "injected": sorted(seeds),
        "replacement": root.get("name") or edit["replacement"],
        "constructors": CONSTRUCTORS,
    }


# A data store's entity: the class that maps to a table holds its schema, so moving the store moves the class, and
# what uses the class must change with it.
_STORE_KINDS = ("DbTable",)
_ENTITIES = (
    "UNWIND $ids AS id MATCH (t) WHERE elementId(t) = id "
    "MATCH (e)-[:MAPS_TO]->(t) "
    "WHERE e.repo_url = $repo_url AND e.snapshot_id = $snapshot_id "
    "OPTIONAL MATCH (e)-[:CONTAINS*1..10]->(m:Symbol) "
    "WHERE m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
    "AND m.source_definition_id IS NULL "
    "WITH e, collect(m) AS members "
    "UNWIND [e] + members AS s WITH DISTINCT s "
    "RETURN elementId(s) AS id, s " + _NODE + " AS node"
)


async def edit_seeds(tx, target, op, repo_url, snapshot_id):
    """``_seeds`` for one edit's target: removing, moving or replacing a
    table also changes the entity class that maps to it, with its members."""
    root, seeds = await _seeds(tx, target, repo_url, snapshot_id)
    stores = [
        ident
        for ident, node in seeds.items()
        if node.get("contract_kind") in _STORE_KINDS
    ]
    if op in ("remove", "move", "replace") and stores:
        rows = await _rows(
            tx,
            _ENTITIES,
            ids=stores,
            repo_url=repo_url,
            snapshot_id=snapshot_id,
            contract_kinds=_CONTRACT_KINDS,
        )
        seeds = {**seeds, **{row["id"]: row["node"] for row in rows}}
    return root, seeds


# The parts of a target (its direct members, a table's columns) and the
# dependents that use each, at the part or anything inside it.
_PARTS = (
    "UNWIND $roots AS root MATCH (t) WHERE elementId(t) = root "
    # A file's parts are the declarations it defines or declares.
    "MATCH (t)-[r:CONTAINS|HAS_COLUMN|DEFINES|DECLARES]->(m) "
    "WHERE m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
    "AND (type(r) IN ['CONTAINS', 'HAS_COLUMN'] OR t:File) "
    "OPTIONAL MATCH (m)-[:CONTAINS*1..10]->(x) "
    "WITH m, [m] + collect(DISTINCT x) AS inside "
    "UNWIND inside AS x "
    "OPTIONAL MATCH (d)-[r]->(x) WHERE elementId(d) IN $dependents "
    "AND NOT type(r) IN ['CONTAINS', 'DEFINES', 'HAS_COLUMN'] "
    "RETURN m.name AS part, collect(DISTINCT elementId(d)) AS users"
)


# The library names each dependent uses of an outside package, as the
# indexers record them on its USES_PACKAGE link (``symbols_total`` when the
# list was cut).
_PACKAGE_PARTS = (
    "UNWIND $roots AS root MATCH (t:ExternalPackage) WHERE elementId(t) = root "
    "MATCH (d)-[r:USES_PACKAGE]->(t) WHERE elementId(d) IN $dependents "
    "RETURN elementId(d) AS user, r.symbols AS symbols, "
    "r.symbols_total AS total"
)


def _names(symbol, part):
    """Whether the library name ``symbol`` (``Connection.query``,
    ``status.Error``) is ``part`` or inside it."""
    return (
        symbol == part
        or symbol.startswith(part + ".")
        or symbol.endswith("." + part)
        or f".{part}." in symbol
    )


async def _split_package(tx, root, roots, found, parts, repo_url, snapshot_id):
    rows = await _rows(
        tx,
        _PACKAGE_PARTS,
        roots=roots,
        dependents=sorted(found),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    used, cut = {}, set()
    for row in rows:
        used.setdefault(row["user"], set()).update(row["symbols"] or ())
        if row["total"]:
            cut.add(row["user"])
    every = set().union(*used.values()) if used else set()
    missing = sorted(p for p in parts if not any(_names(s, p) for s in every))
    if missing:
        listed = ", ".join(sorted({s.split(".")[0] for s in every})[:30]) or "none"
        raise UnknownParts(
            f"no code uses a {root.get('name')} name {', '.join(missing)}; "
            f"names it uses: {listed}"
        )
    must, retest = {}, {}
    for node, site in found.items():
        symbols = used.get(node, set())
        if (
            not symbols
            or node in cut
            or any(_names(s, p) for s in symbols for p in parts)
        ):
            must[node] = site
            continue
        for top in sorted({s.split(".")[0] for s in symbols}):
            retest.setdefault(top, {})[node] = site
    return must, retest


class UnknownParts(ValueError):
    """An edit names parts its target does not have (``missing``, of the
    declaration ``owner``, when the target is one that holds members)."""

    def __init__(self, message, missing=(), owner=None):
        super().__init__(message)
        self.missing = list(missing)
        self.owner = owner


def _part_name(name):
    return (name or "").rsplit(".", 1)[-1]


async def split_by_parts(tx, root, seeds, found, parts, repo_url, snapshot_id):
    """(must, retest): ``found`` (sites by element id) split by the
    ``parts`` of the edit's target that change. A part is a node the
    target CONTAINS or HAS_COLUMN; of an outside package, a name of it the
    indexers record a dependent using (its USES_PACKAGE ``symbols``), so a
    dependent whose list was cut must change. A site that uses a changed part, or
    uses none of the target's parts the graph can tell (it uses the target
    itself), must change; a site that uses only parts that stay goes to
    ``retest``, by part. A site that only names the target's type
    (USES_TYPE) and uses no changed part goes to ``retest`` too, under the
    target's name: the type it names stays. Unknown part names raise with the parts
    there are."""
    roots = [
        ident
        for ident, node in seeds.items()
        if node.get("qualified_name") == root.get("qualified_name")
    ]
    if root.get("contract_kind") == "ExternalPackage" or any(
        seeds[r].get("contract_kind") == "ExternalPackage" for r in roots
    ):
        return await _split_package(
            tx, root, roots, found, parts, repo_url, snapshot_id
        )
    rows = await _rows(
        tx,
        _PARTS,
        roots=roots,
        dependents=sorted(found),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    names = {_part_name(row["part"]) for row in rows}
    wanted = {_part_name(p) for p in parts}
    missing = sorted(wanted - names)
    if missing:
        listed = ", ".join(sorted(names)[:30]) or "none"
        raise UnknownParts(
            f"{root.get('name')} has no part named {', '.join(missing)}; "
            f"its parts: {listed}"
        )
    touched = {}
    for row in rows:
        for user in row["users"]:
            touched.setdefault(user, set()).add(_part_name(row["part"]))
    must, retest = {}, {}
    for node, site in found.items():
        used = touched.get(node, set())
        if used & wanted:
            must[node] = site
        elif used:
            for part in sorted(used):
                retest.setdefault(part, {})[node] = site
        elif site["relations"] == {"USES_TYPE"}:
            retest.setdefault(root.get("name") or "type", {})[node] = site
        else:
            must[node] = site
    return must, retest


def parse_plan(plan):
    """The plan's edits, checked: ``plan`` is a JSON object (or its text)
    with ``edits``, each an object with ``op`` (one of ``OPS``) and
    ``target`` (a qualified name, ``file:line``, a file path or a contract),
    and optionally ``id`` (default ``e1``, ``e2``, ...) and ``note``. An
    edit that breaks users may name the ``parts`` of its target that change
    (members of a class, interface or module, columns of a table): then
    only the users of those parts must change (``split_by_parts``). A
    ``replace`` edit also names what replaces its target in ``replacement``: a
    name in the snapshot, or a new one."""
    if isinstance(plan, str):
        try:
            plan = json.loads(plan)
        except json.JSONDecodeError as error:
            raise ValueError(f"plan is not valid JSON: {error}") from None
    if isinstance(plan, list):
        plan = {"edits": plan}
    if not isinstance(plan, dict):
        raise ValueError("plan must be an object with an edits list")
    edits = plan.get("edits")
    if not isinstance(edits, list) or not edits:
        raise ValueError("plan must have a nonempty edits list")
    if len(edits) > 200:
        raise ValueError("a plan holds at most 200 edits")
    parsed, seen = [], set()
    for number, edit in enumerate(edits, 1):
        if not isinstance(edit, dict):
            raise ValueError(f"edit {number} must be an object")
        unknown = sorted(
            set(edit)
            - {
                "id",
                "op",
                "target",
                "note",
                "replacement",
                "parts",
                "reach",
                "name",
                "checks",
                "uses",
            }
        )
        if unknown:
            raise ValueError(f"edit {number} has unknown fields: {', '.join(unknown)}")
        op = edit.get("op")
        if op not in OPS:
            raise ValueError(f"edit {number}: op must be one of {', '.join(OPS)}")
        target = edit.get("target")
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"edit {number}: target must be a nonempty string")
        ident = edit.get("id", f"e{number}")
        if not isinstance(ident, str) or not ident or ident in seen:
            raise ValueError(f"edit {number}: id must be a unique nonempty string")
        seen.add(ident)
        note = edit.get("note")
        if note is not None and not isinstance(note, str):
            raise ValueError(f"edit {number}: note must be a string")
        replacement = edit.get("replacement")
        if op == "replace":
            if not isinstance(replacement, str) or not replacement.strip():
                raise ValueError(f"edit {number}: replace needs a nonempty replacement")
        elif replacement is not None:
            raise ValueError(f"edit {number}: only replace takes a replacement")
        parts = edit.get("parts")
        if parts is not None:
            if op not in PART_OPS:
                raise ValueError(
                    f"edit {number}: only {', '.join(PART_OPS)} take parts; "
                    "a moved or replaced target moves under all its users"
                )
            if (
                not isinstance(parts, list)
                or not parts
                or not all(isinstance(p, str) and p.strip() for p in parts)
            ):
                raise ValueError(
                    f"edit {number}: parts must be a nonempty list of names"
                )
        reach = edit.get("reach")
        if reach is not None and (
            isinstance(reach, bool) or not isinstance(reach, int) or reach < 1
        ):
            raise ValueError(f"edit {number}: reach must be a whole number of levels")
        checks = edit.get("checks")
        if checks is not None and not isinstance(checks, bool):
            raise ValueError(f"edit {number}: checks must be true or false")
        uses = edit.get("uses")
        if uses is not None and (
            not isinstance(uses, list) or not all(isinstance(u, str) for u in uses)
        ):
            raise ValueError(f"edit {number}: uses must be a list of names")
        parsed.append(
            {"id": ident, "op": op, "target": target.strip()}
            | ({"checks": True} if checks else {})
            | ({"uses": [u.strip() for u in uses if u.strip()]} if uses else {})
            | ({"parts": sorted({p.strip() for p in parts})} if parts else {})
            | ({"replacement": replacement.strip()} if replacement else {})
            | ({"note": note} if note else {})
            | (
                {"name": edit["name"].strip()}
                if op == "add"
                and isinstance(edit.get("name"), str)
                and edit["name"].strip()
                else {}
            )
            | ({"reach": reach} if reach else {})
        )
    title = plan.get("title")
    return (title if isinstance(title, str) else None), parsed


def _strength(evidence):
    return _EVIDENCE.index(evidence) if evidence in _EVIDENCE else len(_EVIDENCE)


def _short(node):
    out = {
        "name": node.get("name"),
        "qualified_name": node.get("qualified_name"),
        "kind": node.get("kind"),
    }
    if node.get("contract_kind"):
        out["kind"] = node["contract_kind"]
    if node.get("file"):
        out["file"] = node["file"]
    if node.get("start_line"):
        out["line"] = node["start_line"]
    return out


def _sites(rows, owner):
    """The direct dependents in ``rows``, one site per dependent."""
    sites = {}
    for row in rows:
        node = row["node"]
        site = sites.setdefault(
            row["dependent"],
            {
                "name": node.get("name"),
                "qualified_name": node.get("qualified_name"),
                "kind": node.get("contract_kind") or node.get("kind"),
                "file": node.get("file"),
                "lines": set(),
                "evidence_type": row["evidence"],
                "relations": set(),
                "depends_on": set(),
                "via": set(),
                "edits": {owner},
            },
        )
        if row["line"] is not None:
            site["lines"].add(row["line"])
        elif not site["lines"] and node.get("start_line"):
            site["declared_at"] = node["start_line"]
        if _strength(row["evidence"]) < _strength(site["evidence_type"]):
            site["evidence_type"] = row["evidence"]
        site["relations"].add(row["type"])
        if row["changed"]:
            site["depends_on"].add(row["changed"])
        if row["via"]:
            site["via"].add(row["via"])
    return sites


def _order(site):
    lines = sorted(site["lines"]) or [site.get("declared_at") or 0]
    return (
        _strength(site["evidence_type"]),
        site["file"] or "",
        lines[0],
        site["qualified_name"] or "",
    )


def _site_out(site):
    out = {
        "name": site["name"],
        "qualified_name": site["qualified_name"],
        "kind": site["kind"],
        "file": site["file"],
        "lines": sorted(site["lines"]),
        "evidence_type": site["evidence_type"],
        "relations": sorted(site["relations"]),
        "depends_on": sorted(site["depends_on"])[:3],
        "needed_by": sorted(site["edits"]),
    }
    if not out["lines"]:
        del out["lines"]
        if site.get("declared_at"):
            out["declared_at"] = site["declared_at"]
    if site["via"]:
        out["via"] = sorted(site["via"])
    if site.get("covered_by"):
        out["covered_by"] = sorted(site["covered_by"])
    return out


def _unseen(completeness):
    """Whether a walk's completeness names something it could not see."""
    return bool(
        not str(completeness.get("walk", "")).startswith("complete")
        or completeness.get("ambiguous_calls_naming_these")
        or completeness.get("unresolved_calls_with_these_names")
        or completeness.get("calls_not_compiler_linked")
    )


async def _scope(service, edits, repo_url, snapshot_id, timeout):
    """Resolve each edit's target to its changed nodes (``resolved``, by
    edit id: the target, its root node and its seeds by element id), list
    the edits whose target names nothing (``unknown``), and collect the
    must-change places of the breaking edits (``sites``, by element id, each
    with the edits that cover it). Each breaking edit gets ``_must_change``,
    the element ids of its own places."""
    resolved, unknown = {}, []
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
            for edit in edits:
                if edit["op"] == "add":
                    continue
                target = copied_target(edit["target"])
                try:
                    if _is_place(target):
                        target = await service._anchor(target, repo_url, snapshot_id, 5)
                    root, seeds = await edit_seeds(
                        tx, target, edit["op"], repo_url, snapshot_id
                    )
                except ValueError as error:
                    unknown.append({"edit": edit["id"], "reason": str(error)})
                    continue
                resolved[edit["id"]] = (target, root, seeds)
            # Everything the plan changes: a place inside any of it is
            # covered.
            changed_by = {}
            for ident, (_, _, seeds) in resolved.items():
                for node in seeds:
                    changed_by.setdefault(node, set()).add(ident)
            sites = {}
            for edit in edits:
                later = edit["op"] == "deprecate"
                if edit["op"] not in BREAKING and not later:
                    continue
                if edit["id"] not in resolved:
                    continue
                _, _, seeds = resolved[edit["id"]]
                rows = await _rows(
                    tx,
                    _DIRECT,
                    ids=sorted(seeds),
                    **await injected_replacement(tx, edit, repo_url, snapshot_id),
                    removes=edit["op"] == "remove",
                    observes=edit["op"] == "change_behaviour",
                    moves=edit["op"] in ("remove", "move", "replace"),
                    retypes=edit["op"] == "change_signature",
                    overrides=edit["op"] in ("change_signature", "rename"),
                    parts=[p.rsplit(".", 1)[-1] for p in edit.get("parts") or ()],
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    contract_kinds=_CONTRACT_KINDS,
                )
                found = _sites(rows, edit["id"])
                if edit.get("parts"):
                    target, root, _ = resolved[edit["id"]]
                    try:
                        found, edit["_retest_parts"] = await split_by_parts(
                            tx,
                            root,
                            seeds,
                            found,
                            edit["parts"],
                            repo_url,
                            snapshot_id,
                        )
                    except ValueError as error:
                        unknown.append({"edit": edit["id"], "reason": str(error)})
                        del resolved[edit["id"]]
                        continue
                if later:
                    # Users of a deprecated target move later: listed, not
                    # forced.
                    edit["_later"] = found
                    continue
                edit["_must_change"] = set(found)
                for node, site in found.items():
                    if node in sites:
                        merged = sites[node]
                        merged["lines"] |= site["lines"]
                        merged["relations"] |= site["relations"]
                        merged["depends_on"] |= site["depends_on"]
                        merged["via"] |= site["via"]
                        merged["edits"] |= site["edits"]
                        if _strength(site["evidence_type"]) < _strength(
                            merged["evidence_type"]
                        ):
                            merged["evidence_type"] = site["evidence_type"]
                    else:
                        sites[node] = site
            for node, site in sites.items():
                site["covered_by"] = changed_by.get(node, set())
        finally:
            await tx.rollback()

    return resolved, unknown, sites


async def check_plan(
    service,
    plan,
    repo_url,
    *,
    snapshot_id,
    max_sites=50,
    max_depth=12,
    timeout=30,
):
    """Check ``plan`` (see ``parse_plan``) against one complete snapshot.

    Returns the verdict and a one-sentence summary, each edit with what its
    target resolved to, how many places must change with it (covered by the
    plan or not) and its retest scope, the scope gap (the uncovered places,
    at most ``max_sites``, strongest evidence first), the first unplanned
    break, and the places the plan covers."""
    if type(max_sites) is not int or not 1 <= max_sites <= 500:
        raise ValueError("max_sites must be an integer from 1 to 500")
    title, edits = parse_plan(plan)
    resolved, unknown, sites = await _scope(
        service, edits, repo_url, snapshot_id, timeout
    )

    unseen = []
    report_edits = []
    walks = []
    for edit in edits:
        out = {"id": edit["id"], "op": edit["op"], "target": edit["target"]}
        for key in ("replacement", "note"):
            if edit.get(key):
                out[key] = edit[key]
        if edit["op"] == "add":
            out["status"] = "not_checked"
            out["reason"] = "nothing in the snapshot depends on an addition yet"
            report_edits.append(out)
            continue
        if edit["id"] not in resolved:
            out["status"] = "unknown_target"
            out["reason"] = next(
                u["reason"] for u in unknown if u["edit"] == edit["id"]
            )
            report_edits.append(out)
            continue
        target, root, seeds = resolved[edit["id"]]
        out["status"] = "checked"
        out["resolved"] = _short(root)
        out["changed_declarations"] = len(seeds)
        if edit["op"] in BREAKING:
            must = edit["_must_change"]
            covered = sum(1 for node in must if sites[node]["covered_by"])
            out["must_change"] = {
                "places": len(must),
                "covered": covered,
                "not_covered": len(must) - covered,
            }
        if edit.get("parts"):
            retest = edit.get("_retest_parts", {})
            out["parts"] = {
                "changed": edit["parts"],
                "uses_of_parts_that_stay": {
                    part: len(users) for part, users in sorted(retest.items())
                },
            }
        if "_later" in edit:
            later = sorted(edit["_later"].values(), key=_order)
            out["to_migrate_later"] = {
                "places": len(later),
                "items": [_site_out(s) for s in later[:10]],
            }
        walks.append((edit["id"], target, out))
        report_edits.append(out)

    # The re-test walks are independent reads: run a few at once.
    limit = asyncio.Semaphore(_WALKS)

    async def walk(target):
        async with limit:
            return await blast_radius(
                service,
                target,
                repo_url,
                snapshot_id=snapshot_id,
                max_depth=max_depth,
                max_entries=0,
                max_groups=1,
                view="entry_points",
                failure=False,
            )

    radii = await asyncio.gather(*(walk(target) for _, target, _ in walks))
    for (ident, _, out), radius in zip(walks, radii):
        out["retest"] = {
            key: radius[key]
            for key in ("dependents", "files", "entry_points")
            if key in radius
        }
        if radius.get("crosses_contracts"):
            out["retest"]["crosses_contracts"] = radius["crosses_contracts"][:10]
        out["completeness"] = radius["completeness"]
        if _unseen(radius["completeness"]):
            unseen.append(ident)

    gap = sorted((s for s in sites.values() if not s["covered_by"]), key=_order)
    covered = sorted((s for s in sites.values() if s["covered_by"]), key=_order)
    if unknown:
        verdict = "invalid_plan"
    elif gap:
        verdict = "gaps"
    elif unseen:
        verdict = "not_fully_checked"
    else:
        verdict = "no_known_gaps"
    report = {
        "verdict": verdict,
        "summary": summary_line(verdict, gap, covered, unknown, unseen),
    }
    if title:
        report["title"] = title
    report["edits"] = report_edits
    report["scope_gap"] = {
        "places": len(gap),
        "by_evidence": {
            kind: n
            for kind in _EVIDENCE
            if (n := sum(1 for s in gap if s["evidence_type"] == kind))
        },
        "items": [_site_out(s) for s in gap[:max_sites]],
        "truncated": len(gap) > max_sites,
    }
    report["first_unplanned_break"] = _site_out(gap[0]) if gap else None
    report["covered"] = {
        "places": len(covered),
        "items": [_site_out(s) for s in covered[:max_sites]],
        "truncated": len(covered) > max_sites,
    }
    if unseen:
        report["not_fully_checked"] = unseen
    report["semantics"] = (
        "Must-change places are the direct dependents of each breaking edit "
        "over stored links; when an edit names the parts of its target that "
        "change, a dependent using only parts that stay is not one (it is "
        "counted under parts.uses_of_parts_that_stay, to re-test). A place "
        "another edit changes is covered, the rest "
        "is the scope gap. Retest scope is the blast radius of each edit. "
        "Links no rule made (dynamic dispatch, reflection, unanalyzed files) "
        "are not seen; completeness says where calls naming a changed "
        "declaration were left unlinked."
    )
    return json.loads(json.dumps(report))


# The words ``did you mean`` puts after a target, as in ``GET /x (HTTP
# route)`` or ``a.py:3 (helper, function)``: a target copied with them is
# the target before them.
_LABELLED = re.compile(r"^(.+?) \(([^()]+)\)$")


def copied_target(target):
    """``target`` without the bracketed words a suggestion adds to it."""
    found = _LABELLED.match(target or "")
    return found.group(1) if found else target


def _is_place(target):
    head, sep, tail = target.rpartition(":")
    return bool(sep and head and tail.isdigit() and int(tail) > 0)


def summary_line(verdict, gap, covered, unknown, unseen):
    if verdict == "invalid_plan":
        return (
            f"{len(unknown)} edit(s) name nothing in this snapshot: "
            + ", ".join(u["edit"] for u in unknown)
            + "; fix their targets and check again."
        )
    if verdict == "gaps":
        first = gap[0]
        place = first["file"] or first["name"]
        lines = sorted(first["lines"])
        if lines:
            place += f":{lines[0]}"
        how = _EVIDENCE_WORDS.get(first["evidence_type"], first["evidence_type"])
        return (
            f"The plan's edits force {len(gap)} more place(s) to change, "
            f"listed by component ({len(covered)} named as edits); each belongs "
            f"in the plan. First: {first['name']} at {place}, {how}."
        )
    if verdict == "not_fully_checked":
        return (
            f"No missed place was found among {len(covered)} linked one(s), but "
            "calls naming changed declarations were not all linked (edits "
            + ", ".join(unseen)
            + "); read their completeness."
        )
    return (
        f"Every place that must change ({len(covered)}) is covered by the plan, "
        "over the links this snapshot holds."
    )
