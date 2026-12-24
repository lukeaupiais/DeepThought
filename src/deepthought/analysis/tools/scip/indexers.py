"""Pinned SCIP indexers: the engine's primary source of symbol facts.

Each supported language is indexed by one pinned SCIP indexer. Indexers are
required dependencies: one that is missing, the wrong version, or failing is
reported per file, so a file with no index is never mistaken for a file
without references. No installation or network operation happens here;
``deepthought indexers`` lists what is needed.

Every index is written with a source receipt (``<index>.sources.json``) that
binds it to the bytes it was built from, as ``scip_indexing`` does for the
TypeScript-only v1 profile.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import dataclasses
from dataclasses import dataclass, field
from hashlib import sha256
import importlib
from importlib import resources
import json
import math
import os
import posixpath
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from deepthought.common.path_patterns import matches_any
from deepthought.common import scratch as scratch_directories
from deepthought.common.memory import HEAVY_NEED, available_memory, heavy_program
from deepthought.common.walk import is_go_vendor, kept_directories
from deepthought.analysis.adapters.languages.go.callgraph import (
    early_call_graph_running,
    wait_early,
)
from deepthought.analysis.adapters.languages.typescript.dependencies import (
    pnpm_workspace,
    workspace_patterns,
)
from deepthought.core.models import Diagnostic, is_relative_file

from .contributions import index_passes

PROFILE_VERSION = 2

# Directories never read as sources: VCS data, caches and dependency trees
# that belong to another project.
_SKIP_DIRECTORIES = {".git", ".hg", ".svn", "__pycache__", ".bin"}


@dataclass(frozen=True)
class IndexerSpec:
    name: str
    version: str
    languages: tuple
    environment_variable: str
    # Column unit the indexer writes when a document leaves it unspecified.
    position_encoding: str
    source_suffixes: frozenset
    configuration_names: frozenset = field(default_factory=frozenset)
    # Dependency directories this language reads as inputs (TypeScript reads
    # installed types from node_modules); others skip them.
    reads_node_modules: bool = False
    # The characters that end a line where the indexer counts lines, as a
    # regular expression: its occurrence lines are counted the same way.
    line_breaks: str = r"\r\n|[\r\n]"

    @property
    def profile(self):
        return f"{self.name}-v{PROFILE_VERSION}"


DEFAULT_PROJECT_NAME = "workspace"

INDEXERS = {
    spec.name: spec
    for spec in (
        IndexerSpec(
            "scip-typescript",
            "0.6.2",
            ("typescript", "javascript"),
            "DEEPTHOUGHT_SCIP_TYPESCRIPT",
            "utf-16",
            frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"}),
            frozenset(
                {
                    "package.json",
                    "tsconfig.json",
                    "jsconfig.json",
                    "yarn.lock",
                    "pnpm-lock.yaml",
                    "pnpm-workspace.yaml",
                    "package-lock.json",
                }
            ),
            reads_node_modules=True,
            # The TypeScript scanner ends lines at the ECMAScript line
            # terminators: CR, LF, CRLF, U+2028 and U+2029.
            line_breaks=r"\r\n|[\r\n\u2028\u2029]",
        ),
        IndexerSpec(
            "scip-python",
            "0.6.8",
            ("python",),
            "DEEPTHOUGHT_SCIP_PYTHON",
            # Pyright positions count UTF-16 code units, as LSP does.
            "utf-16",
            frozenset({".py", ".pyi"}),
            frozenset(
                {"pyproject.toml", "setup.cfg", "setup.py", "pyrightconfig.json"}
            ),
        ),
        IndexerSpec(
            "scip-go",
            # 0.1.26 knew the standard library from a list built into it: the
            # uuid package Go 1.27 added (imported by database/sql/driver)
            # was taken for a module's package without a module, and the run
            # stopped. 0.2.x reads it from the go command. 0.2.8 and later
            # write only typed_range, which this reader does not decode yet.
            "0.2.7",
            ("go",),
            "DEEPTHOUGHT_SCIP_GO",
            # go/token columns are byte offsets.
            "utf-8",
            frozenset({".go"}),
            frozenset({"go.mod", "go.sum", "go.work", "go.work.sum"}),
            # go/token starts a line after each LF only; a CR or U+2028
            # (inside a string literal) is a character of the line.
            line_breaks=r"\n",
        ),
    )
}

LANGUAGE_INDEXERS = {
    language: spec for spec in INDEXERS.values() for language in spec.languages
}

# Source suffix -> language, for coverage of files no indexer has seen.
LANGUAGE_SUFFIXES = {
    ".py": "python",
    ".pyi": "python",
    ".go": "go",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}


def _hash(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("SCIP input must be a regular non-symlink file")
    return sha256(path.read_bytes()).hexdigest()


def _digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


# What an index's receipt records about its inputs and its output, rather
# than about the run that made it: the source files' digests, the index's own
# digest and the documents it holds.
_RUN_INPUTS = frozenset(
    {
        "files",
        "index_sha256",
        "documents",
        "dropped_outside_workspace",
        # The files a live save indexed again (``_index_changed``): the
        # rest of the facts keep the kept index's stamp.
        "changed_only",
    }
)


def _stamp(receipt):
    """The digest the facts read from an index carry as ``receipt``: its
    receipt apart from the inputs and output (``_RUN_INPUTS``), so the
    indexer, its version and executable, arguments, project, module and
    dependencies. A change to the source then changes the facts it changes,
    not the stamp of every fact from the same index; the whole receipt's
    digest stays in the report (``receipt_sha256``)."""
    return _digest({k: v for k, v in receipt.items() if k not in _RUN_INPUTS})


# scip-go reads the packages a module imports from the export data the go
# command writes, through golang.org/x/tools/go/packages. scip-go 0.2.7 is
# released built with x/tools 0.45, which cannot read the export data Go 1.27
# writes (version 5): every call into another package then had no symbol.
# scipgo/go.mod pins scip-go 0.2.7 with this x/tools.
SCIP_GO_TOOLS = (0, 53, 0)
SCIP_GO_PACKAGE = "github.com/scip-code/scip-go/cmd/scip-go"


def _tools_version(binary, environ):
    """The golang.org/x/tools version (a tuple) ``binary`` was built with, as
    ``go version -m`` reports; None when it is not a Go binary or go cannot
    say."""
    go = shutil.which("go", path=environ.get("PATH"))
    if go is None:
        return None
    try:
        built = subprocess.run(
            [go, "version", "-m", str(binary)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=dict(environ),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in built.splitlines():
        fields = line.split()
        if fields[:2] in (["dep", "golang.org/x/tools"], ["mod", "golang.org/x/tools"]):
            numbers = re.match(
                r"v(\d+)\.(\d+)\.(\d+)", fields[2] if len(fields) > 2 else ""
            )
            return tuple(map(int, numbers.groups())) if numbers else None
    return None


def _scip_go(found, environ, install):
    """PATH's scip-go, unless go says it was built with an x/tools older than
    ``SCIP_GO_TOOLS``; then the pinned build, made into the cache when
    ``install`` (None when it cannot be built or ``install`` is false)."""
    version = _tools_version(found, environ)
    if version is None or version >= SCIP_GO_TOOLS:
        return found
    return _scip_go_build(environ) if install else None


def _scip_go_build(environ):
    from deepthought.analysis.adapters.languages.go.facts import build

    go = shutil.which("go", path=environ.get("PATH"))
    if go is None:
        return None
    try:
        return build(
            go,
            timeout=900,
            program="scipgo",
            package=SCIP_GO_PACKAGE,
            directory=resources.files(__package__).joinpath("native", "scipgo"),
        )[0]
    except (OSError, subprocess.SubprocessError):
        return None


def locate(spec, environ=None, install=True):
    """The indexer executable: ``$DEEPTHOUGHT_SCIP_*`` if set, else PATH.
    A scip-go on PATH built with an x/tools that cannot read the go command's
    export data is replaced by scip-go built from ``scipgo/go.mod`` (into the
    cache, when ``install``)."""
    environ = os.environ if environ is None else environ
    configured = environ.get(spec.environment_variable)
    if configured:
        path = Path(configured)
        return path if path.is_file() and os.access(path, os.X_OK) else None
    found = shutil.which(spec.name, path=environ.get("PATH"))
    if found and spec.name == "scip-go":
        return _scip_go(Path(found), environ, install)
    return Path(found) if found else None


def _virtualenv(directory):
    return (Path(directory) / "pyvenv.cfg").is_file()


def capture_inputs(workspace, spec, excluded=()):
    """sha256 of every source and configuration file the indexer may read."""
    root = Path(workspace).resolve(strict=True)
    excluded = {Path(p).absolute() for p in excluded}
    files = {}
    for directory, names, filenames in os.walk(root, followlinks=False):
        names[:] = sorted(
            name
            for name in names
            if name not in _SKIP_DIRECTORIES
            and not (Path(directory) / name).is_symlink()
            and not _virtualenv(Path(directory) / name)
            and (spec.reads_node_modules or name != "node_modules")
        )
        for name in sorted(filenames):
            path = Path(directory) / name
            if path in excluded or path.is_symlink():
                continue
            if (
                path.suffix in spec.source_suffixes
                or name in spec.configuration_names
                or (spec.reads_node_modules and path.suffix == ".json")
                or (spec.name == "scip-python" and _requirements(name))
            ):
                files[path.relative_to(root).as_posix()] = _hash(path)
    return files


def _requirements(name):
    return name.startswith("requirements") and name.endswith(".txt")


def source_files(workspace, languages):
    """Repository-relative source files of the given languages in the folders
    the rest of the analysis reads (``kept_directories``: no dependency tree,
    other checkout inside this one, or build output), outside virtual
    environments."""
    root = Path(workspace).resolve(strict=True)
    found = {}
    for directory, names, filenames in os.walk(root, followlinks=False):
        names[:] = sorted(
            name
            for name in kept_directories(directory, names)
            if name not in _SKIP_DIRECTORIES
            and not (Path(directory) / name).is_symlink()
            and not _virtualenv(Path(directory) / name)
        )
        for name in sorted(filenames):
            language = LANGUAGE_SUFFIXES.get(Path(name).suffix)
            if language in languages:
                path = (Path(directory) / name).relative_to(root).as_posix()
                found[path] = language
    return found


def _arguments(spec, root, output, project_name):
    if spec.name == "scip-typescript":
        argv = ["index", "--cwd", str(root), "--output", str(output)]
        argv.append("--no-progress-bar")
        # A root tsconfig.json that compiles every file below it is the
        # project of each workspace package without a tsconfig.json of its
        # own, as it is for the compiler (the nearest one above a file);
        # packages with their own are indexed separately
        # (typescript_projects). Listed as workspaces, scip-typescript would
        # index each package directory as a project of its own and find no
        # configuration in those without one.
        everything = _selects_everything(root / "tsconfig.json")
        if pnpm_workspace(root) and not everything:
            argv.append("--pnpm-workspaces")
        elif _yarn_workspaces(root) and not everything:
            argv.append("--yarn-workspaces")
        elif not (root / "tsconfig.json").is_file() or _selects_nothing(
            root / "tsconfig.json"
        ):
            # JavaScript, projects without a root tsconfig, and a root
            # tsconfig that only holds compiler options (``"files": []``, no
            # ``include`` or ``references``: the compiler stops with TS18002
            # rather than compile nothing): every file, with its options.
            argv.append("--infer-tsconfig")
        return argv, root
    if spec.name == "scip-python":
        # Pyright resolves `import pkg` through the interpreter's sys.path, so a
        # src-layout package that is not installed would resolve nowhere and
        # every call into it would be lost. Source roots go on PYTHONPATH.
        # A fixed project version keeps symbols stable across commits; the
        # default is the current git revision.
        return [
            "index",
            "--cwd",
            str(root),
            "--output",
            str(output),
            "--project-name",
            project_name,
            "--project-version",
            "0",
            "--quiet",
        ], root
    if spec.name == "scip-go":
        return [
            "index",
            "--output",
            str(output),
            "--module-version",
            "0",
            "--quiet",
        ], root
    raise ValueError("Unknown indexer " + spec.name)


def python_source_roots(root):
    """Workspace-relative import roots: the workspace, then the ``src``
    directory of the workspace and of each Python project below it (a
    directory with a ``pyproject.toml``, ``setup.cfg`` or requirements file),
    where a src layout keeps its packages.

    A project's own directory is not added: pyright already resolves a flat
    layout's imports from the importing file's directory, and two services'
    ``app`` packages on one path would bind to whichever came first."""
    from deepthought.analysis.adapters.languages.python.dependencies import (
        project_directories,
    )

    root = Path(root)
    sources = []
    for project in [".", *project_directories(root)]:
        source = "src" if project == "." else f"{project}/src"
        if source not in sources and (root / source).is_dir():
            sources.append(source)
    # Two src directories with a top-level module of the same name would put
    # one module name on two files; neither is added, so neither is guessed.
    names = {s: _top_level_modules(root / s) for s in sources}
    clashing = {s for s in sources for t in sources if s != t and names[s] & names[t]}
    return ["."] + [s for s in sources if s not in clashing]


def _top_level_modules(directory):
    """Top-level modules and regular packages; a namespace package (no
    ``__init__``) is left out, since its portions merge across the path."""
    found = set()
    for entry in directory.iterdir():
        if entry.is_dir() and not entry.name.startswith("."):
            if (entry / "__init__.py").is_file() or (entry / "__init__.pyi").is_file():
                found.add(entry.name)
        elif entry.suffix in {".py", ".pyi"}:
            found.add(entry.stem)
    return found


def _shadows_standard_library(directory):
    """Whether ``directory`` holds a top-level module or package named as a
    standard-library module."""
    standard = set(sys.stdlib_module_names) - {"__future__"}
    return bool(_top_level_modules(Path(directory)) & standard)


def python_path(workspace, base):
    """Workspace-relative import roots of a scip-python run from ``base``: its
    own roots first, then the workspace's, so a nested project (flask's
    examples/tutorial) still imports the workspace's own packages ahead of
    an installed release of them."""
    workspace, base = Path(workspace), Path(base)
    prefix = base.relative_to(workspace).as_posix()
    own = [
        r if prefix == "." else (prefix if r == "." else f"{prefix}/{r}")
        for r in python_source_roots(base)
    ]
    return own + [r for r in python_source_roots(workspace) if r not in own]


# Loaded into every scip-python run: drops the indexer's second whole-program
# type check, which the index does not read (see the file).
SCIP_PYTHON_PRELOAD = Path(__file__).with_name("native") / "scip_python.js"
# The paths a scip-python run checks the files of, when several
# (``native/scip_python.js``).
SCIP_PYTHON_TARGETS = "DEEPTHOUGHT_SCIP_PYTHON_TARGETS"
# Loaded into every scip-typescript run: a project written for a TypeScript
# before 6.0 keeps that compiler's defaults for the options it leaves unset
# that decide what its names resolve to (see the file).
SCIP_TYPESCRIPT_PRELOAD = Path(__file__).with_name("native") / "scip_typescript.js"


def typescript_environment(environ=None):
    """``environ`` (else this process's) for a Node program running the
    TypeScript scip-typescript bundles: with the preload that keeps a
    project's earlier compiler defaults (``native/scip_typescript.js``)."""
    env = dict(os.environ if environ is None else environ)
    preload = f'--require "{SCIP_TYPESCRIPT_PRELOAD}"'
    if preload not in env.get("NODE_OPTIONS", ""):
        env["NODE_OPTIONS"] = " ".join(filter(None, [env.get("NODE_OPTIONS"), preload]))
    return env


def _environment(
    spec,
    root,
    environ,
    platform=None,
    dependencies=None,
    base=None,
    tags=(),
    targets=None,
):
    """The environment ``spec`` runs in. ``targets`` (scip-python): the
    paths whose files it checks (``native/scip_python.js``)."""
    env = dict(os.environ if environ is None else environ)
    if spec.name == "scip-python":
        # A root holding a module of a standard-library name (a service's
        # ``src/operator`` package) would come before the standard library
        # on PYTHONPATH and break every Python process given that path, the
        # one pyright asks for its import paths included. Such a module is
        # never imported under that name once installed (the standard
        # library comes first), so the root is left off.
        roots = [
            str((root / r).resolve())
            for r in python_path(root, base or root)
            if not _shadows_standard_library(root / r)
        ]
        if dependencies is not None:
            # pyright asks the first `python` on PATH for its import paths:
            # an empty environment, plus the project's installed packages.
            roots.append(dependencies["site"])
            env["PATH"] = dependencies["bin"] + os.pathsep + env.get("PATH", "")
            env.pop("VIRTUAL_ENV", None)
            env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONPATH"] = os.pathsep.join(roots)
        env["NODE_OPTIONS"] = " ".join(
            filter(
                None, [env.get("NODE_OPTIONS"), f'--require "{SCIP_PYTHON_PRELOAD}"']
            )
        )
        env.pop(SCIP_PYTHON_TARGETS, None)
        if targets is not None:
            env[SCIP_PYTHON_TARGETS] = json.dumps(list(targets))
    if spec.name == "scip-typescript":
        env = typescript_environment(env)
    if spec.name == "scip-go":
        # The go.work joining the module with the repository's sibling
        # modules (go_dependencies.download), else none: a module is indexed
        # as it was downloaded.
        workfile = (dependencies or {}).get("workfile")
        env.update(_go_environment(platform or GO_PLATFORM, tags, workfile))
        if dependencies is not None:
            env.update(_go_cache_environment(dependencies))
        if is_go_vendor(Path(base or root) / "vendor"):
            # A vendored module builds from vendor/ (the dependency step
            # downloads nothing for it). Go uses vendor/ by default only
            # when go.mod says go 1.14 or later, so say so for older ones.
            env["GOFLAGS"] = " ".join(filter(None, [env.get("GOFLAGS"), "-mod=vendor"]))
    if spec.name == "scip-typescript":
        env.update(PNPM_ENVIRONMENT)
    return env


def _go_cache_environment(prepared):
    """The go command reads modules only from the downloaded cache."""
    return {"GOMODCACHE": prepared["modcache"], "GOPROXY": "off"}


# scip-typescript --pnpm-workspaces runs `pnpm ls`. pnpm 9.7 and later switch
# to the release a package.json's packageManager names, downloading it first;
# hono pins pnpm@12.6.0, the download failed, and every file was
# indexer_failed. The pnpm on PATH lists the workspaces instead.
PNPM_ENVIRONMENT = {"npm_config_manage_package_manager_versions": "false"}

# scip-typescript --yarn-workspaces runs `yarn workspaces info`. Yarn 1
# refuses to run at all in a project whose package.json packageManager
# names another manager or Yarn 2+ ("npm@10.0.0"), and every file was
# indexer_failed. Listing the workspaces reads only package.json, the same
# for any manager, so the check is skipped.
YARN_ENVIRONMENT = {"SKIP_YARN_COREPACK_CHECK": "1"}


# The platform a Go module is compiled for unless a file builds only elsewhere;
# pinned so that the files indexed do not depend on the machine. Without cgo,
# so that no C toolchain is needed and none can change the result.
GO_PLATFORM = "linux/amd64"


def _go_environment(platform, tags=(), workfile=None):
    goos, goarch = platform.split("/")
    flags = "-tags=" + ",".join(tags) if tags else ""
    # Each module is built on its own (a go.work the repository commits
    # would have the go command write a go.work.sum into the workspace);
    # it is given the go.work joining its siblings (``workfile``).
    return {
        "GOOS": goos,
        "GOARCH": goarch,
        "CGO_ENABLED": "0",
        "GOFLAGS": flags,
        "GOWORK": workfile or "off",
    }


def _go_command(arguments, cwd, environ, platform=GO_PLATFORM, tags=(), workfile=None):
    """Output of the go command, or None where it is missing or fails."""
    env = dict(os.environ if environ is None else environ)
    go = shutil.which("go", path=env.get("PATH"))
    if go is None:
        return None
    env.update(_go_environment(platform, tags, workfile))
    try:
        result = subprocess.run(
            [go, *arguments],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def go_broken_packages(root, module, directories, environ=None, tags=(), workfile=None):
    """The module-relative package directories, of those named, that the go
    command cannot load (an error in the package or its dependencies); None
    when the go command is missing or fails."""
    base = Path(root) if module in (None, ".") else Path(root) / module
    listed = _go_command(
        [
            "list",
            "-e",
            "-f",
            "{{.Dir}}\t{{if or .Error .DepsErrors .Incomplete}}broken{{end}}",
            *["./" + d for d in directories],
        ],
        base,
        environ,
        GO_PLATFORM,
        tags,
        workfile,
    )
    if listed is None:
        return None
    broken = set()
    for line in listed.splitlines():
        directory, _, state = line.partition("\t")
        if state.strip() == "broken":
            try:
                broken.add(
                    Path(directory).resolve().relative_to(base.resolve()).as_posix()
                )
            except ValueError:
                continue
    return broken


def go_platforms(environ=None):
    """Every platform the go toolchain builds for: first-class ports first,
    then the rest, each group sorted; GO_PLATFORM excluded."""
    listed = _go_command(["tool", "dist", "list", "-json"], None, environ)
    if listed is None:
        return []
    ports = json.loads(listed)
    return [
        f"{p['GOOS']}/{p['GOARCH']}"
        for p in sorted(
            ports, key=lambda p: (not p.get("FirstClass"), p["GOOS"], p["GOARCH"])
        )
        if f"{p['GOOS']}/{p['GOARCH']}" != GO_PLATFORM
    ]


def _files_by_platform(root, module, platforms, environ=None, workfile=None):
    """(platform, go_package_files) for each of ``platforms`` in order. The
    listings run ahead of the caller, one per CPU; those not started when
    the caller stops are not run."""
    if not platforms:
        return
    with ThreadPoolExecutor(
        max_workers=min(len(platforms), os.cpu_count() or 1)
    ) as pool:
        listing = [
            pool.submit(go_package_files, root, module, platform, environ, (), workfile)
            for platform in platforms
        ]
        try:
            for platform, files in zip(platforms, listing):
                yield platform, files.result()
        finally:
            for files in listing:
                files.cancel()


def go_package_files(root, module, platform, environ=None, tags=(), workfile=None):
    """Workspace-relative Go files the go command compiles in ``module`` for
    ``platform`` and build ``tags`` (sources and tests), and those it ignores
    there because of build constraints. A package whose every file is
    excluded is not listed at all: ./... skips it."""
    base = root if module == "." else root / module
    template = (
        '{{.Dir}}\t{{join .GoFiles " "}} {{join .TestGoFiles " "}} '
        '{{join .XTestGoFiles " "}}\t{{join .IgnoredGoFiles " "}}'
    )
    # -find: the files only, without resolving each package's imports.
    listed = _go_command(
        ["list", "-e", "-find", "-f", template, "./..."],
        base,
        environ,
        platform,
        tags,
        workfile,
    )
    built, ignored = set(), set()
    for line in (listed or "").splitlines():
        directory, compiled, skipped = (line.split("\t") + ["", ""])[:3]
        try:
            relative = Path(directory).resolve().relative_to(root)
        except ValueError:
            continue
        for names, into in ((compiled, built), (skipped, ignored)):
            into.update((relative / n).as_posix() for n in names.split())
    return built, ignored


# Build constraint terms that are not custom tags: platforms, toolchains,
# cgo, Go versions, and ignore, which by convention marks a file never built
# (a go:generate program of its own).
_GO_BUILTIN_TERMS = {
    "ignore",
    "cgo",
    "gc",
    "gccgo",
    "unix",
    "boringcrypto",
    "goexperiment",
    "aix",
    "android",
    "darwin",
    "dragonfly",
    "freebsd",
    "hurd",
    "illumos",
    "ios",
    "js",
    "linux",
    "nacl",
    "netbsd",
    "openbsd",
    "plan9",
    "solaris",
    "wasip1",
    "windows",
    "zos",
    "386",
    "amd64",
    "amd64p32",
    "arm",
    "arm64",
    "arm64be",
    "armbe",
    "loong64",
    "mips",
    "mips64",
    "mips64le",
    "mips64p32",
    "mips64p32le",
    "mipsle",
    "ppc",
    "ppc64",
    "ppc64le",
    "riscv",
    "riscv64",
    "s390",
    "s390x",
    "sparc",
    "sparc64",
    "wasm",
}
_GO_BUILD_LINE = re.compile(r"^//go:build\s+(.+)$", re.MULTILINE)


# Build-tag passes per module at most: the union of the tags, then each set
# a file's own line wants.
_GO_TAG_PASSES = 6


def go_build_tags(path, wanted_only=False):
    """The custom build tags (e2e, integration) a Go file's //go:build line
    names, wanted or negated: those a build-tags pass may set. With
    ``wanted_only``, those it names without a ``!``."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            head = handle.read(8192)
    except OSError:
        return set()
    # The constraint comes before the package clause.
    head = re.split(r"^package\s", head, maxsplit=1, flags=re.MULTILINE)[0]
    match = _GO_BUILD_LINE.search(head)
    if match is None:
        return set()
    return {
        term
        for negated, term in re.findall(r"(!?)\s*([A-Za-z0-9_.]+)", match.group(1))
        if term not in _GO_BUILTIN_TERMS
        and not term.startswith(("go1.", "goexperiment."))
        and not (wanted_only and negated)
    }


def _json(path):
    try:
        value = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _unavailable_reason(spec, root):
    if spec.name == "scip-go" and not (root / "go.mod").is_file():
        return "no_go_module"
    return None


# Directories the go command never treats as part of a module's packages.
_GO_IGNORED = {"vendor", "testdata", "node_modules"}


def go_modules(workspace):
    """Workspace-relative directories holding a go.mod (``.`` for the root),
    outside vendor and hidden directories. Directories named testdata or
    whose name starts with ``_`` are searched too: the go command's ./...
    skips them, but a go.mod there is a module of its own (sqlc keeps its
    922 generated end-to-end packages in internal/endtoend/testdata)."""
    root = Path(workspace).resolve(strict=True)
    found = []
    for directory, names, filenames in os.walk(root, followlinks=False):
        names[:] = sorted(
            name
            for name in names
            if name not in _SKIP_DIRECTORIES
            and name not in _GO_IGNORED - {"testdata"}
            # A go.mod below a directory the go command ignores (_examples,
            # testdata) is still a module of its own.
            and not name.startswith(".")
            and not (Path(directory) / name).is_symlink()
        )
        if "go.mod" in filenames:
            found.append(Path(directory).relative_to(root).as_posix())
    return sorted(found)


def python_projects(workspace):
    """Workspace-relative directories below the root that hold a Python
    project of their own (a ``pyproject.toml`` or ``setup.cfg``), each
    indexed from its own directory.

    A service in a monorepo imports its own modules by bare names
    (``from schemas import Order`` in src/OrderService): those resolve only
    from the service's directory, and two services' ``schemas`` on one path
    would bind to whichever came first."""
    root = Path(workspace).resolve(strict=True)
    found = []
    for directory, names, filenames in os.walk(root, followlinks=False):
        names[:] = sorted(
            name
            for name in names
            if name not in _SKIP_DIRECTORIES
            and name != "node_modules"
            and not name.startswith(".")
            and not (Path(directory) / name / "pyvenv.cfg").is_file()
            and not (Path(directory) / name).is_symlink()
        )
        if (
            Path(directory) != root
            and ("pyproject.toml" in filenames or "setup.cfg" in filenames)
            and _imports_own_modules(Path(directory))
        ):
            found.append(Path(directory).relative_to(root).as_posix())
    return found


def _imports_own_modules(project):
    """Whether a file of the project imports one of the project's own
    top-level modules (or its src layout's) by absolute name, as Python's own
    parser reads the imports. Only such a project needs its own directory as
    an import root; a fixture that never imports itself does not get a run."""
    import ast

    own = _top_level_modules(project)
    if (project / "src").is_dir():
        own |= _top_level_modules(project / "src")
    if not own:
        return False
    for directory, names, filenames in os.walk(project, followlinks=False):
        names[:] = sorted(
            n
            for n in names
            if n not in _SKIP_DIRECTORIES
            and n != "node_modules"
            and not n.startswith(".")
            and not (Path(directory) / n / "pyvenv.cfg").is_file()
        )
        for filename in sorted(filenames):
            if not filename.endswith(".py"):
                continue
            try:
                tree = ast.parse((Path(directory) / filename).read_bytes())
            except (SyntaxError, ValueError, OSError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    heads = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    heads = [(node.module or "").split(".")[0]]
                else:
                    continue
                if own.intersection(heads):
                    return True
    return False


def _yarn_workspaces(root):
    """Whether scip-typescript can list the root's workspaces with
    ``--yarn-workspaces``: Yarn lists them only for a private root package,
    and refuses otherwise ("Workspaces can only be enabled in private
    projects"), as an npm workspace root often is. Those are indexed one
    tsconfig project at a time instead."""
    package = _json(Path(root) / "package.json")
    return bool(workspace_patterns(package)) and package.get("private") is True


def typescript_projects(workspace):
    """Workspace-relative directories below the root holding a tsconfig.json,
    outside node_modules and hidden directories: each is indexed from its own
    directory, so its compiler options (baseUrl, paths) apply. Empty when the
    root indexes pnpm or yarn workspaces itself, unless the root tsconfig.json
    compiles every file below it: scip-typescript indexes the root package
    first and then skips the files it has seen, so each workspace package
    would be compiled with the root's options instead of its own."""
    root = Path(workspace).resolve(strict=True)
    if (pnpm_workspace(root) or _yarn_workspaces(root)) and not _selects_everything(
        root / "tsconfig.json"
    ):
        return []
    found = []
    for directory, names, filenames in os.walk(root, followlinks=False):
        names[:] = sorted(
            name
            for name in names
            if name not in _SKIP_DIRECTORIES
            and name != "node_modules"
            and not name.startswith(".")
            and not (Path(directory) / name).is_symlink()
        )
        if "tsconfig.json" in filenames and Path(directory) != root:
            found.append(Path(directory).relative_to(root).as_posix())
    return sorted(found)


def go_module_of(path, modules):
    """The innermost module directory that holds ``path``, or None."""
    owners = [m for m in modules if m == "." or path == m or path.startswith(m + "/")]
    return max(owners, key=lambda m: 0 if m == "." else len(m), default=None)


@dataclass
class CrashedFiles:
    """The files scip-python crashed on in earlier runs over one workspace,
    and the copy of the workspace without them that later runs index."""

    copy: Path
    files: list = field(default_factory=list)


@dataclass
class SharedProbes:
    """The pytest fixture-probe rewrite of one workspace and its rewritten
    copy, made once for every part of a workspace indexed in parts."""

    copy: Path
    rewrite: object = None


@dataclass
class IndexRun:
    """One indexer's outcome: an index and receipt, or why there is none."""

    indexer: str
    version: str
    languages: tuple
    status: str  # indexed | unavailable | failed
    reason: str | None = None
    index: str | None = None
    receipt_sha256: str | None = None
    # What the facts read from the index carry as ``receipt`` (``_stamp``).
    stamp_sha256: str | None = None
    position_encoding: str | None = None
    documents: tuple = ()
    detail: str | None = None
    wall_seconds: float = 0.0
    module: str | None = None
    platform: str | None = None
    tags: tuple = ()
    dependencies: dict | None = None
    # The packages its install left out have no installable release (the
    # package index said so): another install would come out the same.
    dependencies_settled: bool = False
    fixture_probes: dict | None = None
    protocols: dict | None = None
    # The environment variables the symbols of installed packages the index
    # names reach in their own package
    # (``deepthought.analysis.tools.components.library_env``): {package:
    # {descriptors: [[name, where]]}}. Kept in the receipt, not the report.
    library_env: dict | None = None
    # scip-typescript: the installed packages' method symbols the index
    # names that put their argument into the object they are called on
    # (``scip_uses.put_methods``). Kept in the receipt, not the report.
    put_methods: list | None = None
    # {pass name: counts} of the passes language plugins contribute to
    # correct this indexer's index (``contributions.INDEX_PASSES``). Kept in
    # the receipt.
    index_passes: dict | None = None
    # Files left out of the index because the indexer crashed on them.
    crashed: tuple = ()
    # Node's heap limit stopped it, with no room for a larger one, or it ran
    # past its time limit: the workspace-wide run is then indexed in parts
    # (``_index_in_parts``).
    heap_exhausted: bool = False
    # A part of a workspace-wide run (_index_in_parts): the files it was given.
    part_files: tuple = ()
    # Only these files were indexed again; the rest is the kept index's
    # (``_index_changed``).
    changed_only: tuple = ()

    def to_dict(self):
        return {
            "indexer": self.indexer,
            "version": self.version,
            "languages": list(self.languages),
            "status": self.status,
            "reason": self.reason,
            "index": self.index,
            "receipt_sha256": self.receipt_sha256,
            "stamp_sha256": self.stamp_sha256,
            "position_encoding": self.position_encoding,
            "documents": len(self.documents),
            "detail": self.detail,
            "wall_seconds": round(self.wall_seconds, 3),
            **({"module": self.module} if self.module is not None else {}),
            **({"platform": self.platform} if self.platform is not None else {}),
            **({"tags": list(self.tags)} if self.tags else {}),
            **({"heap_exhausted": True} if self.heap_exhausted else {}),
            **(
                {"dependencies": self.dependencies}
                if self.dependencies is not None
                else {}
            ),
            **({"dependencies_settled": True} if self.dependencies_settled else {}),
            **(
                {"fixture_probes": self.fixture_probes}
                if self.fixture_probes is not None
                else {}
            ),
            **({"protocols": self.protocols} if self.protocols is not None else {}),
            **({"crashed": list(self.crashed)} if self.crashed else {}),
            **({"changed_only": list(self.changed_only)} if self.changed_only else {}),
        }


def _before_the_analysis():
    """Have the kernel stop an indexer, when memory runs out, before the
    analysis that runs it (oom_score_adj 500), and after the Go call graph's
    programs (1000): a call graph program it kills gives its memory back a
    moment later, and in that moment the next to go must not be the
    analysis. An indexer killed beside the call graph runs again once the
    call graph is done (run_indexer)."""
    try:
        with open("/proc/self/oom_score_adj", "w") as adjust:
            adjust.write("500")
    except OSError:
        pass


def run_indexer(
    spec,
    workspace,
    output,
    *,
    project_name=None,
    timeout=600,
    environ=None,
    files=None,
    module=None,
    platform=None,
    dependencies_dir=None,
    exclude_dirs=(),
    tags=(),
    part=None,
    installed=None,
    crashes=None,
    probes=None,
):
    """Run one pinned indexer; return an IndexRun, never raise for tool failures.

    ``dependencies_dir`` keeps the project's installed packages for the other
    runs of one ``index_workspace``, so they are installed once.
    ``module`` indexes one directory (a Go module, a TypeScript project) from
    there, with document paths made workspace-relative; ``exclude_dirs``
    drops the documents of directories other runs index.

    ``files`` (scip-typescript only) indexes just those workspace files, as one
    project that extends the workspace's root tsconfig.json: the pass for
    files no tsconfig of the workspace includes.

    ``part`` (with ``files``) indexes one part of the workspace-wide run, for
    a workspace too large for the indexer's heap in one run: scip-python
    checks only the files whose path starts with ``part`` (or, a tuple, with
    any of its strings), with the import path of the whole run; scip-typescript compiles ``files`` with
    the options of the tsconfig.json in directory ``part`` (the project the
    whole run compiled them in). Either keeps only ``files``.
    ``installed`` (scip-python) is the workspace's installed environment
    (``python_dependencies.install``) the parts share, installed once.
    ``crashes`` (scip-python, a CrashedFiles) carries the files scip-python
    crashed on from one run to the next: a run indexes the copy without
    them from its start, and adds the files it crashes on.
    ``probes`` (scip-python, a SharedProbes) is the fixture-probe rewrite
    and copy the parts of one workspace share.
    """
    if part is not None and (
        files is None or spec.name not in {"scip-typescript", "scip-python"}
    ):
        raise ValueError("Only scip-typescript and scip-python index a part")
    targets = None
    if isinstance(part, (tuple, list)):
        if spec.name != "scip-python":
            raise ValueError("Only scip-python indexes several parts in one run")
        targets = tuple(part)
        part = _common_directory(targets)
    if (
        files is not None
        and part is None
        and spec.name not in {"scip-typescript", "scip-go"}
    ):
        raise ValueError("Only scip-typescript and scip-go index chosen files")
    if (platform is not None or tags) and spec.name != "scip-go":
        raise ValueError("Only scip-go indexes for another platform or build tags")
    if module is not None and spec.name not in {
        "scip-go",
        "scip-typescript",
        "scip-python",
    }:
        raise ValueError(
            "Only scip-go, scip-typescript and scip-python index one directory "
            "of a workspace"
        )
    from .proto import scip_pb2

    started = time.monotonic()
    root = Path(workspace).resolve(strict=True)
    output = Path(output).absolute()
    run = IndexRun(
        spec.name,
        spec.version,
        spec.languages,
        "failed",
        module=module,
        platform=(platform or GO_PLATFORM) if spec.name == "scip-go" else None,
        tags=tuple(tags),
    )
    # A nested Go module is indexed from its own directory; its document
    # paths are then made workspace-relative.
    base = root if module in (None, ".") else root / module
    reason = _unavailable_reason(spec, base)
    if reason:
        run.status, run.reason = "unavailable", reason
        return run
    executable = locate(spec, environ)
    if executable is None:
        run.status, run.reason = "unavailable", "indexer_not_installed"
        run.detail = (
            f"Install {spec.name} {spec.version} on PATH or set "
            f"{spec.environment_variable}"
        )
        if spec.name == "scip-go":
            run.detail += (
                " (built with golang.org/x/tools v0.53.0 or later: go install "
                f"{SCIP_GO_PACKAGE} in src/deepthought/analysis/tools/scip/native/scipgo)"
            )
        return run
    receipt_path = Path(str(output) + ".sources.json")
    before = capture_inputs(root, spec, excluded=(output, receipt_path))
    slot = _cache_slot(spec, root, module, platform, files, exclude_dirs, project_name)
    toolchain = _toolchain(spec, base, environ, platform)
    if spec.name not in _KEPT_AFTER_INSTALL and _reuse(
        slot, spec, executable, toolchain, before, output, receipt_path, run
    ):
        run.wall_seconds = time.monotonic() - started
        return run
    with scratch_directories.temporary_directory("deepthought-scip-") as scratch:
        temporary = Path(scratch) / "index.scip"
        # A fixed default keeps symbols, and so receipts, independent of the
        # directory the workspace is checked out to.
        indexed_root = root
        if spec.name == "scip-typescript":
            prepared = _prepared_packages(
                root,
                Path(dependencies_dir or scratch),
                environ,
                install_timeout(timeout, environ),
            )
            run.dependencies = {k: v for k, v in prepared.items() if k != "root"}
            # The packages were installed into a copy of the workspace.
            indexed_root = Path(prepared["root"])
            base = indexed_root if module in (None, ".") else indexed_root / module
        argv, cwd = _arguments(
            spec,
            base if spec.name == "scip-typescript" else indexed_root,
            temporary,
            project_name or DEFAULT_PROJECT_NAME,
        )
        cwd = base
        if spec.name == "scip-python":
            # A nested project is indexed from the workspace root, limited to
            # its directory, with that directory first on the import path:
            # scip-python names a file outside --cwd with a local symbol, so
            # its calls into the workspace's own packages would bind nowhere.
            cwd = indexed_root
            if module not in (None, "."):
                argv += ["--target-only", module]
            elif part is not None:
                argv += ["--target-only", part]
        project = None
        if files is not None and spec.name == "scip-go":
            # The packages of the chosen files, named one by one: the go
            # command's ./... skips directories whose name starts with _.
            prefix = "" if module in (None, ".") else module + "/"
            argv += sorted(
                {
                    "./" + (Path(f[len(prefix) :]).parent.as_posix())
                    for f in files
                    if f.startswith(prefix)
                }
            )
        if files is not None and spec.name == "scip-typescript":
            project = (
                _uncovered_project(root, files)
                if part is None
                else _part_project(root, files, part)
            )
            config = Path(scratch) / "tsconfig.json"
            config.write_text(
                json.dumps(
                    {
                        **project,
                        "files": [str(indexed_root / f) for f in project["files"]],
                        **(
                            {"extends": str(indexed_root / project["extends"])}
                            if "extends" in project
                            else {}
                        ),
                    }
                )
            )
            argv = [a for a in argv[:5] if a != "--infer-tsconfig"]
            argv += ["--no-progress-bar", str(config)]
        elif "--infer-tsconfig" in argv:
            # A workspace without a tsconfig.json (JavaScript): the project is
            # written here, not inferred: --infer-tsconfig writes a
            # tsconfig.json into the workspace, which may be read-only, and
            # scip-typescript infers {} instead of allowJs once node_modules
            # holds TypeScript declarations, and then indexes no file at all.
            project = _javascript_project(root)
            config = Path(scratch) / "tsconfig.json"
            config.write_text(
                json.dumps(
                    {
                        **project,
                        "include": [str(base / i) for i in project["include"]],
                        "exclude": [str(base / x) for x in project["exclude"]],
                        **(
                            {"extends": str(indexed_root / project["extends"])}
                            if "extends" in project
                            else {}
                        ),
                    }
                )
            )
            argv = [a for a in argv if a != "--infer-tsconfig"] + [str(config)]
        dependencies = None
        if spec.name == "scip-go":
            prepared = _prepared_go_modules(
                root,
                Path(dependencies_dir or scratch),
                environ,
                install_timeout(timeout, environ),
            )
            entry = prepared["modules"].get(module or ".")
            workfile = (entry or {}).get("workfile")
            # The go.work's path stays out of the receipt, which names no
            # machine's directories; that the module was joined goes in.
            run.dependencies = (
                {
                    **{k: v for k, v in entry.items() if k != "workfile"},
                    **({"joined": True} if workfile else {}),
                }
                if entry is not None
                else None
            )
            dependencies = {"modcache": prepared["modcache"], "workfile": workfile}
        if spec.name == "scip-python":
            from deepthought.analysis.adapters.languages.python.dependencies import (
                install,
                workspace_distributions,
            )

            # A nested project's own declarations, not the whole workspace's;
            # the workspace's own packages are read from its source.
            if installed is None and module is None and dependencies_dir:
                # The workspace-wide run's environment stays for the parts
                # that may follow it (``_index_in_parts``).
                installed = _prepared_python(
                    root, Path(dependencies_dir), environ, timeout
                )
            dependencies = installed or install(
                base,
                scratch,
                environ=environ,
                timeout=install_timeout(timeout, environ),
                provided=workspace_distributions(root),
            )
            run.dependencies = {
                k: dependencies[k]
                for k in (
                    "status",
                    "python",
                    "projects",
                    "lockfiles",
                    "requirements",
                    "packages",
                    "failed",
                    "without_dependencies",
                    "stubs",
                    "provided",
                )
            }
            run.dependencies_settled = bool(dependencies.get("settled"))
            if _reuse(
                slot,
                spec,
                executable,
                toolchain,
                before,
                output,
                receipt_path,
                run,
                installed=_without_logs(run.dependencies),
            ):
                if crashes is not None:
                    crashes.files += [f for f in run.crashed if f not in crashes.files]
                run.wall_seconds = time.monotonic() - started
                return run
            kept = (
                _kept(
                    slot,
                    spec,
                    executable,
                    toolchain,
                    installed=_without_logs(run.dependencies),
                )
                if spec.name in _PART_BY_PREFIX
                and part is None
                and files is None
                and module is None
                and (environ if environ is not None else os.environ).get(
                    CHANGED_ONLY_VARIABLE
                )
                == "1"
                else None
            )
            if kept is not None and _index_changed(
                kept,
                before,
                output,
                receipt_path,
                run,
                spec,
                lambda path: run_indexer(
                    spec,
                    root,
                    Path(scratch)
                    / f"changed-{sha256(path.encode()).hexdigest()[:16]}.scip",
                    project_name=project_name,
                    timeout=timeout,
                    environ=environ,
                    files=[path],
                    part=path,
                    installed=dependencies,
                ),
            ):
                run.wall_seconds = time.monotonic() - started
                return run
        env = _environment(
            spec, root, environ, platform, dependencies, base, tags, targets
        )
        if "--yarn-workspaces" in argv:
            # scip-typescript runs `yarn workspaces info`: the pinned Yarn,
            # which the engine installs itself when it is not on PATH.
            from deepthought.common.tool_provisioning import (
                ToolInstallFailed,
                locate_yarn,
            )

            try:
                yarn = locate_yarn(env)
            except ToolInstallFailed as error:
                run.reason = "indexer_failed"
                run.detail = f"Yarn workspaces need Yarn: {error}"
                run.wall_seconds = time.monotonic() - started
                return run
            env["PATH"] = str(yarn.parent) + os.pathsep + env.get("PATH", "")
            env.update(YARN_ENVIRONMENT)
        if "--pnpm-workspaces" in argv:
            # pnpm refuses a project whose engines.pnpm its release does not
            # meet, `pnpm ls` too: the exact release named there (or, for a
            # range, the one packageManager pins) lists the workspaces,
            # through corepack, as it installed them.
            from deepthought.analysis.adapters.languages.typescript.dependencies import (
                _corepack_environment,
                pnpm_release,
            )

            release = pnpm_release(cwd)
            corepack = shutil.which("corepack", path=env.get("PATH"))
            if release and corepack:
                shim = Path(scratch) / "pnpm-release"
                shim.mkdir(exist_ok=True)
                (shim / "pnpm").write_text(
                    f'#!/bin/sh\nexec "{corepack}" "pnpm@{release}" "$@"\n'
                )
                (shim / "pnpm").chmod(0o755)
                env.update(_corepack_environment(env))
                env["PATH"] = str(shim) + os.pathsep + env.get("PATH", "")
        whole = module is None and part is None and files is None
        exhausted = _heap_exhausted_before(spec, root, before) if whole else None
        if exhausted is not None and _no_larger_heap(env, exhausted):
            # An earlier run over this workspace ran out of Node's heap with
            # no less room than this one has: go straight to the parts.
            run.reason, run.heap_exhausted = "indexer_failed", True
            run.detail = (
                f"An earlier run over this workspace ran out of memory with"
                f" Node's heap limit at {exhausted} MB, and this one would get"
                f" no more."
            )
            run.wall_seconds = time.monotonic() - started
            return run
        rerun_after_call_graph = True
        alone = False
        crashed = list(crashes.files) if crashes is not None else []
        known = len(crashed)
        copies_to = crashes.copy if crashes is not None else Path(scratch) / "crashed"
        # Where cwd and base lie in the workspace, for runs on a copy of it
        # without the files scip-python crashed on.
        indexed_in = root
        within_cwd = _within(cwd, (indexed_root, root))
        within_base = _within(base, (indexed_root, root))

        def index_copy():
            nonlocal cwd, env, indexed_in
            copy = _copy_without(root, before, crashed, copies_to)
            argv[argv.index("--cwd") + 1] = str(copy / within_cwd)
            cwd = copy / within_cwd
            env = _environment(
                spec,
                copy,
                environ,
                platform,
                dependencies,
                copy / within_base,
                tags,
                targets,
            )
            indexed_in = copy

        if crashed and spec.name == "scip-python":
            index_copy()
        while True:
            if whole and spec.name in NODE_INDEXERS:
                # Kept until the run ends: one the kernel stops for memory,
                # with this process, is found by the next run.
                _remember_heap_exhausted(
                    spec, root, before, _node_heap_limit_mb(env), running=True
                )
            try:
                with (
                    _running_alone() if alone else _running_beside_others(),
                    # A rerun with a larger heap is sized to the memory free
                    # when no other heavy program (another tool's Node
                    # helper) runs, and holds them off while it runs. A
                    # first run starts beside others where memory has room
                    # for both, and else once they are done.
                    heavy_program(HEAVY_NEED, alone=alone) as declare,
                ):
                    if alone:
                        heap = max(heap, _indexer_heap_mb() or 0)
                        env = _with_heap(env, heap)
                        run.dependencies["rerun_with_heap_mb"] = heap
                        declare(heap * 1048576)
                    result = subprocess.run(
                        [str(executable), *argv],
                        cwd=cwd,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                        env=env,
                        preexec_fn=_before_the_analysis,
                    )
            except subprocess.TimeoutExpired:
                if whole:
                    _forget_heap_exhausted(spec, root)
                run.reason = "indexer_timeout"
                run.detail = timeout_detail(timeout)
                # A workspace-wide run too large to finish in time is
                # indexed in parts instead, as one too large for Node's heap
                # is: each part gets the time limit of its own.
                run.heap_exhausted = whole and spec.name in NODE_INDEXERS
                run.wall_seconds = time.monotonic() - started
                return run
            log = (result.stdout + result.stderr)[-4000:]
            if (
                result.returncode == -signal.SIGKILL
                and rerun_after_call_graph
                and early_call_graph_running(root)
            ):
                # Killed for memory beside the Go call graph's programs: run
                # again once they have finished and given it back.
                rerun_after_call_graph = False
                wait_early(root)
                run.dependencies["rerun_after_call_graph"] = True
                continue
            if (
                result.returncode
                and not alone
                and spec.name in NODE_INDEXERS
                and HEAP_EXHAUSTED in result.stdout + result.stderr
            ):
                # Node's heap limit, not the machine, stopped it: run it
                # again alone, once the other indexers and the call graph
                # are done, with the heap a share of the memory free then.
                if early_call_graph_running(root):
                    wait_early(root)
                with _running_alone(), heavy_program(alone=True):
                    limit = _node_heap_limit_mb(env)
                    heap = _indexer_heap_mb()
                needed = (
                    _heap_needed_mb(spec, limit, temporary, before) if whole else None
                )
                if (
                    heap is not None
                    and limit is not None
                    and heap > limit
                    and (needed is None or needed <= heap)
                ):
                    alone = True
                    continue
                if needed is not None and heap is not None and needed > heap:
                    # At the pace it went, a larger heap would run out too:
                    # the workspace is indexed in parts at once.
                    log += (
                        f"\nNode's heap limit ({limit} MB) ran out with a"
                        f" share of the workspace indexed that puts its need"
                        f" near {needed} MB, more than the {heap} MB a run"
                        f" alone would get."
                    )
                    break
                log += (
                    f"\nNode's heap limit ({limit} MB) was too small for this"
                    f" workspace, and {INDEXER_HEAP_SHARE:.0%} of the memory"
                    f" free ({heap} MB) is no more than that."
                )
                break
            crash = (
                _crashed_file(result.stdout + result.stderr, cwd, indexed_in, before)
                if spec.name == "scip-python" and result.returncode
                else None
            )
            if (
                crash is not None
                and crash not in crashed
                and len(crashed) - known < CRASH_RETRIES
            ):
                # scip-python stops at the first file it crashes on and
                # writes no index: index a copy of the workspace without
                # that file, which is left to the parser.
                crashed.append(crash)
                if crashes is not None:
                    crashes.files.append(crash)
                index_copy()
                continue
            if spec.name != "scip-typescript" or indexed_root == root:
                break
            output_log = result.stdout + result.stderr
            missing = _missing_generated_configs(output_log, indexed_root)
            missing += [
                m
                for m in _missing_package_configs(output_log, indexed_root)
                if m not in _placeholder_configs(indexed_root)
            ]
            if not missing:
                break
            _write_placeholder_configs(indexed_root, missing)
        if spec.name == "scip-typescript" and indexed_root != root:
            placeholders = _placeholder_configs(indexed_root)
            if placeholders:
                run.dependencies["placeholder_configs"] = placeholders
            aliases = _inferred_aliases_written(indexed_root)
            if aliases:
                run.dependencies["inferred_import_aliases"] = aliases
        if whole:
            _forget_heap_exhausted(spec, root)
        if (
            result.returncode
            and spec.name == "scip-typescript"
            and NO_FILES_INDEXED in result.stdout + result.stderr
        ):
            # The projects hold no file the compiler reads (a source folder
            # linked to one that is missing, a configuration that includes
            # nothing): nothing to index, which is no failure of the
            # indexer. Their files are left to the parser.
            run.status, run.reason = "unavailable", "no_files_in_project"
            run.detail = log
            run.wall_seconds = time.monotonic() - started
            return run
        if result.returncode or not temporary.is_file():
            run.reason, run.detail = "indexer_failed", log
            run.heap_exhausted = spec.name in NODE_INDEXERS and (
                HEAP_EXHAUSTED in result.stdout + result.stderr
                # Stopped by the kernel for the machine's memory.
                or (whole and result.returncode == -signal.SIGKILL)
            )
            if run.heap_exhausted and whole:
                _remember_heap_exhausted(spec, root, before, _node_heap_limit_mb(env))
            run.wall_seconds = time.monotonic() - started
            return run
        if capture_inputs(root, spec, excluded=(output, receipt_path)) != before:
            run.reason = "inputs_changed_during_indexing"
            run.wall_seconds = time.monotonic() - started
            return run
        parsed = scip_pb2.Index()
        parsed.ParseFromString(temporary.read_bytes())
        if part is not None and spec.name == "scip-python":
            # scip-python writes paths relative to its --target-only.
            for document in parsed.documents:
                relative = document.relative_path
                document.relative_path = (
                    posixpath.normpath(posixpath.join(part, relative))
                    if relative
                    else part
                )
            if targets is not None:
                for document in [
                    d
                    for d in parsed.documents
                    if not d.relative_path.startswith(targets)
                ]:
                    parsed.documents.remove(document)
        # scip-go also indexes test mains it generates in the Go build cache;
        # those paths leave the workspace and name the machine, so drop them.
        outside = [d for d in parsed.documents if not is_relative_file(d.relative_path)]
        if module not in (None, "."):
            for document in parsed.documents:
                if is_relative_file(document.relative_path):
                    document.relative_path = f"{module}/{document.relative_path}"
        # A pass over chosen files keeps only those: their imports belong to
        # the first pass.
        other = [
            d
            for d in parsed.documents
            if is_relative_file(d.relative_path)
            and (
                (files is not None and d.relative_path not in files)
                or any(d.relative_path.startswith(x + "/") for x in exclude_dirs)
            )
        ]
        # Declarations written into the copy for unbuilt package entry points
        # are not the workspace's files.
        stubs = set(
            (run.dependencies or {}).get("entry_stubs", ())
            if spec.name == "scip-typescript"
            else ()
        )
        other += [d for d in parsed.documents if d.relative_path in stubs]
        # A file the indexer crashed on is empty in the copy it indexed.
        other += [d for d in parsed.documents if d.relative_path in crashed]
        # A document can be dropped for more than one reason (a stub or a
        # file the indexer crashed on that a pass did not choose): once.
        for document in {d.relative_path: d for d in outside + other}.values():
            parsed.documents.remove(document)
        run.crashed = tuple(crashed)
        if spec.name == "scip-python":
            run.fixture_probes = _probe_fixtures(
                spec,
                executable,
                argv[argv.index("--project-name") + 1],
                root,
                base,
                Path(scratch),
                environ,
                dependencies,
                timeout,
                parsed,
                before,
                shared=probes,
                crashed=crashed,
            )
            run.protocols = _link_protocols(
                parsed, cwd, env, environ, Path(scratch), timeout
            )
        passes = index_passes(spec.name)
        if passes:
            run.index_passes = {
                p.name: p.run(parsed, cwd, module or "", timeout) for p in passes
            }
        if spec.name in LIBRARY_ENV_INDEXERS:
            run.library_env = _library_env(
                spec, parsed, dependencies, [base, indexed_root]
            )
        if spec.name == "scip-typescript":
            from .uses import put_methods

            # Read now: the copy the packages were installed in is gone
            # when the uses are bound.
            run.put_methods = put_methods(parsed, indexed_root)
        # The indexers record the workspace's absolute URI; documents are
        # relative to it, and nothing reads it, so it is fixed to keep the
        # index the same wherever the workspace lives.
        parsed.metadata.project_root = "file:///workspace"
        data = canonical_bytes(parsed)
        produced = (parsed.metadata.tool_info.name, parsed.metadata.tool_info.version)
        if produced != (spec.name, spec.version):
            run.reason = "indexer_version_mismatch"
            run.detail = (
                f"Expected {spec.name} {spec.version}, got {produced[0]} {produced[1]}"
            )
            run.wall_seconds = time.monotonic() - started
            return run
        documents = tuple(
            sorted(
                d.relative_path
                for d in parsed.documents
                if is_relative_file(d.relative_path) and d.relative_path in before
            )
        )
        receipt = {
            "schema_version": PROFILE_VERSION,
            "profile": spec.profile,
            "index_sha256": sha256(data).hexdigest(),
            "files": before,
            "position_encoding": spec.position_encoding,
            "producer": {
                "name": spec.name,
                "version": spec.version,
                "executable_sha256": _hash(executable.resolve()),
                **(
                    {"python_path": python_path(root, base)}
                    if spec.name == "scip-python"
                    else {}
                ),
                # Paths are left out so the receipt does not depend on where
                # the workspace or the scratch directory lives.
                "arguments": [
                    "." if a in {str(root), str(indexed_root), str(base)} else a
                    for a in argv
                    if not a.startswith(str(Path(scratch)))
                ],
                **({"project": project} if project is not None else {}),
                **({"module": module} if module is not None else {}),
                **(
                    {"dependencies": _without_logs(run.dependencies)}
                    if run.dependencies is not None
                    else {}
                ),
                **(
                    {"fixture_probes": run.fixture_probes}
                    if run.fixture_probes is not None
                    else {}
                ),
                **({"protocols": run.protocols} if run.protocols is not None else {}),
                **(
                    {
                        "library_env": run.library_env,
                        "library_env_version": LIBRARY_ENV_VERSION,
                    }
                    if run.library_env is not None
                    else {}
                ),
                **(
                    {
                        "put_methods": run.put_methods,
                        "put_methods_version": PUT_METHODS_VERSION,
                    }
                    if run.put_methods is not None
                    else {}
                ),
                **(
                    {
                        "index_passes": run.index_passes,
                        "index_pass_versions": {
                            p.name: p.version for p in index_passes(spec.name)
                        },
                    }
                    if run.index_passes is not None
                    else {}
                ),
                **({"crashed": list(crashed)} if crashed else {}),
                **(
                    {
                        "platform": platform or GO_PLATFORM,
                        **({"tags": list(tags)} if tags else {}),
                        "go_version": (
                            _go_command(["env", "GOVERSION"], base, environ) or ""
                        ).strip(),
                    }
                    if spec.name == "scip-go"
                    else {}
                ),
            },
            "documents": list(documents),
            "dropped_outside_workspace": len(outside),
        }
        _write_pair(output, data, receipt_path, receipt)
        _keep(
            slot,
            output,
            receipt_path,
            run.dependencies,
            spec.name not in _KEPT_AFTER_INSTALL,
        )
    run.status, run.index = "indexed", str(output)
    run.receipt_sha256 = _digest(receipt)
    run.stamp_sha256 = _stamp(receipt)
    run.position_encoding = spec.position_encoding
    run.documents = documents
    run.wall_seconds = time.monotonic() - started
    return run


# Files scip-python may newly crash on in one run before the run is given up.
# Parts of a workspace pass the files on, so each is found once: one file
# often makes several that import the same package crash.
CRASH_RETRIES = 20
_CRASHED_FILE = re.compile(r"currentFilepath: '([^']+)'")


def _crashed_file(log, cwd, root, inputs):
    """The workspace-relative path of the input file scip-python reports a
    fatal error on (``Experienced Fatal Error While Indexing``), or None."""
    if "Experienced Fatal Error While Indexing" not in log:
        return None
    match = _CRASHED_FILE.search(log)
    if match is None:
        return None
    path = Path(match.group(1))
    for directory in (Path(cwd), root):
        try:
            relative = path.relative_to(directory).as_posix()
        except ValueError:
            continue
        if relative in inputs:
            return relative
    return None


def _within(path, roots):
    """``path`` relative to the first of ``roots`` holding it."""
    *first, last = roots
    for directory in first:
        try:
            return Path(path).relative_to(directory)
        except ValueError:
            continue
    return Path(path).relative_to(last)


def _copy_without(root, inputs, emptied, copy):
    """A copy of the workspace's ``inputs`` at ``copy``, with the files
    ``emptied`` empty."""
    for path in inputs:
        destination = copy / path
        if destination.exists() and path not in emptied:
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        if path in emptied:
            destination.unlink(missing_ok=True)
            destination.write_text("", "utf-8")
            continue
        shutil.copyfile(root / path, destination)
    return copy


def _probe_fixtures(
    spec,
    executable,
    project_name,
    root,
    base,
    scratch,
    environ,
    dependencies,
    timeout,
    parsed,
    inputs,
    *,
    shared=None,
    crashed=(),
):
    """Add to ``parsed`` what scip-python gives the code of tests and fixtures
    once their fixture parameters are typed
    (``deepthought.analysis.adapters.frameworks.pytest.fixture_probes``): a
    second run over a rewritten copy of the workspace's Python files that
    checks only this run's rewritten files (the rewrite and copy ``shared``
    by every part of a run in parts). Files
    scip-python crashed on are empty in the copy. Returns the counts for the
    receipt, or None when nothing is rewritten."""
    from .proto import scip_pb2
    from deepthought.analysis.adapters.frameworks.pytest.fixture_probes import (
        HELPERS,
        HELPERS_TEXT,
        merge,
        plan,
        target,
    )

    rewrite = shared.rewrite if shared is not None else None
    if rewrite is None:
        sources = {}
        for path in inputs:
            if path.endswith(".py"):
                try:
                    sources[path] = (root / path).read_text("utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
        rewrite = plan(sources)
        if shared is not None:
            shared.rewrite = rewrite
    documents = {d.relative_path for d in parsed.documents}
    directory = target(rewrite, documents)
    if directory is None:
        return None
    # Only the rewritten files take anything from the probes (``merge``):
    # the run checks those alone, under the directory holding them.
    rewritten_files = sorted(documents.intersection(rewrite.files))
    copy = shared.copy if shared is not None else scratch / "fixture-probes"
    if not copy.is_dir():
        for path in inputs:
            destination = copy / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            if path in rewrite.files:
                destination.write_text(rewrite.files[path], "utf-8")
            else:
                shutil.copyfile(root / path, destination)
        (copy / HELPERS).mkdir()
        (copy / HELPERS / "__init__.py").write_text(HELPERS_TEXT, "utf-8")
    for path in crashed:
        (copy / path).write_text("", "utf-8")
    output = scratch / "fixture-probes.scip"
    output.unlink(missing_ok=True)
    outcome = {"parameters": rewrite.parameters}
    try:
        result = subprocess.run(
            [
                str(executable),
                "index",
                "--cwd",
                str(copy),
                "--output",
                str(output),
                "--project-name",
                project_name,
                "--project-version",
                "0",
                "--quiet",
                *(["--target-only", directory] if directory != "." else []),
            ],
            cwd=copy,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_environment(
                spec,
                copy,
                environ,
                None,
                dependencies,
                copy / base.relative_to(root),
                targets=rewritten_files,
            ),
            preexec_fn=_before_the_analysis,
        )
    except subprocess.TimeoutExpired:
        return {**outcome, "status": "failed", "reason": "indexer_timeout"}
    if result.returncode or not output.is_file():
        return {**outcome, "status": "failed", "reason": "indexer_failed"}
    rewritten = scip_pb2.Index()
    rewritten.ParseFromString(output.read_bytes())
    return {
        **outcome,
        "status": "indexed",
        "occurrences": merge(parsed, rewritten, rewrite, directory),
    }


# The indexers whose installed packages are read for the environment
# variables they read (Go's are read by gofacts, from the module cache).
LIBRARY_ENV_INDEXERS = {"scip-python": "python", "scip-typescript": "npm"}
# Raised when what is read changes: a kept index is then made again.
LIBRARY_ENV_VERSION = 5
# Raised when what ``scip_uses.put_methods`` reads changes.
PUT_METHODS_VERSION = 1


def _library_env(spec, parsed, dependencies, directories):
    """{package: {descriptors: [[variable, where]]}} for the symbols of
    installed packages the index names whose code reaches a read of a
    variable inside its package, while the packages are on disk."""
    from deepthought.analysis.tools.components.library_env import (
        javascript_symbol_env,
        python_symbol_env,
        referenced_symbols,
    )

    packages = referenced_symbols(parsed).get(LIBRARY_ENV_INDEXERS[spec.name], {})
    try:
        if spec.name == "scip-python":
            site = (dependencies or {}).get("site")
            return python_symbol_env(site, packages) if site else {}
        from deepthought.analysis.adapters.languages.typescript.dependencies import (
            install_directories,
        )

        # The project's own folder first, then each folder packages were
        # installed in (a nested service's package.json installs beside it).
        installed = Path(directories[-1])
        return javascript_symbol_env(
            [*directories, *(installed / d for d in install_directories(installed))],
            packages,
        )
    except (OSError, ValueError, RecursionError):
        return {}


def _link_protocols(parsed, cwd, env, environ, scratch, timeout):
    """Record in ``parsed`` the classes that satisfy a Protocol of it
    structurally, as the pinned pyright checks them in the environment the
    index was made in
    (``deepthought.analysis.adapters.languages.python.protocols``). Pyright is
    required here as wherever Python calls are bound."""
    from deepthought.analysis.adapters.languages.python.toolchain.pyright_calls import (
        PYRIGHT_VERSION,
        locate_pyright,
    )
    from deepthought.analysis.adapters.languages.python.protocols import (
        candidates,
        link_protocols,
    )

    if not candidates(parsed):
        return None
    pyright = locate_pyright(environ).with_name("pyright")
    outcome = link_protocols(parsed, [str(pyright)], cwd, env, scratch, timeout)
    if outcome is not None:
        outcome["pyright"] = PYRIGHT_VERSION
    return outcome


# Indexers whose last index of a run is kept in the engine's cache, one per
# workspace directory and run (module, platform, chosen files): a run whose
# inputs, indexer and toolchain are all unchanged reads it instead of running
# again. scip-python resolves imports against the interpreter and the packages
# installed for the run: its kept index is read only once the install is done
# and gave the same interpreter version and the same pinned packages.
_KEPT_INDEXERS = {"scip-go", "scip-typescript", "scip-python"}
# The indexers whose kept index is checked after their dependencies are
# installed, against what was installed.
_KEPT_AFTER_INSTALL = {"scip-python"}


# The engine's code that installs or fetches what each indexer's runs read
# beside the workspace
# (``deepthought.analysis.adapters.languages.typescript.dependencies`` and so
# on).
_DEPENDENCY_STEPS = {
    "scip-typescript": (
        "deepthought.analysis.adapters.languages.typescript.dependencies",
    ),
    "scip-go": ("deepthought.analysis.adapters.languages.go.dependencies",),
    "scip-python": ("deepthought.analysis.adapters.languages.python.dependencies",),
}


def _dependency_steps(spec):
    """A digest of the engine code that prepares an indexer's dependencies:
    an index kept by an engine that installed them another way (a directory
    it left out) is not this engine's index, though the workspace and the
    indexer are the same."""
    digest = sha256()
    for name in _DEPENDENCY_STEPS.get(spec.name, ()):
        digest.update(Path(importlib.import_module(name).__file__).read_bytes())
    if spec.name == "scip-typescript":
        # The stand-ins written for configurations nothing provides change
        # what the compiler resolves.
        import inspect

        for step in _STAND_IN_STEPS:
            digest.update(inspect.getsource(step).encode())
        # So do the earlier compiler defaults its preload puts back.
        digest.update(SCIP_TYPESCRIPT_PRELOAD.read_bytes())
    return digest.hexdigest()


def _cache_slot(spec, root, module, platform, files, exclude_dirs, project_name):
    if spec.name not in _KEPT_INDEXERS:
        return None
    from deepthought.common.cache import cache_directory

    name = _digest(
        {
            "workspace": str(root),
            "indexer": spec.name,
            "module": module,
            "platform": platform,
            "files": sorted(files) if files is not None else None,
            "exclude_dirs": sorted(exclude_dirs),
            "project_name": project_name,
            "dependency_steps": _dependency_steps(spec),
        }
    )
    return cache_directory() / "scip-indexes" / name


def _toolchain(spec, base, environ, platform):
    """What besides the indexer decides its index: the Go version for
    scip-go (scip-typescript carries its own TypeScript)."""
    if spec.name != "scip-go":
        return None
    return (
        _go_command(["env", "GOVERSION"], base, environ, platform or GO_PLATFORM) or ""
    ).strip()


def _reuse(
    slot, spec, executable, toolchain, before, output, receipt_path, run, installed=None
):
    """Copy the kept index of this run to ``output`` and fill ``run`` from its
    receipt when it was built from these inputs by this indexer and
    toolchain, and, for an indexer kept after its install, with these
    ``installed`` dependencies (interpreter version and pinned packages);
    False otherwise."""
    kept = _kept(slot, spec, executable, toolchain, installed)
    if kept is None or kept[1].get("files") != before:
        return False
    data, receipt = kept
    _write_pair(output, data, receipt_path, receipt)
    _fill(run, spec, receipt)
    run.index = str(output)
    return True


# Live saves (``deepthought-graph view --live``) set this: a run whose kept
# index differs from the workspace only in a few source files indexes just
# those files and takes the rest from the kept index (``_index_changed``).
CHANGED_ONLY_VARIABLE = "DEEPTHOUGHT_SCIP_CHANGED_ONLY"
# The most changed files indexed that way; past it the run is indexed whole.
CHANGED_ONLY_MOST = 20
# Indexers that index a part of a run on its own (``part``) by the path
# prefix of its files, with the whole run's import path.
_PART_BY_PREFIX = {"scip-python"}


def _changed_files(spec, kept_files, before):
    """The source files of ``spec`` that differ between the kept index's
    inputs and the workspace's, or None when anything else differs (a
    configuration file, a lock file) or too many do."""
    changed = sorted(
        path
        for path in kept_files.keys() | before.keys()
        if kept_files.get(path) != before.get(path)
    )
    if not changed or len(changed) > CHANGED_ONLY_MOST:
        return None
    if any(Path(path).suffix not in spec.source_suffixes for path in changed):
        return None
    return changed


def _index_changed(kept, before, output, receipt_path, run, spec, index_part):
    """Write the kept index with the documents of the changed files indexed
    again (``index_part(path)``, one IndexRun per file still in the
    workspace) to ``output``, and fill ``run`` from it. The documents of
    other files are the kept index's: a symbol a changed file renamed stays
    named the old way where an unchanged file uses it, until the next whole
    run. The result is never kept as the run's index; its receipt names the
    kept index and the files indexed again. False when a part fails."""
    from .proto import scip_pb2

    data, receipt = kept
    changed = _changed_files(spec, receipt["files"], before)
    if changed is None:
        return False
    index = scip_pb2.Index()
    index.ParseFromString(data)
    documents = [d for d in index.documents if d.relative_path not in changed]
    external = {symbol.symbol: symbol for symbol in index.external_symbols}
    for path in changed:
        if path not in before:
            continue
        part = index_part(path)
        if part.status != "indexed":
            return False
        fresh = scip_pb2.Index()
        fresh.ParseFromString(Path(part.index).read_bytes())
        documents += [d for d in fresh.documents if d.relative_path == path]
        for symbol in fresh.external_symbols:
            external.setdefault(symbol.symbol, symbol)
    del index.documents[:]
    index.documents.extend(documents)
    del index.external_symbols[:]
    index.external_symbols.extend(external.values())
    merged = canonical_bytes(index)
    receipt = {
        **receipt,
        "index_sha256": sha256(merged).hexdigest(),
        "files": before,
        "documents": sorted(
            d.relative_path for d in documents if d.relative_path in before
        ),
        "changed_only": {
            "kept_index_sha256": receipt["index_sha256"],
            "files": changed,
        },
    }
    _write_pair(output, merged, receipt_path, receipt)
    _fill(run, spec, receipt)
    run.index = str(output)
    run.changed_only = tuple(changed)
    return True


def _fill(run, spec, receipt):
    """Fill ``run`` from the receipt of the index it reads."""
    producer = receipt["producer"]
    run.status = "indexed"
    run.receipt_sha256 = _digest(receipt)
    run.stamp_sha256 = _stamp(receipt)
    run.position_encoding = spec.position_encoding
    run.documents = tuple(receipt.get("documents", ()))
    if "dependencies" in producer:
        run.dependencies = producer["dependencies"]
    run.library_env = producer.get("library_env")
    run.put_methods = producer.get("put_methods")
    run.fixture_probes = producer.get("fixture_probes")
    run.protocols = producer.get("protocols")
    run.crashed = tuple(producer.get("crashed", ()))


def _kept(slot, spec, executable, toolchain, installed=None):
    """The kept index of this run and its receipt, ``(data, receipt)``,
    when it was built by this indexer and toolchain (and, for an indexer
    kept after its install, with these ``installed`` dependencies), from
    whatever inputs; None otherwise."""
    if slot is None:
        return None
    try:
        data = (slot / "index.scip").read_bytes()
        receipt = json.loads((slot / "index.scip.sources.json").read_text())
        producer = receipt["producer"]
        if (
            receipt.get("schema_version") != PROFILE_VERSION
            or not isinstance(receipt.get("files"), dict)
            or receipt.get("index_sha256") != sha256(data).hexdigest()
            or (producer.get("name"), producer.get("version"))
            != (spec.name, spec.version)
            or producer.get("executable_sha256") != _hash(executable.resolve())
            or (spec.name == "scip-go" and producer.get("go_version") != toolchain)
            or (
                spec.name in _KEPT_AFTER_INSTALL
                and (installed is None or producer.get("dependencies") != installed)
            )
            # An index kept after its install matches what this run
            # installed, partial or not; another is used only when its
            # install was complete, so a partial one is installed again.
            or (
                spec.name not in _KEPT_AFTER_INSTALL
                and not _dependencies_complete(producer.get("dependencies"))
            )
            # Kept before the packages' reads were: made again to read them.
            or (
                spec.name in LIBRARY_ENV_INDEXERS
                and producer.get("library_env_version") != LIBRARY_ENV_VERSION
            )
            or (
                spec.name == "scip-typescript"
                and producer.get("put_methods_version") != PUT_METHODS_VERSION
            )
            # Kept before a pass changed what it corrects (or existed).
            or producer.get("index_pass_versions", {})
            != {p.name: p.version for p in index_passes(spec.name)}
        ):
            return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return data, receipt


def _dependencies_complete(dependencies, settled=False):
    """Whether an index was built with every dependency it could get: one
    built while an install failed, or only partly succeeded for a reason
    that may pass (a network fault, a timeout), is never kept or reused, so
    the next run installs again. One whose missing packages the package
    index confirmed have no installable release (``settled``, a run's
    ``dependencies_settled``) is: another install would come out the same.
    Nor is one built with a registry release standing in for a dependency
    its host refused: the next run tries the host again."""
    if not isinstance(dependencies, dict):
        return True
    status = dependencies.get("status")
    return not (
        status == "failed"
        or (status == "partial" and not settled)
        or dependencies.get("unreachable_dependencies")
    )


def _keep(slot, output, receipt_path, dependencies=None, complete_only=True):
    """Keep a fresh index as its run's slot, replacing the one before; with
    ``complete_only``, only when its dependencies were all installed."""
    if slot is None or (complete_only and not _dependencies_complete(dependencies)):
        return
    try:
        slot.mkdir(parents=True, exist_ok=True)
        for source, name in (
            (output, "index.scip"),
            (receipt_path, "index.scip.sources.json"),
        ):
            staged = slot / f".{name}.{os.getpid()}"
            shutil.copyfile(source, staged)
            os.replace(staged, slot / name)
    except OSError:
        pass


# Indexers that run on Node, whose heap V8 limits to a fixed size (about
# 4-8 GB, whatever the machine has) unless NODE_OPTIONS sets one.
NODE_INDEXERS = frozenset({"scip-typescript", "scip-python"})
HEAP_EXHAUSTED = "JavaScript heap out of memory"
# What scip-typescript prints when its projects gave it no file to index.
NO_FILES_INDEXED = "error: no files got indexed"
# The share of the memory free that a Node indexer run alone may use as its
# heap; the rest is for what Node holds outside it and for this process.
INDEXER_HEAP_SHARE = 0.75
_HEAP_FLAG = re.compile(r"--max-old-space-size=(\d+)")
_DEFAULT_HEAPS = {}
_RUNNING = threading.Condition()
_RUNNING_STATE = {"running": 0, "alone": False}


@contextmanager
def _running_beside_others():
    """Count an indexer process as running while it does, after any run
    that must be alone (``_running_alone``) has finished."""
    with _RUNNING:
        _RUNNING.wait_for(lambda: not _RUNNING_STATE["alone"])
        _RUNNING_STATE["running"] += 1
    try:
        yield
    finally:
        with _RUNNING:
            _RUNNING_STATE["running"] -= 1
            _RUNNING.notify_all()


@contextmanager
def _running_alone():
    """Hold off other indexer processes until none runs, and keep them off
    for the block."""
    with _RUNNING:
        _RUNNING.wait_for(
            lambda: not _RUNNING_STATE["alone"] and not _RUNNING_STATE["running"]
        )
        _RUNNING_STATE["alone"] = True
    try:
        yield
    finally:
        with _RUNNING:
            _RUNNING_STATE["alone"] = False
            _RUNNING.notify_all()


def _node_heap_limit_mb(env):
    """The heap limit, in megabytes, of Node run with ``env``: the one
    NODE_OPTIONS sets, else V8's own for this machine; None when Node
    cannot be asked."""
    found = _HEAP_FLAG.findall(env.get("NODE_OPTIONS", ""))
    if found:
        return int(found[-1])
    node = shutil.which("node", path=env.get("PATH"))
    if node is None:
        return None
    if node not in _DEFAULT_HEAPS:
        try:
            completed = subprocess.run(
                [
                    node,
                    "-p",
                    "Math.floor(require('v8').getHeapStatistics()"
                    ".heap_size_limit / 1048576)",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
                env={**env, "NODE_OPTIONS": ""},
            )
            _DEFAULT_HEAPS[node] = int(completed.stdout.strip())
        except (OSError, subprocess.SubprocessError, ValueError):
            _DEFAULT_HEAPS[node] = None
    return _DEFAULT_HEAPS[node]


def _indexer_heap_mb():
    """The heap a Node indexer run alone gets: a share of the memory free
    now (``available_memory``), or None when that is unknown."""
    available = available_memory()
    return None if available is None else int(available * INDEXER_HEAP_SHARE) >> 20


def _heap_needed_mb(spec, limit, output, inputs):
    """The heap, in megabytes, a workspace-wide run that ran out of Node's
    heap at ``limit`` would need at the pace it went: the indexers write
    each document to ``output`` as they finish it, so the share of the
    source files among ``inputs`` written tells how far the heap took it.
    None when that cannot be told (no document written)."""
    if limit is None:
        return None
    sources = sum(1 for path in inputs if Path(path).suffix in spec.source_suffixes)
    written = _documents_written(output)
    if not sources or not written:
        return None
    return int(limit * sources / min(written, sources))


def _documents_written(path):
    """How many whole documents a SCIP index written up to where its writer
    stopped holds (the last may be cut short)."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return 0
    documents, at = 0, 0
    while at < len(data):
        tag, at = _varint(data, at)
        length, at = _varint(data, at)
        if tag is None or length is None or at + length > len(data):
            break
        if tag == _DOCUMENTS_TAG:
            documents += 1
        at += length
    return documents


# Index.documents: field 2, length-delimited.
_DOCUMENTS_TAG = (2 << 3) | 2


def _varint(data, at):
    value = shift = 0
    while at < len(data):
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, at
        shift += 7
    return None, at


def _heap_slot(spec, root):
    from deepthought.common.cache import cache_directory

    name = _digest({"workspace": str(root), "indexer": spec.name})
    return cache_directory() / "scip-heap" / f"{name}.json"


def _remember_heap_exhausted(spec, root, inputs, limit, running=False):
    """Note that a workspace-wide run of ``spec`` over ``root`` (with these
    ``inputs``) ran out of memory with Node's heap limit at ``limit``
    megabytes, or, ``running``, that this process runs it now: the note
    counts once this process is gone without ending the run."""
    if limit is None:
        return
    note = {"heap_mb": limit, "files": len(inputs)}
    if running:
        note["running"] = os.getpid()
    slot = _heap_slot(spec, root)
    try:
        slot.parent.mkdir(parents=True, exist_ok=True)
        slot.write_text(json.dumps(note))
    except OSError:
        pass


def _forget_heap_exhausted(spec, root):
    _heap_slot(spec, root).unlink(missing_ok=True)


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _heap_exhausted_before(spec, root, inputs):
    """The heap limit, in megabytes, an earlier workspace-wide run of
    ``spec`` over ``root`` ran out of, when the workspace has not shrunk
    much since (at least HEAP_REMEMBERED_SHARE of the files); else None."""
    if spec.name not in NODE_INDEXERS:
        return None
    try:
        noted = json.loads(_heap_slot(spec, root).read_text())
        if "running" in noted and _alive(noted["running"]):
            # Running now, or the note of this very process.
            return None
        if len(inputs) >= noted["files"] * HEAP_REMEMBERED_SHARE:
            return int(noted["heap_mb"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


# A workspace that ran out of Node's heap still does with this share of its
# files: fewer, and the workspace-wide run is tried again.
HEAP_REMEMBERED_SHARE = 0.9


def _no_larger_heap(env, exhausted):
    """Whether Node run with ``env`` would get no larger heap than the
    ``exhausted`` megabytes, by its limit or alone with the memory free."""
    limit = _node_heap_limit_mb(env)
    heap = _indexer_heap_mb()
    return all(size is None or size <= exhausted for size in (limit, heap))


def _with_heap(env, heap):
    """``env`` with Node's heap limit set to ``heap`` megabytes, in place
    of any limit NODE_OPTIONS set."""
    options = _HEAP_FLAG.sub("", env.get("NODE_OPTIONS", "")).split()
    return {
        **env,
        "NODE_OPTIONS": " ".join([*options, f"--max-old-space-size={heap}"]),
    }


def _without_logs(value):
    """A receipt records what was installed, not the managers' output."""
    if isinstance(value, dict):
        return {k: _without_logs(v) for k, v in value.items() if k != "detail"}
    if isinstance(value, list):
        return [_without_logs(v) for v in value]
    return value


def _prepared_packages(root, directory, environ, timeout):
    """The workspace's packages for scip-typescript, installed once per
    ``directory`` (see
    ``deepthought.analysis.adapters.languages.typescript.dependencies``)."""
    from deepthought.analysis.adapters.languages.typescript.dependencies import (
        prepare_once,
    )

    return prepare_once(root, directory, environ=environ, timeout=timeout)


def _prepared_python(root, directory, environ, timeout):
    """The workspace's Python environment for scip-python
    (``python_dependencies.install``), installed once per ``directory``."""
    from deepthought.analysis.adapters.languages.python.dependencies import (
        install,
        workspace_distributions,
    )

    record = directory / "python-environment.json"
    if record.is_file():
        return json.loads(record.read_text())
    target = directory / "python-environment"
    target.mkdir(parents=True, exist_ok=True)
    installed = install(
        root,
        target,
        environ=environ,
        timeout=install_timeout(timeout, environ),
        provided=workspace_distributions(root),
    )
    record.write_text(json.dumps(installed))
    return installed


def _prepared_go_modules(root, directory, environ, timeout):
    """What the workspace's Go modules require, downloaded once per
    ``directory`` (see ``deepthought.analysis.adapters.languages.go.dependencies``)."""
    from deepthought.analysis.adapters.languages.go.dependencies import download

    record = directory / "go-modules.json"
    if record.is_file():
        return json.loads(record.read_text())
    prepared = download(
        root,
        go_modules(root) or ["."],
        directory / "go-modules",
        environ=environ,
        timeout=timeout,
    )
    record.write_text(json.dumps(prepared))
    return prepared


# The compiler's report of a configuration file it could not read, such as
# the target of an ``extends``.
_UNREADABLE_CONFIG = re.compile(r"error TS5083: Cannot read file '([^']+)'")


def _missing_generated_configs(log, indexed_root):
    """Workspace-relative paths of configuration files the compiler could not
    read, inside the workspace copy, outside node_modules, and absent.

    A SvelteKit project's tsconfig.json extends .svelte-kit/tsconfig.json,
    which only ``svelte-kit sync`` writes, and sync runs the repository's own
    svelte.config.js, which the engine never runs (install scripts are off
    for the same reason). The compiler names each such file, so an empty
    configuration stands in for it and the project's files index without the
    options it would add (SvelteKit's $lib alias stays unresolved)."""
    copy = Path(indexed_root).resolve()
    found = set()
    for match in _UNREADABLE_CONFIG.finditer(log):
        path = Path(match.group(1)).resolve()
        if not path.is_relative_to(copy) or path.exists():
            continue
        relative = path.relative_to(copy)
        if "node_modules" in relative.parts or path.suffix != ".json":
            continue
        found.add(relative.as_posix())
    return sorted(found)


# The compiler's report of an ``extends`` it could not resolve: a package
# path (``expo/tsconfig.base``) is reported as written.
_UNRESOLVED_CONFIG = re.compile(r"error TS6053: File '([^']+)' not found")


def _extends_of(config):
    from deepthought.analysis.tools.tree_sitter.syntax import _strip_jsonc

    try:
        data = json.loads(_strip_jsonc(Path(config).read_text(errors="replace")))
    except (OSError, ValueError):
        return []
    extends = data.get("extends") if isinstance(data, dict) else None
    if isinstance(extends, str):
        return [extends]
    return [e for e in extends or () if isinstance(e, str)]


def _workspace_package_file(indexed_root, specifier):
    """The file a package specifier (``tsconfig/react-library.json``) names
    in a package of the workspace itself, matched by its package.json name,
    or None."""
    parts = specifier.split("/")
    for size in (2, 1) if specifier.startswith("@") else (1,):
        name, rest = "/".join(parts[:size]), "/".join(parts[size:])
        if not rest:
            continue
        for package in Path(indexed_root).rglob("package.json"):
            relative = package.relative_to(indexed_root)
            if "node_modules" in relative.parts:
                continue
            try:
                declared = json.loads(package.read_text(errors="replace")).get("name")
            except (OSError, ValueError, AttributeError):
                continue
            if declared != name:
                continue
            for candidate in (rest, rest + ".json"):
                if (package.parent / candidate).is_file():
                    return package.parent / candidate
    return None


def _missing_package_configs(log, indexed_root):
    """Workspace-relative paths, inside the workspace copy, at which an
    ``extends`` naming a package the install did not provide would resolve:
    ``<project>/node_modules/<specifier>`` (``.json`` added when it has no
    extension), for each tsconfig.json that extends a specifier the compiler
    reported unresolved.

    A project outside the package manager's workspace (an example app) or a
    package that extends a sibling it does not declare gets nothing
    installed for its ``extends``, and scip-typescript then indexes none of
    its files. A stand-in (``_write_placeholder_configs``) takes that
    configuration's place: one extending the sibling's file when a package
    of the workspace has that name, else an empty one."""
    copy = Path(indexed_root).resolve()
    unresolved = {
        m.group(1)
        for m in _UNRESOLVED_CONFIG.finditer(log)
        if not m.group(1).startswith((".", "/")) and ":" not in m.group(1)
    }
    if not unresolved:
        return []
    found = []
    for config in sorted(copy.rglob("tsconfig*.json")):
        relative = config.relative_to(copy)
        if "node_modules" in relative.parts:
            continue
        for specifier in _extends_of(config):
            if specifier not in unresolved:
                continue
            name = (
                specifier if Path(specifier).suffix == ".json" else specifier + ".json"
            )
            target = config.parent / "node_modules" / name
            if not target.exists():
                found.append(target.relative_to(copy).as_posix())
    return sorted(set(found))


def _placeholder_record(indexed_root):
    return Path(indexed_root).parent / "placeholder-configs.json"


def _placeholder_configs(indexed_root):
    """The empty configurations written into this workspace copy so far."""
    record = _placeholder_record(indexed_root)
    return json.loads(record.read_text()) if record.is_file() else []


# Module specifiers in a source file: ``from "x"``, ``import "x"``,
# ``import("x")``, ``require("x")``.
_SPECIFIER = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["']([^"'\s]+)["']"""
)
_SCRIPT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
# Files an import may name: scripts, declarations, data, and the component
# files whose script blocks are indexed.
_RESOLVED_SUFFIXES = _SCRIPT_SUFFIXES + (".d.ts", ".json", ".vue", ".svelte")
_ALIAS_SOURCE_LIMIT = 20000
_ALIAS_MIN_SPECIFIERS = 3
_ALIAS_MIN_SHARE = 0.8


def _declared_packages(project, indexed_root):
    """Package names the project can import: those its package.json files
    (its own and each enclosing one in the workspace) declare, and those an
    install placed in a node_modules on the way up."""
    names = set()
    top = Path(indexed_root).resolve()
    folder = Path(project).resolve()
    while True:
        manifest = folder / "package.json"
        if manifest.is_file():
            try:
                data = json.loads(manifest.read_text(errors="replace"))
            except ValueError:
                data = {}
            if isinstance(data, dict):
                if isinstance(data.get("name"), str):
                    names.add(data["name"])
                for key in (
                    "dependencies",
                    "devDependencies",
                    "peerDependencies",
                    "optionalDependencies",
                ):
                    if isinstance(data.get(key), dict):
                        names.update(data[key])
        modules = folder / "node_modules"
        if modules.is_dir():
            for entry in modules.iterdir():
                if entry.name.startswith("@") and entry.is_dir():
                    names.update(f"{entry.name}/{e.name}" for e in entry.iterdir())
                else:
                    names.add(entry.name)
        if folder == top or top not in folder.parents:
            return names
        folder = folder.parent


def _package_name(specifier):
    parts = specifier.split("/")
    if specifier.startswith("@") and len(parts[0]) > 1:
        return "/".join(parts[:2])
    return parts[0]


def _resolves(base, rest):
    target = base / rest
    if target.is_file():
        return True
    if any(Path(f"{target}{suffix}").is_file() for suffix in _RESOLVED_SUFFIXES):
        return True
    return any((target / f"index{suffix}").is_file() for suffix in _SCRIPT_SUFFIXES)


def _inferred_import_aliases(project, indexed_root):
    """``paths`` for the prefixes the project's own imports use as aliases
    of one of its folders, read from those imports alone.

    A generated configuration (``_missing_generated_configs``) usually
    carries the project's path aliases, which the framework writes from its
    own config file by running it. Without it every aliased import is left
    unresolved. A non-relative specifier whose first segment names no
    package the project declares or has installed, and whose remainder
    names a file under one folder of the project for at least
    ``_ALIAS_MIN_SHARE`` of the distinct remainders (``_ALIAS_MIN_SPECIFIERS``
    or more), is an alias of that folder; the shallowest folder wins a tie.
    Nothing is run and no tool's names are assumed: an alias the imports
    do not show stays unresolved."""
    project = Path(project).resolve()
    packages = _declared_packages(project, indexed_root)
    rests = {}
    seen = 0
    for folder, folders, files in os.walk(project):
        folders[:] = sorted(
            d for d in folders if d != "node_modules" and not d.startswith(".")
        )
        for name in sorted(files):
            if not name.endswith(_RESOLVED_SUFFIXES) or name.endswith(".json"):
                continue
            seen += 1
            if seen > _ALIAS_SOURCE_LIMIT:
                break
            try:
                text = (Path(folder) / name).read_text(errors="replace")
            except OSError:
                continue
            for specifier in _SPECIFIER.findall(text):
                if specifier.startswith((".", "/")) or ":" in specifier:
                    continue
                prefix, _, rest = specifier.partition("/")
                if not rest or _package_name(specifier) in packages:
                    continue
                if prefix in packages:
                    continue
                rests.setdefault(prefix, set()).add(rest)
    if not rests:
        return {}
    candidates = [project]
    for child in sorted(project.iterdir()):
        if (
            child.is_dir()
            and child.name != "node_modules"
            and not child.name.startswith(".")
        ):
            candidates.append(child)
            candidates.extend(
                grandchild
                for grandchild in sorted(child.iterdir())
                if grandchild.is_dir()
                and grandchild.name != "node_modules"
                and not grandchild.name.startswith(".")
            )
    aliases = {}
    for prefix, named in sorted(rests.items()):
        if len(named) < _ALIAS_MIN_SPECIFIERS:
            continue
        best, best_count = None, 0
        for candidate in candidates:
            count = sum(1 for rest in named if _resolves(candidate, rest))
            if count > best_count:
                best, best_count = candidate, count
        if best is not None and best_count >= _ALIAS_MIN_SHARE * len(named):
            aliases[f"{prefix}/*"] = [f"{best}/*"]
    return aliases


def _projects_extending(indexed_root, config):
    """Folders of the workspace's tsconfig/jsconfig files whose relative
    ``extends`` names ``config``."""
    copy = Path(indexed_root).resolve()
    target = (copy / config).resolve()
    found = []
    for pattern in ("tsconfig*.json", "jsconfig*.json"):
        for path in sorted(copy.rglob(pattern)):
            if "node_modules" in path.relative_to(copy).parts:
                continue
            for extends in _extends_of(path):
                if not extends.startswith("."):
                    continue
                named = (path.parent / extends).resolve()
                if target in (named, Path(f"{named}.json")):
                    found.append(path.parent)
    return found


def stand_in_configs(root):
    """{workspace-relative path: configuration} for each configuration a
    tsconfig/jsconfig of the workspace ``extends`` by a relative path that
    is missing (outside node_modules): one a framework generates by running
    its own config file (``_missing_generated_configs``), with the path
    aliases the extending projects' imports show
    (``_inferred_import_aliases``), else empty. Other readers of the
    workspace's programs use them as the indexer's copy does."""
    root = Path(root).resolve()
    found = {}
    for pattern in ("tsconfig*.json", "jsconfig*.json"):
        for path in sorted(root.rglob(pattern)):
            relative_parts = path.relative_to(root).parts
            if "node_modules" in relative_parts:
                continue
            for extends in _extends_of(path):
                if not extends.startswith("."):
                    continue
                named = (path.parent / extends).resolve()
                if named.exists() or Path(f"{named}.json").exists():
                    continue
                if not named.is_relative_to(root):
                    continue
                if named.suffix != ".json":
                    named = Path(f"{named}.json")
                relative = named.relative_to(root).as_posix()
                if relative in found or "node_modules" in Path(relative).parts:
                    continue
                aliases = {}
                for project in _projects_extending(root, relative):
                    for key, value in _inferred_import_aliases(project, root).items():
                        aliases.setdefault(key, value)
                found[relative] = (
                    {"compilerOptions": {"paths": aliases}} if aliases else {}
                )
    return found


def _alias_record(indexed_root):
    return Path(indexed_root).parent / "inferred-import-aliases.json"


def _inferred_aliases_written(indexed_root):
    record = _alias_record(indexed_root)
    return json.loads(record.read_text()) if record.is_file() else {}


def _write_placeholder_configs(indexed_root, missing):
    copy = Path(indexed_root).resolve()
    inferred = _inferred_aliases_written(indexed_root)
    for relative in missing:
        path = Path(indexed_root) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        parts = Path(relative).parts
        sibling = None
        if "node_modules" in parts:
            specifier = "/".join(parts[parts.index("node_modules") + 1 :])
            sibling = _workspace_package_file(indexed_root, specifier) or (
                _workspace_package_file(indexed_root, specifier[: -len(".json")])
                if specifier.endswith(".json")
                else None
            )
        if sibling:
            path.write_text(json.dumps({"extends": str(sibling)}) + "\n")
            continue
        aliases = {}
        if "node_modules" not in parts:
            for project in _projects_extending(indexed_root, relative):
                for key, value in _inferred_import_aliases(project, copy).items():
                    aliases.setdefault(key, value)
        if aliases:
            path.write_text(json.dumps({"compilerOptions": {"paths": aliases}}) + "\n")
            inferred[relative] = {
                key: [Path(v).relative_to(copy).as_posix() for v in value]
                for key, value in aliases.items()
            }
        else:
            path.write_text("{}\n")
    if inferred:
        _alias_record(indexed_root).write_text(json.dumps(inferred))
    written = sorted(set(_placeholder_configs(indexed_root)) | set(missing))
    _placeholder_record(indexed_root).write_text(json.dumps(written))


def _root_config(root):
    """The workspace's own compiler configuration: its tsconfig.json, else
    the jsconfig.json a JavaScript project keeps its options in (preact maps
    ``preact`` to its own sources through the ``paths`` there)."""
    for name in ("tsconfig.json", "jsconfig.json"):
        if (Path(root) / name).is_file():
            return name
    return None


def _selects_everything(config):
    """Whether a tsconfig.json compiles every file below its directory: it
    names no ``files``, ``include`` or ``references``, and extends no other
    configuration that could."""
    from deepthought.analysis.tools.tree_sitter.syntax import _strip_jsonc

    try:
        data = json.loads(_strip_jsonc(Path(config).read_text(errors="replace")))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and not any(
        key in data for key in ("files", "include", "references", "extends")
    )


def _selects_nothing(config):
    """Whether a tsconfig.json names no file to compile: an empty ``files``
    list and neither ``include`` nor ``references`` (nor an ``extends`` that
    could give them)."""
    from deepthought.analysis.tools.tree_sitter.syntax import _strip_jsonc

    try:
        data = json.loads(_strip_jsonc(Path(config).read_text(errors="replace")))
    except (OSError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and data.get("files") == []
        and not any(key in data for key in ("include", "references", "extends"))
    )


def _javascript_project(root):
    """The project of a workspace without a tsconfig.json, with paths
    relative to it: every JavaScript and TypeScript file outside
    node_modules, with the options of its jsconfig.json if there is one."""
    project = {
        "compilerOptions": {"allowJs": True, "noEmit": True},
        "include": ["**/*"],
        "exclude": ["**/node_modules"],
    }
    config = _root_config(root)
    if config is not None:
        project["extends"] = config
    return project


# A workspace-wide run too large for Node's heap is split into about this
# many parts (at least PART_FLOOR files each); a part still too large is
# split again, PART_DEPTH times at most.
PARTS = 8
PART_FLOOR = 200
PART_DEPTH = 3


def _parts(files, most, by_prefix):
    """``files`` (workspace-relative paths) in groups of at most ``most``
    (where they can be), each ``(part, files)``.

    With ``by_prefix`` (scip-python, which checks the files whose path
    starts with its --target-only) a part is every file starting with one
    string, ``part``: the shortest strings holding at most ``most`` files.
    Otherwise ``part`` is unused (``"."``) and the sorted files are cut into
    even groups, so files of one directory mostly stay together."""
    files = sorted(files)
    if not by_prefix:
        count = max(1, math.ceil(len(files) / most))
        size = math.ceil(len(files) / count)
        return [(".", files[i : i + size]) for i in range(0, len(files), size)]
    parts = []

    def split(prefix, group):
        common = posixpath.commonprefix(group)
        # A path ending in "." or ".." would name another directory.
        if len(group) <= most and prefix and not {".", ".."} & set(prefix.split("/")):
            parts.append((prefix, group))
            return
        if len(common) > len(prefix):
            split(common, group)
            return
        following = {}
        for path in group:
            following.setdefault(path[len(prefix) : len(prefix) + 1], []).append(path)
        if len(following) == 1:
            # One file, or files that cannot be told apart by a prefix.
            parts.append((prefix, group))
            return
        for character in sorted(following):
            split(prefix + character, following[character])

    split("", files)
    return parts


def _common_directory(prefixes):
    """The deepest directory every path starting with one of ``prefixes``
    is under ("." for the workspace)."""
    common = posixpath.commonprefix(list(prefixes))
    return common[: common.rfind("/")] or "."


def _gathered(parts, most):
    """``parts`` (``_parts``, in order) with neighbours gathered into runs
    of at most ``most`` files: ``(prefixes, files)``, a tuple of the parts'
    strings. Every scip-python run loads the whole environment and checks
    what its files import, whatever their number, so a run of many small
    parts costs about what a run of one does."""
    gathered = []
    for part, chosen in parts:
        if gathered and len(gathered[-1][1]) + len(chosen) <= most:
            gathered[-1] = (gathered[-1][0] + (part,), gathered[-1][1] + chosen)
        else:
            gathered.append(((part,), list(chosen)))
    return [
        (prefixes[0] if len(prefixes) == 1 else prefixes, chosen)
        for prefixes, chosen in gathered
    ]


def _index_in_parts(spec, root, directory, files, *, depth=0, project=".", **options):
    """IndexRuns over ``files`` in parts (``_parts``), each part that Node's
    heap still could not hold split again."""
    most = max(
        1 if depth else PART_FLOOR, math.ceil(len(files) / (PARTS if not depth else 4))
    )
    if spec.name == "scip-python" and "crashes" not in options:
        # A file scip-python crashes on is often outside the part (it checks
        # the files the part imports too): every later part leaves it out
        # from the start, and they share one copy of the workspace.
        with scratch_directories.temporary_directory("deepthought-crashed-") as copy:
            return _index_in_parts(
                spec,
                root,
                directory,
                files,
                depth=depth,
                project=project,
                crashes=CrashedFiles(Path(copy) / "workspace"),
                probes=SharedProbes(Path(copy) / "fixture-probes"),
                **options,
            )
    if not depth and "shared_passes" not in options:
        with ExitStack() as stack:
            for index_pass in index_passes(spec.name):
                if index_pass.share is not None:
                    stack.enter_context(index_pass.share(files))
            return _index_in_parts(
                spec,
                root,
                directory,
                files,
                depth=depth,
                project=project,
                shared_passes=True,
                **options,
            )
    options.pop("shared_passes", None)
    plan = _parts(files, most, spec.name == "scip-python")
    if spec.name == "scip-python":
        plan = _gathered(plan, most)
    if depth and len(plan) < 2:
        # Nothing smaller to index: the part that failed stays failed.
        return []
    if spec.name == "scip-python" and "installed" not in options:
        # The parts share the workspace-wide run's installed environment.
        options["installed"] = _prepared_python(
            root,
            Path(options["dependencies_dir"]),
            options.get("environ"),
            options.get("timeout", 600),
        )
    runs = []
    for part, chosen in plan:
        name = sha256(json.dumps([part, chosen]).encode()).hexdigest()[:16]
        extra = run_indexer(
            spec,
            root,
            Path(directory) / f"{spec.name}-part-{name}.scip",
            files=chosen,
            part=project if spec.name == "scip-typescript" else part,
            **options,
        )
        runs.append(extra)
        extra.part_files = tuple(chosen)
        if extra.heap_exhausted and len(chosen) > 1 and depth < PART_DEPTH:
            runs += _index_in_parts(
                spec,
                root,
                directory,
                chosen,
                depth=depth + 1,
                project=project,
                **options,
            )
    return runs


def _part_project(root, files, directory="."):
    """The project a scip-typescript part of the workspace-wide run compiles:
    ``files``, with the options of the project ``directory`` holds (its
    tsconfig.json, else the JavaScript project the whole run inferred
    there) and nothing that project includes."""
    if (Path(root) / directory / "tsconfig.json").is_file():
        project = {"extends": posixpath.join(directory, "tsconfig.json")}
    else:
        inferred = _javascript_project(Path(root) / directory)
        project = {"compilerOptions": inferred["compilerOptions"]}
        if "extends" in inferred:
            project["extends"] = posixpath.join(directory, inferred["extends"])
    return {**project, "files": sorted(files), "include": []}


def _project_directories(root, files):
    """{file: the directory of the project a workspace-wide scip-typescript
    run compiles it in}: in a pnpm or Yarn workspace each package's own
    (the nearest directory above the file with a tsconfig.json), else the
    workspace root's."""
    if not (pnpm_workspace(root) or _yarn_workspaces(root)):
        return dict.fromkeys(files, ".")
    nearest = {}

    def project_of(directory):
        if directory not in nearest:
            if not directory:
                nearest[directory] = "."
            elif (Path(root) / directory / "tsconfig.json").is_file():
                nearest[directory] = directory
            else:
                nearest[directory] = project_of(posixpath.dirname(directory))
        return nearest[directory]

    return {file: project_of(posixpath.dirname(file)) for file in files}


def _uncovered_project(root, files):
    """The project a scip-typescript pass over ``files`` indexes, with paths
    relative to the workspace: those files, allowing JavaScript and imports
    by .ts names, with the compiler options of the root tsconfig.json, or
    else its jsconfig.json, if there is one."""
    # Files outside every tsconfig are often Deno or Bun scripts, which import
    # modules by their .ts names; the compiler accepts that only when told.
    options = {"allowJs": True, "allowImportingTsExtensions": True, "noEmit": True}
    project = {"compilerOptions": options, "files": sorted(files)}
    config = _root_config(root)
    if config is not None:
        project["extends"] = config
    return project


def canonical_bytes(index):
    """The index with documents, occurrences and symbols in a fixed order,
    and no project root.

    Some indexers (scip-go) emit the same facts in a different order from run
    to run; sorting makes equal facts equal bytes, so receipts and snapshot
    identities are reproducible. The indexer's own arguments are dropped:
    scip-go 0.2 records its scratch output path there, and the receipt keeps
    the arguments with paths left out.
    """
    # The absolute root URI would make the bytes depend on where the
    # workspace lives; documents are already relative to it.
    index.metadata.project_root = ""
    del index.metadata.tool_info.arguments[:]
    documents = sorted(index.documents, key=lambda d: d.relative_path)
    for document in documents:
        occurrences = sorted(
            document.occurrences,
            key=lambda o: (list(o.range), o.symbol, o.symbol_roles),
        )
        del document.occurrences[:]
        document.occurrences.extend(occurrences)
        for symbol in document.symbols:
            _sort_relationships(symbol)
        symbols = sorted(document.symbols, key=lambda s: s.symbol)
        del document.symbols[:]
        document.symbols.extend(symbols)
    del index.documents[:]
    index.documents.extend(documents)
    for symbol in index.external_symbols:
        _sort_relationships(symbol)
    external = sorted(index.external_symbols, key=lambda s: s.symbol)
    del index.external_symbols[:]
    index.external_symbols.extend(external)
    return index.SerializeToString(deterministic=True)


def _sort_relationships(symbol):
    relationships = sorted(
        symbol.relationships,
        key=lambda r: (
            r.symbol,
            r.is_reference,
            r.is_implementation,
            r.is_type_definition,
            r.is_definition,
        ),
    )
    del symbol.relationships[:]
    symbol.relationships.extend(relationships)


def _write_pair(output, data, receipt_path, receipt):
    # Same-directory temporary files: a crash between the two replacements
    # leaves a pair validate_receipt rejects, never a falsely fresh index.
    staged = []
    try:
        for destination, content in (
            (output, data),
            (receipt_path, json.dumps(receipt, sort_keys=True).encode()),
        ):
            with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
                staged.append(Path(stream.name))
                stream.write(content)
            os.replace(staged[-1], destination)
    finally:
        for path in staged:
            path.unlink(missing_ok=True)


def validate_receipt(workspace, index_path):
    """Check an index against its receipt and the current inputs; return the receipt."""
    path = Path(index_path).absolute()
    receipt_path = Path(str(path) + ".sources.json")
    if receipt_path.is_symlink() or receipt_path.stat().st_size > 64_000_000:
        raise ValueError("Invalid SCIP source receipt")
    receipt = json.loads(receipt_path.read_text())
    spec = next(
        (s for s in INDEXERS.values() if s.profile == receipt.get("profile")), None
    )
    if spec is None or receipt.get("schema_version") != PROFILE_VERSION:
        raise ValueError("Unsupported SCIP source receipt profile")
    producer = receipt.get("producer", {})
    if (producer.get("name"), producer.get("version")) != (spec.name, spec.version):
        raise ValueError(
            f"The {spec.profile} profile requires {spec.name} {spec.version}"
        )
    expected = receipt.get("files")
    if not isinstance(expected, dict) or any(
        not is_relative_file(name) for name in expected
    ):
        raise ValueError("Invalid SCIP input manifest")
    if _hash(path) != receipt.get("index_sha256"):
        raise ValueError("SCIP index differs from its source receipt")
    if capture_inputs(workspace, spec, excluded=(path, receipt_path)) != expected:
        raise ValueError("SCIP inputs changed; regenerate the index")
    return receipt


def timeout_detail(timeout):
    return (
        f"stopped after {timeout} s; set {TIMEOUT_VARIABLE} (seconds) to allow longer"
    )


# Indexer time budget: a floor for any workspace plus a share per source
# file, since indexing time grows with the files a compiler checks. A fixed
# 600 s stopped scip-python on LiteLLM (about 4,000 files) before it finished.
TIMEOUT_FLOOR_SECONDS = 600
TIMEOUT_SECONDS_PER_FILE = 0.5
TIMEOUT_VARIABLE = "DEEPTHOUGHT_INDEXER_TIMEOUT"


# A cold install of a large monorepo's packages (a Yarn workspace of
# dozens of packages) takes far longer than indexing its files: installs get at least this.
INSTALL_TIMEOUT_VARIABLE = "DEEPTHOUGHT_INSTALL_TIMEOUT"
INSTALL_TIMEOUT_FLOOR_SECONDS = 2700


def install_timeout(timeout, environ=None):
    """Seconds a dependency install may take: ``$DEEPTHOUGHT_INSTALL_TIMEOUT``
    when set, else the indexer run's ``timeout``, at least
    ``INSTALL_TIMEOUT_FLOOR_SECONDS``."""
    configured = (os.environ if environ is None else environ).get(
        INSTALL_TIMEOUT_VARIABLE
    )
    if configured:
        try:
            seconds = int(configured)
        except ValueError:
            seconds = 0
        if seconds < 1:
            raise ValueError(
                f"{INSTALL_TIMEOUT_VARIABLE} must be a positive number of "
                f"seconds, not {configured!r}"
            )
        return seconds
    return max(timeout, INSTALL_TIMEOUT_FLOOR_SECONDS)


def indexer_timeout(file_count, environ=None):
    """Seconds each indexer run of a workspace with ``file_count`` source
    files may take: ``$DEEPTHOUGHT_INDEXER_TIMEOUT`` when set, else the floor
    plus a share per file. A run that takes longer fails loudly
    (``indexer_timeout``); it is never a partial index."""
    configured = (os.environ if environ is None else environ).get(TIMEOUT_VARIABLE)
    if configured:
        try:
            seconds = int(configured)
        except ValueError:
            seconds = 0
        if seconds < 1:
            raise ValueError(
                f"{TIMEOUT_VARIABLE} must be a positive number of seconds, "
                f"not {configured!r}"
            )
        return seconds
    return TIMEOUT_FLOOR_SECONDS + math.ceil(TIMEOUT_SECONDS_PER_FILE * file_count)


def index_workspace(
    workspace,
    output_directory,
    *,
    languages=("python", "typescript", "javascript", "go"),
    project_name=None,
    timeout=None,
    environ=None,
    packages_directory=None,
    include=None,
    exclude=None,
):
    """Run every pinned indexer the languages need; report coverage per file.

    ``include``/``exclude`` (glob patterns over workspace-relative paths) cut
    the files covered: a module or project holding none of them is not
    indexed, nor is a file left out compiled for its own sake.
    ``timeout`` bounds each indexer run and dependency install, in seconds;
    by default ``indexer_timeout`` of the workspace's source files.

    Returns ``{"runs": [...], "coverage": {file: {...}}, "uncovered": n}``.
    A file is ``covered`` when its indexer's index has a document for it;
    otherwise ``reason`` says why (indexer not installed, failed, wrong
    version, or the indexer did not include the file). TypeScript and
    JavaScript files outside every tsconfig.json of the workspace are indexed
    by a second scip-typescript pass (``scip-typescript-uncovered.scip``,
    coverage ``pass: outside_tsconfig``).
    """
    root = Path(workspace).resolve(strict=True)
    directory = Path(output_directory).absolute()
    directory.mkdir(parents=True, exist_ok=True)
    unknown = set(languages) - set(LANGUAGE_INDEXERS)
    if unknown:
        raise ValueError("No SCIP indexer for " + ", ".join(sorted(unknown)))
    sources = source_files(root, set(languages))
    if timeout is None:
        # Of every file: a project is compiled whole for the files covered.
        timeout = indexer_timeout(len(sources), environ)
    sources = {
        path: language
        for path, language in sources.items()
        if matches_any(path, tuple(include or ("*",)))
        and not matches_any(path, tuple(exclude or ()))
    }
    present = set(sources.values())
    if packages_directory is not None:
        # The caller keeps the installed packages for its other tools.
        return _index_workspace(
            root,
            directory,
            sources,
            present,
            project_name,
            timeout,
            environ,
            str(packages_directory),
        )
    with scratch_directories.temporary_directory("deepthought-packages-") as packages:
        return _index_workspace(
            root, directory, sources, present, project_name, timeout, environ, packages
        )


def _index_workspace(
    root, directory, sources, present, project_name, timeout, environ, packages
):
    runs = []
    modules = go_modules(root) if "go" in present else []
    # A module that holds no Go source file of its own (a testdata fixture
    # with only a go.mod) has nothing to index.
    modules = [
        m
        for m in modules
        if any(
            language == "go" and go_module_of(path, modules) == m
            for path, language in sources.items()
        )
    ]
    projects = (
        typescript_projects(root) if present & {"typescript", "javascript"} else []
    )
    python = python_projects(root) if "python" in present else []

    def holding(directories, languages):
        """Those of the project directories with a file to cover below them."""
        return [
            d
            for d in directories
            if any(
                language in languages and path.startswith(d + "/")
                for path, language in sources.items()
            )
        ]

    # First passes: (spec, module, name, nested directories) in order.
    first = []
    for spec in INDEXERS.values():
        if not present & set(spec.languages):
            continue
        # scip-go indexes one module per run, so each go.mod gets its own;
        # scip-typescript one run for the root and one per nested tsconfig.
        units = [None]
        if spec.name == "scip-go":
            units = modules or ["."]
        elif spec.name == "scip-typescript":
            units = [None, *holding(projects, spec.languages)]
        elif spec.name == "scip-python":
            units = [None, *holding(python, spec.languages)]
        for module in units:
            name = spec.name
            if module not in (None, "."):
                name += "-" + module.replace("/", "__")
            nested = python if spec.name == "scip-python" else projects
            inner = [p for p in nested if module is None or p.startswith(module + "/")]
            first.append((spec, module, name, inner))

    def index(job):
        spec, module, name, inner = job
        return run_indexer(
            spec,
            root,
            directory / f"{name}.scip",
            project_name=project_name,
            timeout=timeout,
            environ=environ,
            module=module,
            dependencies_dir=packages,
            exclude_dirs=inner
            if spec.name in {"scip-typescript", "scip-python"}
            else (),
        )

    def in_parts(run):
        """The part runs of a workspace-wide run Node's heap could not
        hold, with no room for a larger heap: its files, less those of the
        indexer's nested projects, in parts (``_index_in_parts``)."""
        spec = INDEXERS[run.indexer]
        nested = [
            module
            for job_spec, module, _, _ in first
            if job_spec is spec and module is not None
        ]
        wanted = sorted(
            path
            for path, language in sources.items()
            if language in spec.languages and go_module_of(path, nested) is None
        )
        groups = {".": wanted}
        if spec.name == "scip-typescript":
            groups = {}
            for path, project in _project_directories(root, wanted).items():
                groups.setdefault(project, []).append(path)
        extras = []
        with ExitStack() as stack:
            # The passes sharing one run over the files of their parts
            # (``IndexPass.share``) share it across the projects too: each
            # project's run would build nearly the whole program again.
            for index_pass in index_passes(spec.name):
                if index_pass.share is not None:
                    stack.enter_context(index_pass.share(wanted))
            for project, chosen in sorted(groups.items()):
                extras += _index_in_parts(
                    spec,
                    root,
                    directory,
                    chosen,
                    project=project,
                    project_name=project_name,
                    timeout=timeout,
                    environ=environ,
                    dependencies_dir=packages,
                    shared_passes=True,
                )
        return extras

    def index_all(jobs):
        """An indexer's runs, then the parts of its workspace-wide run when
        that run needs them: started as soon as the indexer's own runs are
        done, beside the other indexers still running."""
        done = [index(job) for job in jobs]
        extras = [
            in_parts(run) for run in done if run.module is None and run.heap_exhausted
        ]
        return done, extras

    # Each indexer's runs one after another (they share its installed
    # packages); different indexers side by side, each mostly waiting on a
    # compiler of its own. The runs keep their order.
    by_indexer = {}
    for job in first:
        by_indexer.setdefault(job[0].name, []).append(job)
    if len(by_indexer) > 1:
        with ThreadPoolExecutor(max_workers=len(by_indexer)) as pool:
            indexed = {
                name: pool.submit(index_all, jobs) for name, jobs in by_indexer.items()
            }
            results = {name: future.result() for name, future in indexed.items()}
    else:
        results = {name: index_all(jobs) for name, jobs in by_indexer.items()}
    done = {name: iter(result[0]) for name, result in results.items()}
    runs.extend(next(done[job[0].name]) for job in first)
    parted = {name: iter(result[1]) for name, result in results.items()}
    by_language = {
        language: run
        for run in runs
        if run.module in (None, ".")
        for language in run.languages
    }
    go_runs = {run.module: run for run in runs if run.indexer == "scip-go"}
    typescript_runs = {
        run.module: run
        for run in runs
        if run.indexer == "scip-typescript" and run.module is not None
    }
    python_runs = {
        run.module: run
        for run in runs
        if run.indexer == "scip-python" and run.module is not None
    }
    # Second passes, for files the first leaves out: path -> (run, fields).
    passes = {}
    # Files an indexer crashed on in a part, left to the parser.
    crashed_in_parts = set()
    # The part run each file of a workspace-wide run indexed in parts was
    # given to (the smallest, when a part was split again).
    part_of = {}
    # A workspace-wide run Node's heap could not hold, with no room for a
    # larger heap, was indexed in parts instead (``in_parts``).
    for run in [r for r in runs if r.module is None and r.heap_exhausted]:
        for extra in next(parted[run.indexer]):
            runs.append(extra)
            crashed_in_parts.update(extra.crashed)
            for path in extra.part_files:
                part_of[path] = extra
            for path in extra.documents:
                passes[path] = (extra, {"pass": "part"})
    # Files outside every tsconfig of the workspace get a scip-typescript
    # pass of their own, so they are compiled too.
    typescript = next(
        (r for r in runs if r.indexer == "scip-typescript" and r.module is None), None
    )
    second = None
    if typescript is not None and (
        typescript.status == "indexed" or typescript.heap_exhausted
    ):
        indexed = {
            path
            for run in [typescript, *typescript_runs.values()]
            for path in run.documents
        } | set(passes)
        # A file a failed project run left out is that run's failure, not a
        # file outside every tsconfig.
        failed_projects = [
            m for m, r in typescript_runs.items() if r.status != "indexed"
        ]
        missing = sorted(
            path
            for path, language in sources.items()
            if language in typescript.languages
            and path not in indexed
            and go_module_of(path, failed_projects) is None
        )
        if missing:
            second = run_indexer(
                INDEXERS["scip-typescript"],
                root,
                directory / "scip-typescript-uncovered.scip",
                project_name=project_name,
                timeout=timeout,
                environ=environ,
                files=missing,
                dependencies_dir=packages,
            )
            runs.append(second)
            for path in second.documents:
                passes[path] = (second, {"pass": "outside_tsconfig"})
    # Packages in directories the go command's ./... skips (_examples/hello,
    # testdata) still compile when named; grpc-go imports its testdata
    # package from dozens of tests: a scip-go pass of their own names each one
    # the go command loads without errors (scip-go fails a whole run on one
    # that does not), so a broken example costs only its own files.
    ignored_pass = {}
    if go_runs:
        prepared = _prepared_go_modules(root, Path(packages), environ, timeout)
        # {module: the go.work it was joined with its siblings by}.
        workfiles = {
            module: entry.get("workfile")
            for module, entry in prepared["modules"].items()
        }
    for module, run in sorted(go_runs.items()):
        if run.status != "indexed":
            continue
        prefix = "" if module == "." else module + "/"
        candidates = sorted(
            path
            for path, language in sources.items()
            if language == "go"
            and go_module_of(path, list(go_runs)) == module
            and path not in run.documents
            and any(
                part.startswith("_") or part == "testdata"
                for part in Path(path[len(prefix) :]).parent.parts
            )
        )
        if not candidates:
            continue
        broken = go_broken_packages(
            root,
            module,
            sorted({Path(p[len(prefix) :]).parent.as_posix() for p in candidates}),
            environ,
            workfile=workfiles.get(module),
        )
        if broken is None:
            continue
        chosen = []
        for path in candidates:
            if Path(path[len(prefix) :]).parent.as_posix() in broken:
                ignored_pass[path] = "does_not_load"
            else:
                chosen.append(path)
        if not chosen:
            continue
        name = "scip-go" + ("" if module == "." else "-" + module.replace("/", "__"))
        extra = run_indexer(
            INDEXERS["scip-go"],
            root,
            directory / f"{name}-ignored-directories.scip",
            project_name=project_name,
            timeout=timeout,
            environ=environ,
            files=chosen,
            module=module,
        )
        runs.append(extra)
        for path in chosen:
            if extra.status != "indexed":
                ignored_pass[path] = extra.reason
        for path in extra.documents:
            passes[path] = (extra, {"pass": "ignored_directory"})
    # Go files that build only on another platform (command_windows.go) get a
    # scip-go pass for the first platform, in the go command's own list, that
    # compiles them.
    constrained = set()
    platforms = None
    if go_runs:
        # The go command lists packages from the same downloaded modules.
        environ = {
            **(os.environ if environ is None else environ),
            **_go_cache_environment(prepared),
        }
    for module, run in sorted(go_runs.items()):
        if run.status != "indexed":
            continue
        missing = {
            path
            for path, language in sources.items()
            if language == "go"
            and go_module_of(path, list(go_runs)) == module
            and path not in run.documents
            and path not in passes
        }
        workfile = workfiles.get(module)
        _, ignored = go_package_files(
            root, module, GO_PLATFORM, environ, workfile=workfile
        )
        constrained |= missing & ignored
        missing &= ignored
        if missing and platforms is None:
            platforms = go_platforms(environ)
        with closing(
            _files_by_platform(
                root, module, platforms if missing else (), environ, workfile
            )
        ) as listed:
            for platform, (built, _) in listed:
                if not missing:
                    break
                chosen = sorted(missing & built)
                if not chosen:
                    continue
                name = "scip-go" + (
                    "" if module == "." else "-" + module.replace("/", "__")
                )
                extra = run_indexer(
                    INDEXERS["scip-go"],
                    root,
                    directory / f"{name}-{platform.replace('/', '-')}.scip",
                    project_name=project_name,
                    timeout=timeout,
                    environ=environ,
                    files=chosen,
                    module=module,
                    platform=platform,
                    dependencies_dir=packages,
                )
                runs.append(extra)
                for path in extra.documents:
                    passes[path] = (extra, {"pass": "platform", "platform": platform})
                missing -= set(extra.documents)
    # Go files that build only with a custom tag (//go:build e2e) get a scip-go
    # pass with every tag those files name. A package whose every file needs
    # the tag is not even listed without it, so the files' own constraint
    # lines say which ones these are. A file that also excludes one of those
    # tags (authdisabled && !e2e) then gets a pass with the tags its own line
    # wants, one per such set.
    for module, run in sorted(go_runs.items()):
        if run.status != "indexed":
            continue
        tagged = {}
        for path, language in sources.items():
            if (
                language == "go"
                and go_module_of(path, list(go_runs)) == module
                and path not in run.documents
                and path not in passes
            ):
                wanted = go_build_tags(root / path)
                if wanted:
                    tagged[path] = wanted
        if not tagged:
            continue
        constrained |= set(tagged)
        prefix = "" if module == "." else module + "/"
        name = "scip-go" + ("" if module == "." else "-" + module.replace("/", "__"))
        tried = []
        tag_sets = [tuple(sorted(set().union(*tagged.values())))]
        while tag_sets and len(tried) < _GO_TAG_PASSES:
            tags = tag_sets.pop(0)
            if tags in tried or not tags:
                continue
            tried.append(tags)
            left = {p for p in tagged if p not in passes}
            built, _ = go_package_files(
                root, module, GO_PLATFORM, environ, tags, workfiles.get(module)
            )
            # scip-go fails a whole run on one package that does not load.
            broken = go_broken_packages(
                root,
                module,
                sorted({Path(p[len(prefix) :]).parent.as_posix() for p in left}),
                environ,
                tags,
                workfiles.get(module),
            )
            chosen = sorted(
                p
                for p in left & built
                if broken is not None
                and Path(p[len(prefix) :]).parent.as_posix() not in broken
            )
            if chosen:
                extra = run_indexer(
                    INDEXERS["scip-go"],
                    root,
                    directory
                    / f"{name}-build-tags{'' if len(tried) == 1 else len(tried)}.scip",
                    project_name=project_name,
                    timeout=timeout,
                    environ=environ,
                    files=chosen,
                    module=module,
                    dependencies_dir=packages,
                    tags=tags,
                )
                runs.append(extra)
                for path in extra.documents:
                    passes[path] = (extra, {"pass": "build_tags", "tags": list(tags)})
            if not tag_sets:
                tag_sets = sorted(
                    {
                        tuple(sorted(go_build_tags(root / p, wanted_only=True)))
                        for p in tagged
                        if p not in passes
                    }
                    - set(tried)
                )
    coverage = {}
    for path, language in sorted(sources.items()):
        run = by_language.get(language)
        if language == "go":
            run = go_runs.get(go_module_of(path, list(go_runs)), run)
        elif language in {"typescript", "javascript"}:
            # The innermost nested tsconfig project above the file.
            run = typescript_runs.get(go_module_of(path, list(typescript_runs)), run)
        elif language == "python":
            # The innermost nested Python project above the file.
            run = python_runs.get(go_module_of(path, list(python_runs)), run)
        if run is None:
            # A Go file under no go.mod, in a workspace with nested modules.
            coverage[path] = {
                "language": language,
                "status": "uncovered",
                "indexer": "scip-go",
                "reason": "no_go_module",
            }
            continue
        if run.status == "indexed" and path in run.documents:
            coverage[path] = {
                "language": language,
                "status": "covered",
                "indexer": run.indexer,
                # Covered, but library calls may bind nowhere: say so.
                **_dependency_warning(run, root / path),
            }
        elif path in passes:
            coverage[path] = {
                "language": language,
                "status": "covered",
                "indexer": run.indexer,
                **passes[path][1],
            }
        else:
            # A file a part left out: why that part did, not why the
            # workspace-wide run before the parts failed.
            run = part_of.get(path, run)
            reason = run.reason if run.status != "indexed" else "not_in_index"
            if (
                run.status == "indexed" and path in run.crashed
            ) or path in crashed_in_parts:
                # The indexer crashed on this file: the rest was indexed
                # without it, and the parser reads it.
                reason = "indexer_crashed"
            if path in constrained:
                # Excluded by build constraints on every platform tried, e.g.
                # //go:build ignore or a custom tag.
                reason = "build_constraints"
            coverage[path] = {
                "language": language,
                "status": "uncovered",
                "indexer": run.indexer,
                "reason": reason,
                # scip-go fails a module whose required modules are missing.
                **_dependency_warning(run),
                **(
                    {"outside_tsconfig_pass": second.reason}
                    if second is not None
                    and second.status != "indexed"
                    and language in second.languages
                    else {}
                ),
                **(
                    {"ignored_directory_pass": ignored_pass[path]}
                    if path in ignored_pass
                    else {}
                ),
            }
    return {
        "runs": [run.to_dict() for run in runs],
        "coverage": coverage,
        "uncovered": sum(1 for c in coverage.values() if c["status"] != "covered"),
    }


def _dependency_warning(run, file=None):
    if run.dependencies is not None and run.dependencies["status"] in {
        "partial",
        "failed",
    }:
        left_out = left_out_packages({"dependencies": run.dependencies})
        if left_out and file is not None and not names_module(file, left_out):
            # Everything installed but packages this file does not import.
            return {}
        return {"warning": "dependencies_unavailable"}
    return {}


def names_module(file, packages):
    """Whether the source file writes a module specifier of one of
    ``packages`` (``'pkg'``, ``"pkg/sub"``): it imports from it."""
    try:
        text = Path(file).read_bytes()
    except OSError:
        return True
    return any(
        q + p.encode("utf-8") + end in text
        for p in packages
        for q in (b"'", b'"', b"`")
        for end in (q, b"/")
    )


# Reasons a file has no index because an indexer did not do its job: the run
# must stop. Every other reason (no go.mod above the file, no platform builds
# it, the indexer ran and left it out) is a file the compilers cannot index,
# which the parser's rules cover.
TOOL_FAILURES = frozenset(
    {
        "indexer_not_installed",
        "indexer_failed",
        "indexer_timeout",
        "indexer_version_mismatch",
        "inputs_changed_during_indexing",
    }
)


def failed_files(report):
    """Files of an ``index_workspace`` report left uncovered by a failing,
    missing or wrong indexer, with the reason."""
    return {
        path: entry["reason"]
        for path, entry in report["coverage"].items()
        if entry["status"] != "covered" and entry["reason"] in TOOL_FAILURES
    }


def required_indexes(
    workspace, directory, languages, repository_id, selected=None, *, timeout=None
):
    """Run the pinned indexers the languages need and return the
    ``index_workspace`` report, cut to ``selected`` files when given, with
    the ingested indexes. A file left without an index by a missing,
    failing or wrong-version indexer raises ``ValueError`` naming it."""
    languages = tuple(sorted(set(languages) & set(LANGUAGE_INDEXERS)))
    if not languages:
        return None, []
    report = index_workspace(workspace, directory, languages=languages, timeout=timeout)
    if selected is not None:
        report["coverage"] = {
            path: entry
            for path, entry in report["coverage"].items()
            if path in selected
        }
    failed = failed_files(report)
    if failed:
        raise ValueError(
            f"{len(failed)} files have no SCIP index because an indexer is "
            "missing or failed (deepthought indexers lists them)"
            + _timeout_hint(report)
            + _failure_summary(report)
            + ": "
            + ", ".join(f"{path} ({reason})" for path, reason in sorted(failed.items()))
        )
    return report, ingest_indexed(report, repository_id, workspace)


def ingest_indexed(report, repository_id, workspace=None):
    """The indexes an ``index_workspace`` report produced, ingested and each
    paired with its receipt digest: the ``scip_indexes`` TreeSitterTool binds
    call sites with.

    These indexes were written by this engine and are bound to their receipts,
    so their size is not capped the way an index from elsewhere is: scip-python
    writes over 100 MB for a large monorepo. With ``workspace``, each index is
    first checked against its receipt."""
    from .ingest import ingest_scip

    sources = []
    for run in report["runs"]:
        if run["status"] != "indexed":
            continue
        if workspace is not None:
            validate_receipt(workspace, run["index"])
        ingested = ingest_scip(
            run["index"],
            repository_id=repository_id,
            default_position_encoding=run["position_encoding"],
            max_index_bytes=max(1, Path(run["index"]).stat().st_size),
        )
        if ingested.status == "failed":
            # An index the engine wrote that cannot be read is a tool
            # failure, never an empty index.
            raise ValueError(
                f"{run['indexer']} index {Path(run['index']).name} could not be "
                "read: "
                + "; ".join(f"{d.code}: {d.message}" for d in ingested.diagnostics)
            )
        missing = missing_dependencies(run)
        if missing is not None:
            ingested = with_diagnostic(ingested, missing)
        for name in left_out_packages(run):
            ingested = with_diagnostic(ingested, Diagnostic(DEPENDENCY_LEFT_OUT, name))
        library_env = _receipt_library_env(run["index"])
        if library_env:
            ingested = dataclasses.replace(ingested, library_env=library_env)
        put = _receipt_put_methods(run["index"])
        if put is not None:
            ingested = dataclasses.replace(ingested, put_methods=put)
        sources.append((ingested, run.get("stamp_sha256") or run["receipt_sha256"]))
    return unify_workspace_versions(sources)


def _package_of(native):
    """``(scheme, manager, name)`` and the version of a global SCIP symbol,
    else None (a local symbol, or a malformed one)."""
    parts = native.split(" ", 4)
    if len(parts) != 5 or parts[0] == "local":
        return None
    return (parts[0], parts[1], parts[2]), parts[3]


def unify_workspace_versions(sources):
    """``sources`` (pairs of an ingested index and its receipt digest) with
    every symbol of a package the workspace itself defines given the
    version the workspace's index gives it.

    A package's symbols carry its version, and the indexes see one package
    under different versions: the version a requirer pins (a Go module
    another module requires at a release, an npm workspace package installed
    from the registry), the version a ``go.work`` gives (``.``) and the fixed
    version the engine indexes the package itself under. The code is the
    workspace's either way, so a reference from one project into another
    binds to the declaration the workspace holds. A package two indexes
    define under different versions is left as it is."""
    versions = {}
    for ingested, _ in sources:
        for definition in ingested.definitions:
            found = _package_of(definition.native_id or "")
            if found is not None:
                versions.setdefault(found[0], set()).add(found[1])
    own = {key: next(iter(found)) for key, found in versions.items() if len(found) == 1}
    if not own:
        return sources

    memo = {}

    def unified(native):
        # One string per symbol, as ingest_scip keeps them.
        if native in memo:
            return memo[native]
        found = _package_of(native)
        if found is None or found[0] not in own or found[1] == own[found[0]]:
            result = native
        else:
            result = " ".join((*found[0], own[found[0]], native.split(" ", 4)[4]))
        memo[native] = result
        return result

    result = []
    for ingested, receipt in sources:
        references = tuple(
            r
            if (n := unified(r.native_id)) == r.native_id
            else dataclasses.replace(r, native_id=n)
            for r in ingested.references
        )
        definitions = []
        for d in ingested.definitions:
            native = unified(d.native_id) if d.native_id else d.native_id
            implements = (
                tuple(unified(i) for i in d.implements)
                if d.implements
                else d.implements
            )
            if native != d.native_id or implements != d.implements:
                d = dataclasses.replace(d, native_id=native, implements=implements)
            definitions.append(d)
        changed = any(
            a is not b for a, b in zip(references, ingested.references)
        ) or any(a is not b for a, b in zip(definitions, ingested.definitions))
        if changed:
            ingested = dataclasses.replace(
                ingested, references=references, definitions=tuple(definitions)
            )
        result.append((ingested, receipt))
    return result


# The code of the diagnostic an ingested index carries when its indexer ran
# without some of the project's dependencies: a reference into one of them
# has no symbol, so the call binds nowhere (``scip_calls``).
DEPENDENCIES_UNAVAILABLE = "dependencies_unavailable"


def _receipt_put_methods(index):
    """The method symbols an index's receipt keeps as putting their
    argument into the object they are called on, or None when it kept
    none (another indexer, or made before they were read)."""
    try:
        receipt = json.loads(Path(str(index) + ".sources.json").read_text())
        found = receipt["producer"].get("put_methods")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None if found is None else frozenset(found)


def _receipt_library_env(index):
    """The installed packages' environment reads an index's receipt keeps:
    {(manager, package, descriptors): ((variable, where, how), ...)}."""
    try:
        receipt = json.loads(Path(str(index) + ".sources.json").read_text())
        found = receipt["producer"].get("library_env") or {}
        manager = LIBRARY_ENV_INDEXERS.get(receipt["producer"]["name"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if manager is None:
        return None
    return {
        (manager, package, descriptors): tuple(tuple(read) for read in reads)
        for package, symbols in found.items()
        for descriptors, reads in symbols.items()
    }


def with_diagnostic(ingested, diagnostic):
    """``ingested`` with ``diagnostic`` added: an index read in full but made
    without everything it needed is partial."""
    return dataclasses.replace(
        ingested,
        status="partial" if ingested.status == "succeeded" else ingested.status,
        diagnostics=(*ingested.diagnostics, diagnostic),
    )


# The code of a diagnostic naming one package an install left out (its host
# refused it) while everything else installed: only calls in files that
# import it went untyped for want of dependencies (``scip_calls``).
DEPENDENCY_LEFT_OUT = "dependency_left_out"


def left_out_packages(run):
    """The packages the run's install left out, when they are all it is
    missing: every directory installed, with its declarations. Empty when
    anything else is missing, so the whole run counts as without its
    dependencies."""
    dependencies = run.get("dependencies") or {}
    if dependencies.get("status") != "partial" or dependencies.get("failed"):
        return ()
    installs = dependencies.get("installs") or ()
    if any(
        i.get("status") != "installed"
        or (i.get("types") or {}).get("status") == "failed"
        for i in installs
    ):
        return ()
    return tuple(
        sorted(
            {
                d["name"]
                for d in dependencies.get("unreachable_dependencies") or ()
                # A registry release stood in: the package is installed.
                if not d.get("substitute")
            }
        )
    )


def missing_dependencies(run):
    """A Diagnostic naming what the run's indexer could not load, or None."""
    from deepthought.core.models import Diagnostic

    dependencies = run.get("dependencies") or {}
    if dependencies.get("status") not in {"partial", "failed"}:
        return None
    where = f" ({run['module']})" if run.get("module") not in (None, ".") else ""
    failed = dependencies.get("failed") or []
    detail = (dependencies.get("detail") or "").strip().splitlines()
    reason = dependencies.get("reason")
    return Diagnostic(
        DEPENDENCIES_UNAVAILABLE,
        f"{run['indexer']}{where}: dependencies {dependencies['status']}"
        + (": " + ", ".join(failed[:5]) if failed else "")
        + (f" ({len(failed) - 5} more)" if len(failed) > 5 else "")
        + (": " + reason[:300] if reason and not failed else "")
        + (": " + detail[-1][:300] if detail and not failed and not reason else "")
        + "; calls into them bind nowhere",
    )


def _timeout_hint(report):
    """What to do about runs that ran out of time, named with their limit."""
    late = [
        f"{run['indexer']}" + (f" ({run['module']})" if run.get("module") else "")
        for run in report["runs"]
        if run.get("reason") == "indexer_timeout"
    ]
    if not late:
        return ""
    details = {
        run["detail"]
        for run in report["runs"]
        if run.get("reason") == "indexer_timeout" and run.get("detail")
    }
    return (
        "; timed out: "
        + ", ".join(late)
        + (" (" + "; ".join(sorted(details)) + ")" if details else "")
    )


def _failure_summary(report):
    """Each run that did not index, with its reason and detail, so the error
    alone says what went wrong."""
    failed = []
    for run in report["runs"]:
        if run.get("status") in {"indexed", "skipped"}:
            continue
        reason = run.get("reason") or run.get("status")
        if reason == "indexer_timeout":
            continue
        # The end of an indexer's output says why it stopped.
        detail = str(run.get("detail") or "").strip().replace("\n", " ")
        if len(detail) > 600:
            detail = "..." + detail[-600:]
        failed.append(
            f"{run['indexer']}"
            + (f" ({run['module']})" if run.get("module") else "")
            + f": {reason}"
            + (f" ({detail})" if detail else "")
        )
    return "; failed: " + "; ".join(failed) if failed else ""


class IndexerFailure(ValueError):
    """An indexer was missing, failed or wrong: the analysis must not go on.
    ``report`` is the ``index_workspace`` report, cut to the analyzed files."""

    def __init__(self, report, failed):
        super().__init__(
            f"{len(failed)} source files have no SCIP index because an indexer "
            "is missing or failed; install the pinned indexers "
            "(deepthought indexers lists them)"
            + _timeout_hint(report)
            + _failure_summary(report)
        )
        self.report = report
        self.failed = failed


def index_for_analysis(
    workspace,
    output_directory,
    *,
    repository_id,
    languages=None,
    include=None,
    exclude=None,
    environ=None,
    timeout=None,
    packages_directory=None,
):
    """Run the pinned indexers for one analysis and ingest what they wrote.

    Returns the ``index_workspace`` report over the files the analysis reads
    (``include``/``exclude`` glob patterns), and the ingested indexes
    paired with their receipt digests; ``(None, [])`` when no requested
    language has an indexer. Raises ``IndexerFailure`` when an indexer is
    missing, failed or wrong. A file no compiler can index keeps an
    uncovered entry with its reason and the parser's call rules."""

    requested = LANGUAGE_INDEXERS if languages is None else languages
    chosen = tuple(sorted(set(requested) & set(LANGUAGE_INDEXERS)))
    if not chosen:
        return None, []
    report = index_workspace(
        workspace,
        output_directory,
        languages=chosen,
        environ=environ,
        timeout=timeout,
        packages_directory=packages_directory,
        include=include,
        exclude=exclude,
    )
    # A Go call graph started early runs in the room this process leaves
    # it: it finishes before the ingest below grows the process.
    wait_early(workspace)
    failed = failed_files(report)
    if failed:
        raise IndexerFailure(report, failed)
    return report, ingest_indexed(report, repository_id, workspace)


def requirements(environ=None):
    """Each pinned indexer, its version and whether it is installed here."""
    return [
        {
            "indexer": spec.name,
            "version": spec.version,
            "languages": list(spec.languages),
            "installed": (
                str(path) if (path := locate(spec, environ, install=False)) else None
            ),
            "override": spec.environment_variable,
        }
        for spec in INDEXERS.values()
    ]


_STAND_IN_STEPS = (
    _write_placeholder_configs,
    _inferred_import_aliases,
    _projects_extending,
    _declared_packages,
    _resolves,
)
