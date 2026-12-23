"""Plans in the viewer: what a plan changes and misses, drawn on the map.

A plan is the same JSON document ``check-plan`` reads (see
``plan_check.parse_plan``). The viewer reads plans from one directory the
person names when starting it, never from a request body, and checks each
against the snapshot in view. The check is ``plan_check.check_plan``; this
module only turns its answer into places a view can draw:

- ``edit``: the declaration, file or contract an edit resolved to;
- ``gap``: a place that must change with a breaking edit and no edit covers;
- ``covered``: a place that must change and another edit covers.

A plan with a unified diff beside it (``NAME.diff`` or ``NAME.patch``, the
change made from the snapshot in view) is drawn as a **review**: the plan is
what the author said the change would touch, and ``plan_gate.gate_plan``
compares it with what the diff did and what the graph says must change:

- ``done``: a planned edit the diff carries out, or a place that must
  change with an edit, which the diff changes too;
- ``missing``: a planned edit the diff leaves out, or a place that must
  change with an edit the diff carried out, which the diff leaves as it was;
- ``unplanned``: a declaration or file the diff changes that no edit names
  and no edit makes change.

The words are the plan vocabulary's (docs/plan-vocabulary.md).

Every view counts these on the box each place is drawn in, by the same rule
it uses for links, so a plan reads the same at every level.

Plans kept in the graph (``plan_loop``: refined in rounds, every change a
commit) are read too, named ``graph:PLAN_ID``. Nothing is written: the
viewer reads the plan's commits, replays its steps in memory and draws each
place the plan reaches with the decision in force for it:

- ``change``: the place needs its own work (a step's own target, or
  decided so);
- ``covered``: a step already handles it;
- ``open``: the plan reaches it and nothing has been decided yet.
"""

import json
from pathlib import Path

# Places listed per kind; the totals are always given.
PLAN_PLACES = 500
ROLES = ("edit", "gap", "covered")
GRAPH_ROLES = ("change", "covered", "open")
GRAPH_PREFIX = "graph:"
REVIEW_ROLES = ("done", "missing", "unplanned")
DIFF_SUFFIXES = (".diff", ".patch")


def _diff_path(directory, name):
    for suffix in DIFF_SUFFIXES:
        path = Path(directory) / f"{name}{suffix}"
        if path.is_file():
            return path
    return None


def plan_files(directory):
    """The plans in ``directory``: each ``*.json`` file directly in it."""
    if directory is None:
        return []
    found = []
    for path in sorted(Path(directory).glob("*.json")):
        if not path.is_file():
            continue
        entry = {
            "name": path.stem,
            "title": None,
            "edits": None,
            "error": None,
            "review": _diff_path(directory, path.stem) is not None,
        }
        try:
            plan = json.loads(path.read_text())
            if isinstance(plan, list):
                plan = {"edits": plan}
            entry["title"] = plan.get("title") if isinstance(plan, dict) else None
            edits = plan.get("edits") if isinstance(plan, dict) else None
            entry["edits"] = len(edits) if isinstance(edits, list) else None
        except (OSError, ValueError) as error:
            entry["error"] = str(error)
        found.append(entry)
    return found


def read_plan(directory, name):
    """The text of plan ``name`` from ``directory``: only a file listed by
    ``plan_files``, so a request can never name another path."""
    if directory is None:
        raise ValueError(
            "no plans directory was given (deepthought-graph view --plans DIR)"
        )
    if not isinstance(name, str) or name not in {
        p["name"] for p in plan_files(directory)
    }:
        raise ValueError("no such plan")
    return (Path(directory) / f"{name}.json").read_text()


def read_diff(directory, name):
    """The diff beside plan ``name``, or None when the plan has none."""
    read_plan(directory, name)
    path = _diff_path(directory, name)
    return path.read_text() if path else None


def _endpoint(item, line):
    return {
        "id": item.get("qualified_name"),
        "file": item.get("file"),
        "name": item.get("name"),
        "line": line,
        "is_file": item.get("kind") in ("File", "file"),
    }


def plan_places(report):
    """The places a checked plan names, each with its role and an endpoint
    the views can place like a link's end."""
    places = []

    def add(role, item, edits):
        line = (
            (item.get("lines") or [None])[0]
            or item.get("line")
            or item.get("declared_at")
        )
        places.append(
            {
                "role": role,
                "name": item.get("name"),
                "kind": item.get("kind"),
                "file": item.get("file"),
                "line": line,
                "edits": edits,
                "evidence_type": item.get("evidence_type"),
                "endpoint": _endpoint(item, line),
            }
        )

    for edit in report.get("edits", []):
        if edit.get("resolved"):
            add("edit", edit["resolved"], [edit["id"]])
    for item in report.get("scope_gap", {}).get("items", []):
        add("gap", item, item.get("needed_by", []))
    for item in report.get("covered", {}).get("items", []):
        add("covered", item, item.get("covered_by", []))
    return places


def review_places(checked, review):
    """The places a review names: planned edits done or missing (placed
    where the plan check resolved them), other changes (done when an edit
    made them necessary, unplanned otherwise), and places that must change
    with a done edit and were left as they were (missing)."""
    resolved = {e["id"]: e.get("resolved") for e in checked.get("edits", [])}
    places = []

    def add(role, item, edits, line):
        places.append(
            {
                "role": role,
                "name": item.get("name"),
                "kind": item.get("kind"),
                "file": item.get("file"),
                "line": line,
                "edits": edits,
                "evidence_type": item.get("evidence_type"),
                "endpoint": _endpoint(item, line),
            }
        )

    for edit in review.get("edits", []):
        item = resolved.get(edit["id"])
        if item and edit.get("status") in ("done", "not_done", "missing"):
            role = "done" if edit["status"] == "done" else "missing"
            add(role, item, [edit["id"]], item.get("line"))
    for item in review.get("done_not_planned", {}).get("items", []):
        role = "done" if item.get("in_plan_scope") else "unplanned"
        add(role, item, [], (item.get("changed_lines") or [None])[0])
    for item in review.get("users_left_unchanged", {}).get("items", []):
        line = (item.get("lines") or [None])[0] or item.get("declared_at")
        add("missing", item, item.get("needed_by", []), line)
    return places


def plan_summary(name, report, review=None):
    """What a view says about the plan drawn on it."""
    return {
        "name": name,
        "title": report.get("title"),
        "verdict": report.get("verdict"),
        "summary": report.get("summary"),
        "places": {
            "edit": sum(1 for e in report.get("edits", []) if e.get("resolved")),
            "gap": report.get("scope_gap", {}).get("places", 0),
            "covered": report.get("covered", {}).get("places", 0),
        },
        "complete": not report.get("scope_gap", {}).get("truncated")
        and not report.get("covered", {}).get("truncated"),
    } | ({} if review is None else {"review": review_summary(review)})


def review_summary(review):
    """What a view says about a reviewed change."""
    edits = review.get("edits", [])
    unplanned = review.get("done_not_planned", {}).get("items", [])
    return {
        "verdict": review.get("verdict"),
        "summary": review.get("summary"),
        "places": {
            "done": sum(1 for e in edits if e.get("status") == "done")
            + sum(1 for i in unplanned if i.get("in_plan_scope")),
            "missing": review.get("planned_not_done", {}).get("count", 0)
            + review.get("users_left_unchanged", {}).get("count", 0),
            "unplanned": sum(1 for i in unplanned if not i.get("in_plan_scope")),
        },
        "complete": not any(
            review.get(key, {}).get("truncated")
            for key in ("done_not_planned", "users_left_unchanged")
        ),
    }


def graph_plan_id(name):
    """The plan id a ``graph:PLAN_ID`` name stands for, or None."""
    if isinstance(name, str) and name.startswith(GRAPH_PREFIX):
        plan_id = name[len(GRAPH_PREFIX) :]
        if plan_id:
            return plan_id
    return None


def graph_plan_entry(row):
    """A plan kept in the graph, as the plan list shows it: the accepted
    ``main`` branch when a person merged one, else the agent's ``draft``."""
    branches = {b["branch"]: b for b in row.get("branches") or [] if b.get("branch")}
    branch = "main" if "main" in branches else "draft"
    head = branches.get(branch) or {}
    return {
        "name": GRAPH_PREFIX + row["plan_id"],
        "title": row.get("title"),
        "edits": None,
        "error": None if head else "the plan has no commits",
        "review": False,
        "source": "graph",
        "branch": branch,
        "head": head.get("head"),
        "commits": head.get("seq"),
        "snapshot": row.get("snapshot"),
    }


def graph_plan_places(export):
    """Each place a graph plan reaches, drawn with its decision."""
    places = []
    for place in export.get("places", []):
        # Open is what the plan's own report lists as open; a place the agent
        # said something about, or one only to re-test, is settled.
        role = "covered"
        if place.get("verdict") == "change":
            role = "change"
        elif place.get("open"):
            role = "open"
        places.append(
            {
                "role": role,
                "name": place.get("name"),
                "kind": place.get("kind"),
                "file": place.get("file"),
                "line": place.get("line"),
                "edits": place.get("steps") or [],
                "reason": place.get("reason") or "",
                "evidence_type": None,
                "endpoint": {
                    "id": None,
                    "file": place.get("file"),
                    "name": place.get("name"),
                    "line": place.get("line"),
                    "is_file": place.get("name") is None and place.get("line") is None,
                },
            }
        )
    return places


def graph_plan_summary(name, export, places, snapshot_id):
    """What a view says about a graph plan drawn on it."""
    counts = {role: 0 for role in GRAPH_ROLES}
    for place in places:
        counts[place["role"]] += 1
    return {
        "name": name,
        "title": export.get("intent"),
        "source": "graph",
        "branch": export.get("branch"),
        "steps": len(export.get("steps") or []),
        "verdict": None,
        "summary": None,
        "places": counts,
        "complete": True,
        # A plan is pinned to the snapshot it was made on; drawn on another
        # one, places that moved may land in other boxes.
        "other_snapshot": export.get("snapshot") != snapshot_id,
    }


# What a plan's proposed code does to the code that is there, drawn on the
# box holding it: a new node, a node taken away, a node changed in place.
PLANNED_ROLES = ("added", "removed", "changed")


def _overlay_end(node, file):
    node = node or {}
    return {
        "id": node.get("qualified_name"),
        "file": file,
        "name": node.get("name"),
        "line": node.get("line"),
        "is_file": not node.get("qualified_name"),
    }


def overlay_places(overlay):
    """The proposed code of a graph plan (``plan_overlay.entries``, each with
    an ``anchor`` file: where the code it is about lives, or for new code the
    file or folder it goes in) as places drawn on the boxes holding them, and
    the proposed links as lines between those boxes.

    Every move reads the same way at any level: ``add`` puts new code where
    it goes, ``remove`` takes code away, ``modify`` changes it in place,
    ``replace`` takes one node away and puts another in its place (new, or
    code that is there already), ``link``/``unlink`` add or take away a link.
    """
    places, lines = [], []
    by_name = {e.get("name"): e for e in overlay if e.get("op") == "add"}

    def new_part(entry):
        # New code with nowhere in the snapshot to go yet (a folder or
        # package that does not exist): a part of its own, named by where
        # it goes, else by its name.
        where = (entry.get("target") or "").rstrip("/").split("/")[-1]
        return where or entry.get("name") or "new"

    for entry in overlay:
        op, file, node = entry.get("op"), entry.get("anchor"), entry.get("node")
        name = (node or {}).get("name") or entry.get("name") or entry.get("target")
        roles = {
            "add": ["added"],
            "remove": ["removed"],
            "modify": ["changed"],
            "replace": ["removed"] + (["added"] if entry.get("to_is_new") else []),
        }.get(op, [])
        if file:
            for role in roles:
                places.append(
                    {
                        "role": role,
                        "step": entry.get("step"),
                        "file": file,
                        # The existing code it is about, so a tap opens it.
                        "line": (node or {}).get("line")
                        if op != "add" and node and node.get("file") == file
                        else None,
                        "name": name,
                        "reason": entry.get("note") or None,
                        "endpoint": _overlay_end(node if op != "add" else None, file),
                    }
                )
        elif op == "add":
            places.append(
                {
                    "role": "added",
                    "step": entry.get("step"),
                    "file": None,
                    "name": name,
                    "new_part": new_part(entry),
                    "endpoint": {"file": None, "new_part": new_part(entry)},
                }
            )
        for link in entry.get("links") or ():
            resolved = link.get("resolved")
            to_part = None
            if resolved == "proposed":
                new = by_name.get(link.get("to")) or {}
                to_file, to_node = new.get("anchor"), None
                if not to_file and new:
                    to_part = new_part(new)
            elif isinstance(resolved, dict):
                to_file, to_node = resolved.get("file"), resolved
            else:
                to_file, to_node = None, None
            from_part = new_part(entry) if op == "add" and not file else None
            if not (file or from_part) or not (to_file or to_part):
                continue
            lines.append(
                {
                    "step": entry.get("step"),
                    "type": link.get("type"),
                    "removes": op == "unlink",
                    "new_from": op == "add",
                    "new_to": resolved == "proposed",
                    "from": _overlay_end(node if op != "add" else None, file)
                    | ({"new_part": from_part} if from_part else {}),
                    "to": _overlay_end(to_node, to_file)
                    | ({"new_part": to_part} if to_part else {}),
                }
            )
    return places, lines


def one_change_each(places, planned):
    """Decision places and proposed code as one list, counting each piece
    of code once: a decision that a place must change and a proposed edit
    of that same code are one change (the proposed edit says more)."""

    def tail(name):
        return (name or "").replace("/", ".").split(".")[-1]

    edited = set()
    for p in planned:
        if p.get("role") in ("changed", "removed") and p.get("file"):
            if p.get("line"):
                edited.add((p["file"], p["line"]))
            edited.add((p["file"], tail(p.get("name"))))
    kept = [
        p
        for p in places
        if not (
            p.get("role") == "change"
            and p.get("file")
            and (
                (p["file"], p.get("line")) in edited
                or (p["file"], tail(p.get("name"))) in edited
            )
        )
    ]
    return kept + list(planned)


# A picture reads like a diff: what the plan removes, adds and changes
# first; decisions still to make after.
NOTE_ORDER = (
    "removed",
    "added",
    "changed",
    "change",
    "open",
    "covered",
)
NOTES_PER_BOX = 6
# Within one decision, a place a step names comes before one it reaches.
REACH_ORDER = ("step", "forced", "member", "retest")


def plan_notes(placed):
    """What a plan says on each drawn box, most pressing first: ``placed``
    pairs a box id with a place (a decision, or proposed code). Each note
    keeps the place's decision, its short name, its reason and where its
    code is, so a tap opens it."""
    notes = {}
    for box, place in placed:
        if not box or place["role"] == "decision":
            continue
        name = place.get("name") or ""
        notes.setdefault(box, []).append(
            {
                "role": place["role"],
                "name": name.replace("/", ".").split(".")[-1] or name or None,
                "reason": place.get("reason") or None,
                "file": place.get("file"),
                "line": place.get("line"),
                "reach": place.get("kind"),
            }
        )
    rank = {role: i for i, role in enumerate(NOTE_ORDER)}
    reach = {kind: i for i, kind in enumerate(REACH_ORDER)}

    from deepthought.core.source_roles import source_roles

    def order(n):
        # Code that runs comes before tests, examples and generated code
        # (the same source roles every answer uses).
        side = bool(source_roles(n["file"] or "")) if n["file"] else False
        return (
            rank.get(n["role"], len(rank)),
            side,
            reach.get(n.pop("reach", None), len(reach)),
            n["name"] or "",
        )

    out = {}
    for box, items in sorted(notes.items()):
        keyed = sorted(((order(n), n) for n in items), key=lambda x: x[0])
        out[box] = {
            "total": len(items),
            "notes": _mixed([n for _, n in keyed], NOTES_PER_BOX),
        }
    return out


def _mixed(notes, limit):
    """Up to ``limit`` notes taking turns across kinds (removed, added,
    changed, ...), each kind in its own order, so one kind cannot fill
    the list."""
    by_role = {}
    for n in notes:
        by_role.setdefault(n["role"], []).append(n)
    out = []
    while len(out) < limit and any(by_role.values()):
        for role in list(by_role):
            if by_role[role] and len(out) < limit:
                out.append(by_role[role].pop(0))
    return out


def _layer_role(node):
    """How a plan layer's node reads on a picture: new, deleted, changed
    (a step writes the change) or to change (decided, not written yet).
    A place the plan only says a step covers is not drawn."""
    role = node.get("role")
    if role == "added":
        return "added"
    if role == "deleted":
        return "removed"
    if role != "changed":
        return None
    if node.get("change") or not node.get("verdict"):
        return "changed"
    return "change" if node["verdict"] == "change" else None


def layer_places(diff):
    """A plan layer's diff (``layers.layer_diff``) as the places and lines
    the pictures draw, in the shape ``overlay_places`` gives: each changed,
    deleted or new node on its own file (a new node with no file is a part
    of its own), and each link the layer adds or deletes as a planned line
    between the files of its ends. Each Decision document is a place too
    (role ``decision``), once per piece of code it is about. Returns
    (places, lines)."""
    nodes = {n["key"]: n for n in diff.get("nodes") or ()}

    def end(node, key):
        node = node or {}
        return {
            "id": key,
            "file": node.get("file"),
            "name": node.get("name"),
            "line": node.get("line"),
            "is_file": False,
        }

    places = []
    for key, n in nodes.items():
        role = _layer_role(n)
        if role is None:
            continue
        place = {
            "role": role,
            "step": None,
            "file": n.get("file"),
            "line": n.get("line") if role != "added" else None,
            "name": n.get("name") or key,
            "reason": n.get("reason") or None,
            "endpoint": end(n, key),
        }
        if not n.get("file"):
            if role != "added":
                continue
            place["new_part"] = n.get("name") or key
            place["endpoint"] = {"file": None, "new_part": place["new_part"]}
        places.append(place)
    lines = []
    for link in diff.get("links") or ():
        a, b = nodes.get(link.get("from_key")), nodes.get(link.get("to_key"))
        if not (a and a.get("file")) or not (b and b.get("file")):
            continue
        lines.append(
            {
                "step": None,
                "type": link.get("type"),
                "removes": link.get("role") == "deleted",
                "new_from": (a or {}).get("role") == "added",
                "new_to": (b or {}).get("role") == "added",
                "from": end(a, link["from_key"]),
                "to": end(b, link["to_key"]),
            }
        )
    for d in diff.get("decisions") or ():
        for key in d.get("about") or ():
            n = nodes.get(key) or {}
            if not n.get("file"):
                continue
            places.append(
                {
                    "role": "decision",
                    "decision": d.get("id"),
                    "title": d.get("title"),
                    "status": d.get("status"),
                    "text": d.get("markdown"),
                    "file": n["file"],
                    "line": n.get("line"),
                    "name": n.get("name") or key,
                    "endpoint": end(n, key),
                }
            )
    return places, lines


def plan_decisions(placed):
    """The plan's decisions on a picture: each Decision once, with its
    title, its status and the drawn boxes holding the code it is about."""
    out = {}
    for box, place in placed:
        if place["role"] != "decision" or not box:
            continue
        d = out.setdefault(
            place["decision"],
            {
                "id": place["decision"],
                "title": place.get("title"),
                "status": place.get("status"),
                "text": place.get("text"),
                "about": [],
            },
        )
        if box not in d["about"]:
            d["about"].append(box)
    return sorted(out.values(), key=lambda d: (d["status"] != "open", d["title"] or ""))


def new_part_id(name):
    return f"planned:{name}"


def planned_boxes(places, lines):
    """The parts a plan adds that the snapshot has nowhere to draw yet."""
    names = {p["new_part"] for p in places if p.get("new_part")} | {
        end["new_part"]
        for line in lines
        for end in (line["from"], line["to"])
        if end.get("new_part")
    }
    return [{"id": new_part_id(n), "name": n} for n in sorted(names)]
