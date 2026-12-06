"""Components that build manifests declare, and the files under their roots.

A component is a unit a build tool defines by a manifest file: a Python
project, an npm package, a Go module, a Cargo package or a Maven module. Its
root is the manifest's directory. Nothing is weighed or scored: a manifest
either declares a component or it does not, and a file belongs to the nearest
enclosing root of each kind.
"""

import json
import os
import re
import stat
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path, PurePosixPath

from . import deploy_facts
from .models import is_relative_file
from .repo_files import LinkOutsideRepository, open_repository_file
from .syntax import extract_go_module

# Manifest file name -> component kind.
MANIFESTS = {
    "pyproject.toml": "python_project",
    "package.json": "node_package",
    "go.mod": "go_module",
    "Cargo.toml": "cargo_package",
    "pom.xml": "maven_module",
}
# Compose files: compose.yaml, docker-compose.yml and their variants such as
# compose.override.yaml, docker-compose.prod.yml or docker-compose-kafka.yml.
COMPOSE_FILE = deploy_facts.COMPOSE_FILE
PACKAGE_KINDS = frozenset(MANIFESTS.values())
DEPLOYMENT_KINDS = frozenset({"compose_service", "k8s_workload", "k8s_service"})
COMPONENT_KINDS = PACKAGE_KINDS | DEPLOYMENT_KINDS
YAML_FILE = re.compile(r"\.ya?ml$")
# Directories the source analyzer does not enter either.
SKIPPED_DIRECTORIES = frozenset({".git", ".venv", "node_modules", "__pycache__"})
_MAVEN_NS = re.compile(r"^\{[^}]*\}")


def is_go_vendor(path):
    """Whether ``path`` is a Go module's vendor directory: one named
    ``vendor`` holding the ``modules.txt`` that ``go mod vendor`` writes. It
    holds copies of the module's dependencies, not code of the repository."""
    path = Path(path)
    return path.name == "vendor" and (path / "modules.txt").is_file()


def kept_directories(directory, dirs):
    """The subdirectories of ``directory`` a walk of the repository's own
    files enters, sorted: neither one of ``SKIPPED_DIRECTORIES`` nor a Go
    vendor directory."""
    return sorted(
        d
        for d in dirs
        if d not in SKIPPED_DIRECTORIES and not is_go_vendor(Path(directory) / d)
    )


@dataclass(frozen=True)
class Component:
    kind: str
    manifest: str
    # The declared name; None for a package.json without one, which still
    # marks a package root.
    name: str | None
    # One-based line of the declaring table or directive, when the manifest
    # format gives one.
    line: int | None = None
    # Compose services: the repository-relative build context directory
    # ("" is the root), or None when the service builds nothing here.
    context: str | None = None
    # Compose services: the image the service names, as written.
    image: str | None = None
    # Compose services: the repository-relative Dockerfile the service
    # builds with, when it is in the repository.
    dockerfile: str | None = None
    # Compose services that build nothing: (repository directory, mounted
    # directory holding it, package kind) of each package of the repository their command
    # runs from a bind mount (``deployments.mounted_runs``).
    runs: tuple = ()
    # Kubernetes objects: metadata.namespace as written (None when absent),
    # the pod template's labels (workloads) or the selector (Services), and
    # the container images (workloads), as sorted tuples.
    namespace: str | None = None
    labels: tuple = ()
    selector: tuple = ()
    images: tuple = ()
    # Compose services: the profiles the service is declared in, sorted
    # (none: it runs in every profile).
    profiles: tuple = ()

    def __post_init__(self):
        if self.kind not in COMPONENT_KINDS:
            raise ValueError("Unsupported component kind")
        if not is_relative_file(self.manifest):
            raise ValueError("Manifest path must be canonical and relative")
        file_name = PurePosixPath(self.manifest).name
        if self.kind == "compose_service":
            valid = bool(COMPOSE_FILE.match(file_name))
        elif self.kind in DEPLOYMENT_KINDS:
            # A Go module's objects are declared under its go.mod
            # (deployments.go_kubernetes).
            valid = bool(YAML_FILE.search(file_name)) or file_name in (
                "Kustomization",
                "go.mod",
            )
        else:
            valid = MANIFESTS.get(file_name) == self.kind
        if not valid:
            raise ValueError("Unsupported manifest file")
        if self.kind in DEPLOYMENT_KINDS and self.name is None:
            raise ValueError("Deployment units are named")
        if self.kind not in {"compose_service", "k8s_workload"} and (
            self.context is not None
        ):
            raise ValueError("Only Compose services and workloads have a context")
        if self.kind != "compose_service" and (
            self.image is not None or self.dockerfile is not None or self.runs
        ):
            raise ValueError("Only Compose services have an image or Dockerfile")
        if self.kind not in {"k8s_workload", "k8s_service"} and (
            self.namespace,
            self.labels,
            self.selector,
            self.images,
        ) != (None, (), (), ()):
            raise ValueError("Only Kubernetes objects have labels or images")
        if (
            self.context is not None
            and self.context != ""
            and not is_relative_file(self.context)
        ):
            raise ValueError("Build contexts are canonical relative directories")
        if self.name is not None and (
            not isinstance(self.name, str) or not self.name.strip()
        ):
            raise ValueError("Component names must be nonempty strings")
        if self.line is not None and (type(self.line) is not int or self.line < 1):
            raise ValueError("Component lines are positive integers")

    @property
    def root(self) -> str | None:
        """The directory whose files belong to the component, repository-
        relative ("" is the root): a package's manifest directory, a Compose
        service's build context, a workload's Skaffold artifact context, or
        None for a unit that builds nothing here."""
        if self.kind in DEPLOYMENT_KINDS:
            return self.context
        parent = PurePosixPath(self.manifest).parent.as_posix()
        return "" if parent == "." else parent


def _toml(text):
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        try:
            import tomli as tomllib
        except ImportError:
            raise ImportError("Provision tomli to read TOML manifests") from None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None


def _header_line(text, table):
    pattern = re.compile(
        r"^\s*\[\s*" + re.escape(table).replace(r"\.", r"\s*\.\s*") + r"\s*\]"
    )
    for row, line in enumerate(text.split("\n")):
        if pattern.match(line):
            return row + 1
    return None


def extract_components(manifest: str, content: bytes) -> list[Component] | None:
    """The components one manifest declares; None when it cannot be read.

    - ``pyproject.toml``: ``[project] name``, else ``[tool.poetry] name``; a
      file with neither (tool configuration only) declares nothing.
    - ``package.json``: a JSON object; every one marks a package root, named
      by its ``name`` string when it has one.
    - ``go.mod``: the ``module`` directive's path.
    - ``Cargo.toml``: ``[package] name``; a virtual workspace declares nothing.
    - ``pom.xml``: the project's own ``artifactId``.

    Compose files are loaded per project, not per file (see scan_components).
    """
    kind = MANIFESTS.get(PurePosixPath(manifest).name)
    if kind is None:
        raise ValueError("Unsupported manifest file")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if kind == "go_module":
        clauses = extract_go_module(content, "components", manifest)
        if not clauses:
            return None
        return [Component(kind, manifest, clauses[0].name, clauses[0].line)]
    if kind == "node_package":
        try:
            data = json.loads(text)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        name = data.get("name")
        name = name if isinstance(name, str) and name.strip() else None
        return [Component(kind, manifest, name)]
    if kind == "maven_module":
        try:
            project = ElementTree.fromstring(content)
        except ElementTree.ParseError:
            return None
        if _MAVEN_NS.sub("", project.tag) != "project":
            return None
        for child in project:
            if _MAVEN_NS.sub("", child.tag) == "artifactId":
                name = (child.text or "").strip()
                return [Component(kind, manifest, name)] if name else None
        return None
    data = _toml(text)
    if data is None:
        return None
    if kind == "cargo_package":
        package = data.get("package")
        if not isinstance(package, dict):
            return []
        name = package.get("name")
        if not isinstance(name, str) or not name.strip():
            return None
        return [Component(kind, manifest, name, _header_line(text, "package"))]
    for table, value in (
        ("project", data.get("project")),
        ("tool.poetry", data.get("tool", {}).get("poetry")),
    ):
        if isinstance(value, dict):
            name = value.get("name")
            if isinstance(name, str) and name.strip():
                return [Component(kind, manifest, name, _header_line(text, table))]
    return []


@dataclass(frozen=True)
class ManifestScan:
    components: tuple[Component, ...]
    # (path, sha256) of each manifest read, in path order.
    manifests: tuple[tuple[str, str], ...]
    # (path, message) for each manifest that could not be read.
    diagnostics: tuple[tuple[str, str], ...]
    # Dependencies the manifests declare, as written.
    dependencies: tuple = ()
    # Maven module manifest -> "groupId:artifactId".
    coordinates: tuple[tuple[str, str], ...] = ()
    # (image, context) for each Skaffold build artifact.
    artifacts: tuple[tuple[str, str], ...] = ()
    # Whether other YAML files were read for Kubernetes objects (PyYAML).
    kubernetes: bool = True
    # Environment variables the deployment units set
    # (environment.EnvSetting), and the services their values name
    # (environment.ServiceReference).
    settings: tuple = ()
    references: tuple = ()
    # Values of the configuration files the deployment units mount
    # (environment.ConfigSetting).
    configs: tuple = ()
    # Charts rendered as `helm lint` renders them: they fail a required
    # value (an image tag) without their user's values, which stay empty.
    lint_rendered: tuple = ()


def scan_components(
    root: str | Path,
    *,
    include: tuple[str, ...] = ("*",),
    exclude: tuple[str, ...] = (),
    max_file_bytes: int = 2_000_000,
) -> ManifestScan:
    """Read every manifest under ``root`` that the patterns select."""
    root = Path(root).resolve(strict=True)
    from .component_dependencies import extract_dependencies, maven_coordinates

    from . import deployments

    components, manifests, diagnostics = [], [], []
    dependencies, coordinates, artifacts = [], [], []
    lint_rendered = []
    plain_manifests = []
    kubernetes = deployments.yaml_available()
    # Compose projects, charts and kustomizations as their tools render them.
    facts = deploy_facts.collect(root, skipped=SKIPPED_DIRECTORIES)
    compose, compose_errors = deployments.compose_declarations(facts, root)
    rendered = {r.source: r for r in facts.renderings}
    unrendered = {
        (tool, directory): message
        for directory, tool, message in facts.errors
        if tool in ("helm", "kustomize")
    }

    def directory_error(exc):
        diagnostics.append(("", "Could not enumerate a selected directory"))

    for directory, dirs, names, directory_fd in os.fwalk(
        root, follow_symlinks=False, onerror=directory_error
    ):
        dirs[:] = kept_directories(directory, dirs)
        for name in sorted(names):
            other_yaml = (
                kubernetes
                and name not in MANIFESTS
                and not COMPOSE_FILE.match(name)
                and (YAML_FILE.search(name) or name == "Kustomization")
            )
            if name not in MANIFESTS and not COMPOSE_FILE.match(name):
                if not other_yaml:
                    continue
            relative = (Path(directory) / name).relative_to(root).as_posix()
            if not any(fnmatchcase(relative, p) for p in include) or any(
                fnmatchcase(relative, p) for p in exclude
            ):
                continue
            if not is_relative_file(relative):
                diagnostics.append((relative, "Manifest path is not portable"))
                continue
            try:
                fd = open_repository_file(
                    root, relative, name=name, directory_fd=directory_fd
                )
                with os.fdopen(fd, "rb") as source:
                    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                        raise OSError("Manifest must be a regular file")
                    content = source.read(max_file_bytes + 1)
            except LinkOutsideRepository:
                # Not this repository's manifest.
                continue
            except OSError:
                diagnostics.append((relative, "Manifest could not be read"))
                continue
            if other_yaml:
                # A chart's Chart.yaml and a kustomization file give the
                # objects their tool renders; the other files those tools
                # read are not manifests of their own. Any other YAML file
                # may hold Kubernetes objects or a Skaffold config; one that
                # does not, or does not parse, is not a manifest.
                directory_of = PurePosixPath(relative).parent.as_posix()
                directory_of = "" if directory_of == "." else directory_of
                tool = (
                    "helm"
                    if name == "Chart.yaml"
                    else "kustomize"
                    if name in deploy_facts.KUSTOMIZATION_FILES
                    else None
                )
                if relative in rendered:
                    found = deployments.kubernetes_objects(
                        relative, list(rendered[relative].documents)
                    )
                    manifests.append((relative, sha256(content).hexdigest()))
                    if rendered[relative].values_file:
                        # It requires values of its user (fail "'mode'
                        # must be set"): rendered as its chart tests are.
                        diagnostics.append(
                            (
                                relative,
                                "helm rendered it with its chart-testing values "
                                + rendered[relative].values_file,
                            )
                        )
                    if rendered[relative].lint_mode:
                        lint_rendered.append(relative)
                    if found is not None:
                        components.extend(found[0])
                        artifacts.extend(found[1])
                    continue
                if (tool, directory_of) in unrendered:
                    manifests.append((relative, sha256(content).hexdigest()))
                    diagnostics.append(
                        (
                            relative,
                            f"{tool} could not render it: "
                            + unrendered[(tool, directory_of)][:500],
                        )
                    )
                    continue
                if facts.tool_input(relative):
                    continue
                if len(content) > max_file_bytes:
                    continue
                found = deployments.extract_kubernetes(relative, content)
                if found is None:
                    continue
                manifests.append((relative, sha256(content).hexdigest()))
                plain_manifests.append(relative)
                objects, built = found
                components.extend(objects)
                artifacts.extend(built)
                continue
            if len(content) > max_file_bytes:
                diagnostics.append((relative, "Manifest exceeds max_file_bytes"))
                continue
            manifests.append((relative, sha256(content).hexdigest()))
            if COMPOSE_FILE.match(name):
                if relative in compose:
                    services, depends_on = compose[relative]
                    components.extend(services)
                    dependencies.extend(depends_on)
                elif relative in compose_errors:
                    diagnostics.append(
                        (
                            relative,
                            "Compose could not load it: "
                            + compose_errors[relative][:500],
                        )
                    )
                elif _declares_no_services(content):
                    # An empty overlay (comments only, or no services): a
                    # valid Compose file with nothing to run.
                    pass
                else:
                    diagnostics.append(
                        (relative, "Manifest is not valid or declares no name")
                    )
                continue
            try:
                declared = extract_components(relative, content)
            except ImportError as exc:  # tomli on Python 3.10, or PyYAML
                diagnostics.append((relative, str(exc)))
                continue
            if declared is None:
                diagnostics.append(
                    (relative, "Manifest is not valid or declares no name")
                )
                continue
            components.extend(declared)
            dependencies.extend(extract_dependencies(relative, content))
            if name == "pom.xml" and declared:
                group, artifact = maven_coordinates(ElementTree.fromstring(content))
                if group and artifact:
                    coordinates.append((relative, group + ":" + artifact))
    # Objects a Go installer or operator of the repository builds.
    go_objects = {}
    if kubernetes:
        go_objects, go_diagnostics = deployments.go_kubernetes(
            root, SKIPPED_DIRECTORIES
        )
        go_objects = {
            manifest: items
            for manifest, items in go_objects.items()
            if any(fnmatchcase(manifest, p) for p in include)
            and not any(fnmatchcase(manifest, p) for p in exclude)
        }
        diagnostics.extend(go_diagnostics)
        for manifest, items in sorted(go_objects.items()):
            found = deployments.kubernetes_objects(
                manifest, [document for _, document in items]
            )
            if found is None:
                continue
            if manifest not in dict(manifests):  # read above as a go_module's
                content = (root / manifest).read_bytes()
                manifests.append((manifest, sha256(content).hexdigest()))
            components.extend(found[0])
            artifacts.extend(found[1])
    components = deployments.place_workloads(components, artifacts)
    settings, references, configs = (), (), ()
    if kubernetes:
        from . import environment

        # Only the units of the selected manifests.
        units = {(c.kind, c.manifest, c.name) for c in components}
        settings = tuple(
            s
            for s in (
                *environment.repository_settings(root, facts, plain_manifests),
                *environment.go_settings(go_objects),
            )
            if s.unit in units
        )
        services = [
            (
                c.kind,
                c.manifest,
                c.name,
                c.namespace,
                c.name.rsplit("/", 1)[-1] if c.kind == "k8s_service" else c.name,
            )
            for c in components
            if c.kind in ("compose_service", "k8s_service")
        ]
        # A Service that selects the workload itself is its own address.
        own = {
            ((w.kind, w.manifest, w.name), (v.kind, v.manifest, v.name))
            for v, w in deployments.resolve_selectors(components)
        }
        configs = tuple(
            s
            for s in (
                *environment.repository_configs(root, facts, plain_manifests),
                *environment.go_configs(go_objects),
            )
            if s.unit in units
        )
        literals = tuple(
            a for a in environment.code_addresses(root, components) if a.unit in units
        )
        arguments = tuple(
            a
            for a in (
                *environment.repository_arguments(root, facts, plain_manifests),
                *environment.go_arguments(go_objects),
            )
            if a.unit in units
        )
        references = tuple(
            r
            for r in environment.service_references(
                settings + configs + arguments + literals, services
            )
            if (r.setting.unit, r.target) not in own
        )
    return ManifestScan(
        tuple(components),
        tuple(manifests),
        tuple(diagnostics),
        tuple(dependencies),
        tuple(coordinates),
        tuple(sorted(set(artifacts))),
        kubernetes,
        settings,
        references,
        configs,
        tuple(lint_rendered),
    )


def enclosing_components(path: str, components) -> list[Component]:
    """For each kind, the components whose root is nearest above ``path``.

    A file belongs to the nearest enclosing root of each kind, as Go, Cargo,
    npm, Maven and Python build front ends look up the manifest of the
    directory a file is in. Results are ordered by kind.
    """
    nearest = {}
    for component in components:
        root = component.root
        if root is None or (root and not path.startswith(root + "/")):
            continue
        depth = len(root.split("/")) if root else 0
        best = nearest.get(component.kind)
        if best is None or depth > best[0]:
            nearest[component.kind] = (depth, [component])
        elif depth == best[0]:
            best[1].append(component)
    return [
        component
        for kind in sorted(nearest)
        for component in sorted(nearest[kind][1], key=lambda c: c.manifest)
    ]


def _declares_no_services(content):
    """Whether a Compose file is valid YAML that declares no services: an
    empty document (comments only, an extension point loaded last) or a
    mapping without services (networks, volumes or ``include`` alone)."""
    try:
        import yaml

        documents = list(yaml.safe_load_all(content))
    except Exception:
        return False
    return all(
        document is None
        or (isinstance(document, dict) and not document.get("services"))
        for document in documents
    )
