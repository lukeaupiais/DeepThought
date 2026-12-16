"""Run refactoring requests in a workspace and return them as one patch.

Each request goes to the engine a language plugin contributed for its file
and op. The engines write into the workspace; the patch is the difference
between the workspace before the first request and after the last, read
from two snapshots kept in a private git object store (the workspace's own
repository and index are never touched, and a workspace that is not a git
repository works the same). The workspace's ignore files are honoured, so
installed dependencies and build output stay out of the patch.
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .contributions import engine_for, formatters_for
from .generate import regenerate
from .model import REGENERATE, Outcome, Result


class GitMissing(RuntimeError):
    pass


def _git_binary():
    git = shutil.which("git")
    if git is None:
        raise GitMissing("git is required to record the edits as a patch")
    return git


def _git(store, root, *args, input=None):
    git = _git_binary()
    environment = {
        **os.environ,
        "GIT_DIR": store,
        "GIT_WORK_TREE": str(root),
        "GIT_INDEX_FILE": os.path.join(store, "snapshot-index"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    run = subprocess.run(
        [git, "-c", "core.autocrlf=false", "-c", "core.quotepath=false", *args],
        cwd=str(root),
        env=environment,
        input=input,
        capture_output=True,
        text=True,
        check=False,
    )
    if run.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {run.stderr.strip()}")
    return run.stdout


def _snapshot(store, root):
    _git(store, root, "add", "--all", "--", ".")
    return _git(store, root, "write-tree").strip()


_NOT_COPIED = (".git", "node_modules")


def _reformat(store, root, before):
    """Format each file the edits changed with the formatter its project
    keeps it in: the first whose output was the file's text before the
    edits. A file no formatter left unchanged keeps the edited text."""
    edited = _snapshot(store, root)
    changed = _git(
        store,
        root,
        "diff",
        "--name-only",
        "--no-renames",
        "--diff-filter=M",
        before,
        edited,
    )
    for name in filter(None, changed.split("\n")):
        kept = formatters_for(name)
        if not kept:
            continue
        original = _git(store, root, "show", f"{before}:{name}")
        path = Path(root) / name
        with open(path, encoding="utf-8", newline="") as handle:
            text = handle.read()
        for formatter in kept:
            if formatter.format(root, name, original) != original:
                continue
            formatted = formatter.format(root, name, text)
            if formatted is not None:
                with open(path, "w", encoding="utf-8", newline="") as handle:
                    handle.write(formatted)
            break


def run_on_copy(root, requests):
    """``run`` on a copy of the workspace at ``root``, which stays as it
    is. Installed packages (``node_modules``) are linked into the copy
    rather than copied: the engines read them, they never edit them."""
    root = Path(root)
    with tempfile.TemporaryDirectory(prefix="deepthought-workspace-") as scratch:
        copy = Path(scratch) / root.name
        linked = []

        def skip(directory, names):
            out = []
            for name in names:
                if name in _NOT_COPIED:
                    out.append(name)
                    if name == "node_modules":
                        linked.append(Path(directory) / name)
            return out

        shutil.copytree(root, copy, symlinks=True, ignore=skip)
        for source in linked:
            target = copy / source.relative_to(root)
            if not target.exists():
                target.symlink_to(source, target_is_directory=True)
        return run(copy, requests)


def run(root, requests):
    """Perform ``requests`` (``EditRequest``s) in order in the workspace at
    ``root``. A request no engine performs, or one its engine declines, is
    left out with the reason; the others still run. Returns a ``Result``."""
    outcomes = []
    with tempfile.TemporaryDirectory(prefix="deepthought-refactor-") as store:
        subprocess.run(
            [_git_binary(), "init", "--quiet", "--bare", store],
            capture_output=True,
            check=True,
        )
        before = _snapshot(store, root)
        for request in requests:
            if request.op == REGENERATE:
                outcomes.append((request, regenerate(root, request)))
                continue
            engine = engine_for(request.file, request.op)
            if engine is None:
                outcomes.append(
                    (
                        request,
                        Outcome(
                            False,
                            f"no refactoring tool performs "
                            f"{request.op} on {request.file}",
                        ),
                    )
                )
                continue
            missing = engine.available()
            if missing:
                outcomes.append((request, Outcome(False, f"{engine.tool}: {missing}")))
                continue
            try:
                outcome = engine.edit(root, request)
            except Exception as error:  # noqa: BLE001 - reported per request
                outcome = Outcome(False, f"{engine.tool} failed: {error}")
            outcomes.append((request, outcome))
        _reformat(store, root, before)
        after = _snapshot(store, root)
        patch = _git(store, root, "diff", "--no-color", "--binary", before, after)
        files = [
            f
            for f in _git(
                store, root, "diff", "--name-only", "--no-renames", before, after
            ).split("\n")
            if f
        ]
    return Result(patch=patch, outcomes=outcomes, files=files)
