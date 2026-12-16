"""Packages a workspace's member list leaves out while it lists their siblings.

A workspace names its member packages in one list: ``workspaces`` in a
package.json, ``packages`` in pnpm-workspace.yaml, ``members`` (and
``exclude``) of a Cargo ``[workspace]`` or a uv ``[tool.uv.workspace]``, the
``use`` directives of go.work. A package added beside listed ones but not
added to the list is not built, installed or tested with the workspace,
and forgetting the list is a common follow-up fix.

A package counts as left out when its directory lies under the workspace
root, holds a manifest of the workspace's kind, no member pattern matches
it, no exclusion names it, and the same list does match a package in the
same parent directory below the root. Without such a sibling the list says
nothing about the directory (an example or a fixture kept apart on purpose),
so it is not reported; folders straight under the root share nothing but
the root, so they never count as siblings.

Each format is read as its tool documents it: ``*`` matches one path
segment, ``**`` any number, ``!`` excludes (npm, pnpm and yarn globs);
Cargo and uv members are globs with separate excludes; go.work names
directories.
"""

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class LeftOut:
    root: str  # the package's directory
    kind: str  # the component kind (manifest family)
    workspace: str  # the file holding the member list
    siblings: tuple  # listed package directories beside it


def _pattern(glob):
    """A regular expression for a workspace glob over a directory path."""
    glob = glob.strip().strip("/")
    glob = glob.removeprefix("./")
    out = []
    i = 0
    while i < len(glob):
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
            if glob.startswith("/", i):
                out[-1] = "(?:.*/)?"
                i += 1
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def _toml(text):
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
        import tomli as tomllib
    try:
        return tomllib.loads(text)
    except Exception:  # noqa: BLE001 - an unreadable manifest lists nothing
        return {}


def _strings(value):
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def member_lists(files):
    """``[(file, kind, includes, excludes)]`` of the workspace member lists
    in ``files`` ({repository path: text}). ``includes`` and ``excludes``
    are globs relative to the file's directory."""
    found = []
    for path, text in sorted(files.items()):
        name = PurePosixPath(path).name
        includes, excludes, kind = [], [], None
        if name == "package.json":
            try:
                data = json.loads(text)
            except ValueError:
                continue
            spaces = data.get("workspaces") if isinstance(data, dict) else None
            if isinstance(spaces, dict):
                spaces = spaces.get("packages")
            kind, globs = "node_package", _strings(spaces)
        elif name == "pnpm-workspace.yaml":
            try:
                import yaml

                data = yaml.safe_load(text)
            except Exception:  # noqa: BLE001, S112 - an unreadable list lists nothing
                continue
            kind = "node_package"
            globs = _strings(data.get("packages") if isinstance(data, dict) else None)
        elif name == "Cargo.toml":
            table = _toml(text).get("workspace")
            if not isinstance(table, dict):
                continue
            kind, globs = "cargo_package", _strings(table.get("members"))
            excludes = _strings(table.get("exclude"))
        elif name == "pyproject.toml":
            table = _toml(text).get("tool", {}).get("uv", {}).get("workspace")
            if not isinstance(table, dict):
                continue
            kind, globs = "python_project", _strings(table.get("members"))
            excludes = _strings(table.get("exclude"))
        elif name == "go.work":
            kind = "go_module"
            globs = re.findall(
                r"^\s*(?:use\s+)?(\.[^\s()]*)\s*$",
                "\n".join(
                    line
                    for line in text.splitlines()
                    if not line.strip().startswith("//")
                ),
                re.MULTILINE,
            )
        else:
            continue
        for glob in globs:
            (excludes if glob.startswith("!") else includes).append(glob.lstrip("!"))
        if includes:
            found.append((path, kind, includes, excludes))
    return found


def left_out(files, packages):
    """The packages the member lists of ``files`` leave out beside listed
    siblings. ``packages``: [(directory, kind)] of every package root."""
    out = []
    for path, kind, includes, excludes in member_lists(files):
        base = str(PurePosixPath(path).parent)
        base = "" if base == "." else base
        prefix = base + "/" if base else ""
        include = [_pattern(g) for g in includes]
        exclude = [_pattern(g) for g in excludes]
        listed, unlisted = set(), []
        for directory, package_kind in packages:
            if package_kind != kind or directory == base:
                continue
            if not directory.startswith(prefix):
                continue
            relative = directory[len(prefix) :]
            if any(p.match(relative) for p in exclude):
                continue
            if any(p.match(relative) for p in include):
                listed.add(directory)
            else:
                unlisted.append(directory)
        for directory in sorted(unlisted):
            parent = str(PurePosixPath(directory).parent)
            if parent == (base or "."):
                # Folders straight under the workspace root share nothing
                # but the root: tools and configuration sit there too.
                continue
            siblings = sorted(
                d for d in listed if str(PurePosixPath(d).parent) == parent
            )
            if siblings:
                out.append(LeftOut(directory, kind, path, tuple(siblings)))
    return out
