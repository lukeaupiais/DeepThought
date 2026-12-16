"""Reading a JavaScript project's package files and asking the npm registry
about packages, for the adapters that install a package's own tools."""

import json
from pathlib import Path, PurePosixPath
import os
import shutil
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


def package_version(package):
    """The version a package directory's package.json declares, or None."""
    try:
        return json.loads((package / "package.json").read_text("utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return None


def locate_package(package_name, pinned, variable, files, unavailable, environ):
    """(node, the directory of npm package ``package_name`` at version
    ``pinned``): ``$variable`` if set, else the package installed globally
    beside node at that version, else that version installed into the
    engine's cache. Raises ``unavailable`` (reading ``files`` needs it) when
    none can be had."""
    from .tool_provisioning import ToolInstallFailed, npm_package

    tool = f"{package_name}@{pinned}"
    environ = os.environ if environ is None else environ
    node = shutil.which("node", path=environ.get("PATH"))
    if node is None:
        raise unavailable(f"reading {files} files needs node and {tool}")
    configured = environ.get(variable)
    if configured:
        package = Path(configured)
        version = package_version(package)
        if version is None:
            raise unavailable(f"${variable} names no {tool} package: {package}")
    else:
        package = Path(node).resolve().parent.parent / "lib/node_modules" / package_name
        version = package_version(package)
        if version != pinned:
            try:
                installed = npm_package(package_name, pinned, environ)
            except ToolInstallFailed as error:
                raise unavailable(
                    f"reading {files} files needs {tool}: {error}"
                ) from None
            package = installed / "node_modules" / package_name
            version = package_version(package)
    if version != pinned:
        raise unavailable(f"{package_name} {version} found, {pinned} required")
    return node, package
