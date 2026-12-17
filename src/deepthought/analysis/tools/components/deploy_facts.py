"""Compose projects and Kubernetes objects as the deployment tools render them.

``deployfacts/main.go`` is built with the Go toolchain against pinned
releases of the tools that define these formats and renders the repository's
deployment descriptions with them:

- Compose files with compose-go, the loader of ``docker compose``: the
  default file compose-go discovers in a directory (``compose.yaml``,
  ``compose.yml``, ``docker-compose.yml``, ``docker-compose.yaml``) together
  with the override file it discovers there, as ``docker compose`` reads a
  directory, and every other Compose file on its own, as
  ``docker compose -f FILE`` does;
  ``extends``, ``include``, profiles and ``${VARIABLE}`` interpolation are
  the loader's. Variables come from the project's ``.env`` file (and
  ``PWD`` is the project directory, where ``docker compose`` runs); the
  process environment is never read, and a variable nothing sets is
  ``PLACEHOLDER``.
- Helm charts with Helm's own install action in client-only dry-run mode,
  which is what ``helm template`` runs: default values, release name
  ``release-name``, no cluster. A chart under another chart's ``charts/``
  is rendered as part of it. Dependencies are added as ``helm dependency
  build`` adds them: ``file://`` directories inside the repository, and
  charts from chart repositories (http, https, oci) at the version
  ``Chart.lock`` pins, downloaded once into the cache directory. Each
  rendered field is traced to the ``values.yaml`` defaults whose text it
  holds (``deployfacts/provenance.go``: Helm renders the chart again with
  values marked, and a document that renders as before shows where each
  marked value went).
- Kustomizations with kustomize's krusty, which is what ``kustomize build``
  runs: no plugins, no Helm inflation, loading restricted to the
  kustomization's tree. A ``Component`` is only rendered by the
  kustomizations that use it.

The tools are required. The helper is built once per source and toolchain
into the cache directory; the first build downloads the pinned modules from
the Go module proxy. Without a Go toolchain ``DeployToolsMissing`` is raised.
Nothing of the repository is built, pulled or run.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
from importlib import resources
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess

from deepthought.common import scratch as scratch_directories
from deepthought.common.cache import cache_directory

PLACEHOLDER = "\x00"  # text a variable nothing sets would have held
# The helper's placeholder: compose-go reads NUL as the end of a volume spec.
_HELPER_PLACEHOLDER = "\ue000"

# compose.yaml, docker-compose.yml and variants such as docker-compose-kafka.yml
# or compose.override.yaml.
COMPOSE_FILE = re.compile(r"^(?:docker-)?compose(?:[.-][A-Za-z0-9_.-]+)?\.ya?ml$")
KUSTOMIZATION_FILES = ("kustomization.yaml", "kustomization.yml", "Kustomization")
_SKIPPED = frozenset({"node_modules", "target", "build", "vendor"})
_SOURCES = ("main.go", "charts.go", "provenance.go", "go.mod", "go.sum")


class DeployToolsMissing(RuntimeError):
    """The Go toolchain, which builds the deployment tools, is not installed."""


class DeployModulesUnavailable(DeployToolsMissing):
    """The pinned Compose, Helm and kustomize modules are neither in the Go
    module cache nor downloadable (no network on a first build)."""


@dataclass(frozen=True)
class ComposeService:
    name: str
    image: str | None
    context: str | None  # repository-relative build context ("" is the root)
    dockerfile: str | None  # repository-relative
    depends_on: tuple
    environment: tuple  # (name, value or None); values may hold PLACEHOLDER
    # (source, target): a bind's source, relative when inside the
    # repository; None for a volume that is not a bind mount.
    volumes: tuple
    profiles: tuple
    # What the container runs, as Compose gives it, and its working
    # directory inside the container.
    entrypoint: tuple = ()
    command: tuple = ()
    working_dir: str | None = None


@dataclass(frozen=True)
class ComposeProject:
    file: str  # the first Compose file, repository-relative
    files: tuple  # every file the project read
    services: tuple
    missing: tuple  # variables nothing set
    unread_env_files: bool = False


@dataclass(frozen=True)
class ValueRef:
    """A default in a chart's values.yaml: its file, line and dotted key."""

    file: str
    line: int
    key: str


@dataclass(frozen=True)
class FieldOrigin:
    """The values.yaml defaults whose text a rendered field holds."""

    path: tuple  # keys and list indices from the document's root
    values: tuple  # ValueRef, outermost first
    key: bool = False  # the field is a mapping key at path
    partial: bool = False  # the field also holds text of no value
    # Found as a sibling of a traced list item (provenance.go siblings),
    # not by a marked render.
    sibling: bool = False


@dataclass(frozen=True)
class Rendering:
    source: str  # the Chart.yaml or kustomization file, repository-relative
    tool: str  # "helm" or "kustomize"
    documents: tuple  # the rendered YAML documents (parsed)
    # Helm: the template each document came from (repository-relative when
    # the chart is inside the repository, as Helm wrote it otherwise),
    # aligned with documents, and the origins of their fields:
    # {document index: (FieldOrigin, ...)}.
    templates: tuple = ()
    origins: dict = field(default_factory=dict, compare=False, hash=False)
    # Documents whose fields the search could not settle.
    unsettled: tuple = ()
    # Helm: the chart-testing values file (ci/*-values.yaml) the chart was
    # rendered with, when it does not render with its own values.
    values_file: str = ""
    # Helm: rendered as `helm lint` renders it, since the chart fails a
    # required value without its user's values; those values are empty.
    lint_mode: bool = False
    # Kustomize: files missing from the checkout (its user creates them,
    # as generators' environment files) that it was rendered with read as
    # empty, and whether its replacements were left out because the
    # values they copy were in those files.
    stand_ins: tuple = ()
    dropped_replacements: bool = False

    def origin(self, index, path, key=False):
        """The FieldOrigin of a field, or None."""
        for found in self.origins.get(index, ()):
            if found.path == tuple(path) and found.key == key:
                return found
        return None


@dataclass
class DeployFacts:
    compose: list = field(default_factory=list)
    renderings: list = field(default_factory=list)
    # (description, tool, message) of descriptions a tool could not render.
    errors: list = field(default_factory=list)
    charts: set = field(default_factory=set)  # chart directories
    kustomizations: set = field(default_factory=set)  # kustomization directories
    # Files kustomize read to render a kustomization, repository-relative.
    inputs: set = field(default_factory=set)
    # Directories of kustomizations kustomize could not render.
    unrendered: set = field(default_factory=set)

    def tool_input(self, file):
        """Whether a YAML file is a chart's or a kustomization's input (read
        by the tool, not as a manifest of its own): any file of a chart's
        tree, a file kustomize read for a kustomization, or a file next to
        a kustomization kustomize could not render. A manifest next to a
        kustomization that does not list it is deployed on its own."""
        if file in self.inputs:
            return True
        directory = str(PurePosixPath(file).parent)
        directory = "" if directory == "." else directory
        if directory in self.unrendered:
            return True
        parts = PurePosixPath(file).parts[:-1]
        return any(
            "/".join(parts[:end]) in self.charts for end in range(len(parts) + 1)
        )


def _go():
    found = os.environ.get("DEEPTHOUGHT_GO") or shutil.which("go")
    if not found:
        raise DeployToolsMissing(
            "the Go toolchain is required to build the Compose, Helm and "
            "kustomize renderers"
        )
    return found


def build(timeout=1200):
    """The deployfacts binary for this source and toolchain, built into the
    cache directory when missing."""
    with _building():
        return _build(timeout)


@contextmanager
def _building():
    """One build at a time, across processes: an evaluation's tools run in
    processes of their own and each asks for the binary; a caller that
    arrives during a build waits for that binary instead of compiling it
    again."""
    directory = cache_directory()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # No advisory locks here: builds may repeat.
        yield
        return
    with open(directory / "deployfacts.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _build(timeout):
    go = _go()
    package = resources.files(__package__).joinpath("native", "deployfacts")
    sources = {name: package.joinpath(name).read_bytes() for name in _SOURCES}
    environment = dict(os.environ)
    environment.update(
        GOFLAGS="-mod=readonly", GOWORK="off", CGO_ENABLED="0", GOTELEMETRY="off"
    )
    version = subprocess.run(
        [go, "env", "GOVERSION", "GOOS", "GOARCH"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env=environment,
    ).stdout
    digest = sha256(b"\0".join(sources[n] for n in _SOURCES) + version.encode())
    binary = cache_directory() / f"deployfacts-{digest.hexdigest()[:16]}"
    if binary.is_file():
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    with scratch_directories.temporary_directory("deepthought-deployfacts-") as scratch:
        for name, content in sources.items():
            (Path(scratch) / name).write_bytes(content)
        output = Path(scratch) / "deployfacts"
        try:
            subprocess.run(
                [go, "mod", "download"],
                cwd=scratch,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                env=environment,
            )
        except subprocess.CalledProcessError as error:
            raise DeployModulesUnavailable(
                "could not download the deployment renderers' pinned modules: "
                + error.stderr[-2000:]
            ) from error
        try:
            subprocess.run(
                [go, "build", "-trimpath", "-o", str(output), "."],
                cwd=scratch,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                env=environment,
            )
        except subprocess.CalledProcessError as error:
            raise DeployToolsMissing(
                "could not build the deployment renderers: " + error.stderr[-2000:]
            ) from error
        staged = binary.with_name(binary.name + f".{os.getpid()}")
        shutil.copy2(output, staged)
        os.replace(staged, binary)
    return binary


def _walk(root, skipped=None):
    """Repository-relative (directory, file names), skipping the directories
    named in ``skipped``, or by default hidden and build directories."""
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(
            d
            for d in dirs
            if (
                d not in skipped
                if skipped is not None
                else not d.startswith(".") and d not in _SKIPPED
            )
        )
        relative = Path(directory).relative_to(root).as_posix()
        yield ("" if relative == "." else relative), sorted(names)


def _join(directory, name):
    return f"{directory}/{name}" if directory else name


def requests(root, skipped=None):
    """What to render: Compose projects, charts and kustomizations."""
    found, charts = [], set()
    for directory, names in _walk(root, skipped):
        compose = [n for n in names if COMPOSE_FILE.match(n)]
        if compose:
            # The helper splits them into projects as docker compose does.
            found.append(
                {
                    "kind": "compose",
                    "directory": directory,
                    "files": [_join(directory, f) for f in compose],
                }
            )
        if "Chart.yaml" in names:
            charts.add(directory)
        kustomization = next((n for n in KUSTOMIZATION_FILES if n in names), None)
        if (
            kustomization is not None
            and _kind_of(Path(root), _join(directory, kustomization)) != "Component"
        ):
            found.append(
                {
                    "kind": "kustomize",
                    "directory": directory,
                    "file": _join(directory, kustomization),
                }
            )
    for chart in sorted(charts):
        parts = PurePosixPath(chart).parts
        if any("/".join(parts[:end]) in charts for end in range(len(parts))):
            continue  # a subchart, rendered with its parent
        found.append({"kind": "helm", "directory": chart})
    return found


def _signature(root, skipped):
    """Sizes and modification times of the files ``requests`` would read."""
    items = []
    for directory, names in _walk(root, skipped):
        for name in names:
            if name.endswith((".yaml", ".yml", ".env", ".tpl")) or name in (
                "Kustomization",
                ".env",
            ):
                try:
                    stat = (Path(root) / directory / name).stat()
                except OSError:
                    # A committed link to a file outside the checkout (an
                    # ``.env`` pointing at one the developer keeps locally):
                    # nothing to read.
                    items.append((_join(directory, name), None, None))
                    continue
                items.append((_join(directory, name), stat.st_size, stat.st_mtime_ns))
    return tuple(items)


def collect(root, *, skipped=None, timeout=1800):
    """DeployFacts of the repository at ``root``. ``skipped`` names the
    directories not entered (by default hidden and build directories)."""
    root = Path(root).resolve()
    skipped = None if skipped is None else frozenset(skipped)
    return _collect(str(root), skipped, _signature(root, skipped), timeout)


@lru_cache(maxsize=8)
def _collect(root, skipped, signature, timeout):
    import yaml

    facts = DeployFacts()
    wanted = requests(Path(root), skipped)
    if not wanted:
        return facts
    for item in wanted:
        if item["kind"] == "helm":
            facts.charts.add(item["directory"])
        elif item["kind"] == "kustomize":
            facts.kustomizations.add(item["directory"])
    environment = dict(os.environ)
    environment["DEEPTHOUGHT_HELM_CACHE"] = str(cache_directory() / "helm")
    run = subprocess.run(
        [str(build()), root],
        env=environment,
        input="".join(
            json.dumps({k: v for k, v in item.items() if k != "file"}) + "\n"
            for item in wanted
        ),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    files = {(item["kind"], item["directory"]): item.get("file") for item in wanted}
    # Newlines only: splitlines also splits on U+0085 inside a string.
    for line in filter(str.strip, run.stdout.split("\n")):
        item = json.loads(line.replace(_HELPER_PLACEHOLDER, "\\u0000"))
        request = item.get("request") or {}
        kind, directory = request.get("kind"), request.get("directory", "")
        if item["kind"] == "error":
            if kind == "compose" and "empty compose file" in item["message"]:
                continue
            described = (request.get("files") or [directory])[0]
            facts.errors.append((described, kind, item["message"]))
            if kind == "kustomize":
                facts.unrendered.add(directory)
        elif item["kind"] == "compose":
            facts.compose.append(_project(item))
        else:
            source = (
                _join(directory, "Chart.yaml")
                if kind == "helm"
                else files[(kind, directory)]
            )
            try:
                rendering = _rendering(source, kind, item, yaml)
            except (yaml.YAMLError, ValueError) as error:
                facts.errors.append((source, kind, str(error)))
                continue
            facts.renderings.append(rendering)
            facts.inputs.update(item.get("inputs") or ())
    return facts


def _rendering(source, kind, item, yaml):
    if not item.get("documents"):
        documents = tuple(d for d in yaml.safe_load_all(item.get("manifests", "")) if d)
        return Rendering(
            source,
            kind,
            documents,
            stand_ins=tuple(item.get("missing") or ()),
            dropped_replacements=bool(item.get("dropped_replacements")),
        )
    documents, templates, index = [], [], {}
    for position, document in enumerate(item["documents"]):
        parsed = yaml.safe_load(document["manifest"])
        if parsed:
            index[position] = len(documents)
            documents.append(parsed)
            templates.append(document.get("source") or "")
    origins = {}
    for found in item.get("provenance") or ():
        if found["document"] not in index:
            continue
        origins.setdefault(index[found["document"]], []).append(
            FieldOrigin(
                tuple(found["path"]),
                tuple(
                    ValueRef(v["file"], v["line"], v["key"]) for v in found["values"]
                ),
                bool(found.get("key")),
                bool(found.get("partial")),
                bool(found.get("sibling")),
            )
        )
    return Rendering(
        source,
        kind,
        tuple(documents),
        tuple(templates),
        {k: tuple(v) for k, v in origins.items()},
        tuple(index[d] for d in item.get("unsettled") or () if d in index),
        item.get("values_file", ""),
        bool(item.get("lint_mode")),
    )


def _kind_of(root, file):
    """The kind a kustomization file declares ("" when unreadable): a
    ``Component`` is not rendered on its own."""
    if file is None:
        return ""
    try:
        import yaml

        data = yaml.safe_load((root / file).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - kustomize reports it when rendering
        return ""
    kind = data.get("kind") if isinstance(data, dict) else None
    return kind if isinstance(kind, str) else ""


def _project(item):
    services = []
    for s in item.get("services") or ():
        environment = s.get("environment") or {}
        services.append(
            ComposeService(
                s["name"],
                s.get("image") or None,
                s.get("context"),
                s.get("dockerfile"),
                tuple(s.get("depends_on") or ()),
                tuple(sorted(environment.items())),
                tuple(
                    # A bind of the repository root has the source "".
                    (
                        v.get("source", "") if v.get("type") == "bind" else None,
                        v["target"],
                    )
                    for v in s.get("volumes") or ()
                ),
                tuple(s.get("profiles") or ()),
                tuple(s.get("entrypoint") or ()),
                tuple(s.get("command") or ()),
                s.get("working_dir") or None,
            )
        )
    files = tuple(item.get("files") or item["request"]["files"])
    return ComposeProject(
        item["request"]["files"][0],
        files,
        tuple(services),
        tuple(item.get("missing") or ()),
        bool(item.get("unread_env_files")),
    )
