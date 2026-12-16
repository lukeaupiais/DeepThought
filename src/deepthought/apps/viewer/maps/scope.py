"""The inside of one component: its folders, files and declarations.

The service map stops at component boxes. This view opens one of them, one
level at a time, by the same rule at every level:

- a component or folder shows its child folders and files;
- a file shows its top-level declarations;
- a declaration shows the declarations it contains.

Lines are the stored code links (imports, calls, type uses, data access)
between the children, and the links from them to code outside the scope.
Outside code is drawn at the nearest level that tells it apart: a sibling
folder, file or declaration of this component, or another component. Links
from the scope to contracts (routes, topics, tables) end at contract boxes.

Children come from paths and stored containment, links from stored
relationships with their evidence type and rule. Nothing here depends on a
language, framework or repository.
"""

from .system import DEPLOYMENT_KINDS, VIEW_FORMAT, line_id, strongest

# Code-to-code relationships drawn inside a component, grouped into the kinds
# a person filters by. A line between two boxes takes the first group of this
# order that it has links of, and keeps the count of every relationship.
CODE_LINKS = {
    "CALLS": "CALLS",
    "DISPATCHES_TO": "CALLS",
    "REFERENCES_FUNCTION": "CALLS",
    "USES_TYPE": "TYPES",
    "SIGNATURE_USES": "TYPES",
    "INHERITS_FROM": "TYPES",
    "IMPLEMENTS": "TYPES",
    "READS_FIELD": "DATA",
    "WRITES_FIELD": "DATA",
    "READS_VALUE": "DATA",
    "COPIES_FIELD": "DATA",
    "IMPORTS": "IMPORTS",
}
GROUP_ORDER = ("CALLS", "TYPES", "DATA", "IMPORTS", "CONTRACT")
GROUP_WORDS = {
    "CALLS": "calls",
    "TYPES": "uses types of",
    "DATA": "uses data of",
    "IMPORTS": "imports",
    "CONTRACT": "uses contract",
}
# How a link from code to a contract reads. Any other relationship to a
# contract reads as its lower-cased name.
CONTRACT_WORDS = {
    "HANDLES": "handles",
    "PUBLISHES": "publishes",
    "CONSUMES": "consumes",
    "REQUESTS": "requests",
    "READS": "reads",
    "WRITES": "writes",
    "READS_COLUMN": "reads",
    "WRITES_COLUMN": "writes",
    "MAPS_TO": "maps",
    "MAPS_COLUMN": "maps",
    "DECLARES": "declares",
    "USES_DATASTORE": "uses",
}
# A request or message and the role of the code at its other end.
PAIRED_ROLES = {
    "REQUESTS": "HANDLES",
    "HANDLES": "REQUESTS",
    "PUBLISHES": "CONSUMES",
    "CONSUMES": "PUBLISHES",
}
# Contract links a running system follows: the rest only carry a
# contract's types (generated messages) or name one.
RUNTIME_ROLES = set(PAIRED_ROLES) | {
    "READS",
    "WRITES",
    "READS_COLUMN",
    "WRITES_COLUMN",
    "USES_DATASTORE",
}
# Links listed behind one line; the total is always given.
LINKS_PER_LINE = 200
MODULE_LEVEL = "#module"


def parent_dir(path):
    return path.rsplit("/", 1)[0] if "/" in path else ""


def under(path, folder):
    return folder == "" or path.startswith(folder + "/")


def join(folder, name):
    return f"{folder}/{name}" if folder else name


def common_dir(paths):
    """The deepest folder that holds every path."""
    parts = [parent_dir(path).split("/") if parent_dir(path) else [] for path in paths]
    common = []
    for segment in zip(*parts):
        if len(set(segment)) != 1:
            break
        common.append(segment[0])
    return "/".join(common)


def sibling_path(folder, path):
    """The child, of the deepest folder holding both ``folder`` and
    ``path``, that holds ``path``: where code outside a scope is drawn."""
    base = folder
    while not under(path, base):
        base = parent_dir(base)
    rest = path[len(base) + 1 :] if base else path
    return join(base, rest.split("/", 1)[0])


def home_component(memberships):
    """The component a file is drawn as when it is outside the component in
    view: the package with the deepest root, else any component."""
    if not memberships:
        return None
    return sorted(
        memberships,
        key=lambda c: (
            c.get("kind") in DEPLOYMENT_KINDS,
            -len(c.get("root") or ""),
            c["qualified_name"],
        ),
    )[0]


def assemble_inside(
    repo_url,
    snapshot_id,
    component,
    files,
    *,
    path=None,
    symbol=None,
    declarations=(),
    code_links=(),
    contract_links=(),
    memberships=None,
    keep_links_of=None,
    marks=(),
    planned_lines=(),
    ends=None,
):
    """Build the inside view of ``component`` from rows already read.

    ``files``: paths of every file of the component.
    ``path``: the folder or file in view; ``None`` is the component's root.
    ``symbol``: the declaration in view (its file is ``path``).
    ``declarations``: every declaration of the file in view, as dicts with
    ``id``, ``name``, ``kind``, ``line`` and ``parent`` (the declaration that
    contains it, or ``None``).
    ``code_links``: dicts with ``type``, ``properties`` and ``source`` and
    ``target`` endpoints (``id``, ``file``, ``name``, ``line``, ``is_file``).
    ``contract_links``: the same with a ``contract`` target (``id``, ``name``,
    ``kind``, and the ``owner`` table of a column, if any).
    ``memberships``: file path -> components it is part of, for files outside
    the component.
    ``keep_links_of``: a line id whose links are kept in full (evidence).
    ``marks``: places a plan names (see ``changes.plan``), as dicts with
    ``role`` and an ``endpoint`` like a link's; each is counted on the box it
    is drawn in, by role, under ``marks`` in the view.
    ``planned_lines``: links a plan proposes to add or take away
    (``changes.plan.overlay_places``), each drawn between the boxes its two
    ends fall in, under ``planned_lines``.
    ``ends``: contract id -> the drawn boxes at its other ends, as dicts with
    ``relation`` (their link to it), ``id``, ``name`` and ``kind``. Given,
    a request, message or route the component shares with other boxes is
    drawn as a line to (or from) those boxes, named, instead of to a box of
    contracts; a contract with no other end keeps its contract box, and
    links that only carry a contract's types are left out.
    """
    files = sorted(set(files))
    in_component = set(files)
    memberships = memberships or {}
    root = component.get("root") or ""
    scope_path = path if path is not None else root
    is_file = scope_path in in_component
    if not is_file and scope_path and not any(under(f, scope_path) for f in files):
        raise ValueError("path is not a folder or file of the component")
    declared = {d["id"]: d for d in declarations}
    if symbol is not None and symbol not in declared:
        raise ValueError("symbol is not declared in the file in view")
    component_id = component["qualified_name"]
    component_name = component.get("display_name") or component.get("name") or root

    boxes = {}

    def add_box(box_id, **fields):
        if box_id not in boxes:
            boxes[box_id] = {
                "id": box_id,
                "links_within": 0,
                "shared_name": False,
                "files": 0,
                "root": None,
                "manifest": None,
                **fields,
            }
        return boxes[box_id]

    def open_path(target):
        return {"component": component_id, "path": target}

    # Children of the scope.
    if not is_file:
        scoped = [f for f in files if under(f, scope_path)]
        candidates = {}
        for file_path in scoped:
            rest = file_path[len(scope_path) + 1 :] if scope_path else file_path
            head = rest.split("/", 1)[0]
            candidates.setdefault(join(scope_path, head), []).append(file_path)
        for candidate, members in sorted(candidates.items()):
            if members == [candidate]:
                add_box(
                    candidate,
                    name=candidate[len(scope_path) + 1 :] if scope_path else candidate,
                    kind="file",
                    group="inside",
                    files=1,
                    open=open_path(candidate),
                )
                continue
            # A folder whose files all sit deeper in one folder is drawn as
            # that folder, named by the path between.
            folder = common_dir(members) if len(members) > 1 else parent_dir(members[0])
            add_box(
                folder,
                name=folder[len(scope_path) + 1 :] if scope_path else folder,
                kind="folder",
                group="inside",
                files=len(members),
                open=open_path(folder),
            )
        folder_of = {}
        for box in boxes.values():
            for file_path in scoped:
                if box["id"] == file_path or under(file_path, box["id"]):
                    folder_of[file_path] = box["id"]
    else:
        scoped = [scope_path]
        for declaration in sorted(declared.values(), key=_by_line):
            if declaration.get("parent") == symbol:
                add_box(
                    declaration["id"],
                    name=declaration["name"],
                    kind=declaration.get("kind") or "declaration",
                    group="inside",
                    line=declaration.get("line"),
                    file_path=scope_path,
                    open=open_path(scope_path) | {"symbol": declaration["id"]},
                )

    def chain(declaration_id):
        found = []
        while declaration_id is not None and declaration_id not in found:
            found.append(declaration_id)
            declaration_id = declared.get(declaration_id, {}).get("parent")
        return found

    scope_chain = chain(symbol) if symbol is not None else []

    def outside_component(file_path):
        home = home_component(memberships.get(file_path, []))
        if home is None:
            return add_box(
                "outside:none",
                name="code in no component",
                kind="elsewhere",
                group="outside",
            )["id"]
        return add_box(
            home["qualified_name"],
            name=home.get("display_name") or home.get("name") or home.get("root") or "",
            kind=home.get("kind") or "component",
            group="outside",
            root=home.get("root"),
            manifest=home.get("manifest"),
            open={"component": home["qualified_name"]},
        )["id"]

    def sibling(file_path):
        folder = parent_dir(scope_path) if is_file else scope_path
        target = sibling_path(folder, file_path)
        kind = "file" if target == file_path else "folder"
        # Named from the folder in view when it holds it, else from the root.
        base = folder if folder and under(target, folder) else root
        return add_box(
            target,
            name=target[len(base) + 1 :] if base and under(target, base) else target,
            kind=kind,
            group="outside",
            open=open_path(target),
        )["id"]

    def place(endpoint):
        """The box an endpoint of a link is drawn in, and whether it is in
        the scope."""
        file_path = endpoint.get("file")
        if file_path not in in_component:
            return outside_component(file_path), False
        if not is_file:
            if file_path in folder_of:
                return folder_of[file_path], True
            return sibling(file_path), False
        if file_path != scope_path:
            return sibling(file_path), False
        if endpoint.get("is_file") or endpoint["id"] not in declared:
            if symbol is None:
                return add_box(
                    scope_path + MODULE_LEVEL,
                    name="file level",
                    kind="module",
                    group="inside",
                    file_path=scope_path,
                )["id"], True
            return add_box(
                scope_path + MODULE_LEVEL,
                name=scope_path.rsplit("/", 1)[-1],
                kind="file",
                group="outside",
                file_path=scope_path,
                open=open_path(scope_path),
            )["id"], False
        ancestry = chain(endpoint["id"])
        if symbol is not None and symbol in ancestry:
            index = ancestry.index(symbol)
            if index == 0:
                # The declaration in view itself, as a whole.
                return add_box(
                    symbol,
                    name=declared[symbol]["name"] + " (itself)",
                    kind=declared[symbol].get("kind") or "declaration",
                    group="inside",
                    line=declared[symbol].get("line"),
                    file_path=scope_path,
                )["id"], True
            return ancestry[index - 1], True
        if symbol is None:
            return ancestry[-1], True
        # A declaration of this file outside the one in view: drawn as the
        # child of the deepest declaration holding both.
        shared = next((d for d in ancestry if d in scope_chain), None)
        outer = ancestry[ancestry.index(shared) - 1] if shared else ancestry[-1]
        declaration = declared[outer]
        return add_box(
            outer,
            name=declaration["name"],
            kind=declaration.get("kind") or "declaration",
            group="outside",
            line=declaration.get("line"),
            file_path=scope_path,
            open=open_path(scope_path) | {"symbol": outer},
        )["id"], False

    lines = {}
    kept = []

    def link_to(source_box, target_box, group, relationship, link, source, target):
        key = (source_box, target_box)
        line = lines.get(key)
        if line is None:
            line = lines[key] = {
                "id": line_id("INSIDE", source_box, target_box),
                "from": source_box,
                "to": target_box,
                "links": 0,
                "groups": {},
                "relationships": {},
                "evidence_counts": {},
                "rules": [],
                "contracts": [],
            }
        # A row may stand for several links with the same ends, kind,
        # evidence and rule (``count``), when they were counted in the query.
        n = link.get("count", 1)
        line["links"] += n
        line["groups"][group] = line["groups"].get(group, 0) + n
        line["relationships"][relationship] = (
            line["relationships"].get(relationship, 0) + n
        )
        properties = link["properties"]
        evidence = properties.get("evidence_type") or "unknown"
        line["evidence_counts"][evidence] = line["evidence_counts"].get(evidence, 0) + n
        rule = properties.get("rule_id")
        if rule and rule not in line["rules"]:
            line["rules"].append(rule)
        if keep_links_of is not None and line["id"] == keep_links_of:
            kept.append(
                {
                    "relationship": relationship,
                    "reads_as": CONTRACT_WORDS.get(relationship)
                    if group == "CONTRACT"
                    else GROUP_WORDS[group],
                    "evidence_type": evidence,
                    "rule_id": rule,
                    "at": properties.get("line"),
                    "source": _site(source),
                    "target": _site(target),
                }
            )

    links_within = 0
    for link in code_links:
        group = CODE_LINKS.get(link["type"])
        if group is None:
            continue
        before = set(boxes)
        source_box, source_in = place(link["source"])
        target_box, target_in = place(link["target"])
        if not (source_in or target_in):
            # Neither end is in view: draw nothing for it.
            for added in set(boxes) - before:
                del boxes[added]
            continue
        if source_box == target_box:
            boxes[source_box]["links_within"] += link.get("count", 1)
            links_within += link.get("count", 1)
            continue
        link_to(
            source_box,
            target_box,
            group,
            link["type"],
            link,
            link["source"],
            link["target"],
        )
    for link in contract_links:
        if ends is not None and not is_file and link["type"] not in RUNTIME_ROLES:
            continue
        before = set(boxes)
        source_box, source_in = place(link["source"])
        if not source_in:
            for added in set(boxes) - before:
                del boxes[added]
            continue
        contract = link["contract"]
        owner = contract.get("owner") or contract
        kind = owner.get("kind") or "contract"
        paired = PAIRED_ROLES.get(link["type"])
        others = [
            end
            for end in (ends or {}).get(owner["id"], ())
            if paired and end["relation"] == paired and end["id"] != component_id
        ]
        if others and not is_file:
            for end in others:
                end_box = add_box(
                    end["id"],
                    name=end.get("name") or end["id"],
                    kind=end.get("kind") or "component",
                    group="outside",
                    open={"component": end["id"]},
                )["id"]
                # A line points the way the request or message travels.
                outward = link["type"] in ("REQUESTS", "PUBLISHES")
                link_to(
                    source_box if outward else end_box,
                    end_box if outward else source_box,
                    "CONTRACT",
                    link["type"] if outward else paired,
                    link,
                    link["source"],
                    {
                        "id": contract["id"],
                        "name": contract.get("name"),
                        "kind": contract.get("kind"),
                    },
                )
                line = lines[
                    (source_box, end_box) if outward else (end_box, source_box)
                ]
                if contract["id"] not in {c["id"] for c in line["contracts"]}:
                    line["contracts"].append(
                        {
                            "id": contract["id"],
                            "name": contract.get("name") or contract["id"],
                            "kind": contract.get("kind") or "contract",
                        }
                    )
            continue
        if is_file:
            target_box = add_box(
                owner["id"],
                name=owner.get("name") or owner["id"],
                kind=kind,
                group="contract",
            )["id"]
        else:
            # Above a file, the contracts of one kind share a box; the line
            # behind it names each of them.
            grouped = add_box(
                "contracts:" + kind, name=kind, kind=kind, group="contract"
            )
            grouped.setdefault("members", set()).add(owner["id"])
            target_box = grouped["id"]
        # Other running parts that use the same contract (a table another
        # service also writes, say) are named on its box.
        boxes[target_box].setdefault("users", set()).update(
            end["name"]
            for end in (ends or {}).get(owner["id"], ())
            if end["id"] != component_id
        )
        link_to(
            source_box,
            target_box,
            "CONTRACT",
            link["type"],
            link,
            link["source"],
            {
                "id": contract["id"],
                "name": contract.get("name"),
                "kind": contract.get("kind"),
            },
        )
        line = lines[(source_box, target_box)]
        if contract["id"] not in {c["id"] for c in line["contracts"]}:
            line["contracts"].append(
                {
                    "id": contract["id"],
                    "name": contract.get("name") or contract["id"],
                    "kind": contract.get("kind") or "contract",
                }
            )

    ordered = []
    for key in sorted(lines):
        line = lines[key]
        line["kind"] = next(g for g in GROUP_ORDER if line["groups"].get(g))
        if line["kind"] == "CONTRACT":
            words = sorted(
                {
                    CONTRACT_WORDS.get(r, r.lower().replace("_", " "))
                    for r in line["relationships"]
                }
            )
            line["reads_as"] = " and ".join(words)
        else:
            line["reads_as"] = GROUP_WORDS[line["kind"]]
        line["evidence_type"] = strongest(line["evidence_counts"])
        line["rules"].sort()
        line["contracts"].sort(key=lambda c: (c["kind"], c["name"], c["id"]))
        ordered.append(line)

    from ..changes.plan import new_part_id, plan_notes, planned_boxes

    marked, placed = {}, []
    for mark in marks:
        endpoint = mark["endpoint"]
        if endpoint.get("new_part"):
            box_id = new_part_id(endpoint["new_part"])
        elif not endpoint.get("file"):
            continue
        else:
            box_id, _ = place(endpoint)
        counts = marked.setdefault(box_id, {})
        counts[mark["role"]] = counts.get(mark["role"], 0) + 1
        placed.append((box_id, mark))

    def planned_end(end):
        if end.get("new_part"):
            return new_part_id(end["new_part"])
        return place(end)[0] if end.get("file") else None

    planned = {}
    for link in planned_lines:
        a, b = planned_end(link["from"]), planned_end(link["to"])
        if not a or not b:
            continue
        if a == b:
            continue
        key = (a, b, link["type"], link["removes"])
        drawn = planned.setdefault(
            key,
            {
                "from": a,
                "to": b,
                "type": link["type"],
                "removes": link["removes"],
                "new_from": link["new_from"],
                "new_to": link["new_to"],
                "steps": [],
            },
        )
        if link.get("step") and link["step"] not in drawn["steps"]:
            drawn["steps"].append(link["step"])

    for box in boxes.values():
        members = box.pop("members", None)
        if members is not None:
            box["contracts"] = len(members)
        users = box.pop("users", None)
        if users is not None:
            box["also_used_by"] = sorted(users)
    order = {"inside": 0, "outside": 1, "contract": 2}
    drawn = sorted(
        boxes.values(),
        key=lambda b: (order[b["group"]], b.get("line") or 0, b["name"], b["id"]),
    )
    named = {}
    for box in drawn:
        named[(box["name"], box["kind"])] = named.get((box["name"], box["kind"]), 0) + 1
    for box in drawn:
        box["shared_name"] = named[(box["name"], box["kind"])] > 1
        if box["shared_name"] and not box.get("manifest"):
            box["manifest"] = box.get("file_path") or box["id"]
    connected = {line["from"] for line in ordered} | {line["to"] for line in ordered}

    view = {
        "format": VIEW_FORMAT,
        "level": "inside",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "scope": {
            "component": component_id,
            "component_name": component_name,
            "component_kind": component.get("kind") or "component",
            "path": scope_path,
            "symbol": symbol,
            "kind": "declaration" if symbol else ("file" if is_file else "folder"),
            "name": declared[symbol]["name"]
            if symbol
            else (
                scope_path.rsplit("/", 1)[-1] if scope_path != root else component_name
            ),
        },
        "trail": _trail(
            component_id, component_name, root, scope_path, scope_chain, declared
        ),
        "boxes": drawn,
        "lines": ordered,
        "summary": {
            "boxes": len(drawn),
            "lines": len(ordered),
            "links": sum(line["links"] for line in ordered),
            "links_within_boxes": links_within,
            "unconnected_boxes": sum(1 for b in drawn if b["id"] not in connected),
            "files_in_view": len(scoped),
        },
        "complete": True,
        "reading": (
            "Boxes inside are the folders, files or declarations in view; "
            "boxes outside are the nearest folder, file, declaration or "
            "component that the code in view has stored links with, and "
            "the contracts it uses or provides. One line per direction "
            "between two boxes, drawn in the style of its strongest "
            "evidence. Links inside one box are counted on the box."
        ),
    }
    if marks:
        view["marks"] = {key: marked[key] for key in sorted(marked)}
        view["plan_notes"] = plan_notes(placed)
        view["planned_boxes"] = planned_boxes(marks, planned_lines)
    if planned:
        view["planned_lines"] = [
            planned[k]
            for k in sorted(planned, key=lambda k: (k[0], k[1], k[2] or "", k[3]))
        ]
    if keep_links_of is not None:
        line = next((x for x in ordered if x["id"] == keep_links_of), None)
        if line is None:
            raise ValueError("no such line in this view")
        kept.sort(
            key=lambda k: (
                k["source"].get("file") or "",
                k["at"] or 0,
                k["target"].get("file") or "",
                k["relationship"],
            )
        )
        return {
            "format": VIEW_FORMAT,
            "level": "inside-evidence",
            "repo_url": repo_url,
            "snapshot_id": snapshot_id,
            "line": {
                key: line[key]
                for key in (
                    "id",
                    "from",
                    "to",
                    "kind",
                    "reads_as",
                    "links",
                    "relationships",
                )
            },
            "links": kept[:LINKS_PER_LINE],
            "total": len(kept),
            "complete": len(kept) <= LINKS_PER_LINE,
            "status": "succeeded",
        }
    return view


def _by_line(declaration):
    return (declaration.get("line") or 0, declaration["name"], declaration["id"])


def _site(endpoint):
    return {
        "name": endpoint.get("name"),
        "file": endpoint.get("file"),
        "line": endpoint.get("line"),
        "kind": endpoint.get("kind"),
    }


def _trail(component_id, component_name, root, scope_path, scope_chain, declared):
    """Where the view is, from the service map down: each step opens it."""
    trail = [{"name": "Services", "open": {}}]
    trail.append({"name": component_name, "open": {"component": component_id}})
    rest = (
        scope_path[len(root) + 1 :] if root and under(scope_path, root) else scope_path
    )
    if scope_path != root and rest:
        walked = root
        for segment in rest.split("/"):
            walked = join(walked, segment)
            trail.append(
                {"name": segment, "open": {"component": component_id, "path": walked}}
            )
    for declaration_id in reversed(scope_chain):
        trail.append(
            {
                "name": declared[declaration_id]["name"],
                "open": {
                    "component": component_id,
                    "path": scope_path,
                    "symbol": declaration_id,
                },
            }
        )
    return trail
