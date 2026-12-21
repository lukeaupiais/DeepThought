"""The project's declared Python dependencies, installed for scip-python.

scip-python (pyright) types a call into a library only when that library is
importable: without it, ``session.add(obj)`` on a SQLAlchemy session has no
type and binds nowhere. Before scip-python runs, the dependencies the project
declares are installed into a scratch directory, from wheels only, so no
package's build or install code runs. The indexer's interpreter is an empty
virtual environment, so packages of the machine running the engine never
reach the index.

Declared means, in the workspace root and in every directory below it (a
service, a package of a monorepo), the ``requirements*.txt`` files;
``pyproject.toml`` ``[project]`` dependencies and optional dependencies,
``[dependency-groups]``, and Poetry's dependencies, dev-dependencies and
groups (``^`` and ``~`` constraints converted to PEP 440); and ``setup.cfg``
``install_requires`` and ``extras_require``; and Pipenv's ``Pipfile``. A
directory with a lockfile (``uv.lock``, ``poetry.lock``, ``Pipfile.lock``)
gives its pins instead of those ranges, so the versions are the ones the
project runs and do not move when a package is released. Hidden directories,
``node_modules`` and virtual environments are not read. One scip-python run
indexes the workspace, so it gets one set of packages: every directory's
declarations, installed together, with one release of each package (the
newest one pinned, when two lockfiles pin different releases; a pin over a
range on the same package). The project itself is never installed. pip reads its
usual configuration (``PIP_INDEX_URL``,
``PIP_FIND_LINKS``, ``PIP_NO_INDEX``), so an offline mirror works unchanged.
"""

from concurrent.futures import ThreadPoolExecutor
import codecs
import configparser
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# A requirement line pip can take from a wheel index: a name, optional
# extras, specifiers and markers. URLs, paths and editable installs are not.
_REQUIREMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]*\])?\s*([<>=!~;(@ ]|$)")


def requirement_files(root):
    root = Path(root)
    return sorted(
        p.name
        for p in root.iterdir()
        if p.is_file() and p.name.startswith("requirements") and p.suffix == ".txt"
    )


_SKIP = {"node_modules", "site-packages", "__pycache__"}


def project_directories(root):
    """Workspace-relative directories that declare Python dependencies, in a
    fixed order: the root (``.``) and every directory below it with a
    ``requirements*.txt``, ``pyproject.toml``, ``setup.cfg``, ``Pipfile`` or
    lockfile."""
    root = Path(root)
    found = []
    for directory, names, filenames in os.walk(root):
        names[:] = sorted(
            n
            for n in names
            if n not in _SKIP
            and not n.startswith(".")
            # A virtual environment's packages are not the project's.
            and not (Path(directory) / n / "pyvenv.cfg").is_file()
        )
        if any(
            f in {"pyproject.toml", "setup.cfg", "Pipfile", *LOCKFILES}
            or (f.startswith("requirements") and f.endswith(".txt"))
            for f in filenames
        ):
            found.append(Path(directory).relative_to(root).as_posix())
    return found


# Lockfiles, in the order one is chosen when a directory has several.
LOCKFILES = ("uv.lock", "poetry.lock", "Pipfile.lock")


def lockfiles(root):
    """The workspace-relative lockfile each directory's pins come from."""
    root = Path(root)
    found = []
    for relative in project_directories(root):
        name = next((n for n in LOCKFILES if (root / relative / n).is_file()), None)
        if name is not None:
            found.append(name if relative == "." else f"{relative}/{name}")
    return found


def declared(root):
    """The requirement strings the workspace declares, in a fixed order.

    A directory with a lockfile contributes its pins (``name==version``) in
    place of its ``pyproject.toml``, ``setup.cfg`` and ``Pipfile`` ranges, so
    the index types against the versions the project runs."""
    root = Path(root)
    found = []
    for relative in project_directories(root):
        directory = root / relative
        for name in requirement_files(directory):
            found += _requirement_lines(directory / name, root)
        pins = _locked(directory)
        if pins is not None:
            found += pins
            continue
        found += _pyproject(directory / "pyproject.toml")
        found += _setup_cfg(directory / "setup.cfg")
        found += _pipfile(directory / "Pipfile")
    return sorted(set(found))


def _toml(path):
    """The TOML document at ``path``, or None when it cannot be read."""
    try:
        import tomllib
    except ImportError:  # Python 3.10: the tomli backport, a dependency there
        import tomli as tomllib
    try:
        return tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None


def _locked(directory):
    """The pins of the directory's first lockfile; None when it has none.

    Packages from a path, a VCS or a URL have no wheel index and are left
    out, as is the project itself."""
    for name in LOCKFILES:
        path = directory / name
        if not path.is_file():
            continue
        if name == "Pipfile.lock":
            try:
                document = json.loads(path.read_text())
            except (OSError, ValueError):
                return []
            pins = []
            for section in ("default", "develop"):
                for package, entry in (document.get(section) or {}).items():
                    if not isinstance(entry, dict) or not isinstance(
                        entry.get("version"), str
                    ):
                        continue
                    if any(k in entry for k in ("path", "file", "git", "editable")):
                        continue
                    markers = entry.get("markers")
                    pins.append(
                        package
                        + entry["version"]
                        + (f" ; {markers}" if isinstance(markers, str) else "")
                    )
            return [p for p in pins if _REQUIREMENT.match(p)]
        document = _toml(path)
        if document is None:
            return []
        needed_when = _uv_markers(document) if name == "uv.lock" else {}
        pins = []
        for package in document.get("package", []):
            if not isinstance(package, dict):
                continue
            package_name, version = package.get("name"), package.get("version")
            source = package.get("source")
            if not isinstance(package_name, str) or not isinstance(version, str):
                continue
            if name == "uv.lock":
                # registry: an index; editable, virtual, path, git: no wheel.
                if not (isinstance(source, dict) and "registry" in source):
                    continue
            elif isinstance(source, dict) and source.get("type") != "legacy":
                # Poetry: no source is PyPI, legacy a private index.
                continue
            markers = package.get("markers") or needed_when.get(
                _normalized(package_name)
            )
            pins.append(
                f"{package_name}=={version}"
                + (f" ; {markers}" if isinstance(markers, str) else "")
            )
        return [p for p in pins if _REQUIREMENT.match(p)]
    return None


def _available_versions(text):
    """The versions ``pip index versions`` lists."""
    for line in text.splitlines():
        if line.strip().startswith("Available versions:"):
            return [v.strip() for v in line.split(":", 1)[1].split(",") if v.strip()]
    return []


def _release(version):
    """A plain release's sort key (``0.1.55`` -> (0, 1, 55)); None for a
    pre-release, a post-release or a local version."""
    parts = version.split(".")
    if not all(p.isdigit() for p in parts):
        return None
    key = [int(p) for p in parts]
    while len(key) > 1 and key[-1] == 0:
        key.pop()
    return tuple(key)


def _nearest_version(version, available):
    """The release in ``available`` that stands in for a missing pinned
    ``version``: the next plain release up, else the last one below; None
    when the pin is not a plain release or none fits."""
    wanted = _release(version)
    if wanted is None:
        return None
    releases = sorted(
        (key, candidate)
        for candidate in available
        if (key := _release(candidate)) is not None and key != wanted
    )
    above = [c for key, c in releases if key > wanted]
    below = [c for key, c in releases if key < wanted]
    return above[0] if above else (below[-1] if below else None)


def _uv_markers(document):
    """{package: marker} for the uv.lock packages needed only under a
    marker: every dependency on one names a platform or Python version
    (``pywin32`` where ``sys_platform == 'win32'``,
    ``backports-asyncio-runner`` below Python 3.11). uv keeps markers on
    the dependency edges, not on the package, so a pin without them would
    ask pip for a wheel the platform never installs. An edge on an extra is
    taken as unconditional: every extra is installed."""
    edges = {}
    for package in document.get("package", []):
        if not isinstance(package, dict):
            continue
        groups = [package.get("dependencies")]
        for key in ("optional-dependencies", "dev-dependencies"):
            if isinstance(package.get(key), dict):
                groups.extend(package[key].values())
        for group in groups:
            for edge in group if isinstance(group, list) else ():
                if not isinstance(edge, dict) or not isinstance(edge.get("name"), str):
                    continue
                marker = edge.get("marker")
                if not isinstance(marker, str) or "extra" in marker:
                    marker = None
                edges.setdefault(_normalized(edge["name"]), []).append(marker)
    return {
        name: " or ".join(f"({m})" for m in sorted(set(markers)))
        for name, markers in edges.items()
        if markers and None not in markers
    }


def _pipfile(path):
    """Pipenv's packages and dev-packages; their versions are PEP 440."""
    if not path.is_file():
        return []
    document = _toml(path)
    if document is None:
        return []
    found = []
    for section in ("packages", "dev-packages"):
        for name, constraint in (document.get(section) or {}).items():
            extras = []
            if isinstance(constraint, dict):
                if any(k in constraint for k in ("path", "file", "git", "editable")):
                    continue
                extras = constraint.get("extras", [])
                constraint = constraint.get("version", "*")
            if not isinstance(constraint, str):
                continue
            found.append(
                name
                + (f"[{','.join(extras)}]" if extras else "")
                + ("" if constraint.strip() in {"", "*"} else constraint.strip())
            )
    return [r for r in found if _REQUIREMENT.match(r)]


_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)


def _requirements_text(path):
    """The text of a requirements file, decoded as pip decodes it: by its
    byte order mark when it has one (``pip freeze > requirements.txt`` in
    Windows PowerShell writes UTF-16), else as UTF-8."""
    data = path.read_bytes()
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            return data[len(bom) :].decode(encoding, errors="replace")
    return data.decode("utf-8", errors="replace")


def _requirement_lines(path, root, seen=None):
    seen = set() if seen is None else seen
    if path in seen or not path.is_file():
        return []
    seen.add(path)
    lines = []
    for raw in _requirements_text(path).splitlines():
        line = raw.split(" #")[0].strip()
        if line.startswith(("-r ", "--requirement ")):
            included = (path.parent / line.split(None, 1)[1]).resolve()
            if included.is_relative_to(root.resolve()):
                lines += _requirement_lines(included, root, seen)
        elif line and not line.startswith(("#", "-")) and _REQUIREMENT.match(line):
            if "://" not in line and " @ " not in line:
                lines.append(line)
    return lines


def _pyproject(path):
    if not path.is_file():
        return []
    document = _toml(path)
    if document is None:
        return []
    project = document.get("project", {})
    found = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        found += extra
    # PEP 735 groups; an include-group entry is a table, not a requirement.
    for group in document.get("dependency-groups", {}).values():
        found += [r for r in group if isinstance(r, str)]
    poetry = document.get("tool", {}).get("poetry", {})
    tables = [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {})]
    tables += [g.get("dependencies", {}) for g in poetry.get("group", {}).values()]
    for table in tables:
        for name, constraint in table.items():
            requirement = _poetry_requirement(name, constraint)
            if requirement is not None:
                found.append(requirement)
    return [r for r in found if isinstance(r, str) and _REQUIREMENT.match(r)]


def _poetry_requirement(name, constraint):
    """A Poetry dependency as a PEP 508 requirement; None for Python itself
    and for path, git and URL dependencies, which have no wheel index."""
    if name.lower() == "python":
        return None
    extras = []
    if isinstance(constraint, list):  # multiple constraints: take the first
        constraint = constraint[0] if constraint else "*"
    if isinstance(constraint, dict):
        if any(key in constraint for key in ("path", "git", "url")):
            return None
        extras = constraint.get("extras", [])
        constraint = constraint.get("version", "*")
    if not isinstance(constraint, str):
        return None
    specifier = ",".join(
        filter(None, (_poetry_specifier(c.strip()) for c in constraint.split(",")))
    )
    return name + (f"[{','.join(extras)}]" if extras else "") + specifier


def _poetry_specifier(constraint):
    """^1.2.3, ~1.2, 1.2.*, 1.2 and plain comparisons, as PEP 440."""
    if constraint in {"", "*"}:
        return ""
    if constraint[0] in "<>=!":
        return constraint
    if constraint.startswith(("^", "~")) and not constraint.startswith("~="):
        version = constraint[1:].strip()
        parts = [int(p) if p.isdigit() else 0 for p in version.split(".")]
        if constraint[0] == "^":
            # The first non-zero component may not change.
            index = next((i for i, p in enumerate(parts) if p), len(parts) - 1)
        else:
            index = 0 if len(parts) == 1 else 1
        upper = parts[: index + 1]
        upper[-1] += 1
        return f">={version},<{'.'.join(map(str, upper))}"
    if constraint.startswith("~="):
        return constraint
    if constraint.endswith(".*"):
        return "==" + constraint
    return "==" + constraint


def _setup_cfg(path):
    if not path.is_file():
        return []
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(path.read_text())
    except (configparser.Error, UnicodeDecodeError):
        return []
    found = []
    if parser.has_option("options", "install_requires"):
        found += parser.get("options", "install_requires").splitlines()
    if parser.has_section("options.extras_require"):
        for _, value in parser.items("options.extras_require"):
            found += value.splitlines()
    return [r.strip() for r in found if r.strip() and _REQUIREMENT.match(r.strip())]


def _typing_stubs(packages):
    """The django-stubs release for the Django installed (its newest for
    that Django feature release), unless the project installs them."""
    names = {p.split("==")[0].lower().replace("_", "-"): p for p in packages}
    django = names.get("django")
    if django is None or "django-stubs" in names:
        return []
    version = django.split("==")[1].split(".")
    if len(version) < 2 or not all(v.isdigit() for v in version[:2]):
        return []
    major, minor = int(version[0]), int(version[1])
    return [
        f"django-stubs<{major}.{minor + 1}",
        f"django-stubs-ext<{major}.{minor + 1}",
    ]


def _drop_replaced_metadata(site):
    """Remove the metadata of releases a later install into ``site``
    replaced.

    pip installs into a target directory by moving the new files over the
    old ones, so a package installed again at another release (a locked
    pin's stand-in over the release a dependency range pulled in, or the
    last of two conflicting pins) keeps the earlier release's
    ``.dist-info`` beside its own: the package would be listed at a release
    whose files are gone. The newest install's metadata is kept."""
    site = Path(site)
    if not site.is_dir():
        return
    releases = {}
    for entry in site.glob("*.dist-info"):
        name = entry.name[: -len(".dist-info")].rpartition("-")[0]
        record = entry / "RECORD"
        try:
            installed = (record if record.is_file() else entry).stat().st_mtime_ns
        except OSError:
            continue
        releases.setdefault(_normalized(name), []).append((installed, entry.name))
    for found in releases.values():
        for _, name in sorted(found)[:-1]:
            shutil.rmtree(site / name, ignore_errors=True)


def _drop_standard_modules(site):
    """Remove the top-level modules installed in ``site`` that the standard
    library also provides, and return their names.

    Old backports (``typing``, ``enum34``'s ``enum``, ``dataclasses``) install
    a module of a standard name. An interpreter finds the standard library
    before its site-packages, so they are never imported; on ``PYTHONPATH``
    (where the indexer reads the installed packages) they would come first
    and break every Python process given that path, pip's own included."""
    standard = set(sys.stdlib_module_names) - {"__future__"}
    removed = set()
    site = Path(site)
    if not site.is_dir():
        return []
    for entry in site.iterdir():
        name = entry.name.split(".", 1)[0] if entry.is_file() else entry.name
        if name not in standard:
            continue
        if entry.is_dir() and not entry.name.endswith((".dist-info", ".egg-info")):
            shutil.rmtree(entry, ignore_errors=True)
            removed.add(name)
        elif entry.is_file() and entry.suffix in (".py", ".pyc", ".so", ".pyd"):
            entry.unlink(missing_ok=True)
            removed.add(name)
    return sorted(removed)


def workspace_distributions(workspace):
    """The distributions the workspace's own projects build
    (``[project].name``, ``[tool.poetry].name``), by normalized name, each
    with the requirements its ``[project].dependencies`` declares: a
    requirement on one is the workspace's own source, never a release
    installed over it, and its dependencies are installed in its place."""
    names = {}
    for relative in project_directories(workspace):
        path = Path(workspace) / relative / "pyproject.toml"
        if not path.is_file():
            continue
        document = _toml(path)
        if document is None:
            continue
        needs = [
            r
            for r in document.get("project", {}).get("dependencies", [])
            if isinstance(r, str) and _REQUIREMENT.match(r)
        ]
        for name in (
            document.get("project", {}).get("name"),
            document.get("tool", {}).get("poetry", {}).get("name"),
        ):
            if isinstance(name, str) and name.strip():
                names[_normalized(name)] = needs
    return names


def _normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def install(root, scratch, *, environ=None, timeout=600, provided=()):
    """Install the declared dependencies under ``scratch``.

    Returns ``{"status", "python", "projects", "lockfiles", "requirements",
    "packages", "failed", "without_dependencies", "stubs", "detail", "bin",
    "site"}``; ``stubs`` names the type stubs added for a library that types
    itself only through them (django-stubs for Django);
    ``projects`` names the directories the requirements were read from,
    ``lockfiles`` those pinned by a lockfile. ``without_dependencies`` names
    the requirements installed from their own wheel although one of their
    dependencies has none: the indexer reads their source, nothing runs it.
    ``substituted`` names each locked pin the index no longer serves (a
    release removed after the lockfile was written) and the nearest release
    installed in its place, the next one up else the last one below.
    ``status`` is ``none`` (nothing declared), ``installed``, ``partial``
    (some requirements, or their dependencies, have no installable wheel) or
    ``failed`` (none could be installed, or pip is unavailable). ``bin``
    holds the empty interpreter scip-python runs, ``site`` the packages.
    A requirement on a distribution in ``provided`` (the workspace's own,
    see ``workspace_distributions``) is listed under ``provided`` and not
    installed; that distribution's own requirements are, in its place.
    """
    scratch = Path(scratch)
    env = dict(os.environ if environ is None else environ)
    environment = scratch / "python"
    site = scratch / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(environment)],
        check=True,
        capture_output=True,
        timeout=120,
    )
    provided = (
        dict(provided)
        if isinstance(provided, dict)
        else {name: [] for name in provided}
    )

    def own(requirement):
        name = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
        return name is not None and _normalized(name.group(0)) in provided

    requirements, skipped = set(), []
    for requirement in declared(root):
        if own(requirement):
            skipped.append(requirement)
            name = _normalized(re.match(r"[A-Za-z0-9._-]+", requirement).group(0))
            requirements.update(r for r in provided[name] if not own(r))
        else:
            requirements.add(requirement)
    requirements, merged = _one_release_each(requirements)
    outcome = {
        "projects": project_directories(root),
        "lockfiles": lockfiles(root),
        "status": "none",
        "python": "{}.{}.{}".format(*sys.version_info[:3]),
        "requirements": requirements,
        "packages": [],
        "failed": [],
        "without_dependencies": [],
        "substituted": [],
        "stubs": [],
        "provided": skipped,
        "merged": merged,
        "detail": None,
        "bin": str(environment / ("Scripts" if os.name == "nt" else "bin")),
        "site": str(site),
    }
    if not requirements:
        return outcome
    slot = _environment_slot(requirements, env)
    if _restore_environment(slot, site, outcome):
        return outcome
    found = _install(requirements, site, outcome, env, timeout)
    if found["status"] == "partial":
        # Whether what failed failed for good (no wheel), not for a fault
        # that may pass: an index made with these packages is then as good
        # as another install would give, and is kept (indexers).
        found["settled"] = _settled(found, env, timeout)
    if slot is not None and _closed(found) and _settled(found, env, timeout):
        _keep_environment(slot, site, found)
    return found


def _one_release_each(requirements):
    """The requirements with one release of each package, and what was set
    aside: ``[{"kept", "dropped"}]``.

    Two lockfiles of one workspace (a library and its examples) can pin a
    package to different releases, and a library the workspace provides
    brings its own ranges beside the lockfile pins of the same packages.
    pip cannot install both pins of a package into one set, so the newest
    pinned release is kept; a range on a package that is also pinned adds
    nothing but a chance for pip to choose, so the pin is kept. A pin under
    a marker (``; python_version < "3.10"``) applies only where the marker
    holds, so only pins with the same marker are merged, and a range gives
    way only to an unconditional pin."""
    pins, others = {}, []
    for requirement in requirements:
        exact = _EXACT.fullmatch(requirement.strip())
        if exact is None:
            others.append(requirement)
            continue
        name, _, rest = requirement.partition("==")
        name = _normalized(re.sub(r"\[.*\]", "", name).strip())
        version = re.split(r"[ ;]", rest.strip(), maxsplit=1)[0]
        marker = (exact.group(1) or "").strip()
        pins.setdefault((name, marker), []).append((version, requirement))
    kept, merged = [], []
    for (name, marker), found in sorted(pins.items()):
        found.sort(key=lambda pin: (_release(pin[0]) or (), pin[0]))
        newest = found[-1]
        kept += [r for v, r in found if v == newest[0]]
        dropped = sorted({r for v, r in found if v != newest[0]})
        if dropped:
            merged.append({"kept": newest[1], "dropped": dropped})
    unconditional = {name for name, marker in pins if not marker}
    for requirement in others:
        name = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
        if name is not None and _normalized(name.group(0)) in unconditional:
            pin = next(
                r
                for r in kept
                if _normalized(re.match(r"[A-Za-z0-9._-]+", r).group(0))
                == _normalized(name.group(0))
                and not (_EXACT.fullmatch(r.strip()).group(1) or "").strip()
            )
            merged.append({"kept": pin, "dropped": [requirement]})
        else:
            kept.append(requirement)
    return sorted(set(kept)), merged


# Bumped when what a kept environment holds changes.
ENVIRONMENT_VERSION = 1
# A requirement pinned to one release: name==version, an optional marker.
_EXACT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\[\],-]*==[^ ;*]+(\s*;.*)?")
# What a kept environment's install produced, beside the packages.
_KEPT_FIELDS = (
    "status",
    "packages",
    "failed",
    "without_dependencies",
    "substituted",
    "stubs",
    "detail",
    "shadowing",
    "settled",
)


def _environment_slot(requirements, env):
    """The cache directory of the environment these requirements install,
    named by the interpreter, pip, the platform, pip's settings in the
    environment, and the requirements; None without pip's version."""
    from hashlib import sha256
    import sysconfig

    try:
        from importlib.metadata import version

        pip_version = version("pip")
    except Exception:
        return None
    from deepthought.common.cache import cache_directory

    name = sha256(
        json.dumps(
            {
                "version": ENVIRONMENT_VERSION,
                "python": sys.version,
                "implementation": sys.implementation.cache_tag,
                "platform": sysconfig.get_platform(),
                "pip": pip_version,
                "settings": sorted(
                    [k, v] for k, v in env.items() if k.upper().startswith("PIP_")
                ),
                "requirements": requirements,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return cache_directory() / "python-environments" / name


def _restore_environment(slot, site, outcome):
    """Fill ``site`` and ``outcome`` from a kept environment; False when
    there is none."""
    if slot is None:
        return False
    try:
        kept = json.loads((slot / "outcome.json").read_text())
        if not (slot / "site-packages").is_dir():
            return False
        shutil.rmtree(site)
        shutil.copytree(slot / "site-packages", site, symlinks=True)
        outcome.update({k: kept[k] for k in _KEPT_FIELDS if k in kept})
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def _closed(outcome):
    """Whether every package installed is one a requirement pins to that
    release, so the requirements left pip no choice and a later install
    would install the same files."""
    pinned = set()
    stand_ins = [swap["installed"] for swap in outcome.get("substituted", ())]
    for requirement in outcome["requirements"] + stand_ins:
        if _EXACT.fullmatch(requirement.strip()):
            name, _, rest = requirement.partition("==")
            name = _normalized(re.sub(r"\[.*\]", "", name).strip())
            pinned.add((name, re.split(r"[ ;]", rest.strip(), maxsplit=1)[0]))
    installed = set()
    for package in outcome["packages"]:
        name, _, version = package.partition("==")
        installed.add((_normalized(name), version.strip()))
    return bool(installed) and installed <= pinned


def _settled(outcome, env, timeout):
    """Whether another install would come out the same: every requirement
    installed, or the package index answered for each one that failed (its
    release, or a wheel it needs, is not there), so none failed for a
    network fault or a timeout."""
    if outcome["status"] == "installed":
        return True
    if outcome["status"] != "partial":
        return False
    for requirement in outcome["failed"] + outcome["without_dependencies"]:
        name = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
        try:
            listed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "--disable-pip-version-check",
                    "--no-input",
                    "index",
                    "versions",
                    name.group(0),
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                env={**env, "PYTHONNOUSERSITE": "1"},
                check=False,
            )
        except (OSError, subprocess.SubprocessError, AttributeError):
            return False
        if listed.returncode:
            return False
    return True


def _keep_environment(slot, site, outcome):
    """Keep a finished environment (see ``_settled``)."""
    staged = slot.with_name(slot.name + f".{os.getpid()}")
    try:
        shutil.rmtree(staged, ignore_errors=True)
        staged.mkdir(parents=True)
        shutil.copytree(site, staged / "site-packages", symlinks=True)
        (staged / "outcome.json").write_text(
            json.dumps({k: outcome[k] for k in _KEPT_FIELDS if k in outcome})
        )
        shutil.rmtree(slot, ignore_errors=True)
        os.replace(staged, slot)
    except OSError:
        shutil.rmtree(staged, ignore_errors=True)


# How many requirements are checked for wheels at once (``_install``).
WHEEL_CHECKS = 8


def _install(requirements, site, outcome, env, timeout):
    """Install ``requirements`` into ``site`` and fill ``outcome``."""

    def pip(*arguments):
        try:
            return subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "--disable-pip-version-check",
                    "--no-input",
                    *arguments,
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                env={**env, "PYTHONNOUSERSITE": "1"},
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None

    def install_all(items, *options):
        return pip(
            "install",
            "--only-binary",
            ":all:",
            "--target",
            str(site),
            "--upgrade",
            *options,
            *items,
        )

    result = install_all(requirements)
    if result is None or result.returncode:
        # One requirement without a wheel must not cost the rest: each is
        # tried alone, and the ones pip refuses are named.
        outcome["detail"] = (
            "pip timed out" if result is None else (result.stderr or "")[-2000:]
        )

        def alone(requirement):
            """None when ``requirement`` installs from wheels alone, else
            "failed" or "without_dependencies"."""
            tried = pip("install", "--dry-run", "--only-binary", ":all:", requirement)
            if tried is not None and not tried.returncode:
                return None
            # Its own wheel may still exist when a dependency has none
            # (instana needs fysom, a source-only package): its source
            # is what the indexer reads, so it is installed on its own.
            own = pip(
                "install",
                "--dry-run",
                "--only-binary",
                ":all:",
                "--no-deps",
                requirement,
            )
            if own is None or own.returncode:
                return "failed"
            return "without_dependencies"

        # Each check is a pip of its own, mostly waiting on the package
        # index: they run side by side, and are recorded in order.
        with ThreadPoolExecutor(max_workers=WHEEL_CHECKS) as pool:
            verdicts = list(pool.map(alone, requirements))
        for requirement, verdict in zip(requirements, verdicts):
            if verdict is not None:
                outcome[verdict].append(requirement)
        # The rest are installed together, so pip resolves them as one set
        # and a lockfile's pins stay the versions installed.
        rest = [
            r
            for r in requirements
            if r not in outcome["failed"] and r not in outcome["without_dependencies"]
        ]
        together = install_all(rest) if rest else None
        if rest and (together is None or together.returncode):
            # They conflict (two services pin different versions): each is
            # installed in turn, and the one installed last wins.
            for requirement in rest:
                alone = install_all([requirement])
                if alone is None or alone.returncode:
                    outcome["failed"].append(requirement)
        for requirement in list(outcome["without_dependencies"]):
            own = install_all([requirement], "--no-deps")
            if own is None or own.returncode:
                outcome["without_dependencies"].remove(requirement)
                outcome["failed"].append(requirement)
        # A pinned release the index no longer serves (removed after the
        # lockfile was written): the nearest release it does serve, the
        # next one up, else the last one below, stands in for it. A
        # lockfile pins the locked release's dependencies too, so with one
        # the stand-in comes alone: its own dependency ranges would move
        # those packages off their pins.
        alone = ("--no-deps",) if outcome["lockfiles"] else ()
        for requirement in list(outcome["failed"]):
            pinned = re.fullmatch(
                r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^ ;]+)(\s*;.*)?", requirement
            )
            if pinned is None:
                continue
            name, version, marker = pinned.group(1), pinned.group(2), pinned.group(3)
            listed = pip("index", "versions", "--only-binary", ":all:", name)
            if listed is None or listed.returncode:
                continue
            available = _available_versions(listed.stdout)
            if version in available:
                continue
            nearest = _nearest_version(version, available)
            if nearest is None:
                continue
            stand_in = f"{name}=={nearest}{marker or ''}"
            done = install_all([stand_in], *alone)
            if done is None or done.returncode:
                continue
            outcome["failed"].remove(requirement)
            outcome["substituted"].append(
                {"locked": requirement, "installed": stand_in}
            )

    _drop_replaced_metadata(site)
    outcome["shadowing"] = _drop_standard_modules(site)

    def installed():
        listed = pip("list", "--path", str(site), "--format", "freeze")
        if listed is None or listed.returncode:
            return []
        return sorted(
            line.strip() for line in listed.stdout.splitlines() if "==" in line
        )

    outcome["packages"] = installed()
    stubs = _typing_stubs(outcome["packages"])
    if stubs:
        # Django types its managers and querysets only in django-stubs: with
        # them the indexer types Check.objects.create() as a Check, and its
        # fields' accesses resolve. Type stubs only, so nothing runs; their
        # own dependencies are not installed, so the project's Django stays.
        added = install_all(stubs, "--no-deps")
        if added is not None and not added.returncode:
            outcome["stubs"] = stubs
            outcome["packages"] = installed()
    if outcome["failed"] == requirements:
        outcome["status"] = "failed"
    else:
        incomplete = outcome["failed"] or outcome["without_dependencies"]
        outcome["status"] = "partial" if incomplete else "installed"
    return outcome
