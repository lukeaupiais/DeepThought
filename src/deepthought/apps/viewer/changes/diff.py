"""What changed between two snapshots, as marks on the boxes a view draws.

A person saving code, or reading a branch, wants the picture to say what
moved: which services, folders, files and declarations differ from the base
they compare with. ``assemble_changes`` compares two snapshots of one
repository from rows already read:

- a **file** changed when its content digest (``file_sha256``) differs, and
  was added or removed when only one snapshot has it;
- a **declaration** of a changed file changed when its text digest
  (``source_sha256``) differs under the same qualified name, and was added
  or removed when only one snapshot declares it. A declaration that holds a
  changed one (a class around a method, a type around its methods) is
  marked as holding changes, not counted again;
- a **folder** holds the changed files under it, and a **component** the
  changed files that are part of it in either snapshot.

Links between parts are compared too (``compare_lines``): a line of the
service map is **added** or **removed** when only one snapshot draws it,
and **changed** when the contracts it carries differ. Line ids come from
the kind and the two ends alone, so a line keeps its id across snapshots
and a drawn line that holds it (its ``members``) can be marked.

Every mark is keyed by the id a view gives the box: a component's
qualified name, a file's or folder's path, a declaration's qualified name.
The digests are the index's own, so this reads the same for every
language.
"""

VIEW_FORMAT = "deepthought.view/1"
# Declarations listed; the totals are always given.
LISTED = 500
# Names a box's words give before counting the rest.
NAMED = 3


def _folders(path):
    """Every folder above ``path``: ``a/b/c.go`` -> ``a/b``, ``a``."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[:i]) for i in range(len(parts), 0, -1)]


def _short(name):
    return (name or "").rsplit(".", 1)[-1] or name


def _words(changed, added, removed, files=0):
    """A box's change in a few words: names first, then counts."""
    names = [_short(d["name"]) for d in changed + added][:NAMED]
    more = len(changed) + len(added) - len(names)
    parts = []
    if names:
        parts.append(", ".join(names) + (f" +{more}" if more else ""))
    if removed:
        parts.append(f"−{len(removed)} removed")
    if files and not parts:
        parts.append(f"{files} file{'' if files == 1 else 's'}")
    return " · ".join(parts)


def assemble_changes(
    repo_url, snapshot_id, base_snapshot_id, files, declarations, contains, homes
):
    """The changes view from rows already read.

    ``files``: ``{"base"|"head": {path: sha}}``. ``declarations``:
    ``{"base"|"head": {qualified_name: {"name", "kind", "file", "line",
    "sha"}}}`` for the files that changed. ``contains``: head
    ``(holder, held)`` qualified name pairs. ``homes``: path -> component
    qualified names, from either snapshot.
    """
    base_files, head_files = files["base"], files["head"]
    file_change = {}
    for path in sorted(base_files.keys() | head_files.keys()):
        if path not in base_files:
            file_change[path] = "added"
        elif path not in head_files:
            file_change[path] = "removed"
        elif base_files[path] != head_files[path]:
            file_change[path] = "changed"
    base_decls, head_decls = declarations["base"], declarations["head"]
    listed = []
    for name in sorted(base_decls.keys() | head_decls.keys()):
        before, after = base_decls.get(name), head_decls.get(name)
        if after is None and before["file"] not in file_change:
            continue
        if before is None and after["file"] not in file_change:
            continue
        if before is None:
            change = "added"
        elif after is None:
            change = "removed"
        elif before["sha"] != after["sha"]:
            change = "changed"
        else:
            continue
        listed.append({**(after or before), "qualified_name": name, "change": change})
    by_name = {d["qualified_name"]: d for d in listed}
    holders = {}
    for holder, held in contains:
        holders.setdefault(held, []).append(holder)
    holding = set()
    for declaration in listed:
        stack = list(holders.get(declaration["qualified_name"], ()))
        while stack:
            holder = stack.pop()
            if holder not in holding:
                holding.add(holder)
                stack.extend(holders.get(holder, ()))
    counted = [d for d in listed if d["qualified_name"] not in holding]
    marks = {}

    def add(key, change, declaration=None, file=None):
        mark = marks.setdefault(
            key,
            {
                "change": change,
                "files": set(),
                "changed": [],
                "added": [],
                "removed": [],
            },
        )
        if file is not None:
            mark["files"].add(file)
        if declaration is not None:
            mark[declaration["change"]].append(declaration)

    for path, change in file_change.items():
        add(path, change, file=path)
        for folder in _folders(path):
            add(folder, "inside", file=path)
        for component in homes.get(path, ()):
            add(component, "inside", file=path)
    for declaration in counted:
        name, file = declaration["qualified_name"], declaration["file"]
        if declaration["change"] != "removed":
            add(name, declaration["change"], declaration)
        add(file, file_change.get(file, "changed"), declaration)
        for folder in _folders(file):
            add(folder, "inside", declaration)
        for component in homes.get(file, ()):
            add(component, "inside", declaration)
        for holder in holders.get(name, ()):
            if holder in head_decls:
                add(holder, "inside", declaration)
    for holder in holding:
        if holder in head_decls and holder not in marks:
            add(holder, "inside")
    shown = {}
    for key, mark in sorted(marks.items()):
        files_in = len(mark["files"])
        words = _words(mark["changed"], mark["added"], mark["removed"], files_in)
        if mark["change"] in ("added", "removed") and key in file_change:
            words = "new file" if mark["change"] == "added" else "file removed"
        elif mark["change"] == "added" and key in by_name:
            words = "new"
        elif mark["change"] == "changed" and key in by_name:
            words = "changed"
        shown[key] = {
            "change": mark["change"],
            "words": words,
            "files": files_in,
            "declarations": len(mark["changed"])
            + len(mark["added"])
            + len(mark["removed"]),
        }
    counts = {"files": len(file_change), "declarations": len(counted)}
    return {
        "format": VIEW_FORMAT,
        "level": "changes",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "base_snapshot_id": base_snapshot_id,
        "summary": counts,
        "files": [{"path": p, "change": c} for p, c in file_change.items()],
        "declarations": [
            {
                "qualified_name": d["qualified_name"],
                "name": d["name"],
                "kind": d["kind"],
                "file": d["file"],
                "line": d["line"],
                "change": d["change"],
            }
            for d in counted[:LISTED]
        ],
        "complete": len(counted) <= LISTED,
        "marks": shown,
    }


def _contract_words(contracts):
    return {c["id"]: c.get("name") or c["id"] for c in contracts}


def compare_lines(base_lines, head_lines, base_boxes=(), head_boxes=()):
    """The links between parts that differ from base to head.

    ``*_lines``: service-map lines (``id``, ``from``, ``to``, ``kind``,
    ``reads_as``, ``links``, ``contracts``). ``*_boxes``: the component
    ids of each side, so a part that only head has is marked new. Returns
    ``(lines, boxes)``: the changed lines in id order, each with
    ``change`` and ``words``, and ``{component: change}`` for parts added
    or removed.
    """
    base = {line["id"]: line for line in base_lines}
    head = {line["id"]: line for line in head_lines}
    out = []
    for key in sorted(base.keys() | head.keys()):
        before, after = base.get(key), head.get(key)
        line = after or before
        entry = {
            "id": key,
            "from": line["from"],
            "to": line["to"],
            "kind": line["kind"],
            "reads_as": line.get("reads_as") or line["kind"],
        }
        if before is None:
            words = [f"new: {entry['reads_as']}"]
            words += sorted(_contract_words(after.get("contracts", ())).values())[
                :NAMED
            ]
            out.append({**entry, "change": "added", "words": " · ".join(words)})
            continue
        if after is None:
            out.append(
                {**entry, "change": "removed", "words": f"gone: {entry['reads_as']}"}
            )
            continue
        was = _contract_words(before.get("contracts", ()))
        now = _contract_words(after.get("contracts", ()))
        gained = sorted(now[k] for k in now.keys() - was.keys())
        lost = sorted(was[k] for k in was.keys() - now.keys())
        if not gained and not lost:
            continue
        parts = []
        if gained:
            more = len(gained) - NAMED
            parts.append(
                "+" + ", ".join(gained[:NAMED]) + (f" +{more}" if more > 0 else "")
            )
        if lost:
            more = len(lost) - NAMED
            parts.append(
                "−" + ", ".join(lost[:NAMED]) + (f" +{more}" if more > 0 else "")
            )
        out.append({**entry, "change": "changed", "words": " · ".join(parts)})
    base_ids, head_ids = set(base_boxes), set(head_boxes)
    boxes = {b: "added" for b in head_ids - base_ids}
    boxes.update({b: "removed" for b in base_ids - head_ids})
    return out, dict(sorted(boxes.items()))


def with_lines(view, base_map, head_map):
    """``view`` (``assemble_changes``) with the links between parts that
    differ between two service maps: ``lines`` lists them, a new part's
    mark says so, and ``removed_parts`` names the parts head no longer has."""
    lines, parts = compare_lines(
        base_map["lines"],
        head_map["lines"],
        [b["id"] for b in base_map["boxes"]],
        [b["id"] for b in head_map["boxes"]],
    )
    names = {b["id"]: b.get("name") or b["id"] for b in base_map["boxes"]}
    marks = view["marks"]
    for part, change in parts.items():
        if change == "added":
            mark = marks.get(part, {"files": 0, "declarations": 0})
            marks[part] = {**mark, "change": "added", "words": "new part"}
    view["lines"] = lines
    view["removed_parts"] = [
        {"id": part, "name": names.get(part, part)}
        for part, change in parts.items()
        if change == "removed"
    ]
    view["summary"]["lines"] = len(lines)
    return view


FILES = (
    "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
    "RETURN coalesce(f.file_path,f.path) AS path, f.file_sha256 AS sha"
)
DECLARATIONS = (
    "MATCH (d:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
    "WHERE d.file_path IN $files AND d.qualified_name IS NOT NULL "
    "AND d.source_sha256 IS NOT NULL "
    "RETURN d.qualified_name AS qualified_name, d.name AS name, "
    "d.kind AS kind, d.file_path AS file, d.start_line AS line, "
    "d.source_sha256 AS sha"
)
CONTAINS = (
    "MATCH (h:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id})-[:CONTAINS]->"
    "(d:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
    "WHERE d.file_path IN $files "
    "RETURN h.qualified_name AS holder, d.qualified_name AS held"
)
HOMES = (
    "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id})-[:PART_OF]->"
    "(c:Component {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
    "WHERE coalesce(f.file_path,f.path) IN $files "
    "RETURN coalesce(f.file_path,f.path) AS path, c.qualified_name AS component"
)


async def read_changes(rows, repo_url, snapshot_id, base_snapshot_id, saved=None):
    """``assemble_changes`` over two stored snapshots; ``rows(query,
    repo_url, snapshot_id, **parameters)`` reads one complete snapshot.
    ``saved`` (``quick.read_saved``) holds files read since ``snapshot_id``
    was indexed: they stand over its rows (``quick.overlay``), and the view
    lists them as ``"read_since"``."""
    from .quick import overlay

    files = {}
    for side, snapshot in (("base", base_snapshot_id), ("head", snapshot_id)):
        files[side] = {
            r["path"]: r["sha"] for r in await rows(FILES, repo_url, snapshot)
        }
    saved = saved or {}
    if saved:
        files["head"], _, _ = overlay(repo_url, files["head"], {}, [], saved)
    touched = sorted(
        p
        for p in files["base"].keys() | files["head"].keys()
        if files["base"].get(p) != files["head"].get(p)
    )
    declarations, homes = {}, {}
    for side, snapshot in (("base", base_snapshot_id), ("head", snapshot_id)):
        declarations[side] = {
            r["qualified_name"]: r
            for r in await rows(DECLARATIONS, repo_url, snapshot, files=touched)
        }
        for r in await rows(HOMES, repo_url, snapshot, files=touched):
            homes.setdefault(r["path"], set()).add(r["component"])
    contains = [
        (r["holder"], r["held"])
        for r in await rows(CONTAINS, repo_url, snapshot_id, files=touched)
    ]
    if saved:
        _, declarations["head"], contains = overlay(
            repo_url, {}, declarations["head"], contains, saved
        )
    view = assemble_changes(
        repo_url,
        snapshot_id,
        base_snapshot_id,
        files,
        declarations,
        contains,
        {path: sorted(found) for path, found in homes.items()},
    )
    if saved:
        view["read_since"] = sorted(saved)
    return view
