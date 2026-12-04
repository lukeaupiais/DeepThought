"""Plans in the viewer: what a plan changes and misses, drawn on the map.

A plan is the same JSON document ``check-plan`` reads (see
``plan_check.parse_plan``). The viewer reads plans from one directory the
person names when starting it, never from a request body, and checks each
against the snapshot in view. The check is ``plan_check.check_plan``; this
module only turns its answer into places a view can draw:

- ``edit``: the declaration, file or contract an edit resolved to;
- ``gap``: a place that must change with a breaking edit and no edit covers;
- ``covered``: a place that must change and another edit covers.

Every view counts these on the box each place is drawn in, by the same rule
it uses for links, so a plan reads the same at every level.
"""

import json
from pathlib import Path

# Places listed per kind; the totals are always given.
PLAN_PLACES = 500
ROLES = ("edit", "gap", "covered")


def plan_files(directory):
    """The plans in ``directory``: each ``*.json`` file directly in it."""
    if directory is None:
        return []
    found = []
    for path in sorted(Path(directory).glob("*.json")):
        if not path.is_file():
            continue
        entry = {"name": path.stem, "title": None, "edits": None, "error": None}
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
                "endpoint": {
                    "id": item.get("qualified_name"),
                    "file": item.get("file"),
                    "name": item.get("name"),
                    "line": line,
                    "is_file": item.get("kind") == "File",
                },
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


def plan_summary(name, report):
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
    }
