"""Reading a JavaScript project's package files and asking the npm registry
about packages, for the adapters that install a package's own tools."""

import json
from pathlib import Path, PurePosixPath
import subprocess

NPM_TIMEOUT = 300


def read_json(path):
    """The JSON document at ``path``, or None when it cannot be read."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def enclosing_directories(root, file):
    """The folder of ``file`` (relative to ``root``) and each folder above
    it, up to and including ``root``: where a package that holds the file
    can be declared or installed."""
    root = Path(root)
    directory = root / PurePosixPath(file).parent
    while True:
        yield directory
        if directory == root or root not in directory.parents:
            return
        directory = directory.parent


def npm_view(npm, spec, *fields, environ, timeout=NPM_TIMEOUT):
    """``npm view spec fields --json``, decoded; RuntimeError when npm
    fails or prints nothing."""
    completed = subprocess.run(
        [npm, "view", spec, *fields, "--json"],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=environ,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        raise RuntimeError(f"npm view {spec} failed: {completed.stderr.strip()[:300]}")
    return json.loads(completed.stdout)
