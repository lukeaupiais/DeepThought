"""Check the written code against a plan's decisions, place by place.

``plan_overlay.conform`` checks the plan's own steps (each proposed change
done or missing) and lists declarations added or removed that the plan did
not propose. This module checks every other place the plan holds a verdict
on, by comparing each declaration's source text in the snapshot the plan was
made on with the snapshot after the change:

- **missed**: a place the plan says changes (a step, a suggested edit, a
  decision ``change``, or an undecided place in a file the plan changes, as
  the plan's final answer counts it) whose code is exactly as it was;
- **contradicted**: a place decided ``not_affected`` whose code changed;
- **open, changed**: a place the plan left open whose code changed;
- **unplanned, changed**: a declaration whose code changed that the plan
  holds no verdict on (tests left out).

A declaration is found again in the newer snapshot by its file and name;
when a file holds several of that name, the one with the same text wins,
else the nearest. A declaration that is not in its file any more but has the
same text elsewhere moved without changing. A container (a class, a struct
with methods, a module object) whose text changed only because a member it
holds changed counts as changed for a place that must change, but never as a
contradiction or an unplanned change: the member is reported instead.

Only declaration text is compared (``source_sha256``), so the check is the
same in every language the parser reads, and no name is interpreted.
"""

from __future__ import annotations

_DECLARATIONS = """
MATCH (d:Symbol {repo_url: $repo, snapshot_id: $snapshot})
WHERE d.source_definition_id IS NULL AND d.qualified_name IS NOT NULL
  AND d.file_path IS NOT NULL AND d.name IS NOT NULL
RETURN d.qualified_name AS qn, d.file_path AS file, d.name AS name,
       d.start_line AS start, coalesce(d.end_line, d.start_line) AS end,
       d.source_sha256 AS sha
"""

CHANGES = ("change",)


def _is_test(path):
    from .plan_session import _is_test as is_test

    return is_test(path or "")


def _by_file(rows):
    files = {}
    for row in rows:
        files.setdefault(row["file"], []).append(row)
    for decls in files.values():
        decls.sort(key=lambda d: (d["start"] or 0, -(d["end"] or 0)))
    return files


def _inner(decls, outer):
    """Declarations of the same file held inside ``outer``."""
    s, e = outer["start"] or 0, outer["end"] or 0
    return [
        d
        for d in decls
        if d is not outer
        and (d["start"] or 0) >= s
        and (d["end"] or 0) <= e
        and ((d["start"] or 0), (d["end"] or 0)) != (s, e)
    ]


def _before_decl(decls, name, line):
    """The declaration a place names: same name holding the line (the
    innermost), else same name nearest the line, else the innermost
    declaration holding the line."""
    same = [d for d in decls if d["name"] == name]
    holding = [
        d
        for d in (same or decls)
        if line and (d["start"] or 0) <= line <= (d["end"] or 0)
    ]
    if holding:
        return min(holding, key=lambda d: (d["end"] or 0) - (d["start"] or 0))
    if same:
        return min(same, key=lambda d: abs((d["start"] or 0) - (line or 0)))
    return None


def _counterpart(before, after_files, after_by_sha):
    """(state, newer declaration) for one declaration of the older snapshot:
    ``unchanged``, ``changed``, ``moved`` (same text in another place) or
    ``gone``."""
    same = [
        d for d in after_files.get(before["file"], ()) if d["name"] == before["name"]
    ]
    if before["sha"]:
        for d in same:
            if d["sha"] == before["sha"]:
                return "unchanged", d
    if same:
        d = min(same, key=lambda d: abs((d["start"] or 0) - (before["start"] or 0)))
        if not before["sha"] or not d["sha"]:
            return "unknown", d
        return "changed", d
    elsewhere = [
        d for d in after_by_sha.get(before["sha"], ()) if d["name"] == before["name"]
    ]
    if before["sha"] and elsewhere:
        return "moved", elsewhere[0]
    return "gone", None


def compare(places, before_rows, after_rows, *, is_test=_is_test):
    """The decision check for exported ``places`` (``plan_loop.export_plan``
    entries: file, line, name, verdict) between declaration rows of the plan's
    snapshot and of the newer one."""
    before_files, after_files = _by_file(before_rows), _by_file(after_rows)
    after_by_sha = {}
    for d in after_rows:
        if d["sha"]:
            after_by_sha.setdefault(d["sha"], []).append(d)

    states = {}

    def state(decl):
        key = id(decl)
        if key not in states:
            states[key] = _counterpart(decl, after_files, after_by_sha)[0]
        return states[key]

    def own(decl):
        """``state`` with a container's change put down to its members."""
        st = state(decl)
        if st != "changed":
            return st
        inner = _inner(before_files.get(decl["file"], ()), decl)
        if any(state(d) in ("changed", "gone") for d in inner):
            return "members changed"
        return st

    changing_files = {
        p["file"] for p in places if p.get("verdict") in CHANGES and p.get("file")
    }
    claimed = set()
    out = {"missed": [], "contradicted": [], "open_changed": [], "done": 0, "kept": 0}
    unmatched = 0
    for p in places:
        if is_test(p.get("file")):
            continue
        decl = _before_decl(
            before_files.get(p.get("file"), ()), p.get("name"), p.get("line")
        )
        if decl is None:
            unmatched += 1
            continue
        claimed.add(id(decl))
        verdict = p.get("verdict") or "open"
        effective = verdict
        if verdict == "open" and p.get("file") in changing_files:
            effective = "change"
        st = own(decl)
        line = {
            "place": p.get("place") or f"{p.get('file')}:{p.get('line')}",
            "name": p.get("name"),
            "verdict": verdict,
            "code": st,
        }
        if effective in CHANGES:
            if st in ("unchanged", "moved"):
                out["missed"].append(line)
            elif st != "unknown":
                out["done"] += 1
        elif verdict == "not_affected":
            if st in ("changed", "gone"):
                out["contradicted"].append(line)
            else:
                out["kept"] += 1
        elif verdict == "open" and st in ("changed", "gone"):
            out["open_changed"].append(line)

    unplanned = []
    for decl in before_rows:
        if id(decl) in claimed or is_test(decl["file"]):
            continue
        if own(decl) == "changed":
            unplanned.append(decl)
    files = {}
    for d in unplanned:
        files.setdefault(d["file"], []).append(d["name"])
    out["unplanned_changed"] = [
        f"{f}: {', '.join(sorted(set(n)))}" for f, n in sorted(files.items())
    ]
    must = out["done"] + len(out["missed"])
    out["summary"] = (
        f"{out['done']} of {must} place(s) the plan changes were changed, "
        f"{len(out['missed'])} left as they were; "
        f"{len(out['contradicted'])} decided not affected changed anyway; "
        f"{len(out['open_changed'])} open place(s) changed; "
        f"{len(unplanned)} declaration(s) changed that the plan holds no "
        "verdict on (tests left out)."
    )
    out["rule"] = (
        "Places the plan changes: steps, suggested edits, decisions 'change', "
        "and undecided places in a file the plan changes (as the final "
        "answer counts them)."
    )
    if unmatched:
        out["not_found"] = unmatched
    return out


async def _rows(service, repo, snapshot):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        return await (
            await session.run(_DECLARATIONS, repo=repo, snapshot=snapshot)
        ).data()


async def check_decisions(service, exported, after_snapshot):
    """The decision check of an exported plan against ``after_snapshot``, a
    newer snapshot of the plan's repository."""
    repo, before = exported["repo"], exported["snapshot"]
    return compare(
        exported["places"],
        await _rows(service, repo, before),
        await _rows(service, repo, after_snapshot),
    )
