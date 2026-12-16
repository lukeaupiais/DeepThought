"""Check an implementation against the plan it was meant to carry out.

The plan is checked against the snapshot the implementation starts from
(``plan_check``), and the implementation is a unified diff against that same
source. Each changed line is mapped to the innermost declaration of the
snapshot that holds it (an insertion only when the declaration holds both
lines around it), or to its file for top-level code. Then:

- **planned, not done**: an edit whose target the diff does not touch (for a
  contract, none of the providers that serve it);
- **done, not planned**: a changed declaration or file that no edit of the
  plan changes, marked ``in_plan_scope`` when the plan check had listed it
  as a place that must change;
- **users left unchanged**: a place that must change with a breaking edit
  that was carried out, but that the diff leaves as it was.

``add`` edits and files the diff creates are listed, not matched: nothing in
the snapshot names them yet. Changed files the snapshot did not analyze are
listed too, and keep the verdict from reading as a match. With a workspace,
``check_edit`` also runs the language checkers on the diff, so compiler
breaks join the report, and so do breaking changes to .proto files and
OpenAPI documents (``contract_checks``: buf breaking, oasdiff breaking),
each matched with the edit that plans it. The verdict is ``matches_plan``, ``diverges``,
``not_fully_checked`` or ``invalid_plan``.
"""

from __future__ import annotations

import asyncio
import json

from .query.blast_radius import _CONTRACT_KINDS, _rows
from .edit_check import parse_diff
from .plan_check import _order, _scope, _site_out, parse_plan

# The innermost declaration (else the file) holding each changed line.
_TOUCHED = (
    "UNWIND $spans AS span "
    "OPTIONAL MATCH (d:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "file_path: span.file}) "
    "WHERE d.source_definition_id IS NULL AND d.start_line <= span.first "
    "AND span.last <= coalesce(d.end_line, d.start_line) "
    "WITH span, d ORDER BY d.start_line DESC, d.end_line, d.qualified_name "
    "WITH span, collect(d)[0] AS d "
    "OPTIONAL MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "path: span.file}) "
    "WITH span, coalesce(d, f) AS s WHERE s IS NOT NULL "
    "RETURN span.file AS file, span.first AS line, elementId(s) AS id, "
    "s {.qualified_name, .name, .kind, file: coalesce(s.file_path, s.path), "
    ".start_line, file_node: s:File, contract: s:Contract, "
    "contract_kind: [l IN labels(s) WHERE l IN $contract_kinds][0]} AS node"
)
_ANALYZED = (
    "UNWIND $files AS path "
    "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: path}) "
    "RETURN DISTINCT path"
)
_PROVIDER_RELATIONS = {
    "HANDLES",
    "PUBLISHES",
    "WRITES",
    "WRITES_COLUMN",
    "MAPS_TO",
    "DECLARES",
}


def _spans(edits):
    """(file, first, last) for every changed unedited line: one per removed
    or replaced line, and one pair of lines around each insertion."""
    spans = []
    for edit in edits:
        if edit.old_path is None:
            continue
        for change in edit.changed_lines():
            if change["inside"]:
                first = change["start"]
                spans.append(
                    {"file": edit.old_path, "first": first, "last": change["end"]}
                )
            else:
                for line in range(change["start"], change["end"] + 1):
                    spans.append({"file": edit.old_path, "first": line, "last": line})
    return spans


def _place(node, lines):
    out = {
        "name": node.get("name") or node.get("file"),
        "qualified_name": node.get("qualified_name"),
        "kind": "file" if node.get("file_node") else node.get("kind"),
        "file": node.get("file"),
    }
    if lines:
        out["changed_lines"] = [min(lines), max(lines)]
    return out


async def gate_plan(
    service,
    plan,
    diff,
    repo_url,
    *,
    snapshot_id,
    workspace=None,
    git_dir=None,
    max_items=50,
    timeout=30,
):
    """Compare the implementation ``diff`` with ``plan`` on the snapshot both
    start from. ``workspace`` (the snapshot's source) also runs the language
    checkers on the diff (``edit_check.check_edit``); with a workspace and no
    diff, the implementation is the workspace's edits since its HEAD commit
    (``edit_check.check_working_copy``)."""
    if type(max_items) is not int or not 1 <= max_items <= 500:
        raise ValueError("max_items must be an integer from 1 to 500")
    title, edits = parse_plan(plan)
    working_copy = workspace is not None and not (diff or "").strip()
    if working_copy:
        from .edit_check import working_copy_diff

        diff = await asyncio.to_thread(working_copy_diff, workspace, git_dir=git_dir)
        if not diff.strip():
            raise ValueError("the workspace has no edits since its HEAD commit")
    files = parse_diff(diff)
    resolved, unknown, sites = await _scope(
        service, edits, repo_url, snapshot_id, timeout
    )
    spans = _spans(files)
    changed_paths = sorted({f.old_path for f in files if f.old_path})
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
            rows = []
            for start in range(0, len(spans), 2000):
                rows += await _rows(
                    tx,
                    _TOUCHED,
                    spans=spans[start : start + 2000],
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    contract_kinds=_CONTRACT_KINDS,
                )
            analyzed = {
                row["path"]
                for row in await _rows(
                    tx,
                    _ANALYZED,
                    files=changed_paths,
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                )
            }
        finally:
            await tx.rollback()

    # A use the snapshot places on a line outside any declaration (a
    # decorator above its function) belongs to the declaration it links.
    uses = {
        (site["file"], line): node
        for node, site in sites.items()
        for line in site["lines"]
    }
    touched = {}
    for row in rows:
        if row["node"].get("file_node") and (row["file"], row["line"]) in uses:
            node = uses[row["file"], row["line"]]
            site = sites[node]
            row = {
                "id": node,
                "line": row["line"],
                "node": {
                    "name": site["name"],
                    "qualified_name": site["qualified_name"],
                    "kind": site["kind"],
                    "file": site["file"],
                },
            }
        entry = touched.setdefault(row["id"], {"node": row["node"], "lines": set()})
        entry["lines"].add(row["line"])

    changed_by = {}
    for ident, (_, _, seeds) in resolved.items():
        for node in seeds:
            changed_by.setdefault(node, set()).add(ident)

    report_edits, not_done, done = [], [], set()
    for edit in edits:
        out = {"id": edit["id"], "op": edit["op"], "target": edit["target"]}
        if edit["op"] == "add":
            out["status"] = "not_checked"
            report_edits.append(out)
            continue
        if edit["id"] not in resolved:
            out["status"] = "unknown_target"
            report_edits.append(out)
            continue
        _, root, seeds = resolved[edit["id"]]
        hit = set(seeds) & touched.keys()
        if not hit and root.get("contract"):
            # A contract is changed through the code that serves it.
            hit = {
                node
                for node in edit.get("_must_change", ())
                if node in touched and sites[node]["relations"] & _PROVIDER_RELATIONS
            }
            # The providers the plan changes this way are part of it.
            for node in hit:
                changed_by.setdefault(node, set()).add(edit["id"])
        out["status"] = "done" if hit else "not_done"
        if hit:
            done.add(edit["id"])
        else:
            not_done.append(out)
        report_edits.append(out)

    unplanned = [
        (entry, node) for node, entry in touched.items() if node not in changed_by
    ]
    unplanned.sort(
        key=lambda pair: (
            pair[0]["node"].get("file") or "",
            min(pair[0]["lines"]),
        )
    )
    done_not_planned = []
    for entry, node in unplanned:
        place = _place(entry["node"], entry["lines"])
        if node in sites:
            place["in_plan_scope"] = True
        done_not_planned.append(place)

    left = [
        site
        for node, site in sites.items()
        if node not in touched and site["edits"] & done
    ]
    left.sort(key=_order)
    left = [
        _site_out(site) | {"needed_by": sorted(site["edits"] & done)} for site in left
    ]

    added_files = sorted(f.new_path for f in files if f.old_path is None)
    unanalyzed = [path for path in changed_paths if path not in analyzed]
    checks = None
    if workspace is not None:
        from .edit_check import check_edit, check_working_copy

        if working_copy:
            checks = await asyncio.to_thread(
                check_working_copy, workspace, git_dir=git_dir
            )
        else:
            checks = await asyncio.to_thread(check_edit, workspace, diff)

    contracts = None
    if workspace is not None:
        from .contract_checks import check_proposal

        contracts = await check_proposal(
            service,
            repo_url,
            snapshot_id,
            workspace,
            None if working_copy else diff,
            {
                edit["id"]: (resolved[edit["id"]][2], edit["op"])
                for edit in edits
                if edit["id"] in resolved
            },
            git_dir=git_dir,
        )
    unplanned_breaks = [
        b for b in (contracts or {}).get("breaks", ()) if not b.get("planned")
    ]

    diverges = bool(not_done or done_not_planned or left or unplanned_breaks)
    if checks is not None and checks.get("verdict") == "breaks":
        diverges = True
    if unknown:
        verdict = "invalid_plan"
    elif diverges:
        verdict = "diverges"
    elif (
        unanalyzed
        or (checks is not None and checks.get("verdict") != "no_breaks")
        or (contracts is not None and not contracts["complete"])
    ):
        verdict = "not_fully_checked"
    else:
        verdict = "matches_plan"

    report = {"verdict": verdict}
    report["summary"] = _summary(
        verdict,
        not_done,
        done_not_planned,
        left,
        unknown,
        unanalyzed,
        checks,
        unplanned_breaks,
        contracts,
    )
    if title:
        report["title"] = title
    report["edits"] = report_edits
    for key, items in (
        ("planned_not_done", not_done),
        ("done_not_planned", done_not_planned),
        ("users_left_unchanged", left),
    ):
        report[key] = {
            "count": len(items),
            "items": items[:max_items],
            "truncated": len(items) > max_items,
        }
    if added_files:
        report["added_files"] = added_files[:max_items]
    if unanalyzed:
        report["unanalyzed_files"] = unanalyzed[:max_items]
    if checks is not None:
        report["compiler"] = {
            key: checks[key]
            for key in ("verdict", "summary", "breaks", "complete")
            if key in checks
        }
    if contracts is not None and (contracts["checks"] or contracts["breaks"]):
        from .contract_checks import lines, summary

        report["contracts"] = {
            "summary": summary(contracts),
            "breaks": lines(contracts["breaks"])[:max_items],
            "checks": contracts["checks"],
            "complete": contracts["complete"],
        }
    report["semantics"] = (
        "Changed lines are mapped to the innermost declaration of the base "
        "snapshot that holds them. Users left unchanged are the direct "
        "dependents of breaking edits that were carried out, over stored "
        "links; links no rule made are not seen. Without a workspace, no "
        "compiler or contract checker (buf breaking, oasdiff breaking) ran."
    )
    return json.loads(json.dumps(report))


def _summary(
    verdict,
    not_done,
    unplanned,
    left,
    unknown,
    unanalyzed,
    checks,
    unplanned_breaks=(),
    contracts=None,
):
    if verdict == "invalid_plan":
        return (
            f"{len(unknown)} edit(s) name nothing in this snapshot; fix the "
            "plan before comparing it with the code."
        )
    parts = []
    if not_done:
        parts.append(f"{len(not_done)} planned edit(s) not done")
    if unplanned:
        parts.append(f"{len(unplanned)} change(s) not in the plan")
    if left:
        parts.append(f"{len(left)} user(s) of changed code left unchanged")
    if checks is not None and checks.get("verdict") == "breaks":
        parts.append(f"{len(checks.get('breaks', []))} compiler break(s)")
    if unplanned_breaks:
        parts.append(
            f"{len(unplanned_breaks)} breaking contract change(s) no edit plans"
        )
    if verdict == "diverges":
        return "The code diverges from the plan: " + ", ".join(parts) + "."
    if verdict == "not_fully_checked":
        reasons = []
        if unanalyzed:
            reasons.append(f"{len(unanalyzed)} changed file(s) not analyzed")
        if checks is not None and checks.get("verdict") != "no_breaks":
            reasons.append("the compiler check did not cover every file")
        if contracts is not None and not contracts["complete"]:
            reasons.append("a contract checker did not run")
        return "No divergence found, but " + " and ".join(reasons) + "."
    return "The code matches the plan over the links this snapshot holds" + (
        " and the compiler found no breaks." if checks is not None else "."
    )
