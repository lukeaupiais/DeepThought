"""TypeORM's default table names, from TypeORM's own naming strategy.

``native/names.js`` calls ``DefaultNamingStrategy.tableName`` of the
typeorm release the entity's project pins, installed into the cache with
``npm install --ignore-scripts`` (no package scripts run, and nothing of the
analyzed project is loaded). The release is looked up from the entity's
directory up to the repository root: an installed ``node_modules/typeorm``,
then a lockfile entry (npm, pnpm, yarn or bun), then a declared ``typeorm``
in a package.json, a range resolved to its newest release with ``npm view``.
An installed or locked release anywhere up the tree wins over a range in a
nearer package.json.

An entity whose release cannot be found or installed, or with no ``node``
or ``npm``, gets no default name, and the reason is returned for a warning.

A project that sets its own ``namingStrategy`` (``new X()`` in its
DataSource options) gets X's names instead: X's file alone is compiled with
the project's typescript and evaluated in a fresh context whose imports are
the pinned typeorm's own modules (anything else is an empty module), under
Node's permission model (no writes, processes or workers).
"""

from importlib import resources
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from deepthought.common.npm import enclosing_directories, npm_view, read_json
from deepthought.common.cache import cache_directory

_TIMEOUT = 300
_RELEASE = r"\d+\.\d+\.\d+[0-9A-Za-z.+-]*"
# pnpm and bun key entries typeorm@<release>; yarn writes the release on
# the line after the typeorm@<range> key.
_LOCKED = (
    # pnpm 6-8 keys start with "/" (/typeorm@0.3.20); a scoped package
    # whose name ends in typeorm (@nestjs/typeorm@10.0.2) is not typeorm.
    re.compile(rf"(?:^|[\s\"'])/?typeorm@({_RELEASE})(?=[\s\"'(:,])", re.M),
    re.compile(rf"^\"?typeorm@[^\n]*:\n\s+version:? \"?({_RELEASE})", re.M),
)


def _locked(directory):
    lock = read_json(directory / "package-lock.json")
    if isinstance(lock, dict):
        entry = (lock.get("packages") or {}).get("node_modules/typeorm")
        if isinstance(entry, dict) and entry.get("version"):
            return entry["version"]
        entry = (lock.get("dependencies") or {}).get("typeorm")  # lockfile v1
        if isinstance(entry, dict) and entry.get("version"):
            return entry["version"]
    for name in ("pnpm-lock.yaml", "yarn.lock", "bun.lock"):
        try:
            text = (directory / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        releases = {m for pattern in _LOCKED for m in pattern.findall(text)}
        if len(releases) == 1:
            return releases.pop()
    return None


def project_release(root, file):
    """("release", version) or ("range", spec) of the typeorm the entity
    ``file`` (relative to ``root``) belongs to, or None."""
    for directory in enclosing_directories(root, file):
        installed = read_json(directory / "node_modules" / "typeorm" / "package.json")
        if isinstance(installed, dict) and installed.get("version"):
            return "release", installed["version"]
        locked = _locked(directory)
        if locked:
            return "release", locked
    for directory in enclosing_directories(root, file):
        manifest = read_json(directory / "package.json")
        if not isinstance(manifest, dict):
            continue
        for section in ("dependencies", "devDependencies", "peerDependencies"):
            declared = manifest.get(section)
            if isinstance(declared, dict) and isinstance(declared.get("typeorm"), str):
                return "range", declared["typeorm"]
    return None


def install(npm, release, environ):
    """The directory of typeorm ``release``, installed into the cache when
    missing."""
    if not re.fullmatch(r"[0-9A-Za-z.+-]+", release):
        raise RuntimeError(f"not a typeorm release: {release!r}")
    target = cache_directory(environ) / "typeorm" / release
    package = target / "node_modules" / "typeorm"
    if (package / "package.json").is_file():
        return package
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = tempfile.mkdtemp(dir=target.parent, prefix=".install-")
    try:
        completed = subprocess.run(
            [
                npm,
                "install",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--no-save",
                "--omit=peer",
                "--omit=optional",
                "--prefix",
                scratch,
                f"typeorm@{release}",
            ],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            env=environ,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"npm install typeorm@{release} failed: "
                f"{completed.stderr.strip()[:300]}"
            )
        try:
            os.replace(scratch, target)
        except OSError:
            if not (package / "package.json").is_file():
                raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return package


def table_names(root, entities, environ=None, strategy=None):
    """(names, unread): ``names`` maps (file, class name) to TypeORM's
    default table name for ``entities`` [(file, class name)], and
    ``unread`` maps each file with no name to the reason.

    ``strategy``, from ``project_strategy``, names the project's own naming
    strategy class, used instead of TypeORM's default."""
    return _names(root, entities, environ, strategy)


# A DataSource's options naming the strategy class it constructs.
_STRATEGY = re.compile(rb"namingStrategy\s*:\s*new\s+([A-Za-z_$][\w$]*)\s*\(")
# Comments, and the strings and template texts a comment marker may sit in.
_COMMENT_OR_TEXT = re.compile(
    rb"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`",
    re.S,
)
# A class declaration and what it extends or implements.
_CLASS = re.compile(
    rb"\bclass\s+([A-Za-z_$][\w$]*)\s*(?:<[^{]*?>\s*)?"
    rb"((?:extends|implements)\b[^{]*)\{"
)
_HERITAGE_NAME = re.compile(rb"[A-Za-z_$][\w$]*")
# Names a file imports from typeorm itself (typeorm or typeorm/...):
# import {A, B as C}, import * as T / import T, and the require forms.
_TYPEORM_SOURCE = rb"[\"']typeorm(?:/[^\"']*)?[\"']"
_TYPEORM_IMPORT = re.compile(
    rb"import\s*(?:type\s+)?\{([^}]*)\}\s*from\s*"
    + _TYPEORM_SOURCE
    + rb"|import\s+(?:\*\s*as\s+)?([A-Za-z_$][\w$]*)\s+from\s*"
    + _TYPEORM_SOURCE
    + rb"|(?:const|let|var)\s*\{([^}]*)\}\s*=\s*require\s*\(\s*"
    + _TYPEORM_SOURCE
    + rb"|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*require\s*\(\s*"
    + _TYPEORM_SOURCE
)
_TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|testdata|e2e[^/]*|fixtures?|__mocks__)/"
    r"|\.(test|spec|e2e-spec)\.[cm]?[jt]sx?$"
)


def _code(content):
    """``content`` with its comments blanked (strings and template texts
    kept, so a comment marker inside one is not a comment)."""
    return _COMMENT_OR_TEXT.sub(
        lambda m: b" " * len(m.group(0)) if m.group(0)[:1] == b"/" else m.group(0),
        content,
    )


def _typeorm_strategies(scripts):
    """Classes declared in ``scripts`` that extend or implement something
    imported from typeorm, directly or through another such class."""
    heritage = {}
    for file, content in scripts:
        code = _code(content)
        imported = set()
        for match in _TYPEORM_IMPORT.finditer(code):
            for group in (match.group(1), match.group(3)):
                for part in (group or b"").split(b","):
                    words = re.split(rb"[\s:]+", part.strip())
                    if words and words[0] == b"type":
                        words = words[1:]
                    if words and words[-1]:
                        imported.add(words[-1].decode())
            for group in (match.group(2), match.group(4)):
                if group:
                    imported.add(group.decode())
        for match in _CLASS.finditer(code):
            names = {
                n.decode()
                for n in _HERITAGE_NAME.findall(match.group(2))
                if n not in (b"extends", b"implements")
            }
            heritage.setdefault(match.group(1).decode(), []).append((names, imported))
    found = {
        name
        for name, declared in heritage.items()
        if any(names & imported for names, imported in declared)
    }
    while True:
        more = {
            name
            for name, declared in heritage.items()
            if name not in found and any(names & found for names, _ in declared)
        }
        if not more:
            return found, set(heritage)
        found |= more


def project_strategy(root, scripts):
    """The project's naming strategy, from ``scripts`` [(file, content)]:
    (strategy, None) with strategy {file, name, typescript} for the class
    the options construct, declared exported in exactly one file; else
    (None, reason).

    Options in comments and in test files are not the project's, and a
    class the project declares counts only when it extends or implements
    something from typeorm (an option of another library may also be
    called namingStrategy)."""
    names = {
        m.group(1).decode()
        for file, content in scripts
        if not _TEST_FILE.search(file)
        for m in _STRATEGY.finditer(_code(content))
    }
    strategies, declared = _typeorm_strategies(scripts)
    names = {n for n in names if n in strategies or n not in declared}
    if not names:
        return None, None
    if len(names) != 1:
        return None, ("several naming strategy classes: " + ", ".join(sorted(names)))
    (name,) = names
    declared = re.compile(rb"\bexport\s+class\s+" + re.escape(name.encode()) + rb"\b")
    files = sorted(file for file, content in scripts if declared.search(content))
    if len(files) != 1:
        return None, f"naming strategy {name} is declared in {len(files)} files"
    (file,) = files
    typescript = None
    if not file.endswith((".js", ".cjs")):
        for directory in enclosing_directories(root, file):
            candidate = directory / "node_modules" / "typescript"
            if (candidate / "package.json").is_file():
                typescript = str(candidate)
                break
        else:
            typescript = _indexer_typescript()
            if typescript is None:
                return None, f"no typescript package installed to compile {file}"
    return {
        "file": str(Path(root) / file),
        "name": name,
        "typescript": typescript,
    }, None


def _indexer_typescript():
    """The typescript package scip-typescript runs with, for a project
    whose own is not installed."""
    from deepthought.analysis.tools.scip.indexers import INDEXERS, locate

    found = locate(INDEXERS["scip-typescript"], install=False)
    if found is None:
        return None
    for directory in Path(os.path.realpath(found)).parents:
        candidate = directory / "node_modules" / "typescript"
        if (candidate / "package.json").is_file():
            return str(candidate)
        if directory.name == "node_modules":
            return None
    return None


def column_names(root, requests, environ=None, strategy=None):
    """(names, unread) for ``requests`` [(file, request)], a request being
    ("column", property, custom name or None, embedded prefixes) for
    ``DefaultNamingStrategy.columnName`` or ("join", relation property,
    referenced column) for ``joinColumnName``: ``names`` maps (file,
    request) to the column name. ``strategy`` as for ``table_names``."""
    return _names(root, requests, environ, strategy)


def _key(request):
    if isinstance(request, str):
        return request
    return json.dumps(
        [list(r) if isinstance(r, tuple) else r for r in request],
        separators=(",", ":"),
    )


def _names(root, entities, environ=None, strategy=None):
    environ = dict(os.environ if environ is None else environ)
    node, npm = (
        shutil.which("node", path=environ.get("PATH")),
        shutil.which("npm", path=environ.get("PATH")),
    )
    names, unread = {}, {}
    if node is None or npm is None:
        for file, _ in entities:
            unread[file] = "node and npm are required to run TypeORM's naming"
        return names, unread
    by_release, resolved = {}, {}
    for file, entity in entities:
        found = project_release(root, file)
        if found is None:
            unread[file] = (
                "no typeorm release: no typeorm in a package.json, lockfile or "
                "node_modules from this directory up"
            )
            continue
        try:
            if found not in resolved:
                kind, value = found
                if kind == "release":
                    resolved[found] = value
                else:
                    releases = npm_view(
                        npm, f"typeorm@{value}", "version", environ=environ
                    )
                    resolved[found] = (
                        releases[-1] if isinstance(releases, list) else releases
                    )
        except (RuntimeError, ValueError, subprocess.SubprocessError) as error:
            resolved[found] = error
        release = resolved[found]
        if isinstance(release, Exception):
            unread[file] = f"typeorm {found[1]}: {release}"
            continue
        by_release.setdefault(release, []).append((file, entity))
    script = resources.files(__package__).joinpath("native/names.js")
    for release, group in sorted(by_release.items()):
        try:
            package = install(npm, release, environ)
            with resources.as_file(script) as path:
                command = [node, str(path), str(package)]
                if strategy is not None:
                    command[1:1] = ["--permission", "--allow-fs-read=*"]
                    command.append(json.dumps(strategy))
                completed = subprocess.run(
                    command,
                    input=json.dumps(
                        [
                            e
                            if isinstance(e, str)
                            else [list(r) if isinstance(r, tuple) else r for r in e]
                            for e in sorted({entity for _, entity in group}, key=_key)
                        ]
                    ),
                    capture_output=True,
                    text=True,
                    timeout=_TIMEOUT,
                )
            if completed.returncode != 0:
                raise RuntimeError(
                    f"typeorm {release} naming failed: {completed.stderr.strip()[:300]}"
                )
            tables = json.loads(completed.stdout)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            for file, _ in group:
                unread[file] = f"typeorm {release}: {e}"
            continue
        for file, entity in group:
            names[file, entity] = tables[_key(entity)]
    return names, unread
