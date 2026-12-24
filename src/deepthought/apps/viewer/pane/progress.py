"""Which steps of the plan the working copy already carries out.

The page ticks a step off as its code is written. This is the quick reading
of a diff against the commit the plan was made on, not the plan check: the
agent's ``checkPlanImplementation`` says what is missing or was not planned.

A step is written once the diff touches what it names:

- code: a changed line lies in the declaration;
- a table or another contract: a change in a file declaring it (or a new file
  beside one, a migration) has the contract's name in it;
- a whole file: the diff edits it, or adds it when it is new;
- something else new: an added line has its name in it.

It reads line ranges and whole words only, so it is the same for every
language.
"""

import re

from deepthought.planning.edit_check import parse_diff


def _word(name):
    tail = re.split(r"[.:/#]", name or "")[-1]
    return re.compile(rf"(?<!\w){re.escape(tail)}(?!\w)") if tail else None


def _hunks(diff):
    """``{path: [(every line of the hunk, its added lines)]}`` of the edited
    files, by new path; and the paths of new files."""
    out, created, path, hunk, old = {}, set(), None, None, None
    for line in diff.splitlines():
        if (
            hunk is None
            or not line.startswith((" ", "+", "-", "\\"))
            or (line.startswith("--- ") and hunk[2] <= 0)
        ):
            hunk = None
            if line.startswith("--- "):
                old = line[4:].split("\t")[0]
            elif line.startswith("+++ "):
                new = line[4:].split("\t")[0]
                path = (old if new == "/dev/null" else new)[2:]
                if old == "/dev/null":
                    created.add(path)
            elif line.startswith("@@") and path:
                size = re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)
                left = sum(int(n) if n else 1 for n in size.groups()) if size else 0
                hunk = ([], [], left)
                out.setdefault(path, []).append(hunk[:2])
            continue
        if line.startswith("\\"):
            continue
        hunk[0].append(line[1:])
        if line.startswith("+"):
            hunk[1].append(line[1:])
        hunk = (*hunk[:2], hunk[2] - (2 if line.startswith(" ") else 1))
    return out, created


def written(nodes, diff, spans, declared):
    """The ids of the steps ``diff`` carries out.

    ``nodes`` pairs a step id with what its layer node is
    (``{"key", "role", "name", "file", "line"}``, and ``new_file`` the path of
    a file the step adds as a whole); ``spans`` gives the first and last line
    of a node's declaration, by key; ``declared`` the files declaring a
    contract, by key."""
    if not (diff or "").strip():
        return set()
    changed = {}
    for edit in parse_diff(diff):
        if edit.old_path:
            changed[edit.old_path] = [
                (r["start"], r["end"], r["inside"]) for r in edit.changed_lines()
            ]
    hunks, created = _hunks(diff)
    done = set()
    for step, node in nodes:
        if step is None or step in done:
            continue
        name = _word(node.get("name"))
        if node.get("new_file"):
            hit = node["new_file"] in hunks or node["new_file"] in created
        elif node["key"] not in declared and node.get("name") == node.get("file"):
            hit = node.get("file") in hunks
        elif node["role"] == "added":
            hit = name and any(
                name.search(line)
                for held in hunks.values()
                for _, added in held
                for line in added
            )
        elif node["key"] in declared:
            files = declared[node["key"]]
            beside = {f.rpartition("/")[0] for f in files}
            hit = name and any(
                any(name.search(line) for line in lines)
                for path, held in hunks.items()
                if path in files
                or (path in created and path.rpartition("/")[0] in beside)
                for lines, _ in held
            )
        else:
            first, last = spans.get(node["key"]) or (node.get("line"),) * 2
            hit = first is not None and any(
                (first <= start and end <= last)
                if inside
                else (start <= last and end >= first)
                for start, end, inside in changed.get(node.get("file"), ())
            )
        if hit:
            done.add(step)
    return done
