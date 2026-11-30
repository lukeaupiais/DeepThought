"""A review of a whole plan, for a person or an agent reviewing it.

``review_plan`` takes a plan session (or a plan file and a snapshot) and
answers in one report:

- the verdict and summary of ``check_plan`` over the whole plan;
- coverage per layer (contracts and services, components, declarations):
  each layer's edits, the forced places its edits leave open and its blind
  edits;
- the scope gap, strongest evidence first;
- blind spots: edits whose changed declarations are named by calls no rule
  linked, with the names;
- the re-test scope of each edit (dependents, files, entry points by role);
- the plan by component: each package the plan or its gap touches, its
  edits, its open places and, with a workspace, its owners from CODEOWNERS;
- risks, each from a stated rule (see ``_risks``).

``format="markdown"`` renders the same report as a design-doc section.
"""

from __future__ import annotations

from fnmatch import fnmatch
import json
from pathlib import Path

from .blast_radius import _CONTRACT_KINDS, _rows
from .plan_check import BREAKING, check_plan
from .plan_session import _sessions, open_plan, plan_status

# Relations by which a dependent reaches code across a contract or a store.
_ACROSS = {
    "REQUESTS",
    "CONSUMES",
    "READS",
    "READS_COLUMN",
    "REFERENCES_TABLE",
    "CARRIES",
}
_WEAK = {"pattern_matched", "name_matched"}

_COMPONENTS = (
    "UNWIND $paths AS path "
    "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: path})"
    "-[:PART_OF]->(c:Component {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE c.kind IN $kinds "
    "WITH path, c ORDER BY size(coalesce(c.root, '')) DESC "
    "WITH path, collect(c)[0] AS c "
    "RETURN path, c.qualified_name AS component, "
    "coalesce(c.display_name, c.name, c.qualified_name) AS name"
)


def _codeowners(workspace):
    """(pattern, owners) rules of the workspace's CODEOWNERS, in file order."""
    if workspace is None:
        return None
    for place in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
        path = Path(workspace) / place
        if path.is_file():
            rules = []
            for line in path.read_text(errors="replace").splitlines():
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                pattern, *owners = line.split()
                rules.append((pattern, owners))
            return rules
    return []


def _owners(rules, path):
    """The owners of ``path``: the last matching rule wins, as on GitHub. A
    pattern with a slash (other than a trailing one) is anchored at the root
    and matches the path or a directory above it; one without matches any
    file or directory name on the path."""
    parts = path.split("/")
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    found = []
    for pattern, owners in rules:
        body = pattern.strip("/")
        if body in ("*", "**"):
            hit = True
        elif "/" in body or pattern.startswith("/"):
            hit = any(fnmatch(prefix, body) for prefix in prefixes)
        else:
            hit = any(fnmatch(part, body) for part in parts)
        if hit:
            found = owners
    return found


def _risks(report, status, by_component):
    """Deterministic risks, each with the rule that found it."""
    risks = []
    has_add = any(e["op"] == "add" for e in status["plan"]["edits"])
    for edit in report["edits"]:
        if edit["op"] not in BREAKING or edit.get("status") != "checked":
            continue
        crosses = edit.get("retest", {}).get("crosses_contracts") or (
            [edit["resolved"]["qualified_name"]]
            if edit["resolved"].get("kind") in _CONTRACT_KINDS
            else []
        )
        across = [
            s
            for s in report["scope_gap"]["items"] + report["covered"]["items"]
            if edit["id"] in s.get("needed_by", ()) and set(s["relations"]) & _ACROSS
        ]
        if (crosses or across) and not has_add:
            risks.append(
                {
                    "rule": "no_expand_step",
                    "edit": edit["id"],
                    "risk": (
                        f"{edit['op']} of {edit['resolved']['name']} breaks users "
                        "across a contract and the plan adds nothing to serve "
                        "both versions: clients deployed apart break until "
                        "they ship. Expand first, migrate the clients, then "
                        "contract."
                    ),
                }
            )
    weak = [s for s in report["scope_gap"]["items"] if s["evidence_type"] in _WEAK]
    if weak:
        risks.append(
            {
                "rule": "weak_evidence",
                "risk": (
                    f"{len(weak)} gap place(s) rest on name or pattern "
                    "matches, not resolved links: confirm them in the code."
                ),
                "places": [s["name"] for s in weak[:10]],
            }
        )
    for ident in report.get("not_fully_checked", ()):
        risks.append(
            {
                "rule": "blind_spot",
                "edit": ident,
                "risk": (
                    "calls naming this edit's declarations were not linked or "
                    "a walk was cut: the gap may be larger than listed."
                ),
            }
        )
    for name, part in by_component.items():
        if part["open_places"] and not part["edits"]:
            risks.append(
                {
                    "rule": "component_without_edits",
                    "component": name,
                    "risk": (
                        f"{part['open_places']} forced place(s) in {name} and "
                        "no edit there"
                        + (
                            f": its owners ({', '.join(part['owners'])}) are "
                            "not in the plan."
                            if part.get("owners")
                            else "."
                        )
                    ),
                }
            )
    return risks


async def review_plan(
    service,
    *,
    session_id=None,
    plan=None,
    repo_url=None,
    snapshot_id=None,
    max_items=50,
    format="json",
    timeout=30,
):
    """Review a plan session, or ``plan`` on ``repo_url`` at ``snapshot_id``."""
    temporary = None
    if session_id is None:
        if plan is None or repo_url is None or snapshot_id is None:
            raise ValueError(
                "review a plan session, or a plan with its repository and snapshot"
            )
        opened = await open_plan(service, repo_url, snapshot_id=snapshot_id)
        temporary = session_id = opened["session_id"]
        from .plan_check import parse_plan
        from .plan_session import add_edit

        title, edits = parse_plan(plan)
        _sessions(service)[session_id]["title"] = title
        for edit in edits:
            await add_edit(service, session_id, edit)
    try:
        status = plan_status(service, session_id, max_items=max_items)
        session = _sessions(service)[session_id]
        repo_url, snapshot_id = session["repo_url"], session["snapshot_id"]
    finally:
        if temporary:
            _sessions(service).pop(temporary, None)
    if not status["plan"]["edits"]:
        raise ValueError("the plan has no edits that name something in the snapshot")
    report = await check_plan(
        service, status["plan"], repo_url, snapshot_id=snapshot_id, max_sites=max_items
    )

    paths = sorted(
        {
            e["resolved"].get("file")
            for e in status["edits"]
            if e["resolved"].get("file")
        }
        | {s["file"] for s in report["scope_gap"]["items"] if s.get("file")}
    )
    from .components import PACKAGE_KINDS

    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as neo:
        tx = await neo.begin_transaction(timeout=timeout)
        try:
            rows = await _rows(
                tx,
                _COMPONENTS,
                paths=paths,
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                kinds=sorted(PACKAGE_KINDS),
            )
        finally:
            await tx.rollback()
    component_of = {row["path"]: row["name"] or row["component"] for row in rows}
    rules = _codeowners(service.workspace)
    by_component = {}

    def part(path):
        name = component_of.get(path) or (path.split("/")[0] if "/" in path else ".")
        entry = by_component.setdefault(
            name, {"edits": [], "open_places": 0, "files": set()}
        )
        entry["files"].add(path)
        return entry

    for edit in status["edits"]:
        if edit["resolved"].get("file"):
            part(edit["resolved"]["file"])["edits"].append(edit["id"])
    for site in report["scope_gap"]["items"]:
        if site.get("file"):
            part(site["file"])["open_places"] += 1
    for entry in by_component.values():
        files = sorted(entry.pop("files"))
        if rules is not None:
            entry["owners"] = sorted({o for f in files for o in _owners(rules, f)})
        entry["files"] = len(files)

    out = {
        "verdict": report["verdict"],
        "summary": report["summary"],
        **({"title": report["title"]} if report.get("title") else {}),
        "coverage": status["coverage"],
        "layers": status["layers"],
        "scope_gap": report["scope_gap"],
        "first_unplanned_break": report["first_unplanned_break"],
        "blind_spots": [
            {
                "edit": e["id"],
                "unlinked_calls_by_name": e["completeness"].get(
                    "unresolved_by_name", {}
                ),
                "ambiguous_calls": e["completeness"].get(
                    "ambiguous_calls_naming_these", 0
                ),
                "walk": e["completeness"].get("walk"),
            }
            for e in report["edits"]
            if e["id"] in report.get("not_fully_checked", ())
        ],
        "retest": {e["id"]: e["retest"] for e in report["edits"] if e.get("retest")},
        "by_component": by_component,
        "owners": (
            "read from CODEOWNERS"
            if rules
            else "no CODEOWNERS file in the workspace"
            if rules == []
            else "no workspace configured: owners not read"
        ),
        "risks": _risks(report, status, by_component),
        "waves": "not planned yet: intent ops and waves come with replace_contract",
        "next": status["next"],
    }
    out = json.loads(json.dumps(out))
    if format == "markdown":
        return {"markdown": _markdown(out, status)}
    return out


def _markdown(review, status):
    lines = [f"# Plan review: {review.get('title') or 'untitled plan'}", ""]
    lines += [f"**Verdict:** {review['verdict']}. {review['summary']}", ""]
    lines += ["## Edits", ""]
    for e in status["edits"]:
        lines.append(
            f"- `{e['id']}` {e['op']} {e['resolved'].get('name') or e['target']}"
            f" ({e['layer']})"
        )
    lines += ["", "## Coverage by layer", ""]
    for layer in ("services_and_contracts", "components", "edits"):
        part = review["layers"][layer]
        lines.append(
            f"- {layer.replace('_', ' ')}: {part['edits']} edit(s), "
            f"{part['open_places']} open place(s)"
        )
    lines += ["", "## Scope gap", ""]
    for s in review["scope_gap"]["items"]:
        where = s["file"] + (f":{s['lines'][0]}" if s.get("lines") else "")
        lines.append(
            f"- {s['name']} ({where}), {', '.join(s['relations'])}, "
            f"{s['evidence_type']}, needed by {', '.join(s['needed_by'])}"
        )
    if not review["scope_gap"]["items"]:
        lines.append("- none found over the stored links")
    lines += ["", "## Risks", ""]
    lines += [f"- {r['risk']} ({r['rule']})" for r in review["risks"]] or [
        "- none found"
    ]
    lines += ["", "## By component", ""]
    for name, part in review["by_component"].items():
        owners = f", owners {', '.join(part['owners'])}" if part.get("owners") else ""
        lines.append(
            f"- {name}: edits {', '.join(part['edits']) or 'none'}, "
            f"{part['open_places']} open place(s){owners}"
        )
    lines += ["", f"Owners: {review['owners']}. Waves: {review['waves']}.", ""]
    return "\n".join(lines)
