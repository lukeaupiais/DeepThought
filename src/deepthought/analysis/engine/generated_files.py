"""Which repository files are generated, by GitHub Linguist's rules.

The rules are go-enry's port of Linguist's ``generated.rb``
(``enry.IsGenerated``). They look at a file's name and content: generator
headers such as "Code generated ... DO NOT EDIT.", protobuf, gRPC and Thrift
outputs, minified or bundled JavaScript, source maps, lock files and so on.
The ``genfiles`` program in this package runs them. It is built with the Go
toolchain like ``gofacts``, its go-enry release pinned by its go.mod and
go.sum; an offline host installs it ahead with ``go install`` from that
directory as ``deepthought-genfiles``.

A repository's own ``linguist-generated`` attribute in ``.gitattributes``
overrides the rules, as it does on GitHub. It is read with ``git
check-attr`` when the workspace is a git work tree; outside one there are no
attributes to read.

``generated_files(root, paths)`` maps each generated path to how it was
decided: ``"linguist"`` or ``"gitattributes"``.
"""

from importlib import resources
import json
import os
import shutil
import subprocess
from pathlib import Path

from ..adapters.languages.go.facts import build

GENERATED_BY_LINGUIST = "linguist"
# Third-party code the repository carries (.yarn/releases/yarn-4.13.0.cjs):
# not the project's own, so, like generated code, skipped when oversize.
VENDORED_BY_LINGUIST = "linguist-vendored"
GENERATED_BY_ATTRIBUTES = "gitattributes"
# The package manager release a repository checks in and its configuration
# runs: Yarn's ``yarnPath`` in ``.yarnrc.yml`` names it, wherever it is kept
# (``yarn/releases/yarn-4.12.0.cjs`` as well as Linguist's
# ``.yarn/releases/``). Third-party code, like a vendored package.
VENDORED_BY_CONFIGURATION = "package-manager-release"


def _go():
    go = os.environ.get("DEEPTHOUGHT_GO") or shutil.which("go")
    if not go:
        raise RuntimeError(
            "Generated-file detection needs the Go toolchain (go on PATH or "
            "DEEPTHOUGHT_GO) to build genfiles"
        )
    return go


def _binary(timeout):
    """``DEEPTHOUGHT_GENFILES``, else ``deepthought-genfiles`` on PATH (an
    installation built ahead, as offline hosts need), else genfiles built
    into the cache, which downloads its pinned go-enry module once."""
    installed = os.environ.get("DEEPTHOUGHT_GENFILES") or shutil.which(
        "deepthought-genfiles"
    )
    if installed:
        return Path(installed)
    return build(
        _go(),
        timeout=timeout,
        program="genfiles",
        directory=resources.files(__package__).joinpath("native", "genfiles"),
    )[0]


def _linguist(root, paths, timeout):
    binary = _binary(timeout)
    completed = subprocess.run(
        [str(binary), str(root)],
        input=json.dumps(paths),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    result = json.loads(completed.stdout)
    # A genfiles installed before vendored detection answers with a bool.
    result = {
        p: {"generated": v, "vendored": False} if isinstance(v, bool) else v
        for p, v in result.items()
    }
    unreadable = {p: v for p, v in result.items() if not isinstance(v, dict)}
    if unreadable:
        path, message = sorted(unreadable.items())[0]
        raise ValueError(f"genfiles could not read {path}: {message}")
    return {
        path: GENERATED_BY_LINGUIST if found["generated"] else VENDORED_BY_LINGUIST
        for path, found in result.items()
        if found.get("generated") or found.get("vendored")
    }


def _attributes(root, paths, timeout):
    """{path: True or False} for paths whose linguist-generated attribute is
    set or unset in the work tree; paths it leaves unspecified are absent."""
    git = shutil.which("git")
    if not git or not paths:
        return {}
    inside = subprocess.run(
        [git, "-C", str(root), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return {}
    prefix = subprocess.run(
        [git, "-C", str(root), "rev-parse", "--show-prefix"],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    ).stdout.strip()
    completed = subprocess.run(
        [git, "-C", str(root), "check-attr", "-z", "--stdin", "linguist-generated"],
        input="\0".join(paths) + "\0",
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    fields = completed.stdout.split("\0")
    values = {}
    for index in range(0, len(fields) - 2, 3):
        path, _, value = fields[index : index + 3]
        path = path.removeprefix(prefix)
        if value in ("set", "true"):
            values[path] = True
        elif value in ("unset", "false"):
            values[path] = False
    return values


def _configured_releases(root, paths):
    """The ``paths`` that a ``.yarnrc.yml`` in one of their directories or
    above names as its ``yarnPath`` (relative to that file)."""
    import yaml

    found = set()
    read = {}
    for path in paths:
        parts = path.split("/")
        for depth in range(len(parts) - 1, -1, -1):
            folder = "/".join(parts[:depth])
            config = f"{folder}/.yarnrc.yml" if folder else ".yarnrc.yml"
            if config not in read:
                try:
                    loaded = yaml.safe_load((root / config).read_text("utf-8"))
                except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
                    loaded = None
                named = loaded.get("yarnPath") if isinstance(loaded, dict) else None
                read[config] = (
                    os.path.normpath(os.path.join(folder, named)).replace(os.sep, "/")
                    if isinstance(named, str) and not os.path.isabs(named)
                    else None
                )
            if read[config] == path:
                found.add(path)
                break
    return found


def generated_files(root, paths, *, timeout=300, vendored=False):
    """{path: how it was decided} for the generated or vendored ``paths``
    (relative, forward slashes) of ``root``: ``"linguist"`` (generated),
    ``"linguist-vendored"`` or ``"package-manager-release"`` (only with
    ``vendored``) or ``"gitattributes"``."""
    root = Path(root)
    paths = sorted(set(paths))
    if not paths:
        return {}
    decided = {
        path: how
        for path, how in _linguist(root, paths, timeout).items()
        if vendored or how == GENERATED_BY_LINGUIST
    }
    if vendored:
        for path in _configured_releases(root, paths):
            decided.setdefault(path, VENDORED_BY_CONFIGURATION)
    for path, generated in _attributes(root, paths, timeout).items():
        if generated:
            decided[path] = GENERATED_BY_ATTRIBUTES
        else:
            decided.pop(path, None)
    return dict(sorted(decided.items()))
