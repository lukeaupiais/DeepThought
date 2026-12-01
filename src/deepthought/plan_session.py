"""A plan built one edit at a time, with an answer to each edit at once.

``open_plan`` starts a session pinned to one complete snapshot. Each
``add_edit`` resolves that one edit, reads its direct dependents (the places
that must change with a breaking edit, the places to re-test after a
behaviour change) and the calls naming it that no rule could link, and
caches them. The answer is the delta against the plan as it stood: the
edit as resolved, coverage of all forced places, the forced places this
edit adds that no edit covers (and the first one to fix), the places it
now covers for earlier edits, what to re-test, what the graph could not see,
and the next step. ``drop_edit`` answers the same way, with the places that
reopen. Coverage is recomputed from the cache, so an edit costs one bounded
read of the graph and no walk; ``check_plan`` gives the whole plan's
transitive re-test scope.

Sessions live in the process that serves the graph (the MCP server), at
most ``MAX_SESSIONS`` at once; the oldest is dropped first.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
from uuid import uuid4

from .blast_radius import _CONTRACT_KINDS, _rows, _seeds
from .edge_coverage import EXTERNAL_REASONS
from .plan_check import (
    _DIRECT,
    BREAKING,
    _is_place,
    _order,
    _short,
    _site_out,
    _sites,
    parse_plan,
)

MAX_SESSIONS = 32
# Edits read at once when a plan opens with them.
_READS = 8
MAX_EDITS = 200
_LISTED = 10

_AMBIGUOUS = (
    "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE u.candidates IS NOT NULL "
    "AND any(c IN u.candidates WHERE c IN $qualified) "
    "RETURN count(u) AS n"
)
_UNRESOLVED = (
    "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE u.candidates IS NULL AND u.name IS NOT NULL "
    "AND NOT coalesce(u.reason, '') IN $external "
    "WITH u, last(split(u.name, '.')) AS last WHERE last IN $names "
    "RETURN last AS name, count(u) AS n ORDER BY n DESC, name"
)


def _sessions(service):
    store = getattr(service, "_plan_sessions", None)
    if store is None:
        store = service._plan_sessions = OrderedDict()
    return store


def _session(service, session_id):
    store = _sessions(service)
    if not isinstance(session_id, str) or session_id not in store:
        raise ValueError(f"no open plan session {session_id!r}; open one with openPlan")
    store.move_to_end(session_id)
    return store[session_id]


LAYERS = ("services_and_contracts", "components", "edits")


def _layer(root):
    if root.get("contract"):
        return "services_and_contracts"
    if root.get("file_node"):
        return "components"
    return "edits"


async def _read_edit(service, edit, repo_url, snapshot_id, timeout):
    """Resolve one edit and read what it forces and what hides from it."""
    target = edit["target"]
    if _is_place(target):
        target = await service._anchor(target, repo_url, snapshot_id, 5)
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
            root, seeds = await _seeds(tx, target, repo_url, snapshot_id)
            replacement = None
            if edit.get("replacement"):
                # What replaces the target: in the snapshot already, or new.
                try:
                    replacement = _short(
                        (await _seeds(tx, edit["replacement"], repo_url, snapshot_id))[
                            0
                        ]
                    )
                except ValueError:
                    replacement = {"name": edit["replacement"], "status": "new"}
            rows = []
            if edit["op"] != "add":
                rows = await _rows(
                    tx,
                    _DIRECT,
                    ids=sorted(seeds),
                    removes=edit["op"] == "remove",
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    contract_kinds=_CONTRACT_KINDS,
                )
            declared = [
                n
                for n in seeds.values()
                if not n.get("contract") and not n.get("file_node")
            ]
            names = sorted(
                {(n.get("name") or "").split(".")[-1] for n in declared} - {""}
            )
            ambiguous = await _rows(
                tx,
                _AMBIGUOUS,
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                qualified=sorted({n["qualified_name"] for n in declared}),
            )
            unresolved = await _rows(
                tx,
                _UNRESOLVED,
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                names=names,
                external=sorted(EXTERNAL_REASONS),
            )
        finally:
            await tx.rollback()
    found = _sites(rows, edit["id"])
    return {
        "edit": edit,
        "target": target,
        "root": root,
        "seeds": set(seeds),
        # Users that must change with a breaking edit; users to re-test
        # after a behaviour change.
        "forced": found if edit["op"] in BREAKING else {},
        "retest": {} if edit["op"] in BREAKING else found,
        "replacement": replacement,
        "unseen": {
            "ambiguous_calls_naming_it": ambiguous[0]["n"] if ambiguous else 0,
            "unlinked_calls_by_name": {r["name"]: r["n"] for r in unresolved[:8]},
        },
    }


def _state(session):
    """Every forced place of the plan, merged, with what covers it."""
    changed = {}
    for ident, state in session["edits"].items():
        for node in state["seeds"]:
            changed.setdefault(node, set()).add(ident)
    places = {}
    for state in session["edits"].values():
        for node, site in state["forced"].items():
            merged = places.setdefault(
                node,
                site
                | {
                    "lines": set(site["lines"]),
                    "relations": set(site["relations"]),
                    "depends_on": set(site["depends_on"]),
                    "via": set(site["via"]),
                    "edits": set(),
                },
            )
            merged["lines"] |= site["lines"]
            merged["relations"] |= site["relations"]
            merged["depends_on"] |= site["depends_on"]
            merged["via"] |= site["via"]
            merged["edits"] |= site["edits"]
    for node, site in places.items():
        site["covered_by"] = changed.get(node, set())
    return places


def _unseen(state):
    unseen = state["unseen"]
    return bool(unseen["ambiguous_calls_naming_it"] or unseen["unlinked_calls_by_name"])


def _layers(session, places):
    """Per layer: its edits, the forced places its edits leave open and its
    blind edits; ``now`` is the highest layer with open places."""
    by_edit = {i: _layer(s["root"]) for i, s in session["edits"].items()}
    out = {}
    for layer in LAYERS:
        edits = [i for i, kind in by_edit.items() if kind == layer]
        open_places = sum(
            1
            for s in places.values()
            if not s["covered_by"] and any(by_edit.get(e) == layer for e in s["edits"])
        )
        blind = [i for i in edits if _unseen(session["edits"][i])]
        out[layer] = {"edits": len(edits), "open_places": open_places}
        if blind:
            out[layer]["blind_edits"] = blind
    now = next((layer for layer in LAYERS if out[layer]["open_places"]), "done")
    return {"now": now, **out}


def _gap_key(session):
    """Gap order: places forced from a higher layer first, then by evidence,
    file and line."""
    rank = {i: LAYERS.index(_layer(s["root"])) for i, s in session["edits"].items()}

    def key(site):
        return (min((rank.get(e, 9) for e in site["edits"]), default=9), _order(site))

    return key


def _coverage(places, session):
    covered = sum(1 for s in places.values() if s["covered_by"])
    blind = sorted(i for i, s in session["edits"].items() if _unseen(s))
    return {
        "forced_places": len(places),
        "covered": covered,
        "not_covered": len(places) - covered,
        "text": f"{covered} of {len(places)} forced place(s) covered",
        "graph_complete_here": not blind,
        **({"blind_edits": blind} if blind else {}),
    }


def _items(sites):
    ordered = sorted(sites, key=_order)
    return {
        "count": len(ordered),
        "items": [_site_out(s) for s in ordered[:_LISTED]],
        "truncated": len(ordered) > _LISTED,
    }


def _merged(session):
    """The blind spots of every edit, as one state for ``_next``."""
    names, ambiguous = {}, 0
    for state in session["edits"].values():
        ambiguous += state["unseen"]["ambiguous_calls_naming_it"]
        for name, n in state["unseen"]["unlinked_calls_by_name"].items():
            names[name] = names.get(name, 0) + n
    return {
        "unseen": {
            "ambiguous_calls_naming_it": ambiguous,
            "unlinked_calls_by_name": names,
        }
    }


def _next(gap, new_gaps, state, dropped=False, key=_order):
    if new_gaps:
        first = sorted(new_gaps, key=key)[0]
        where = first["file"] or "?"
        if first["lines"]:
            where += f":{min(first['lines'])}"
        return (
            f"Add an edit for {first['name']} ({where}): it must change with "
            f"{', '.join(sorted(first['edits']))} and no edit covers it."
        )
    if state is not None and _unseen(state):
        names = sorted(state["unseen"]["unlinked_calls_by_name"])
        if names:
            return (
                "Search the code for calls named "
                + ", ".join(names[:4])
                + " that the graph could not link; add edits for real users "
                "or accept them as blind spots."
            )
        return (
            "Some calls could be this declaration or another; review them "
            "before relying on the coverage."
        )
    if gap:
        first = sorted(gap, key=key)[0]
        return (
            f"Close the remaining gap: {len(gap)} forced place(s) are not "
            f"covered, first {first['name']} ({first['file']})."
        )
    return (
        "No known gaps. Add the next change, or run checkPlan for the "
        "transitive re-test scope before moving on."
        if not dropped
        else "No known gaps after the drop."
    )


def _answer(session, before, places, extra):
    gap_before = {n for n, s in before.items() if not s["covered_by"]}
    gap_now = [s for s in places.values() if not s["covered_by"]]
    return {
        "session_id": session["id"],
        **extra,
        "coverage": _coverage(places, session),
        "layers": _layers(session, places),
        "gap": {"places": len(gap_now)},
        "first_unplanned_break": (
            _site_out(sorted(gap_now, key=_gap_key(session))[0]) if gap_now else None
        ),
        **{
            key: value
            for key, value in (
                (
                    "now_covered",
                    _items(
                        s
                        for n, s in places.items()
                        if s["covered_by"] and n in gap_before
                    ),
                ),
                (
                    "reopened",
                    _items(
                        s
                        for n, s in places.items()
                        if not s["covered_by"] and n in before and n not in gap_before
                    ),
                ),
            )
            if value["count"]
        },
    }


async def open_plan(
    service, repo_url, *, snapshot_id, title=None, edits=None, timeout=30
):
    """Start a plan session on one complete snapshot, optionally with edits
    (each added as by ``add_edit``)."""
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
        finally:
            await tx.rollback()
    store = _sessions(service)
    while len(store) >= MAX_SESSIONS:
        store.popitem(last=False)
    ident = "plan-" + uuid4().hex[:12]
    store[ident] = {
        "id": ident,
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "title": title if isinstance(title, str) else None,
        "edits": {},
        "numbered": 0,
        "timeout": timeout,
    }
    answers = []
    if edits:
        _, edits = parse_plan({"edits": list(edits)})
        if len(edits) > MAX_EDITS:
            raise ValueError(f"a plan holds at most {MAX_EDITS} edits")
        # Each edit's read is independent of the others: read a few at once,
        # then add them in order.
        limit = asyncio.Semaphore(_READS)

        async def read(edit):
            async with limit:
                try:
                    return await _read_edit(
                        service, edit, repo_url, snapshot_id, timeout
                    )
                except ValueError:
                    return None

        read_ahead = await asyncio.gather(*(read(e) for e in edits))
        store[ident]["read_ahead"] = {
            e["id"]: state for e, state in zip(edits, read_ahead) if state
        }
    for edit in edits or ():
        answers.append(await add_edit(service, ident, edit))
    store[ident].pop("read_ahead", None)
    out = plan_status(service, ident)
    if answers:
        out["added"] = [a["added"] for a in answers if "added" in a]
        refused = [a for a in answers if a.get("status") == "unknown_target"]
        if refused:
            out["unknown_targets"] = [
                {"edit": a["edit"], "reason": a["reason"]} for a in refused
            ]
    return out


async def add_edit(service, session_id, edit):
    """Add one typed edit and answer with what it changes in the plan."""
    session = _session(service, session_id)
    if len(session["edits"]) >= MAX_EDITS:
        raise ValueError(f"a plan holds at most {MAX_EDITS} edits")
    if isinstance(edit, dict) and "id" not in edit:
        session["numbered"] += 1
        while f"e{session['numbered']}" in session["edits"]:
            session["numbered"] += 1
        edit = {**edit, "id": f"e{session['numbered']}"}
    _, (parsed,) = parse_plan({"edits": [edit]})
    if parsed["id"] in session["edits"]:
        raise ValueError(f"the plan already has an edit {parsed['id']}")
    try:
        state = session.get("read_ahead", {}).get(parsed["id"]) or await _read_edit(
            service,
            parsed,
            session["repo_url"],
            session["snapshot_id"],
            session["timeout"],
        )
    except ValueError as error:
        return {
            "session_id": session["id"],
            "edit": parsed["id"],
            "status": "unknown_target",
            "reason": str(error)[:300],
            "next": "Fix the target: name a declaration, a file:line, a file or a contract.",
        }
    before = _state(session)
    session["edits"][parsed["id"]] = state
    places = _state(session)
    new_gaps = [
        s
        for n, s in places.items()
        if not s["covered_by"] and n not in before and parsed["id"] in s["edits"]
    ]
    added = {
        "id": parsed["id"],
        "op": parsed["op"],
        "target": parsed["target"],
        "resolved": _short(state["root"]),
        "layer": _layer(state["root"]),
        "changed_declarations": len(state["seeds"]),
    }
    if parsed["op"] in BREAKING:
        added["forces"] = len(state["forced"])
    if state["replacement"]:
        added["replacement"] = state["replacement"]
    answer = _answer(session, before, places, {"added": added})
    answer["new_gaps"] = _items(new_gaps)
    answer["to_migrate_later" if parsed["op"] == "deprecate" else "retest"] = (
        {
            "direct_dependents": len(state["retest"]),
            "items": [
                _site_out(s) for s in sorted(state["retest"].values(), key=_order)
            ][:_LISTED],
        }
        if parsed["op"] not in BREAKING and parsed["op"] != "add"
        else {"see": "checkPlan for the transitive re-test scope"}
    )
    answer["unknowns"] = state["unseen"]
    answer["next"] = _next(
        [s for s in places.values() if not s["covered_by"]],
        new_gaps,
        _merged(session),
        key=_gap_key(session),
    )
    return json.loads(json.dumps(answer))


async def drop_edit(service, session_id, edit_id):
    """Drop one edit and answer with the places that reopen or close."""
    session = _session(service, session_id)
    if edit_id not in session["edits"]:
        raise ValueError(f"the plan has no edit {edit_id!r}")
    before = _state(session)
    del session["edits"][edit_id]
    places = _state(session)
    answer = _answer(session, before, places, {"dropped": edit_id})
    answer["no_longer_forced"] = sum(1 for n in before if n not in places)
    gap = [s for s in places.values() if not s["covered_by"]]
    answer["next"] = _next(
        gap, [], _merged(session), dropped=True, key=_gap_key(session)
    )
    return json.loads(json.dumps(answer))


def plan_status(service, session_id, *, max_items=50):
    """The whole plan as the session holds it: edits, coverage and gap."""
    session = _session(service, session_id)
    places = _state(session)
    gap = sorted(
        (s for s in places.values() if not s["covered_by"]), key=_gap_key(session)
    )
    out = {
        "session_id": session["id"],
        "snapshot_id": session["snapshot_id"],
        **({"title": session["title"]} if session["title"] else {}),
        "edits": [
            {
                "id": ident,
                "op": state["edit"]["op"],
                "target": state["edit"]["target"],
                "resolved": _short(state["root"]),
                "layer": _layer(state["root"]),
                **(
                    {"replacement": state["replacement"]}
                    if state.get("replacement")
                    else {}
                ),
            }
            for ident, state in session["edits"].items()
        ],
        "coverage": _coverage(places, session),
        "layers": _layers(session, places),
        "gap": {
            "places": len(gap),
            "items": [_site_out(s) for s in gap[:max_items]],
            "truncated": len(gap) > max_items,
        },
        "repo_url": session["repo_url"],
        "plan": {
            "title": session["title"],
            "edits": [state["edit"] for state in session["edits"].values()],
        },
        "next": _next(gap, [], _merged(session), key=_gap_key(session)),
    }
    return json.loads(json.dumps(out))
