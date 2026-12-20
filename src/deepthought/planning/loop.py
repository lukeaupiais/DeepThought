"""Plans refined in rounds and kept in the graph like commits.

A plan starts from the intended change, at any size. Each round the planner
adds a step, sees what the plan now reaches that has no decision yet, and
decides places: ``change`` (it needs its own work) or ``covered`` (a step
already handles it). What a change does not affect is the graph's to say:
a place leaves the plan only when the design no longer reaches it.

Two calls do it all: ``edit_plan`` makes one recorded change (open a plan,
add or remove a step, decide places, revert a commit) and ``check_plan``
answers with the open places, the decisions the graph contradicts and the
stale ones. Every change is a commit, append-only, pinned to the code
snapshot it was made against, kept in the history of the plan's layer
(``plan_layer``): the ``draft`` branch is one layer and what a person merged
(``merge_plan``) is another. The layer's code is what the plan proposes:
changed copies of the code it changes, new code, tombstones for what it
removes and ``Decision`` nodes
for its documents, so the plan reads with queryGraph like any other code.
``log_plan``, ``diff_plan`` and ``export_plan`` serve review and pull
requests.

What a step reaches comes from the plan session engine
(``plan_session``): the places a step forces, the members a remove, move or
replace takes, and the users it leaves to re-test. Nothing here is tied to
one language, framework or codebase.
"""

from __future__ import annotations

import asyncio
import contextvars
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from pathlib import Path
import functools
import hashlib
import json
import re
from uuid import uuid4
import weakref

from ..query import answer_format as fmt
from ..query import blast_radius as br
from ..query import suspects
from ..query import snapshot_store
from ..common import call_budget
from ..core import code_identity as ci
from . import apply as apply_
from . import check as pc
from . import docs as docs_
from . import layer as pl
from . import overlay as ov
from .reply import rounds
from . import shape as shape
from . import statements as st
from . import session as ps
from ..analysis.tools.tree_sitter import result_use as result_use_mod
from ..analysis.tools.tree_sitter import syntax as syntax_mod
from ..analysis.tools.tree_sitter.result_use import result_use, value_flow

VERDICTS = ("change", "covered", "not_same", "said")
# The most places outside the plan (tests left out) that may already use a
# piece new code will use for those places to be asked about (optional, not
# needed for green): one answer per piece (its group), change them, reuse it, or rule it out.
# Replayed on the functions 59 commits of four untuned projects (Python, Go,
# TypeScript) add, taking every existing function each calls as what it
# uses, the share of asked pieces holding code the same commit also changed
# stays flat as the limit rises (at most 10 users: 45 of 86, 52%; 15: 47 of
# 89, 53%; 30: 50 of 104, 48%) and the most pieces asked in one plan barely
# grows (33, 33, 35). With no limit it falls to 58 of 139 (42%) with up to
# 1,509 places behind them. Past 30 they stay listed, unasked.
PEERS_ASKED = 30
BRANCHES = ("draft", "main")
MAX_PLANS = 64


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _plans(service):
    store = getattr(service, "_plan_loops", None)
    if store is None:
        store = service._plan_loops = OrderedDict()
    return store


# --------------------------------------------------------------- the graph


async def _read(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        result = await session.run(query, params)
        return await result.data()


# ----------------------------------------------------------- plan in memory


def _anchor(place):
    """The stable name of a place: file and line, or file and name when it
    has no line. Graph ids change between indexes; these do not."""
    if place.line:
        return f"{place.file}:{place.line}"
    return f"{place.file}#{place.name}"


def _reached(plan):
    """Every place the plan's steps reach, by anchor, with how: ``forced``
    (a step breaks it), ``member`` (a remove, move or replace takes it),
    ``retest`` (it uses changed behaviour), plus each step's own target."""
    session = ps._session(plan["service"], plan["session_id"])
    forced = ps._state(session)
    out = {}
    traced = (plan.get("stated") or {}).get("traced") or {}

    # A function a step reaches at several lines is one place to decide:
    # the lines a statement or a use reaches it at are kept on the row.
    by_function = {}

    def put(node, place, kind, steps, auto=None, site=None):
        if not place.file:
            return None
        key = _anchor(place)
        if kind in ("stated", "retest") and place.name and key not in out:
            first = by_function.get((place.file, place.name))
            if first is not None and out[first]["kind"] in ("stated", "retest"):
                key = first
        row = out.get(key)
        if row is None:
            row = out[key] = {
                "place": place,
                "kind": kind,
                "steps": set(),
                "auto": auto,
                "node": node,
            }
        if _STRENGTH.get(kind, 9) < _STRENGTH.get(row["kind"], 9):
            row["kind"] = kind
        row["steps"] |= set(steps)
        if site is not None and kind == "retest":
            row.setdefault("calls", set()).update(
                (line, fmt.short_name(name) or name)
                for line in site.get("lines") or ()
                for name in (site.get("changed") or site.get("depends_on") or ())
                if name
            )
        if auto == "step" or (auto and not row["auto"]):
            row["auto"] = auto
        if place.line:
            row.setdefault("lines", set()).add(place.line)
        if kind in ("stated", "retest") and place.name:
            by_function.setdefault((place.file, place.name), key)
        return row

    for ident, state in session["edits"].items():
        root = state["root"]
        if root.get("file"):
            place = fmt.Place(
                file=root["file"],
                line=root.get("start_line"),
                name=root.get("name") or root["file"],
                mechanism="",
                test=ps._is_test(root["file"]),
            )
            put(root.get("id"), place, "step", [ident], auto="step")
        if state["edit"]["op"] in ("remove", "move", "replace") and not state[
            "edit"
        ].get("parts"):
            for member in state.get("members") or ():
                put(
                    None,
                    fmt.Place(
                        file=root.get("file"), line=None, name=member, mechanism=""
                    ),
                    "member",
                    [ident],
                )
        decided = set(traced.get(ident) or ())
        for node, site in (state.get("retest") or {}).items():
            if node not in decided:
                put(node, ps._place(site), "retest", [ident], site=site)
        for users in (state.get("retest_parts") or {}).values():
            for node, site in users.items():
                put(node, ps._place(site), "retest", [ident], site=site)
    for ident, state in session["edits"].items():
        for node, site in ((state.get("exits") or {}).get("sites") or {}).items():
            put(
                node,
                fmt.Place(
                    file=site["file"],
                    line=site.get("line"),
                    name=site.get("name") or site["file"],
                    mechanism="",
                    test=ps._is_test(site["file"] or ""),
                ),
                "exit",
                [ident],
            )
            row = out.get(
                _anchor(
                    fmt.Place(
                        file=site["file"],
                        line=site.get("line"),
                        name=site.get("name") or site["file"],
                        mechanism="",
                    )
                )
            )
            if row is not None and row["kind"] == "exit":
                row["why"] = site["why"]
                if site.get("lead") and site.get("way"):
                    row["lead"], row["way"] = site["lead"], site["way"]
    for node, site in forced.items():
        row = put(
            node,
            ps._place(site),
            "forced",
            site["edits"],
            auto=(
                "covered"
                if site["covered_by"]
                else (
                    "suggested"
                    # Generated code changes when it is regenerated from its
                    # source, never by hand: it is not an edit to suggest.
                    # A check is not either: what it refuses after the
                    # change is the agent's decision, and a step on it
                    # asks what still checks the paths through it.
                    if site.get("evidence_type") == "resolved"
                    and not site.get("generated")
                    and not site.get("checks")
                    else None
                )
            ),
        )
        if row is not None and site.get("checks") and row.get("auto") is None:
            row["why"] = (
                f"a check ({site['checks']}) that uses what the change "
                "breaks: whatever it refuses afterwards is what every path "
                "through it lets in"
            )
    for r in (plan.get("stated") or {}).get("rows") or ():
        place = fmt.Place(
            file=r["file"],
            line=r.get("line"),
            name=r.get("name") or r["file"],
            mechanism=f"step {r['step']} {_statement_words(r['statement'])}"
            + (f" (via {r['via']})" if r.get("via") else "")
            + (f": {r['seam']}" if r.get("seam") else "")
            + (f"; {r['use']} at line {r['line']}" if r.get("use") else "")
            + (f"; the call {r['gives']}" if r.get("gives") else ""),
            test=ps._is_test(r["file"]),
        )
        row = put(r["id"], place, "stated", [r["step"]])
        if row is not None:
            row.setdefault("statements", set()).add(r["statement"]["kind"])
        if row is not None and r.get("asked") == "unchecked":
            # Outside input reaching a check a step removes or changes is
            # asked wherever it comes in, even where the place must change
            # or a step changes it: a step there may only drop the call.
            row["unchecked"] = (
                f"step {r['step']} {_statement_words(r['statement'])}: {r['use']}"
            )
            row["asked"] = "unchecked"
            row.setdefault("weakened_by", set()).add(r["step"])
            row.setdefault("dropped", []).extend(
                t for t in r.get("dropped") or () if t not in row["dropped"]
            )
            row.setdefault("refuses", []).extend(
                t for t in r.get("refuses") or () if t not in row["refuses"]
            )
        tier = r.get("tier") or st.tier(r["statement"]["kind"])
        if (
            row is not None
            and row["kind"] == "stated"
            and (
                # A place an exact rule reaches is decided by that rule, at its
                # line: a grouped statement reaching it too does not regroup it.
                row.get("tier") != "exact" or tier == "exact"
            )
        ):
            peers = r["statement"]["kind"] == "peers"
            own = r.get("asked") == "input" or r.get("hands_on")
            gkey = json.dumps(
                # Callers in one file missing a new input the same way
                # (passing none, rebuilding a record without it, handing on
                # what gives it) are one question, whatever step or input
                # asks it: they are written together and take their inputs
                # alike.
                (
                    # Code handing on an input no caller gives is one
                    # question an input, wherever it sits: where the value
                    # comes from answers for every hand on the way.
                    ["input", r.get("gives")]
                    if r.get("asked") == "input" and r.get("input_rank") == 3
                    else (
                        ["input", place.file, r.get("gives") or ""]
                        if r.get("asked") == "input" and not r.get("source")
                        # Places where outside input reaches a check a step
                        # changes are one question a step: whether it keeps
                        # what the check refuses answers for all of them.
                        else (
                            [r["step"], "unchecked"]
                            if r.get("asked") == "unchecked"
                            # Readers asked one by one (too many places) are one
                            # question per rows they read: a check on those rows
                            # answers for every reader.
                            # Rows read without any step guarding
                            # them are one question, whichever step
                            # found them (``_guarding_steps``).
                            else (
                                ["child", r["child_key"]]
                                if r.get("asked") == "child" and r.get("child_key")
                                # What new code will use is one question per piece, wherever
                                # its users are.
                                else [
                                    r["step"],
                                    r["statement"]["kind"],
                                    r.get("via") or "",
                                ]
                                + ([] if peers else [_area(place)])
                                # Calls that give the part and calls that leave it out are
                                # decided apart.
                                + ([r["gives"]] if r.get("gives") else [])
                                # Each place outside input comes in at is its own question,
                                # and so is each caller that does not pass a new input, or
                                # each piece of code the callers take that value from.
                                + (
                                    ["from", r["source"]]
                                    if r.get("source")
                                    else [r["id"]]
                                    if r.get("origin") or own
                                    else []
                                )
                            )
                        )
                    )
                ),
                default=str,
            )
            row["group"] = "s" + hashlib.sha1(gkey.encode()).hexdigest()[:8]
            row["tier"] = tier
            row["asked"] = r.get("asked")
            if r["statement"].get("kind") == "input":
                row["input_of"] = (r["step"], r["statement"].get("part"))
                row["said"] = row.get("said", True) and bool(r.get("said"))
            if r.get("child_key"):
                row["child_key"] = r["child_key"]
            row["group_label"] = (
                # Readers asked by the rows they read are named by those
                # rows, wherever each reader sits: one check on the rows
                # answers for all of them.
                f"{row['tier']}: step {r['step']} {_statement_words(r['statement'])}"
                f": {r['use']}"
                if r.get("child_key")
                else f"{row['tier']}: step {r['step']} {_statement_words(r['statement'])}"
                + (f", via {r['via']}" if r.get("via") else "")
                + ("" if peers else f", in {_area(place)}")
                + (f", calls that {r['gives']}" if r.get("gives") else "")
                + (f": {r['use']}" if r.get("origin") else "")
            )
            if r.get("origin"):
                row["origin_rank"] = r.get("origin_rank", 0)
                row["changed_with"] = r.get("changed_with", 0)
            if r.get("input_rank") is not None:
                row["input_rank"] = min(
                    row.get("input_rank", r["input_rank"]), r["input_rank"]
                )
                row.setdefault("input_ranks", set()).add(r["input_rank"])
                if r["input_rank"] == 0 and r.get("copies"):
                    row.setdefault("dropped_members", []).append(
                        r["statement"].get("part")
                    )
                elif r["input_rank"] == 0:
                    row.setdefault("input_ranks", set()).add("rebuilt")
            elif r.get("asked"):
                row.setdefault("input_ranks", set()).add(None)
    for row in out.values():
        if (
            row["kind"] == "stated"
            and not row["auto"]
            and row.get("input_ranks") == {0}
            and not row.get("unchecked")
            and not _runs_only(row)
        ):
            # Code handed a record that writes a new one out member by member
            # drops the member a step adds, on the way to the code that
            # depends on it: carrying it through is the step's own follow-on,
            # not a question (``_missing_inputs``).
            row["auto"] = "suggested"
            carried = ", ".join(dict.fromkeys(row["dropped_members"]))
            row["why"] = (
                f"carry {carried} through: it builds a new record without "
                f"{carried}, which the changed code depends on"
            )
    # A grouped group names the tests that run its places.
    tests = {}
    for r in (plan.get("stated") or {}).get("rows") or ():
        row = out.get(
            f"{r['file']}:{r['line']}"
            if r.get("line")
            else f"{r['file']}#{r.get('name') or r['file']}"
        )
        if row is not None and row.get("tier") == "grouped" and r.get("tests"):
            tests.setdefault(row["group"], set()).update(r["tests"])
    for row in out.values():
        found = sorted(tests.get(row.get("group"), ()))
        if found and row.get("tier") == "grouped":
            row["tests"] = found
            row["group_label"] += f"; run by {len(found)} test(s): " + _tests_line(
                found
            )
    for r in (plan.get("siblings") or {}).get("rows") or ():
        row = put(
            r["id"],
            fmt.Place(
                file=r["file"],
                line=r["line"],
                name=r["name"],
                mechanism="",
                test=ps._is_test(r["file"]),
            ),
            "sibling",
            r["steps"],
        )
        if row is not None and row["kind"] == "sibling":
            row["why"] = r["why"]
    for h in plan.get("holds", {}).get("rows") or ():
        put(
            h["id"],
            fmt.Place(
                file=h["file"],
                line=h.get("line"),
                name=h["name"],
                mechanism=h["why"],
                test=ps._is_test(h["file"]),
            ),
            "forced",
            [h["step"]],
        )
        row = out.get(
            _anchor(
                fmt.Place(
                    file=h["file"], line=h.get("line"), name=h["name"], mechanism=""
                )
            )
        )
        if row is not None:
            row["why"] = h["why"]
    # A place inside the code a step changes (a declaration of a file the
    # step targets, a member of a class it targets) is part of that step:
    # the step's own work, not a place to re-test or to clear.
    inside = {}
    for ident, state in session["edits"].items():
        if _adds_beside(state):
            continue
        for node in state.get("seeds") or ():
            inside.setdefault(node, set()).add(ident)
    # What a step itself names: the declarations it narrows to (its seeds
    # when it names parts or targets one declaration), and all it holds when
    # it takes the code away (remove, move, replace). The answer lists these
    # by name; the rest a step holds is only the code around them.
    named, names = set(), {}
    for ident, state in session["edits"].items():
        if state["edit"]["op"] in _TAKES_AWAY:
            named |= set(state.get("held") or ())
            named |= set(state.get("seeds") or ())
            continue
        said = [p.rsplit(".", 1)[-1] for p in state["edit"].get("parts") or ()]
        if not said and not state["root"].get("file_node"):
            said = [(state["root"].get("name") or "").rsplit(".", 1)[-1]]
        names[ident] = {n for n in said if n}

    def is_named(row, node, steps):
        return node in named or any(
            (row["place"].name or "").rsplit(".", 1)[-1] in names.get(i, ())
            for i in steps
        )

    for row in out.values():
        steps = inside.get(row["node"])
        if steps and not row["auto"]:
            row["auto"] = "covered"
            row["inside"] = sorted(steps)
            row["steps"] |= steps
        if row.get("inside") and is_named(row, row["node"], row["inside"]):
            row["named"] = True
            # A part the step names is the step's own change, as its
            # target is: the answer names it with the step.
            if row["auto"] == "covered":
                row["auto"] = "step"
    # Every declaration a step holds is a place of the plan, whether or not
    # another step reaches it: the step's own code, listed so the plan
    # says which of it the change touches.
    seen = {row["node"] for row in out.values() if row["node"]}
    for ident, state in session["edits"].items():
        if _adds_beside(state):
            continue
        for node, held in (state.get("held") or {}).items():
            if node in seen:
                continue
            seen.add(node)
            place = fmt.Place(
                file=held["file"],
                line=held.get("line"),
                name=held.get("name") or held["file"],
                mechanism="",
                test=ps._is_test(held["file"]),
            )
            key = _anchor(place)
            if key in out:
                continue
            out[key] = {
                "place": place,
                "kind": "step",
                "steps": {ident},
                "auto": "covered",
                "inside": [ident],
                "node": node,
            }
            if is_named(out[key], node, [ident]):
                out[key]["named"] = True
                out[key]["auto"] = "step"
    settled = _flow_settled(plan, out)
    if plan.get("flows"):
        plan["flows"]["settled"] = [
            {
                "place": key,
                "file": out[key]["place"].file,
                "line": out[key]["place"].line,
                "name": out[key]["place"].name,
                "kind": out[key]["kind"],
                "how": out[key]["place"].mechanism or "",
                "steps": sorted(out[key]["steps"]),
                "flows": flows,
            }
            for key, flows in sorted(settled.items())
        ]
    for key in settled:
        del out[key]
    return out


# Places a rule or a use reaches that the plan's flows can settle.
_SETTLE_KINDS = ("stated", "retest")
# Statements that reach code doing the same thing as the step (writing the
# same data, another implementation, another user of what the step uses):
# the question there is whether to make the same change, which no flow's
# behaviour answers.
_SAME_THING = ("seam", "peers", "every")


def _flow_settled(plan, rows):
    """``{anchor: flows}`` of the places the plan leaves alone flow by flow
    (``_refresh_flows``): a place a rule or a changed use reaches, that no
    step covers, run by at least one flow and only by flows the plan's
    layer leaves as they are (same signature, no changed code run, no
    changed data read, walked to the end), when every flow of the
    checkout was walked. A place reached as code doing the same thing as a
    step (``_SAME_THING``) stays: whether to repeat the change there is not
    a question of behaviour."""
    flows = plan.get("flows") or {}
    marks = flows.get("marks")
    if not marks or not flows.get("whole") or flows.get("key") != _overlay_key(plan):
        return {}
    out = {}
    for key, row in rows.items():
        if row["kind"] not in _SETTLE_KINDS or row["auto"] or row.get("node") is None:
            continue
        if row.get("statements", set()) & set(_SAME_THING):
            continue
        if row.get("asked") in ("child", "unchecked"):
            # Data reached without running the changed code: what the flow
            # runs is the question, not its answer.
            continue
        found = marks.get(row["node"])
        if found and all(m is None for m in found):
            out[key] = len(found)
    return out


async def _refresh_flows(plan):
    """The marks the plan's layer gives each flow, by the declarations each
    runs (``layer_checks.flow_changes``), read again once the layer is
    written for new proposed code (``_overlay_key``)."""
    from . import layer_checks

    key = _overlay_key(plan)
    if (plan.get("flows") or {}).get("key") == key:
        return
    plan["flows"] = {"key": key}
    if not _overlay(plan):
        return
    try:
        found = await layer_checks.flow_changes(
            plan["service"],
            pl.layer_id(plan["plan_id"], plan["branch"]),
            node_marks=True,
        )
    except Exception:  # noqa: BLE001 - settles places, never a failure
        return
    plan["flows"] = {
        "key": key,
        "marks": found.get("node_marks") or {},
        "whole": found.get("whole", False),
    }


def _overlay_key(plan, items=None):
    """What the plan's proposed code is, as a key: it changes when the
    snapshot or a step's operation, target or links change."""
    items = _overlay(plan) if items is None else items
    return json.dumps(
        [plan["snapshot_id"]]
        + [[e["step"], e["op"], e.get("target"), e.get("links")] for e in items],
        sort_keys=True,
        default=str,
    )


async def _refresh_holds(plan):
    """What the proposed code makes change through what classes hold
    (``plan_overlay.holds``), read again only when the overlay or the
    snapshot changes."""
    await _refresh_siblings(plan)
    items = _overlay(plan)
    key = _overlay_key(plan, items)
    cached = plan.get("holds") or {}
    if cached.get("key") == key:
        # What the steps say is read again on its own key: the working copy
        # of a changed check may have moved.
        await _refresh_stated(plan)
        return
    rows = []
    if items:
        try:
            rows = await ov.holds(
                plan["service"], items, plan["repo_url"], plan["snapshot_id"]
            )
        except Exception:  # noqa: BLE001 - an addition to the walk, never a failure
            rows = []
    plan["holds"] = {"key": key, "rows": rows}
    await _refresh_stated(plan)


async def _refresh_siblings(plan):
    """Places doing the same job as a step's code with no step of their
    own (``rounds.peers``): code reading or writing the data the goal is
    about the way a step's code does, and other implementations of an
    interface method a step's code or a held place implements. No link
    from the change reaches them, so the graph cannot say whether the same
    change belongs there: each is a place to decide (``"sibling"``). Read
    again only when the steps' code, the goal's data or the snapshot
    changes."""
    if "session_id" not in plan:
        return
    session = ps._session(plan["service"], plan["session_id"])
    prior = plan.get("siblings") or {}
    seeds = {}
    for ident, state in session["edits"].items():
        if state["edit"]["op"] == "add":
            continue
        for node in state.get("seeds") or ():
            seeds.setdefault(node, set()).add(ident)
    # A step on a place listed as doing the same work repeats the change
    # there: the pieces it shares are not new places doing the change's
    # work, so they are not looked for from it (else each answer opens
    # more).
    listed = set(prior.get("listed") or ())
    pattern_seeds = {
        n
        for ident, state in session["edits"].items()
        if state["edit"]["op"] != "add"
        and not ({state["root"].get("id")} | set(state.get("seeds") or ())) & listed
        for n in state.get("seeds") or ()
    }
    about = sorted(plan.get("about") or ())
    # Places a step provably breaks are part of the change: another
    # implementation of the same interface method does the same job.
    held = sorted(
        {h["id"] for h in (plan.get("holds") or {}).get("rows") or ()}
        | {
            r["node"]
            for r in _reached(plan).values()
            if r["kind"] in ("forced", "member") and isinstance(r.get("node"), str)
        }
    )
    # A type that gains or changes members: code loading it for a later
    # save must load them too.
    shaped = {
        state["root"].get("id")
        for state in session["edits"].values()
        if state["root"].get("id")
        and (
            state["edit"]["op"] in ("add", "change_signature")
            or state["edit"].get("aspect") == "signature"
            or state["edit"].get("parts")
        )
    }
    shaped |= {
        n
        for state in session["edits"].values()
        if state["edit"]["op"] == "add"
        for n in state.get("seeds") or ()
    }
    adds = await _added_uses(plan, session)
    key = "|".join(
        [
            plan["snapshot_id"],
            *(",".join(sorted(x)) for x in (seeds, about, held, adds, shaped)),
            ",".join(
                sorted(
                    n
                    for n, made in rounds.boundary_decisions(plan).items()
                    if made.get("verdict") == "not_same"
                )
            ),
        ]
    )
    if prior.get("key") == key:
        return
    steps = sorted({i for idents in seeds.values() for i in idents})
    found, rows = [], []
    if seeds:
        # Code in other files using the same few pieces as the step's code
        # (functions, values, types, stored data), or the pieces a step
        # adds: it does the same job by another path.
        try:
            async with plan["service"].driver.session(
                database=plan["service"].database, default_access_mode="READ"
            ) as s:
                rows = (
                    await br._same_pattern(
                        s,
                        pattern_seeds,
                        plan["repo_url"],
                        plan["snapshot_id"],
                        adds=adds,
                    )
                    if pattern_seeds
                    else []
                )
        except Exception:  # noqa: BLE001 - an addition to the plan, never a failure
            rows = []
        rows = [r for r in rows if r.get("line")]
        # When the goal names its data, code doing the same work is code
        # working on that data.
        try:
            keep = await rounds.on_goal_data(
                plan["service"], {r["id"] for r in rows}, set(about), set(seeds)
            )
        except Exception:  # noqa: BLE001 - an addition to the plan, never a failure
            keep = {r["id"] for r in rows}
        pattern = [
            {**r, "why": "does the same work: " + br.same_work(r)}
            for r in rows
            if r["id"] in keep
        ]
        try:
            found += await rounds.peers(
                plan["service"],
                plan["repo_url"],
                plan["snapshot_id"],
                set(about),
                set(seeds),
                set(held),
            )
        except Exception:  # noqa: BLE001, S110 - an addition to the plan, never a failure
            pass
        found += pattern
    try:
        # A member that stays out of its table on purpose (the agent's
        # answer to a "stored in" line) is never saved: no save drops it.
        kept_out = await _tables_kept_out(plan)
        found += await rounds.round_trips(
            plan["service"], shaped, set(seeds), kept_out=kept_out
        )
    except Exception:  # noqa: BLE001, S110 - an addition to the plan, never a failure
        pass
    seen = set()
    found = [r for r in found if not (r["id"] in seen or seen.add(r["id"]))]
    plan["siblings"] = {
        "key": key,
        "listed": sorted(listed | {r["id"] for r in rows}),
        "rows": [
            {
                "id": r["id"],
                "file": r["file"],
                "line": r["line"],
                "name": r["name"],
                "steps": steps,
                "why": r["why"],
            }
            for r in found
        ],
    }


async def _added_uses(plan, session):
    """Element ids of the existing code the plan's steps say their code
    will use (``uses``) that the step's own code does not call yet: the new
    behaviour a step adds (``blast_radius._same_pattern`` ``adds``)."""
    out = set()
    for c in _changes(plan):
        if c["op"] == "add" or not c.get("uses"):
            continue
        seeds = set((session["edits"].get(c["id"]) or {}).get("seeds") or ())
        for name in c["uses"][:8]:
            _, found = await ov.lookup(
                plan["service"], str(name), plan["repo_url"], plan["snapshot_id"]
            )
            out |= set(found or ()) - seeds
    if not out:
        return out
    called = await _read(
        plan["service"],
        br._CALLS_ANY_FROM,
        ids=sorted(
            {s for st in session["edits"].values() for s in st.get("seeds") or ()}
        ),
        adds=sorted(out),
    )
    return out - {r["id"] for r in called}


def _statement_words(x):
    words = {
        "users": "changes what it uses",
        "seam": "shares data, a contract or an interface with",
        "range": "says what it returns or answers changes",
        "failure": "says how it fails or what it refuses changes",
        "effects": "says what it writes, sends or deletes changes",
        "order": "says when it runs, or what runs before it, changes",
        "input": "says it needs more from what it is given",
        "every": "says the change applies to every user of",
        "peers": "will use",
    }[x["kind"]]
    if x.get("child"):
        words = f"makes {x.get('check')} guard the rows it loads"
    if x.get("lost"):
        words = (
            f"removes {x.get('check')}, a check on what it is given"
            if x.get("removed")
            else f"changes {x.get('check')}, a check on what it is given"
        )
    if x["kind"] == "input" and x.get("engine"):
        words = f"makes new behaviour depend on {x.get('part')}"
    if x["kind"] == "every":
        words += f" {x.get('of')}"
    if x["kind"] == "peers":
        words += (
            f" {', '.join(x.get('of') or ())}, which this code already uses: "
            "change it, reuse it, or rule it out"
        )
    return words


# What an add step calls a type's member.
_MEMBER_KINDS = ("field", "member", "property", "attribute", "column", "prop")
_TYPE_LABELS = ("Class", "Struct", "Interface", "TypeAlias", "Type", "Enum")


async def _callable_uses(plan, uses):
    """Of a step's ``uses``, the names that are not types: code, data or
    contracts the new code calls or reads. A name the graph does not hold
    is kept (the plan may add it)."""
    out = []
    for name in uses:
        _, found = await ov.lookup(
            plan["service"], str(name), plan["repo_url"], plan["snapshot_id"]
        )
        if found:
            rows = await _read(
                plan["service"],
                _ONLY_TYPES,
                ids=sorted(found),
                labels=list(_TYPE_LABELS),
                name=str(name),
            )
            if rows and rows[0]["types"]:
                continue
        out.append(name)
    return out


_ONLY_TYPES = (
    "UNWIND $ids AS i MATCH (n) WHERE elementId(n) = i "
    "AND any(l IN labels(n) WHERE l IN $labels) AND NOT n:DbTable "
    "AND (n.name = $name OR n.name ENDS WITH '.' + $name "
    "OR n.qualified_name = $name) "
    "RETURN count(n) AS types"
)


async def _refresh_stated(plan):
    """The places the plan's statements reach (``plan_statements``), read
    again only when the statements, their steps or the snapshot change.
    Each row is one place, with the step, the statement and the link it is
    reached through (``via``)."""
    if "session_id" not in plan:
        plan["stated"] = {"key": None, "rows": []}
        return
    session = ps._session(plan["service"], plan["session_id"])
    wanted = []
    for c in _changes(plan):
        try:
            said = st.parse(c.get("exactly"))
        except ValueError:
            continue
        state = session["edits"].get(c["id"])
        if not state:
            continue
        if c.get("op") == "modify" and c.get("aspect") == "behaviour":
            # The graph, not the step, answers who sees a difference.
            said = [{"kind": "users"}, *said]
        # Where the change starts is the graph's too: code on the same seam
        # as what any step changes is reached, whatever the step targets.
        said = [{"kind": "seam"}, *said]
        # New behaviour or new code that uses existing code: the code that
        # already uses it is where the same thing is done today. A design
        # that adds its own way must say what happens to the old one.
        # A type the new code only holds or passes (a field of that type)
        # is not something it calls: the type's users do other jobs.
        called = await _callable_uses(plan, c.get("uses") or ())
        if called:
            said.append({"kind": "peers", "of": sorted(called)})
        for x in said:
            if x["kind"] in st.REACHING:
                wanted.append((c["id"], x, sorted(state.get("seeds") or ())))
    # A step changing or removing a check asks where outside input reaches
    # it (``_lost_checks``): its kind of change is part of what is read.
    lost = [
        [
            c["id"],
            c.get("op"),
            (session["edits"].get(c["id"]) or {}).get("checked_before"),
            (session["edits"].get(c["id"]) or {}).get("children"),
        ]
        for c in _changes(plan)
    ]
    key = json.dumps(
        [
            plan["snapshot_id"],
            [[i, x, ids] for i, x, ids in wanted],
            lost,
            _working_stamps(plan, session, [c for c, _, ids, _ in lost if ids]),
        ],
        sort_keys=True,
        default=str,
    )
    cached = plan.get("stated") or {}
    if cached.get("key") == key:
        return
    rows, proven = [], []
    # What each step says changes besides who uses it: the users the value
    # flow proves see none of that are left out (``_sorted_users``).
    stated = {}
    # Steps that change a check on what their code is given (``failure``
    # with ``part``): the parameter it checks, and whether that is all the
    # step says (then who calls it is decided by where those values start,
    # not call by call).
    checked, check_only, guards = {}, set(), {}
    # Code any step changes: where history ties a traced entry's file to
    # it, that entry comes first within its rank (``_CHANGED_WITH_FROM``).
    edited = set()
    # Callers a check step's trace decided, by step: its re-test list of
    # callers adds nothing to where their values start.
    traced = {}
    for c in _changes(plan):
        try:
            said = st.parse(c.get("exactly"))
        except ValueError:
            continue
        stated[c["id"]] = [x["kind"] for x in said]
        edited |= set((session["edits"].get(c["id"]) or {}).get("seeds") or ())
        checks = [x for x in said if x["kind"] == "failure" and x.get("part")]
        if checks:
            checked[c["id"]] = str(checks[0]["part"])
            if len(checks) == len(said):
                check_only.add(c["id"])
        if any(x["kind"] == "failure" for x in said):
            state = session["edits"].get(c["id"]) or {}
            for seed in state.get("seeds") or ():
                guards[seed] = c.get("target") or c["id"]
    service, repo, snap = plan["service"], plan["repo_url"], plan["snapshot_id"]
    for ident, x, ids in wanted:
        try:
            if x.get("part"):
                facts = await _seam_facts(plan, ids)
                part = str(x["part"]).rsplit(".", 1)[-1]
                ids = [
                    f["id"]
                    for f in facts
                    if (f["name"] or "") == part
                    or (f["name"] or "").endswith("." + part)
                ] or ids
            of_ids = []
            if x["kind"] == "every":
                _, of_ids = await ov.lookup(service, str(x["of"]), repo, snap)
                if not of_ids:
                    continue
            if x["kind"] == "peers":
                for name in x["of"]:
                    _, found = await ov.lookup(service, str(name), repo, snap)
                    of_ids += found or []
                if not of_ids:
                    continue
            async with service.driver.session(
                database=service.database, default_access_mode="READ"
            ) as s:
                outside = []
                found = await st.reached(s, x, ids, of_ids, repo, snap, outside)
            proven += [{**r, "step": ident, "statement": x} for r in outside]
            entries = []
            part = (
                x.get("part")
                if x["kind"] == "failure"
                else (
                    checked.get(ident)
                    if x["kind"] == "users" and ident in check_only
                    else None
                )
            )
            if part:
                entries, settled, callers = await _check_origins(
                    plan, ids, str(part), guards, edited
                )
                traced.setdefault(ident, set()).update(callers)
                if x["kind"] == "users":
                    # The step's failure statement lists where the values
                    # come in; its users add nothing to that.
                    entries = []
                proven += [{**r, "step": ident, "statement": x} for r in settled]
                found = [
                    r
                    for r in found
                    if r.get("link") not in ("CALLS", "REFERENCES_FUNCTION")
                ]
            if x["kind"] in ("users", "range", "failure"):
                # Who uses the changed code, and the callers a changed
                # answer or check reaches, are sorted by what each does
                # with the call; ``input`` callers must give more whatever
                # they do with its answer.
                cleared = []
                found = await _sorted_users(
                    plan,
                    found,
                    ids,
                    said=stated.get(ident, ()) if x["kind"] == "users" else [x["kind"]],
                    proven=cleared,
                    # A failure is exact: a caller that only hands it on is
                    # replaced by its callers, where it is handled.
                    follow=x["kind"] in ("users", "failure"),
                    answer=x.get("answer") if x["kind"] == "range" else None,
                )
                proven += [{**r, "step": ident, "statement": x} for r in cleared]
            found = entries + found
        except Exception:  # noqa: BLE001 - a statement's reach, never a failure
            continue
        # What the new code will use is asked about only where few other
        # places use it: a piece used everywhere is a hub, and its users say
        # nothing about this change (``PEERS_ASKED``).
        users_of = {}
        if x["kind"] == "peers":
            for r in found:
                if r.get("file") and not ps._is_test(r["file"]):
                    users_of.setdefault(r.get("via"), set()).add(r["id"])
        for r in found:
            if not r.get("file") or r["id"] in ids:
                continue
            given = (
                st.gives(
                    r.get("passes"),
                    x.get("part"),
                    r.get("callee_signature"),
                    r.get("callee_kind"),
                )
                if x["kind"] in ("range", "input")
                else None
            )
            r = {
                k: v
                for k, v in r.items()
                if k not in ("passes", "callee_signature", "callee_kind", "data")
            }
            if given:
                r["gives"] = f"{given} {str(x['part']).rsplit('.', 1)[-1]}"
            if (
                x["kind"] == "peers"
                and not ps._is_test(r["file"])
                and len(users_of.get(r.get("via"), ())) <= PEERS_ASKED
            ):
                r["asked"] = "uses"
            rows.append(
                {**r, "step": ident, "statement": x, "tier": st.tier(x["kind"])}
            )
    rows += await _missing_inputs(plan, session)
    rows += await _lost_checks(plan, session)
    rows += await _child_reads(plan, session)
    # A place one statement of a step clears and another reaches stays to
    # decide: it is proven unaffected only by everything the step says.
    reached_by = {(r["step"], r["id"]) for r in rows}
    proven = [r for r in proven if (r["step"], r["id"]) not in reached_by]
    await _covering_tests(plan, rows)
    plan["stated"] = {
        "key": key,
        "rows": rows,
        "proven": proven,
        "traced": {k: sorted(v) for k, v in traced.items()},
    }


# What code past a request entry does with what it was given, within three
# calls: stores it (a table or a column written), or sends it to another
# service (a request or a message out).
_ENTRY_EFFECTS = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "RETURN id, "
    "EXISTS { MATCH (d)-[:CALLS*0..3]->()-[:WRITES|WRITES_COLUMN]->(v) "
    "WHERE v:DbTable OR v:DbColumn OR v:Datastore } AS stores, "
    "EXISTS { MATCH (d)-[:CALLS*0..3]->()-[:SENDS_VALUE|PUBLISHES|REQUESTS]->() } "
    "AS sends"
)


# One row per route a handler serves: a file registering several routes
# (handlers written in place) is entered at each route's line, past the
# checks that route's own middleware runs.
_APPLIED_ENTRY = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (d)-[k:HANDLES|CONSUMES]->(c:Contract) "
    "WHERE NOT d:File OR (k.middleware IS NOT NULL "
    "AND any(m IN k.middleware WHERE m IN $checks)) "
    "WITH d, k, c "
    "RETURN elementId(d) AS id, coalesce(d.file_path, d.path) AS file, "
    "CASE WHEN d:File THEN c.name ELSE d.name END AS name, d.kind AS kind, "
    "CASE WHEN d:File THEN k.line ELSE d.start_line END AS line, "
    "collect(DISTINCT c.name) AS serves"
)


async def _applied_entries(plan, ids):
    """The handlers the checks ``ids`` are applied to rather than called
    from (``blast_radius._guard_decorated``, ``_guard_middleware``,
    ``_guard_wrapped``), as origin rows of the input they take."""
    repo, snap = plan["repo_url"], plan["snapshot_id"]

    async def read(tx):
        found = set(await br._guard_decorated(tx, ids, repo, snap))
        found |= set(await br._guard_middleware(tx, ids, repo, snap))
        found |= set(await br._guard_wrapped(tx, ids, repo, snap))
        if not found:
            return []
        checks = [
            r["name"]
            for r in await br._rows(
                tx,
                "UNWIND $ids AS id MATCH (g) WHERE elementId(g) = id "
                "RETURN g.qualified_name AS name",
                ids=list(ids),
            )
        ]
        return await br._rows(
            tx,
            _APPLIED_ENTRY,
            ids=sorted(found),
            checks=checks,
            repo_url=repo,
            snapshot_id=snap,
        )

    rows = await br._in_read(plan["service"], 20, read)
    return [
        {
            **r,
            "origin": st.ORIGIN_SERVES,
            "origin_rank": 0,
            "changed_with": 0,
        }
        for r in rows
        if r.get("file")
    ]


async def _lost_checks(plan, session):
    """Where outside input reaches a check a step removes or changes. A step
    on code that checks what it is given today (``checked_before``: a
    declaration ``blast_radius._is_check`` finds refusing on what it takes)
    changes what every path through it lets in, whatever the step says it
    does. Each place a request, an RPC call or a message comes in and hands
    the check its values (``statements.origins``), not passing another
    check the plan changes on the way, is one question: with the check
    gone or weakened, does anything still check what it accepts before it
    is stored, sent on or answered with?"""
    try:
        return await _lost_checks_of(plan, session)
    except Exception:  # noqa: BLE001 - a part of the reach, never a failure
        return []


async def _lost_checks_of(plan, session):
    rows = []
    changes = _changes(plan)
    # Checks other steps state or change: a path passing one is checked by
    # the plan there.
    guards = {}
    for c in changes:
        state = session["edits"].get(c["id"]) or {}
        for seed in state.get("checked_before") or ():
            guards[seed] = c.get("target") or c["id"]
    for c in changes:
        if c.get("op") == "add":
            continue
        ids = list((session["edits"].get(c["id"]) or {}).get("checked_before") or ())
        if not ids:
            continue
        facts = [
            f
            for f in await _seam_facts(plan, ids)
            if f.get("kind") in st.FUNCTION_KINDS
        ]
        if not facts:
            continue
        ids = [f["id"] for f in facts]
        check = next((f["name"] for f in facts if f.get("name")), str(c.get("target")))
        values = []
        for f in facts:
            for n in st.parameter_names(f.get("signature"), f.get("kind")):
                if n not in values:
                    values.append(n)
        traced, _, _ = await _check_origins(
            plan,
            ids,
            "",
            {k: v for k, v in guards.items() if k not in ids},
        )
        entries = [
            r
            for r in traced
            if r["origin"] == st.ORIGIN_SERVES
            and not r["origin_rank"]
            and r.get("file")
            and not ps._is_test(r["file"])
        ]
        # A check applied to handlers (decorator, route middleware, a
        # wrapper or one registered beside them) is run by the framework,
        # not called: the handlers it is applied to are where input comes
        # in past it.
        known = {r["id"] for r in entries}
        entries += [
            r
            for r in await _applied_entries(plan, ids)
            if (r["id"] not in known or r.get("kind") is None)
            and not ps._is_test(r["file"])
        ]
        if not entries:
            continue
        effects = {
            e["id"]: e
            for e in await _read(
                plan["service"], _ENTRY_EFFECTS, ids=sorted({r["id"] for r in entries})
            )
        }
        what = f"{check}({', '.join(values[:3])})" if values else check
        gone = c.get("op") == "remove"
        refuses, dropped = await _refusals(plan, facts)
        named = _named_refusals(c, refuses)
        flag = "unchecked" if len(entries) <= PEERS_ASKED else None
        statement = {
            "kind": "failure",
            "engine": True,
            "lost": True,
            "check": check,
            "removed": gone,
        }
        for r in entries:
            effect = effects.get(r["id"]) or {}
            does = (
                "stores it"
                if effect.get("stores")
                else (
                    "sends it to another service"
                    if effect.get("sends")
                    else "acts on it and answers"
                )
            )
            serves = (
                "from "
                + ", ".join(r["serves"][:3])
                + (f" and {len(r['serves']) - 3} more" if len(r["serves"]) > 3 else "")
            )
            if dropped:
                said = (
                    f"takes input {serves} and {does} after {what}; {check} "
                    f"refused it when {'; '.join(dropped[:3])}, and the "
                    "working copy no longer does: name the step that refuses "
                    "that here now, or why nothing should"
                )
            elif gone:
                said = f"takes input {serves} and now {does} without {what}"
            elif named:
                said = (
                    f"takes input {serves} and {does} after {what}, the only "
                    f"check on this path; {check} refuses it when "
                    f"{'; '.join(named[:3])}, which step {c['id']} names: if "
                    "the step drops that, nothing here refuses it"
                )
            elif refuses:
                said = (
                    f"takes input {serves} and {does} after {what}, the only "
                    f"check on this path; {check} refuses it when "
                    f"{'; '.join(refuses[:3])}: whatever the step drops of "
                    "that, nothing here refuses"
                )
            else:
                said = (
                    f"takes input {serves} and {does} after {what}, the only "
                    f"check on this path: if {check} no longer refuses it, "
                    "nothing here does"
                )
            rows.append(
                {
                    **{k: r.get(k) for k in ("id", "file", "name", "kind", "line")},
                    "step": c["id"],
                    "statement": statement,
                    "tier": "exact",
                    "origin": r["origin"],
                    "origin_rank": 0,
                    "changed_with": r.get("changed_with", 0),
                    "use": said,
                    "asked": flag,
                    "dropped": dropped,
                    "refuses": refuses,
                }
            )
    return rows


# Words every language's conditions use that name no value of their own:
# literals, operators spelled as words, and the object a method runs on.
_NO_VALUE = frozenset(
    "and or not in is if else nil None null undefined true false True False "
    "self this len typeof instanceof new return err error".split()
)


def _words(text):
    """The identifiers in ``text`` of three letters or more."""
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text or ""))


def _dropped_values(row):
    """What the refusals a working copy dropped at a place read that the
    refusals it kept do not: the identifiers only they name, as operands
    (a name called, ``f(...)``, is how a condition reads, not what)."""
    dropped = row.get("dropped") or ()
    kept = [t for t in row.get("refuses") or () if t not in dropped]
    words = set()
    for t in dropped:
        words |= _operands(t)
    for t in kept:
        words -= _words(t)
    return words - _NO_VALUE


def _operands(condition):
    """The identifiers a condition reads: a name it calls (``f(...)``) is
    how it reads, not what."""
    called = set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(", condition))
    return _words(condition) - called - _NO_VALUE


def _named_refusals(step, refuses):
    """The refusals of a check whose own values a step's words name (its
    reason, note, parts or statements): what it says it changes there.
    A value every refusal reads names none of them apart."""
    said = _words(
        json.dumps(
            {k: v for k, v in step.items() if k not in ("id", "op", "target")},
            sort_keys=True,
        )
    )
    reads = [_operands(t) for t in refuses]
    common = set.intersection(*reads) if len(reads) > 1 else set()
    return [t for t, r in zip(refuses, reads) if (r - common) & said]


async def _step_text(plan, step):
    """A step's own words and, where the server has the working copy, the
    code of the declaration it targets there."""
    words = json.dumps(
        {k: v for k, v in step.items() if k not in ("id", "op")}, sort_keys=True
    )
    workspace = getattr(plan["service"], "workspace", None)
    target = str(step.get("target") or "")
    if not workspace or not target:
        return words
    if "::" in target:
        parts = target.split("::")
        file, name = parts[1], (parts[2] if len(parts) > 2 else "")
    else:
        file, _, name = target.partition(":")
    name = step.get("name") or name
    try:
        text = await asyncio.to_thread(
            (Path(workspace) / file).read_text, errors="replace"
        )
    except (OSError, ValueError):
        return words
    code = result_use_mod.declaration_text(file, text, name) if name else None
    return words + "\n" + (code or "")


def _working_stamps(plan, session, step_ids):
    """When the working copy's files that the steps ``step_ids`` change were
    last written: what a changed check still refuses is read from them
    (``_refusals``), so an edit there is read again. A step's files are
    those of the declarations it holds (its target may be a bare name)."""
    workspace = getattr(plan["service"], "workspace", None)
    if not workspace or not step_ids:
        return []
    steps = _steps(plan)
    files = []
    for ident in step_ids:
        held = (session["edits"].get(ident) or {}).get("held") or {}
        named = [h.get("file") for h in held.values() if h.get("file")]
        if not named:
            # ``file:Name`` or a qualified name (``repo::file::Name::digest``).
            target = str((steps.get(ident) or {}).get("target") or "")
            named = [
                target.split("::")[1] if "::" in target else target.partition(":")[0]
            ]
        files += [f for f in named if f not in files]
    stamps = []
    for file in files:
        try:
            stat = (Path(workspace) / file).stat()
        except (OSError, ValueError):
            continue
        stamps.append([file, stat.st_mtime_ns, stat.st_size])
    return stamps


async def _refusals(plan, facts):
    """``(refuses, dropped)`` for the checks a step changes: when each
    refuses its caller as indexed (``result_use.refusal_conditions``), and
    which of those the working copy (the code being written, where the
    server has one) no longer has. A check whose refusals all stand but
    whose lines are gone names the lines it lost instead."""
    workspace = getattr(plan["service"], "workspace", None)
    refuses, dropped = [], []
    for f in facts:
        file, code = f.get("file"), f.get("code") or ""
        before = result_use_mod.refusal_conditions(file, code) or []
        refuses += [t for t in before if t not in refuses]
        if not workspace or not file:
            continue
        try:
            text = await asyncio.to_thread(
                (Path(workspace) / file).read_text, errors="replace"
            )
        except OSError:
            continue
        now = result_use_mod.declaration_text(file, text, f.get("name"), code)
        after = result_use_mod.refusal_conditions(file, now or "") or []
        lost = [t for t in before if t not in after]
        if not lost and now is not None:
            kept = {" ".join(line.split()) for line in now.splitlines()}
            lost = [
                " ".join(line.split())
                for line in code.splitlines()
                if "(" in line and " ".join(line.split()) not in kept
            ][:3]
        dropped += [t for t in lost if t not in dropped]
    return refuses, dropped


# Functions reading a key column of rows that point at the checked rows,
# that take parameters: the key they read the rows by can be given them.
_KEY_READERS = (
    "UNWIND $columns AS col "
    "MATCH (k:DbColumn {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "qualified_name: col})<-[e:READS_COLUMN]-(r) "
    "WHERE r.kind IN $function_kinds AND r.file_path IS NOT NULL "
    "RETURN DISTINCT col, elementId(r) AS id, r.name AS name, "
    "r.signature AS signature, r.kind AS kind, r.file_path AS file, "
    "r.start_line AS line, e.line AS read, e.filters AS filters, "
    "r.source_code AS code, "
    "coalesce(r.source_start_line, r.start_line) AS start"
)
# Code writing rows that point at a guarded row: rows it writes naming the
# key column, and rows it writes without the columns being known (a whole
# object spread into an insert, a row built elsewhere), which may set the
# key. Writing such a row under a key from outside attaches data to, or
# changes data under, a row the caller may not reach.
_KEY_WRITERS = (
    "UNWIND $columns AS col "
    "MATCH (k:DbColumn {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "qualified_name: col}) "
    "CALL (k) { "
    "MATCH (k)<-[e:WRITES_COLUMN]-(r) RETURN r, e "
    "UNION "
    "MATCH (k)<-[:HAS_COLUMN]-(:DbTable)<-[e:WRITES]-(r) "
    "WHERE coalesce(e.columns_resolved, false) = false RETURN r, e } "
    "WITH col, r, e WHERE r.kind IN $function_kinds AND r.file_path IS NOT NULL "
    "RETURN DISTINCT col, elementId(r) AS id, r.name AS name, "
    "r.signature AS signature, r.kind AS kind, r.file_path AS file, "
    "r.start_line AS line, e.line AS read"
)
_ENTRY_SERVES = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (d)-[:HANDLES|CONSUMES]->(c:Contract) "
    "RETURN id, collect(DISTINCT c.name) AS serves"
)


async def _child_reads(plan, session):
    """Where outside input gives the key of rows pointing at the rows a
    step's check guards. A step making code check the rows it loads guards
    those rows, not rows of other tables pointing at them by a key the
    schema declares (``blast_radius._child_keys``): code reading those by
    the key never loads the guarded row. Each place a request, an RPC call
    or a message comes in and hands its input to code reading such rows by
    a key it is given (``statements.origins`` from the readers), without
    passing the check, is asked; the places reaching the same rows are one
    question, naming the readers."""
    try:
        return await _child_reads_of(plan, session)
    except Exception:  # noqa: BLE001 - a part of the reach, never a failure
        return []


async def _child_reads_of(plan, session):
    rows = []
    service, repo, snap = plan["service"], plan["repo_url"], plan["snapshot_id"]
    for c, children, guards in _guarding_steps(plan, session):
        keys = {x["column"]: x["key"] for x in children}
        checks = list(dict.fromkeys(x.get("check") for x in children if x.get("check")))
        check = " or ".join(checks[:3]) or str(c.get("target"))
        readers = [
            r
            for r in await _read(
                service,
                _KEY_READERS,
                columns=sorted(keys),
                function_kinds=list(st.FUNCTION_KINDS),
                repo_url=repo,
                snapshot_id=snap,
            )
            if not ps._is_test(r["file"]) and st._takes_parameters(r.get("signature"))
        ]
        # A writer is given the row it writes, the key among it: any of
        # its arguments may carry the key.
        writers = [
            {**r, "writes": True}
            for r in await _read(
                service,
                _KEY_WRITERS,
                columns=sorted(keys),
                function_kinds=list(st.FUNCTION_KINDS),
                repo_url=repo,
                snapshot_id=snap,
            )
            if not ps._is_test(r["file"]) and st._takes_parameters(r.get("signature"))
        ]
        readers += writers
        if not readers:
            continue
        # A reader reads the rows by its key when the call reading the key
        # column picks rows by it and is given a value from the reader's
        # own parameters: those
        # are the inputs followed to where they come in. A read given none
        # (all rows, or rows by a key the reader finds itself) is no read
        # by a key from outside.
        key_of, positions = {}, {}
        for r in readers:
            if r.get("filters") is False:
                # SQL the reader runs names the key column but picks no
                # rows by it (it lists or joins on it).
                continue
            given = None
            if r.get("writes"):
                pass
            elif r.get("read") and r.get("code") and r.get("start"):
                given = syntax_mod.row_parameters(
                    r["file"], r["code"], r["read"] - r["start"]
                )
            if given is not None and not given:
                continue
            key_of.setdefault(r["id"], []).append(keys[r["col"]])
            if given is None:
                positions[r["id"]] = None
            elif positions.get(r["id"], set()) is not None:
                positions[r["id"]] = positions.get(r["id"], set()) | given
        ids = sorted(key_of)
        name_of = {r["id"]: r for r in readers}
        written = {r["id"] for r in writers}
        entries = []
        async with service.driver.session(
            database=service.database, default_access_mode="READ"
        ) as s:
            serving = {
                r["id"]: r["serves"]
                for r in await (await s.run(_ENTRY_SERVES, ids=ids)).data()
            }
            # A reader that serves takes the key from outside itself.
            entries += [
                {
                    **{
                        k: name_of[i].get(k)
                        for k in ("id", "file", "name", "kind", "line")
                    },
                    "serves": serves,
                    "reader": i,
                }
                for i, serves in serving.items()
                if i in key_of
            ]
        # Each reader is traced on its own, so each place names the rows it
        # reaches through it; the traces are read side by side.
        limit = asyncio.Semaphore(_READER_TRACES)

        async def trace(i):
            async with limit:
                return await _reader_origins(service, i, positions.get(i), repo, snap)

        for i, traced in zip(ids, await asyncio.gather(*(trace(i) for i in ids))):
            # A place every way from which passes the code of a step
            # guarding the same rows is checked there.
            entries += [
                {**e, "reader": i}
                for e in traced["entries"]
                if e["origin"] == st.ORIGIN_SERVES
                and not all(t & guards for t in e.get("trails") or ())
                and e.get("file")
                and not ps._is_test(e["file"])
            ]
        statement = {
            "kind": "failure",
            "engine": True,
            "child": True,
            "check": check,
        }
        # The places are where the key comes in (the routes, handlers and
        # consumers); one question per rows reached, naming the code that
        # reaches them: a check on those rows answers for every place. A
        # place reaching rows of several tables is asked with the rows most
        # places reach, so the questions stay one per table.
        first, through = {}, {}
        for e in entries:
            first.setdefault(e["id"], e)
            through.setdefault(e["id"], []).append(e["reader"])
        keys_at = {
            ident: sorted({k for r in dict.fromkeys(through[ident]) for k in key_of[r]})
            for ident in first
        }
        reach = Counter(k for ks in keys_at.values() for k in ks)
        read_at, by_rows = {}, {}
        for ident, e in first.items():
            readers_here = list(dict.fromkeys(through[ident]))
            read = min(keys_at[ident], key=lambda k: (-reach[k], k))
            read_at[ident] = read
            group = by_rows.setdefault(read, {"serves": [], "readers": []})
            group["serves"] += [x for x in e["serves"] if x not in group["serves"]]
            group["readers"] += [r for r in readers_here if r not in group["readers"]]

        def listed(names):
            return ", ".join(names[:3]) + (
                f" and {len(names) - 3} more" if len(names) > 3 else ""
            )

        for ident, e in first.items():
            group = by_rows[read_at[ident]]
            # Code at a file's top level (a handler written inline where
            # the route is registered) is named by what it serves, not by
            # the file's path again.
            named = e.get("name")
            if e.get("serves") and named in (None, e.get("file")):
                named = ", ".join(e["serves"][:2])
            rows.append(
                {
                    **{k: e.get(k) for k in ("id", "file", "kind", "line")},
                    "name": named,
                    "step": c["id"],
                    "statement": statement,
                    "tier": "exact",
                    "origin": st.ORIGIN_SERVES,
                    "origin_rank": 0,
                    "use": f"input from {listed(group['serves'])} reaches "
                    f"{listed([name_of[r]['name'] for r in group['readers']])}, "
                    f"{'reading or writing' if written & set(group['readers']) else 'reading'} "
                    f"rows by {read_at[ident]} by it"
                    + (
                        f" (also {', '.join(k for k in keys_at[ident] if k != read_at[ident])})"
                        if len(keys_at[ident]) > 1
                        else ""
                    )
                    + f", without {check}",
                    "asked": "child",
                    "child_key": read_at[ident],
                }
            )
    return rows


def _guarding_steps(plan, session):
    """``[(step, children, guards)]``: the steps whose checks guard rows
    other rows point at (``_child_reads``), taken together where they guard
    the same rows: steps sharing a key column of pointing rows check the
    same rows, so a way passing any of them is checked, and the rows read
    without all of them are one question, not one a step. ``guards`` is
    the code of those steps (code a step adds is in no caller yet: where
    it goes guards nothing); the step named is the first of them."""
    found = []
    for c in _changes(plan):
        state = session["edits"].get(c["id"]) or {}
        # Rows a step it replaced guarded, while it keeps that guard
        # (``_carry_children``).
        carried = (session.get("carried_children") or {}).get(c["id"]) or []
        children = (state.get("children") or []) + carried
        if children:
            seeds = () if c["op"] == "add" else state.get("seeds") or ()
            found.append((c, children, set(seeds)))
    groups = []
    for c, children, seeds in found:
        columns = {x["column"] for x in children}
        joined = [g for g in groups if g["columns"] & columns]
        group = {"step": c, "children": [], "columns": set(), "guards": set()}
        for g in joined:
            groups.remove(g)
            if _step_order(g["step"]) < _step_order(group["step"]):
                group["step"] = g["step"]
            group["children"] += g["children"]
            group["columns"] |= g["columns"]
            group["guards"] |= g["guards"]
        group["children"] += children
        group["columns"] |= columns
        group["guards"] |= seeds
        groups.append(group)
    out = []
    for g in groups:
        first, seen = [], set()
        for x in g["children"]:
            if x["column"] not in seen:
                seen.add(x["column"])
                first.append(x)
        checks = list(dict.fromkeys(x.get("check") for x in g["children"]))
        out.append(
            (
                g["step"],
                [
                    {**x, "check": " or ".join(n for n in checks[:3] if n) or None}
                    for x in first
                ],
                frozenset(g["guards"]),
            )
        )
    return out


def _step_order(c):
    """A step's place in the plan, by the number its id carries."""
    digits = "".join(ch for ch in str(c.get("id")) if ch.isdigit())
    return (int(digits) if digits else 0, str(c.get("id")))


async def _reader_origins(service, ident, positions, repo, snap):
    """``statements.origins`` of one reader of child rows, with the callers
    each way passes (``trails``), kept per database and snapshot: the trace
    reads only the snapshot's graph and is the same whatever step's code
    guards it, so a plan read again (a later step or decision) and every
    step reaching the same reader take the trace already made."""
    memo = _ORIGINS_SEEN.setdefault(service, OrderedDict())
    key = json.dumps(
        [
            repo,
            snap,
            ident,
            None if positions is None else sorted(positions, key=str),
        ],
        default=str,
    )
    if key in memo:
        memo.move_to_end(key)
        return memo[key]
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as tx:
        # The snapshot's rows each trace reads are kept for the next: the
        # readers' callers are much the same.
        with br._snapshot_reads(service, repo, snap):
            traced = await st.origins(tx, [ident], positions, repo, snap, trails=True)
    memo[key] = traced
    while len(memo) > _ORIGINS_KEPT:
        memo.popitem(last=False)
    return traced


# Reader traces read at once (``_child_reads_of``).
_READER_TRACES = 8

# Reader traces kept per database (``_reader_origins``).
_ORIGINS_SEEN = weakref.WeakKeyDictionary()
_ORIGINS_KEPT = 20000


def _export_origins(service, repo, snap, marker):
    """The reader traces kept for one snapshot (``snapshot_store``)."""
    memo = _ORIGINS_SEEN.get(service)
    if not memo:
        return None
    prefix = json.dumps([repo, snap], default=str)[:-1] + ", "
    return {k: v for k, v in list(memo.items()) if k.startswith(prefix)}


def _restore_origins(service, repo, snap, marker, held):
    memo = _ORIGINS_SEEN.setdefault(service, OrderedDict())
    for key, traced in held.items():
        memo.setdefault(key, traced)


snapshot_store.register("reader traces", _export_origins, _restore_origins)


def _whole_header(fact):
    """A declaration's header as written: the stored signature, or, where
    the index cut a long one short (it ends with ``…``), the declaration's
    source, whose head holds every parameter."""
    signature = str(fact.get("signature") or "")
    if signature.rstrip().endswith("…") and fact.get("code"):
        return str(fact["code"])
    return signature


async def _widened_types(plan, fact, signature, changes):
    """``(type name, position)`` for each parameter ``signature`` keeps
    whose written type names a record type it did not name before: a type
    the plan adds (one the snapshot does not hold) or a record type of the
    snapshot (``_RECORD_KINDS``). The changed code then takes what that
    type carries, which callers passing what they pass today give none of
    (``Omit<Filter, 'id'> | LinkedFilter``, ``Deps | LinkedDeps``, an
    interface parameter swapped for a wider one). Language words for
    types (``_TYPE_WORDS``) and names already written are not new."""
    from .shape import _header, _param_types, _split_top, _go

    kind = fact.get("kind")
    old_names = st.parameter_names(_whole_header(fact), kind)
    new_names = st.parameter_names(signature, kind)
    old_h, new_h = _header(_whole_header(fact)), _header(signature)
    if old_h is None or new_h is None:
        return []
    old_params, new_params = _split_top(old_h[1]), _split_top(new_h[1])
    if kind == "Method" and re.search(r"(^|\s)def\s", " " + new_h[0]):
        old_params, new_params = old_params[1:], new_params[1:]
    old_types = _param_types(old_params, _go(old_h[0]))
    new_types = _param_types(new_params, _go(new_h[0]))
    if len(old_names) != len(old_types) or len(new_names) != len(new_types):
        return []
    before = dict(zip(old_names, (t for t, _ in old_types)))
    added = _added_names(changes)
    out = []
    for position, (name, (written, _)) in enumerate(zip(new_names, new_types)):
        if name not in before or not written:
            continue
        fresh = _type_names(written) - _type_names(before[name] or "")
        for word in await _new_record_types(plan, fresh, added):
            out.append((word, position))
    return out


def _added_names(changes):
    return {
        str(c.get("name") or "").rsplit(".", 1)[-1]
        for c in changes
        if c.get("op") == "add"
    }


async def _new_record_types(plan, words, added):
    """The ``words`` naming a record type: one the plan adds (``added``,
    or a name the snapshot does not hold) or a record type of the
    snapshot (``_RECORD_KINDS``)."""
    out = []
    for word in sorted(words):
        if word in added:
            out.append(word)
            continue
        node, found = await ov.lookup(
            plan["service"], word, plan["repo_url"], plan["snapshot_id"]
        )
        if node is None or any(
            f.get("kind") in _RECORD_KINDS
            for f in await _seam_facts(plan, sorted(found or ()))
        ):
            out.append(word)
    return out


async def _widened_members(plan, fact, signature, changes):
    """``(type name, member)`` for each member of a record type that
    ``signature`` (the step's new text of the type) writes with a type
    naming a record type its current text does not (``_new_record_types``):
    the code taking the record then reads what that type carries, which
    callers building the record as they do today give none of. The same
    reading as ``_widened_types``, one level down: a parameter's members
    instead of the parameter."""
    python = str(fact.get("file") or "").endswith((".py", ".pyi"))
    before = _member_types(fact.get("code") or fact.get("signature") or "", python)
    after = _member_types(signature, python)
    added = _added_names(changes)
    out = []
    for name, written in after.items():
        if name not in before:
            continue
        fresh = _type_names(written) - _type_names(before[name])
        for word in await _new_record_types(plan, fresh, added):
            out.append((word, name))
    return out


def _member_types(text, python=False):
    """``{member: written type}`` of a record type's text: the entries of
    its outermost braces (TS/JS ``name?: T``, Go ``Name T `tag```), or a
    Python class body's annotated names (``name: T = default``). Methods,
    embedded types and comments are left out."""
    text = re.sub(r"//[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
    if python:
        text = re.sub(r"#[^\n]*", " ", text)
        entries = [
            line
            for line in text.splitlines()[1:]
            if re.match(r"\s+[A-Za-z_]\w*\s*:", line)
        ]
    else:
        start = text.find("{")
        if start < 0:
            return {}
        depth, end, body = 0, len(text), ""
        for i in range(start, len(text)):
            if text[i] in "{([<":
                depth += 1
            elif text[i] in "})]>" and not (text[i] == ">" and text[i - 1] == "="):
                depth -= 1
                if depth == 0:
                    end = i
                    break
        body = text[start + 1 : end]
        entries, depth, cur = [], 0, []
        for i, ch in enumerate(body):
            if ch in "{([<":
                depth += 1
            elif ch in "})]>" and not (ch == ">" and body[i - 1] == "="):
                depth -= 1
            if depth == 0 and ch in ";,\n":
                entries.append("".join(cur))
                cur = []
            else:
                cur.append(ch)
        entries.append("".join(cur))
    out = {}
    for entry in entries:
        entry = entry.strip()
        m = re.match(r"(?:readonly\s+)?([A-Za-z_$][\w$]*)\??\s*:(?!:)\s*(.+)", entry)
        if m:
            written = m.group(2)
            if python:
                written = written.split("=", 1)[0]
            out[m.group(1)] = written.strip()
            continue
        m = re.match(r"([A-Za-z_]\w*)\s+([^`(][^`]*?)\s*(`.*`)?$", entry)
        if m and not python:
            out[m.group(1)] = m.group(2).strip()
    return out


def _type_names(written):
    """The names a written type uses, its quoted literals and the
    languages' own type words left out."""
    text = re.sub(r"'[^']*'|\"[^\"]*\"|`[^`]*`", " ", written)
    return {
        w.rsplit(".", 1)[-1]
        for w in re.findall(r"[A-Za-z_$][\w$.]*", text)
        if w.rsplit(".", 1)[-1] not in _TYPE_WORDS
    }


# The type words of the focus languages (and their standard generic
# wrappers): naming one adds no data a caller could give.
_TYPE_WORDS = frozenset(
    # TypeScript / JavaScript
    "string number boolean bigint symbol object any unknown never void null "
    "undefined true false keyof typeof readonly infer extends is in "
    "Array ReadonlyArray Record Partial Required Readonly Pick Omit Exclude "
    "Extract NonNullable Promise Map Set WeakMap WeakSet Date Function "
    # Python
    "None str int float bool bytes complex list dict set frozenset tuple "
    "type object Optional Union Any List Dict Set FrozenSet Tuple Type "
    "Callable Iterable Iterator Sequence Mapping Literal Annotated "
    # Go
    "int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 uintptr "
    "float32 float64 complex64 complex128 byte rune error chan func map "
    "struct interface".split()
)


# Kinds of declaration that hold data for code to read: a member added to
# one is a new input to the code that takes it.
_RECORD_KINDS = ("Interface", "TypeAlias", "Struct", "Class", "DataClass", "Type")


async def _missing_inputs(plan, session):
    """Callers that do not pass an input new behaviour depends on. A step
    makes the plan's code depend on a new input when it gives a function a
    header with a parameter its current header lacks, or adds a member to a
    record type that code a step changes takes (in its header, or as a
    member of a type its header takes). Every caller of that code passes no
    such input today, so it keeps the old behaviour: each is one question.
    A caller that only hands its own parameter on at that position gets the
    value from its callers, which are asked instead (up to
    ``st._INPUT_DEPTH`` levels)."""
    try:
        return await _missing_inputs_of(plan, session)
    except Exception:  # noqa: BLE001 - a part of the reach, never a failure
        return []


async def _taking_positions(plan, types, changed):
    """``{function id: position}`` of the ``changed`` code taking one of
    ``types`` (in its header, or as a member of a type its header takes),
    the position being the parameter that carries it."""
    takers = await _read(
        plan["service"],
        st.TAKERS,
        types=types,
        changed=changed,
        repo_url=plan["repo_url"],
        snapshot_id=plan["snapshot_id"],
    )
    at = {}
    for t in takers:
        names = {str(n).rsplit(".", 1)[-1] for n in (t["through"], t["type_name"]) if n}
        at[t["id"]] = st.carrying_position(t["signature"], t["kind"], names)
    return at


async def _missing_inputs_of(plan, session):
    changes = _changes(plan)
    edits = session["edits"]
    seeds = {
        c["id"]: sorted((edits.get(c["id"]) or {}).get("seeds") or ()) for c in changes
    }
    facts = {
        f["id"]: f
        for f in await _seam_facts(plan, sorted({i for v in seeds.values() for i in v}))
    }
    changed = sorted(i for i, f in facts.items() if f.get("kind") in st.FUNCTION_KINDS)
    wanted = []  # (step, input name, function ids, {function id: position})
    defaults = {}  # (step id, input name): the parameter as written, with its default
    saved = []  # (step, type name, {function id: position}): values widened
    for c in changes:
        ids = seeds[c["id"]]
        if c.get("signature"):
            for i in ids:
                f = facts.get(i) or {}
                if f.get("kind") not in st.FUNCTION_KINDS or not f.get("signature"):
                    continue
                old = set(st.parameter_names(_whole_header(f), f["kind"]))
                new = [
                    n
                    for n in st.parameter_names(c["signature"], f["kind"])
                    if n not in old
                ]
                for name in new:
                    # A new parameter with a default says what callers that
                    # do not pass it get: no without is owed for it.
                    text = _param_text(c["signature"], name)
                    if _defaulted(text, name):
                        defaults[(c["id"], name)] = text.strip()
                    wanted.append((c, name, {i: None}, (), ()))
                for name, position in await _widened_types(
                    plan, f, c["signature"], changes
                ):
                    wanted.append((c, name, {i: position}, (), ()))
                    saved.append((c, name, {i: position}, _param_at(f, position)))
            records = [
                i for i in ids if (facts.get(i) or {}).get("kind") in _RECORD_KINDS
            ]
            for i in records if changed else ():
                widened = await _widened_members(
                    plan, facts[i], c["signature"], changes
                )
                if not widened:
                    continue
                at = await _taking_positions(plan, [i], changed)
                if at:
                    wanted.extend((c, name, at, (), ()) for name, _ in widened)
                    saved.extend((c, name, at, member) for name, member in widened)
        # New code (a method, a function) is not a value callers pass in:
        # only a new member of a record is.
        code_kinds = ("method", "function", "func", "constructor", "handler")
        if (
            c.get("op") == "add"
            and c.get("name")
            and c.get("target")
            and str(c.get("kind") or "").lower() not in code_kinds
        ):
            _, found = await ov.lookup(
                plan["service"], str(c["target"]), plan["repo_url"], plan["snapshot_id"]
            )
            owner, _, _ = str(c["name"]).rpartition(".")
            types = [
                f["id"]
                for f in await _seam_facts(plan, sorted(found or ()))
                if f.get("kind") in _RECORD_KINDS
                and not f.get("functions")
                # A name given with its owner (``Type.member``) adds to that
                # type, not to every type the target file holds.
                and (
                    not owner
                    or str(f.get("name") or "").rsplit(".", 1)[-1]
                    == owner.rsplit(".", 1)[-1]
                )
            ]
            if not types or not changed:
                continue
            at = await _taking_positions(plan, types, changed)
            if at:
                members = [
                    str(m["name"]).rsplit(".", 1)[-1]
                    for m in await _read(plan["service"], st.MEMBERS, types=types)
                ]
                names = {
                    str(f.get("name") or "").rsplit(".", 1)[-1]
                    for f in await _seam_facts(plan, types)
                } - {""}
                wanted.append((c, str(c["name"]), at, members, names))
    rows, unsaid = [], []
    for c, name, at, members, type_names in wanted:
        step = c["id"]
        said = str(c.get("without") or "").strip()
        if not said and (step, name) in defaults:
            said = f"takes its default ({defaults[(step, name)]})"
        if said:
            absent = f"step {step} says without {name} its code {said}"
        else:
            # Every caller changing to pass it leaves no call without it.
            if c.get("callers") != "change":
                unsaid.append((step, name))
            absent = await _when_absent(plan, facts, at, name)
        statement = {"kind": "input", "part": name, "engine": True}
        asked, listed, seen, frontier = [], [], set(at), dict(at)
        # Callers that hand the value on, and those some caller above gives
        # it to: a chain that ends at one is where the value comes in.
        forwarders, above = {}, set()
        for _ in range(st._INPUT_DEPTH):
            found = await _read(
                plan["service"],
                st.INPUT_CALLERS,
                ids=sorted(frontier),
                repo_url=plan["repo_url"],
                snapshot_id=plan["snapshot_id"],
            )
            nxt = {}
            for r in found:
                if not r.get("file") or ps._is_test(r["file"]):
                    continue
                above.add(r["callee"])
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                if st.gives(r.get("passes"), name) == "passes":
                    continue
                position = frontier.get(r["callee"])
                handed = _handed(r.get("value_from"), position)
                base = {k: r[k] for k in ("id", "file", "line", "name", "kind", "via")}
                base |= {"step": step, "statement": statement, "tier": "exact"}
                if handed is not None and _rebuilds(r, position, name, members):
                    # It writes a new record out member by member: what it
                    # was handed stops here, without the new member. Handed
                    # the record type itself, it copies one record into
                    # another: carrying the member is the step's follow-on.
                    copies = bool(type_names) and handed == st.carrying_position(
                        r.get("signature"), r.get("kind"), type_names
                    )
                    asked.append(
                        base
                        | {
                            "gives": f"build a new record without {name}: "
                            "the member is dropped here",
                            "input_rank": 0,
                            "copies": copies,
                        }
                    )
                elif handed is not None:
                    nxt[r["id"]] = handed
                    forwarders[r["id"]] = base
                else:
                    asked.append(
                        base
                        | {
                            "gives": f"pass no {name}",
                            "input_rank": 1,
                            "lines": st.value_lines(r.get("value_from"), position),
                            "callee": r["callee"],
                        }
                    )
            frontier = nxt
            if not frontier:
                break
        for ident, base in forwarders.items():
            if ident in above:
                listed.append(
                    base | {"hands_on": True, "gives": f"hand on what gives {name}"}
                )
            else:
                asked.append(
                    base
                    | {
                        "gives": f"hand on what gives {name}, which no caller gives",
                        "input_rank": 3,
                    }
                )
        # A value that comes from a call is built there: the code it comes
        # from answers for every caller taking it, and code a step changes
        # already gives the input.
        sources = {}
        for row in await _read(
            plan["service"],
            st.VALUE_SOURCES,
            rows=[
                {"id": a["id"], "lines": a["lines"], "callee": a["callee"]}
                for a in asked
                if a.get("lines")
            ],
            function_kinds=list(st.FUNCTION_KINDS),
        ):
            sources.setdefault(row["id"], []).append(row)
        kept = []
        for a in asked:
            a.pop("lines", None)
            a.pop("callee", None)
            src = sources.get(a["id"])
            if not src:
                kept.append(a)
            elif any(x["source"] in changed for x in src):
                given = next(x for x in src if x["source"] in changed)
                listed.append(
                    a
                    | {
                        "hands_on": True,
                        "gives": f"take what gives {name} from {given['name']}, "
                        "which a step changes",
                    }
                )
            else:
                kept.append(
                    a
                    | {
                        "source": src[0]["source"],
                        "gives": f"take what gives {name} from {src[0]['name']}, "
                        f"which gives no {name}",
                        "input_rank": 2,
                    }
                )
        asked = kept
        # A new input every caller of widely used code would have to give is
        # listed, not asked one by one (``PEERS_ASKED``): counted by the
        # questions they make.
        questions = {a.get("source") or a["id"] for a in asked}
        # A step that says what its code does without the input has
        # answered for every caller leaving it out: those callers are
        # listed with what the step said, not asked one by one.
        flag = "input" if not said and len(questions) <= PEERS_ASKED else None
        rows += [
            r | {"asked": flag, "absent": absent, "said": bool(said)} for r in asked
        ] + listed
    rows += await _saved_readers(plan, saved, changed)
    # A step owes ``without`` only where some caller passes no such input.
    asked_steps = {(r["step"], r["statement"]["part"]) for r in rows}
    plan["unsaid"] = sorted({u for u in unsaid if u in asked_steps})
    return _one_question_a_place(rows)


async def _saved_readers(plan, saved, changed):
    """Readers of stored data the code taking a widened value saves it to
    (``st.SAVED_READERS``): once the step's code takes values of a new
    type in a member or parameter, what it saves from that member can hold
    them, and code elsewhere reading that data (another service included)
    was written for the old form. Only data written from the widened member
    counts: a column of the member's name, or other data whose write's key
    is the member's name or whose writing statement names it. Each reader is a question: one per file and data, like
    callers passing no input."""
    rows, seen = [], set()
    for c, name, at, member in saved:
        if not member:
            continue
        found = await _read(
            plan["service"],
            st.SAVED_READERS,
            ids=sorted(at),
            changed=changed,
            repo_url=plan["repo_url"],
            snapshot_id=plan["snapshot_id"],
        )
        # A table whose columns the code writes one by one is read through
        # those columns: the column named like the member is the one.
        by_column = {str(r["via"]).rsplit(".", 1)[0] for r in found if r.get("column")}
        found = [
            r
            for r in found
            if r.get("file")
            and not ps._is_test(r["file"])
            and (c["id"], name, r["id"], r["via"]) not in seen
            and (
                _names_column(r["via"], member)
                if r.get("column")
                else r["via"] not in by_column
                and any(_writes_member(w, member) for w in r.get("writes") or ())
            )
        ]
        statement = {"kind": "input", "part": name, "engine": True}
        flag = "input" if len({r["file"] for r in found}) <= PEERS_ASKED else None
        for r in found:
            seen.add((c["id"], name, r["id"], r["via"]))
            rows.append(
                {k: r[k] for k in ("id", "file", "line", "name", "kind", "via")}
                | {
                    "step": c["id"],
                    "statement": statement,
                    "tier": "exact",
                    "gives": f"read {r['via']}, which the step's code now saves "
                    f"from {member}, holding {name}",
                    "input_rank": 2,
                    "asked": flag,
                }
            )
    return rows


def _names_column(column, member):
    """Whether the stored column ``column`` (``table.column``) is the one
    ``member`` is saved to: the same name, compared as SQL compares
    unquoted identifiers (case does not matter)."""
    return str(column).rsplit(".", 1)[-1].casefold() == str(member).casefold()


def _writes_member(write, member):
    """Whether a write (``SAVED_READERS`` ``writes``) saves ``member``: its
    key is that name, or the writing statement (from its line until its
    brackets close) names it."""
    if str(write.get("field") or "").rsplit(".", 1)[-1] == member:
        return True
    code, start, line = write.get("code"), write.get("start"), write.get("line")
    if not code or not isinstance(start, int) or not isinstance(line, int):
        return False
    lines = code.splitlines()
    if not 0 <= line - start < len(lines):
        return False
    text, depth = [], 0
    for one in lines[line - start : line - start + _WRITE_LINES]:
        text.append(one)
        depth += sum(one.count(o) for o in "([{") - sum(one.count(o) for o in ")]}")
        if depth <= 0:
            break
    named = rf"(?<![\w$]){re.escape(member)}(?![\w$])"
    return re.search(named, "\n".join(text)) is not None


# Lines of one writing statement read for the member it saves.
_WRITE_LINES = 40


def _param_at(fact, position):
    """The name of the parameter at ``position`` of ``fact``'s header."""
    names = st.parameter_names(fact.get("signature"), fact.get("kind"))
    return names[position] if position is not None and position < len(names) else None


def _one_question_a_place(rows):
    """A caller missing several new inputs is one question naming them all."""
    first, out = {}, []
    for r in rows:
        if r.get("absent"):
            r["gives"] += f" ({r['absent']})"
        r.pop("absent", None)
        if r.get("asked") != "input" or r.get("source"):
            out.append(r)
            continue
        kept = first.get(r["id"])
        if kept is None:
            first[r["id"]] = r
            out.append(r)
        elif r["statement"]["part"] not in kept["gives"]:
            kept["gives"] += f"; and {r['gives']}"
            # Several inputs missing at one place are a question, not one
            # record copied without a member.
            kept["copies"] = bool(kept.get("copies") and r.get("copies"))
            if "input_rank" in r:
                kept["input_rank"] = min(kept.get("input_rank", 9), r["input_rank"])
    return out


async def _when_absent(plan, facts, at, name):
    """What the code that depends on ``name`` does without it, read from the
    working copy where the server has one (the code being written), else
    from the indexed code: ``without it, ... at file:line``, or None."""
    workspace = getattr(plan["service"], "workspace", None)
    files = sorted(
        {f.get("file") for i, f in facts.items() if i in at and f.get("file")}
    )
    for file in files:
        text = None
        if workspace:
            try:
                text = await asyncio.to_thread(
                    (Path(workspace) / file).read_text, errors="replace"
                )
            except OSError:
                text = None
        if text is None:
            text = next(
                (
                    f.get("code")
                    for i, f in facts.items()
                    if i in at and f.get("file") == file
                ),
                None,
            )
        found = st.when_absent(text or "", name)
        if found:
            line, words = found
            where = f"{file}:{line}" if workspace else file
            return f"without it, {words} at {where}"
    return None


def _rebuilds(row, position, name, members):
    """Whether a caller makes the argument it passes at ``position`` by
    writing a new record out member by member, leaving ``name`` out,
    between the first line that argument is made on and the call
    (``st.rebuilt_without``)."""
    if not members or not row.get("code") or row.get("start") is None:
        return False
    lines = [
        n
        for n in st.value_lines(row.get("value_from"), position)
        if row.get("line") is None or n < row["line"]
    ]
    if not lines:
        return False
    code = row["code"].splitlines()
    # From the first line the argument is made on up to the call: a record
    # written out over several lines ends after the line that starts it.
    first = min(lines) - row["start"]
    last = (row["line"] if row.get("line") is not None else max(lines) + 1) - row[
        "start"
    ]
    window = "\n".join(code[max(first, 0) : max(last, first + 1)])
    return st.rebuilt_without(window, name, members)


def _handed(value_from, position):
    """The caller's own parameter position its argument at ``position``
    comes from (``st.hands_on``), or None."""
    if position is None:
        return None
    return st.hands_on(value_from, position)


# How often history changed each file in the same commits as the code the
# plan's steps change (CHANGED_WITH, written at index time). It only orders
# entries; graphs without history give every file 0.
_CHANGED_WITH_FROM = """
UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id AND d.file_path IS NOT NULL
WITH collect(DISTINCT d.file_path) AS starts
MATCH (s:File {repo_url: $repo_url, snapshot_id: $snapshot_id})
WHERE s.path IN starts
MATCH (s)-[c:CHANGED_WITH]->(f:File) WHERE f.path IN $files
RETURN f.path AS file, sum(c.weight) AS weight
"""


async def _check_origins(plan, ids, part, guards, edited=()):
    """The places where outside input comes in and reaches a check a step
    changes in ``ids`` on its parameter ``part`` (``statements.origins``),
    as rows of the statement, the unguarded first; and the callers that
    hand it only values their own code builds, as proven rows."""
    facts = await _seam_facts(plan, ids)
    name = part.rsplit(".", 1)[-1]
    positions = None
    for f in facts:
        at = st._parameter_position(f.get("signature"), f.get("kind"), name)
        if at is not None:
            positions = (positions or set()) | {at}
    service = plan["service"]
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as s:
        traced = await st.origins(
            s,
            ids,
            positions,
            plan["repo_url"],
            plan["snapshot_id"],
            guards={k: v for k, v in guards.items() if k not in ids},
        )
        files = sorted({e["file"] for e in traced["entries"] if e.get("file")})
        weight = {}
        if edited and files:
            result = await s.run(
                _CHANGED_WITH_FROM,
                ids=sorted(edited),
                files=files,
                repo_url=plan["repo_url"],
                snapshot_id=plan["snapshot_id"],
            )
            weight = {r["file"]: r["weight"] async for r in result}
    check = next((f["name"] for f in facts if f.get("name")), part)
    rows = [
        {
            **{k: e.get(k) for k in ("id", "file", "name", "kind", "line", "via")},
            "use": st.origin_words(e, check),
            "origin": e["origin"],
            "serves": e.get("serves") or [],
            "origin_rank": 1 if e.get("guarded") else 0,
            "changed_with": weight.get(e.get("file"), 0),
        }
        for e in traced["entries"]
    ]
    return rows, traced["settled"], traced["callers"]


# Tests that run a place, within three calls: a grouped place is decided by
# what the code means, so the tests that exercise it come with its group.
_COVERING_TESTS = """
UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id
CALL (d) {
  MATCH (t)-[:CALLS*1..3]->(d)
  WHERE t.repo_url = $repo_url AND t.snapshot_id = $snapshot_id
  AND t.file_path IS NOT NULL
  RETURN DISTINCT t LIMIT 200
}
RETURN id, t.file_path AS file, t.name AS name
"""
_TESTS_SHOWN = 3


def _tests_line(found):
    """The first ``_TESTS_SHOWN`` of ``found`` (``file::case``), each file
    written once with its cases after it."""
    by = {}
    for t in found[:_TESTS_SHOWN]:
        file, sep, case = t.partition("::")
        by.setdefault(file, []).append(case if sep else "")
    return "; ".join(
        file + (":: " + ", ".join(c for c in cases if c) if any(cases) else "")
        for file, cases in by.items()
    ) + (" ..." if len(found) > _TESTS_SHOWN else "")


async def _covering_tests(plan, rows):
    """Give each grouped row the tests that run it (``tests``)."""
    ids = sorted(
        {r["id"] for r in rows if r["tier"] == "grouped" and not ps._is_test(r["file"])}
    )
    if not ids:
        return
    try:
        found = await _read(
            plan["service"],
            _COVERING_TESTS,
            ids=ids,
            repo_url=plan["repo_url"],
            snapshot_id=plan["snapshot_id"],
        )
    except Exception:  # noqa: BLE001 - covering tests are a hint, never a failure
        return
    by_id = {}
    for f in found:
        if ps._is_test(f["file"]):
            by_id.setdefault(f["id"], set()).add(f"{f['file']}::{f['name']}")
    for r in rows:
        if r["id"] in by_id:
            r["tests"] = sorted(by_id[r["id"]])


_NODE_SOURCE = """
UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id
RETURN id, n.source_code AS code, coalesce(n.source_start_line, n.start_line) AS start,
       coalesce(n.file_path, n.path) AS file, n.signature AS signature,
       n.name AS name, n.member_copies AS copies
"""


_STEP_TARGETS = """
UNWIND $qns AS qn
MATCH (n:GraphNode {repo_url: $repo_url, snapshot_id: $snapshot_id,
                    qualified_name: qn})
RETURN qn, coalesce(n.file_path, n.path) AS file,
       coalesce(n.source_start_line, n.start_line) AS line,
       coalesce(n.source_end_line, n.end_line) AS last,
       n.name AS name, n.signature AS signature
"""


def _refactor_steps(plan):
    """The steps a language's refactoring tool may carry out: renames,
    moves and signature changes of named code."""
    return [
        c
        for c in _changes(plan)
        if c.get("op") == "modify"
        and c.get("aspect") in ("name", "location", "signature")
        and c.get("target")
    ]


def _refactoring(plan):
    """The refactoring tool's run for the plan's steps as they stand,
    started once and kept in the plan's session: it starts as soon as a
    step it can carry out is added, outside any call's deadline, so the
    edits are written while the agent plans, and a report of the same
    steps takes the finished run. ``None`` when no step qualifies or the
    plan has no session."""
    wanted = _refactor_steps(plan)
    if not wanted or "session_id" not in plan:
        return None
    if getattr(plan["service"], "workspace", None) is None:
        return None
    session = ps._session(plan["service"], plan["session_id"])
    runs = session.setdefault("refactors", OrderedDict())
    key = json.dumps(wanted, sort_keys=True, default=str)
    if key in runs and not runs[key].cancelled():
        runs.move_to_end(key)
        return key, runs[key]
    # What the run reads of the plan, fixed now: later steps start a run
    # of their own.
    view = {
        "service": plan["service"],
        "repo_url": plan.get("repo_url"),
        "snapshot_id": plan.get("snapshot_id"),
        "commits": list(plan["commits"]),
        "reverted": set(plan["reverted"]),
        "target_moves": dict(plan.get("target_moves") or {}),
    }

    # One run at a time, on a copy of the workspace: a run for steps since
    # changed is not waited for.
    limit = session.setdefault("refactor_limit", asyncio.Semaphore(1))
    for older in runs.values():
        older.cancel()

    async def run():
        async with limit:
            try:
                return await _refactored(view)
            except Exception:  # noqa: BLE001 - a part of the report, never a failure
                return None, set()

    task = contextvars.Context().run(asyncio.get_running_loop().create_task, run())
    runs[key] = task
    while len(runs) > _KEPT_REFACTORS:
        runs.popitem(last=False)
    return key, task


# Refactoring runs a session keeps: the latest steps, and a few earlier
# sets a reverted step returns to.
_KEPT_REFACTORS = 4


def _refactor_note(plan):
    """One line for an answer once the refactoring tool's run for the
    current steps has finished, said once per set of steps."""
    started = _refactoring(plan)
    if started is None:
        return None
    key, task = started
    told = plan.setdefault("told_refactor", [])
    if not task.done() or task.cancelled() or key in told:
        return None
    told.append(key)
    del told[:-_KEPT_REFACTORS]
    out, _ = task.result()
    if not out or not out.get("written"):
        return None
    left = len(out.get("left_to_you") or ())
    return (
        f"The refactoring tool already wrote {out['written']} rename, move or "
        "signature edit(s) of the steps on a copy, with every call site it "
        "resolves"
        + (f"; {left} left to you" if left else "")
        + ' (checkPlan(report=true, parts=["refactor"]) has the patch).'
    )


async def _refactored(plan):
    """The steps of the plan that each language's refactoring tool carries
    out (``analysis.tools.refactor``), run on a copy of the snapshot's
    source: renames, moves to a file, and signature changes that only
    remove parameters or add ones with a default. Returns the report part
    and the ids of the steps it covers (the engine's own text edits skip
    them), or (None, set()) without a workspace or such steps."""
    from deepthought.analysis.tools.refactor.generate import generations, reads
    from deepthought.analysis.tools.refactor.model import (
        CallValue,
        EditRequest,
        Parameter,
    )
    from deepthought.analysis.tools.refactor.run import run_on_copy

    workspace = getattr(plan["service"], "workspace", None)
    if workspace is None or "repo_url" not in plan:
        return None, set()
    wanted = _refactor_steps(plan)
    if not wanted:
        return None, set()
    # The callers a step names in its ``arguments`` ({parameter: {caller:
    # value}}), read with the steps' own code: a caller's lines say which
    # calls pass its value.
    named = {
        caller
        for c in wanted
        for given in (c.get("arguments") or {}).values()
        if isinstance(given, dict)
        for caller in given
        if caller != "*"
    }
    rows = await _read(
        plan["service"],
        _STEP_TARGETS,
        qns=sorted({c["target"] for c in wanted} | named),
        repo_url=plan["repo_url"],
        snapshot_id=plan["snapshot_id"],
    )
    nodes = {r["qn"]: r for r in rows if r["file"]}
    spans = {
        qn: (r["file"], r["line"], r.get("last") or r["line"])
        for qn, r in nodes.items()
        if qn in named and r["line"]
    }
    requests, owners, covered, left, files = [], [], set(), [], set()
    for c in wanted:
        n = nodes.get(c["target"])
        if n is None:
            continue
        files.add(n["file"])
        short = (n["name"] or c["target"]).rsplit(".", 1)[-1]
        aspect = c["aspect"]
        if aspect == "name" and c.get("to"):
            requests.append(
                EditRequest(
                    "rename",
                    n["file"],
                    n["line"],
                    short,
                    new_name=str(c["to"]).rsplit(".", 1)[-1],
                )
            )
        elif (
            aspect == "location"
            and c.get("to")
            and "." in str(c["to"]).rsplit("/", 1)[-1]
        ):
            requests.append(
                EditRequest(
                    "move", n["file"], n["line"], short, destination=str(c["to"])
                )
            )
        elif aspect == "signature" and c.get("signature") and n["signature"]:
            found, open_ = apply_.parameter_requests(
                n["file"],
                n["line"],
                short,
                n["signature"],
                c["signature"],
                arguments=c.get("arguments"),
                callers=spans,
            )
            if not found or open_:
                continue
            for r in found:
                given = dict(r["parameter"])
                given["values"] = tuple(
                    CallValue(**v) for v in given.get("values") or ()
                )
                requests.append(
                    EditRequest(
                        r["op"],
                        r["file"],
                        r["line"],
                        r["name"],
                        parameter=Parameter(**given),
                    )
                )
        else:
            continue
        owners += [c["id"]] * (len(requests) - len(owners))
        covered.add(c["id"])
    regenerate = []
    try:
        configured = generations(workspace)
    except Exception:  # noqa: BLE001 - a part of the report, never a failure
        configured = []
    for file in sorted(files):
        tools = sorted({f"{g.tool} ({g.config})" for g in configured if reads(g, file)})
        if tools:
            regenerate.append(
                f"{file}: after editing it, regenerate with {', '.join(tools)}"
            )
    if not requests and not regenerate:
        return None, set()
    out = {}
    if requests:
        result = await asyncio.to_thread(run_on_copy, workspace, requests)
        out["patch"] = result.patch
        written = sum(o.done for _, o in result.outcomes)
        out["written"] = written
        out["edits"] = (
            f"{written} of {len(requests)} "
            "step edit(s) written by the language's refactoring tool"
        )
        for owner, (request, outcome) in zip(owners, result.outcomes, strict=True):
            if not outcome.done:
                # The step stays with the engine's own edits and the agent.
                left.append(
                    f"{request.file}:{request.line} {request.name}: {outcome.reason}"
                )
                covered.discard(owner)
            left += [f"{request.file}: {note}" for note in outcome.notes]
    if left:
        out["left_to_you"] = left
    if regenerate:
        out["regenerate"] = regenerate
    return out, covered


async def _mechanical(plan, skip=frozenset()):
    """The part of the plan the engine writes itself (``plan_apply``): each
    added member copied into the code that copies its record member by
    member, and each added parameter passed on by callers that already have
    it. Returns the patch, how many places it edits, and the places of those
    kinds it leaves to the agent, with why."""
    if "session_id" not in plan:
        return None
    session = ps._session(plan["service"], plan["session_id"])
    work = []
    for c in _changes(plan):
        if c["id"] in skip:
            continue
        state = session["edits"].get(c["id"]) or {}
        forced = state.get("forced") or {}
        if c.get("op") == "add" and c.get("name"):
            for node, site in forced.items():
                if "COPIES_MEMBERS" in site["relations"]:
                    work.append(("member", c, node, site, None))
        elif c.get("signature") and forced:
            seeds = sorted(state.get("seeds") or ())
            work.append(("args", c, None, forced, seeds))
    if not work:
        return None
    ids = {w[2] for w in work if w[2]}
    for w in work:
        if w[0] == "args":
            ids.update(w[3])
            ids.update(w[4])
    rows = await _read(plan["service"], _NODE_SOURCE, ids=sorted(ids))
    nodes = {r["id"]: r for r in rows}
    current, done, left = {}, 0, []

    def text(node):
        return current.get(node, nodes[node]["code"] or "")

    # The new header each signature step gives its code: written into the
    # patch where the old one stands as it is, and read as the caller's
    # header when a caller is changed by a step too (it passes on what
    # its own new header takes).
    headers = {}
    for kind, c, _, _, seeds in work:
        if kind != "args":
            continue
        for x in seeds:
            n = nodes.get(x)
            if n and n["signature"]:
                headers[x] = c["signature"]
                if n["code"] and n["signature"] in text(x):
                    current[x] = text(x).replace(
                        n["signature"], c["signature"].rstrip(" {:"), 1
                    )

    for kind, c, node, site, seeds in work:
        if kind == "member":
            n = nodes.get(node)
            if not n or not n["code"] or not n["start"]:
                continue
            spans = []
            for copy in n["copies"] or ():
                span, _, names = copy.partition(":")
                first, _, last = span.partition("-")
                if first.isdigit() and last.isdigit() and int(first) in site["lines"]:
                    spans.append((int(first), int(last), names.split(",")))
            changed = None
            for first, last, names in spans:
                changed = (
                    apply_.add_member(
                        text(node),
                        first - n["start"] + 1,
                        last - n["start"] + 1,
                        names,
                        c["name"].rsplit(".", 1)[-1],
                    )
                    or changed
                )
            if changed:
                current[node] = changed
                done += 1
            else:
                left.append(
                    f"{n['file']}:{min(site['lines'] or [n['start']])} "
                    f"{n['name']}: copies the record, but not one member per "
                    f"element; add {c['name'].rsplit('.', 1)[-1]} by hand"
                )
            continue
        old = next(
            (
                nodes[x]["signature"]
                for x in seeds
                if x in nodes and nodes[x]["signature"]
            ),
            None,
        )
        callee = next((nodes[x]["name"] for x in seeds if x in nodes), None)
        added = apply_.added_parameters(old, c["signature"]) if old else []
        if not added or not callee:
            continue
        short = callee.rsplit(".", 1)[-1]
        for caller, place in site.items():
            n = nodes.get(caller)
            if (
                not n
                or not n["code"]
                or not n["start"]
                or "CALLS" not in place["relations"]
            ):
                continue
            missing = [
                name
                for _, name in added
                if not apply_.caller_has(headers.get(caller) or n["code"], name)
            ]
            if missing:
                left.append(
                    f"{n['file']}:{min(place['lines'] or [n['start']])} "
                    f"{n['name']}: has no {', '.join(missing)} to pass; "
                    "where the value comes from is a design choice"
                )
                continue
            lines = text(caller).split("\n")
            ok = False
            for line in sorted(place["lines"]):
                i = line - n["start"]
                if not 0 <= i < len(lines):
                    continue
                new = lines[i]
                for index, name in added:
                    new = apply_.pass_argument(new, short, index, name) or new
                if new != lines[i]:
                    lines[i] = new
                    ok = True
            if ok:
                current[caller] = "\n".join(lines)
                done += 1
    changes = [
        (nodes[k]["file"], nodes[k]["start"], nodes[k]["code"], v)
        for k, v in current.items()
        if v != nodes[k]["code"]
    ]
    return {
        "edits": f"{done} place(s) written by the engine",
        "patch": apply_.patch(changes),
        **({"left_to_you": left} if left else {}),
    }


async def _blind_spots(plan):
    """What the graph cannot see for this plan, listed with a green plan:
    calls the index could not link that are named like the code the steps
    change (each a file:line to read), and the languages of the changed
    files whose calls are not all linked. Green rests on the stored links;
    these are where it may not."""
    if "session_id" not in plan:
        return None
    session = ps._session(plan["service"], plan["session_id"])
    ids = set()
    for c in _changes(plan):
        state = session["edits"].get(c["id"]) or {}
        ids.update(state.get("seeds") or ())
    if not ids:
        return None
    try:
        async with plan["service"].driver.session(
            database=plan["service"].database, default_access_mode="READ"
        ) as s:
            found = await st.blind(
                s,
                ids,
                plan["repo_url"],
                plan["snapshot_id"],
                br.EXTERNAL_REASONS,
            )
            suspect, more = await suspects.look_here(
                s, ids, plan["repo_url"], plan["snapshot_id"]
            )
            listed, listed_more = await suspects.belongs_in(
                s, ids, plan["repo_url"], plan["snapshot_id"]
            )
            shared, _ = await br._shared_pieces(
                s, ids, plan["repo_url"], plan["snapshot_id"]
            )
            starts, reached = set(), {}
            for row in _reached(plan).values():
                place = row["place"]
                if row["kind"] == "step":
                    starts.add(place.file)
                elif not ps._is_test(place.file):
                    line = place.line or 0
                    if place.file not in reached or line < reached[place.file][0]:
                        reached[place.file] = (line, place.name)
            likely = await br.likely_fix_places(
                s,
                starts,
                reached,
                listed,
                (),
                plan["repo_url"],
                plan["snapshot_id"],
            )
    except Exception:  # noqa: BLE001 - a note on the report, never a failure
        return None
    out = {}
    if likely:
        out["likely_fix_places"] = likely
        out["likely_fix_places_read"] = (
            "Where a fix for this plan most likely goes, at most one place per "
            "file: lists that hold its siblings but not it, then reached files "
            "history most often changed together with the files the steps "
            "change. Read these first; each that needs work goes in the plan "
            "(editPlan add a step on it)."
        )
    if shared:
        out["shared_code"] = shared
        out["shared_code_read"] = (
            "Shared code the planned code uses, the least widely used first: "
            "a fix may belong there instead of in each user. Code elsewhere "
            "doing the same work is not here: it is listed as places to decide."
        )
    if listed:
        out["belongs_in"] = suspects.belongs_in_lines(listed, listed_more)
        out["belongs_in_read"] = (
            "Each of these lists routes, settings or packages like the ones the "
            "plan reaches, but not them: decide whether each belongs in the list "
            "(editPlan add a step on it) or stays out on purpose."
        )
    if suspect:
        out["look_here"] = suspects.lines(suspect, more)
        out["look_here_read"] = (
            "Each of these names a route, table, message or setting the plan "
            "reaches, written the way a link would be, but the graph holds no "
            "link from it: read it, and a place that does depend on the "
            "change goes in the plan (editPlan add a step on it)."
        )
    calls = found["calls"]
    if calls:
        shown = calls[: st.BLIND_LIMIT]
        more = len(calls) - len(shown)
        out["unlinked_calls"] = [
            f"{r['file']}:{r['line']} calls a {r['of'].rsplit('.', 1)[-1]} "
            f"the index could not place ({r['status']}; could be {r['of']})"
            for r in shown
        ] + (["and more: read the list with queryGraph"] if more else [])
        out["read"] = (
            "Read each of these lines: a call that does reach the changed "
            "code goes in the plan (editPlan add a step on it); the rest "
            "need nothing."
        )
    if found["coverage"]:
        out["languages_not_fully_linked"] = [
            f"{r['language']}: calls {r['status'].replace('_', ' ')}"
            for r in found["coverage"]
        ]
    out["meaning"] = (
        "The graph proves who uses what the plan changes; it cannot prove "
        "that code which still fits does what you mean. That is why the "
        "places using a changed result are listed to check."
    )
    return out


_USE_WORDS = {
    result_use_mod.USES: "acts on the result",
    result_use_mod.RETURNS: "hands the result on",
}
_FAILURE_WORDS = "acts on whether it failed"


def _changed_channels(said, go, answers):
    """What of a call a behaviour step changes, by its statements: what the
    call answers (``range``, ``input``, ``shape``), or that and whether it
    fails (``failure``). With none, or ``every``, what it returns: the answer
    and, in Go, the failure it returns beside it (a thrown failure is a
    ``failure``'s to name). A call with no answer (a Go function returning
    only ``error``) changes in its failure whatever is said."""
    said = set(said or ())
    if not said or said - {"range", "input", "shape", "failure"}:
        out = {"answer"} | ({"failure"} if go else set())
    else:
        out = set()
        if said & {"range", "input", "shape"}:
            out.add("answer")
        if "failure" in said:
            # A refusal can be an answer too (a false, a nothing, an error
            # value, Go's zero value beside a failure): a changed check
            # changes both.
            out |= {"answer", "failure"}
    if not answers and "answer" in out:
        out = (out - {"answer"}) | {"failure"}
    return out


_WRITES_WORDS = "ignores the answer, but the call writes data it may hold"


def _proof(changed, flow, answer=None):
    """Why a user that reads none of what changes sees no difference."""
    parts = []
    if "answer" in changed and flow.get("members"):
        parts.append(f"reads only other parts of what the call answers than {answer}")
    elif "answer" in changed:
        parts.append("never reads what the call answers")
    if "failure" in changed:
        parts.append("never reads whether it fails")
    said = " and ".join(parts) or "reads nothing the step changes"
    rest = [
        c
        for c in ("answer", "failure")
        if c not in changed and flow.get(c) == result_use_mod.READ
    ]
    if rest:
        said += (
            f"; it reads only {'the answer' if rest == ['answer'] else 'whether it fails'}"
            ", which the step's statements leave as it is"
        )
    return said


async def _sorted_users(
    plan, rows, ids, said=(), proven=None, follow=True, answer=None
):
    """Sort the users a behaviour step reaches by what each does with the
    changed call, read from its own syntax and followed through the names
    it keeps the call's answer and failure in (``result_use.value_flow``),
    on the channels the step changes (``_changed_channels`` of its
    statements ``said``): a caller that reads none of them cannot see a
    difference and is left out (a changed side effect reaches the readers
    of what it writes instead); a caller that only hands them back as they
    are passes the change on, so its own callers are reached in its place,
    as many calls up as ``input`` follows; a caller that reads one, and
    every user that is not a plain call, stays to decide. Each kept row
    says what it does (``use``); each user left out goes to ``proven`` with
    the reason (``proven``). With ``follow`` off (the places a statement
    reaches itself), a caller that hands the change back stays listed,
    saying so, instead of being replaced by its callers. With ``answer``
    naming the one member of the answer that changes (a dotted path from
    the answer itself), a caller that reads only other members of the
    answer cannot see the change either."""
    service = plan["service"]
    scope = {"repo_url": plan["repo_url"], "snapshot_id": plan["snapshot_id"]}
    out, seen = [], set(ids)
    # The headers of the changed code, by name: which results a call to it
    # gives (a Go failure beside the answer).
    found_headers = await _read(service, _HEADERS, ids=sorted(ids))
    headers = {h["name"]: h["signature"] for h in found_headers if h["name"]}
    # Changed code that writes fields (of what it is handed, or of its own
    # object) changes more than its answer: a caller that ignores the
    # answer still sees the data it handed in or holds change, unless the
    # statements say only the answer or the failure changes.
    said_set = set(said or ())
    side = not said_set or bool(said_set - {"range", "input", "shape", "failure"})
    writers = {h["name"] for h in found_headers if h["name"] and h["writes"]}
    frontier = list(rows)
    for depth in range(st._INPUT_DEPTH + 1):
        calls = sorted({r["id"] for r in frontier if r.get("link") == "CALLS"})
        found = await _read(service, _SOURCES, ids=calls) if calls else []
        code = {f["id"]: (f["code"], f["start"]) for f in found}
        onward = {}
        for r in frontier:
            key = (r["id"], r.get("via"))
            if key in seen or r["id"] in seen:
                continue
            seen.add(key)
            r.setdefault("callee_signature", headers.get(r.get("via")))
            flow = None
            if r.get("link") == "CALLS" and r.get("line") and r.get("via"):
                source, start = code.get(r["id"], (None, None))
                flow = value_flow(
                    r["file"],
                    source,
                    start,
                    [r["line"]],
                    [r["via"]],
                    r.get("callee_signature"),
                    part=answer,
                )
            if flow is None:
                out.append({**r, "use": None})
                continue
            changed = _changed_channels(
                said, str(r["file"]).endswith(".go"), flow.get("answers", True)
            )
            reach = {flow[c] for c in changed}
            if result_use_mod.READ in reach:
                answer = "answer" in changed and flow["answer"] == result_use_mod.READ
                out.append(
                    {
                        **r,
                        "use": (
                            _USE_WORDS[result_use_mod.USES]
                            if answer
                            else _FAILURE_WORDS
                        ),
                    }
                )
            elif result_use_mod.HANDED in reach:
                # A call returned as it is passes the change to the
                # callers, reached in its place; one handed back through a
                # name or a tested failure stays, saying so.
                if follow and flow.get("direct") and depth < st._INPUT_DEPTH:
                    onward[r["id"]] = r
                else:
                    out.append({**r, "use": _USE_WORDS[result_use_mod.RETURNS]})
            elif side and r.get("via") in writers:
                out.append({**r, "use": _WRITES_WORDS})
            elif proven is not None:
                proven.append({**r, "proven": _proof(changed, flow, answer)})
        if not onward:
            break
        seen |= set(onward)
        async with service.driver.session(
            database=service.database, default_access_mode="READ"
        ) as s:
            frontier = await st._rows(s, st._CALLERS, ids=sorted(onward), **scope)
        # Code that hands the change on and that nothing calls is where it
        # leaves: it stays to decide.
        called = {r.get("callee") for r in frontier}
        out += [
            {**r, "use": _USE_WORDS[result_use_mod.RETURNS]}
            for i, r in onward.items()
            if i not in called
        ]
    return out


_HEADERS = """
UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id
RETURN n.name AS name, n.signature AS signature,
       EXISTS { MATCH (n)-[:WRITES_FIELD]->() } AS writes
"""

_SOURCES = """
UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id
RETURN id, n.source_code AS code,
       coalesce(n.source_start_line, n.start_line) AS start
"""


_PACKAGES = """
UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id
MATCH (n)-[r:USES_PACKAGE]->(p)
RETURN id, p.name AS package, r.symbols AS symbols
"""


async def _packages(plan, reached):
    """Tag each place with the outside packages its code uses (the
    indexers' USES_PACKAGE links, with the library names it uses): what a
    change of a library, a framework or a protocol touches at that place."""
    cache = plan.setdefault("packages", {})
    nodes = {r["node"] for r in reached.values() if r.get("node")}
    missing = sorted(nodes - set(cache))
    if missing:
        try:
            found = await _read(plan["service"], _PACKAGES, ids=missing)
        except Exception:  # noqa: BLE001 - a tag, never a failure
            found = []
        for node in missing:
            cache[node] = {}
        for f in found:
            used = cache[f["id"]].setdefault(f["package"], [])
            used.extend(s for s in f["symbols"] or () if s not in used)
    for r in reached.values():
        if r.get("node"):
            r["packages"] = cache.get(r["node"]) or {}
    # The outside packages the planned code itself uses (each step's
    # targets and the declarations it holds): a place elsewhere that uses
    # the same package makes the same kind of library calls the change is
    # rewriting, whatever language or library. Every other package a place
    # uses (a test framework, type declarations, a logger the plan leaves
    # alone) is not evidence about this change.
    planned = set()
    for r in reached.values():
        if r["kind"] == "step" or r.get("inside"):
            planned.update(r.get("packages") or ())
    # A package that code all over the reach uses (the application
    # framework, an ORM, a logger) says nothing about one area: only a
    # package used in a few of the reached areas is evidence.
    areas, using = set(), {}
    for r in reached.values():
        if r["kind"] == "step" or r.get("inside"):
            continue
        area = _area(r["place"])
        areas.add(area)
        for name in r.get("packages") or ():
            if name in planned:
                using.setdefault(name, set()).add(area)
    common = max(_SHARED_MIN_AREAS, _SHARED_SHARE * len(areas))
    planned = {name for name in planned if len(using.get(name, ())) <= common}
    for r in reached.values():
        r["shared"] = {
            name: symbols
            for name, symbols in (r.get("packages") or {}).items()
            if name in planned
        }


def _short(symbol):
    """A library name as code writes it: its last two parts
    (``status.Errorf``, ``Session.commit``)."""
    return ".".join(symbol.split(".")[-2:])


def _planned(row):
    return row["kind"] == "step" or bool(row.get("inside"))


def _used(row, symbols=0):
    """``uses google.golang.org/grpc (status.Errorf, codes.Internal)``: for
    planned code every outside package it uses, for any other place the
    packages it shares with the planned code."""
    used = (
        row.get("packages")
        if _planned(row) or "shared" not in row
        else row.get("shared")
    ) or {}
    if not used:
        return ""
    parts = []
    for name in sorted(used, key=lambda n: (-len(used[n]), n))[:3]:
        # A library name as code writes it: its last two parts
        # (``status.Errorf``, ``Session.commit``).
        names = (
            list(
                dict.fromkeys(
                    ".".join(s.split(".")[-2:]) for s in used[name] if "." in s
                )
            )[:symbols]
            if symbols
            else []
        )
        parts.append(name + (f" ({', '.join(names)})" if names else ""))
    more = len(used) - 3
    return "uses " + ", ".join(parts) + (f" and {more} more" if more > 0 else "")


async def _uses(plan, reached):
    """Tag each re-test place with what it does with the changed call's
    result: returns it (passes the change on), uses it, or ignores it."""
    cache = plan.setdefault("uses", {})
    rows = [
        r
        for r in reached.values()
        if r["kind"] == "retest" and r.get("calls") and r["node"]
    ]
    missing = sorted({r["node"] for r in rows if r["node"] not in cache})
    if missing:
        try:
            found = await _read(plan["service"], _SOURCES, ids=missing)
        except Exception:  # noqa: BLE001 - a tag, never a failure
            found = []
        for f in found:
            cache[f["id"]] = (f["code"], f["start"])
        for node in missing:
            cache.setdefault(node, (None, None))
    for r in rows:
        code, start = cache.get(r["node"], (None, None))
        lines = sorted({line for line, _ in r["calls"]})
        names = sorted({name for _, name in r["calls"]})
        r["use"] = result_use(r["place"].file, code, start, lines, names)
        r["code_line"] = _code_line(code, start, lines)
    await _packages(plan, reached)
    await _only(plan, reached)
    await _does(plan, reached)
    await _groups(plan, reached)


# How long one step's group walk may take; a step whose walk fails or times
# out leaves its places listed by area.
_GROUP_TIMEOUT = 60
# Group walks read at once.
_GROUP_WALKS = 4
# Hops a group walk follows. A plan's re-test places sit near its steps;
# the far reach a full walk adds costs about five times the time and moves
# few near places to another group (measured: 386 of 404 places one or two
# hops away keep theirs). A place beyond it stays listed by area.
_GROUP_DEPTH = 8


async def _groups(plan, reached):
    """Tag each re-test place with its impact group: the places a step
    reaches through one shared point (a contract kind, an interface type, a
    shared step its callers go through, or the step's own code), by role,
    component, link kind and direct or further (``impact_groups``). A place
    several steps reach takes the group of the step it is nearest. The
    planner lists and decides re-test places by these groups; a place in no
    group stays listed by its area."""
    session = ps._session(plan["service"], plan["session_id"])
    cache = plan.setdefault("group_walks", {})
    memos = {
        ident: f"{plan['snapshot_id']}|{state['target']}"
        for ident, state in session["edits"].items()
        if state["edit"]["op"] != "add" and state.get("target")
    }
    targets = {memo: session["edits"][ident]["target"] for ident, memo in memos.items()}
    limit = asyncio.Semaphore(_GROUP_WALKS)

    async def walk(memo):
        async with limit:
            try:
                cache[memo] = await br.group_members(
                    plan["service"],
                    targets[memo],
                    plan["repo_url"],
                    snapshot_id=plan["snapshot_id"],
                    max_depth=_GROUP_DEPTH,
                    timeout=_GROUP_TIMEOUT,
                )
            except Exception:  # noqa: BLE001 - grouping, never a failure
                cache[memo] = {}

    await asyncio.gather(*(walk(m) for m in sorted(set(targets) - set(cache))))
    walks = {ident: cache[memo] for ident, memo in memos.items()}
    for row in reached.values():
        if row["kind"] == "stated":
            continue
        row.pop("group", None)
        if row["kind"] != "retest" or not row["node"]:
            continue
        found = [
            walks[i][row["node"]]
            for i in sorted(row["steps"])
            if row["node"] in walks.get(i, {})
        ]
        if found:
            best = min(found, key=lambda m: m.get("depth") or 0)
            row["group"] = "g" + best["key"][:8]
            # The label's own count is the whole walk's; the listing
            # counts the plan's open places.
            row["group_label"] = re.sub(r"^\d+ ", "", best["label"])
            row["group_depth"] = best.get("depth")


_CODE_LINE = 120

# The calls a declaration decides on (it branches on their answer) and the
# ones whose result it returns, in the order its code makes them: the
# CALLS facts read from each caller's syntax tree (``result_use.decides``,
# ``result_use``), the same in every language. A failure test (an error
# check) is left out: nearly every call that can fail has one.
_DOES = """
UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id
MATCH (s)-[c:CALLS]->(x)
WHERE c.decides STARTS WITH 'answer' OR c.result_use = 'returned'
RETURN id, c.line AS line, x.name AS name, c.decides AS decides,
       c.result_use AS use
ORDER BY line
"""
_DOES_NAMED = 3


def _does_line(calls):
    """``does: checks A, B before going on; branches on C; returns D``:
    what a place does with the calls it makes, from the graph, so a verdict
    on it can be written without reading its body. A check is a call whose
    answer one branch leaves on (returns, raises, stops); a branch, one whose
    answer picks what runs next."""
    kinds = {"checks": [], "branches on": [], "returns": []}
    for name, decides, use in calls:
        short = fmt.short_name(name) or str(name or "")
        short = ".".join(short.split(".")[-2:])
        if not short:
            continue
        answer = (decides or "").startswith("answer")
        if answer and decides.endswith(":stops"):
            kind = "checks"
        elif answer:
            kind = "branches on"
        elif use == "returned":
            kind = "returns"
        else:
            continue
        if short not in kinds[kind]:
            kinds[kind].append(short)
    parts = []
    for kind, names in kinds.items():
        if not names:
            continue
        more = len(names) - _DOES_NAMED
        text = f"{kind} " + ", ".join(names[:_DOES_NAMED])
        if more > 0:
            text += f" and {more} more"
        if kind == "checks":
            text += " before going on"
        parts.append(text)
    return ("does: " + "; ".join(parts)) if parts else None


async def _does(plan, reached):
    """Tag each place the agent decides on (must change, skips the changed
    check, re-test) with ``_does_line``."""
    cache = plan.setdefault("does", {})
    rows = [r for r in reached.values() if r["kind"] != "step" and r.get("node")]
    missing = sorted({r["node"] for r in rows if r["node"] not in cache})
    if missing:
        try:
            found = await _read(plan["service"], _DOES, ids=missing)
        except Exception:  # noqa: BLE001 - a tag, never a failure
            found = []
        calls = {}
        for f in found:
            calls.setdefault(f["id"], []).append((f["name"], f["decides"], f["use"]))
        for node in missing:
            cache[node] = _does_line(calls.get(node, ()))
    for r in rows:
        r["does"] = cache.get(r["node"])


def _code_line(code, start, lines):
    """``L42: total = compute(order)``: the first line where the place uses
    what changes, as the graph stored it, so the verdict can be written
    without opening the file. Trimmed to one line."""
    if not code or start is None:
        return None
    text = code.split("\n")
    for line in lines:
        row = line - start
        if 0 <= row < len(text) and text[row].strip():
            words = " ".join(text[row].split())
            if len(words) > _CODE_LINE:
                words = words[: _CODE_LINE - 3] + "..."
            return f"L{line}: {words}"
    return None


_USERS = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
    "OPTIONAL MATCH (k)-[:CONTAINS]->(n) WHERE k:Class OR k:Interface "
    "WITH id, coalesce(k, n) AS o "
    "MATCH (u)-[:" + pc._USES + "]->(o) "
    "WITH id, o, u, coalesce(u.file_path, u.path) AS file "
    "WHERE file IS NOT NULL AND file <> coalesce(o.file_path, o.path) "
    "RETURN id, collect(DISTINCT [elementId(u), file, u:File]) AS users"
)


async def _only(plan, reached):
    """Tag each re-test place whose code (or the class holding it) is used
    from outside its file, tests aside, only by code the plan changes: a
    call, an import, a registration or a type use that a step rewrites is
    its only way in. If the step drops that link the place is left with no
    caller, so it is the step's to keep or remove, never cleared by a note
    on its whole area."""
    cache = plan.setdefault("users", {})
    rows = [r for r in reached.values() if r["kind"] == "retest" and r["node"]]
    missing = sorted({r["node"] for r in rows if r["node"] not in cache})
    if missing:
        try:
            found = await _read(plan["service"], _USERS, ids=missing)
        except Exception:  # noqa: BLE001 - a tag, never a failure
            found = []
        for node in missing:
            cache[node] = []
        for f in found:
            cache[f["id"]] = [
                (u, file, bool(is_file))
                for u, file, is_file in f["users"]
                if not ps._is_test(file)
            ]
    # The code a step changes: its targets and what they hold, and the
    # files the targets are declared in (a file's own imports and
    # registrations are the code around its targets).
    nodes, files = {}, {}
    session = ps._session(plan["service"], plan["session_id"])
    for ident, state in session["edits"].items():
        for node in state.get("seeds") or ():
            nodes.setdefault(node, set()).add(ident)
        if state["root"].get("file"):
            files.setdefault(state["root"]["file"], set()).add(ident)
    await _elsewhere(plan, reached, set(nodes))
    for r in rows:
        r.pop("only", None)
        users = cache.get(r["node"]) or []
        if not users:
            continue
        steps = set()
        for u, file, is_file in users:
            by = nodes.get(u) or (files.get(file) if is_file else None)
            if not by:
                break
            steps |= by
        else:
            r["only"] = sorted(steps)


_DATA_TYPES = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (d)-[:READS_FIELD|WRITES_FIELD]->(:Field)<-[:CONTAINS|HAS_FIELD]-(t) "
    "WHERE EXISTS { MATCH (d)-[s:SIGNATURE_USES]->(t) "
    "WHERE 'takes' IN coalesce(s.roles, ['takes']) } "
    "RETURN DISTINCT elementId(t) AS type"
)
_FROM_ELSEWHERE = (
    "UNWIND $ids AS id MATCH (p) WHERE elementId(p) = id "
    "MATCH (p)-[:CALLS]->(u)-[s:SIGNATURE_USES]->(t) "
    "WHERE elementId(t) IN $types AND NOT elementId(u) IN $planned "
    "AND 'returns' IN coalesce(s.roles, ['returns']) "
    "RETURN id, collect(DISTINCT [u.name, t.name])[..3] AS got"
)


async def _elsewhere(plan, reached, planned):
    """Tag each re-test place that also gets the data the change inspects
    from code no step changes: a call to a declaration outside the plan
    that returns a type the planned code takes in and reads or writes
    fields of (the signature roles ``signature_types`` records; a type only
    a receiver, or only returned, by the planned code is not its input). Such a place hands on that data by a path the change
    does not cover, so one note on its whole area does not settle it."""
    try:
        types = await _read(plan["service"], _DATA_TYPES, ids=sorted(planned))
    except Exception:  # noqa: BLE001 - a tag, never a failure
        types = []
    types = sorted({t["type"] for t in types})
    rows = [r for r in reached.values() if r["kind"] == "retest" and r["node"]]
    for r in rows:
        r.pop("elsewhere", None)
    if not types or not rows:
        return
    key = json.dumps([types, sorted(planned)])
    cache = plan.get("elsewhere") or {}
    if cache.get("key") != key:
        cache = plan["elsewhere"] = {"key": key, "rows": {}}
    missing = sorted({r["node"] for r in rows} - set(cache["rows"]))
    if missing:
        try:
            found = await _read(
                plan["service"],
                _FROM_ELSEWHERE,
                ids=missing,
                types=types,
                planned=sorted(planned),
            )
        except Exception:  # noqa: BLE001 - a tag, never a failure
            found = []
        for node in missing:
            cache["rows"][node] = []
        for f in found:
            cache["rows"][f["id"]] = [
                f"{fmt.short_name(t) or t} from {fmt.short_name(u) or u}"
                for u, t in f["got"]
            ]
    for r in rows:
        got = cache["rows"].get(r["node"])
        if got:
            r["elsewhere"] = got


async def _prints(plan, rows):
    """Fingerprints of the code at reached places (``code_identity``):
    ``{anchor: fingerprint}`` for places whose node has source text."""
    cache = plan.setdefault("prints", {})
    wanted = {a: (r["node"], r["place"].name) for a, r in rows.items() if r.get("node")}
    missing = sorted({node for node, _ in wanted.values()} - set(cache))
    if missing:
        try:
            found = await _read(plan["service"], _SOURCES, ids=missing)
        except Exception:  # noqa: BLE001 - no fingerprint, never a failure
            found = []
        for f in found:
            cache[f["id"]] = f["code"]
        for node in missing:
            cache.setdefault(node, None)
    return {
        a: fp
        for a, (node, name) in wanted.items()
        if (fp := ci.fingerprint(cache.get(node), name))
    }


_EXISTED = """
UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id
WITH id, n
WHERE EXISTS {
  MATCH (o:GraphNode {repo_url: n.repo_url, snapshot_id: $then,
                      qualified_name: n.qualified_name})
}
RETURN id
"""


async def _follow_code(plan, reached):
    """Fingerprint the reached code when some decision was made on another
    snapshot, so ``_follow`` can tell moved or renamed code from changed
    code. Nothing is read while every decision is on the plan's snapshot.

    Where a decision's code is no longer at its place, the places that hold
    the same code are kept only if they are new since that decision's
    snapshot: a declaration that already existed then (an identical twin,
    such as two empty methods) is not where the decided code went."""
    recorded = _recorded(plan)
    later = {
        a: d
        for a, d in recorded.items()
        if d.get("code") and d.get("snapshot") != plan["snapshot_id"]
    }
    if not later:
        plan["current_prints"], plan["twins"] = {}, set()
        return
    prints = await _prints(plan, reached)
    lost = [
        d for a, d in later.items() if a not in reached or prints.get(a) != d["code"]
    ]
    twins = set()
    for then in sorted({d["snapshot"] for d in lost}):
        codes = {d["code"] for d in lost if d["snapshot"] == then}
        found = [a for a, fp in prints.items() if fp in codes]
        ids = sorted({reached[a]["node"] for a in found})
        if not ids:
            continue
        try:
            rows = await _read(plan["service"], _EXISTED, ids=ids, then=then)
        except Exception:  # noqa: BLE001 - unknown means not followed
            rows = [{"id": i} for i in ids]
        old = {r["id"] for r in rows}
        twins |= {a for a in found if reached[a]["node"] in old}
    plan["current_prints"], plan["twins"] = prints, twins


def _decisions(plan):
    """The decision in force for each anchor: the latest one, skipping
    reverted commits, moved with its code when a newer snapshot moved or
    renamed it (see ``_follow``)."""
    if "session_id" not in plan:
        return _recorded(plan)
    reached = _reached(plan)
    return _reopened(
        reached,
        _follow(
            reached,
            _recorded(plan),
            plan.get("current_prints"),
            plan.get("twins"),
        ),
    )


def _recorded(plan):
    out = {}
    for commit in plan["commits"]:
        if commit["commit_id"] in plan["reverted"]:
            continue
        change = commit["change"]
        if change.get("kind") == "forget":
            for anchor in change["places"]:
                out.pop(anchor, None)
            continue
        if change.get("kind") != "decide":
            continue
        for anchor in change["places"]:
            out[anchor] = {
                "verdict": change["verdict"],
                "reason": change.get("reason") or "",
                "step": change.get("step"),
                "commit_id": commit["commit_id"],
                "name": (change.get("names") or {}).get(anchor),
                "code": (change.get("code") or {}).get(anchor),
                "snapshot": commit.get("snapshot"),
                "dropped": (change.get("dropped") or {}).get(anchor),
                **({"no_change": True} if change.get("no_change") else {}),
                **({"on_path": True} if anchor in (change.get("on_path") or ()) else {}),
            }
    return out


def _reopened(reached, decided):
    """``decided`` without the answers the code has since outrun: a place
    where outside input reaches a changed check was answered knowing what
    the working copy had dropped of that check then; a refusal the working
    copy drops after that is a new question there, asked again with it."""
    out = {}
    for anchor, d in decided.items():
        row = reached.get(anchor)
        now = (row or {}).get("dropped") or ()
        if row is not None and row.get("weakened_by") and now:
            known = set(d.get("dropped") or ())
            if any(t not in known for t in now):
                continue
        out[anchor] = d
    return out


def _follow(reached, decided, prints=None, twins=()):
    """Decisions follow their code to a newer snapshot. A decision records
    the fingerprint of the code it was made on (``code_identity``: its text
    without positions, whitespace or its own name). When the code at its
    ``file:line`` is gone or is other code, the decision moves to the one
    reached place with the same fingerprint that is new since the decision
    (``twins`` existed then; see ``_follow_code``): moved or renamed code;
    without one, to the place in the same file with the same name, else the
    only reached place with that name anywhere. A decision whose code is
    found but whose text changed is kept and marked ``changed``. Where other
    code now holds its place, the decision leaves the place (keyed
    ``"file:line (name)"``) and is marked ``gone``, so the new code is open.
    Anything ambiguous stays put and shows as stale."""
    prints = prints or {}
    by_file, by_name, by_print = {}, {}, {}
    for anchor, row in reached.items():
        p = row["place"]
        by_file.setdefault((p.file, p.name), []).append(anchor)
        by_name.setdefault(p.name, []).append(anchor)
        if prints.get(anchor) and anchor not in twins:
            by_print.setdefault(prints[anchor], []).append(anchor)
    out = dict(decided)
    for anchor, d in decided.items():
        code, now = d.get("code"), prints.get(anchor)
        here = anchor in reached and (
            not d.get("name") or reached[anchor]["place"].name == d["name"]
        )
        if here and (not code or not now or now == code):
            continue
        hits = [h for h in by_print.get(code, []) if h not in out] if code else []
        if len(hits) != 1 and not here and d.get("name"):
            path = (
                anchor.rpartition(":")[0]
                if anchor.rpartition(":")[2].isdigit()
                else (anchor.partition("#")[0])
            )
            hits = by_file.get((path, d["name"])) or by_name.get(d["name"]) or []
            hits = [h for h in hits if h not in out]
        if len(hits) == 1:
            hit = hits[0]
            moved = {**d, "moved_from": anchor}
            name = reached[hit]["place"].name
            if d.get("name") and name and name != d["name"]:
                moved |= {"name": name, "renamed_from": d["name"]}
            if code and prints.get(hit) and prints[hit] != code:
                moved["changed"] = True
            del out[anchor]
            out[hit] = moved
        elif here:
            out[anchor] = {**d, "changed": True}
        elif anchor in reached:
            del out[anchor]
            out[f"{anchor} ({d['name']})"] = {**d, "gone": True}
    return out


def _phase_refine(waiting):
    """The refine phase's only next move: answer or withdraw each refused
    step before places are decided."""
    shown = sorted(waiting.items())[:_WIDE_SHOWN]
    return {
        "now": "refine",
        "waiting": [f"{t}: {why}" for t, why in shown]
        + (
            [f"and {len(waiting) - len(shown)} more"]
            if len(waiting) > len(shown)
            else []
        ),
        "next": (
            f"{len(waiting)} refused step(s) wait for an answer. Add each "
            "again with what its refusal asks, or withdraw it "
            "(editPlan remove_step=[its target]). The plan is green once "
            "every step stands; answer the places it reaches meanwhile."
        ),
    }


def _not_green(reached, decided):
    """What keeps a plan from green: places a statement reaches and
    must-change places with no decision or step."""
    open_ = _open(reached, decided)
    # Places that use a changed result are listed to check, whatever is
    # decided: no decision is owed on them (the graph cannot tell whether
    # the new meaning still fits, and no agent's word takes them out).
    must = [r for r in open_.values() if r["kind"] in _MUST and not r["place"].test]
    out = []
    if must:
        out.append(f"{len(must)} must-change place(s) with no step or decision")
    missing = _no_input(open_.values())
    if missing:
        out.append(
            f"{len(missing)} caller(s) that pass no input the new behaviour "
            "depends on, with no answer: change them to pass it, or say why "
            "the old behaviour is right there"
        )
    unchecked = _unchecked(reached, decided)
    if unchecked:
        out.append(
            f"{len(unchecked)} place(s) where outside input reaches a check a "
            "step removes or changes, with no other check on the way, with no "
            "answer (unchecked_inputs): keep a check there, or say why what "
            "it accepts needs none"
        )
    skipped = _skips_check(open_.values())
    if skipped:
        out.append(
            f"{len(skipped)} place(s) where outside input gives the key of "
            "rows pointing at the checked rows and code reads them by it "
            "without the changed check, with no answer "
            "(skips_check): add the check there, or say why those rows need "
            "none"
        )
    contradicted = _contradicted(reached, decided)
    if contradicted:
        out.append(
            f"{len(contradicted)} decision(s) the graph contradicts ("
            + "; ".join(contradicted[:3])
            + (f"; +{len(contradicted) - 3} more" if len(contradicted) > 3 else "")
            + "): decide again (no change needed, and why) or add a step"
        )
    return out


# How many open questions a result asks at once: a long list read in one
# go is left unanswered; the next ones follow as these are answered.
_ASK_AT_ONCE = 8
# How much of a question's line a result repeats.
_ASK_CHARS = 320


def _questions(reached, decided):
    """``(blocking, optional)``: the open questions as ``(line, anchors)``,
    first ones first. Blocking questions keep the plan from green (places
    that must change, checks lost, inputs not passed, rows read past the
    check), each list ranked as its report part ranks it. Optional ones
    are the places the graph reached but can neither prove changed nor
    prove safe, one question per group or place, the strongest evidence
    first (the order ``_next`` takes them in): a path past the changed
    check, an exact rule's place, an undecided place in a file the plan
    changes, code doing the same work, a piece new code will use, then
    the other groups a statement reaches."""
    open_ = _open(reached, decided)
    blocking = [
        (_evidence(r), [_anchor(r["place"])])
        for r in sorted(
            (r for r in open_.values() if r["kind"] in _MUST and not r["place"].test),
            key=lambda r: (r["place"].file or "", r["place"].line or 0),
        )
    ]
    blocking += _unchecked_questions(_unchecked(reached, decided))
    for asked in (_no_input(open_.values()), _skips_check(open_.values())):
        blocking += _group_questions_of([r for rs in asked.values() for r in rs])
    taken = {a for _, anchors in blocking for a in anchors}
    rest = [
        r
        for a, r in open_.items()
        if a not in taken and not r["place"].test and not r["place"].generated
    ]
    changed = {
        r["place"].file
        for a, r in reached.items()
        if r["auto"] == "step"
        or decided.get(a, {}).get("verdict") in ("change", "covered")
    }

    def at(r):
        return (r["place"].file or "", r["place"].line or 0)

    optional = [
        (_evidence(r), [_anchor(r["place"])])
        for r in sorted((r for r in rest if r["kind"] == "exit"), key=at)
    ]
    stated = [r for r in rest if r["kind"] == "stated"]
    optional += _group_questions_of([r for r in stated if r.get("tier") == "exact"])
    optional += [
        (_evidence(r), [_anchor(r["place"])])
        for r in sorted(
            (
                r
                for r in rest
                if r["kind"] not in ("exit", "stated", "sibling")
                and r["place"].file in changed
            ),
            key=at,
        )
    ]
    optional += [
        (_evidence(r), [_anchor(r["place"])])
        for r in sorted((r for r in rest if r["kind"] == "sibling"), key=at)
    ]
    uses = [r for r in stated if r.get("tier") != "exact" and r.get("asked") == "uses"]
    optional += _group_questions_of(uses)
    optional += _group_questions_of(
        [r for r in stated if r.get("tier") != "exact" and r.get("asked") != "uses"]
    )
    shown = {a for _, anchors in optional for a in anchors}
    optional += [
        (_evidence(r), [_anchor(r["place"])])
        for r in sorted((r for r in rest if _anchor(r["place"]) not in shown), key=at)
        if r["kind"] not in ("exit", "stated", "sibling")
    ]
    return blocking, optional


def _group_questions_of(rows):
    """One ``(line, anchors)`` question per statement group of ``rows``, in
    the order ``_stated_lines`` ranks them."""
    by = {}
    for r in rows:
        by.setdefault(r.get("group") or "", []).append(_anchor(r["place"]))
    return [(line, by.get(line.partition(":")[0], [])) for line in _stated_lines(rows)]


def _answer_now(reached, decided):
    """The questions to answer next, at most ``_ASK_AT_ONCE`` in one answer:
    ``{"open": n, "first": [line, ...], "also": [line, ...], "look_here":
    m, "how": ...}``, or None when nothing is open. ``first`` are the
    questions that keep the plan from green; ``also`` fills the rest of
    the eight with the strongest questions that do not. Every other open
    place is counted in ``look_here``: the graph can neither prove it
    changes nor prove it safe, so it is listed in the answer at its line,
    for whoever writes the code to read, and nobody is asked about it.
    The more an agent is asked, the less it answers (a gate asking about
    every place made it clear hundreds with pasted reasons or stop), so
    the graph asks only what it cannot settle, a few at a time."""
    blocking, optional = _questions(reached, decided)
    if not blocking and not optional:
        return None
    first = blocking[:_ASK_AT_ONCE]
    also = optional[: _ASK_AT_ONCE - len(first)]
    asked = {a for _, anchors in first + also for a in anchors}
    look = sum(
        1
        for a, r in _open(reached, decided).items()
        if a not in asked and not r["place"].test and not r["place"].generated
    )
    out = {"open": len(blocking)}
    if first:
        out["first"] = [_ask_line(line) for line, _ in first]
    if also:
        out["also"] = [_ask_line(line) for line, _ in also]
    if look:
        out["look_here"] = look
    how = (
        "Answer each by its id (or file:line) in one editPlan call: "
        'decide=[{"places": [id], "verdict": "change" or "not_same", '
        '"reason": why}, ...], or a step where code there changes.'
    )
    if first:
        how = "The plan is not green while the first are open. " + how
    if also:
        how += " The others (also) do not keep the plan from green: answer them where you can tell."
    if len(blocking) > len(first):
        how += f" The next {len(blocking) - len(first)} follow in the next answer."
    if look:
        how += (
            f" {look} other open place(s) the graph cannot settle either way "
            "are counted in the answer to look at, not asked "
            '(checkPlan(report=true, parts=["open"]) lists them).'
        )
    out["how"] = how
    return out


def _ask_line(line):
    """A question cut to ``_ASK_CHARS``, keeping its id and the places it
    asks about (``to decide: ...``) whole."""
    if len(line) <= _ASK_CHARS:
        return line
    head, found, places = line.rpartition("to decide: ")
    if not found:
        # No places named apart: the line's start holds its id and place.
        head, places = line, ""
    tail = found + places
    room = max(_ASK_CHARS - len(tail) - 5, 40)
    # The end of what it asks (what is read, by what, past which check) is
    # kept with its start: cut from the middle, a question still says what
    # it asks.
    gist = _gist(head) if found else ""
    front = max(room - len(gist) - 5, 40)
    if gist and front < len(head) - len(gist):
        return head[:front].rstrip() + " ... " + gist + ", " + tail
    return head[:room].rstrip() + " ... " + tail


def _skips_check(rows):
    """``{group: [row]}``: open places where outside input gives the key
    of rows pointing at the rows a changed check guards (a foreign key the
    schema declares) to code reading them by it, without the check
    (``_child_reads``): each owes an answer."""
    return _asked(rows, "child")


def _optional(reached, decided):
    """Questions asked on evidence that does not show behaviour is lost
    (code doing the same work, pieces the new code will use that others
    use): listed for the agent to judge, never keeping the plan from
    green."""
    open_ = _open(reached, decided)
    out = []
    siblings = [r for r in open_.values() if r["kind"] == "sibling"]
    if siblings:
        out.append(
            f"{len(siblings)} place(s) doing the same work (same_work): "
            "whether the same change belongs there"
        )
    will_use = _will_use(open_.values())
    if will_use:
        out.append(
            f"{len(will_use)} piece(s) new code will use that other places "
            "already use (will_use): change them, reuse the piece, or rule "
            "them out"
        )
    return out


def _will_use(rows):
    """``{group: [row, ...]}``: open places that already use a piece the
    new code will use, where few do (``PEERS_ASKED``), by group: one
    optional answer each (``_optional``)."""
    return _asked(rows, "uses")


def _unchecked(reached, decided):
    """``{file:line: row}``: undecided places where outside input comes in
    and reaches a check a step removes or changes, passing no other check
    the plan changes (``_lost_checks``), one each. A step on the place
    does not answer it: only a decision does."""
    return {
        a: r
        for a, r in reached.items()
        if r.get("unchecked") and a not in decided and not r["place"].test
    }


def _unchecked_lines(unchecked):
    """``file:line Name: step s1 removes Check, ...: takes input from ...``"""
    return [
        f"{a} {r['place'].name}: {r['unchecked']}" for a, r in sorted(unchecked.items())
    ]


def _unchecked_questions(unchecked):
    """One ``(line, anchors)`` question per step changing a check that
    outside input reaches with no other check on the way (their places
    share a group): one answer, whether the step keeps what the check
    refuses or which step refuses it there instead, settles them all. A
    place asked alone keeps its own line."""
    by = {}
    for a, r in sorted(unchecked.items()):
        by.setdefault(r.get("group") or a, []).append(a)
    out = []
    for gid, anchors in by.items():
        first = unchecked[anchors[0]]
        if len(anchors) == 1:
            out.append(
                (f"{anchors[0]} {first['place'].name}: {first['unchecked']}", anchors)
            )
            continue
        changes, _, said = first["unchecked"].partition(": ")
        out.append(
            (
                f"{_question_handle(changes) or gid}: {changes}; "
                f"{len(anchors)} place(s) take outside input with no other "
                f"check on the way. At {first['place'].name}: {said}. The "
                "others: "
                + ", ".join(
                    fmt.short_name(unchecked[a]["place"].name)
                    or unchecked[a]["place"].name
                    for a in anchors[1:6]
                )
                + (f" +{len(anchors) - 6}" if len(anchors) > 6 else ""),
                anchors,
            )
        )
    return out


def _question_handle(changes):
    """``inputs to Check``: how a question about the inputs a changed check
    no longer refuses is named, and answered by name."""
    found = re.match(r"step \S+ \w+ ([^,]+)", changes or "")
    return f"inputs to {found.group(1).strip()}" if found else None


def _no_input(rows):
    """``{group: [row]}``: open callers of code whose new behaviour depends
    on an input they do not pass (``_missing_inputs``), one each."""
    return _asked(rows, "input")


def _asked(rows, why):
    out = {}
    for r in rows:
        if r["kind"] == "stated" and r.get("asked") == why and r.get("group"):
            out.setdefault(r["group"], []).append(r)
    return out


def _open(reached, decided):
    """Undecided places someone must decide. A test, or generated code,
    that runs a change is not one: it is a test to run (``_tests_apart``),
    listed with the group it covers, and regenerated code follows its
    source."""
    return {
        a: r
        for a, r in reached.items()
        if not r["auto"]
        and a not in decided
        and (r["kind"] != "retest" or r.get("only"))
        and not (r["kind"] in ("stated", "retest") and _runs_only(r))
        # A caller leaving out an input the step says what its code does
        # without is answered by the step's own words (which say, too, how
        # it behaves as a user of the step's code).
        and not (r.get("said") and (r.get("statements") or {""}) <= {"input", "users"})
    }


def _runs_only(row):
    """Whether a reached place is a test or generated code."""
    return bool(row["place"].test or row["place"].generated)


def _unasked(reached, decided):
    """Re-test places no one is asked about: they use changed behaviour,
    but nothing they rely on changes shape, so they are counted."""
    return {
        a: r
        for a, r in reached.items()
        if not r["auto"]
        and a not in decided
        and r["kind"] == "retest"
        and not r.get("only")
    }


def _contradicted(reached, decided):
    """Decisions the graph contradicts: a place marked covered by a step
    that does not reach it."""
    out = []
    for anchor, d in decided.items():
        row = reached.get(anchor)
        if row is None or row["kind"] == "step":
            # A decision on a step's own code answers its boundaries.
            continue
        if (
            d["verdict"] == "covered"
            and d.get("step")
            and d["step"] not in row["steps"]
            and not d.get("on_path")
        ):
            out.append(
                f"{anchor} {row['place'].name}: marked covered by {d['step']}, "
                f"which does not reach it"
            )
    return out


def _stale(reached, decided):
    """Decisions about places the plan no longer reaches (the code was
    removed or could not be told apart, or the step that reached it was
    removed), and decisions whose code changed since they were made."""
    return sorted(a for a, d in decided.items() if a not in reached or d.get("changed"))


def _stale_line(anchor, d):
    if d.get("changed"):
        return f"{anchor}: code changed since the decision ({d['verdict']})"
    if d.get("gone"):
        return f"{anchor}: other code is at this place now ({d['verdict']})"
    return f"{anchor}: no longer reached by the plan"


async def _forget(plan, before, reached, author):
    """Answers that went with the steps they were about. When a step is
    removed, replaced or reverted, a decision on a place that step reached
    and the plan no longer reaches, or one that names the step as what
    covers its place, is dropped in the same change: a reversed choice
    takes what was derived from it, and the new design is worked out
    afresh. Returns the reply lines (none when nothing was dropped)."""
    now = set(_steps(plan))
    gone = {i for r in before.values() for i in r["steps"]} - now
    if not gone:
        return []
    decided = _decisions(plan)
    dropped = sorted(
        (a, d)
        for a, d in decided.items()
        if d.get("step") in gone
        or (
            a not in reached
            and a in before
            and before[a]["steps"]
            and before[a]["steps"] <= gone
        )
    )
    if not dropped:
        return []
    await _commit(
        plan,
        {
            "kind": "forget",
            "places": [d.get("moved_from") or a for a, d in dropped],
            "steps": sorted(gone),
        },
        f"forget {len(dropped)} answer(s) with {', '.join(sorted(gone))}",
        author,
    )
    lines = [
        (
            f"Dropped {len(dropped)} answer(s) that went with "
            f"{', '.join(sorted(gone))}: the places they were about are no "
            "longer reached, or the step they named is gone."
        )
    ]
    lines += [f"{a}: was {d['verdict']}" for a, d in dropped[:_ASK_AT_ONCE]]
    if len(dropped) > _ASK_AT_ONCE:
        lines.append(f"... and {len(dropped) - _ASK_AT_ONCE} more")
    return lines


_MUST = ("forced", "member")


# Steps that take their target's code away: all it holds goes with it.
_TAKES_AWAY = ("remove", "move", "replace")


def _adds_beside(state):
    """Whether a step adds new code to a file without changing what the
    file already holds: the file's declarations are not the step's own
    work, so none of them counts as changed by it. Code that is to call
    the new code changes by a step of its own, whose users the graph
    reaches."""
    return state["edit"]["op"] == "add" and bool(state["root"].get("file_node"))


_STRENGTH = {
    "step": 0,
    "forced": 1,
    "member": 2,
    "stated": 2.5,
    "exit": 3,
    "retest": 4,
    "sibling": 5,
}


def _one_each(rows):
    """One row per (file, name): the same declaration reached at two lines
    or by two steps is listed once, with the strongest kind."""
    best = {}
    for row in rows:
        key = (row["place"].file, row["place"].name)
        if key not in best or _STRENGTH.get(row["kind"], 9) < _STRENGTH.get(
            best[key]["kind"], 9
        ):
            best[key] = row
    return list(best.values())


def _by_file(rows):
    """``file: Name (line) [kind], ...``: one line per file, every place.

    A file's declarations inside a step are named bare, and the line says
    once which step holds them: a tag repeated on every name made a long
    plan too big to list, so files were cut to their first few names."""
    places, inside = [], {}
    for row in rows:
        p = row["place"]
        if row.get("inside") and not row.get("why") and not row.get("named"):
            steps = inside.setdefault(p.file, [])
            steps.extend(s for s in row["inside"] if s not in steps)
            places.append(
                fmt.Place(
                    file=p.file,
                    line=p.line,
                    name=p.name,
                    mechanism=p.mechanism,
                    component=p.component,
                )
            )
            continue
        # The shared planning words (docs/plan-vocabulary.md).
        tag = _tag(row)
        use = {
            "returns": "returns the result as is",
            "uses": "uses the result",
            "ignores": "ignores the result",
        }.get(row.get("use"))
        if row["kind"] == "retest" and use:
            tag += ": " + use
        if row.get("why"):
            tag += ": " + row["why"]
        used = _used(row)
        places.append(
            fmt.Place(
                file=p.file,
                line=p.line,
                name=f"{p.name} [{tag}]",
                mechanism="; ".join(m for m in (p.mechanism, used) if m),
                component=p.component,
            )
        )
    effects = {
        file: "untagged names are inside step " + ", ".join(steps)
        for file, steps in inside.items()
    }
    return fmt.paste_by_file(places, effects=effects) or ""


# An answer's lines name code by a path and the names beside it. A name
# counts when it is written as code: in backticks, called (``name(``), the
# last part of a dotted chain, or shaped like an identifier (camelCase,
# PascalCase with two capitals, snake_case, ``$``). Plain words do not.
_PATH = re.compile(r"[\w.@\[\]()~$+-]+(?:/[\w.@\[\]()~$+-]+)*\.[A-Za-z]{1,5}\b")
_ID = r"[A-Za-z_$][\w$]*"
# A line that says its places do not change claims nothing.
_NOT_A_CHANGE = re.compile(
    r"not[ _]affected|no change|unchanged|re-?test|stays? the same|leave as is",
    re.I,
)


def _code_names(line):
    out = set()
    for chunk in re.findall(r"`([^`]+)`", line):
        for chain in re.findall(_ID + r"(?:\." + _ID + r")*", chunk):
            out.add(chain.split(".")[-1])
    for chain in re.findall(_ID + r"(?:\." + _ID + r")+", line):
        out.add(chain.split(".")[-1])
    out |= set(re.findall(r"(" + _ID + r")\s*\(", line))
    for w in re.findall(_ID, line):
        if (
            "_" in w
            or "$" in w
            or re.search(r"[a-z][A-Z]", w)
            or len(re.findall(r"[A-Z]", w)) >= 2
        ):
            out.add(w)
    return out


def _answer_claims(text):
    """{path as written: names written as code on the lines naming it}."""
    claims = {}
    for line in (text or "").splitlines():
        if _NOT_A_CHANGE.search(line):
            continue
        paths = [m.strip("`'\"()[],:;") for m in _PATH.findall(line)]
        paths = [re.sub(r":\d+(?:[-,]\d+)*$", "", p) for p in paths if p]
        if not paths:
            continue
        names = _code_names(line)
        for path in paths:
            claims.setdefault(path, set()).update(n for n in names if n not in path)
    return claims


def _line_paths(line):
    paths = [m.strip("`'\"()[],:;") for m in _PATH.findall(line)]
    return {re.sub(r":\d+(?:[-,]\d+)*$", "", p) for p in paths if p}


def _at_line(step, x):
    """Whether a step's ``file:line`` target is the place ``x``."""
    path, _, line = str(step.get("target") or "").rpartition(":")
    return bool(
        line.isdigit() and _same_file(path, x.get("file")) and int(line) == x.get("line")
    )


def _same_file(a, b):
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def _drafted(record, text):
    """The draft to check, and how many of its lines an earlier check gave.
    The plan keeps the last checked draft's lines that name files. A later
    draft replaces the lines of each file it names and keeps the rest, so a
    draft that changed in a few files is sent as those files' lines; one that
    names no file checks the kept draft again."""
    new = (text or "").splitlines()
    named = set().union(set(), *(_line_paths(line) for line in new))
    kept = [
        line
        for line in record.get("last_answer") or []
        if not any(_same_file(p, q) for p in _line_paths(line) for q in named)
    ]
    lines = kept + [line for line in new if _line_paths(line)]
    record["last_answer"] = lines
    return "\n".join(kept + new), len(kept)


# The declarations each claimed file holds by those names, outside the
# plan's layer copies.
_ANSWER_DECLS = (
    "UNWIND $claims AS c "
    "MATCH (s:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE (s.file_path = c.path OR s.file_path ENDS WITH '/' + c.path) "
    "AND s.source_definition_id IS NULL AND s.layer_id IS NULL "
    "AND last(split(s.name, '.')) IN c.names "
    "RETURN c.path AS path, s.file_path AS file, "
    "last(split(s.name, '.')) AS name, min(s.start_line) AS line"
)


async def _answer_not_in_plan(service, record, reached, text):
    """Declarations a draft answer names that the plan does not hold: no
    step targets them, no step reaches them and no decision is about them.
    An answer lists what the plan changes; each of these is either a change
    the plan is missing a step for, or not a change."""
    claims = _answer_claims(text)
    if not claims:
        return []
    held = {}
    for row in reached.values():
        p = row["place"]
        held.setdefault(p.file, set()).add(re.split(r"[.:#]", p.name or "")[-1])
    rows = await _read(
        service,
        _ANSWER_DECLS,
        claims=[{"path": k, "names": sorted(v)} for k, v in claims.items() if v],
        repo_url=record["repo_url"],
        snapshot_id=record["snapshot_id"],
    )
    found = {}
    for r in rows:
        # A short path written in the answer may end several files: only one
        # it names unambiguously counts.
        found.setdefault((r["path"], r["name"]), set()).add((r["file"], r["line"]))
    missing = {}
    for (path, name), places in found.items():
        if len({f for f, _ in places}) != 1:
            continue
        ((file, line),) = sorted(places)[:1]
        if name in held.get(file, ()):
            continue
        missing.setdefault(file, set()).add((line or 0, name))
    return [
        f"{file}: " + ", ".join(f"{n} ({ln})" if ln else n for ln, n in sorted(v))
        for file, v in sorted(missing.items())
    ]


def _count_names(lines):
    return sum(len(line.split(": ", 1)[1].split(", ")) for line in lines)


def _answer_decisions(reached, decided, text):
    """What a draft answer says about the places the plan reached:
    ``[{"places": [anchor, ...], "reason": lines, "verdict": "change"},
    ...]``. A place counts when a line names its file and its name; its
    reason is every line that names it, whole, so the plan keeps the
    answer's own words about it (the final answer is written from the
    plan). Test code is left out, and so is a place whose decision already
    says change with these words. Code a step holds (a declaration in a
    file or a class the step changes) is marked changing only as a whole by
    the step, and a step's own reason speaks for the step: the answer is
    where the agent says which places really change and how, and this
    records that in the plan."""
    lines = {}
    for line in (text or "").splitlines():
        if _NOT_A_CHANGE.search(line):
            continue
        claims = _answer_claims(line)
        if not claims:
            continue
        said = line.strip().lstrip("-*0123456789. ").strip()
        for anchor, row in reached.items():
            p = row["place"]
            if p.test or not p.file:
                continue
            name = re.split(r"[.:#]", fmt.short_name(p.name) or p.name or "")[-1]
            if name and any(
                _same_file(p.file, path) and name in names
                for path, names in claims.items()
            ):
                said_here = lines.setdefault(anchor, [])
                if said not in said_here:
                    said_here.append(said)
    items = {}
    for anchor, said in lines.items():
        reason = " ".join(said)
        d = decided.get(anchor) or {}
        if d.get("verdict") == "change" and (d.get("reason") or "") == reason:
            continue
        items.setdefault(reason, []).append(anchor)
    return [
        {"places": sorted(v), "reason": k, "verdict": "change"}
        for k, v in items.items()
    ]


def _answer_members(reached, decided, text):
    """Types a draft answer names whose members the plan changes, with the
    members the answer leaves unnamed: ``["path: Type: a, b", ...]``. A
    bullet that names only the type does not say which of its methods,
    fields or constructor change, and the plan does: each member a step
    targets, holds or forces, or a decision says changes."""
    claims = _answer_claims(text)
    if not claims:
        return []
    members = {}
    for a, row in reached.items():
        p = row["place"]
        if p.test:
            continue
        verdict = decided.get(a, {}).get("verdict")
        if not (
            row["auto"] or row["kind"] in _MUST or verdict in ("change", "covered")
        ):
            continue
        name = fmt.short_name(p.name) or ""
        owner, _, member = name.rpartition(".")
        if owner and member:
            members.setdefault((p.file, owner.split(".")[-1]), set()).add(member)
    out = []
    for path, names in sorted(claims.items()):
        for (file, owner), changed in sorted(members.items()):
            if not (file == path or file.endswith("/" + path)) or owner not in names:
                continue
            unnamed = sorted(changed - names)
            if unnamed:
                out.append(f"{file}: {owner}: " + ", ".join(unnamed))
    return out


def _answer_omits(reached, decided, text, touched=()):
    """What a draft answer leaves out of the plan, per file:
    ``(changes, undecided)``, each ``["path: A, B", ...]``. ``changes``:
    places the plan reached through a link (a re-test place, a way out, a
    place a step forces) and decided change or covered, and must changes
    not decided yet, that the answer does not name; the plan says they change, so the answer names them or
    the decision is wrong. ``undecided``: places still open in files the
    answer names (or in ``touched``, the files the plan changes), that it
    does not name: the answer speaks for the file without a decision on
    them. Test code is left out, and so are places
    named by a route or topic rather than a declaration."""
    claims = _answer_claims(text)
    if not claims and not touched:
        return [], []

    def named(file, name):
        return any(
            _same_file(file, path) and name in names for path, names in claims.items()
        )

    changes, undecided = {}, {}
    for anchor, row in reached.items():
        p = row["place"]
        if p.test or not p.file:
            continue
        name = re.split(r"[.:#]", fmt.short_name(p.name) or p.name or "")[-1]
        if not name or not re.fullmatch(r"[A-Za-z_$][\w$]*", name):
            continue
        if named(p.file, name):
            continue
        d = decided.get(anchor)
        verdict = (
            d["verdict"]
            if d
            else {"step": "change", "covered": "covered", "suggested": "change"}.get(
                row["auto"] or ""
            )
        )
        if (
            verdict in ("change", "covered")
            and row["kind"] in ("retest", "exit", "forced")
        ) or (verdict is None and row["kind"] in _MUST):
            changes.setdefault(p.file, set()).add(name)
        elif verdict is None and (
            p.file in touched or any(_same_file(p.file, path) for path in claims)
        ):
            undecided.setdefault(p.file, set()).add(name)
    for file, names in changes.items():
        if file in undecided:
            undecided[file] -= names
    return (
        [f"{f}: " + ", ".join(sorted(v)) for f, v in sorted(changes.items())],
        [f"{f}: " + ", ".join(sorted(v)) for f, v in sorted(undecided.items()) if v],
    )


def _change_list(reached, decided, steps):
    """The places the plan changes, grouped by reason: each reason once,
    with the files and names it changes (``{why: ["path: A, B", ...]}``).
    A place a step targets or holds takes the step's own words (each step
    it is in, every distinct reason once); one the plan decides changes
    takes its decision's reason; one a step forces takes the link that
    forces it. Tests are left out. A step's reason gives only its files:
    plan_places already names each place a step plans or holds with the
    step's id, so its names are not listed twice."""
    by_why = {}
    by_step = set()
    for a, row in reached.items():
        p = row["place"]
        if p.test:
            continue
        verdict = decided.get(a, {}).get("verdict")
        if not (
            row["auto"] or row["kind"] in _MUST or verdict in ("change", "covered")
        ):
            continue
        if verdict in ("change", "covered") and decided[a].get("reason"):
            whys = [decided[a]["reason"]]
        elif row["kind"] in _MUST and row["auto"] in (None, "suggested"):
            whys = ["must change: " + (p.mechanism or "a step changes what it uses")]
        else:
            whys = [
                _step_words(steps.get(i)) for i in sorted(row["steps"]) if i in steps
            ]
            whys = [w for w in whys if w] or ["a step changes it"]
            by_step.update(whys)
        name = fmt.short_name(p.name) or p.name
        for why in dict.fromkeys(whys):
            names = by_why.setdefault(why, {}).setdefault(p.file, [])
            if name != p.file and name not in names:
                names.append(name)
    return {
        why: (
            [", ".join(sorted(files))]
            if why in by_step
            else [
                f"{file}: {', '.join(names)}" if names else file
                for file, names in sorted(files.items())
            ]
        )
        for why, files in sorted(by_why.items())
    }


def _step_words(step):
    if not step:
        return ""
    words = step.get("note") or step.get("why") or ""
    what = " ".join(x for x in (step.get("op"), step.get("aspect")) if x)
    return f"{words} ({what})" if words and what else words or what


def _tag(row):
    tag = {
        "step": "planned",
        "forced": "suggested edit" if row.get("auto") == "suggested" else "must change",
        "member": "must change",
        "retest": "re-test",
        "stated": "suggested edit" if row.get("auto") == "suggested" else "must decide",
        "exit": "skips the changed check",
        "sibling": "same change here?",
    }.get(row["kind"], row["kind"])
    if row.get("inside"):
        tag = ("planned in " if row.get("named") else "inside step ") + ", ".join(
            row["inside"]
        )
    return tag


def _evidence(row):
    """``file:line Name [must change]: calls helper``: one place with the
    link that ties it to the change."""
    p = row["place"]
    where = f"{p.file}:{p.line}" if p.line else p.file
    why = row.get("why") or p.mechanism
    used = _used(row)
    if used:
        why = f"{why}; {used}" if why else used
    if row.get("elsewhere"):
        got = "also gets " + ", ".join(row["elsewhere"]) + ", which no step changes"
        why = f"{why}; {got}" if why else got
    if row.get("only"):
        only = "only used by code " + ", ".join(row["only"]) + " changes"
        why = f"{why}; {only}" if why else only
    if row.get("does"):
        why = f"{why} | {row['does']}" if why else row["does"]
    if row.get("code_line"):
        why = f"{why} | {row['code_line']}" if why else row["code_line"]
    return f"{where} {p.name} [{_tag(row)}]" + (f": {why}" if why else "")


_HELD_SHOWN = 40
_HELD_NAMED = 400


def _held(reached, steps):
    """What each step holds: the declarations it names, and those of its
    target that use them by a link the graph holds (all of them when the
    step removes, moves or replaces its target), with the outside packages
    each uses. They are the step's own code.

    A step holding more than ``_HELD_SHOWN`` declarations is listed in
    groups, one per outside package, naming every declaration that uses it
    (a declaration using two packages is in both groups), so each one is
    named with the evidence that tells them apart instead of being cut
    after the first ones."""
    out = []
    for ident in steps:
        rows = sorted(
            (r for r in reached.values() if ident in (r.get("inside") or ())),
            key=lambda r: (r["place"].file or "", r["place"].line or 0),
        )
        if not rows:
            continue
        head = f"{ident} holds {len(rows)} declaration(s): "
        if len(rows) <= _HELD_SHOWN:
            files = {}
            for r in rows:
                p = r["place"]
                used = _used(r, symbols=3)
                files.setdefault(p.file, []).append(
                    f"{p.name}"
                    + (f":{p.line}" if p.line else "")
                    + (f" ({used})" if used else "")
                )
            out.append(
                head
                + " | ".join(f"{f}: " + "; ".join(names) for f, names in files.items())
            )
            continue
        groups = {}
        for r in rows[:_HELD_NAMED]:
            for main in r.get("packages") or ("",):
                groups.setdefault(main, []).append(r)
        parts = []
        for main in sorted(groups, key=lambda m: (m == "", -len(groups[m]), m)):
            members = groups[main]
            if main:
                symbols = list(
                    dict.fromkeys(
                        _short(s)
                        for r in members
                        for s in (r.get("packages") or {}).get(main, ())
                        if "." in s
                    )
                )
                label = f"use {main}" + (
                    f" ({', '.join(symbols[:6])})" if symbols else ""
                )
            else:
                label = "use no outside package"
            names = []
            last = None
            for r in members:
                p = r["place"]
                where = f"{p.name}" + (f":{p.line}" if p.line else "")
                if p.file != last:
                    where = f"{p.file}: {where}"
                    last = p.file
                names.append(where)
            parts.append(f"{len(members)} {label}: " + ", ".join(names))
        text = head + " | ".join(parts)
        if len(rows) > _HELD_NAMED:
            text += f" | and {len(rows) - _HELD_NAMED} more"
        out.append(text)
    return out


def _area(place):
    """The area a place is in: its directory, the unit a package or module
    of code lives in (``pkg/services/ngalert/store``). A wider prefix
    (``pkg/services/ngalert``, a whole module) is too coarse to judge with
    one note."""
    parts = (place.file or "?").split("/")[:-1]
    return "/".join(parts) or (place.file or "?")


def _in_area(place, area):
    return bool(place.file) and place.file.startswith(area.rstrip("/") + "/")


# Areas a refused note names per place it was given; the rest are counted
# (checkPlan names them all), so a refusal stays short.
_WIDE_SHOWN = 8
# A planned package used in more than this share of the reached areas (and
# more than this many) is background, not evidence about one area.
_SHARED_SHARE = 0.1
_SHARED_MIN_AREAS = 5
_AREAS_SHOWN = 40


_GROUPS_SHOWN = 40


def _one_input_question(blocking, reached, decided):
    """Callers leaving out an input a step's code now depends on, asked as
    one question about the step: what its code does when the input is
    missing answers for every such caller (``without``), whatever their
    number. The callers are named once, with their group ids for the ones
    that should pass it instead."""
    of = {
        a: r["input_of"]
        for a, r in _open(reached, decided).items()
        if r.get("asked") == "input" and r.get("input_of")
    }
    kept, asked = [], {}
    for text, anchors in blocking:
        keys = {of.get(a) for a in anchors}
        if not anchors or None in keys or len(keys) != 1:
            kept.append((text, anchors))
            continue
        one = asked.setdefault(keys.pop(), {"ids": [], "names": [], "anchors": []})
        one["ids"].append(text.partition(":")[0])
        one["anchors"].extend(anchors)
        for a in anchors:
            name = reached[a]["place"].name
            name = fmt.short_name(name) or name
            if name not in one["names"]:
                one["names"].append(name)
    lines = []
    for (step, part), one in sorted(asked.items(), key=lambda kv: str(kv[0])):
        names = one["names"]
        shown = ", ".join(names[:5]) + (f" +{len(names) - 5}" if len(names) > 5 else "")
        lines.append(
            (
                f"{step} depends on {part}; {len(names)} place(s) reach it "
                f"without {part}: {shown}. One answer covers them all: "
                f"{step} given again with without= (what its code does then) "
                f"and replaces={step}. A caller is answered alone by its id: "
                f"{', '.join(one['ids'][:6])}",
                one["anchors"],
            )
        )
    return lines + kept


def _stated_lines(rows):
    """``s1a2b3c4: step s3 says ..., via X, in api: 4 place(s) to decide:
    file:line Name, ...``: the places a statement reaches, one line per
    group, the first few named (``_STATED_SHOWN``) and the rest counted.
    Each needs a decision before the plan is green: the group's id decides
    them all, a place's file:line one."""
    by = {}
    for r in rows:
        by.setdefault(r.get("group") or "", []).append(r)
    out = []

    # Where outside input reaches a changed check unguarded comes first,
    # then where it passes a planned check on the way, then the rest.
    # Within a rank, entries history changed most often together with the
    # plan's code come first. A new input is lost most surely where a record
    # is rebuilt without it, then where a call passes none, then where the
    # value comes from code that gives none, then where it is only handed on.
    # Groups only reached because new code will use what they already use
    # (``peers``) come after the groups the change itself reaches; among
    # them, the fewest users first (a rarely used piece says more).
    def only_peers(rs):
        return all(r.get("statements") == {"peers"} for r in rs)

    for gid, rs in sorted(
        by.items(),
        key=lambda kv: (
            min(r.get("origin_rank", 9) for r in kv[1]),
            min(r.get("input_rank", 9) for r in kv[1]),
            only_peers(kv[1]),
            -max(r.get("changed_with", 0) for r in kv[1]),
            len(kv[1]) if only_peers(kv[1]) else -len(kv[1]),
            kv[0],
        ),
    ):
        rs = sorted(rs, key=lambda r: (r["place"].file or "", r["place"].line or 0))
        more = len(rs) - _STATED_SHOWN
        out.append(
            f"{gid}: {rs[0].get('group_label') or 'reached by a statement'}: "
            f"{len(rs)} place(s) to decide: "
            + ", ".join(
                f"{_in_group(r['place'].file, rs)}:{r['place'].line} {r['place'].name}"
                + (f" | {r['code_line']}" if r.get("code_line") else "")
                for r in rs[:_STATED_SHOWN]
            )
            + (
                f", and {more} more (the group's id decides them all; "
                f'checkPlan(report=true, parts=["open"]) names each)'
                if more > 0
                else ""
            )
        )
    return out


# Places named per statement group in a reply; the rest are counted.
_STATED_SHOWN = 20


def _in_group(path, rows):
    """``path`` as a group line writes it: relative to the area its label
    names (``in pkg/api``), which says the folder once for every place.
    A decision may name the place by that short path (``_resolve``)."""
    area = _area(rows[0]["place"])
    if not path or not path.startswith(area + "/"):
        return path
    return path[len(area) + 1 :]


def _varied(rows, n):
    """``n`` examples that differ: a different file and a different use of
    the changed call's result first, so a group whose places do not all
    belong together shows it."""
    ranked = sorted(rows, key=lambda r: (r["place"].rank, r["place"].file or ""))
    out, files, uses = [], set(), set()
    for r in ranked:
        if len(out) == n:
            break
        if r["place"].file not in files and r.get("use") not in uses:
            out.append(r)
            files.add(r["place"].file)
            uses.add(r.get("use"))
    for r in ranked:
        if len(out) == n:
            break
        if r not in out and r["place"].file not in files:
            out.append(r)
            files.add(r["place"].file)
    return out + [r for r in ranked if r not in out][: n - len(out)]


def _group_lines(rows, examples=3, cap=_GROUPS_SHOWN):
    """``g1a2b3c4d: 12 code places in api, directly through ...: 12 re-test
    place(s) in 5 file(s); e.g. ...``, largest first: one line per impact
    group, decided at once by its id or split by its places."""
    by = {}
    for r in rows:
        by.setdefault(r["group"], []).append(r)
    ranked = sorted(by.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    out = []
    shown = ranked if cap is None else ranked[:cap]
    for gid, rs in shown:
        files = {r["place"].file for r in rs}
        uses = sorted({r["use"] for r in rs if r.get("use")})
        out.append(
            f"{gid}: {rs[0]['group_label']}: {len(rs)} re-test place(s) in "
            f"{len(files)} file(s)"
            + (f"; results {', '.join(uses)}" if len(uses) > 1 else "")
            + "; e.g. "
            + "; ".join(_evidence(r) for r in _varied(rs, examples))
            + _direct_users(rs, examples)
        )
    if len(ranked) > len(shown):
        out.append(
            f"{len(ranked) - len(shown)} more group(s): "
            + ", ".join(f"{gid} ({len(rs)})" for gid, rs in ranked[len(shown) :])
        )
    return out


def _direct_users(rows, examples):
    """``; every direct user: file:line name, ...`` for a group's places
    one link from a step's code (its callers and readers), when the examples
    do not already show them all: they are the code a change to that
    function meets first, so each is named, not counted."""
    direct = sorted(
        (r for r in rows if r.get("group_depth") == 1),
        key=lambda r: (r["place"].file or "", r["place"].line or 0),
    )
    if len(direct) <= examples:
        return ""
    return "; every direct user: " + ", ".join(
        f"{r['place'].file}:{r['place'].line} {r['place'].name}" for r in direct
    )


_CHANGED = "\0changed"


def _asked_by_file(reached, decided):
    """The undecided places in files the plan changes, by file; under ``_CHANGED`` the names the plan changes per file."""
    changed, asked = {}, {}
    for a, r in reached.items():
        p = r["place"]
        if not p.file or ps._is_test(p.file) or p.generated:
            continue
        verdict = decided.get(a, {}).get("verdict")
        if r["auto"] == "step" or verdict in ("change", "covered"):
            changed.setdefault(p.file, []).append(p.name)
        elif (
            not r["auto"]
            and a not in decided
            and r["kind"] not in _MUST
            and not r.get("only")
        ):
            asked.setdefault(p.file, []).append(r)
    out = {f: asked[f] for f in set(asked) & set(changed)}
    out[_CHANGED] = changed
    return out


def _group_question_rows(reached, decided):
    """The re-test places ``_group_questions`` asks about: outside the files
    the plan changes, not tests, not generated."""
    changed = {
        r["place"].file
        for a, r in reached.items()
        if r["auto"] == "step"
        or decided.get(a, {}).get("verdict") in ("change", "covered")
    }
    return [
        r
        for r in _unasked(reached, decided).values()
        if r["place"].file not in changed
        and not r["place"].test
        and not r["place"].generated
    ]


def _group_questions(reached, decided, shown=None):
    """The places the change reaches outside the files the plan changes that
    no one is asked about (see ``_unasked``), by impact group (else by
    area), largest first, each with varied examples. The answer leaves them
    out until a decision says they change, so only the groups that do need
    an answer: decided change by the group's id, or split by deciding its
    places."""
    rows = _group_question_rows(reached, decided)
    # Two varied examples per group: a plan reaching far lists hundreds of
    # groups, most of which stay, so each line is kept short.
    grouped = [r for r in rows if r.get("group")]
    # Replies stay in the conversation: a group an earlier reply named is
    # counted by its id, not described again (``shown`` keeps the ids).
    earlier = set()
    if shown is not None:
        earlier = {r["group"] for r in grouped if r["group"] in shown}
        shown.update(r["group"] for r in grouped)
    lines = _group_lines(
        [r for r in grouped if r["group"] not in earlier], examples=2, cap=None
    )
    if earlier:
        lines.append(
            f"{len(earlier)} group(s) named in an earlier reply still have no "
            "answer: " + ", ".join(sorted(earlier))
        )
    return lines + _areas([r for r in rows if not r.get("group")])


def _exit_lines(rows):
    """Places that skip the changed check, each with where it sends the
    data: places that read the same data without the same check are
    listed under one line that says so, instead of each repeating it."""
    groups = {}
    for r in rows:
        groups.setdefault(r.get("lead") if r.get("way") else None, []).append(r)
    out = []
    for lead, members in groups.items():
        if lead is None or len(members) == 1:
            out += [_evidence(r) for r in members]
            continue
        out.append(
            f"{len(members)} place(s) below {lead} (they skip the changed "
            "check) and send it out:"
        )
        out += [_evidence(dict(r, why=r["way"])) for r in members]
    return out


def _shared_calls(rows, packages=4, symbols=4):
    """``google.golang.org/grpc in 3 place(s): status.Errorf, codes.Internal``:
    the outside packages these places share with the planned code, most
    used first, with the library names they call."""
    counts, calls = {}, {}
    for r in rows:
        for name, used in (r.get("shared") or {}).items():
            counts[name] = counts.get(name, 0) + 1
            seen = calls.setdefault(name, [])
            seen.extend(
                c for c in (_short(u) for u in used if "." in u) if c not in seen
            )
    return "; ".join(
        f"{name} in {n} place(s)"
        + (f": {', '.join(calls[name][:symbols])}" if calls[name] else "")
        for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:packages]
    )


def _areas(rows, examples=2):
    """``area: N re-test place(s) in F file(s), e.g. ...``, largest first."""
    by = {}
    for r in rows:
        by.setdefault(_area(r["place"]), []).append(r)
    out, ranked = [], sorted(by.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    if len(ranked) > _AREAS_SHOWN:
        rest = ranked[_AREAS_SHOWN:]
        ranked = ranked[:_AREAS_SHOWN]
    else:
        rest = []
    for area, rs in ranked:
        files = {r["place"].file for r in rs}
        shown = sorted(rs, key=lambda r: (r["place"].rank, r["place"].file or ""))
        used = _shared_calls(rs)
        out.append(
            f"{area}: {len(rs)} re-test place(s) in {len(files)} file(s)"
            + (f"; library calls shared with the planned code: {used}" if used else "")
            + "; e.g. "
            + "; ".join(_evidence(r) for r in shown[:examples])
        )
    if rest:
        out.append(
            f"{len(rest)} more area(s): "
            + ", ".join(f"{area} ({len(rs)})" for area, rs in rest)
        )
    return out


def _components(rows):
    """Open places by component, coarse first: ``{component: (files, places)}``."""
    out = {}
    for row in rows:
        p = row["place"]
        group = p.component or (p.file.split("/")[0] if p.file else "?")
        files, n = out.get(group, (set(), 0))
        files.add(p.file)
        out[group] = (files, n + 1)
    return [
        f"{g}: {n} place(s) in {len(files)} file(s)"
        for g, (files, n) in sorted(out.items(), key=lambda kv: -kv[1][1])
    ]


def _tests_apart(rows):
    hand = [r for r in rows if not r["place"].test and not r["place"].generated]
    tests = [r for r in rows if r["place"].test or r["place"].generated]
    return hand, tests


def _summary(plan, reached, decided):
    open_ = _open(reached, decided)
    steps = sum(1 for r in reached.values() if r["auto"] == "step")
    plan_places = sum(
        1
        for a, r in reached.items()
        if r["auto"] or decided.get(a, {}).get("verdict") in ("change", "covered")
    )
    suggested = sum(
        1 for a, r in reached.items() if r["auto"] == "suggested" and a not in decided
    )
    # Re-test places outside the files the plan changes are counted, not
    # asked about; those inside them are open questions like any other.
    by_file = _asked_by_file(reached, decided)
    by_file.pop(_CHANGED)
    asked_rows = {id(r) for rows in by_file.values() for r in rows}
    unasked = sum(
        1 for r in _unasked(reached, decided).values() if id(r) not in asked_rows
    )
    # Who settled each reached place: the engine (a step's own code, a
    # follow-on edit it proves, a re-test it counts), the agent (a decision),
    # or no one yet. How far the engine carries a change shows here, for
    # every kind of change, including those it can only reach, not sort.
    by_engine = sum(1 for a, r in reached.items() if r["auto"] and a not in decided)
    by_engine += unasked
    by_agent = sum(1 for a in reached if a in decided)
    text = (
        f"The plan reaches {len(reached)} place(s): {plan_places} in the plan "
        f"({steps} step target(s)"
        + (
            f", {suggested} suggested edit(s) a step provably breaks, kept "
            "unless the design changes"
            if suggested
            else ""
        )
        + f"), {len(open_)} still without a decision"
        + (f", {unasked} re-test place(s) counted, not asked about" if unasked else "")
        + f". Settled by the engine: {by_engine}; by your decisions: {by_agent}; "
        f"open: {len(open_)}."
    )
    blocking, optional = _questions(reached, decided)
    asking = min(len(blocking), _ASK_AT_ONCE)
    judging = min(len(optional), _ASK_AT_ONCE - asking)
    asked_now = {
        a for _, anchors in blocking[:asking] + optional[:judging] for a in anchors
    }
    look = sum(
        1
        for a, r in open_.items()
        if a not in asked_now and not r["place"].test and not r["place"].generated
    )
    text += (
        f" Asked of you now: {asking} question(s) keeping it from green"
        + (f" ({len(blocking)} in all)" if len(blocking) > asking else "")
        + f", {judging} more to judge; {look} place(s) to look at, counted "
        "in the answer, not asked."
    )
    return {
        "steps": len(_steps(plan)),
        "reached": len(reached),
        "in_plan": plan_places,
        "suggested": suggested,
        "open": len(open_),
        "retest_not_asked": unasked,
        "settled_by_engine": by_engine,
        "settled_by_agent": by_agent,
        "blocking": len(blocking),
        "look_here": look,
        "text": text,
    }


async def _drop_held(service, session_id, step_id):
    """Drop a step from the plan's session when the session holds it: a
    step adding new code that names no existing target is the plan's
    alone, so removing or rewording it drops nothing there."""
    if step_id in ps.held_edits(service, session_id):
        await ps.drop_edit(service, session_id, step_id)


def _steps(plan):
    steps = OrderedDict()
    for commit in plan["commits"]:
        if commit["commit_id"] in plan["reverted"]:
            continue
        change = commit["change"]
        if change.get("kind") == "add_step":
            for step in change["steps"]:
                steps[step["id"]] = step
        elif change.get("kind") == "remove_step":
            steps.pop(change["step"], None)
    return steps


async def _rebuild(plan):
    """Replay the plan's steps into a fresh session (after a revert, a
    removed step, a restart or a newer snapshot)."""
    service = plan["service"]
    # The intent is read again so the replayed session keeps what it names
    # (its start items, and the libraries no step covers yet).
    opened = await ps.open_plan(
        service, plan["repo_url"], snapshot_id=plan["snapshot_id"], title=plan["title"]
    )
    plan["session_id"] = opened["session_id"]
    await _follow_targets(plan)
    changes = _changes(plan)
    for c in changes:
        edit = ov.session_edit(c, ov.proposed_names(changes))
        if edit:
            await ps.add_edit(service, plan["session_id"], edit)


def _change(step):
    """A stored step in the general form (steps stored before the overlay
    were plan-session edits; their op names are shorthands)."""
    step = dict(step)
    if step.get("op") == "add" and not step.get("name"):
        step["name"] = step.get("replacement") or step.get("to") or step.get("target")
    ident = step.get("id")
    c = ov.normal(step)
    c["id"] = ident
    for key in ("to_is_new", "name_taken_in", "links"):
        if step.get(key) is not None:
            c[key] = step[key]
    return c


def _changes(plan):
    """The plan's steps in the general form, each on the code it names on
    the plan's snapshot (see ``_follow_targets``)."""
    moved = plan.get("target_moves") or {}
    out = []
    for step in _steps(plan).values():
        c = _change(step)
        if c["id"] in moved:
            c["target"] = moved[c["id"]][1]
        out.append(c)
    return out


_CODE_OF = """
MATCH (n:GraphNode {repo_url: $repo_url, snapshot_id: $then,
                    qualified_name: $qn})
RETURN n.source_code AS code, n.name AS name, labels(n) AS labels
LIMIT 1
"""

_NEW_OF_KIND = """
MATCH (n:`{kind}` {{repo_url: $repo_url, snapshot_id: $snapshot_id}})
WHERE n.source_code IS NOT NULL
  AND NOT EXISTS {{
    MATCH (o:GraphNode {{repo_url: $repo_url, snapshot_id: $then,
                         qualified_name: n.qualified_name}})
  }}
RETURN n.qualified_name AS qn, n.name AS name, n.source_code AS code
"""


async def _same_code(plan, qualified_name, then):
    """The qualified name, on the plan's snapshot, of the declaration
    ``qualified_name`` named on snapshot ``then``: the same qualified name
    if it is still there, else the one declaration of the same kind, new
    since ``then``, holding the same code (renamed or moved). None when
    there is none or more than one."""
    service, repo = plan["service"], plan["repo_url"]
    found, _ = await ov.lookup(service, qualified_name, repo, plan["snapshot_id"])
    if found and found.get("qualified_name") == qualified_name:
        return qualified_name
    rows = await _read(service, _CODE_OF, repo_url=repo, then=then, qn=qualified_name)
    if not rows:
        return None
    code = ci.fingerprint(rows[0]["code"], rows[0]["name"])
    own = sorted(set(rows[0]["labels"] or ()) - {"GraphNode", "Symbol", "Contract"})
    if not code or not own or not re.fullmatch(r"\w+", own[0]):
        return None
    cache = plan.setdefault("kind_codes", {})
    memo = (own[0], then, plan["snapshot_id"])
    if memo not in cache:
        found_rows = await _read(
            service,
            _NEW_OF_KIND.format(kind=own[0]),
            repo_url=repo,
            snapshot_id=plan["snapshot_id"],
            then=then,
        )
        by_code = {}
        for r in found_rows:
            fp = ci.fingerprint(r["code"], r["name"])
            if fp:
                by_code.setdefault(fp, []).append(r["qn"])
        cache[memo] = by_code
    hits = cache[memo].get(code) or []
    return hits[0] if len(hits) == 1 else None


async def _follow_targets(plan):
    """Steps follow their code to a newer snapshot. A step added on another
    snapshot whose target names code that is no longer there under that
    name (renamed, moved, or a ``file:line`` now holding other code) is
    pointed, in memory, at the same declaration on the plan's snapshot (see
    ``_same_code``); the stored step keeps its target. ``target_moves`` is
    ``{step id: (old target, new target)}``."""
    added = {
        s["id"]: c.get("snapshot")
        for c in plan["commits"]
        if c["change"].get("kind") == "add_step"
        for s in c["change"]["steps"]
    }
    service, repo, now = plan["service"], plan["repo_url"], plan["snapshot_id"]
    moves = {}
    for step in _steps(plan).values():
        c = _change(step)
        then, target = added.get(c["id"]), c.get("target")
        if not target or not then or then == now:
            continue
        old, _ = await ov.lookup(service, target, repo, then)
        if not old or not old.get("qualified_name"):
            continue  # code the plan adds, or not code
        new, _ = await ov.lookup(service, target, repo, now)
        if new and new.get("qualified_name") == old["qualified_name"]:
            continue
        to = await _same_code(plan, old["qualified_name"], then)
        if to and (not new or new.get("qualified_name") != to):
            moves[c["id"]] = (target, to)
    plan["target_moves"] = moves


def _overlay(plan):
    session = ps._session(plan["service"], plan["session_id"])
    return ov.entries(_changes(plan), session["edits"])


def _read_ahead(record, given):
    """Start reading what each of a call's steps reaches, side by side and
    before the plan itself is read, so the steps of one call share its time
    instead of each waiting for the one before. A step takes its read when
    it is added; a step that turns out different reads afresh."""
    earlier = _changes(record)
    edits, normals = [], []
    for edit in given:
        try:
            c = ov.normal(edit)
        except (ValueError, KeyError, TypeError):
            continue
        if c["op"] == "add" and "uses" not in c:
            continue
        c.pop("replaces", None)
        c["id"] = _new_id(record) if not normals else _bump(normals[-1]["id"], record)
        normals.append(c)
        try:
            one = ov.session_edit(c, ov.proposed_names(earlier + normals))
        except (ValueError, KeyError, TypeError):
            continue
        if one:
            edits.append(one)
    ps.read_ahead(record["service"], record["session_id"], edits)


def _bump(ident, plan):
    """The id after ``ident`` that is still free."""
    n = int(ident[1:]) + 1
    while _new_id_taken(plan, f"e{n}"):
        n += 1
    return f"e{n}"


def _new_id_taken(plan, ident):
    if ident in ps._session(plan["service"], plan["session_id"])["edits"]:
        return True
    return any(
        ident == s["id"]
        for commit in plan["commits"]
        if commit["change"].get("kind") == "add_step"
        for s in commit["change"]["steps"]
    )


def _new_id(plan):
    """Step ids are never reused within a plan, removed steps included."""
    used = set(ps._session(plan["service"], plan["session_id"])["edits"])
    for commit in plan["commits"]:
        if commit["change"].get("kind") == "add_step":
            used |= {s["id"] for s in commit["change"]["steps"]}
    n = 1
    while f"e{n}" in used:
        n += 1
    return f"e{n}"


async def _load(service, plan_id, branch="draft"):
    store = _plans(service)
    if plan_id in store and store[plan_id]["branch"] == branch:
        store.move_to_end(plan_id)
        plan = store[plan_id]
        await snapshot_store.warm(service, plan["repo_url"], plan["snapshot_id"])
        # Plan sessions are evicted oldest first; replay the steps if this
        # plan's was.
        if plan["session_id"] not in ps._sessions(service):
            await _rebuild(plan)
        return plan
    head, commits = await pl.read(service, plan_id, branch)
    if head is None:
        raise ValueError(f"no plan {plan_id!r}; open one with editPlan(intent=...)")
    await snapshot_store.warm(service, head["repo"], head["snapshot"])
    plan = {
        "service": service,
        "plan_id": plan_id,
        "title": head["title"],
        "repo_url": head["repo"],
        "snapshot_id": head["snapshot"],
        "branch": branch,
        "commits": commits,
        "reverted": set(),
    }
    for c in plan["commits"]:
        if c["change"].get("kind") == "revert":
            plan["reverted"].add(c["change"]["commit"])
        if c["change"].get("kind") == "intent" and c["change"].get("about"):
            await _resolve_about(plan, c["change"]["about"])
    while len(store) >= MAX_PLANS:
        store.popitem(last=False)
    store[plan_id] = plan
    await _rebuild(plan)
    return plan


async def _commit(plan, change, message, author="agent"):
    commit = {
        "commit_id": "c-" + uuid4().hex[:10],
        "seq": len(plan["commits"]) + 1,
        "change": change,
        "author": author,
        "message": message,
        "at": _now(),
        "snapshot": plan["snapshot_id"],
    }
    lid = await pl.ensure(
        plan["service"],
        plan["plan_id"],
        plan["branch"],
        plan["title"],
        plan["repo_url"],
        plan["snapshot_id"],
        author,
    )
    await pl.append(plan["service"], lid, commit)
    plan["commits"].append(commit)
    return commit


async def _materialize(plan, reached, decided):
    """Write the plan's proposed code as its branch's layer, then read
    what it does to the flows."""
    await pl.sync(plan, reached, decided, _overlay(plan))
    await _refresh_flows(plan)


async def _documents(plan):
    """Write the plan's decision documents on its branch and return the
    stale ones: ``{document id: [reason, ...]}``."""
    docs = docs_.documents(plan)
    located = await docs_.locate(
        plan["service"],
        docs,
        plan["repo_url"],
        plan["snapshot_id"],
        plan.setdefault("doc_follow", {}),
    )
    flagged = docs_.stale(docs, located, set(_steps(plan)))
    await pl.write_documents(plan, docs, located, flagged)
    return flagged


def _resolve(spec, reached, open_only):
    """Anchors a decision names: ``file:line``, ``file#Name``, a whole
    file, an impact group's id, an area or a component name (every open
    place in it)."""
    pool = {a: r for a, r in reached.items() if not open_only or a in open_only}
    if spec in reached:
        return [spec]
    head, _, name = spec.strip().partition(" ")
    if name and head.rpartition(":")[2].isdigit():
        # A place as a round lists it: ``file:line Name``.
        return _resolve(head, reached, open_only)
    hits = [a for a, r in pool.items() if r.get("group") == spec]
    if hits:
        return hits
    path, _, line = spec.rpartition(":")
    if line.isdigit():
        hits = [
            a
            for a, r in reached.items()
            if any(
                abs(n - int(line)) <= 2
                for n in (r.get("lines") or ()) or [r["place"].line or -9]
            )
            and _same_file(r["place"].file, path)
        ]
        # A short path (as a group line writes it) that ends two reached
        # files names neither: the decision must say which.
        if len({reached[a]["place"].file for a in hits}) == 1:
            # The place nearest the line given is the one meant.
            def gap(a):
                r = reached[a]
                return min(
                    abs(n - int(line))
                    for n in (r.get("lines") or ()) or [r["place"].line or -9]
                )

            return sorted(hits, key=gap)[:1]
        if hits:
            return []
    # A place listed by its own name (a whole file's row is named by its
    # path) is that place, not everything in the file.
    hits = [a for a, r in pool.items() if r["place"].name == spec.strip()]
    if hits:
        return hits
    hits = [a for a, r in pool.items() if _same_file(r["place"].file, spec)]
    if hits:
        return hits
    hits = [a for a, r in pool.items() if r["place"].component == spec]
    if hits:
        return hits
    hits = [a for a, r in pool.items() if _in_area(r["place"], spec)]
    if hits:
        return hits
    return [
        a
        for a, r in reached.items()
        if r["place"].name == spec or r["place"].name.endswith("." + spec)
    ]


# How a verdict reads in a reply.
_VERDICT_WORDS = {"not_same": "no change needed", "said": "you said"}


def _decided_section(record):
    """The final answer's decisions on what the change crosses (stored
    data, served contracts): each answer that changes something, with its
    reason, once."""
    seen, lines = [], []
    for name, made in rounds.boundary_decisions(record).items():
        if made.get("verdict") != "change" or any(m is made for m in seen):
            continue
        seen.append(made)
        what = ", ".join(made.get("lines") or made.get("names") or [name])
        lines.append(f"- {what}: {made.get('reason') or 'changes'}")
    if not lines:
        return ""
    return "\n## Decided\n" + "\n".join(lines) + "\n"


def _recorded_line(names, verdict, covered_by, reason):
    """A RECORDED line: the names a decision answered and how."""
    return (
        ", ".join(names[:4])
        + (f" +{len(names) - 4}" if len(names) > 4 else "")
        + f": {_VERDICT_WORDS.get(verdict, verdict)}"
        + (
            f" by {covered_by}"
            if covered_by and verdict in ("covered", "no change needed")
            else ""
        )
        + (f" ({reason[:80]})" if reason else "")
    )


async def _tables_kept_out(record):
    """Tables the agent said a changed type's new member stays out of: a
    ``not_same`` answer to a DECIDE line about stored data
    (``X: stored in t``, or a table's own ``t: stored data changes``)."""
    out_of = {
        n
        for n, made in rounds.boundary_decisions(record).items()
        if made.get("verdict") == "not_same"
    }
    if not out_of:
        return set()
    tables = set()
    for line in await rounds._boundaries(
        record["service"], _step_nodes(record), _steps(record)
    ):
        head, _, rest = line.partition(":")
        if not set(rounds.line_names(line)) & out_of:
            continue
        rest = rest.strip()
        if rest.startswith("stored in "):
            tables |= {t.strip() for t in rest[10:].split(";")[0].split(",")}
        elif rest.startswith("stored data changes"):
            tables.add(head.strip())
    return tables


async def _boundary_names(record, walked=None):
    """``{lower-case name: [names]}`` of what the plan's DECIDE lines are
    about (``rounds._boundaries``): the names before each line's colon.
    ``walked`` (a set) gets the lower-case names only NO STEP ON THE WAY
    prints: code on a path, which is also a reached place."""
    out = {}
    for line in await rounds._boundaries(
        record["service"], _step_nodes(record), _steps(record)
    ):
        names = rounds.line_names(line)
        for name in names:
            out.setdefault(name.lower(), [name])
        # The whole head as printed (``Bookmark, BookmarkDTO``) names them all.
        head = line.split(":", 1)[0].strip()
        if len(names) > 1:
            out.setdefault(head.lower(), names)
        # An entry point the line prints answers it by its route.
        for route in re.findall(
            r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) /[^\s,;)]*", line
        ):
            out.setdefault(route.lower(), [route])
    # The entry points NO STEP ON THE WAY names, and the code under them.
    printed = set()
    await rounds.goal_check(
        record["service"],
        record.get("about") or (),
        _step_nodes(record),
        _steps(record),
        names=printed,
    )
    for name in printed:
        if walked is not None and name.lower() not in out:
            walked.add(name.lower())
        out.setdefault(name.lower(), [name])
    return out


def _not_found(spec, reached):
    """Why a decision's ``spec`` named no place: a short ``file:line`` that
    ends more than one reached file says which files it could be."""
    if _QUESTION_ID.fullmatch(str(spec).strip()):
        return (
            f"{spec}: no question has this id now (a step since changed the "
            "questions); checkPlan lists the current ids, or name the place "
            "by file:line"
        )
    path, _, line = spec.rpartition(":")
    files = sorted(
        {r["place"].file for r in reached.values() if _same_file(r["place"].file, path)}
    )
    if line.isdigit() and len(files) > 1:
        return (
            f"{spec}: {path} ends more than one file the plan reaches "
            f"({', '.join(files[:5])}): name the file with its folder"
        )
    return (
        f"{spec}: not a place the plan reaches (use file:line, a file or a "
        "component from checkPlan)"
    )


def _same_file(a, b):
    return bool(a and b) and (a == b or a.endswith("/" + b) or b.endswith("/" + a))


def _next(open_rows, contradicted, unchecked=None):
    if contradicted:
        return (
            "Decide again on the contradicted places (editPlan with decide), "
            "or add a step for them."
        )
    if not open_rows:
        return (
            "Nothing reached is undecided. If the wider impact is covered, "
            "the plan is ready: checkPlan(report=true) lists it for the "
            "report; otherwise add the next step (a preparation, a consumer, "
            "a contract) with editPlan."
        )
    hand, _ = _tests_apart(open_rows)
    rows = hand or open_rows
    must = [r for r in rows if r["kind"] in _MUST]
    if must:
        return (
            f"{len(must)} must-change place(s) have no step (each listed with "
            "the link that ties it to the change). Add steps for them, or "
            "narrow the step that forces them if they really stay as they "
            "are."
        )
    if unchecked:
        first = min(unchecked)
        return (
            f"{len(unchecked)} place(s) take outside input to a check a step "
            "removes or changes, with no other check on the way (listed in "
            "unchecked_inputs). For each, one answer: keep a check there (a "
            f'step, then editPlan decide=["{first}"], verdict="change", '
            "covered_by=that step, reason=...), or name the check that still "
            'runs on its path (verdict="not_same", checked_by=that check, '
            "reason=...)."
        )
    missing = _no_input(rows)
    if missing:
        first = min(missing)
        return (
            f"{len(missing)} caller(s) of code whose new behaviour depends on "
            "an input pass no such input, so they keep the old behaviour "
            "(listed in no_input). For each, one answer: make it pass the "
            f'input (a step, or editPlan decide=["{first}"], verdict="change", '
            "reason=...), or say why the old behaviour is right there "
            '(verdict="not_same", reason=...).'
        )
    skipped = _skips_check(rows)
    if skipped:
        first = min(skipped)
        return (
            f"{len(skipped)} place(s) take the key of rows pointing at the "
            "rows a changed check guards from outside and read those rows "
            "without the check (listed in skips_check). For each, one answer: "
            f'add the check there (a step, or editPlan decide=["{first}"], '
            'verdict="change", reason=...), or say why those rows need none '
            '(verdict="not_same", reason=...).'
        )
    # Questions above keep the plan from green; the rest are asked to
    # judge, a few at a time (``_answer_now``), and the places beyond them
    # are counted in the answer, not asked.
    return (
        "Nothing keeps the plan from green. answer_now.also asks the few "
        "open questions the graph could not settle (a path past the changed "
        "check, code doing the same work, a piece the new code will use, a "
        "group a statement reaches): answer those you can tell, with a step "
        "where code there changes in its own way. The other open places are "
        "counted in the answer to look at; nobody is asked about them."
    )


_OLD_TOOLS = {
    "addPlanEdit": "editPlan",
    "getPlan": "checkPlan",
    "reviewPlan": "checkPlan",
}


def _retool(value):
    """Plan-session hints name the session tools; the agent has editPlan and
    checkPlan."""
    if isinstance(value, str):
        for old, new in _OLD_TOOLS.items():
            value = value.replace(old + "(", new + "(")
        return value.replace("addPlanEdit call", "editPlan call")
    if isinstance(value, list):
        return [_retool(v) for v in value]
    return value


def _defaulted(text, name):
    """Whether a parameter or member as written (``x: int = 0``, ``x?:
    string``, ``x = None``) has a default or is marked optional: code
    that does not pass it gets that default."""
    text = str(text or "").strip()
    head = re.match(r"\s*[*&]*\s*([A-Za-z_$][\w$]*)(\??)", text)
    if not head or head.group(1) != name:
        return False
    if head.group(2):
        return True
    depth = 0
    for ch in text[head.end():]:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        elif ch == "=" and depth == 0:
            return True
    return False


def _param_text(signature, name):
    """The text of parameter ``name`` in a header, or ''."""
    from .shape import _header, _split_top

    h = _header(signature or "")
    if h is None:
        return ""
    for part in _split_top(h[1]):
        if _defaulted(part, name) or re.match(
            rf"\s*[*&]*\s*{re.escape(name)}\b", part
        ):
            return part
    return ""


def _new_member_steps(c, edit, answer):
    """The steps a step naming parts its target does not hold becomes: an
    add step on the target for each missing part (a plain name; a part
    written as a declaration, ``name?: Type``, by its name), and the step
    itself with the parts that exist. None when the answer is no such case."""
    missing = answer.get("missing") or []
    if answer.get("status") != "unknown_part" or not missing or edit.get("op") == "add":
        return None
    names = {}
    for p in missing:
        found = re.match(r"\s*([A-Za-z_$][\w$]*)", str(p))
        if not found:
            return None
        names[p] = found.group(1)
    out = [
        {
            "op": "add",
            "target": answer.get("owner") or edit.get("target"),
            "name": name,
            "uses": [],
            "note": edit.get("note")
            or f"member added by the step on {edit.get('target')}",
            # What the code does without the new member is said once, on
            # the step naming it, and holds for the member it adds.
            **({"without": edit["without"]} if edit.get("without") else {}),
        }
        for name in dict.fromkeys(names.values())
    ]
    # A member written with a default or marked optional says what code
    # without it gets: its default.
    for step, text in zip(out, dict(zip(names.values(), names.keys())).values()):
        if "without" not in step and _defaulted(text, step["name"]):
            step["without"] = f"it takes its default ({str(text).strip()})"
    rest = [p for p in (c.get("parts") or ()) if p not in names]
    if rest:
        kept = {k: v for k, v in edit.items() if k != "id"}
        out.insert(0, {**kept, "parts": rest})
    return out


# Declarations a bare name names, and for each interface method among
# them the implementations it dispatches to.
_SAME_NAMED = (
    "MATCH (m {repo_url: $repo, snapshot_id: $snapshot}) "
    "WHERE (m.name = $name OR m.name ENDS WITH $dotted) "
    "AND (m:Function OR m:Method OR m:Field) "
    "OPTIONAL MATCH (m)-[:DISPATCHES_TO]->(i) "
    "RETURN elementId(m) AS id, m.name AS qname, m.file_path AS file, "
    "m.start_line AS line, collect(DISTINCT elementId(i)) AS impls"
)


_TYPE_LABELS = ("Class", "Struct", "Interface", "TypeAlias", "Record", "Enum")
_TYPES_OF = (
    "MATCH (n) WHERE elementId(n) IN $ids "
    "AND any(l IN labels(n) WHERE l IN $labels) RETURN count(n) AS n"
)


async def _member_add(record, edit):
    """An add step naming a member of a type that exists (``Owner.member``,
    or ``Owner.member: type = default``) is a step on the type giving the
    new member as a part: the way a developer says "add this field"."""
    name = str(edit.get("name") or "")
    if (
        edit.get("op") != "add"
        or edit.get("target")
        or "." not in name
        or str(edit.get("kind") or "field").lower() not in _MEMBER_KINDS
    ):
        return edit
    at_line = re.match(r"(\S+:\d+)\.(.+)", name)
    if at_line:
        # The owner picked by where it is (``src/x.ts:5.author``).
        owner, decl = at_line.group(1), at_line.group(2).strip()
    else:
        head = re.split(r"[:=(\s]", name, maxsplit=1)[0]
        if "." not in head or "/" in head:
            return edit
        owner = head.rsplit(".", 1)[0]
        decl = name[len(owner) + 1 :].strip()
    if not decl:
        return edit
    if not at_line:
        ids = await rounds.named(
            record["service"], record["repo_url"], record["snapshot_id"], owner
        )
        rows = ids and await rounds._read(
            record["service"], _TYPES_OF, ids=ids, labels=list(_TYPE_LABELS)
        )
        if not (rows and rows[0]["n"]):
            return edit
    out = {k: v for k, v in edit.items() if k not in ("op", "name", "kind", "uses")}
    return {**out, "op": "change_signature", "target": owner, "parts": [decl]}


async def _per_implementation(record, edit, refused=None):
    """A step on a name that names interface methods and the
    implementations they dispatch to becomes one step per implementation,
    plus the interface itself when its header changes: the agent means
    them all. A bare name naming several such families (one interface's
    stores, another's service) is refused with the families to choose
    from (into ``refused``); the interface's own name (``DB.GetTag``)
    takes that family alone."""
    target = str(edit.get("target") or "")
    if (
        edit.get("op") not in ("change_behaviour", "change_signature")
        or not target
        or re.search(r"[/:\s]", target)
    ):
        return [edit]
    bare = "." not in target
    rows = await rounds._read(
        record["service"],
        _SAME_NAMED,
        repo=record["repo_url"],
        snapshot=record["snapshot_id"],
        name=target,
        dotted="." + target.rsplit(".", 1)[-1] if not bare else "." + target,
    )
    if not bare:
        # The interface method named with its owner, and its implementations.
        heads = [r for r in rows if r["qname"] == target and r["impls"]]
        if len(heads) != 1:
            return [edit]
        rows = heads + [r for r in rows if r["id"] in set(heads[0]["impls"])]
    impls = {i for r in rows for i in r["impls"]}
    heads = {r["qname"] for r in rows if r["impls"]}
    if len(impls) < 2 or not all(
        r["id"] in impls or r["qname"] in heads for r in rows
    ):
        return [edit]
    families = [r for r in rows if r["impls"]]
    if bare and len({r["qname"] for r in families}) > 1:
        names = {r["id"]: r["qname"] for r in rows}
        choices = "; ".join(
            f"{f['qname']} (implemented by "
            + ", ".join(sorted(names.get(i, "?") for i in f["impls"]))
            + ")"
            for f in sorted(families, key=lambda f: f["qname"])
        )
        if refused is not None:
            refused.append(
                {
                    "target": target,
                    "says": (
                        f"{target} names methods of {len(families)} interfaces: "
                        f"{choices}. Name the one you mean (e.g. "
                        f"{families[0]['qname']}): it takes its implementations"
                    ),
                }
            )
            return []
        return [edit]
    keep = [r for r in rows if r["id"] in impls]
    if edit.get("op") == "change_signature":
        keep += [r for r in rows if r["qname"] in heads and r["file"]][:1]
    out = []
    for r in sorted(keep, key=lambda r: (r["file"] or "", r["line"] or 0)):
        unique = sum(1 for o in rows if o["qname"] == r["qname"]) == 1
        out.append(
            {**edit, "target": r["qname"] if unique else f"{r['file']}:{r['line']}"}
        )
    # The step's replaces applies once.
    for extra in out[1:]:
        extra.pop("replaces", None)
    return out


_FILE_THERE = (
    "MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot}) "
    "WHERE f.path = $path OR f.path ENDS WITH '/' + $path "
    "RETURN count(f) AS n"
)


_FOLDER_THERE = (
    "MATCH (f:File {repo_url: $repo, snapshot_id: $snapshot}) "
    "WHERE f.path STARTS WITH $path + '/' OR f.path CONTAINS '/' + $path + '/' "
    "RETURN count(f) AS n"
)


async def _new_file_in_folder(record, target, name):
    """The path of a new file when ``target`` is an existing folder and
    ``name`` is a file name in it that no file has yet, else None."""
    target = str(target or "").strip().rstrip("/")
    name = str(name or "").strip().lstrip("/")
    if not target or not re.fullmatch(r"[\w.@-]+(/[\w.@-]+)*", target):
        return None
    if not re.fullmatch(r"[\w.@-]+(/[\w.@-]+)*\.\w+", name):
        return None
    rows = await rounds._read(
        record["service"],
        _FOLDER_THERE,
        repo=record["repo_url"],
        snapshot=record["snapshot_id"],
        path=target,
    )
    if not (rows and rows[0]["n"]):
        return None
    path = f"{target}/{name}"
    return path if await _new_file(record, path) else None


async def _new_file(record, target):
    """Whether ``target`` is a file path (a folder and a file name) that
    no file in the snapshot has: a file a step creates."""
    target = str(target or "").strip()
    if not re.fullmatch(r"[\w.@-]+(/[\w.@-]+)+\.\w+", target):
        return False
    rows = await rounds._read(
        record["service"],
        _FILE_THERE,
        repo=record["repo_url"],
        snapshot=record["snapshot_id"],
        path=target,
    )
    return not (rows and rows[0]["n"])


_ADD_NEEDS_USES = (
    "An add step gives uses: the existing code, data or contracts the new "
    "code will use (names, or names the plan adds; [] when it uses nothing "
    "that exists). The code that already uses them is reached: change it, "
    "reuse it, or rule it out."
)


async def _shape_step(plan, c, edit, added, earlier):
    """Decide whether a step changes the shape of the code it changes, from
    the headers the step gives (see ``plan_shape``), and check the call both
    ways as a careful developer would: a shape change that breaks users
    says how it treats them (``callers``: change them all, keep them with
    parameters they may leave out, or add the new header beside the old);
    a shape that stays is checked against what the new behaviour ``uses``,
    and a declaration that does not reach that code today is suggested a
    shape change. Returns ``steps`` (the steps the step became), ``lines``
    saying what was decided, or ``refused`` with what the step must say."""
    service, session_id = plan["service"], plan["session_id"]
    if c["op"] != "modify":
        return {"steps": [c]}
    if c.get("aspect") == "signature":
        whole = await _whole_types(plan, c)
        if whole:
            await ps.drop_edit(service, session_id, c["id"])
            if any(_new_members(c, t) for t in whole):
                # A header listing members the type does not hold: the
                # members are added; the rest of the type keeps its shape.
                c = {**c, "aspect": "behaviour"}
                session_edit = ov.session_edit(
                    c, ov.proposed_names(earlier + added + [c])
                )
                answer = await ps.add_edit(service, session_id, session_edit)
                if answer.get("status") in (
                    "unknown_target",
                    "unknown_part",
                    "too_slow",
                ):
                    return {"steps": []}
                return await _member_adds(plan, c, whole, added, earlier)
            listed = "; ".join(
                f"{t['name']}: {', '.join(shape.part_name(m) for m in t['members'])}"
                for t in whole
            )
            return {
                "refused": {
                    "target": edit.get("target"),
                    "says": (
                        "A type's shape is its members: give a step on the type "
                        "itself (target the type) naming the members whose shape "
                        "changes as parts, so only the code using them must "
                        "change; a type whose members keep their shape is a "
                        f"behaviour change. Members: {listed}"
                    ),
                }
            }
        decls = await _shape_decls(plan, c)
        used = [d for d in decls if d["users"]]
        # A header given is compared even for code nobody calls directly:
        # code reached only through an interface or a reference breaks
        # only when the header really changes.
        if not used and not any(shape.given_for(c, d) for d in decls):
            return {"steps": [c]}
        if used and not any(shape.given_for(c, d) for d in used):
            # A step that says the shape changes without the headers: it
            # still says how it treats the users that break.
            asks, lines = [], []
            for d in used:
                choice = shape.choice_for(c, d)
                if choice not in shape.CHOICES:
                    asks.append(shape.break_ask(d, "the step says so"))
                elif choice in ("optional", "default"):
                    # Whether callers may leave the new parameters out is
                    # read from the header, never taken on the step's word.
                    asks.append(
                        f"{d['name']}: callers {choice} is read from the new "
                        "header: give it (signature), with the new parameters' "
                        "default, optional or variadic marks"
                    )
                elif choice == "beside":
                    asks.append(
                        f"{d['name']}: beside keeps it and adds the new header "
                        "under a new name: give that header (signature)"
                    )
                elif choice == "change":
                    lines.append(
                        f"{c['id']} {d['name']}: shape changes: its {d['users']} "
                        "user(s) are suggested edits"
                    )
            if asks:
                await ps.drop_edit(service, session_id, c["id"])
                return {
                    "refused": {"target": edit.get("target"), "says": "; ".join(asks)}
                }
            if all(shape.choice_for(c, d) == "change" for d in used):
                return {"steps": [c], "lines": lines}
            # Users kept with parameters they may leave out: a behaviour
            # change for them.
            await ps.drop_edit(service, session_id, c["id"])
            c = {**c, "aspect": "behaviour"}
            session_edit = ov.session_edit(c, ov.proposed_names(earlier + added + [c]))
            answer = await ps.add_edit(service, session_id, session_edit)
            if answer.get("status") in ("unknown_target", "unknown_part", "too_slow"):
                return {"steps": []}
            lines.append(
                f"{c['id']}: callers may leave the new parameters out; kept as a "
                "behaviour change"
            )
            stays = [d for d in decls if shape.choice_for(c, d) != "change"]
            breaks = [d for d in used if shape.choice_for(c, d) == "change"]
            needs = await _needs(plan, c, stays, earlier + added)
            return await _settle(
                plan, c, edit, added, earlier, breaks, stays, [], needs, lines
            )
        # A signature step that gives the headers: the engine decides its
        # shape from them, as for any other change.
        await ps.drop_edit(service, session_id, c["id"])
        c = {**c, "aspect": "behaviour"}
        session_edit = ov.session_edit(c, ov.proposed_names(earlier + added + [c]))
        answer = await ps.add_edit(service, session_id, session_edit)
        if answer.get("status") in ("unknown_target", "unknown_part", "too_slow"):
            return {"steps": []}
    elif c.get("aspect") == "behaviour":
        decls = await _shape_decls(plan, c)
    else:
        return {"steps": [c]}
    if not decls:
        whole = await _whole_types(plan, c)
        if any(_new_members(c, t) for t in whole):
            return await _member_adds(plan, c, whole, added, earlier)
        return {"steps": [c]}
    # A declaration the step gives no header for keeps the header it has
    # (the graph holds it): the step writes only what it changes. A step
    # that says nothing about what its code newly uses uses nothing new.
    used = [d for d in decls if d["users"]]
    kept = [d["name"] for d in used if not shape.given_for(c, d)]
    changed, stays, beside, asks, lines = [], [], [], [], []
    if kept:
        lines.append(
            f"{c['id']}: no header given for {', '.join(kept[:5])}"
            + (f" and {len(kept) - 5} more" if len(kept) > 5 else "")
            + "; kept as they are (a behaviour change)"
        )
    for d in decls:
        given = shape.given_for(c, d)
        if not given:
            stays.append(d)
            continue
        verdict, why = shape.compare(d["signature"], given)
        if verdict not in ("changed", "renamed"):
            stays.append(d)
            if verdict == "unknown":
                lines.append(
                    f"{c['id']} {d['name']}: {why}; kept as a behaviour change"
                )
            else:
                lines.append(f"{c['id']} {d['name']}: shape stays ({why})")
            continue
        if not d["users"]:
            changed.append(d)
            lines.append(f"{c['id']} {d['name']}: shape changes ({why}); no users")
            continue
        choice = shape.choice_for(c, d)
        if choice not in shape.CHOICES:
            asks.append(shape.break_ask(d, why))
        elif choice == "change":
            changed.append(d)
            lines.append(
                f"{c['id']} {d['name']}: shape changes ({why}): its "
                f"{d['users']} user(s) are suggested edits"
            )
        elif choice == "beside":
            new_name = shape._name((shape._header(given) or ("",))[0])
            if verdict != "renamed" or not new_name:
                asks.append(
                    f"{d['name']}: beside keeps it and adds the new header under "
                    "a new name: give that name in the header"
                )
            else:
                beside.append((d, new_name))
        else:
            asks.append(
                f"{d['name']}: callers {choice} needs a header whose new parameters "
                f"callers may leave out; this one still changes the shape ({why})"
            )
    if asks:
        await ps.drop_edit(service, session_id, c["id"])
        return {"refused": {"target": edit.get("target"), "says": "; ".join(asks)}}
    needs = await _needs(plan, c, stays, earlier + added)
    return await _settle(
        plan, c, edit, added, earlier, changed, stays, beside, needs, lines
    )


async def _seam_facts(plan, ids):
    if not ids:
        return []
    return await _read(
        plan["service"],
        st.FACTS,
        ids=sorted(ids),
        function_kinds=list(st.FUNCTION_KINDS),
        repo_url=plan["repo_url"],
        snapshot_id=plan["snapshot_id"],
    )


async def _vague(plan, c, edit, shaped):
    """Refuse a behaviour step whose statements cannot stand: a step on a
    data record (members, no code of its own) other files use must give
    the record's members, unless it says a member accepts other values
    (failure or range); a lone shape statement needs the header. Every other
    behaviour step is added: the graph lists who sees a difference
    (``users`` in ``_refresh_stated``). Returns what the step was refused
    with, or None."""
    if c.get("op") != "modify" or c.get("aspect") != "behaviour":
        return None
    service, session_id = plan["service"], plan["session_id"]
    made = shaped.get("steps") or []
    if any(one.get("aspect") == "signature" or one.get("op") == "add" for one in made):
        return None

    async def refuse(says):
        edits = ps._session(service, session_id)["edits"]
        for one in made:
            if one["id"] in edits:
                await ps.drop_edit(service, session_id, one["id"])
        return {"target": edit.get("target"), "says": says}

    try:
        stated = st.parse(c.get("exactly"))
    except ValueError as e:
        return await refuse(str(e))
    state = ps._session(service, session_id)["edits"].get(c["id"]) or {}
    facts = await _seam_facts(plan, state.get("seeds") or ())
    held = st.records(st.seams(facts))
    if held and not any(x["kind"] in ("range", "failure") for x in stated):
        if not (c.get("signature") or edit.get("signature") or c.get("signatures")):
            return await refuse(st.record_question(sorted({f["name"] for f in held})))
        # A record header that adds no member changes what its members
        # hold or accept (a wider type, a rule on one): what it holds now
        # covers more or less, so the graph reaches its users as a range.
        for one in [c, *made]:
            one["exactly"] = [*(c.get("exactly") or []), {"kind": "range"}]
    if stated:
        if any(x["kind"] == "shape" for x in stated) and len(stated) == 1:
            return await refuse(
                "exactly shape: give the new header in signature (or "
                "signatures per part), or the record's members, so the "
                "engine can tell which users break; a header that keeps the "
                "shape is a range, failure or input statement instead"
            )
        return None
    return None


async def _settle(plan, c, edit, added, earlier, changed, stays, beside, needs, lines):
    """The steps a shape-checked step becomes: its shape-changing
    declarations as a signature step (the rest a behaviour step), a new
    declaration beside each one kept, and a constructor signature step per
    owner that must take what a declaration now needs."""
    service, session_id = plan["service"], plan["session_id"]
    changed = list(changed)
    held = []
    for n in needs:
        d = next(d for d in stays if d["qualified_name"] == n["qualified_name"])
        if n["owner"] and n["constructor"]:
            held.append(n)
            lines.append(
                f"{c['id']} {d['name']}: needs {', '.join(n['needs'])} (for "
                f"{', '.join(n['uses'])}), which it does not reach today: "
                f"{n['constructor']} takes it, a suggested signature change; "
                "remove that step with a reason if the value comes another way"
            )
        else:
            changed.append(d)
            lines.append(
                f"{c['id']} {d['name']}: needs {', '.join(n['needs'])} (for "
                f"{', '.join(n['uses'])}), which it does not reach today: likely a "
                f"shape change, so its {d['users']} user(s) are suggested edits "
                "(they hand it over); remove the step with a reason if the value "
                "comes another way"
            )
    if not changed and not beside and not held:
        return {"steps": [c], "lines": lines}
    out, last = [], c["id"]

    async def add(one):
        nonlocal added, last
        session_edit = ov.session_edit(one, ov.proposed_names(earlier + added + [one]))
        if session_edit:
            answer = await ps.add_edit(service, session_id, session_edit)
            if answer.get("status") in ("unknown_target", "unknown_part", "too_slow"):
                return
        out.append(one)
        added = added + [one]
        last = one["id"]

    if changed:
        await ps.drop_edit(service, session_id, c["id"])
        names = [d["name"] for d in changed]
        parts = list(c.get("parts") or ())
        sig = {**c, "aspect": "signature", "shape": "inferred"}
        rest = []
        if parts:

            def names_changed(p):
                return any(n == p or n.endswith("." + p) for n in names)

            sig["parts"] = [p for p in parts if names_changed(p)]
            rest = [p for p in parts if not names_changed(p)]
        await add(sig)
        if rest:
            await add({**c, "parts": rest, "id": _bump(last, plan)})
    else:
        out.append(c)
    for d, new_name in beside:
        lines.append(
            f"{c['id']} {d['name']}: kept for its {d['users']} user(s); "
            f"{new_name} is added beside it"
        )
        await add(
            {
                "op": "add",
                "name": new_name,
                "target": d["owner"] or d["file"],
                "note": f"beside {d['name']}",
                "id": _bump(last, plan),
            }
        )
    for n in {n["owner"]: n for n in held}.values():
        await add(
            {
                "op": "modify",
                "aspect": "signature",
                "target": n["owner"],
                "parts": [shape.part_name(n["constructor"])],
                "shape": "needed",
                "note": f"takes {', '.join(n['needs'])} for {n['decl']}",
                "id": _bump(last, plan),
            }
        )
    return {"steps": out, "lines": lines}


async def _shape_decls(plan, c):
    """The declarations a step changes whose header it may change, each with
    its users through its signature."""
    state = ps._session(plan["service"], plan["session_id"])["edits"][c["id"]]
    root = (state.get("root") or {}).get("qualified_name")
    if not root:
        return []
    return await _read(
        plan["service"],
        shape.SHAPE_DECLS,
        root=root,
        parts=list(c.get("parts") or ()),
        kinds=shape._KINDS,
        type_kinds=shape.TYPE_KINDS,
        constructors=pc.CONSTRUCTORS,
        repo_url=plan["repo_url"],
        snapshot_id=plan["snapshot_id"],
    )


async def _needs(plan, c, decls, steps):
    """Of ``decls`` (declarations whose shape stays), those that do not
    reach code the step ``uses`` today (``plan_shape.NEEDS``). A name the
    plan adds counts as the type its add step puts it in."""
    if not decls or not c.get("uses"):
        return []
    added_in = {s["name"]: s.get("target") for s in steps if s.get("op") == "add"}
    used = []
    for name in c["uses"]:
        spec = added_in.get(name, name) if name in added_in else name
        if not spec:
            continue
        node, _ = await ov.lookup(
            plan["service"], spec, plan["repo_url"], plan["snapshot_id"]
        )
        if node and node.get("qualified_name"):
            used.append(node["qualified_name"])
    if not used:
        return []
    return await _read(
        plan["service"],
        shape.NEEDS,
        decls=[d["qualified_name"] for d in decls],
        kinds=shape._KINDS,
        used=used,
        type_kinds=shape.TYPE_KINDS,
        constructors=pc.CONSTRUCTORS,
        repo_url=plan["repo_url"],
        snapshot_id=plan["snapshot_id"],
    )


async def _whole_types(plan, c):
    """The types with members a signature step names whole (its target, or
    a part naming a type rather than its members)."""
    state = ps._session(plan["service"], plan["session_id"])["edits"][c["id"]]
    root = (state.get("root") or {}).get("qualified_name")
    if not root:
        return []
    return await _read(
        plan["service"],
        shape.WHOLE_TYPES,
        root=root,
        parts=list(c.get("parts") or ()),
        kinds=shape.TYPE_KINDS,
        repo_url=plan["repo_url"],
        snapshot_id=plan["snapshot_id"],
    )


def _new_members(c, whole_type):
    """The members a step's header for a type lists that the type does not
    hold today (see ``plan_shape.added_members``)."""
    header = shape.given_for(c, whole_type)
    return shape.added_members(header, whole_type.get("all_members") or ())


async def _member_adds(plan, c, whole, added, earlier):
    """The step ``c`` and an add step for each member its header gives a
    type that the type does not hold: a member added to a type is an add,
    whatever the step was called, so the code copying the type member by
    member is made to change with it."""
    service, session_id = plan["service"], plan["session_id"]
    out, lines, last = [c], [], c["id"]
    for t in whole:
        names = _new_members(c, t)
        if not names:
            continue
        lines.append(
            f"{c['id']} {t['name']}: its header adds {', '.join(names)}; "
            "added as new members"
        )
        for name in names:
            one = {
                "op": "add",
                "name": name,
                "target": t.get("qualified_name") or c.get("target"),
                "note": f"member of {t['name']} added by {c['id']}",
                "id": _bump(last, plan),
            }
            session_edit = ov.session_edit(
                one, ov.proposed_names(earlier + added + out + [one])
            )
            if session_edit:
                answer = await ps.add_edit(service, session_id, session_edit)
                if answer.get("status") in (
                    "unknown_target",
                    "unknown_part",
                    "too_slow",
                ):
                    continue
            out.append(one)
            last = one["id"]
    return {"steps": out, "lines": lines}


def _note_reached(plan, reached):
    """Remember every place the plan has held (a must change or a place a
    statement reaches), so the plan can say which ones its later design
    took out."""
    ever = plan.setdefault("ever", {})
    for a, r in reached.items():
        p = r["place"]
        if (r["kind"] in _MUST or r["kind"] == "stated") and not p.test:
            ever.setdefault(a, f"{p.file}:{p.name}")


def _moves(plan, reached):
    """How the plan got where it is, counted from its commits: steps added
    by the agent and by the engine, removed, reworded (replaced), places
    decided and in how many calls, calls that decided ten or more places
    at once, steps the tools refused, and the places the plan once held
    and holds no more. Scored beside the plan to show where a design
    narrowed what the graph had reached."""
    out = Counter()
    for commit in plan["commits"]:
        if commit["commit_id"] in plan["reverted"]:
            continue
        change = commit["change"]
        kind = change.get("kind")
        if kind == "add_step":
            who = "engine" if commit.get("author") == "engine" else "agent"
            out[f"steps_added_by_{who}"] += len(change.get("steps") or ())
        elif kind == "remove_step":
            replaced = "(replaced)" in (commit.get("message") or "")
            out["steps_replaced" if replaced else "steps_removed"] += 1
        elif kind == "decide":
            n = len(change.get("places") or ())
            out["places_decided"] += n
            out["decide_calls"] += 1
            if n >= 10:
                out["bulk_decide_calls"] += 1
    out["reverts"] = len(plan["reverted"])
    out.update(plan.get("tries") or {})
    now = {a for a, r in reached.items() if r["kind"] in _MUST or r["kind"] == "stated"}
    gone = sorted(v for a, v in (plan.get("ever") or {}).items() if a not in now)
    result = dict(out)
    result["places_dropped"] = len(gone)
    if gone:
        result["dropped"] = gone[:30]
    return result


def _tried(plan, key, n=1):
    if n:
        tries = plan.setdefault("tries", {})
        tries[key] = tries.get(key, 0) + n


def _added(prior, reached, decided):
    """The follow-on edits the graph added to the plan since ``prior`` (the
    places it reached before this change): places a step provably breaks
    through a compiler- or indexer-resolved link, each named once with the
    step it follows from and the link that proves it. The agent does not
    repeat them; only a different design takes one out."""
    new = sorted(
        (
            r
            for a, r in reached.items()
            if r["auto"] == "suggested"
            and a not in decided
            and (prior.get(a) or {}).get("auto") != "suggested"
        ),
        key=lambda r: (sorted(r["steps"]), r["place"].file or "", r["place"].line or 0),
    )
    if not new:
        return []
    files = {r["place"].file for r in new}
    lines = [
        (
            f"The graph added {len(new)} follow-on edit(s) in {len(files)} "
            "file(s) to the plan: each breaks under a step, through a link the "
            "compiler or indexer resolved, so it changes with that step. "
            "Nothing to do: only a different design (another header, a "
            "default) takes one out."
        )
    ]
    lines += [
        f"from {', '.join(sorted(r['steps']))}: {_evidence(r)}"
        for r in new[:_ADDED_SHOWN]
    ]
    if len(new) > _ADDED_SHOWN:
        lines.append(
            f"... and {len(new) - _ADDED_SHOWN} more "
            '(checkPlan(report=true, parts=["plan_places"]) lists them)'
        )
    return lines


# Follow-on edits an answer names; the rest are counted.
_ADDED_SHOWN = 20


def _answer(plan, reached, decided, before=None, says="", prior=None):
    _note_reached(plan, reached)
    open_rows = list(_open(reached, decided).values())
    contradicted = _contradicted(reached, decided)
    out = {
        "plan": plan["plan_id"],
        "says": says,
        "summary": _summary(plan, reached, decided)["text"],
    }
    if prior is not None:
        added = _added(prior, reached, decided)
        if added:
            out["added"] = added
    note = _refactor_note(plan)
    if note:
        out.setdefault("added", []).append(note)
    if contradicted:
        # Answers stay in the conversation: a contradiction an earlier
        # answer named is counted, not repeated.
        named = set(plan.get("named_contradicted") or ())
        keys = [json.dumps(c, sort_keys=True, default=str) for c in contradicted]
        new = [c for c, k in zip(contradicted, keys) if k not in named]
        plan["named_contradicted"] = sorted(named | set(keys))
        if new:
            out["contradicted"] = new
        if len(new) < len(contradicted):
            out["still_contradicted"] = (
                f"{len(contradicted) - len(new)} contradiction(s) named in an "
                "earlier answer still stand; checkPlan lists them all."
            )
    items = _overlay(plan)
    if items:
        out["proposed_code"] = ov.counts(items)
        clash = ov.conflicts(items)
        if clash:
            out["overlay_conflicts"] = clash
    out["open_count"] = len(open_rows)
    out["next"] = _next(open_rows, contradicted, unchecked=_unchecked(reached, decided))
    # Where the plan stands after this change, as checkPlan would say it,
    # so the agent need not call checkPlan only to learn it.
    out["green"] = _green(plan, reached, decided)
    now = _answer_now(reached, decided)
    if now:
        out["answer_now"] = now
    return out


def _unsaid(plan):
    """What keeps a plan from green while a step whose code takes a new
    input does not say what that code does without it (``without``)."""
    unsaid = plan.get("unsaid") or []
    if not unsaid:
        return []
    named = ", ".join(f"{step} ({name})" for step, name in unsaid[:6])
    return [
        f"{len(unsaid)} step(s) taking an input some callers do not pass, "
        f"with no without: {named}. Give the step again with without= what "
        "its code does when the input is missing"
    ]


def _green(plan, reached, decided):
    """``yes``, or what keeps the plan from green."""
    missing = _unsaid(plan) + _not_green(reached, decided)
    waiting = plan.get("refused") or {}
    if waiting:
        missing = [f"{len(waiting)} refused step(s) wait for an answer"] + missing
    return "yes" if not missing else "not yet: " + "; ".join(missing)


# Items with their own reason that repeat it word for word, from which an
# answer says the reason can be given once for all of them.
_SAME_REASON = 3

_DECIDE_LISTS = ("not_found",)


async def _lost_check_evidence(record, places, before, checked_by, found):
    """Why ``not_same`` cannot close ``places`` (inputs that reached a check
    a step removes or changes), or None. It closes only with ``checked_by``:
    a declaration the graph proves is a check, not one a step takes away
    (removes, moves or replaces), running on each place's path
    (``br.check_on_path``). A check a step only changes counts: what its
    working copy drops of it reopens the place (``_reopened``). ``found``
    gets ``{place: why}``."""
    if not checked_by:
        return (
            "not_same on "
            + ", ".join(places[:5])
            + " needs checked_by: the declaration that still checks this "
            "input on its way (a call, decorator or middleware the graph "
            "shows). A reason alone does not close a lost check: keep a check "
            'there with a step (verdict="change", covered_by=that step), or '
            "name the check that still runs"
        )
    session = ps._session(record["service"], record["session_id"])
    lost = sorted(
        {
            ident
            for c in _changes(record)
            if c.get("op") in _TAKES_AWAY
            for ident in (session["edits"].get(c["id"]) or {}).get("checked_before")
            or ()
        }
    )
    missing = []
    for a in places:
        place = before[a]["place"]
        ok, why, facts = await br.check_on_path(
            record["service"],
            checked_by,
            place.file,
            place.line,
            record["repo_url"],
            snapshot_id=record["snapshot_id"],
            lost=lost,
        )
        weakened = {
            ident
            for c in _changes(record)
            if c["id"] in (before[a].get("weakened_by") or ())
            for ident in (session["edits"].get(c["id"]) or {}).get("checked_before")
            or ()
        }
        if ok and facts["called"] and facts["entry"] and weakened:
            # A check called on the path must be handed what the lost one
            # was: every value the entry gave it, not other input.
            unchecked = await _values_left(
                record, facts["entry"], sorted(weakened), facts["ids"]
            )
            if unchecked:
                ok = False
                why = (
                    f"{_short_name(checked_by)} is not given what the changed "
                    "check was "
                    f"here ({'; '.join(unchecked[:3])})"
                )
        inside = _called_in(checked_by, before[a])
        if ok and not inside and weakened:
            ran = await _read(
                record["service"],
                _RUNS_CHECK,
                ids=sorted(weakened),
                q=str(checked_by),
                n=_short_name(checked_by).rsplit(".", 1)[-1],
            )
            if ran and ran[0]["n"]:
                inside = list(
                    before[a].get("dropped") or before[a].get("refuses") or ()
                ) or [""]
        if ok and inside:
            # The check named is what the changed check itself runs, under
            # its own conditions: naming it says nothing about what still
            # refuses the input once the step changes those conditions.
            ok = False
            quoted = "; ".join(c for c in inside[:2] if c)
            why = (
                f"{_short_name(checked_by)} runs inside the check the step "
                "changes, only where that check's conditions let it"
                + (f": {quoted}" if quoted else "")
            )
        why = why.replace(checked_by, _short_name(checked_by))
        if ok:
            found[a] = why
        else:
            missing.append(f"{a}: {why}")
    if missing:
        found.clear()
        return (
            "checked_by does not close "
            + "; ".join(missing[:5])
            + ". Name a check the graph shows on that path, or keep a check "
            'there with a step (verdict="change", covered_by=that step)'
        )
    return None


_RUNS_CHECK = (
    "MATCH (c)-[:CALLS]->(x) WHERE elementId(c) IN $ids "
    "AND (x.qualified_name = $q OR x.name = $n) RETURN count(x) AS n"
)


def _called_in(check, row):
    """The conditions of the changed check on ``row``'s path that call
    ``check`` themselves: those its working copy drops when it drops any,
    else every condition it refuses on."""
    name = re.escape(_short_name(check).rsplit(".", 1)[-1])
    conditions = row.get("dropped") or row.get("refuses") or ()
    return [c for c in conditions if re.search(rf"\b{name}\s*\(", str(c))]


def _short_name(name):
    """A declaration's own name from its qualified name
    (``repo::file::name::hash``), or the name as given."""
    parts = str(name).split("::")
    return parts[2] if len(parts) > 2 else str(name)


_CALL_POSITIONS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "MATCH (d)-[k:CALLS]->(x) WHERE d.repo_url = $repo_url "
    "AND d.snapshot_id = $snapshot_id RETURN DISTINCT k.passes AS passes"
)
_FIELDS_ON = (
    "MATCH (e) WHERE elementId(e) = $entry "
    "MATCH (e)-[r:READS_FIELD]->(f) "
    "WHERE any(n IN coalesce(r.lines, [r.line]) WHERE n IN $lines) "
    "RETURN DISTINCT elementId(f) AS id, f.name AS name"
)


async def _input_values(plan, ids, entry):
    """What of the input coming in at ``entry`` each argument of the checks
    ``ids`` is given: per argument position, ``(params, fields)``, the
    entry's parameters the value comes from and the fields the entry reads
    on the lines it is made on (``statements.origins``)."""
    service = plan["service"]
    scope = {"repo_url": plan["repo_url"], "snapshot_id": plan["snapshot_id"]}
    out = {}
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as s:
        positions = set()
        result = await s.run(_CALL_POSITIONS, ids=list(ids), **scope)
        for r in await result.data():
            positions |= {int(p) for p in r["passes"] or () if str(p).isdigit()}
        for at in sorted(positions):
            traced = await st.origins(
                s, ids, {at}, plan["repo_url"], plan["snapshot_id"]
            )
            got = [
                e
                for e in traced["entries"]
                if e["id"] == entry and e["origin"] == st.ORIGIN_SERVES
            ]
            params = {p for e in got for p in e.get("params") or ()}
            lines = sorted({n for e in got for n in e.get("lines") or ()})
            if not params:
                continue
            result = await s.run(_FIELDS_ON, entry=entry, lines=lines)
            fields = {r["id"]: r["name"] for r in await result.data()}
            out[at] = (params, fields)
    return out


async def _values_left(plan, entry, lost, named):
    """The values the entry hands the checks ``lost`` that the checks
    ``named`` are not handed, by name: a value counts as handed when the
    named check gets the same parameter of the entry, whole or by a field
    the lost check got."""
    lost_values = await _input_values(plan, lost, entry)
    if not lost_values:
        return []
    named_values = list((await _input_values(plan, named, entry)).values())
    left = []
    for params, fields in lost_values.values():
        if any(
            params & p and (not f or (fields and set(fields) & set(f)))
            for p, f in named_values
        ):
            continue
        left.append(
            ", ".join(sorted(fields.values()))
            if fields
            else "parameter " + ", ".join(str(p) for p in sorted(params, key=str))
        )
    return list(dict.fromkeys(left))


async def _record_said(
    record, before, before_open, anchors, boundary, lines, unknown, words, author
):
    """Record what the agent said about places and lines it was shown, in
    its words, and answer with what the plan reaches now."""
    if boundary:
        await _commit(
            record,
            {
                "kind": "decide_boundary",
                "names": boundary,
                **({"lines": lines} if lines else {}),
                "verdict": "said",
                "reason": words,
                "step": None,
            },
            f"said: {', '.join(boundary)}" + (f" ({words})" if words else ""),
            author,
        )
    commit = None
    if anchors:
        commit = await _commit(
            record,
            {
                "kind": "decide",
                "places": anchors,
                "names": {a: before[a]["place"].name for a in anchors},
                "code": await _prints(record, {a: before[a] for a in anchors}),
                "verdict": "said",
                "reason": words,
                "step": None,
                "dropped": {
                    a: list(before[a].get("dropped") or ())
                    for a in anchors
                    if before[a].get("weakened_by")
                },
            },
            f"said: {len(anchors)} place(s)" + (f" ({words})" if words else ""),
            author,
        )
    out = _answer(
        record,
        before,
        _decisions(record),
        before_open,
        f"Recorded what you said about {len(anchors) + len(boundary)} item(s).",
    )
    names = sorted(
        {fmt.short_name(before[a]["place"].name) or before[a]["place"].name for a in anchors}
        | set(boundary)
    )
    if names:
        out["recorded"] = [
            ", ".join(names[:4])
            + (f" +{len(names) - 4}" if len(names) > 4 else "")
            + (f": {words[:100]}" if words else "")
        ]
    if unknown:
        out["not_found"] = [_not_found(str(u), before) for u in unknown]
    if commit:
        out["commit"] = commit["commit_id"]
    batch = record.get("_decide_batch")
    if batch is None or batch.get("last"):
        await _refresh_holds(record)
        await _materialize(record, _reached(record), _decisions(record))
        await _documents(record)
    return json.loads(json.dumps(out, default=str))


async def _decide_each(
    service, plan, decide, *, verdict, reason, covered_by, author, checked_by=None
):
    """Several decisions in one call, each place with its own verdict, reason
    and covering step (``{"place", "verdict", "reason", "covered_by",
    "checked_by"}``; a
    plain string takes the call's own; ``{"places": [...], ...}`` gives
    several places one verdict). Places sharing a verdict, reason and step
    are one decision, recorded as one commit. The answer is the last
    decision's, with what each said."""
    groups, repeated = {}, {}
    for item in decide:
        one = item if isinstance(item, dict) else {"place": item}
        several = one.get("places")
        if isinstance(several, str):
            several = [several]
        places = list(several or ())
        place = one.get("place") or one.get("area") or one.get("target")
        if place:
            places.insert(0, place)
        if not places:
            raise ValueError(f"a decision names its place: {item!r}")
        key = (
            one.get("verdict") or verdict or "said",
            (one.get("reason") or reason or "").strip(),
            one.get("covered_by") or covered_by,
            one.get("checked_by") or checked_by,
        )
        if key[0] not in VERDICTS + ("not_affected",):
            raise ValueError(f"{places[0]}: verdict is one of {', '.join(VERDICTS)}")
        groups.setdefault(key, []).extend(str(p) for p in places)
        if several is None and one.get("reason"):
            repeated[key[1]] = repeated.get(key[1], 0) + 1
    answers = []
    # Decisions do not move what the plan reaches: the groups share one
    # reading of it, and the plan's layer and documents are written once,
    # after the last group (each group re-reading and re-writing the whole
    # plan made a call deciding a few hundred places run for minutes).
    record = await _load(service, plan) if service is not None else {}
    batch = record["_decide_batch"] = {}
    try:
        for n, ((one_verdict, one_reason, one_step, one_check), places) in enumerate(
            groups.items()
        ):
            batch["last"] = n == len(groups) - 1
            answers.append(
                await edit_plan(
                    service,
                    plan=plan,
                    decide=places,
                    verdict=one_verdict,
                    reason=one_reason or None,
                    covered_by=one_step,
                    checked_by=one_check,
                    author=author,
                )
            )
    finally:
        record.pop("_decide_batch", None)
    out = dict(answers[-1])
    # Every group is acknowledged: what it recorded, or why it was refused.
    # The answer is the last group's, so refusals of earlier groups would
    # otherwise be lost and those decisions vanish without a word.
    out["recorded"] = [
        line for a in answers for line in a.get("recorded") or ()
    ]
    for key in rounds._REFUSALS:
        items = []
        for a in answers:
            value = a.get(key)
            for item in value if isinstance(value, list) else [value] if value else []:
                if item not in items:
                    items.append(item)
        if items:
            out[key] = items
        else:
            out.pop(key, None)
    out["says"] = " ".join(
        f"{', '.join(places)}: {a['says']}"
        for places, a in zip(groups.values(), answers)
        if a.get("says")
    )
    commits = [a["commit"] for a in answers if a.get("commit")]
    if len(commits) > 1:
        out["commits"] = commits
    same = sorted(n for n in repeated.values() if n >= _SAME_REASON)
    if same:
        out["same_reason"] = (
            f"{sum(same)} items repeated {len(same)} reason(s) word for word. "
            '{"places": [...], "reason": ...} gives a reason once for '
            "several places."
        )
    for key in _DECIDE_LISTS:
        # Each list is headed lines ("...:") with their items under them; one
        # heading each, with every group's items under it.
        under = {}
        for a in answers:
            head = None
            for line in a.get(key) or ():
                if line.endswith(":"):
                    head = line
                    under.setdefault(head, [])
                elif line not in under.setdefault(head, []):
                    under[head].append(line)
        lines = [
            x
            for head, items in under.items()
            if items
            for x in ([head] if head else []) + items
        ]
        if lines:
            out[key] = lines
        else:
            out.pop(key, None)
    return out


# --------------------------------------------------------------- the calls


async def _edit_plan(
    service,
    *,
    plan=None,
    repo_url=None,
    snapshot_id=None,
    intent=None,
    step=None,
    steps=None,
    remove_step=None,
    decide=None,
    verdict=None,
    reason=None,
    covered_by=None,
    checked_by=None,
    revert=None,
    document=None,
    about=None,
    author="agent",
):
    """One recorded change to a plan. Exactly one of: ``intent`` with no
    ``plan`` (open a plan), ``step`` / ``steps`` (add), ``remove_step``,
    ``decide`` with ``verdict`` (and ``reason``), ``revert`` (a commit id)."""
    kinds = [
        k
        for k, v in (
            ("step", step or steps),
            ("remove_step", remove_step),
            ("decide", decide),
            ("revert", revert),
            ("document", document),
        )
        if v
    ]
    if len(kinds) > 1:
        raise ValueError(
            "one change per call: a step, a removal, a decision, a document or a revert"
        )
    if plan is not None and kinds == ["decide"] and not isinstance(decide, str):
        if any(isinstance(d, dict) for d in decide):
            return await _decide_each(
                service,
                plan,
                decide,
                verdict=verdict,
                reason=reason,
                covered_by=covered_by,
                checked_by=checked_by,
                author=author,
            )
    if plan is None:
        if not (intent and repo_url and snapshot_id):
            raise ValueError(
                "open a plan with intent, repository_id and snapshot_id, or pass plan"
            )
        # A plan reads code to tell checks and their answers apart: without
        # a grammar it would find none and ask nothing, not fail. Every way
        # in (the server, a script) is refused alike.
        syntax_mod.require_grammars()
        await snapshot_store.warm(service, repo_url, snapshot_id)
        opened = await ps.open_plan(
            service, repo_url, snapshot_id=snapshot_id, title=intent
        )
        record = {
            "service": service,
            "plan_id": "plan-" + uuid4().hex[:10],
            "title": intent,
            "repo_url": repo_url,
            "snapshot_id": snapshot_id,
            "branch": "draft",
            "commits": [],
            "reverted": set(),
            "session_id": opened["session_id"],
        }
        store = _plans(service)
        while len(store) >= MAX_PLANS:
            store.popitem(last=False)
        store[record["plan_id"]] = record
        subjects = [about] if isinstance(about, str) else [a for a in about or () if a]
        change = {"kind": "intent", "intent": intent}
        if subjects:
            change["about"] = subjects
        commit = await _commit(record, change, intent, author)
        out = {
            "plan": record["plan_id"],
            "commit": commit["commit_id"],
            "says": f"Plan opened for: {intent}",
        }
        if about:
            # The goal is about some data, types or functions: the plan
            # keeps them, and the first reply is a picture of each (who
            # writes, reads and calls it, and the entry points above).

            await _resolve_about(record, subjects)
            out["picture"] = await rounds.picture(
                service, repo_url, snapshot_id, subjects, _about_lookup(record)
            )
        if not kinds:
            out["next"] = (
                "Take the first step where the change is thought about "
                "(data, a type, a function, a contract): "
                "editPlan(plan, op=..., target=...)."
            )
            return out
        plan = record["plan_id"]
        opened_answer = out
    else:
        opened_answer = None
        if not kinds and about:
            # A look at more names while planning: the same picture the
            # plan opened with (who writes, reads and calls each), for
            # these names. Nothing in the plan changes.
            record = await _load(service, plan)
            subjects = [about] if isinstance(about, str) else [a for a in about if a]
            return {
                "plan": plan,
                "says": f"Looked at {', '.join(subjects)}; the plan is unchanged.",
                "picture": await rounds.picture(
                    service,
                    record["repo_url"],
                    record["snapshot_id"],
                    subjects,
                    _about_lookup(record),
                ),
            }
        if not kinds:
            raise ValueError(
                "pass a step, remove_step, decide, document or revert "
                "(or about=[names] to look at them)"
            )
    record = await _load(service, plan)
    session_id = record["session_id"]
    if kinds == ["step"]:
        _read_ahead(record, list(steps or []) + ([step] if step else []))
    await _refresh_holds(record)
    batch = record.get("_decide_batch") if kinds == ["decide"] else None
    if batch and "before" in batch:
        before = batch["before"]
    else:
        before = _reached(record)
        await _uses(record, before)
        await _follow_code(record, before)
        if batch is not None:
            batch["before"] = before
    decided = _decisions(record)
    before_open = _open(before, decided)

    if kinds == ["step"]:
        given = list(steps or []) + ([step] if step else [])
        added, refused, lines, shapes = [], [], [], []
        # The steps each given step became (by the given step's identity).
        made = {}
        earlier = _changes(record)
        given = [await _member_add(record, edit) for edit in given]
        given = [
            g for edit in given for g in await _per_implementation(record, edit, refused)
        ]
        for edit in given:
            c = ov.normal(edit)
            c.pop("replaces", None)
            c["id"] = _new_id(record) if not added else _bump(added[-1]["id"], record)
            await ov.annotate(
                service, c, earlier + added, record["repo_url"], record["snapshot_id"]
            )
            in_folder = (
                await _new_file_in_folder(record, c.get("target"), c.get("name"))
                if c["op"] == "add"
                else None
            )
            if in_folder or (
                c["op"] == "add" and await _new_file(record, c.get("target"))
            ):
                # New code in a file that does not exist yet: the file is
                # where it goes, not a place it is added to. A folder
                # target with a file name is the same new file.
                path = in_folder or c.get("target")
                c.pop("target", None)
                c["note"] = f"in new file {path}" + (
                    f": {c['note']}" if c.get("note") else ""
                )
            if c["op"] == "add" and "uses" not in c:
                # New code that does what existing code already does
                # elsewhere leaves the old way behind: what it will use
                # names the code that already uses the same thing.
                refused.append(
                    {
                        "target": edit.get("target"),
                        "says": _ADD_NEEDS_USES,
                    }
                )
                continue
            session_edit = ov.session_edit(c, ov.proposed_names(earlier + added + [c]))
            if session_edit:
                answer = await ps.add_edit(service, session_id, session_edit)
                split = _new_member_steps(c, edit, answer)
                if split:
                    # Parts the target does not hold yet are members the
                    # change adds: each is its own add step, and the step
                    # keeps the parts that exist.
                    given.extend(split)
                    lines.append(
                        f"{edit.get('target')}: "
                        + ", ".join(s["name"] for s in split if s["op"] == "add")
                        + " added as new member(s)"
                    )
                    continue
                if answer.get("status") in (
                    "unknown_target",
                    "unknown_part",
                    "too_slow",
                ):
                    refused.append(
                        {
                            k: _retool(answer[k])
                            for k in ("says", "did_you_mean", "error", "next")
                            if k in answer
                        }
                        | {"target": edit.get("target")}
                    )
                    continue
                shaped = await _shape_step(record, c, edit, added, earlier)
                if shaped.get("refused"):
                    refused.append(shaped["refused"])
                    continue
                vague = await _vague(record, c, edit, shaped)
                if vague:
                    refused.append(vague)
                    continue
                shapes.extend(shaped.get("lines", []))
                edits = ps._session(service, session_id)["edits"]
                for one in shaped["steps"]:
                    if one["id"] in edits:
                        lines.append(ps._edit_line(one["id"], edits[one["id"]]))
                    else:
                        lines.extend(ov.lines(ov.entries([one], {})))
                    added.append(one)
                    made.setdefault(id(edit), []).append(one["id"])
                continue
            else:
                lines.extend(ov.lines(ov.entries([c], {})))
            added.append(c)
            made.setdefault(id(edit), []).append(c["id"])
        _tried(record, "refused_steps", len(refused))
        says = "; ".join(lines)
        commit = None
        if added:
            commit = await _commit(
                record, {"kind": "add_step", "steps": added}, says, author
            )
        # A step given with replaces=[ids] rewords those steps: they go in
        # the same change, and the graph re-derives what the plan reaches.
        kept_steps = await _replace_steps(
            record, given, refused, bool(added), author, made
        )
        if kept_steps:
            lines.append(kept_steps)
            says = "; ".join(lines)
        await _refresh_holds(record)
        reached = _reached(record)
        await _uses(record, reached)
        forgot = await _forget(record, before, reached, author)
        if forgot:
            decided = _decisions(record)
        out = _answer(
            record,
            reached,
            decided,
            before_open,
            says or "No step added.",
            prior=before,
        )
        if forgot:
            out["forgot"] = forgot
        if kept_steps:
            out["recorded"] = [kept_steps]
        held = _held(reached, [c["id"] for c in added])
        if held:
            out["held"] = held
        if shapes:
            out["shape"] = shapes
        # A refused step waits for an answer (the refine phase) until a
        # step on its target is added or it is withdrawn.
        waiting = record.setdefault("refused", {})
        for r in refused:
            if r.get("target"):
                waiting[str(r["target"])] = str(
                    r.get("says") or r.get("error") or "refused"
                )[:300]
        for edit in given:
            if edit.get("target") and not any(
                r.get("target") == edit.get("target") for r in refused
            ):
                waiting.pop(str(edit["target"]), None)
        if refused:
            out["not_added"] = refused
        if waiting:
            out["phase"] = _phase_refine(waiting)
        out["green"] = _green(record, reached, decided)
        now = _answer_now(reached, decided)
        if now:
            out["answer_now"] = now
        if added:
            ids = {c["id"] for c in added}
            broken = [
                v["line"] for v in await _architecture(record) if v["step"] in ids
            ]
            if broken:
                out["breaks_architecture_rules"] = broken
    elif kinds == ["remove_step"]:
        # One step id or several: each removal is its own commit, and the
        # plan's reach is refreshed once after all of them.
        removed = [remove_step] if isinstance(remove_step, str) else list(remove_step)
        current = _steps(record)
        waiting = record.setdefault("refused", {})
        withdrawn = [r for r in removed if r not in current and r in waiting]
        for r in withdrawn:
            waiting.pop(r)
        removed = [r for r in removed if r not in withdrawn]
        if withdrawn and not removed:
            out = {
                "says": "Withdrew the refused step(s) on " + ", ".join(withdrawn) + ".",
            }
            if waiting:
                out["phase"] = _phase_refine(waiting)
            return out
        unknown = [r for r in removed if r not in current]
        if unknown:
            raise ValueError(
                "the plan has no step " + ", ".join(repr(r) for r in unknown)
            )
        removed = list(dict.fromkeys(removed))
        # Removing a step is a design choice: the graph re-derives what the
        # plan reaches without it.
        for step_id in removed:
            await _drop_held(service, session_id, step_id)
            commit = await _commit(
                record,
                {"kind": "remove_step", "step": step_id},
                f"remove {step_id}",
                author,
            )
        await _refresh_holds(record)
        reached = _reached(record)
        await _uses(record, reached)
        named = ", ".join(removed)
        dropped = _dropped(before, reached, decided, f"Removing {named}")
        forgot = await _forget(record, before, reached, author)
        if forgot:
            decided = _decisions(record)
        out = _answer(
            record,
            reached,
            decided,
            before_open,
            f"Removed step{'s' if len(removed) > 1 else ''} {named}.",
            prior=before,
        )
        if dropped:
            out["dropped_from_plan"] = dropped
        if forgot:
            out["forgot"] = forgot
    elif kinds == ["decide"]:
        # A refused step is not in the plan: the places the standing steps
        # reach are decided now; whatever the refused step reaches once it
        # stands is asked then.
        if verdict == "not_affected":
            # What the change does not affect is the graph's to say: a place
            # leaves the plan only when the plan's design no longer reaches
            # it, never on the agent's word.
            _tried(record, "refused_dismissals")
            return {
                "plan": plan,
                "not_decided": (
                    "not_affected is not a verdict: the graph decides what a "
                    "change reaches. To take places out, change the design "
                    "(name only the parts that change, give new parameters a "
                    "default, add new code beside the old instead of changing "
                    "it, or remove the step) and the graph re-derives what it "
                    "reaches. Places that use a changed result stay listed to "
                    "check."
                ),
            }
        verdict = verdict or "said"
        if verdict not in VERDICTS:
            raise ValueError(f"verdict is one of {', '.join(VERDICTS)}")
        specs = [decide] if isinstance(decide, str) else list(decide)
        anchors, unknown = [], []
        # A name a DECIDE line prints is about that line, even where a
        # reached place carries the same name (a member called like its
        # type): the line asks about it.
        walked = set()
        heads = await _boundary_names(record, walked)
        boundary, lines = [], []
        for spec in list(specs):
            key = str(spec).strip().lower()
            names = heads.get(key)
            if not names and ":" in key and not re.match(r"[^:]*:\d+$", key):
                # The DECIDE line copied whole (``X: stored in t``) is
                # answered by what it is about: the names before its colon.
                key = key.split(":", 1)[0].strip()
                names = heads.get(key)
                if names:
                    # It answers that line only, not another line about
                    # the same names.
                    lines.append(str(spec).strip())
                    head = str(spec).split(":", 1)[0].strip()
                    specs[specs.index(spec)] = spec = head
            if names:
                boundary.extend(n for n in names if n not in boundary)
                if str(spec).strip().lower() not in walked:
                    specs.remove(spec)
        # Code NO STEP ON THE WAY names is also a place the plan reaches:
        # the answer settles both, or it stays open in the report.
        specs = [
            s
            for s in specs
            if str(s).strip().lower() not in walked
            or _resolve(str(s), before, {**_unasked(before, decided), **before_open})
        ]
        handles = {
            text.split(":", 1)[0].strip().lower(): qa
            for text, qa in _questions(before, decided)[0]
        }
        for spec in specs:
            # A question is answered by the name it is printed under.
            if str(spec).strip().lower() in handles:
                anchors.extend(
                    a for a in handles[str(spec).strip().lower()] if a not in anchors
                )
                continue
            # Places no one is asked about can still be decided, by group
            # or area too (a report lists them as group questions).
            hit = _resolve(
                str(spec), before, {**_unasked(before, decided), **before_open}
            )
            if hit:
                # A name that is a same-job place and also reached at lines
                # inside it means the same-job place.
                same = [a for a in hit if before.get(a, {}).get("kind") == "sibling"]
                anchors.extend(a for a in (same or hit) if a not in anchors)
            else:
                unknown.append(spec)
        # An entry point a reply printed (a RECHECK group, a place's route)
        # names the reached places under it.
        routes = [
            u
            for u in unknown
            if re.fullmatch(r"(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) /\S*", str(u))
        ]
        if routes:
            nodes = {
                a: r["node"] for a, r in before.items() if isinstance(r.get("node"), str)
            }
            serving = await rounds.entries(record["service"], sorted(set(nodes.values())))
            for route in routes:
                hit = [a for a, n in nodes.items() if route in (serving.get(n) or ())]
                if hit:
                    unknown.remove(route)
                    anchors.extend(a for a in hit if a not in anchors)
        if verdict == "said":
            # The agent's own words about what it was shown: recorded next
            # to the graph's fact, whatever they say. The graph's facts
            # stay in the replies; they never refuse the agent's call.
            return await _record_said(
                record, before, before_open, anchors, boundary, lines,
                unknown, reason or "", author,
            )
        # A name a DECIDE line is about (stored data, a served contract, a
        # stored type) is answered by that name: the line asks about it,
        # not about a place the steps reach.
        if boundary and not (reason or "").strip():
            return {
                "plan": plan,
                "not_decided": f"{', '.join(boundary)}: a decision needs a reason",
            }
        if boundary:
            await _commit(
                record,
                {
                    "kind": "decide_boundary",
                    "names": boundary,
                    **({"lines": lines} if lines else {}),
                    "verdict": verdict,
                    "reason": reason or "",
                    "step": covered_by,
                },
                f"{verdict}: {', '.join(boundary)}" + (f" ({reason})" if reason else ""),
                author,
            )
            if not anchors:
                out = _answer(
                    record,
                    before,
                    _decisions(record),
                    before_open,
                    f"{', '.join(boundary)} decided {verdict.replace('_', ' ')}.",
                )
                out["recorded"] = [_recorded_line(boundary, verdict, covered_by, reason)]
                if unknown:
                    out["not_found"] = [_not_found(str(u), before) for u in unknown]
                return out
        asked = [
            a
            for a in anchors
            if before[a]["kind"] == "sibling" or before[a].get("asked")
        ]
        if asked and verdict == "covered" and covered_by:
            # A place doing the same job is covered by a step when the
            # graph shows the step's code runs on the same path first: one
            # caller (a handler, a dependency) reaches both. Text alone
            # never covers it.
            proven = await _same_path(record, covered_by, [before[a] for a in asked])
            asked = [a for a in asked if a not in proven]
        said_fine, shown_by = False, None
        if asked and verdict == "covered" and (reason or "").strip():
            # No step's code runs on these places' path, so no step handles
            # them; the agent's reason says they need no change of their
            # own, which is the answer to the question they were asked.
            verdict, said_fine = "not_same", True
            # The step named does not handle them: the answer is the
            # agent's, not a step's (so the graph has nothing to contradict).
            shown_by, covered_by = covered_by, None
        elif asked and verdict == "covered":
            return {
                "plan": plan,
                "not_decided": (
                    "no step's code runs on the same path as "
                    + ", ".join(asked[:5])
                    + ": add a step there, or say why it needs no change "
                    "(a reason)"
                ),
            }
        weakened = [a for a in anchors if before[a].get("weakened_by")]
        if weakened and verdict == "change":
            # Input that a changed check refused is kept out only by code
            # that refuses it: a check on other values, or the step that
            # weakens the check, does not. The answer names the step that
            # refuses it on this path now.
            # The step changing the check answers for itself while it keeps
            # what the check refused: until its working copy drops a
            # refusal there (which reopens the place), it is no weakening.
            steps = _steps(record)
            stale = [
                a
                for a in weakened
                if covered_by not in steps
                or (
                    covered_by in before[a]["weakened_by"]
                    and (
                        before[a].get("dropped")
                        or steps[covered_by].get("op") in _TAKES_AWAY
                    )
                )
            ]
            if stale:
                lost = list(
                    dict.fromkeys(
                        t for a in stale for t in before[a].get("dropped") or ()
                    )
                )
                return {
                    "plan": plan,
                    "not_decided": (
                        "change on "
                        + ", ".join(stale[:5])
                        + " needs covered_by naming the step that refuses here "
                        "what the changed check refused"
                        + (": " + "; ".join(lost[:3]) if lost else "")
                        + " (not the step that changes the check, and not a "
                        "check on other values). Add that step, or name the "
                        "check that still refuses it on this path "
                        '(verdict="not_same", checked_by=that check, '
                        "reason=...)"
                    ),
                }
            # The step named must handle what the dropped refusals read: a
            # step checking other values leaves that input through.
            text = await _step_text(record, steps[covered_by])
            missed = {}
            for a in weakened:
                words = _dropped_values(before[a])
                if words and not words & _words(text):
                    missed[a] = sorted(words)
            if missed:
                named = sorted({w for ws in missed.values() for w in ws})
                return {
                    "plan": plan,
                    "not_decided": (
                        f"change on {', '.join(list(missed)[:5])}: step "
                        f"{covered_by} does not handle what the dropped "
                        f"refusals read ({', '.join(named[:5])}): neither its "
                        "words nor its code in the working copy name it. Name "
                        "the step that refuses, strips or converts that "
                        'here, or say why nothing should (verdict="not_same", '
                        "reason=...)"
                    ),
                }
        lost_inputs = [
            a
            for a in anchors
            if before[a].get("unchecked") or before[a].get("asked") == "child"
        ]
        evidence = {}
        if lost_inputs and verdict == "not_same":
            # Outside input that reached a check the plan removes or changes
            # is kept out only by another check the graph sees on its path:
            # words alone never close it.
            refused = await _lost_check_evidence(
                record, lost_inputs, before, checked_by, evidence
            )
            if refused:
                _tried(record, "refused_unchecked")
                return {"plan": plan, "not_decided": refused}
        as_covered = False
        if verdict == "not_same":
            # Only a place no link ties to the change (one doing the same
            # work) can be ruled out on the agent's word, and only with why.
            linked = [
                a
                for a in anchors
                if before[a]["kind"] != "sibling" and not before[a].get("asked")
            ]
            # A place the change reaches but that needs no edit of its own,
            # in the agent's words, is covered: the change takes care of
            # it. Only a place the change provably breaks cannot be.
            if (
                linked
                and (reason or "").strip()
                and not any(before[a]["kind"] in _MUST for a in linked)
            ):
                verdict, linked, as_covered = "covered", [], True
            if linked or not (reason or "").strip():
                return {
                    "plan": plan,
                    "not_decided": (
                        "not_same is for places doing the same work as the "
                        "change (listed as 'same change here?') or already "
                        "using a piece the new code will use, with a reason "
                        "saying why the change does not belong there"
                        + (
                            ": " + ", ".join(linked[:5]) + " are reached by "
                            "the change itself. A reached place that needs no "
                            "edit of its own is covered: verdict covered, "
                            "covered_by the step it relies on, and why"
                            if linked
                            else ""
                        )
                    ),
                }
        commit = None
        on_path = set()
        if anchors and verdict == "covered" and covered_by:
            # A place whose code runs the covering step's code (or shares a
            # caller with it) is reached by that step, whichever step's
            # statement listed it.
            off = [
                before[a]
                for a in anchors
                if covered_by not in (before[a].get("steps") or ())
            ]
            if off:
                on_path = await _same_path(record, covered_by, off)
        if anchors:
            code = await _prints(record, {a: before[a] for a in anchors})
            commit = await _commit(
                record,
                {
                    "kind": "decide",
                    "places": anchors,
                    "names": {a: before[a]["place"].name for a in anchors},
                    "code": code,
                    "verdict": verdict,
                    "reason": reason or "",
                    "step": covered_by,
                    # The agent said these need no change of their own.
                    **({"no_change": True} if as_covered else {}),
                    **({"on_path": sorted(on_path)} if on_path else {}),
                    # The check the graph found on each answered input's
                    # path (``_lost_check_evidence``).
                    **({"checked_by": evidence} if evidence else {}),
                    # What the working copy had dropped of a changed check
                    # when each place was answered (``_reopened``).
                    "dropped": {
                        a: list(before[a].get("dropped") or ())
                        for a in anchors
                        if before[a].get("weakened_by")
                    },
                },
                f"{verdict}: {len(anchors)} place(s)"
                + (f" ({reason})" if reason else ""),
                author,
            )
        decided = _decisions(record)
        reached = before
        out = _answer(
            record,
            reached,
            decided,
            before_open,
            f"{len(anchors)} place(s) decided {verdict.replace('_', ' ')}.",
        )
        if anchors:
            names = sorted(
                {fmt.short_name(before[a]["place"].name) or before[a]["place"].name for a in anchors}
            )
            out["recorded"] = [
                _recorded_line(
                    names,
                    "no change needed" if as_covered or said_fine else verdict,
                    None if said_fine else covered_by,
                    reason,
                )
            ]
            if said_fine:
                out["recorded"][0] += (
                    f"; no code of {shown_by} runs on their path"
                    if shown_by
                    else "; no step's code runs on their path"
                )
            rest = [b for b in boundary if b not in names]
            if rest:
                out["recorded"].append(
                    _recorded_line(
                        rest, "not_same" if as_covered else verdict, covered_by, reason
                    )
                )
        if unknown:
            out["not_found"] = [_not_found(str(u), before) for u in unknown]
    elif kinds == ["document"]:
        known = docs_.documents(record)
        doc = docs_.normal(document, known)
        doc["id"] = doc.get("id") or docs_.next_id(record)
        unknown_steps = [s for s in doc.get("steps") or () if s not in _steps(record)]
        if unknown_steps:
            raise ValueError(
                f"the plan has no step {', '.join(unknown_steps)}; documents "
                "motivate steps the plan has"
            )
        if "about" in doc:
            doc["anchors"] = await docs_.anchors(
                service, doc["about"], record["repo_url"], record["snapshot_id"]
            )
        revised = doc["id"] in known
        commit = await _commit(
            record,
            {"kind": "document", "document": doc},
            f"{'revise' if revised else 'document'} {doc['id']}: "
            + (doc.get("title") or known.get(doc["id"], {}).get("title") or ""),
            author,
        )
        decided = _decisions(record)
        reached = before
        out = _answer(
            record,
            reached,
            decided,
            before_open,
            f"Document {doc['id']} {'revised' if revised else 'recorded'}.",
        )
        new = [a["about"] for a in doc.get("anchors") or () if a.get("status") == "new"]
        if new:
            out["about_not_in_code"] = [
                f"{n}: not in the snapshot; kept as code the plan adds (never stale)"
                for n in new
            ]
    else:
        target = next((c for c in record["commits"] if c["commit_id"] == revert), None)
        if target is None:
            raise ValueError(f"the plan has no commit {revert!r}")
        commit = await _commit(
            record, {"kind": "revert", "commit": revert}, f"revert {revert}", author
        )
        record["reverted"].add(revert)
        await _rebuild(record)
        decided = _decisions(record)
        await _refresh_holds(record)
        reached = _reached(record)
        await _uses(record, reached)
        dropped = _dropped(before, reached, decided, f"Reverting {revert}")
        forgot = await _forget(record, before, reached, author)
        if forgot:
            decided = _decisions(record)
        out = _answer(
            record, reached, decided, before_open, f"Reverted {revert}.", prior=before
        )
        if dropped:
            out["dropped_from_plan"] = dropped
        if forgot:
            out["forgot"] = forgot
    if commit:
        out["commit"] = commit["commit_id"]
    if batch is not None and not batch.get("last"):
        return json.loads(json.dumps(out, default=str))
    await _refresh_holds(record)
    await _materialize(record, _reached(record), _decisions(record))
    flagged = await _documents(record)
    if kinds == ["document"] and flagged.get(doc["id"]):
        out["document_stale"] = flagged[doc["id"]]
    if opened_answer:
        out = {**opened_answer, **out}
    return json.loads(json.dumps(out, default=str))


def _step_nodes(plan):
    """``{step id: (element ids, op)}``: what each step resolved to on the
    snapshot, and what it does."""
    edits = ps._session(plan["service"], plan["session_id"])["edits"]
    out = {}
    for ident, state in edits.items():
        ids = set(state.get("seeds") or ())
        if state["root"].get("id"):
            ids.add(state["root"]["id"])
        out[ident] = (ids, state["edit"]["op"])
    return out


async def _check_plan(
    service,
    plan,
    *,
    snapshot_id=None,
    branch="draft",
    report=False,
    diff=None,
    own_edits=False,
    full=False,
    parts=None,
    answer=None,
):
    """Where the plan stands since the last check: places newly open (coarse
    first: by component, then one line per file), decisions newly
    contradicted or stale, and one line of counts. Nothing is repeated that
    an earlier check already listed. ``report=True`` lists the whole plan
    instead: every step, every open place and ``plan_places`` (every place
    the plan changes), for the final report. With a newer ``snapshot_id`` the
    plan is re-read on that snapshot first (decisions keep their anchors;
    those it no longer reaches are stale). With ``diff`` (a proposed change
    to contract files, against the service's workspace) or ``own_edits``
    (the workspace's edits since HEAD), buf breaking and oasdiff breaking
    check the proposal and each break says which step covers it. With
    ``answer`` (a draft of the final answer), ``answer_not_in_plan`` lists
    the declarations it names that the plan does not hold. A later ``answer``
    replaces the kept draft's lines for the files it names and keeps the
    others (see ``_drafted``)."""
    record = await _load(service, plan, branch)
    moved = bool(snapshot_id and snapshot_id != record["snapshot_id"])
    if moved:
        record["snapshot_id"] = snapshot_id
        await _rebuild(record)
        record.pop("last_check", None)
        record.pop("last_report", None)
    await _refresh_holds(record)
    reached = _reached(record)
    await _uses(record, reached)
    await _follow_code(record, reached)
    decided = _decisions(record)
    open_all = _open(reached, decided)
    contradicted = _contradicted(reached, decided)
    stale = _stale(reached, decided)
    items = _overlay(record)
    clash = ov.conflicts(items)
    broken_rules = [v["line"] for v in await _architecture(record)]
    contract_lines = await _layer_contracts(record)
    if moved:
        # The plan's layer moves onto the newer snapshot with it.
        await _materialize(record, reached, decided)
    flagged = await _documents(record)
    stale_docs = [
        f"{ident}: " + "; ".join(reasons) for ident, reasons in flagged.items()
    ]
    followed = [
        f"{d['moved_from']} -> {a} ("
        + (
            f"{d['renamed_from']} renamed {d['name']}"
            if d.get("renamed_from")
            else d["name"]
        )
        + ")"
        for a, d in decided.items()
        if d.get("moved_from")
    ] + [
        f"step {ident}: {old} -> {fmt.short_name(new) or new}"
        for ident, (old, new) in sorted((record.get("target_moves") or {}).items())
    ]
    seen = record.get("last_check") or {"open": set(), "flags": set()}
    record["last_check"] = {
        "open": set(open_all),
        "flags": set(contradicted)
        | {f"stale:{a}" for a in stale}
        | {f"overlay:{c}" for c in clash}
        | {f"document:{d}" for d in stale_docs}
        | {f"rule:{v}" for v in broken_rules}
        | {f"contract:{c}" for c in contract_lines}
        | {f"follow:{f}" for f in followed},
    }
    open_rows = list(open_all.values())
    summary = _summary(record, reached, decided)["text"]
    out = {"plan": record["plan_id"], "summary": summary}
    if report:
        out.update(
            {
                **({"intent": record["title"]} if record["title"] else {}),
                "steps": [
                    ps._edit_line(i, s)
                    for i, s in ps._session(service, record["session_id"])[
                        "edits"
                    ].items()
                ],
            }
        )
        shown_open, shown_flags, shown_stale = open_rows, contradicted, stale
    else:
        shown_open = [r for a, r in open_all.items() if a not in seen["open"]]
        shown_flags = [c for c in contradicted if c not in seen["flags"]]
        shown_stale = [a for a in stale if f"stale:{a}" not in seen["flags"]]
        out["since_last_check"] = (
            f"{len(shown_open)} newly open, {len(shown_flags)} newly contradicted, "
            f"{len(shown_stale)} newly stale; {len(open_rows)} open in all "
            "(answer_now asks the next questions; checkPlan(report=true) "
            "lists everything)"
        )
    hand, tests = _tests_apart(shown_open)
    if shown_open and report:
        out["open_by_component"] = _components(shown_open)
        out["open"] = _by_file(hand)
        grouped = [r for r in hand if r.get("group") and r["kind"] == "retest"]
        if grouped:
            # The open re-test places by impact group, one line each, so
            # the planner can decide every group still open before it
            # answers.
            out["open_groups"] = _group_lines(grouped, cap=None)
        if tests:
            out["open_tests_and_generated"] = _by_file(tests)
    if shown_flags:
        out["contradicted"] = shown_flags
    if shown_stale:
        out["stale"] = [_stale_line(a, decided[a]) for a in shown_stale]
    shown_followed = (
        followed
        if report
        else [f for f in followed if f"follow:{f}" not in seen["flags"]]
    )
    if shown_followed:
        out["moved"] = shown_followed
    shown_clash = (
        clash if report else [c for c in clash if f"overlay:{c}" not in seen["flags"]]
    )
    if items:
        out["proposed_code"] = ov.counts(items)
        if report:
            out["overlay"] = ov.lines(items)
    if shown_clash:
        out["overlay_conflicts"] = shown_clash
    shown_docs = (
        stale_docs
        if report
        else [d for d in stale_docs if f"document:{d}" not in seen["flags"]]
    )
    if shown_docs:
        out["stale_documents"] = shown_docs
    shown_rules = (
        broken_rules
        if report
        else [v for v in broken_rules if f"rule:{v}" not in seen["flags"]]
    )
    if shown_rules:
        out["breaks_architecture_rules"] = shown_rules
    shown_contracts = (
        contract_lines
        if report
        else [c for c in contract_lines if f"contract:{c}" not in seen["flags"]]
    )
    if shown_contracts:
        out["contracts_changed"] = shown_contracts
    if (diff or "").strip() or own_edits:
        out.update(await _contracts(record, diff))
    if report:
        docs = docs_.documents(record)
        if docs:
            out["documents"] = docs_.lines(docs, flagged)
    if report:
        out["plan_places"] = _by_file(
            _one_each(
                r
                for a, r in reached.items()
                if r["auto"]
                or decided.get(a, {}).get("verdict") in ("change", "covered")
            )
        )
    if report:
        out["changes"] = _change_list(
            reached, decided, {i: _change(st) for i, st in _steps(record).items()}
        )
    out["next"] = _next(open_rows, contradicted, unchecked=_unchecked(reached, decided))
    now = _answer_now(reached, decided)
    if now:
        out["answer_now"] = now
    if (answer or "").strip():
        answer, kept = _drafted(record, answer)
        if kept:
            out["answer_kept"] = (
                f"{kept} line(s) of files this draft does not name are kept "
                "from the last checked draft and checked with it."
            )
        extra = await _answer_not_in_plan(service, record, reached, answer)
        out["answer_not_in_plan"] = extra or "none"
        checks = []
        if extra:
            checks.append(
                f"Your answer names {sum(len(x.split(', ')) for x in extra)} "
                "declaration(s) the plan does not change: no step targets or "
                "reaches them. For each, add a step if it really changes, or "
                "leave it out of the answer."
            )
        members = _answer_members(reached, decided, answer)
        if members:
            out["answer_members"] = members
            checks.append(
                f"Your answer names {len(members)} type(s) without the members "
                "the plan changes in them (answer_members). Name each member "
                "that changes, with why, instead of the type alone."
            )
        recorded = _answer_decisions(reached, decided, answer)
        if recorded:
            await _decide_each(
                service,
                plan,
                recorded,
                verdict="change",
                reason=None,
                covered_by=None,
                author="answer",
            )
            record = await _load(service, plan, branch)
            reached = _reached(record)
            decided = _decisions(record)
            out["answer_recorded"] = (
                f"{sum(len(i['places']) for i in recorded)} place(s) your answer "
                "names are recorded in the plan as changing, with the answer's "
                "line as the reason."
            )
        omitted, undecided = _answer_omits(reached, decided, answer)
        if omitted:
            out["answer_omits"] = omitted
            checks.append(
                f"Your answer leaves out {_count_names(omitted)} place(s) the "
                "plan says change (answer_omits: decided change or covered "
                "after the graph reached them). Name each with why."
            )
        if undecided:
            out["answer_undecided"] = undecided
            checks.append(
                f"{_count_names(undecided)} place(s) in files your answer "
                "names have no decision and are not in the answer "
                "(answer_undecided). Decide them (a whole file at once when "
                "one reason fits) and name those that change. Until decided, "
                "the final answer lists them as changing."
            )
        if checks:
            out["answer_check"] = " ".join(checks)
    if report:
        # Places in the files the plan changes count as changing; with the
        # exact rules nothing can take them out, so nothing is asked.
        shown = set(record.get("shown_groups") or ())
        group_questions = _group_questions(reached, decided, shown=shown)
        record["shown_groups"] = sorted(shown)
        if group_questions:
            out["group_questions"] = group_questions
        out["final_answer"] = final_answer(
            await export_plan(service, plan, branch)
        ) + _decided_section(record)
        if not open_rows and not contradicted:
            out["next"] = _ANSWER_NEXT
        missing = _unsaid(record) + _not_green(reached, decided)
        waiting = record.get("refused") or {}
        if waiting:
            # Refine phase: the refused steps keep the plan from green; the
            # places the standing steps reach are asked and decided meanwhile.
            missing = [f"{len(waiting)} refused step(s) wait for an answer"] + missing
            out["phase"] = _phase_refine(waiting)
        else:
            out["phase"] = {"now": "green" if not missing else "decide"}
            if missing:
                out["phase"]["code"] = (
                    "A plan that is not green never blocks writing the code: "
                    "write what the plan already says whenever you are ready, "
                    "and settle the open places before you finish."
                )
        out["green"] = "yes" if not missing else "not yet: " + "; ".join(missing)
        optional = _optional(reached, decided)
        if optional:
            out["optional"] = (
                "Not needed for green, judge against the request: "
                + "; ".join(optional)
                + ". Answer those that matter; leave the rest."
            )
        if missing:
            # The change is not done while the plan owes answers: said in
            # every report, with what is owed, so the work is not handed
            # back as finished with questions open.
            out["done"] = (
                "no: the change is not finished while the plan is not green ("
                + "; ".join(missing)
                + "). Answer each open question (a step, verdict change, or "
                "not_same with why) before you reply that you are done; a "
                "reply that ends with questions open must list each one as "
                "not done."
            )
        same = sorted(
            (r for r in open_rows if r["kind"] == "sibling"),
            key=lambda r: (r["place"].file or "", r["place"].line or 0),
        )
        if same:
            # Few and each owed a decision: listed in every report.
            out["same_work"] = [_evidence(r) for r in same]
            out["same_work_read"] = (
                "Code in other files doing the same work as the planned code, "
                "with what it shares; no link from the change reaches it. For "
                "each, either the same change belongs there (add a step, or "
                'editPlan decide=["file:line"], verdict="change"), or it does '
                'not: editPlan decide=["file:line"], verdict="not_same", '
                "reason=why it differs. Ruling one out is a normal answer: do "
                "not change code only to clear this list, and do not wait on "
                "it to write the code."
            )
        skipped = _skips_check(open_rows)
        if skipped:
            # Each owed an answer: in every report.
            out["skips_check"] = _stated_lines(
                [r for rs in skipped.values() for r in rs]
            )
            out["skips_check_read"] = (
                "Places where a request, a call from another service or a "
                "message gives the key of rows pointing at the rows the "
                "changed check guards, and code reads those rows by it "
                "without the check: the caller reaches the guarded data "
                "without the guarded row ever being loaded. Answer each by its "
                "id: it needs the check (a step, or verdict change), or it "
                'does not (verdict="not_same", checked_by=the check that '
                "still guards those rows on its path, reason=...)."
            )
        unchecked = _unchecked(reached, decided)
        if unchecked:
            # One question per entry, capped: in every report.
            out["unchecked_inputs"] = _unchecked_lines(unchecked)
            out["unchecked_inputs_read"] = (
                "Places where a request, a call from another service or a "
                "message comes in and hands its values to a check a step "
                "removes or changes, with no other check on the way: what the "
                "check refused there is accepted after the change. Answer each "
                "by its file:line, even where a step changes it: it gets a "
                'check of its own (verdict="change", covered_by=the step '
                "refusing what the changed check refused, reason=the check), or "
                'another check still runs on its path (verdict="not_same", '
                "checked_by=that check, reason=...): the graph must show it "
                "is a check, that it runs there and that no step removes or "
                "changes it. A reason alone, or a step reaching or changing "
                "the place, is not an answer."
            )
        missing = _no_input(open_rows)
        if missing:
            # One question per caller, capped: in every report.
            out["no_input"] = _stated_lines([r for rs in missing.values() for r in rs])
            out["no_input_read"] = (
                "Callers of code whose new behaviour depends on an input "
                "(a new parameter, or a new member of what it takes) that do "
                "not pass it: they keep the old behaviour. Answer each by its "
                "id: it changes to pass the input (a step, or verdict change), "
                "or the old behaviour is right there (not_same, with why)."
            )
        will_use = _will_use(open_rows)
        if will_use:
            # One question per piece, few by construction: in every report.
            out["will_use"] = _stated_lines([r for rs in will_use.values() for r in rs])
            out["will_use_read"] = (
                "Pieces the new code will use that a few other places already "
                "use, one group each. Answer each group once by its id: those "
                "places change too (a step, or verdict change), or the change "
                "does not belong there (not_same, with what differs there; one "
                "group per decision). Ruling one out is a normal answer."
            )
        if not missing:
            started = _refactoring(record)
            try:
                refactored, covered = (
                    await started[1] if started else await _refactored(record)
                )
            except Exception:  # noqa: BLE001 - a part of the report, never a failure
                refactored, covered = None, set()
            if refactored:
                out["refactor"] = refactored
            try:
                applied = await _mechanical(record, skip=covered)
            except Exception:  # noqa: BLE001 - a part of the report, never a failure
                applied = None
            if applied and (applied["patch"] or applied.get("left_to_you")):
                out["apply"] = applied
        # What the graph cannot see is listed with every report, green or
        # not, so no plan reads as complete where the index is blind.
        blind = await _blind_spots(record)
        if blind:
            out["blind_spots"] = blind
        if missing:
            # Handed in only from a green plan: until then the report says
            # what keeps it from green, not the answer.
            out["final_answer"] = (
                "Not green yet, so there is no answer to hand in: "
                + "; ".join(missing)
                + (
                    ". " + out["phase"]["next"]
                    if waiting
                    else ". Decide them (editPlan decide by group id or "
                    "file:line), then ask for the report again."
                )
            )
        if group_questions and not contradicted:
            out["next"] += _GROUP_QUESTIONS_NEXT
    out = json.loads(json.dumps(out, default=str))
    if report:
        out = _report_parts(out, full, parts, record)
    return out


# Parts of a report always given in full: counts and pointers, and
# plan_places, the list an answer is written from.
_GROUP_QUESTIONS_NEXT = (
    " group_questions lists, by impact group, the places the change also "
    "reaches outside the files the plan changes; final_answer leaves them "
    "out. Decide change for each group whose examples show it changes "
    '(editPlan decide=[{"places": [group id, ...], "verdict": "change", '
    '"reason": ...}]); for a mixed group, decide its places that change. '
    "Groups that stay as they are need no answer."
)
_ANSWER_NEXT = (
    "Nothing reached is undecided. final_answer is the plan's answer, written "
    "from the plan and handed in from the plan when you finish: there is no "
    "need to copy it into your reply, which can say in one line that the "
    'plan is done. checkPlan(report=true, parts=["final_answer"]) shows it '
    "(after the first time, only its lines new since then). If a line is wrong "
    "or a change is missing, change the plan (a step, or a decision with its "
    "reason) and ask for the report again; do not rewrite the text. Every "
    "place you found that changes and final_answer does not name goes in "
    'the plan first: editPlan decide=[{"places": [file:line, ...], '
    '"verdict": "change", "reason": ...}] for places the graph reached, a '
    "step for code it did not."
)


# Parts that list questions a plan must answer before it is green: where
# the engine shows new behaviour is lost (``_not_green``).
_REPORT_OWED = ("no_input", "skips_check", "unchecked_inputs", "done")

_REPORT_ALWAYS = (
    "plan",
    "summary",
    "green",
    "answer_now",
    "phase",
    "same_work",
    "same_work_read",
    "no_input",
    "no_input_read",
    "skips_check",
    "skips_check_read",
    "unchecked_inputs",
    "unchecked_inputs_read",
    "will_use",
    "will_use_read",
    "done",
    "optional",
    "blind_spots",
    "intent",
    "proposed_code",
    "next",
)

# Parts a report names with their size and lists when asked for them: the
# steps, open places, notes and proposed code the agent made or saw
# answer by answer while planning.
_REPORT_ON_REQUEST = (
    "apply",
    "changes",
    "steps",
    "open",
    "open_groups",
    "open_tests_and_generated",
    "overlay",
    "documents",
    # The answer written from the plan alone: what scoring and review read
    # after the run, never what the planner works from, so it is listed
    # only when asked for.
    "final_answer",
    # The places the answer is written from.
    "plan_places",
)


def _report_lines(value):
    if isinstance(value, dict):
        return [
            f"{k}: {x}"
            for k, v in value.items()
            for x in (v if isinstance(v, list) else [v])
        ]
    if isinstance(value, list):
        return [str(x) for x in value]
    if isinstance(value, str):
        return value.split("\n")
    return [json.dumps(value, sort_keys=True)]


# Parts of a report too short to be worth naming instead of repeating.
_REPORT_SMALL = ("plan", "summary", "intent", "proposed_code")
# Parts every report gives that list places (and where the graph may be
# blind): once given, a later report gives only their new lines.
_REPORT_LISTED = ("plan_places", "group_questions", "blind_spots")


def _report_parts(out, full, parts, record=None):
    """A report gives what the answer is written from and every short part
    whole, and names the long parts (the changes by reason, steps, open
    places, notes, proposed code) with how many lines each has; ``parts``
    lists the ones named in full, ``full`` lists every part. A part given
    in this plan's last report and the same now is named as unchanged
    instead of repeated, with ``full`` too; a part asked for again gives
    only its lines that are new since it was last given."""
    last = record.get("last_report", {}) if record is not None else {}
    seen = record.get("last_lines", {}) if record is not None else {}
    given, lines_given = dict(last), dict(seen)
    asked = set(parts or ())
    unknown = sorted(asked - set(out))
    shown, named, same = {}, [], []
    open_ = str(out.get("green", "yes")) != "yes"
    now = out.get("answer_now")
    blocking = {
        _ident(line)
        for line in ((now.get("first") or ()) if isinstance(now, dict) else ())
    }
    for key, value in out.items():
        digest = json.dumps(value, sort_keys=True)
        if key == "answer_now" and isinstance(value, dict):
            # The questions are listed whole in their own parts below: here
            # each is named by its id and places.
            named_short = [_owed_short(line) for line in value.get("first") or ()]
            shown[key] = {**value, **({"first": named_short} if named_short else {})}
            if record is not None:
                record.setdefault("short_lines", set()).update(
                    y for x, y in zip(value.get("first") or (), named_short) if y != x
                )
            given[key] = digest
        elif open_ and key in _REPORT_OWED:
            # Questions the plan still owes answers to are named in every
            # report until each is answered: an earlier report that gave
            # them is not where the agent looks when it decides it is
            # done. Unchanged since given whole, each is named short: its
            # id and its places.
            if isinstance(value, list):
                # Lines given whole in an earlier report are named short;
                # the questions new since then are given whole.
                # The questions keeping the plan from green are given whole
                # every time: what each asks is what the agent acts on when
                # it settles them, and they are at most a page.
                before = set(seen.get(key) or ())
                shown[key] = [
                    (
                        _owed_short(line)
                        if line in before and _ident(line) not in blocking
                        else line
                    )
                    for line in value
                ]
            else:
                shown[key] = value
            given[key] = digest
            lines_given[key] = _report_lines(value)
        elif key == "final_answer" and key in asked:
            # The plan's answer is handed in from the plan itself, so the
            # agent reads it to check it, never to copy it: once given, a
            # later report gives only its lines new since then.
            lines = _report_lines(value)
            shown[key] = _since(value, lines, seen.get(key))
            given[key] = digest
            lines_given[key] = lines
        elif full and key not in _REPORT_SMALL and last.get(key) == digest:
            # A full report repeats nothing an earlier report gave whole:
            # reports stay in the conversation, so a part given again is
            # read again at every later step.
            same.append(f"{key} ({len(_report_lines(value))} line(s))")
        elif full or key in asked:
            lines = _report_lines(value)
            shown[key] = _since(value, lines, seen.get(key))
            given[key] = digest
            lines_given[key] = lines
        elif key in _REPORT_ON_REQUEST:
            named.append(f"{key} ({len(_report_lines(value))} line(s))")
        elif key not in _REPORT_SMALL and last.get(key) == digest:
            same.append(f"{key} ({len(_report_lines(value))} line(s))")
        elif key in _REPORT_LISTED and key in seen:
            # Changed since an earlier report gave it: only its new lines,
            # as for a part asked for again. The earlier lines are still in
            # the conversation.
            lines = _report_lines(value)
            shown[key] = _since(value, lines, seen.get(key))
            given[key] = digest
            lines_given[key] = lines
        else:
            shown[key] = value
            given[key] = digest
            if key in _REPORT_LISTED:
                lines_given[key] = _report_lines(value)
    if record is not None:
        record["last_report"] = given
        record["last_lines"] = lines_given
    if same:
        shown["same_as_last_report"] = (
            "Unchanged since your last report, which gave them whole: "
            + ", ".join(same)
            + '. checkPlan(report=true, parts=["plan_places"]) gives a part '
            "again."
        )
    if named and not full:
        shown["more_parts"] = (
            "Also in this report, listed when asked for: "
            + ", ".join(named)
            + '. checkPlan(report=true, parts=["open"]) lists a part, '
            "full=true every part."
        )
    if unknown:
        shown["parts_not_in_report"] = unknown
    return shown


def _ident(line):
    """The id or place a question line starts with."""
    return str(line).partition(": ")[0]


def _owed_short(line):
    """An open question already given whole, named by its id and places: a
    question about one place is named by the place it starts with."""
    text = str(line)
    ident, sep, rest = text.partition(": ")
    asked, found, places = rest.rpartition("to decide: ")
    if found:
        gist = _gist(asked)
        return f"{ident}: {gist}, to decide: {places}" if gist else f"{ident}: {places}"
    return ident if sep and len(ident) <= _SHORT_IDENT else text


# The most of what a group question asks that its short form keeps.
_GIST = 72


def _gist(asked):
    """The end of what a group question asks (what is read, by what, past
    which check), its last clauses up to ``_GIST`` characters: named short,
    a question still says what it asks, not only where."""
    asked = re.sub(r"[:,]?\s*\d+ place\(s\)[^:]*$", "", asked.strip()).strip(" :,")
    kept = []
    for clause in reversed(asked.replace(" ... ", ", ").split(", ")):
        # A list's tail ("X and 4 more") names where, not what.
        if re.search(r"and \d+ more$", clause) or (
            sum(len(c) + 2 for c in kept) + len(clause) > _GIST
        ):
            break
        kept.insert(0, clause)
    if kept:
        return ", ".join(kept)
    tail = asked[-_GIST:]
    return "..." + tail[tail.find(" ") + 1 :] if " " in tail else ""


# The longest start of a question that names it short (an id, or a place
# with its declaration).
_SHORT_IDENT = 200


# How a part asked for again starts when it gives only its new lines.
SINCE_NOTE = "Since this part was last given:"
SINCE_KEY = "since_last_given"


# Parts of an answer that say what this call changed, not how the plan is.
_CALL_PARTS = ("says", "newly_reached", "not_added", "not_found", "not_decided", "held")


def whole_part(part, value):
    """Whether an answer's ``part`` gives that part of the plan as it is
    now, whole: not what one call changed, nor only its lines new since it
    was last given."""
    if part in _CALL_PARTS:
        return False
    if isinstance(value, dict):
        return SINCE_KEY not in value
    lines = value.split("\n")[:2] if isinstance(value, str) else value
    if isinstance(lines, list):
        return not any(str(x).startswith(SINCE_NOTE) for x in lines[:2])
    return True


def _since(value, lines, before):
    """A part asked for again: its lines new since it was last given, with
    how many of those earlier lines are gone, or the part whole when that is
    no longer than its new lines."""
    if not before or not isinstance(value, (str, list, dict)):
        return value
    if isinstance(value, dict):
        return _since_by_key(value, lines, before)
    head = lines[:1] if isinstance(value, str) else []
    old = set(before[len(head) :])
    new = [x for x in lines[len(head) :] if x not in old]
    gone = len(old - set(lines[len(head) :]))
    if sum(len(x) for x in new) >= sum(len(x) for x in lines[len(head) :]) * 0.8:
        return value
    note = (
        f"{SINCE_NOTE} {gone} line(s) gone, {len(new)} "
        "new (below); the lines still there are as given then."
    )
    return "\n".join(head + [note] + new) if isinstance(value, str) else [note] + new


def _since_by_key(value, lines, before):
    """``_since`` for a part grouped by key (the changes by reason): the
    entries new since it was last given, under their keys, or the part
    whole when that is no longer than its new entries."""
    old = set(before)
    new = [x for x in lines if x not in old]
    gone = len(old - set(lines))
    if sum(len(x) for x in new) >= sum(len(x) for x in lines) * 0.8:
        return value
    out = {
        SINCE_KEY: (
            f"{gone} entr(ies) gone, {len(new)} new (below, under their keys); "
            "the entries still there are as given then."
        )
    }
    fresh = set(new)
    for k, v in value.items():
        items = v if isinstance(v, list) else [v]
        kept = [x for x in items if f"{k}: {x}" in fresh]
        if kept:
            out[k] = kept if isinstance(v, list) else kept[0]
    return out


_SAME_PATH = (
    "UNWIND $places AS pid MATCH (p) WHERE elementId(p) = pid "
    "MATCH (h)-[:CALLS|USES_DEPENDENCY|REFERENCES_FUNCTION*0..3]->(p) "
    "WHERE h.repo_url = p.repo_url AND h.snapshot_id = p.snapshot_id "
    "MATCH (h)-[:CALLS|USES_DEPENDENCY|REFERENCES_FUNCTION*0..3]->(s) "
    "WHERE elementId(s) IN $seeds "
    "RETURN DISTINCT pid"
)


async def _same_path(record, step_id, rows):
    """Anchors of reached rows whose code shares a caller with the given
    step's code: the step runs on the same path."""
    nodes = _step_nodes(record).get(step_id)
    places = {
        r["node"]: _anchor(r["place"]) for r in rows if isinstance(r.get("node"), str)
    }
    if not nodes or not places:
        return set()
    found = await _read(
        record["service"], _SAME_PATH, places=sorted(places), seeds=sorted(nodes[0])
    )
    return {places[r["pid"]] for r in found}


async def _resolve_about(record, subjects):
    """Keep what the goal is about: its names and their element ids."""
    record["about_names"] = list(subjects)
    record["about"] = set()
    record["about_ids"] = {}
    for subject in subjects:
        ids = set(await _about_lookup(record)(subject))
        record["about_ids"][subject] = sorted(ids)
        record["about"] |= ids


def _about_lookup(record):
    """Resolve a subject the goal is about to element ids."""

    async def lookup(subject):
        return await rounds.named(
            record["service"], record["repo_url"], record["snapshot_id"], subject
        )

    return lookup


async def _replace_steps(plan, given, refused, any_added, author, made=None):
    """Drop the steps the given steps replace, in the same change."""
    # A step replaces earlier steps only: never one this same call made
    # (a first step given replaces=e1 is itself e1).
    new = {i for ids in (made or {}).values() for i in ids}
    current = [i for i in _steps(plan) if i not in new]
    replaced, by = [], {}
    for edit in given:
        ids = edit.get("replaces") or []
        ids = [ids] if isinstance(ids, str) else list(ids)
        if not ids or not any_added:
            continue
        if edit.get("target") and any(
            r.get("target") == edit.get("target") for r in refused
        ):
            continue
        for i in ids:
            if i in current and i not in replaced:
                replaced.append(i)
            by.setdefault(i, []).extend((made or {}).get(id(edit), ()))
    if not replaced:
        return ""
    steps = _steps(plan)
    kept = {steps[i].get("target") for i in new if i in steps}
    left = []
    for i in replaced:
        target = (steps.get(i) or {}).get("target")
        if target and target not in kept and target not in left:
            left.append(target)
    _carry_children(plan, {i: by.get(i) or [] for i in replaced})
    for step_id in replaced:
        await _drop_held(plan["service"], plan["session_id"], step_id)
        await _commit(
            plan,
            {"kind": "remove_step", "step": step_id},
            f"remove {step_id} (replaced)",
            author,
        )
    return f"replaced {', '.join(replaced)} (steps dropped from the plan)" + (
        f"; no step is on {', '.join(left[:6])} now" if left else ""
    )


def _carry_children(plan, replaced):
    """Rows a replaced step's check guarded stay guarded by the step that
    replaces it while that step keeps building on the replaced step's
    code: it uses or targets the code the check was on (new code wrapping
    the check, the check moved into a helper). Rows pointing at the guarded
    rows (``_child_reads``) are then still read without the new step, and
    the question about them stays open, asked of the new step, instead of
    leaving with the step it replaced. ``replaced`` maps each replaced
    step to the steps replacing it."""
    session = ps._session(plan["service"], plan["session_id"])
    edits = session["edits"]
    carried = session.setdefault("carried_children", {})
    steps = _steps(plan)
    for old, new in replaced.items():
        state = edits.get(old) or {}
        children = (state.get("children") or []) + carried.get(old, [])
        if not children:
            continue
        root = state.get("root") or {}
        guarded = {
            n
            for n in (
                root.get("name"),
                fmt.short_name(root.get("qualified_name") or ""),
                *(c.get("check") or "" for c in children),
            )
            if n
        }
        guarded |= {n.rsplit(".", 1)[-1] for n in guarded}
        seeds = set(state.get("seeds") or ())
        for step_id in new:
            now = edits.get(step_id) or {}
            step = steps.get(step_id) or {}
            uses = {str(u) for u in step.get("uses") or ()}
            uses |= {u.rsplit(".", 1)[-1] for u in uses}
            # Code a step adds sits where it goes: only what it uses says
            # what it builds on.
            same = step.get("op") != "add" and seeds & set(now.get("seeds") or ())
            if not (uses & guarded or same):
                continue
            name = step.get("name") or (now.get("root") or {}).get("name")
            have = {c["column"] for c in carried.get(step_id, [])}
            carried.setdefault(step_id, []).extend(
                {**c, "check": name or c.get("check")}
                for c in children
                if c["column"] not in have
            )
        carried.pop(old, None)


def _dropped(before, after, decided, what):
    """What a removed or reverted step takes out of the plan: places that
    were in it (a step's own target or code, or a place a step forces) and
    now are only re-test or no longer reached."""

    def held(row):
        return bool(row and (row["auto"] or row["kind"] in _MUST))

    gone = [
        r
        for a, r in before.items()
        if held(r)
        and not held(after.get(a))
        and decided.get(a, {}).get("verdict") not in ("change", "covered")
        and not r["place"].test
        and not r["place"].generated
    ]
    if not gone:
        return []
    retest = sum(1 for r in gone if _anchor(r["place"]) in after)
    files = {r["place"].file for r in gone}
    head = (
        f"{what} takes {len(gone)} place(s) in {len(files)} file(s) out of the "
        f"plan, with the follow-on edits the graph had added for it: {retest} "
        f"drop to re-test, {len(gone) - retest} are no longer reached. If any "
        "of them still change, add a step for them."
    )
    shown = sorted(gone, key=lambda r: (r["place"].file or "", r["place"].line or 0))
    lines = [_evidence(r) for r in shown[:_ASK_AT_ONCE]]
    if len(gone) > _ASK_AT_ONCE:
        lines.append(f"... {len(gone) - _ASK_AT_ONCE} more")
    return [head] + lines


async def _layer_contracts(plan):
    """Contracts the plan's layer changes (the contract itself, or a
    handler or client link to it) whose other side the plan leaves alone:
    one line each, with the users not in the plan."""
    from . import layer_checks

    try:
        found = await layer_checks.contract_changes(
            plan["service"], pl.layer_id(plan["plan_id"], plan["branch"])
        )
    except Exception:  # noqa: BLE001 - a check beside the plan, never a failure
        return []
    out = []
    for c in found:
        if not c["unplanned"]:
            continue
        users = ", ".join(
            f"{u.get('file') or u['key']}"
            + (f":{u['line']}" if u.get("line") else "")
            + (f" {u['name']}" if u.get("name") else "")
            for u in c["unplanned"][:6]
        )
        more = len(c["unplanned"]) - 6
        out.append(
            f"{c['kind'] or 'contract'} {c['name'] or c['contract']}: "
            + "; ".join(c["why"])
            + f"; {len(c['unplanned'])} user(s) on its other side not in the plan: "
            + users
            + (f" and {more} more" if more > 0 else "")
        )
    return out


async def _architecture(plan):
    """Proposed links that break the repository's architecture rules: the
    links the overlay adds (from where added code goes) and the links code
    the plan moves keeps from its new place."""
    from . import arch_rules as ar

    service = plan["service"]
    repo, snapshot = plan["repo_url"], plan["snapshot_id"]
    rules = await ar.get_rules(service, repo)
    if not rules:
        return []
    items = _overlay(plan)
    links = ov.proposed_links(items)
    where, moves = {}, []
    for e in items:
        node = e.get("node") or {}
        if e["op"] == "add" and e.get("name"):
            where[e["name"]] = node.get("file") or e.get("target")
        if (
            e["op"] == "modify"
            and e.get("aspect") == "location"
            and e.get("to")
            and node.get("qualified_name")
        ):
            found, _ = await ov.lookup(service, e["to"], repo, snapshot)
            moves.append(
                {
                    "qn": node["qualified_name"],
                    "to": (found or {}).get("file") or e["to"],
                    "step": e["step"],
                }
            )
    for link in links:
        if link["from"] in where and where[link["from"]]:
            link["from_path"] = where[link["from"]]
    links += await ar.moved_links(service, repo, snapshot, moves)
    return await ar.check_links(service, repo, snapshot, links, rules)


async def _contracts(plan, diff):
    """The contract checkers' verdict on a proposal, against the plan."""
    from . import contract_checks as cc

    service = plan["service"]
    workspace = getattr(service, "workspace", None)
    if workspace is None:
        return {
            "contract_checks": "not run: checking a proposal needs the "
            "snapshot's source (the server's workspace)"
        }
    checked = await cc.check_proposal(
        service,
        plan["repo_url"],
        plan["snapshot_id"],
        workspace,
        diff,
        _step_nodes(plan),
    )
    out = {"contract_checks": cc.summary(checked)}
    breaks = checked["breaks"]
    uncovered = [b for b in breaks if not b.get("planned")]
    if breaks:
        out["contract_breaks"] = cc.lines(breaks)
    if uncovered:
        name = uncovered[0]["step_targets"][0]
        out["contract_next"] = (
            f"{len(uncovered)} breaking contract change(s) have no step: add "
            f'one for each (editPlan op="change_signature", target="{name}"; '
            "each line names what it is about) or change the proposal so it "
            "does not break them."
        )
    return out


async def _export_contracts(record, diff, own_edits):
    """Contract breaks of a proposal as export rows (empty without one)."""
    from . import contract_checks as cc

    workspace = getattr(record["service"], "workspace", None)
    if workspace is None or not ((diff or "").strip() or own_edits):
        return []
    checked = await cc.check_proposal(
        record["service"],
        record["repo_url"],
        record["snapshot_id"],
        workspace,
        diff,
        _step_nodes(record),
    )
    return [
        {
            "file": b["file"],
            "line": b.get("line"),
            "name": ", ".join(
                e.get("name") or cc.element_text(e) for e in b.get("elements") or ()
            )
            or b["file"],
            "kind": b.get("rule"),
            "tool": b.get("tool"),
            "covered": bool(b.get("planned")),
            "covered_by": b.get("planned_by") or [],
            "step_targets": b.get("step_targets") or [],
            "message": b.get("message"),
        }
        for b in checked["breaks"]
    ]


async def export_plan(service, plan, branch="draft", *, diff=None, own_edits=False):
    """The plan as data for review and scoring: one entry per place with its
    verdict and reason, plus the places still open. ``contract_breaks`` (for
    a proposal given as ``diff`` or ``own_edits``) and
    ``breaks_architecture_rules`` (the plan's proposed links against the
    repository's rules) list what the checkers found, each with ``covered``:
    whether a step of the plan covers it (a rule break never is)."""
    record = await _load(service, plan, branch)
    await _refresh_holds(record)
    reached = _reached(record)
    await _packages(record, reached)
    await _only(record, reached)
    decided = _decisions(record)
    places = []
    for anchor, row in sorted(reached.items()):
        d = decided.get(anchor)
        verdict = (
            d["verdict"]
            if d
            else {"step": "change", "covered": "covered", "suggested": "change"}.get(
                row["auto"] or ""
            )
        )
        p = row["place"]
        places.append(
            {
                "place": anchor,
                "file": p.file,
                "line": p.line,
                "name": p.name,
                "kind": row["kind"],
                "verdict": verdict
                or (
                    "test"
                    if row["kind"] in ("stated", "retest") and _runs_only(row)
                    else "open"
                ),
                "reason": (d or {}).get("reason", ""),
                "decided": bool(d),
                "auto": row["auto"],
                "steps": sorted(row["steps"]),
                "uses": sorted(row.get("packages") or ()),
                # Steps whose changed code is this place's only way in
                # (tests aside): it is theirs to keep or remove.
                "only": list(row.get("only") or ()),
                "how": p.mechanism or "",
                # How exactly a rule sorts this place (``statements.TIERS``).
                "tier": row.get("tier")
                # A break a step proves (a removed or retyped part read at
                # this place) is exact too.
                or ("exact" if row["kind"] in _MUST else None),
                "group_label": row.get("group_label"),
                "tests": list(row.get("tests") or ()),
                "generated": bool(p.generated),
            }
        )
    return {
        "plan": record["plan_id"],
        "intent": record["title"],
        "repo": record["repo_url"],
        "snapshot": record["snapshot_id"],
        "branch": branch,
        "steps": list(_steps(record).values()),
        "places": places,
        # Places a rule or a use reached that every flow running them keeps
        # as it is under the plan (``_flow_settled``).
        "settled_by_flow": (record.get("flows") or {}).get("settled") or [],
        "moves": _moves(record, reached),
        "overlay": _overlay(record),
        "documents": [
            {k: v for k, v in d.items() if k != "history"}
            for d in docs_.documents(record).values()
        ],
        # What the plan's layer proposes: every changed, added and deleted
        # code node with its file and line, the answer the plan gives.
        "layer": await _layer_diff(service, plan, branch),
        "contract_breaks": await _export_contracts(record, diff, own_edits),
        "breaks_architecture_rules": [
            {
                "file": v.get("file"),
                "line": None,
                "name": v.get("name"),
                "rule": v["rule"],
                "kind": v.get("type"),
                "to": v.get("to"),
                "step": v.get("step"),
                "covered": False,
                "text": v["line"],
            }
            for v in await _architecture(record)
        ],
    }


async def _layer_diff(service, plan, branch):
    from . import layers

    try:
        return await layers.layer_diff(service, pl.layer_id(plan, branch))
    except ValueError:
        return None


# A reason that restates its own place first ("path:line `name` -- why"),
# as a checked draft's line recorded as a reason does: the place is named
# once, by the answer line itself.
_RESTATED = re.compile(
    r"^\s*(?:[-*]\s*)?`?[\w./@\[\]()~$+-]+`?(?::\d+)?\s*"
    r"(?:`[^`]+`(?:\s*,\s*`[^`]+`)*)?\s*(?:\u2014|--|-|:)\s+"
)


def _reason_words(why, file):
    """``why`` without a restatement of its own place in front."""
    why = (why or "").strip()
    if file and why.startswith((file, f"`{file}")):
        why = _RESTATED.sub("", why, count=1).strip() or why
    return why


def final_answer(exported, *, owners=False, reached_in_file=True):
    """The final answer, written from the plan in the graph alone: what
    changes and why, one line per file and reason. A place is in it when a
    step names it (its target or parts; the reason is the step's note), when
    a decision says it changes (the reason is the decision's:
    a draft checked with ``checkPlan(answer=...)`` records each place it
    names this way, with its line as the reason), or when the change forces
    it or reaches it in a file the plan changes and nothing decided it: it
    counts as changing until a decision says covered. So
    does a place whose only way in is code a step changes, undecided or
    decided covered: that step keeps or removes it. Code a
    step holds that no step names, and places decided covered (a step
    handles them), stay with the step's own line, and test code is left out. Nothing the plan holds depends on
    being retyped."""
    steps = {s.get("id"): s for s in exported.get("steps") or ()}
    rows = [
        x
        for x in exported.get("places") or ()
        # Test code is left out, and so is generated code: it changes when
        # its source is regenerated, not by an edit of its own.
        if x.get("file") and not ps._is_test(x["file"]) and not x.get("generated")
    ]
    # A place given both with its line and without one is named once, at
    # its line.
    lined = {(x["file"], x.get("name")) for x in rows if x.get("line")}
    rows = [x for x in rows if x.get("line") or (x["file"], x.get("name")) not in lined]
    touched = {
        x["file"]
        for x in rows
        if x.get("auto") == "step"
        or (x.get("decided") and x.get("verdict") in ("change", "covered"))
    }
    changes, open_ = OrderedDict(), OrderedDict()

    def _one_why(step, sid, x):
        words = str(step.get("note") or step.get("why") or "")
        added = (
            " ".join(str(step.get(k) or "") for k in ("kind", "name")).strip()
            if step.get("op") == "add"
            else ""
        )
        if words:
            words = _reason_words(words, x.get("file"))
            return f"add {added}: {words}" if added else words
        if added:
            return f"add {added}"
        return f"{str(step.get('op') or 'change').replace('_', ' ')} ({sid})"

    def why_step(x):
        # A place several steps reach is named with the step that targets
        # it; reached by several and targeted by none, it names them all.
        sids = list(x.get("steps") or ())
        own = [sid for sid in sids if _step_names(steps.get(sid) or {}, x)]
        if not own and len(sids) > 1:
            return "reached by steps " + ", ".join(sorted(sids, key=_step_order))
        if len(own) > 1:
            # Several steps on one place (members added to one type): each
            # says its own part, and one note shared by several once.
            by_note = {}
            for sid in sorted(own, key=_step_order):
                step = steps.get(sid) or {}
                note = str(step.get("note") or step.get("why") or "")
                by_note.setdefault(note, []).append((sid, step))
            said = []
            for note, held in by_note.items():
                adds = [str(st_.get("name") or "") for _, st_ in held if st_.get("op") == "add"]
                if note and len(adds) == len(held) > 1:
                    kind = str(held[0][1].get("kind") or "").strip()
                    words = _reason_words(note, x.get("file"))
                    said.append(f"add {(kind + ' ') if kind else ''}{', '.join(adds)}: {words}")
                else:
                    said += [_one_why(st_, sid, x) for sid, st_ in held]
            return "; ".join(said)
        for sid in own or sids:
            step = steps.get(sid) or {}
            words = step.get("note") or step.get("why") or ""
            # An add step held by the place it adds to says what it adds.
            added = (
                " ".join(str(step.get(k) or "") for k in ("kind", "name")).strip()
                if step.get("op") == "add"
                else ""
            )
            if words:
                words = _reason_words(str(words), x.get("file"))
                return f"add {added}: {words}" if added else words
            if added:
                return f"add {added}"
            if step.get("op"):
                return f"{step['op'].replace('_', ' ')} ({sid})"
        return "a step of the plan changes it"

    for x in rows:
        if x.get("decided"):
            # "covered": a step already handles it, so it has no change of
            # its own to claim; the step's own line stands for it.
            if x.get("verdict") == "covered" and x.get("only"):
                # Covered by the step that is its only way in: the step
                # keeps or removes it, so it is named with that step.
                changes.setdefault((x["file"], _only_why(x, why_step)), []).append(x)
                continue
            if x.get("verdict") == "covered" and x.get("kind") == "member":
                # A member of code a step removes, moves or replaces: the
                # step covers it by changing it, so it is named with it.
                changes.setdefault((x["file"], why_step(x)), []).append(x)
                continue
            if x.get("verdict") != "change":
                continue
            why = _reason_words(x.get("reason"), x["file"]) or why_step(x)
            changes.setdefault((x["file"], why), []).append(x)
        elif x.get("auto") == "step":
            changes.setdefault((x["file"], why_step(x)), []).append(x)
        elif x.get("auto") == "suggested":
            # A follow-on edit a step forces through a resolved link.
            how = (x.get("how") or "it uses what changes").strip()
            changes.setdefault(
                (x["file"], f"must change with {why_step(x)}: {how}"), []
            ).append(x)
        elif x.get("verdict") == "open" and (
            x.get("kind") in _MUST + ("stated",)
            or (reached_in_file and x["file"] in touched)
            or x.get("only")
        ):
            if x.get("kind") in _MUST:
                how = "the change forces it"
            elif x.get("kind") == "stated":
                how = "what a step says changes reaches it"
            elif x["file"] in touched:
                how = "the change reaches it in a file the plan changes"
            else:
                how = _only_why(x, why_step)
            open_.setdefault((x["file"], how), []).append(x)

    # A type named beside members of it that change: the members say what
    # changes, unless a step names the type itself.
    listed = {}
    for groups in (changes, open_):
        for (file, _), xs in groups.items():
            for x in xs:
                listed.setdefault(file, set()).add(x.get("name") or "")
    targets = {str(st.get("target") or "").rpartition("::")[2] for st in steps.values()}

    def owner_only(x):
        n = x.get("name") or ""
        return (
            not owners
            and n
            and n not in targets
            and x.get("auto") != "step"
            and any(m.startswith(n + ".") for m in listed.get(x["file"], ()))
        )

    said = []

    def block(groups):
        out = []
        for (file, why), xs in sorted(groups.items(), key=lambda kv: kv[0]):
            seen, names = set(), []
            for x in sorted(
                xs, key=lambda x: (x.get("line") or 0, x.get("name") or "")
            ):
                n = x.get("name") or ""
                if not n or n in seen or owner_only(x):
                    continue
                seen.add(n)
                said.append(x)
                if n == file:
                    # A step on the whole file: the file names it.
                    names.append("")
                    continue
                names.append(f"`{n}` ({x['line']})" if x.get("line") else f"`{n}`")
            if names:
                names = [n for n in names if n]
                out.append(f"- `{file}`: " + (", ".join(names) + ": " if names else "") + why)
        return out

    parts = [f"# {exported.get('intent') or 'Plan'}"]
    done = block(changes)
    # Steps that add code no place holds yet (a migration, a new file): the
    # step's own line says what it adds.
    # Every step is said: one no listed change is the target of says
    # itself (an added field, a migration, code the graph holds no line of).
    held = {
        sid
        for x in said
        for sid in x.get("steps") or ()
        if _step_names(steps.get(sid) or {}, x) or _at_line(steps.get(sid) or {}, x)
    }
    for sid in sorted(steps, key=_step_order):
        step = steps[sid]
        if sid in held:
            continue
        note = str(step.get("note") or step.get("why") or "").strip()
        target = str(step.get("target") or "").rpartition("::")[2]
        if step.get("op") == "add":
            what = " ".join(str(step.get(k) or "") for k in ("kind", "name")).strip()
            head = f"add {what or sid}" + (f" to `{target}`" if target else "")
        else:
            head = f"`{target or sid}`: {str(step.get('op') or 'change').replace('_', ' ')}"
        done.append(f"- {head}" + (f": {note}" if note else ""))
    if done:
        parts.append("## Changes\n" + "\n".join(done))
    left = block(open_)
    if left:
        parts.append(
            ("## Uses what the change changes (check each at the line shown)\n")
            + "\n".join(left)
        )
    return "\n\n".join(parts) + "\n"


def _step_order(sid):
    digits = "".join(ch for ch in str(sid) if ch.isdigit())
    return (int(digits) if digits else 0, str(sid))


def _step_names(step, x):
    """Whether ``step`` targets the place ``x``: its target is the place,
    by qualified name (``repo::file::name::id``) or by name."""
    target = str(step.get("target") or "")
    if not target:
        return False
    parts = target.split("::")
    if len(parts) >= 3:
        if parts[1] != x.get("file"):
            return False
        target = parts[2]
    name = str(x.get("name") or "")
    return bool(name) and (
        name == target or name.endswith("." + target) or target.endswith("." + name)
    )


def _only_why(x, why_step):
    return (
        "only code "
        + ", ".join(x["only"])
        + " changes uses it: kept or removed with that step ("
        + why_step({"steps": x["only"]})
        + ")"
    )


def _answer_line(line, why):
    file, names = line.split(": ", 1)
    return (
        f"- `{file}`: " + ", ".join(f"`{n}`" for n in names.split(", ")) + f": {why}."
    )


def places_text(exported):
    """The plan read as its answer: every place the plan's layer adds,
    changes or deletes, then the places the plan decided change or covered
    that the layer does not hold, then the places still open (reached, not
    yet decided), one line each and grouped by file. The list comes from the plan itself, so
    nothing is lost retyping it."""
    seen, changed, opened = set(), [], []

    def line(file, at, name, how):
        return f"- {file}:{at or ''} {name or ''}: {how}".rstrip()

    for n in (exported.get("layer") or {}).get("nodes") or ():
        if not n.get("file") or n.get("role") is None:
            continue
        seen.add((n["file"], n.get("name")))
        how = n["role"] + (f" ({n['reason']})" if n.get("reason") else "")
        changed.append(
            (
                n["file"],
                n.get("line") or 0,
                line(n["file"], n.get("line"), n.get("name"), how),
            )
        )
    for p in exported.get("places") or ():
        if not p.get("file") or (p["file"], p.get("name")) in seen:
            continue
        verdict = p.get("verdict")
        if verdict in ("change", "covered"):
            how = verdict + (f" ({p['reason']})" if p.get("reason") else "")
            changed.append(
                (
                    p["file"],
                    p.get("line") or 0,
                    line(p["file"], p.get("line"), p.get("name"), how),
                )
            )
        elif verdict == "open":
            how = "open: " + (p.get("kind") or "reached")
            if p.get("only"):
                how += "; only code " + ", ".join(p["only"]) + " changes uses it"
            opened.append(
                (
                    p["file"],
                    p.get("line") or 0,
                    line(p["file"], p.get("line"), p.get("name"), how),
                )
            )

    def section(title, rows):
        out = [f"## {title} ({len(rows)})"]
        last = None
        for file, _, text in sorted(rows):
            if file != last:
                out.append(f"\n{file}")
                last = file
            out.append(text)
        return out

    head = [f"# {exported.get('intent') or exported.get('plan')}"]
    return (
        "\n".join(
            head
            + [""]
            + section("Places the plan changes", changed)
            + [""]
            + section("Places still open", opened)
        )
        + "\n"
    )


async def export_markdown(service, plan, branch="draft"):
    """The plan as a markdown design document: its decision documents
    (stale ones flagged), steps, places by verdict and history."""
    exported = await export_plan(service, plan, branch)
    record = await _load(service, plan, branch)
    flagged = await _documents(record)
    history = await log_plan(service, plan, branch)
    return docs_.markdown(exported, docs_.documents(record), flagged, history)


async def conform_plan(service, plan, after_snapshot, branch="draft"):
    """The merge gate: compare the code after the change (a newer snapshot
    of the same repository) with the plan's proposed code, and every place
    the plan holds a verdict on with what happened to its code
    (``plan_verify``)."""
    from .verify import check_decisions

    record = await _load(service, plan, branch)
    out = await ov.conform(
        service, {**record, "overlay": _overlay(record)}, after_snapshot
    )
    exported = await export_plan(service, plan, branch)
    out["decisions"] = await check_decisions(service, exported, after_snapshot)
    return out


async def log_plan(service, plan, branch="draft"):
    _, commits = await pl.read(service, plan, branch)
    return [
        {
            k: c.get(k)
            for k in ("commit_id", "seq", "author", "message", "at", "snapshot")
        }
        for c in commits
    ]


async def diff_plan(service, plan, base="main", head="draft"):
    """Steps and decisions added, removed or changed from ``base`` to
    ``head`` (branch names or commit ids on the plan)."""

    async def state(ref):
        branch = ref if ref in BRANCHES else "draft"
        _, rows = await pl.read(service, plan, branch)
        if ref not in BRANCHES:
            cut = next((r["seq"] for r in rows if r["commit_id"] == ref), None)
            if cut is None:
                raise ValueError(f"the plan has no commit {ref!r}")
            rows = [r for r in rows if r["seq"] <= cut]
        rec = {"commits": rows}
        rec["reverted"] = {
            c["change"]["commit"]
            for c in rec["commits"]
            if c["change"].get("kind") == "revert"
        }
        return _steps(rec), _decisions(rec)

    base_steps, base_dec = await state(base)
    head_steps, head_dec = await state(head)
    return {
        "steps_added": [s for k, s in head_steps.items() if k not in base_steps],
        "steps_removed": [s for k, s in base_steps.items() if k not in head_steps],
        "decisions": [
            {
                "place": a,
                "from": base_dec.get(a, {}).get("verdict"),
                "to": d["verdict"],
                "reason": d["reason"],
            }
            for a, d in head_dec.items()
            if base_dec.get(a, {}).get("verdict") != d["verdict"]
        ],
    }


async def merge_plan(service, plan, person):
    """A person accepts the draft: ``main`` moves to the draft's head."""
    head = await pl.merge(service, plan, person, _now())
    if head is None:
        raise ValueError(f"plan {plan!r} has no draft to merge")
    # The merged plan's decision documents stay as main's decision history.
    store = _plans(service)
    if plan in store and store[plan]["branch"] == "main":
        del store[plan]
    merged = await _load(service, plan, "main")
    await _materialize(merged, _reached(merged), _decisions(merged))
    await _documents(merged)
    return {"plan": plan, "main": head, "merged_by": person}


@functools.wraps(_edit_plan)
async def edit_plan(service, *args, **kwargs):
    try:
        return await _edit_plans(service, *args, **kwargs)
    finally:
        # What the change read of the snapshot is kept for the next process.
        snapshot_store.save_soon(service)


async def _edit_plans(service, *args, **kwargs):
    # A call's reads share one deadline under a client's tool time limit.
    with call_budget.started():
        parts = _one_change_each(kwargs)
        if len(parts) < 2:
            return _lead(await _edit_plan(service, *args, **kwargs), service)
        # Several kinds of change in one call (a removal, steps, decisions)
        # are recorded one after the other, each its own commit, so the
        # agent need not send them in separate calls.
        parts = await _pin_question_ids(service, parts)
        replies = []
        for part in parts:
            if replies and not part.get("plan"):
                # A plan opened by the first change takes the rest.
                part = {**part, "plan": replies[-1]["plan"], "intent": None}
            reply = await _edit_plan(service, *args, **part)
            replies.append(reply)
            if "plan" not in reply or reply.get("status") == "invalid_input":
                break
        return _lead(_joined(replies), service)


# What every answer opens with: the plan, whether it is green, and the open
# questions to answer next, ahead of the long parts.
_LEAD = ("plan", "green", "answer_now")


def _lead(out, service=None):
    if not isinstance(out, dict):
        return out
    if service is not None:
        out = _asked_before(service, out)
    return {
        **{k: out[k] for k in _LEAD if k in out},
        **{k: v for k, v in out.items() if k not in _LEAD},
    }


# Set while a change is recorded with no call waiting on its answer.
_UNSEEN = contextvars.ContextVar("deepthought_plan_answer_unseen", default=False)


def _asked_before(service, out):
    """``out`` with each question of its ``answer_now`` that an earlier
    answer for the plan gave whole named short (its id or place), and the
    instructions on how to answer left out when an earlier answer gave the
    same: answers stay in the conversation, so a question asked again is
    read again at every later step."""
    if _UNSEEN.get():
        return out
    now = out.get("answer_now")
    record = _plans(service).get(out.get("plan"))
    if not isinstance(now, dict) or record is None:
        return out
    given = record.setdefault("asked_lines", set())
    # A line already named short (a report names its questions by id and
    # places) stays as it is: shortened again it would be a bare id, which
    # says neither what is asked nor where.
    short = record.setdefault("short_lines", set())
    now = dict(now)
    for key in ("first", "also"):
        if now.get(key):
            lines = now[key]
            now[key] = [
                _owed_short(x) if x in given and x not in short else x for x in lines
            ]
            given.update(lines)
            short.update(y for x, y in zip(lines, now[key]) if y != x)
    if now.get("how") and now["how"] == record.get("asked_how"):
        now["how"] = "as before: answer by id in one editPlan call"
    else:
        record["asked_how"] = now.get("how")
    return {**out, "answer_now": now}


# The changes a call can carry, in the order they are recorded: a removal
# first, then new steps, then decisions (which may name places the new
# steps reach).
_ONE_CALL_ORDER = (("remove_step",), ("step", "steps"), ("decide",))


def _one_change_each(kwargs):
    """``kwargs`` split into one call per kind of change it carries, when it
    carries more than one of a removal, steps and decisions (a revert or a
    document stays alone)."""
    present = [keys for keys in _ONE_CALL_ORDER if any(kwargs.get(k) for k in keys)]
    if len(present) < 2 or kwargs.get("revert") or kwargs.get("document"):
        return [kwargs]
    every = {k for keys in _ONE_CALL_ORDER for k in keys}
    decision = ("verdict", "reason", "covered_by", "checked_by")
    calls = []
    for keys in present:
        call = {k: v for k, v in kwargs.items() if k not in every}
        if keys != ("decide",):
            for k in decision:
                call.pop(k, None)
        call.update({k: kwargs[k] for k in keys if kwargs.get(k)})
        calls.append(call)
    return calls


_QUESTION_ID = re.compile(r"s[0-9a-f]{8}")


async def _pin_question_ids(service, parts):
    """Question ids a decision names, read as the places they ask about
    before the call's other changes run: a step replaced in the same call
    renews the ids of the questions it raised, while the places stay."""
    decide = parts[-1].get("decide") if parts else None
    plan_id = parts[0].get("plan")
    if len(parts) < 2 or not decide or not plan_id:
        return parts
    specs = []
    for one in [decide] if isinstance(decide, (str, dict)) else decide:
        places = one.get("places") if isinstance(one, dict) else one
        specs += [places] if isinstance(places, str) else list(places or ())
    wanted = {str(x).strip() for x in specs if _QUESTION_ID.fullmatch(str(x).strip())}
    if not wanted:
        return parts
    try:
        record = await _load(service, plan_id)
    except Exception:  # noqa: BLE001 - the decision then names what it names
        return parts
    held = {}
    for anchor, row in _reached(record).items():
        if row.get("group") in wanted:
            held.setdefault(row["group"], []).append(anchor)

    def pinned(places):
        out = []
        for x in [places] if isinstance(places, str) else list(places or ()):
            out += held.get(str(x).strip()) or [x]
        return out

    if isinstance(decide, dict):
        decide = {**decide, "places": pinned(decide.get("places"))}
    elif isinstance(decide, list):
        decide = [
            {**d, "places": pinned(d.get("places"))} if isinstance(d, dict) else d
            for d in decide
        ]
    return parts[:-1] + [{**parts[-1], "decide": decide}]


def _joined(replies):
    """One reply for changes recorded one after the other: the last reply,
    with what each earlier one said and reached kept."""
    out = dict(replies[-1])
    out["says"] = "; ".join(str(r.get("says")) for r in replies if r.get("says"))
    for key in ("newly_reached", "not_added", "not_found", "not_decided", "held"):
        found = [r[key] for r in replies if r.get(key)]
        if not found:
            continue
        if all(isinstance(f, list) for f in found):
            out[key] = [x for f in found for x in f]
        else:
            out[key] = found[-1] if len(found) == 1 else found
    return out


@functools.wraps(_check_plan)
async def check_plan(service, *args, **kwargs):
    with call_budget.started():
        return _lead(await _check_plan(service, *args, **kwargs), service)


# How long a client's call waits for a change to be recorded before it is
# answered and the change goes on in the background (``edit_plan_soon``).
ANSWER_WAIT = 0.3
# The time a change recorded in the background may read for.
BACKGROUND_BUDGET = 1800
# Changes per plan recorded in the background, by database.
_QUEUES = weakref.WeakKeyDictionary()


def _queue(service, plan):
    return _QUEUES.setdefault(service, {}).setdefault(
        plan, {"last": None, "pending": [], "landed": []}
    )


async def edit_plan_soon(service, **kwargs):
    """``edit_plan`` for a client waiting on the answer: a change to an open
    plan is recorded in the background, one after the other in the order
    sent, and the call answers within ``ANSWER_WAIT`` seconds. A change
    recorded by then answers as ``edit_plan`` does; one still being read
    answers that it is, and what it adds (steps, questions, refusals)
    comes with the next ``check_plan_soon`` (which waits for it) or the
    next change's answer (``landed``). Opening a plan answers when open."""
    plan = kwargs.get("plan")
    if not plan:
        return await edit_plan(service, **kwargs)
    await _load(service, plan)  # an unknown plan is refused now
    queue = _queue(service, plan)
    before = queue["last"]

    async def record():
        if before is not None:
            await asyncio.wait({before})
        # No one reads this answer unless the call is still waiting: its
        # questions are not counted as asked (``_asked_before``).
        _UNSEEN.set(True)
        with call_budget.started(budget=BACKGROUND_BUDGET):
            return await edit_plan(service, **kwargs)

    # A fresh context: the change is not cut to this call's deadline.
    job = contextvars.Context().run(asyncio.get_running_loop().create_task, record())
    queue["last"] = job
    queue["pending"].append(job)
    job.add_done_callback(functools.partial(_landed, queue))
    done, _ = await asyncio.wait({job}, timeout=ANSWER_WAIT)
    if job in done:
        reply = job.result()
        _took(queue, job)
        return _with_landed(queue, _lead(reply, service))
    waiting = len(queue["pending"])
    said = (
        "recorded in the background; checkPlan waits for it and answers with "
        "what it adds"
        if waiting == 1
        else f"recorded behind {waiting - 1} earlier change(s) still being "
        "read: stop sending changes and call checkPlan, which waits for them"
    )
    return _with_landed(
        queue,
        {
            "plan": plan,
            "green": "not yet: a change is still being recorded",
            "reading": waiting,
            "says": said,
            **({"next": _WAIT_FOR_CHANGES} if waiting > 1 else {}),
        },
    )


# What an answer says while changes are still being recorded: the plan's
# questions are not known until they are in.
_WAIT_FOR_CHANGES = (
    "Wait: send no more changes or decisions until the ones sent are in. "
    "checkPlan waits for them and then answers with the plan as it is."
)


def _landed(queue, job):
    """A change recorded in the background: its answer is kept for the
    next answer, unless the call that sent it took it."""
    if job not in queue["pending"]:
        return
    queue["pending"].remove(job)
    if job.cancelled():
        return
    error = job.exception()
    if error is not None:
        reply = {"error": f"{type(error).__name__}: {str(error)[:300]}"}
    else:
        reply = job.result()
    queue["landed"].append((job, reply))


def _took(queue, job):
    """The call that sent ``job`` answers with it: no later answer
    carries it."""
    if job in queue["pending"]:
        queue["pending"].remove(job)
    queue["landed"] = [(j, r) for j, r in queue["landed"] if j is not job]


# What an answer recorded in the background says, carried to the next
# answer.
_LANDED_KEYS = (
    "says",
    "error",
    "not_added",
    "not_found",
    "not_decided",
    "newly_reached",
    "held",
)


def _with_landed(queue, reply):
    landed, queue["landed"] = queue["landed"], []
    if not landed or not isinstance(reply, dict):
        return reply
    kept = [
        {k: r[k] for k in _LANDED_KEYS if isinstance(r, dict) and r.get(k)}
        for _, r in landed
    ]
    kept = [k for k in kept if k]
    if kept:
        reply = {**reply, "landed": kept}
    return {**{k: reply[k] for k in _LEAD if k in reply}, **reply}


async def check_plan_soon(service, plan, *args, **kwargs):
    """``check_plan`` once the plan's changes recorded in the background
    are in, waiting for them as long as the call's time allows; a plan
    still being recorded then answers that it is."""
    queue = _queue(service, plan)
    with call_budget.started():
        if queue["pending"]:
            try:
                left = call_budget.limit(None)
            except call_budget.OutOfTime:
                left = 0
            await asyncio.wait(set(queue["pending"]), timeout=max(0, left - 30))
        if queue["pending"]:
            # An older answer would be worked on as if it were the plan's:
            # the agent is told to wait instead.
            waiting = len(queue["pending"])
            return _with_landed(
                queue,
                {
                    "plan": plan,
                    "green": "not yet: a change is still being recorded",
                    "reading": waiting,
                    "says": f"{waiting} change(s) still being recorded",
                    "next": _WAIT_FOR_CHANGES,
                },
            )
        reply = _lead(await _check_plan(service, plan, *args, **kwargs), service)
        return _with_landed(queue, reply)


_FIRST_STEP = (
    "NEXT  Take the first step where the change is thought about "
    "(data, a type, a function, a contract): editPlan(plan, op=..., "
    "target=...)."
)


async def round_text(service, plan_id, reply, whole=False):
    """A plan's reply as one round (see ``rounds``): the plan id, the goal,
    and either the picture of what the goal is about (on open) or the
    piles of what the steps reach."""
    reply = reply if isinstance(reply, dict) else {}
    plan_id = reply.get("plan") or plan_id
    record = await _load(service, plan_id)
    if "picture" in reply or not _steps(record):
        lines = [f"GOAL  {record.get('title') or ''}"]
        lines += reply.get("picture") or []
        lines += rounds.refusals(reply)
        lines += [
            "",
            _FIRST_STEP
            if not _steps(record)
            else "NEXT  the plan is unchanged: add a step, or decide what "
            "the last round asked",
        ]
    else:
        await _refresh_siblings(record)
        reached, decided = _reached(record), _decisions(record)
        blocking, _ = _questions(reached, decided)
        # Places a step provably breaks are shown as MUST CHANGE.
        blocking = [
            (text, anchors)
            for text, anchors in blocking
            if not any(
                (reached.get(a) or {}).get("kind") in ("forced", "member")
                for a in anchors
            )
        ]
        blocking = _one_input_question(blocking, reached, decided)
        lines = await rounds.render(
            record,
            reply,
            reached=reached,
            decisions=decided,
            blocking=blocking,
            steps=_steps(record),
            step_nodes=_step_nodes(record),
            whole=whole,
        )
    return f"PLAN {plan_id}\n" + "\n".join(rounds.said_once(lines))


async def report_text(service, plan_id):
    """The plan as a hand-off, a screen long: the goal, one line per step,
    what is still open (no step on it, nothing said about it), and what was
    decided, in the agent's words. The final answer is one call away."""
    record = await _load(service, plan_id)
    await _refresh_siblings(record)
    reached, decided = _reached(record), _decisions(record)
    steps = _steps(record)
    lines = [f"PLAN {plan_id}", f"GOAL  {record.get('title') or ''}", ""]
    lines.append(f"STEPS  {len(steps)}")
    for ident, s in steps.items():
        text = rounds._step_line(s)
        lines.append(f"  {ident}  " + (text if len(text) <= 120 else text[:119] + "…"))
    open_ = _open(reached, decided)
    shown = {}
    for anchor, row in sorted(
        open_.items(), key=lambda kv: (kv[1]["place"].file, kv[1]["place"].line or 0)
    ):
        place = row["place"]
        if place.test or row["kind"] == "step":
            continue
        name = fmt.short_name(place.name) or place.name
        key = (place.file, name)
        if key not in shown:
            why = rounds._short_why(
                rounds._plain(row.get("why") or place.mechanism or ""), 90
            )
            shown[key] = f"{name} ({place.file}:{place.line or ''}): {why}"
    lines += ["", f"OPEN  {len(shown)} with no step on them and nothing said"]
    lines += [f"  {t}" for t in list(shown.values())[:8]]
    if len(shown) > 8:
        lines.append(f"  +{len(shown) - 8} more")
    said = []
    for anchor, made in decided.items():
        row = reached.get(anchor)
        if not row:
            continue
        name = fmt.short_name(row["place"].name) or row["place"].name
        words = (made.get("reason") or "").strip()
        verdict = _VERDICT_WORDS.get(made.get("verdict"), made.get("verdict") or "")
        said.append(f"{name}: {verdict}" + (f" ({words[:90]})" if words else ""))
    said = list(dict.fromkeys(said))
    if said:
        lines += ["", f"DECIDED  {len(said)}"]
        lines += [f"  {t}" for t in said[:8]]
        if len(said) > 8:
            lines.append(f"  +{len(said) - 8} more")
    lines += [
        "",
        (
            f'FINAL ANSWER  checkPlan(plan="{plan_id}", report=true, '
            'parts=["final_answer"]) writes it from the plan'
        ),
    ]
    return "\n".join(lines)

