"""The project's declared JavaScript and TypeScript packages, for scip-typescript.

The TypeScript compiler types a call into a package only when the package's
declarations are in ``node_modules``. When the workspace declares packages
and has no ``node_modules``, the workspace's sources are copied to a scratch
directory and its package manager installs there, with install scripts off,
so no package's code runs and the workspace is left as it was. The manager
follows the lockfile: ``pnpm-lock.yaml`` pnpm, ``bun.lock`` or ``bun.lockb``
bun, ``yarn.lock`` Yarn (Yarn 2 and later as the project's own release, with
the node-modules linker), ``npm-shrinkwrap.json`` or ``package-lock.json``
``npm ci``, otherwise ``npm install``. They read their
usual configuration (``.npmrc``, ``npm_config_registry``), so a mirror works.
``npm ci`` first fetches every pinned tarball from the configured registry
(``--replace-registry-host=always``; the lockfile's integrity hashes still
check each one), then, if that fails, from the hosts the lockfile names.
A workspace that already has ``node_modules`` is indexed as it is; in a
copy, a directory that already has ``node_modules`` links to it.

After an install, each declared package that ships no declarations gets
its DefinitelyTyped package (``@types/<name>``), as the TypeScript language
server's automatic type acquisition gives one: without it the compiler
types no call into a plain JavaScript package (``express``, ``koa-router``),
so the index names no library method there. Which packages DefinitelyTyped
has, and the version of each for the compiler scip-typescript runs, comes
from the pinned ``types-registry`` package (``TYPES_REGISTRY_VERSION``),
which the engine installs into its cache; the versions it names are
installed exactly, with npm, scripts off, into a scratch prefix and moved
into ``node_modules`` where nothing is there yet. A failed acquisition is
recorded on the install (``types``) and makes the run ``partial``.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

# A directory's lockfile, in the order one is chosen, and the command that
# installs exactly what it pins without running any package's scripts.
LOCKFILES = (
    ("pnpm-lock.yaml", "pnpm", ["install", "--frozen-lockfile", "--ignore-scripts"]),
    ("bun.lock", "bun", ["install", "--frozen-lockfile", "--ignore-scripts"]),
    ("bun.lockb", "bun", ["install", "--frozen-lockfile", "--ignore-scripts"]),
    (
        "yarn.lock",
        "yarn",
        ["install", "--frozen-lockfile", "--ignore-scripts", "--ignore-engines"],
    ),
    (
        "npm-shrinkwrap.json",
        "npm",
        ["ci", "--ignore-scripts", "--no-audit", "--no-fund"],
    ),
    (
        "package-lock.json",
        "npm",
        ["ci", "--ignore-scripts", "--no-audit", "--no-fund"],
    ),
)
# Yarn 2 and later (a yarn.lock with __metadata): --immutable keeps the
# lockfile, skip-build and enableScripts run no package's scripts, and the
# node-modules linker writes node_modules instead of Plug'n'Play, which the
# TypeScript compiler cannot read. A repository's constraints
# (yarn.config.cjs, enableConstraintsChecks) are its own policy, such as
# a demand for one exact Node release, and are not checked: they
# change nothing installed.
YARN_BERRY = ["install", "--immutable", "--mode=skip-build"]
# The same install allowed to update the lockfile, for a copy whose
# package.json pins a stand-in for a release the registry withdrew.
YARN_BERRY_RELOCK = ["install", "--mode=skip-build"]
YARN_BERRY_RELOCK_ENVIRONMENT = {
    "YARN_ENABLE_IMMUTABLE_INSTALLS": "false",
    "YARN_ENABLE_HARDENED_MODE": "false",
}
YARN_BERRY_ENVIRONMENT = {
    "YARN_ENABLE_CONSTRAINTS_CHECKS": "false",
    "YARN_NODE_LINKER": "node-modules",
    "YARN_ENABLE_SCRIPTS": "false",
    "YARN_ENABLE_TELEMETRY": "0",
    "YARN_ENABLE_GLOBAL_CACHE": "false",
    "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
}
NO_LOCKFILE = (
    "npm",
    ["install", "--ignore-scripts", "--no-audit", "--no-fund", "--no-package-lock"],
)
_COPY_SKIP = {".git", ".hg", ".svn", "node_modules"}
# Installs that may update the lockfile, for a copy whose package.json no
# longer matches it.
_UNFROZEN = {
    "pnpm": ["install", "--no-frozen-lockfile", "--ignore-scripts"],
    "yarn": ["install", "--ignore-scripts", "--ignore-engines"],
    "bun": ["install", "--ignore-scripts"],
    "npm": ["install", "--ignore-scripts", "--no-audit", "--no-fund"],
}

# DefinitelyTyped's package list, pinned, and the compiler release whose
# dist-tag picks each package's version (scip-typescript 0.6.2 runs
# TypeScript 6.0); a package without that tag takes its latest version.
TYPES_REGISTRY_VERSION = "0.1.794"
TYPES_TAG = "ts6.0"


_DEPENDENCY_KEYS = (
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
)


def _package(directory):
    try:
        package = json.loads((Path(directory) / "package.json").read_text())
    except (OSError, ValueError):
        return None
    return package if isinstance(package, dict) else None


def _declares(package):
    return package is not None and any(package.get(k) for k in _DEPENDENCY_KEYS)


def declares_packages(root):
    """Whether any package.json outside node_modules declares a dependency."""
    for directory, names, filenames in os.walk(root):
        names[:] = [n for n in names if n not in _COPY_SKIP and not n.startswith(".")]
        if "package.json" in filenames and _declares(_package(directory)):
            return True
    return False


def _managers(directory):
    """The installs to try in a directory, in order: one per lockfile it
    holds (a stale lockfile fails its frozen install, and the next one is
    tried); when it holds none, the unfrozen install of the manager the
    project declares (``_declared_manager``), else ``npm install``."""
    found = []
    for lockfile, manager, arguments in LOCKFILES:
        if (Path(directory) / lockfile).is_file():
            if lockfile == "yarn.lock" and _yarn_berry(directory):
                found.append(("yarn", YARN_BERRY, lockfile))
            elif manager == "npm":
                # A lockfile may pin tarballs to a mirror that is gone or
                # unreachable (nestjs-realworld pins 194 to one, and npm
                # retries it until the install times out). The configured
                # registry serves the same bytes, checked against the
                # lockfile's integrity hashes; the lockfile's own hosts
                # are tried next, for packages only a private host has.
                found.append(
                    (manager, [*arguments, "--replace-registry-host=always"], lockfile)
                )
                found.append((manager, arguments, lockfile))
            elif manager == "pnpm" and _pins_pnpm(directory):
                # The release the project pins writes and reads its own
                # lockfile format (pnpm 11 and later write a second YAML
                # document that pnpm 10 calls broken); pnpm downloads it
                # from the configured registry. The pnpm on PATH is tried
                # next, for a pinned release that cannot be fetched.
                found.append((manager, [*arguments, _PINNED_PNPM], lockfile))
                found.append((manager, arguments, lockfile))
            else:
                found.append((manager, arguments, lockfile))
    return found or _without_lockfile(directory)


def _without_lockfile(directory):
    """The installs to try in a directory without a lockfile: the manager
    the project declares, allowed to write a lockfile (npm stops on the
    ``workspace:`` ranges pnpm, Yarn and Bun workspaces use), else npm."""
    declared = _declared_manager(directory)
    if declared == "pnpm":
        unfrozen = _UNFROZEN["pnpm"]
        if _pins_pnpm(directory):
            # The release the project pins first, then the pnpm on PATH.
            return [("pnpm", [*unfrozen, _PINNED_PNPM], None), ("pnpm", unfrozen, None)]
        return [("pnpm", unfrozen, None)]
    if declared == "yarn":
        if _declared_release(directory, "yarn") >= 2:
            return [("yarn", YARN_BERRY_RELOCK, None)]
        return [("yarn", _UNFROZEN["yarn"], None)]
    if declared == "bun":
        return [("bun", _UNFROZEN["bun"], None)]
    return [(*NO_LOCKFILE, None)]


def _declared_manager(directory):
    """The package manager the project declares: package.json's
    ``packageManager`` (``pnpm@10.1.0``, ``yarn@4.5.0``, ``bun@1.1.0``,
    ``npm@10.0.0``), else pnpm for a directory holding
    pnpm-workspace.yaml; None when it declares none."""
    pinned = (_package(directory) or {}).get("packageManager")
    if isinstance(pinned, str):
        name = pinned.partition("@")[0].strip()
        if name in _UNFROZEN:
            return name
    if (Path(directory) / "pnpm-workspace.yaml").is_file():
        return "pnpm"
    return None


def _declared_release(directory, manager):
    """The major release of ``manager`` package.json's packageManager pins,
    0 when it pins none."""
    pinned = (_package(directory) or {}).get("packageManager")
    if not isinstance(pinned, str) or not pinned.startswith(f"{manager}@"):
        return 0
    major = pinned.partition("@")[2].split(".", 1)[0]
    return int(major) if major.isdigit() else 0


# pnpm's setting to run the release ``packageManager`` names.
_PINNED_PNPM = "--config.manage-package-manager-versions=true"


# An exact release: engines.pnpm "12.3.4" (or "=12.3.4", "v12.3.4").
_EXACT_RELEASE = re.compile(r"^[=v]?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$")


def _engines_release(directory, manager):
    """The exact release of ``manager`` the package.json's engines field
    demands, or None. pnpm refuses to install a project whose
    engines.pnpm its own release does not meet, whatever engine-strict
    says."""
    engines = (_package(directory) or {}).get("engines")
    wanted = engines.get(manager) if isinstance(engines, dict) else None
    found = _EXACT_RELEASE.match(wanted.strip()) if isinstance(wanted, str) else None
    return found.group(1) if found else None


def pnpm_release(directory):
    """The pnpm release to run in a workspace whose package.json demands one
    through engines.pnpm: the exact release named there, else (a range) the
    release its packageManager pins, which the project runs; None when
    engines does not name pnpm or no release is fixed."""
    exact = _engines_release(directory, "pnpm")
    if exact is not None:
        return exact
    package = _package(directory) or {}
    engines = package.get("engines")
    if not isinstance(engines, dict) or not isinstance(engines.get("pnpm"), str):
        return None
    pinned = package.get("packageManager")
    if isinstance(pinned, str) and pinned.startswith("pnpm@"):
        found = _EXACT_RELEASE.match(pinned[5:].split("+", 1)[0])
        return found.group(1) if found else None
    return None


def _corepack_environment(environ):
    """Settings for corepack: no prompt, and the package managers'
    releases fetched from the configured npm registry (corepack fetches
    Yarn 2 and later from repo.yarnpkg.com otherwise, a host a network
    that serves the registry may not reach)."""
    registry = (
        environ.get("COREPACK_NPM_REGISTRY")
        or environ.get("npm_config_registry")
        or environ.get("NPM_CONFIG_REGISTRY")
        or "https://registry.npmjs.org"
    )
    return {"COREPACK_ENABLE_DOWNLOAD_PROMPT": "0", "COREPACK_NPM_REGISTRY": registry}


def _pins_pnpm(directory):
    pinned = (_package(directory) or {}).get("packageManager")
    return isinstance(pinned, str) and pinned.startswith("pnpm@")


def _unfrozen(manager, arguments):
    """The install of ``manager`` that may update the lockfile, run by the
    same release as ``arguments``."""
    return _UNFROZEN[manager] + [a for a in arguments if a == _PINNED_PNPM]


def _no_scripts():
    """Settings that keep every package's scripts from running.

    npm runs a ``file:`` dependency's ``prepare`` script even with
    ``--ignore-scripts`` (npm 10.9); a shell that does nothing makes any
    script npm still starts a no-op."""
    settings = {
        "CI": "1",
        "npm_config_ignore_scripts": "true",
        # pnpm runs the release packageManager names only on the try that
        # asks for it (``_PINNED_PNPM``); otherwise the pnpm on PATH installs.
        "npm_config_manage_package_manager_versions": "false",
        # A repository's engines (engine-strict in its .npmrc) name the
        # Node release it runs on; installing its declarations does not
        # need that release, so a mismatch never stops the install.
        "npm_config_engine_strict": "false",
    }
    noop = shutil.which("true")
    if noop is not None:
        settings["npm_config_script_shell"] = noop
    return settings


def _settings(manager, environment):
    """``environment`` with each ``npm_config_*`` setting also given as
    ``pnpm_config_*`` for pnpm: pnpm 11 and later read only their own
    prefix, so a configured registry or an off switch for scripts would
    not reach the release a project pins."""
    if manager != "pnpm":
        return environment
    prefix = "npm_config_"
    mirrored = {
        "pnpm_config_" + key[len(prefix) :]: value
        for key, value in environment.items()
        if key.lower().startswith(prefix)
    }
    return {**mirrored, **environment}


def _yarn_berry(directory):
    try:
        with open(Path(directory) / "yarn.lock", encoding="utf-8") as lockfile:
            head = lockfile.read(4096)
    except (OSError, UnicodeDecodeError):
        return False
    return "\n__metadata:" in "\n" + head


def _yarn_berry_command(directory, environ):
    """The project's own Yarn: the release ``.yarnrc.yml`` names, else the
    version ``packageManager`` names, through corepack."""
    try:
        rc = (Path(directory) / ".yarnrc.yml").read_text()
    except (OSError, UnicodeDecodeError):
        rc = ""
    for line in rc.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "yarnPath" and value.strip():
            release = Path(directory) / value.strip().strip("\"'")
            node = shutil.which("node", path=environ.get("PATH"))
            if release.is_file() and node:
                return [node, str(release)]
    corepack = shutil.which("corepack", path=environ.get("PATH"))
    return [corepack, "yarn"] if corepack else None


def install_directories(root):
    """Workspace-relative directories to install in, in a fixed order.

    Each directory with a lockfile, and each directory whose package.json
    declares packages, except one inside a directory that installs it: a
    workspace root (``workspaces`` in its package.json, or a
    ``pnpm-workspace.yaml`` with ``packages``) installs its packages from
    there, and a directory with a lockfile installs those below it that have
    no lockfile of their own. A repository of packages that are not workspaces, with no
    lockfile, so installs each package where it is. A lockfile counts only
    beside a package.json. An npm lockfile in a directory that is not a
    workspace root installs that directory alone, so a project below it with
    its own lockfile (an app kept in a subdirectory) installs where it is."""
    root = Path(root)
    found, covering = [], []
    for directory, names, filenames in os.walk(root):
        names[:] = sorted(
            n for n in names if n not in _COPY_SKIP and not n.startswith(".")
        )
        relative = Path(directory).relative_to(root).as_posix()
        # A lockfile without a package.json beside it installs nothing.
        lockfiles = (
            [name for name, _, _ in LOCKFILES if name in filenames]
            if "package.json" in filenames
            else []
        )
        locked = bool(lockfiles)
        if any(
            (relative.startswith(d + "/") or d == ".") and (everything or not locked)
            for d, everything in covering
        ):
            continue
        package = _package(directory) if "package.json" in filenames else None
        workspace = (
            "pnpm-workspace.yaml" in filenames and pnpm_workspace(directory)
        ) or bool(workspace_patterns(package))
        if locked or workspace or _declares(package):
            found.append(relative)
        if locked or workspace:
            covering.append((relative, workspace))
    return found


def workspace_patterns(package):
    """The member packages a package.json's ``workspaces`` names: a list of
    patterns, or an object's ``packages`` list (Yarn's form, beside
    ``nohoist``). An object without ``packages`` (``nohoist`` alone) names
    none, and its folder is no workspace root."""
    if not isinstance(package, dict):
        return []
    listed = package.get("workspaces")
    if isinstance(listed, dict):
        listed = listed.get("packages")
    if not isinstance(listed, list):
        return []
    return [p for p in listed if isinstance(p, str) and p]


def pnpm_workspace(directory):
    """Whether ``directory`` is a pnpm workspace root: its
    pnpm-workspace.yaml names member packages. Without a
    ``packages`` list it configures the root project alone (overrides,
    settings), and a project below it installs where it is."""
    try:
        text = (Path(directory) / "pnpm-workspace.yaml").read_text()
    except (OSError, UnicodeDecodeError):
        return False
    return any(re.match(r"packages\s*:", line) for line in text.splitlines())


def prepare_once(root, directory, *, environ=None, timeout=600):
    """``prepare`` the workspace's packages into ``directory`` once: a later
    call with the same directory (another tool of the same run) gets what
    the first installed."""
    directory = Path(directory)
    record = directory / "typescript-packages.json"
    if record.is_file():
        return json.loads(record.read_text())
    target = directory / "typescript-packages"
    target.mkdir(parents=True, exist_ok=True)
    prepared = prepare(root, target, environ=environ, timeout=timeout)
    record.write_text(json.dumps(prepared))
    return prepared


def prepare(root, scratch, *, environ=None, timeout=600):
    """The directory scip-typescript should index, and what was installed.

    Returns ``{"status", "root", "installs", "packages", "detail"}``.
    ``status`` is ``none`` (nothing declared), ``present`` (node_modules is
    already where every install would put it), ``installed``, ``partial``
    (some directories' installs failed) or ``failed``. ``root`` is the
    workspace, or the scratch copy the packages were installed into;
    ``installs`` names each directory's manager, command, lockfile digest and
    outcome.
    """
    root = Path(root)
    outcome = {
        "status": "none",
        "root": str(root),
        "installs": [],
        "packages": 0,
        "detail": None,
    }
    directories = install_directories(root)
    if not directories or not declares_packages(root):
        return outcome
    if all((root / d / "node_modules").is_dir() for d in directories):
        outcome["status"] = "present"
        return outcome
    env = dict(os.environ if environ is None else environ)
    copy = Path(scratch) / "workspace"
    shutil.copytree(
        root,
        copy,
        symlinks=True,
        ignore=lambda _directory, names: [n for n in names if n in _COPY_SKIP],
    )
    # npm refuses pnpm's and Yarn's link:, the same symlink as its file:.
    outcome["rewritten_links"] = npm_link_dependencies(copy, directories)
    # Siblings a file: dependency installs from their unbuilt output.
    outcome["materialized_outputs"] = materialize_file_dependencies(
        root, copy, env, timeout
    )
    # A file: dependency on what nothing in the workspace provides (a
    # build's tarball) is left out, so the rest installs.
    outcome["dropped_dependencies"] = drop_missing_file_dependencies(copy)
    for relative in directories:
        installed = root / relative / "node_modules"
        if installed.is_dir():
            # Packages already installed in the workspace are used as they
            # are, as a workspace with node_modules everywhere is; the copy
            # skipped them.
            (copy / relative / "node_modules").symlink_to(
                installed.resolve(), target_is_directory=True
            )
            outcome["installs"].append(
                {
                    "directory": relative,
                    "status": "installed",
                    "manager": None,
                    "command": None,
                    "lockfile": None,
                    "lockfile_sha256": None,
                    "source": "workspace",
                }
            )
            continue
        attempts = []
        managers = _managers(root / relative)
        # A frozen install refuses a lockfile that no longer matches its
        # package.json (a dependency added without relocking, or one left
        # out above), so the last try updates the copy's lockfile, keeping
        # every version it still pins.
        frozen = len(managers)
        managers = managers + [
            (manager, _unfrozen(manager, arguments), lockfile)
            for manager, arguments, lockfile in managers[:1]
            if lockfile is not None
            and manager in _UNFROZEN
            and not (lockfile == "yarn.lock" and _yarn_berry(root / relative))
        ]
        if managers[-1][0] == "npm":
            # npm 7 and later stop on a peer dependency range no installed
            # release meets (ERESOLVE) before installing anything; npm 6
            # warned and installed, as --legacy-peer-deps does.
            manager, arguments, lockfile = managers[-1]
            managers.append((manager, [*arguments, "--legacy-peer-deps"], lockfile))
        for tried, (manager, arguments, lockfile) in enumerate(managers):
            if tried >= frozen and any(a.get("timed_out") for a in attempts):
                # An install that timed out fetching would time out again.
                break
            install = _install(
                root, copy, relative, manager, arguments, lockfile, env, timeout
            )
            if install["status"] == "installed":
                break
            attempts.append(install)
            # A failed install may leave a partial node_modules behind.
            shutil.rmtree(copy / relative / "node_modules", ignore_errors=True)
        if install["status"] != "installed":
            # A direct dependency on a URL or git host the installs could
            # not fetch is left out, and the rest installs without it.
            unreachable = drop_unreachable_dependencies(
                copy,
                relative,
                {u for a in attempts for u in a.get("unreachable", ())},
                env,
            )
            outcome.setdefault("unreachable_dependencies", []).extend(unreachable)
            for manager, arguments, lockfile in managers[:1] if unreachable else ():
                if manager not in _UNFROZEN or (
                    lockfile == "yarn.lock" and _yarn_berry(root / relative)
                ):
                    continue
                install = _install(
                    root,
                    copy,
                    relative,
                    manager,
                    _unfrozen(manager, arguments),
                    lockfile,
                    env,
                    timeout,
                )
                if install["status"] != "installed":
                    attempts.append(install)
                    shutil.rmtree(copy / relative / "node_modules", ignore_errors=True)
        if install["status"] != "installed" and attempts:
            # A pinned release the registry has withdrawn gets a stand-in
            # from the same compatible line, and the rest installs as pinned.
            install = _install_around_withdrawn(
                root, copy, relative, managers[0], attempts, env, timeout, outcome
            )
        if install["status"] == "installed" and attempts:
            install["failed_attempts"] = [
                {k: a.get(k) for k in ("lockfile", "manager", "detail")}
                for a in attempts
            ]
        outcome["installs"].append(install)
    succeeded = [i for i in outcome["installs"] if i["status"] == "installed"]
    for install in succeeded:
        if install.get("source") != "workspace":
            install["types"] = acquire_types(copy / install["directory"], env, timeout)
    # Why each install that failed did, in one line each: a receipt keeps
    # this, not the managers' output.
    reasons = [
        f"{i['directory']} ({i.get('manager') or 'no manager'}): "
        + _last_line(i.get("detail"))
        for i in outcome["installs"]
        if i["status"] != "installed"
    ]
    reasons += [
        f"{d['package']}: {d['name']} "
        + (
            f"installed as registry release {d['substitute']}"
            if d.get("substitute")
            else "left out"
        )
        + f", {d['location']} unreachable"
        for d in outcome.get("unreachable_dependencies", ())
    ]
    reasons += [
        f"{d['directory']}: {d['name']} {d['version']} withdrawn from the"
        f" registry, installed as {d['substitute']}"
        for d in outcome.get("withdrawn_releases", ())
    ]
    if reasons:
        outcome["reason"] = "; ".join(reasons)
    if not succeeded:
        outcome["status"] = "failed"
        outcome["detail"] = "; ".join(
            f"{i['directory']}: {i.get('detail', '')[-300:]}"
            for i in outcome["installs"]
        )
        # The copy holds every source and any node_modules the workspace
        # already had, so the indexer reads the same files there, and
        # configurations nothing installed can get stand-ins in it without
        # touching the workspace.
        outcome["root"] = str(copy)
        return outcome
    if (
        len(succeeded) < len(outcome["installs"])
        # A registry release that stood in leaves nothing missing.
        or any(
            not d.get("substitute") for d in outcome.get("unreachable_dependencies", ())
        )
        or any(i.get("types", {}).get("status") == "failed" for i in succeeded)
    ):
        outcome["status"] = "partial"
    else:
        outcome["status"] = "installed"
    outcome["root"] = str(copy)
    # Sibling packages imported through their unbuilt output resolve to
    # their source in the copy.
    outcome["linked_outputs"] = link_unbuilt_outputs(root, copy, env, timeout)
    # Entry points a bundler writes (no outDir mirrors the source) get a
    # declaration that re-exports the source file of the same subpath.
    outcome["entry_stubs"] = stub_unbuilt_entries(root, copy)
    outcome["packages"] = sum(
        _count(copy / i["directory"] / "node_modules") for i in succeeded
    )
    return outcome


def _install_around_withdrawn(
    root, copy, relative, first, attempts, env, timeout, outcome
):
    """Retry a failed install with each release the attempts report
    withdrawn pinned to its stand-in (``pin_withdrawn_releases``); the
    last failed attempt when there is none or the retry fails too."""
    manager, arguments, lockfile = first
    withdrawn = sorted(
        {
            r
            for a in attempts
            for r in a.get("withdrawn") or withdrawn_releases(a.get("detail") or "")
        }
    )
    berry = arguments is YARN_BERRY
    if not withdrawn or lockfile is None or (not berry and manager not in _UNFROZEN):
        return attempts[-1]
    pinned = pin_withdrawn_releases(
        copy / relative, manager, berry, withdrawn, env, lockfile=lockfile
    )
    if not pinned:
        return attempts[-1]
    retry = YARN_BERRY_RELOCK if berry else _unfrozen(manager, arguments)
    install = _install(root, copy, relative, manager, retry, lockfile, env, timeout)
    if install["status"] != "installed":
        attempts.append(install)
        shutil.rmtree(copy / relative / "node_modules", ignore_errors=True)
        return install
    for pin in pinned:
        # npm resolves a range the lockfile no longer pins to its newest
        # release, not to the override: the receipt names what installed.
        hoisted = _package(copy / relative / "node_modules" / pin["name"]) or {}
        if hoisted.get("version") not in (None, pin["version"]):
            pin["substitute"] = hoisted["version"]
    outcome.setdefault("withdrawn_releases", []).extend(
        {"directory": relative, **p} for p in pinned
    )
    return install


def _last_line(detail):
    """The last line of a manager's output that says something, cut short."""
    lines = [line.strip() for line in (detail or "").splitlines() if line.strip()]
    return (lines[-1] if lines else "no output")[:200]


def _install(root, copy, relative, manager, arguments, lockfile, env, timeout):
    install = {
        "directory": relative,
        "manager": manager,
        "command": [manager, *arguments],
        "lockfile": lockfile,
        "lockfile_sha256": (
            hashlib.sha256((root / relative / lockfile).read_bytes()).hexdigest()
            if lockfile is not None
            else None
        ),
        "status": "failed",
    }
    extra = {}
    corepack = shutil.which("corepack", path=env.get("PATH"))
    pinned = (
        _engines_release(copy / relative, manager)
        if manager == "pnpm" and not _pins_pnpm(copy / relative)
        else None
    )
    if arguments is YARN_BERRY or arguments is YARN_BERRY_RELOCK:
        command = _yarn_berry_command(copy / relative, env)
        extra = {**YARN_BERRY_ENVIRONMENT, **_corepack_environment(env)}
        if arguments is YARN_BERRY_RELOCK:
            extra.update(YARN_BERRY_RELOCK_ENVIRONMENT)
        if command is None:
            install["detail"] = "corepack is not installed"
            return install
    elif pinned and corepack:
        # The release engines.pnpm names, through corepack.
        command = [corepack, f"pnpm@{pinned}"]
        extra = _corepack_environment(env)
    elif manager == "yarn":
        from deepthought.common.tool_provisioning import ToolInstallFailed, locate_yarn

        try:
            command = [str(locate_yarn(env))]
        except ToolInstallFailed as error:
            install["detail"] = str(error)
            return install
    else:
        executable = shutil.which(manager, path=env.get("PATH"))
        if executable is None:
            install["detail"] = f"{manager} is not installed"
            return install
        command = [executable]
    try:
        result = subprocess.run(
            [*command, *arguments],
            cwd=copy / relative,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_settings(manager, {**env, **_no_scripts(), **extra}),
        )
    except subprocess.TimeoutExpired:
        install["detail"] = f"{manager} timed out after {timeout} seconds"
        install["timed_out"] = True
        return install
    if result.returncode or not (copy / relative / "node_modules").is_dir():
        output = result.stdout + result.stderr
        install["detail"] = output[-2000:]
        install["unreachable"] = unreachable_locations(output)
        # Read from the whole output: ``detail`` keeps only its end.
        install["withdrawn"] = withdrawn_releases(output)
        return install
    install["status"] = "installed"
    return install


def _count(node_modules):
    count = 0
    for path in node_modules.iterdir():
        if path.name.startswith("."):
            continue
        count += sum(1 for _ in path.iterdir()) if path.name.startswith("@") else 1
    return count


def _ships_declarations(directory):
    """Whether an installed package gives the compiler declarations: a
    ``types``/``typings`` entry, a ``types`` export condition, or an
    ``index.d.ts`` beside its package.json."""
    package = _package(directory)
    if package is None:
        return False
    if package.get("types") or package.get("typings"):
        return True
    if '"types"' in json.dumps(package.get("exports") or {}):
        return True
    return (Path(directory) / "index.d.ts").is_file()


def untyped_packages(directory):
    """The packages ``directory``'s package.json declares that are
    installed in its ``node_modules``, ship no declarations and have no
    ``@types`` package installed, as (name, DefinitelyTyped name), sorted."""
    package = _package(directory) or {}
    modules = Path(directory) / "node_modules"
    found = set()
    for key in _DEPENDENCY_KEYS:
        declared = package.get(key)
        if not isinstance(declared, dict):
            continue
        for name in declared:
            if not isinstance(name, str) or name.startswith("@types/"):
                continue
            typed = name[1:].replace("/", "__") if name.startswith("@") else name
            if (modules / "@types" / typed).is_dir():
                continue
            installed = modules / name
            if (installed / "package.json").is_file() and not _ships_declarations(
                installed
            ):
                found.add((name, typed))
    return sorted(found)


def _types_registry(environ):
    """{DefinitelyTyped name: {dist-tag: version}} of the pinned
    types-registry, installed into the engine's cache when missing."""
    from deepthought.common.tool_provisioning import npm_package

    directory = npm_package("types-registry", TYPES_REGISTRY_VERSION, environ)
    index = directory / "node_modules" / "types-registry" / "index.json"
    return json.loads(index.read_text())["entries"]


def acquire_types(directory, environ, timeout):
    """Install the ``@types`` packages of ``directory``'s untyped packages
    into its ``node_modules``. Returns ``{"status", "packages", "detail"}``:
    ``none`` (nothing to acquire), ``acquired`` with the ``@types/<name>@
    <version>`` installed, or ``failed``."""
    from deepthought.common.tool_provisioning import ToolInstallFailed

    result = {"status": "none", "packages": [], "detail": None}
    untyped = untyped_packages(directory)
    if not untyped:
        return result
    try:
        registry = _types_registry(environ)
    except (ToolInstallFailed, OSError, ValueError, KeyError) as error:
        result.update(status="failed", detail=f"types-registry: {error}"[-600:])
        return result
    wanted = []
    for _, typed in untyped:
        tags = registry.get(typed)
        if isinstance(tags, dict) and (tags.get(TYPES_TAG) or tags.get("latest")):
            wanted.append(f"@types/{typed}@{tags.get(TYPES_TAG) or tags['latest']}")
    if not wanted:
        return result
    npm = shutil.which("npm", path=environ.get("PATH"))
    if npm is None:
        result.update(status="failed", detail="npm is not installed")
        return result
    modules = Path(directory) / "node_modules"
    prefix = Path(directory).parent / f".types-{Path(directory).name or 'root'}"
    try:
        completed = subprocess.run(
            [
                npm,
                "install",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--no-save",
                "--no-package-lock",
                "--prefix",
                str(prefix),
                *wanted,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**environ, **_no_scripts()},
        )
        if completed.returncode or not (prefix / "node_modules").is_dir():
            result.update(
                status="failed",
                detail=(completed.stdout + completed.stderr)[-600:],
            )
            return result
        # Move what the prefix installed (the @types packages and the
        # packages they depend on) where nothing of that name is installed.
        for entry in sorted((prefix / "node_modules").iterdir()):
            if entry.name.startswith("."):
                continue
            children = (
                sorted(entry.iterdir()) if entry.name.startswith("@") else [entry]
            )
            for child in children:
                relative = child.relative_to(prefix / "node_modules")
                if not (modules / relative).exists():
                    (modules / relative).parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(child), str(modules / relative))
    except subprocess.TimeoutExpired:
        result.update(status="failed", detail="npm timed out acquiring @types")
        return result
    finally:
        shutil.rmtree(prefix, ignore_errors=True)
    result.update(status="acquired", packages=sorted(wanted))
    return result


_OUTPUTS_HELPER = Path(__file__).with_name("native") / "tsmodules" / "outputs.js"


def _outputs(configs, environ, timeout):
    """The outputs helper's rows for the tsconfig.json paths ``configs``,
    or the helper's error text."""
    from .modules import locate_typescript

    node, typescript = locate_typescript(environ)
    completed = subprocess.run(
        [node, str(_OUTPUTS_HELPER), typescript],
        input=json.dumps({"configs": sorted(configs)}),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if completed.returncode:
        return completed.stderr.strip()[-500:]
    return [json.loads(line) for line in filter(None, completed.stdout.split("\n"))]


_DEPENDENCY_SECTIONS = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
)


def materialize_file_dependencies(root, copy, environ=None, timeout=600):
    """Make, in ``copy``, the unbuilt output directory a ``file:``
    dependency installs from; never in ``root``.

    A monorepo package may depend on a sibling through what the sibling's
    build emits (``"@scope/sdk": "file:../sdk/dist"``, where the build also
    writes package.json into dist). Unbuilt, the directory is missing and
    the install fails. For each such directory that is the ``outDir`` of a
    package's tsconfig.json (as the compiler reads it), absent from the
    workspace, the copy gets it as a directory holding the package's
    package.json and a symbolic link to each entry of the project's
    ``rootDir``: the install then links the sibling, and the compiler
    resolves its exports (``./index.js``) to the source (``index.ts``).
    Nothing is built or run.

    Returns one ``{"package", "out_dir", "source"}`` (workspace-relative)
    per directory made, and ``{"config", "error"}`` per config the compiler
    could not read."""
    root, copy = Path(root), Path(copy)
    copy_root = copy.resolve()
    wanted = set()
    for directory, names, filenames in os.walk(copy):
        names[:] = sorted(
            n for n in names if n not in _COPY_SKIP and not n.startswith(".")
        )
        if "package.json" not in filenames:
            continue
        package = _package(Path(directory)) or {}
        for section in _DEPENDENCY_SECTIONS:
            declared = package.get(section)
            for value in (
                (declared or {}).values() if isinstance(declared, dict) else ()
            ):
                if not isinstance(value, str) or not value.startswith("file:"):
                    continue
                target = Path(os.path.normpath(Path(directory) / value[5:]))
                if target.is_relative_to(copy) and not os.path.lexists(target):
                    wanted.add(target)
    configs = {}
    for target in sorted(wanted):
        for owner in target.parents:
            if not owner.is_relative_to(copy):
                break
            if (owner / "package.json").is_file() and (
                owner / "tsconfig.json"
            ).is_file():
                configs[str((owner / "tsconfig.json").resolve())] = owner
                break
    if not configs:
        return []
    rows = _outputs(configs, environ, timeout)
    if isinstance(rows, str):
        return [{"config": None, "error": rows}]
    made = []
    targets = {t.resolve(strict=False) for t in wanted}
    for row in rows:
        package = configs[row["config"]].resolve()
        relative = package.relative_to(copy_root).as_posix()
        if row["error"]:
            made.append({"config": f"{relative}/tsconfig.json", "error": row["error"]})
        if not row["outDir"] or not row["rootDir"]:
            continue
        out, source = Path(row["outDir"]), Path(row["rootDir"])
        if (
            out not in targets
            or out == source
            or not out.is_relative_to(package)
            or not source.is_relative_to(package)
            or source.is_relative_to(out)
            or out.is_relative_to(source)
            or not source.is_dir()
            or os.path.lexists(out)
            or os.path.lexists(root / out.relative_to(copy_root))
        ):
            continue
        out.mkdir(parents=True)
        shutil.copyfile(package / "package.json", out / "package.json")
        for entry in sorted(source.iterdir()):
            if entry.name != "package.json":
                (out / entry.name).symlink_to(os.path.relpath(entry, out))
        made.append(
            {
                "package": relative,
                "out_dir": out.relative_to(copy_root).as_posix(),
                "source": source.relative_to(copy_root).as_posix(),
            }
        )
    return made


def npm_link_dependencies(copy, directories):
    """Rewrite, in ``copy``, each ``link:`` dependency of a package npm
    installs to ``file:``. ``link:`` is pnpm's and Yarn's; npm stops on it
    with EUNSUPPORTEDPROTOCOL and installs nothing, while its ``file:`` on a
    directory makes the same symlink. ``directories`` are the
    workspace-relative install directories; a package belongs to the
    innermost one above it, and only those whose first install is npm (no
    lockfile, or an npm lockfile) are rewritten.

    Returns one ``{"package", "name", "spec"}`` (``package``
    workspace-relative) per dependency rewritten."""
    copy = Path(copy)
    npm = {d for d in directories if _managers(copy / d)[0][0] == "npm"}
    owners = sorted(directories, key=lambda d: (d == ".", -len(d)))
    rewritten = []
    for directory, names, filenames in os.walk(copy):
        names[:] = sorted(
            n for n in names if n not in _COPY_SKIP and not n.startswith(".")
        )
        if "package.json" not in filenames:
            continue
        relative = Path(directory).relative_to(copy).as_posix()
        owner = next(
            (
                d
                for d in owners
                if d == "." or relative == d or relative.startswith(d + "/")
            ),
            None,
        )
        if owner not in npm:
            continue
        package = _package(Path(directory))
        if package is None:
            continue
        changed = False
        for section in _DEPENDENCY_SECTIONS:
            declared = package.get(section)
            if not isinstance(declared, dict):
                continue
            for name, value in sorted(declared.items()):
                if isinstance(value, str) and value.startswith("link:"):
                    declared[name] = "file:" + value[5:]
                    changed = True
                    rewritten.append({"package": relative, "name": name, "spec": value})
        if changed:
            (Path(directory) / "package.json").write_text(
                json.dumps(package, indent=2) + "\n"
            )
    return rewritten


def drop_missing_file_dependencies(copy):
    """Leave out of ``copy``'s package.json files each ``file:`` dependency
    whose target is missing, after the unbuilt outputs were made: a tarball
    or directory a build writes and the repository does not hold
    (``"file:./vendor/sdk.tgz"``). The install would fail on it and leave
    every other package of the project uninstalled; without it, only
    imports of that one package stay unresolved.

    Returns one ``{"package", "name", "spec"}`` (``package``
    workspace-relative) per dependency left out."""
    copy = Path(copy)
    dropped = []
    for directory, names, filenames in os.walk(copy):
        names[:] = sorted(
            n for n in names if n not in _COPY_SKIP and not n.startswith(".")
        )
        if "package.json" not in filenames:
            continue
        package = _package(Path(directory))
        if package is None:
            continue
        changed = False
        for section in _DEPENDENCY_SECTIONS:
            declared = package.get(section)
            if not isinstance(declared, dict):
                continue
            for name, value in sorted(declared.items()):
                if not isinstance(value, str) or not value.startswith("file:"):
                    continue
                target = Path(os.path.normpath(Path(directory) / value[5:]))
                if os.path.lexists(target):
                    continue
                del declared[name]
                changed = True
                dropped.append(
                    {
                        "package": Path(directory).relative_to(copy).as_posix(),
                        "name": name,
                        "spec": value,
                    }
                )
        if changed:
            (Path(directory) / "package.json").write_text(
                json.dumps(package, indent=2) + "\n"
            )
    return dropped


def _entry_points(package):
    """The package-relative files a package.json names as what importers
    load: ``main``, ``module``, ``types``, ``typings`` and every ``exports``
    target."""
    found = [
        package[k]
        for k in ("main", "module", "types", "typings")
        if isinstance(package.get(k), str)
    ]
    pending = [package.get("exports")]
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    # A pattern target (``./lib/*.js``) stands for the directory before it.
    found = [f.split("*", 1)[0] for f in found]
    return [f for f in found if f and not f.startswith(("/", ".."))]


def _through_link(package, out):
    """Whether a directory between ``package`` and ``out`` is a symbolic
    link (another config's output already linked to the source)."""
    for parent in out.relative_to(package).parents:
        if parent != Path(".") and (package / parent).is_symlink():
            return True
    return False


def link_unbuilt_outputs(root, copy, environ=None, timeout=600):
    """Point each workspace package's unbuilt TypeScript output at its source,
    in ``copy`` (a scratch copy of ``root``); never in ``root``.

    A monorepo's packages import each other through what the build emits
    (``@scope/pkg/lib/x``, or ``main``/``types`` under ``lib/``). Unbuilt,
    those files are missing, so the compiler resolves the imports to
    nothing and every call through them is lost. For a package whose
    tsconfig.json (read by the compiler, ``extends`` followed) emits into an
    ``outDir`` inside the package that is absent from the workspace, the
    copy gets that directory as a symbolic link to the project's ``rootDir``:
    the compiler then resolves ``lib/x`` to the source ``src/x.ts`` (symbolic
    links resolved) and binds the imports to the declarations there, as it
    does with project references. Nothing is built or run.

    A package whose build runs another config in its directory
    (``tsconfig.build.json``, ``tsconfig.lib.json``, ``tsconfig.esm.json``:
    any ``tsconfig.*.json``) is linked the same way through that config's
    ``outDir``, but only when the package.json names an entry point
    (``main``, ``module``, ``types``, ``typings`` or an ``exports`` target)
    inside it: that is the output other packages import. tsconfig.json's
    own ``outDir`` is linked first.

    Returns one ``{"package", "out_dir", "source"}`` (workspace-relative) per
    link made, and ``{"config", "error"}`` per tsconfig.json the compiler
    could not read."""
    root, copy = Path(root), Path(copy)
    configs = {}
    entries = {}
    for directory, names, filenames in os.walk(copy):
        names[:] = sorted(
            n for n in names if n not in _COPY_SKIP and not n.startswith(".")
        )
        here = Path(directory)
        if "package.json" not in filenames:
            continue
        package = _package(here) or {}
        if not package.get("name"):
            continue
        builds = sorted(
            f for f in filenames if f.startswith("tsconfig.") and f.endswith(".json")
        )
        if "tsconfig.json" in builds:
            builds.remove("tsconfig.json")
            builds.insert(0, "tsconfig.json")
        for name in builds:
            configs[str((here / name).resolve())] = here
        entries[here.resolve()] = [
            (here / e).resolve(strict=False) for e in _entry_points(package)
        ]
    if not configs:
        return []
    rows = _outputs(configs, environ, timeout)
    copy_root = copy.resolve()

    def relative_error(text):
        # The compiler names files by their path in the copy, a temporary
        # directory: the receipt keeps them relative to the workspace, so
        # it reads the same from run to run.
        return text.replace(str(copy_root) + "/", "")

    if isinstance(rows, str):
        return [{"config": None, "error": relative_error(rows)}]
    # The directories each package's tsconfig.json, the project indexed,
    # searches recursively.
    walked = {
        configs[row["config"]].resolve(): [Path(w) for w in row.get("walked") or ()]
        for row in rows
        if Path(row["config"]).name == "tsconfig.json"
    }
    links = []
    # tsconfig.json's rows first: its outDir wins over another config's.
    rows.sort(key=lambda r: (Path(r["config"]).name != "tsconfig.json", r["config"]))
    for row in rows:
        package = configs[row["config"]].resolve()
        relative = package.relative_to(copy_root).as_posix()
        primary = Path(row["config"]).name == "tsconfig.json"
        if row["error"] and primary:
            links.append(
                {
                    "config": f"{relative}/tsconfig.json",
                    "error": relative_error(row["error"]),
                }
            )
        if not row["outDir"] or not row["rootDir"]:
            continue
        out, source = Path(row["outDir"]), Path(row["rootDir"])
        if not primary and not any(e.is_relative_to(out) for e in entries[package]):
            continue
        if (
            out == source
            or not out.is_relative_to(package)
            or not source.is_relative_to(package)
            or _through_link(package, out)
            or source.is_relative_to(out)
            or out.is_relative_to(source)
            or not source.is_dir()
            or os.path.lexists(out)
            or os.path.lexists(root / out.relative_to(copy_root))
            # The package's own project would search the link: the compiler
            # reads each file once, by its real path, and the link (dist/
            # before src/, and excluded as the outDir) takes every source
            # with it, so the project would have no input files.
            or any(out.is_relative_to(w) for w in walked.get(package, ()))
        ):
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        out.symlink_to(os.path.relpath(source, out.parent), target_is_directory=True)
        link = {
            "package": relative,
            "out_dir": out.relative_to(copy_root).as_posix(),
            "source": source.relative_to(copy_root).as_posix(),
        }
        rewritten = _undeclared_types_versions(package, out)
        if rewritten:
            link["types_versions"] = rewritten
        links.append(link)
    return links


def _undeclared_types_versions(package, out):
    """Drop the declaration extension from the package's ``typesVersions``
    targets inside ``out`` (now a link to the sources), in the copy's
    package.json; returns the targets changed.

    ``"typesVersions": {"*": {"*": ["./lib/*.d.ts"]}}`` names declarations
    the build would emit. Through the link the compiler finds
    ``lib/x.ts`` in their place and marks the resolution as one written
    with a TypeScript extension, which the specifier (``pkg/x``) does not
    have: the checker then fails an internal assertion and scip-typescript
    abandons the importing project part way through a file. Without the
    extension (``./lib/*``) the compiler adds it itself and reads the
    source as any import of it."""
    path = package / "package.json"
    if path.is_symlink() or not path.is_file():
        return []
    try:
        manifest = json.loads(path.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    versions = manifest.get("typesVersions") if isinstance(manifest, dict) else None
    if not isinstance(versions, dict):
        return []
    rewritten = []
    for mapping in versions.values():
        if not isinstance(mapping, dict):
            continue
        for key, targets in mapping.items():
            if not isinstance(targets, list):
                continue
            changed = []
            for target in targets:
                suffix = (
                    next((s for s in _DECLARATION_SUFFIXES if target.endswith(s)), None)
                    if isinstance(target, str)
                    else None
                )
                # Compared as written: the link resolves to the sources.
                if suffix is not None and Path(
                    os.path.normpath(package / target)
                ).is_relative_to(out):
                    rewritten.append(target)
                    target = target[: -len(suffix)]
                changed.append(target)
            mapping[key] = changed
    if rewritten:
        path.write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")
    return rewritten


# The declaration file the compiler reads for a JavaScript entry point.
_DECLARATIONS = {".js": ".d.ts", ".mjs": ".d.mts", ".cjs": ".d.cts"}
_DECLARATION_SUFFIXES = (".d.ts", ".d.mts", ".d.cts")
# Source extensions, and the extension an import of each is written with.
_SOURCES = {".ts": ".js", ".tsx": ".js", ".mts": ".mjs", ".cts": ".cjs"}
# The directories a package keeps the sources of its entry points in.
_SOURCE_DIRECTORIES = ("src", ".")
_DEFAULT_EXPORT = re.compile(rb"\bexport\s+default\b|\bas\s+default\b")


def _subpath_targets(package):
    """{subpath: [package-relative target files]} of what a package.json
    lets importers load: each ``exports`` key with every target under its
    conditions, and ``.`` from ``main``/``module``/``types``/``typings``
    when there are no ``exports``."""
    exports = package.get("exports")
    if isinstance(exports, (str, list)) or (
        isinstance(exports, dict) and not any(k.startswith(".") for k in exports)
    ):
        exports = {".": exports}
    found = {}
    if isinstance(exports, dict):
        for subpath, value in exports.items():
            pending, targets = [value], []
            while pending:
                value = pending.pop()
                if isinstance(value, str):
                    targets.append(value)
                elif isinstance(value, dict):
                    pending.extend(value.values())
                elif isinstance(value, list):
                    pending.extend(value)
            found[subpath] = targets
    elif exports is None:
        found["."] = [
            package[k]
            for k in ("main", "module", "types", "typings")
            if isinstance(package.get(k), str)
        ]
    return {
        k: [
            "./" + t.removeprefix("./")
            for t in v
            if "*" not in t and not t.startswith(("/", "../")) and t not in ("", ".")
        ]
        for k, v in found.items()
        if k.startswith(".") and "*" not in k
    }


def _subpath_source(here, subpath):
    """The one source file of a package entry subpath (``./a/b``): ``a/b``
    with a TypeScript extension, or ``a/b/index``, under ``src/``, else
    under the package directory; ``.`` is ``index``. None when no such
    file or more than one exists in the first directory holding one."""
    name = subpath[2:] if subpath.startswith("./") else ""
    stems = [name, f"{name}/index"] if name else ["index"]
    for directory in _SOURCE_DIRECTORIES:
        found = [
            here / directory / f"{stem}{suffix}"
            for stem in stems
            for suffix in _SOURCES
            if (here / directory / f"{stem}{suffix}").is_file()
        ]
        if found:
            return found[0] if len(found) == 1 else None
    return None


def _unbuilt_entries(directory, root=None, built_too=False):
    """(package directory, subpath, source file, built targets) of each
    entry point of a package.json under ``directory`` (outside
    ``node_modules``) none of whose built targets exists, here or under
    ``root`` (the workspace ``directory`` copies), and whose source is one
    file: a condition naming an existing source file, else the file the
    subpath names (``_subpath_source``). ``built_too`` also gives the
    entries whose built targets exist, and those that name their source
    file itself (``"exports": "./src/index.ts"``, a package run from
    source), which a module resolution without the installed packages
    does not find either."""
    directory = Path(directory)
    for walked, names, filenames in os.walk(directory):
        names[:] = sorted(
            n for n in names if n not in _COPY_SKIP and not n.startswith(".")
        )
        here = Path(walked)
        if "package.json" not in filenames:
            continue
        package = _package(here) or {}
        if not package.get("name"):
            continue
        for subpath, targets in sorted(_subpath_targets(package).items()):
            paths = [here / t for t in targets]
            built = [
                p
                for p in paths
                if p.suffix in _DECLARATIONS or p.name.endswith(_DECLARATION_SUFFIXES)
            ]
            if not built_too and (
                not built
                or any(
                    os.path.lexists(p)
                    or (
                        root is not None
                        and os.path.lexists(root / p.relative_to(directory))
                    )
                    for p in built
                )
            ):
                continue
            # A condition naming the source (``"source": "./src/index.ts"``)
            # says which file it is; else the subpath does.
            named = sorted(
                {
                    p
                    for p in paths
                    if p.suffix in _SOURCES
                    and not p.name.endswith(_DECLARATION_SUFFIXES)
                    and p.is_file()
                }
            )
            source = (
                named[0]
                if len(named) == 1
                else _subpath_source(here, subpath)
                if not named and built
                else None
            )
            if source is None:
                continue
            yield here, subpath, source, built


def unbuilt_entries(root, built_too=False):
    """{"package/subpath": absolute source path} of the workspace packages'
    entry points that are not built (``_unbuilt_entries``), the module
    names importers write for them (``pkg`` for ``.``). ``built_too``
    gives every entry with one source file, built or not: a build output
    committed or left in the workspace declares types only, while values
    are read from the source it was built from."""
    found = {}
    for here, subpath, source, _ in _unbuilt_entries(root, built_too=built_too):
        package = (_package(here) or {}).get("name")
        name = package if subpath == "." else f"{package}/{subpath[2:]}"
        found.setdefault(name, str(source.resolve()))
    return found


def stub_unbuilt_entries(root, copy):
    """Write, in ``copy`` (a scratch copy of ``root``; never in ``root``), a
    declaration file for each unbuilt entry point of a workspace package
    that re-exports the entry's source.

    A package built by a bundler (rollup, esbuild, tsup, vite's library
    mode, preconstruct) names bundle files in its package.json
    (``"./resources/site": "./dist/pkg-resources-site.js"``) that no
    compiler ``outDir`` mirrors, so ``link_unbuilt_outputs`` cannot point
    them at the source and every import of the package resolves to
    nothing. Bundlers take one source module per entry, and the entry's
    subpath names it: ``./resources/site`` is ``src/resources/site.ts``
    (or ``.../site/index.ts``), ``.`` is ``src/index.ts``. For a subpath
    none of whose targets exists, in the copy or the workspace, and whose
    source is one file, each JavaScript or declaration target gets a
    declaration (``x.js`` -> ``x.d.ts``) holding ``export * from`` the
    source (and its default export): the compiler then binds the imports
    to the declarations in the source, as it does for a built package.
    Nothing is built or run.

    Returns the workspace-relative paths written, so the index can leave
    them out."""
    root, copy = Path(root), Path(copy)
    written = []
    for here, _, source, built in _unbuilt_entries(copy, root):
        default = bool(_DEFAULT_EXPORT.search(source.read_bytes()))
        for path in built:
            if path.name.endswith(_DECLARATION_SUFFIXES):
                declaration = path
            elif path.suffix in _DECLARATIONS:
                declaration = path.with_suffix(_DECLARATIONS[path.suffix])
            else:
                continue
            # The compiler itself reads ``x.ts`` for ``x.js``.
            if os.path.lexists(declaration) or (
                declaration != path
                and any(os.path.lexists(path.with_suffix(s)) for s in _SOURCES)
            ):
                continue
            module = os.path.relpath(
                source.with_suffix(_SOURCES[source.suffix]), declaration.parent
            )
            module = Path(module).as_posix()
            if not module.startswith("."):
                module = "./" + module
            text = f'export * from "{module}";\n'
            if default:
                text += f'export {{ default }} from "{module}";\n'
            declaration.parent.mkdir(parents=True, exist_ok=True)
            declaration.write_text(text)
            written.append(declaration.relative_to(copy).as_posix())
    return sorted(set(written))


# A URL in a manager's output, and git's scp-like ``git@host:owner/repo``.
_URL = re.compile(r"\b(?:git\+)?(?:https?|ssh|git)://[^\s\"'<>()`]+")
_SCP = re.compile(r"\bgit@([\w.-]+):([\w.-]+/[\w.-]+)")
# A line reporting that a fetch failed: an error marker or an HTTP status.
_FAILURE = re.compile(
    r"err|fail|forbidden|denied|refused|unreachable|not found|timed? ?out"
    r"|\b[45]\d\d\b",
    re.IGNORECASE,
)
# The hosts npm, pnpm and Yarn fetch a git host's tarball from
# (hosted-git-info's tarball templates), as the git host they stand for.
_TARBALL_HOSTS = {"codeload.github.com": "github.com"}
# The git hosts a ``host:owner/repo`` shorthand names; a bare
# ``owner/repo`` is GitHub (npm's package spec).
_SHORTHAND_HOSTS = {
    "github": "github.com",
    "gitlab": "gitlab.com",
    "bitbucket": "bitbucket.org",
}


def unreachable_locations(output):
    """The URLs a failed install's output names on a line reporting a
    failure: the locations it could not fetch."""
    found = set()
    for line in output.splitlines():
        if not _FAILURE.search(line):
            continue
        found.update(url.rstrip(".,:;") for url in _URL.findall(line))
        found.update(f"ssh://git@{h}/{p}" for h, p in _SCP.findall(line))
    return sorted(found)


def _location(url):
    """``(host, path segments)`` of a URL, the scheme, user, query,
    fragment and ``.git`` suffixes left out."""
    url = url.split("#", 1)[0].split("?", 1)[0]
    rest = url.split("://", 1)[1] if "://" in url else url
    host, _, path = rest.partition("/")
    host = host.rsplit("@", 1)[-1].split(":", 1)[0].lower()
    segments = [s.removesuffix(".git") for s in path.split("/") if s]
    return _TARBALL_HOSTS.get(host, host), segments


def dependency_location(spec):
    """Where a dependency spec is fetched from, as ``(host, path
    segments)``, or None for one the registry or the workspace serves."""
    if not isinstance(spec, str):
        return None
    spec = spec.strip()
    if spec.startswith("git@"):
        host, _, path = spec[4:].partition(":")
        return _location(f"ssh://{host}/{path}")
    if "://" in spec:
        return _location(spec)
    match = re.fullmatch(r"(?:(\w+):)?([\w.-]+)/([\w.-]+)(?:#.*)?", spec)
    if match is None or (match[1] and match[1] not in _SHORTHAND_HOSTS):
        return None
    return _SHORTHAND_HOSTS[match[1] or "github"], [
        match[2],
        match[3].removesuffix(".git"),
    ]


def _fetches(spec_location, url):
    """Whether fetching ``url`` is fetching the dependency at
    ``spec_location``: the same host, below the same path."""
    host, segments = _location(url)
    return host == spec_location[0] and (
        segments[: len(spec_location[1])] == spec_location[1]
    )


_VERSION_IN_REF = re.compile(r"(?<![\d.])v?(\d+\.\d+\.\d+)(?![\d])")


def registry_versions(name, env=None, timeout=60):
    """The versions the npm registry the environment configures publishes
    for ``name``, oldest first, with its ``latest`` tag last; empty when it
    publishes none or cannot be asked."""
    npm = shutil.which("npm", path=(env or os.environ).get("PATH"))
    if npm is None:
        return []
    try:
        listed = subprocess.run(
            [npm, "view", name, "versions", "dist-tags.latest", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        found = json.loads(listed.stdout or "null")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    if not isinstance(found, dict):
        return []
    versions = [v for v in found.get("versions") or () if isinstance(v, str)]
    latest = found.get("dist-tags.latest")
    if isinstance(latest, str) and latest in versions:
        versions.remove(latest)
        versions.append(latest)
    return versions


def registry_substitute(name, spec, env=None):
    """The registry release that stands in for a dependency fetched from a
    URL or git host: the version the spec's git ref names (``#v1.2.3``,
    ``#release/v0.1.3-fork``) when the registry publishes it, else the
    registry's latest; None when the registry publishes no package of that
    name."""
    versions = registry_versions(name, env)
    if not versions:
        return None
    ref = spec.partition("#")[2] if isinstance(spec, str) else ""
    named = _VERSION_IN_REF.search(ref)
    if named and named[1] in versions:
        return named[1]
    return versions[-1]


def drop_unreachable_dependencies(copy, relative, locations, env=None):
    """Leave out of the package.json files at and below ``relative`` in
    ``copy`` each direct dependency fetched from one of ``locations`` (URLs
    a failed install could not fetch). Returns one ``{"package", "name",
    "spec", "location"}`` per dependency left out.

    A dependency whose name the npm registry publishes is not left out: the
    registry's release stands in for it (``registry_substitute``), its
    entry carrying the version as ``substitute``. The fetched code is
    usually a fork or a prerelease of that package, so its declarations
    type the code using it, where leaving it out types nothing."""
    copy = Path(copy)
    dropped = []
    if not locations:
        return dropped
    substitutes = {}
    for directory, names, filenames in os.walk(copy / relative):
        names[:] = sorted(
            n for n in names if n not in _COPY_SKIP and not n.startswith(".")
        )
        if "package.json" not in filenames:
            continue
        package = _package(Path(directory))
        if package is None:
            continue
        changed = False
        for section in _DEPENDENCY_SECTIONS:
            declared = package.get(section)
            if not isinstance(declared, dict):
                continue
            for name, spec in sorted(declared.items()):
                where = dependency_location(spec)
                failed = where and next(
                    (u for u in sorted(locations) if _fetches(where, u)), None
                )
                if not failed:
                    continue
                if (name, spec) not in substitutes:
                    substitutes[(name, spec)] = registry_substitute(name, spec, env)
                substitute = substitutes[(name, spec)]
                if substitute is None:
                    del declared[name]
                else:
                    declared[name] = substitute
                changed = True
                dropped.append(
                    {
                        "package": Path(directory).relative_to(copy).as_posix(),
                        "name": name,
                        "spec": spec,
                        "location": failed,
                        **({"substitute": substitute} if substitute else {}),
                    }
                )
        if changed:
            (Path(directory) / "package.json").write_text(
                json.dumps(package, indent=2) + "\n"
            )
    return dropped


# A release the registry no longer serves, as each manager reports it:
# Yarn 2+ asks the registry for the pinned version ("Registry failed to
# return reference") or, with the lockfile's checksum, fetches its tarball
# ("Package not found", the 404 and URL on the lines below); npm, pnpm and
# Yarn 1 fetch the lockfile's tarball URL and get a 404 for it, and npm
# without a lockfile entry finds no matching version.
_BERRY_WITHDRAWN = re.compile(
    r"((?:@[\w.-]+/)?[\w.-]+)@npm:(\d[\w.+-]*): "
    r"(?:Registry failed to return reference|Package not found)"
)
_NO_MATCHING_VERSION = re.compile(
    r"No matching version found for ((?:@[\w.-]+/)?[\w.-]+)@(\d+\.\d+\.\d+[\w+-]*)"
)
_TARBALL = re.compile(
    r"/((?:@[\w.-]+/)?[\w.-]+)/-/(?:[\w.-]+?)-(\d+\.\d+\.\d+[\w.+-]*?)\.tgz\b"
)
_NOT_FOUND = re.compile(r"\b404\b|not found|E404|ERR_PNPM_FETCH_404", re.IGNORECASE)


def withdrawn_releases(output):
    """``(name, version)`` of each registry release a failed install's
    output reports the registry no longer serves."""
    found = set(_BERRY_WITHDRAWN.findall(output))
    found.update(_NO_MATCHING_VERSION.findall(output))
    lines = output.splitlines()
    for at, line in enumerate(lines):
        # Yarn 2+ prints the 404 a line or two above the request's URL.
        if _NOT_FOUND.search(line) or (
            "Request URL" in line
            and _NOT_FOUND.search(" ".join(lines[max(0, at - 3) : at]))
        ):
            found.update(_TARBALL.findall(line.replace("%2f", "/").replace("%2F", "/")))
    return sorted(found)


def _release(version):
    match = re.match(r"(\d+)\.(\d+)\.(\d+)$", version)
    return tuple(int(n) for n in match.groups()) if match else None


def nearest_release(version, published):
    """The published release that stands in for a withdrawn ``version``:
    the newest one below it in the same compatible line (same major; same
    minor below 1.0.0, as a caret range reads it), else the oldest one
    above it in that line, else None. Prereleases are not chosen."""
    wanted = _release(version)
    if wanted is None:
        return None

    def line(release):
        return release[:2] if wanted[0] == 0 else release[:1]

    candidates = [
        (r, v)
        for v in published
        if (r := _release(v)) is not None and line(r) == line(wanted) and r != wanted
    ]
    below = [c for c in candidates if c[0] < wanted]
    if below:
        return max(below)[1]
    above = [c for c in candidates if c[0] > wanted]
    return min(above)[1] if above else None


def _berry_descriptors(lockfile_text, name, version):
    """The descriptors (``name@npm:range``) a Yarn 2+ lockfile resolves to
    ``name@npm:version``."""
    found, keys = [], []
    for line in lockfile_text.splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            keys = [k.strip().strip('"') for k in line.rstrip()[:-1].split(",")]
        elif line.strip() == f'resolution: "{name}@npm:{version}"':
            found.extend(k for k in keys if k.startswith(f"{name}@npm:"))
    return sorted(set(found))


def pin_withdrawn_releases(
    directory, manager, berry, withdrawn, env=None, *, lockfile=None
):
    """Pin each withdrawn release in ``directory``'s package.json to the
    nearest one the registry still publishes (``nearest_release``), through
    the manager's own override field. Returns one ``{"name", "version",
    "substitute"}`` per release pinned; a release with no stand-in is not.

    A pinned release a registry has since withdrawn fails a frozen install
    as a whole, though everything else it pins still installs; its stand-in
    from the same compatible line types the code using it.

    A direct dependency on exactly the withdrawn release asks for the
    stand-in: npm refuses an override that contradicts a direct dependency,
    and Yarn 1 applies resolutions to transitive ones only. npm and Yarn 1
    keep a lockfile entry that still meets its range over an override, so
    ``lockfile``'s entries for the withdrawn release are left out, and the
    install that updates the lockfile resolves that package alone again."""
    directory = Path(directory)
    package = _package(directory)
    if package is None:
        return []
    try:
        berry_lock = (directory / "yarn.lock").read_text() if berry else ""
    except (OSError, UnicodeDecodeError):
        berry_lock = ""
    pinned = []
    for name, version in withdrawn:
        substitute = nearest_release(version, registry_versions(name, env))
        if substitute is None:
            continue
        if berry:
            descriptors = _berry_descriptors(berry_lock, name, version)
            if not descriptors:
                continue
            overrides = package.setdefault("resolutions", {})
            for descriptor in descriptors:
                overrides[descriptor] = f"npm:{substitute}"
        elif manager == "pnpm":
            package.setdefault("pnpm", {}).setdefault("overrides", {})[
                f"{name}@{version}"
            ] = substitute
        elif manager == "npm":
            package.setdefault("overrides", {})[f"{name}@{version}"] = substitute
        else:
            # Yarn 1 resolutions name a package, not a release of it.
            package.setdefault("resolutions", {})[name] = substitute
        pinned.append({"name": name, "version": version, "substitute": substitute})
    if pinned:
        (directory / "package.json").write_text(json.dumps(package, indent=2) + "\n")
        _ask_for_stand_ins(directory, pinned)
        if lockfile and not berry and manager in ("npm", "yarn"):
            _drop_locked_releases(directory / lockfile, manager, pinned)
    return pinned


def _ask_for_stand_ins(directory, pinned):
    """Point each direct dependency at and below ``directory`` on exactly a
    pinned release at its stand-in."""
    for path, names, filenames in os.walk(directory):
        names[:] = sorted(
            n for n in names if n not in _COPY_SKIP and not n.startswith(".")
        )
        package = _package(Path(path)) if "package.json" in filenames else None
        if package is None:
            continue
        changed = False
        for section in _DEPENDENCY_SECTIONS:
            declared = package.get(section)
            if not isinstance(declared, dict):
                continue
            for pin in pinned:
                spec = declared.get(pin["name"])
                if not isinstance(spec, str):
                    continue
                prefix = "npm:" if spec.startswith("npm:") else ""
                if spec.removeprefix(prefix).lstrip("=v") == pin["version"]:
                    declared[pin["name"]] = prefix + pin["substitute"]
                    changed = True
        if changed:
            (Path(path) / "package.json").write_text(
                json.dumps(package, indent=2) + "\n"
            )


def _drop_locked_releases(path, manager, pinned):
    """Leave the entries locking each pinned release out of an npm lockfile
    (any lockfileVersion) or a Yarn 1 lockfile."""
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return
    if manager == "npm":
        try:
            lock = json.loads(text)
        except ValueError:
            return
        if not isinstance(lock, dict):
            return
        if sum(_drop_npm_lock_entries(lock, p["name"], p["version"]) for p in pinned):
            path.write_text(json.dumps(lock, indent=2) + "\n")
        return
    entries = sorted(
        (start, end)
        for p in pinned
        for start, end, _block in _yarn_lock_entries(text, p["name"], p["version"])
    )
    for start, end in reversed(entries):
        text = text[:start] + text[end:]
    if entries:
        path.write_text(text)


def _lock_blocks(text):
    """``(start, end, header)`` of each top-level entry of a yarn.lock, in
    either format (``"a@npm:^1.0.0, a@npm:1.2.3":`` or ``a@^1.0.0:``)."""
    lines = text.splitlines(keepends=True)
    starts = [
        i
        for i, line in enumerate(lines)
        if line.strip()
        and not line[0].isspace()
        and not line.startswith("#")
        and line.rstrip().endswith(":")
    ]
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    blocks = []
    for n, i in enumerate(starts):
        # An entry runs to the next one, the blank line after it included.
        j = starts[n + 1] if n + 1 < len(starts) else len(lines)
        blocks.append((offsets[i], offsets[j], text[offsets[i] : offsets[j]]))
    return blocks


def _lock_descriptors(header):
    """The descriptors a yarn.lock entry's header line lists."""
    first = header.splitlines()[0].rstrip().removesuffix(":")
    return [d.strip().strip('"') for d in first.split(",") if d.strip()]


def _descriptor_name(descriptor):
    return descriptor[: descriptor.index("@", 1)] if "@" in descriptor[1:] else None


def _yarn_lock_entries(text, name, version):
    """The yarn.lock entries that lock ``name`` at ``version``."""
    locked = (f'version "{version}"', f"version: {version}", f'version: "{version}"')
    return [
        (start, end, block)
        for start, end, block in _lock_blocks(text)
        if any(_descriptor_name(d) == name for d in _lock_descriptors(block))
        and any(line.strip() in locked for line in block.splitlines()[1:])
    ]


def _drop_npm_lock_entries(lock, name, version):
    """Leave out of an npm lockfile (any lockfileVersion) the entries that
    lock ``name`` at ``version``, so ``npm install`` resolves them again."""
    dropped = 0
    packages = lock.get("packages")
    if isinstance(packages, dict):
        for path in sorted(packages):
            entry = packages[path]
            if (
                (
                    path == f"node_modules/{name}"
                    or path.endswith(f"/node_modules/{name}")
                )
                and isinstance(entry, dict)
                and entry.get("version") == version
            ):
                del packages[path]
                dropped += 1
    stack = [lock]
    while stack:
        dependencies = stack.pop().get("dependencies")
        if not isinstance(dependencies, dict):
            continue
        entry = dependencies.get(name)
        if isinstance(entry, dict) and entry.get("version") == version:
            del dependencies[name]
            dropped += 1
        stack.extend(d for d in dependencies.values() if isinstance(d, dict))
    return dropped
