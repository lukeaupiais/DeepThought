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
- risks, each from a stated rule (see ``_risks``);
- waves: expand, migrate (sharded by component), contract, when an edit
  breaks users across a contract; else one change (see ``_waves``).

``format="markdown"`` renders the same report as a design-doc section.
"""

from __future__ import annotations

from fnmatch import fnmatch
import json
from pathlib import Path

from .blast_radius import _CONTRACT_KINDS, _rows
from .plan_check import BREAKING, check_plan
from .plan_session import _sessions, _start_uncovered, _status, open_plan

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


def _across(report):
    """The breaking edits whose users sit across a contract or a store: a
    contract edit, an edit whose re-test walk crosses a contract, or one
    with a must-change place reached over a cross-service relation."""
    out = set()
    places = report["scope_gap"]["items"] + report["covered"]["items"]
    for edit in report["edits"]:
        if edit["op"] not in BREAKING or edit.get("status") != "checked":
            continue
        if (
            edit["resolved"].get("kind") in _CONTRACT_KINDS
            or edit.get("retest", {}).get("crosses_contracts")
            or any(
                edit["id"] in s.get("needed_by", ()) and set(s["relations"]) & _ACROSS
                for s in places
            )
        ):
            out.add(edit["id"])
    return out


def _expanded(edit, status):
    """Whether the plan serves the old and the new side together before
    ``edit`` breaks the old: an ``add`` in the plan, or a ``replace`` whose
    replacement the snapshot already holds."""
    if any(e["op"] == "add" for e in status["plan"]["edits"]):
        return True
    if edit["op"] == "replace":
        found = next(
            (e.get("replacement") for e in status["edits"] if e["id"] == edit["id"]),
            None,
        )
        return bool(found) and found.get("status") != "new"
    return False


def _waves(report, status, by_component):
    """Order the edits into waves that each ship and deploy on their own.

    With no breaking edit across a contract, the plan is one change. Else,
    as in expand, migrate, contract: (1) additions, deprecations and
    behaviour changes that keep the old side working; (2) the edits that
    move users across the contract, one shard per component so each owner
    ships its own; (3) the breaking edits, with the edits that only serve
    their own side of the contract. Users across the contract that no edit
    moves yet are counted in wave 2's ``unplanned``."""
    ids = [e["id"] for e in report["edits"]]
    # An addition or a deprecation keeps the old side working: it always
    # goes first.
    first = {e["id"] for e in report["edits"] if e["op"] in ("add", "deprecate")}
    breaks = _across(report)
    if not breaks:
        return [
            {
                "wave": 1,
                "name": "one change",
                "edits": ids,
                "why": (
                    "no edit breaks users across a contract or a store: the "
                    "compiler and the tests check it as one change"
                ),
            }
        ]
    places = report["scope_gap"]["items"] + report["covered"]["items"]
    moves, own, unplanned = set(), set(), []
    for site in places:
        if not set(site.get("needed_by", ())) & breaks:
            continue
        crossing = bool(set(site["relations"]) & _ACROSS)
        if not site.get("covered_by"):
            if crossing:
                unplanned.append(site["name"])
            continue
        (moves if crossing else own).update(site["covered_by"])
    moves -= breaks | first
    own -= breaks | moves | first
    later = set(ids) - breaks - moves - own
    component_of = {
        ident: name for name, part in by_component.items() for ident in part["edits"]
    }
    shards = {}
    for ident in ids:
        if ident in moves:
            shards.setdefault(component_of.get(ident, "."), []).append(ident)
    waves = [
        {
            "name": "expand",
            "edits": [i for i in ids if i in later],
            "why": (
                "serve the new side next to the old; nothing breaks yet"
                if later
                else "the plan has no step that serves both sides: add one"
            ),
        },
        {
            "name": "migrate",
            "edits": [i for i in ids if i in moves],
            "shards": [
                {
                    "component": name,
                    "edits": edits,
                    **(
                        {"owners": by_component[name]["owners"]}
                        if by_component.get(name, {}).get("owners")
                        else {}
                    ),
                }
                for name, edits in shards.items()
            ],
            "unplanned": {"places": len(unplanned), "first": unplanned[:5]},
            "why": "move each user across the contract; each shard ships alone",
        },
        {
            "name": "contract",
            "edits": [i for i in ids if i in breaks | own],
            "why": "break the old side once no user is left on it",
        },
    ]
    return [{"wave": n, **wave} for n, wave in enumerate(waves, 1)]


def _risks(report, status, by_component):
    """Deterministic risks, each with the rule that found it."""
    risks = []
    breaks = _across(report)
    for edit in report["edits"]:
        if edit["id"] in breaks and not _expanded(edit, status):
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
    blind = report.get("not_fully_checked", ())
    if blind:
        risks.append(
            {
                "rule": "blind_spot",
                "edits": list(blind[:20]),
                "count": len(blind),
                "risk": (
                    f"{len(blind)} edit(s) have calls naming their declarations "
                    "that were not linked, or a walk was cut: the gap may be "
                    "larger than listed (see blind_spots)."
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
        from .plan_check import parse_plan

        title, edits = parse_plan(plan)
        opened = await open_plan(
            service, repo_url, snapshot_id=snapshot_id, title=title, edits=edits
        )
        temporary = session_id = opened["session_id"]
    try:
        status = _status(service, session_id)
        session = _sessions(service)[session_id]
        repo_url, snapshot_id = session["repo_url"], session["snapshot_id"]
        uncovered = [i["says"] for i in _start_uncovered(session)]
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

    gap = report["scope_gap"]
    out = {
        **({"title": report["title"]} if report.get("title") else {}),
        "scope": _SCOPE_WORDS.get(report["verdict"], report["verdict"]),
        "says": report["summary"],
        "edits": [e["line"] for e in status["edits"]],
        # What the title names that no edit covers: the review an agent ends
        # with is its last chance to see a whole contract or library it
        # never decided on.
        **({"title_also_names": uncovered} if uncovered else {}),
        # Every place the edits force, one line each by component, and the
        # same as lines to paste: the review an agent ends with holds the
        # whole plan in the words it reports.
        "places": _cut(status["open"], max_items),
        "paste": status["paste"],
        "complete": status["complete"],
        "coverage": status["coverage"],
        "layers": status["layers"],
        "scope_gap": {
            "places": gap["places"],
            "by_evidence": gap.get("by_evidence", {}),
        },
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
        "waves": _waves(report, status, by_component),
        "next": status["next"],
    }
    out = json.loads(json.dumps(out))
    if format == "markdown":
        return {"markdown": _markdown(out, status, max_items)}
    return out


def _cut(open_places, cap):
    """The open places by component, each group at most ``cap`` lines and
    then the call for the rest (``paste`` keeps every one by file)."""
    out = dict(open_places)
    groups = []
    for group in open_places.get("by_component", []):
        group = dict(group)
        if len(group["places"]) > cap:
            rest = len(group["places"]) - cap
            group["places"] = group["places"][:cap] + [
                f"and {rest} more in {group['component']}: every one is in "
                f'paste, or getPlan(session_id, group="{group["component"]}")'
            ]
        groups.append(group)
    if "by_component" in out:
        out["by_component"] = groups
    return out


# The verdict in words an agent reports: places a plan's edits force are
# part of the plan, so "gaps" would read as an unfinished answer.
_SCOPE_WORDS = {
    "gaps": "every place the plan changes is listed below",
    "no_known_gaps": "every place the plan changes is one of its edits",
    "not_fully_checked": "some calls were not linked; read completeness",
    "invalid_plan": "some edits name nothing in this snapshot",
}


def _markdown(review, status, cap):
    lines = [f"# Plan review: {review.get('title') or 'untitled plan'}", ""]
    lines += [
        f"**Scope:** {review['scope']}. {review['says']}",
        "",
    ]
    lines += ["## Edits", ""]
    lines += [f"- {e['line']}" for e in status["edits"]]
    if review.get("title_also_names"):
        lines += ["", "## Named by the title, covered by no edit", ""]
        lines += [f"- {item}" for item in review["title_also_names"]]
    lines += ["", "## Coverage by layer", ""]
    for layer in ("services_and_contracts", "components", "edits"):
        part = review["layers"][layer]
        lines.append(
            f"- {layer.replace('_', ' ')}: {part['edits']} edit(s), "
            f"{part['open_places']} more place(s) to change"
        )
    groups = status["open"].get("by_component", [])
    if status.get("paste"):
        # Every place in the plan, one line per file, first: what the edits
        # name, what they force, open or covered, and what to re-test.
        lines += [
            "",
            "## Every place in the plan, one line per file",
            "",
            status["paste"],
        ]
    lines += [
        "",
        "## Places the edits force to change",
        "",
        "Each belongs in the plan: name every one, as listed.",
        "",
    ]
    # Every hand-written place, one line each, by component; generated
    # files to regenerate apart.
    for group in groups:
        lines += [f"### {group['component']}: {group['says']}", ""]
        lines += [f"- {line}" for line in group["places"][:cap]]
        if len(group["places"]) > cap:
            lines.append(
                f"- and {len(group['places']) - cap} more in {group['component']}: "
                f'getPlan(session_id, group="{group["component"]}")'
            )
        lines.append("")
    made = status["open"].get("generated")
    if made:
        lines += [f"Generated: {made['says']}.", ""]
        lines += [f"- {path}" for path in made["files"]]
        lines.append("")
    tests = status["open"].get("tests")
    if tests:
        lines += [f"Tests: {tests['says']}.", ""]
        lines += [f"- {path}" for path in tests["files"]]
        lines.append("")
    if not groups and not made and not tests:
        lines += ["- none found over the stored links", ""]
    lines += [f"{status['complete']}", ""]
    lines += ["## Risks", ""]
    lines += [f"- {r['risk']}" for r in review["risks"]] or ["- none found"]
    lines += ["", "## By component", ""]
    for name, part in review["by_component"].items():
        owners = f", owners {', '.join(part['owners'])}" if part.get("owners") else ""
        lines.append(
            f"- {name}: edits {', '.join(part['edits']) or 'none'}, "
            f"{part['open_places']} open place(s){owners}"
        )
    lines += ["", "## Waves", ""]
    for wave in review["waves"]:
        lines.append(
            f"{wave['wave']}. {wave['name']}: {', '.join(wave['edits']) or 'none'}"
            f" ({wave['why']})"
        )
        for shard in wave.get("shards", ()):
            owners = (
                f", owners {', '.join(shard['owners'])}" if shard.get("owners") else ""
            )
            lines.append(
                f"   - {shard['component']}: {', '.join(shard['edits'])}{owners}"
            )
        if wave.get("unplanned", {}).get("places"):
            lines.append(
                f"   - not yet moved: {wave['unplanned']['places']} user(s), first "
                + ", ".join(wave["unplanned"]["first"])
            )
    lines += ["", f"Owners: {review['owners']}.", ""]
    return "\n".join(lines)
