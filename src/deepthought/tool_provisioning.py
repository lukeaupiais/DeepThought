"""Installing the engine's pinned tools into its cache.

The engine needs some tools at exact versions: Vue's parser
(``@vue/compiler-sfc``), Svelte's (``svelte``), Jelly (``@cs-au-dk/jelly``) and
Yarn 1 (``yarn``, which lists and installs Yarn workspaces). Each module that runs one looks for
it where it is configured or installed; when it is not there at the pinned
version, the engine installs it itself, with npm, into
``<cache>/tools`` (the cache is ``$DEEPTHOUGHT_CACHE``, else
``$XDG_CACHE_HOME/deepthought``, else ``~/.cache/deepthought``). An install
goes into a scratch directory beside its place and is renamed into place, so
a concurrent run never sees half of one. An install that cannot run (no npm,
no network, a failed build) raises ``ToolInstallFailed``: the engine
never goes on without a tool it needs.
"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .prisma_schema import _cache_directory

INSTALL_TIMEOUT = 900
_VERSION = re.compile(r"v?[0-9A-Za-z.+-]+")


class ToolInstallFailed(RuntimeError):
    """A pinned tool could not be installed."""


def tools_directory(environ=None):
    environ = os.environ if environ is None else environ
    return _cache_directory(environ) / "tools"


def _install(target, ready, command, environ, what, extra=None):
    """Run ``command`` (a function of the scratch directory) and rename the
    scratch directory to ``target``; ``ready(directory)`` says whether an
    install is complete."""
    if ready(target):
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = tempfile.mkdtemp(dir=target.parent, prefix=".install-")
    try:
        try:
            completed = subprocess.run(
                command(scratch),
                capture_output=True,
                text=True,
                timeout=INSTALL_TIMEOUT,
                env={**environ, **(extra(scratch) if extra else {})},
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ToolInstallFailed(f"installing {what} failed: {error}") from None
        if completed.returncode or not ready(Path(scratch)):
            raise ToolInstallFailed(
                f"installing {what} failed: "
                + (completed.stderr or completed.stdout).strip()[-600:]
            )
        try:
            os.replace(scratch, target)
        except OSError:
            # Another run installed it first.
            if not ready(target):
                raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return target


def npm_package(package, version, environ=None):
    """The directory holding ``node_modules/<package>`` at ``version``,
    installed with npm into the cache when missing."""
    environ = os.environ if environ is None else environ
    if not _VERSION.fullmatch(version):
        raise ToolInstallFailed(f"not a version: {version!r}")
    npm = shutil.which("npm", path=environ.get("PATH"))
    what = f"{package}@{version}"
    if npm is None:
        raise ToolInstallFailed(f"installing {what} needs npm, which is not on PATH")
    target = tools_directory(environ) / "npm" / package.replace("/", "__") / version

    def ready(directory):
        return (Path(directory) / "node_modules" / package / "package.json").is_file()

    return _install(
        target,
        ready,
        lambda scratch: [
            npm,
            "install",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "--no-save",
            "--no-package-lock",
            "--prefix",
            scratch,
            what,
        ],
        environ,
        what,
    )


YARN_PACKAGE = "yarn"
YARN_VERSION = "1.22.22"


def _version(binary, environ):
    try:
        return subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=60,
            env={**environ},
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def locate_yarn(environ=None):
    """The ``yarn`` executable at ``YARN_VERSION``: PATH's when it is that
    version, else the one the engine installs into its cache. scip-typescript
    lists a Yarn workspace's packages with it (``yarn workspaces info``, a
    Yarn 1 command), and a ``yarn.lock`` without ``__metadata`` is installed
    with it. Raises ``ToolInstallFailed`` when it cannot be had."""
    environ = os.environ if environ is None else environ
    on_path = shutil.which("yarn", path=environ.get("PATH"))
    if on_path and _version(on_path, environ) == YARN_VERSION:
        return Path(on_path)
    installed = npm_package(YARN_PACKAGE, YARN_VERSION, environ)
    found = installed / "node_modules" / YARN_PACKAGE / "bin" / "yarn"
    version = _version(found, environ)
    if version != YARN_VERSION:
        raise ToolInstallFailed(
            f"{found} is Yarn {version or 'of unknown version'}, "
            f"{YARN_VERSION} is required"
        )
    return found
