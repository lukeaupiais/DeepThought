"""Services that Compose files declare, and Kubernetes objects.

Compose projects come from ``deploy_facts``, which loads them with
compose-go, the loader of ``docker compose``: a ``compose.yaml`` (or
``docker-compose.yml``) together with its ``.override`` file, as
``docker compose`` reads a directory, and every other Compose file on its
own, as ``docker compose -f FILE`` does; ``extends``, ``include`` and
``${VARIABLE}`` interpolation from the project's ``.env`` are the loader's.
A project's services are declared by its first file; the override file
declares nothing of its own.
"""

import os
from pathlib import Path, PurePosixPath
import posixpath

from .component_dependencies import Dependency, join_directory
from .components import Component
from .deploy_facts import PLACEHOLDER

UNKNOWN = "{?}"  # how text no variable sets is written in an image


def _image(image):
    """The image as the loader interpolated it, with unknown text written
    as ``{?}``; None when its name (see image_name) is not fixed."""
    if not image:
        return None
    name = image_name(image)
    if name is None or PLACEHOLDER in name:
        return None
    return image.replace(PLACEHOLDER, UNKNOWN)


def compose_declarations(facts):
    """{Compose file: (services, depends_on declarations)} for every Compose
    file a project read as its first or override file, and {Compose file:
    message} for the files of projects the loader could not load."""
    declared, errors = {}, {}
    for project in facts.compose:
        for other in project.files[1:]:
            declared.setdefault(other, ([], []))
        services, dependencies = [], []
        for service in project.services:
            services.append(
                Component(
                    "compose_service",
                    project.file,
                    service.name,
                    context=service.context,
                    image=_image(service.image),
                )
            )
            for target in service.depends_on:
                dependencies.append(
                    Dependency(project.file, "depends_on", target, service=service.name)
                )
        declared[project.file] = (services, dependencies)
    for file, tool, message in facts.errors:
        if tool == "compose":
            errors[file] = message
    return declared, errors


def image_name(image):
    """The repository's last path segment, without tag or digest:
    ``registry:5000/team/api:1.2`` is ``api``."""
    image = image.split("@", 1)[0]
    last = image.rsplit("/", 1)[-1]
    return last.split(":", 1)[0] or None


BUILD_CONTEXT = "compose-build-context"
IMAGE_NAME = "compose-image-name"


def resolve_deployments(components):
    """(service, component, rule) for each package component a Compose
    service builds (its build context is the component's root) or, failing
    that, runs by image name (the image's last path segment equals the name of
    exactly one package component)."""
    from .components import PACKAGE_KINDS

    packages = [c for c in components if c.kind in PACKAGE_KINDS]
    by_root, by_name = {}, {}
    for component in packages:
        by_root.setdefault(component.root, []).append(component)
        if component.name:
            short = component.name.rsplit("/", 1)[-1]
            by_name.setdefault(short, []).append(component)
    found = []
    for service in components:
        if service.kind != "compose_service":
            continue
        if service.context is not None and service.context in by_root:
            for target in sorted(by_root[service.context], key=lambda c: c.manifest):
                found.append((service, target, BUILD_CONTEXT))
            continue
        if service.context is None and service.image:
            named = by_name.get(image_name(service.image), [])
            if len(named) == 1:
                found.append((service, named[0], IMAGE_NAME))
    return found


# Kubernetes kinds whose objects run pods, and where each keeps its pod
# template's metadata.
WORKLOAD_TEMPLATES = {
    "Deployment": ("spec", "template"),
    "StatefulSet": ("spec", "template"),
    "DaemonSet": ("spec", "template"),
    "ReplicaSet": ("spec", "template"),
    "Job": ("spec", "template"),
    "CronJob": ("spec", "jobTemplate", "spec", "template"),
    "Pod": (),
}
SERVICE_SELECTOR = "k8s-service-selector"
SKAFFOLD_CONTEXT = "k8s-skaffold-context"
K8S_IMAGE_NAME = "k8s-image-name"
K8S_WORKLOAD_NAME = "k8s-workload-name"


def yaml_available():
    try:
        import yaml  # noqa: F401
    except ImportError:
        return False
    return True


def _path(value, keys):
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _pairs(mapping):
    if not isinstance(mapping, dict):
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in mapping.items() if v is not None))


def _documents(text):
    import yaml

    try:
        return list(yaml.safe_load_all(text))
    except yaml.YAMLError:
        return None


def extract_kubernetes(manifest: str, content: bytes):
    """(objects, Skaffold artifacts) one YAML file declares, or None when it
    declares neither (or is not valid YAML).

    Objects are Kubernetes workloads (Deployment, StatefulSet, DaemonSet,
    ReplicaSet, Job, CronJob, Pod), named ``Kind/namespace/name`` or
    ``Kind/name``, and Services, named the same way; ``List`` items count.
    Skaffold ``Config`` documents give ``build.artifacts`` (image, context).
    """
    try:
        documents = _documents(content.decode("utf-8"))
    except UnicodeDecodeError:
        return None
    if documents is None:
        return None
    return kubernetes_objects(manifest, documents)


def kubernetes_objects(manifest: str, documents):
    """(objects, Skaffold artifacts) of parsed YAML documents, as
    extract_kubernetes reads them, or None when they declare neither. A
    rendered chart or kustomization gives its documents under its Chart.yaml
    or kustomization file."""
    directory = str(PurePosixPath(manifest).parent)
    directory = "" if directory == "." else directory
    objects, artifacts = [], []
    queue = list(documents)
    while queue:
        document = queue.pop(0)
        if not isinstance(document, dict) or not isinstance(
            document.get("apiVersion"), str
        ):
            continue
        kind = document.get("kind")
        if kind == "List" and isinstance(document.get("items"), list):
            queue[:0] = document["items"]
            continue
        if kind == "Config" and document["apiVersion"].startswith("skaffold/"):
            for artifact in _path(document, ("build", "artifacts")) or []:
                if not isinstance(artifact, dict):
                    continue
                image, context = artifact.get("image"), artifact.get("context", ".")
                if isinstance(image, str) and isinstance(context, str):
                    target = join_directory(directory, context)
                    if target is not None and "$" not in context:
                        artifacts.append((image, target))
            continue
        name = _path(document, ("metadata", "name"))
        if not isinstance(name, str) or not name or "{{" in name:
            continue  # Unnamed, or an unrendered template.
        namespace = _path(document, ("metadata", "namespace"))
        namespace = namespace if isinstance(namespace, str) and namespace else None
        label = "/".join(p for p in (kind, namespace, name) if p)
        if kind == "Service":
            selector = _pairs(_path(document, ("spec", "selector")))
            objects.append(
                Component(
                    "k8s_service",
                    manifest,
                    label,
                    namespace=namespace,
                    selector=selector,
                )
            )
        elif kind in WORKLOAD_TEMPLATES:
            template = _path(document, WORKLOAD_TEMPLATES[kind]) or {}
            if kind == "Pod":
                template = document
            containers = []
            for key in ("initContainers", "containers"):
                found = _path(template, ("spec", key))
                containers += found if isinstance(found, list) else []
            images = sorted(
                {
                    c["image"]
                    for c in containers
                    if isinstance(c, dict) and isinstance(c.get("image"), str)
                }
            )
            objects.append(
                Component(
                    "k8s_workload",
                    manifest,
                    label,
                    namespace=namespace,
                    labels=_pairs(_path(template, ("metadata", "labels"))),
                    images=tuple(images),
                )
            )
    if not objects and not artifacts:
        return None
    return objects, artifacts


def _repository(image):
    """An image reference without tag or digest."""
    image = image.split("@", 1)[0]
    head, _, tail = image.rpartition("/")
    return (head + "/" if head else "") + tail.split(":", 1)[0]


def place_workloads(components, artifacts):
    """Give each workload the build context of the Skaffold artifacts its
    images name, when they name exactly one context."""
    from dataclasses import replace

    contexts = {}
    for image, context in artifacts:
        contexts.setdefault(_repository(image), set()).add(context)
    placed = []
    for component in components:
        if component.kind == "k8s_workload":
            found = set()
            for image in component.images:
                found |= contexts.get(_repository(image), set())
            if len(found) == 1:
                component = replace(component, context=found.pop())
        placed.append(component)
    return placed


def resolve_selectors(components):
    """(Service, workload) pairs: the Service's nonempty selector is a subset
    of the workload's pod template labels, in the same namespace as written,
    declared in the same directory (one set of manifests applied together;
    alternative sets in other directories are not mixed)."""
    services = [c for c in components if c.kind == "k8s_service" and c.selector]
    workloads = [c for c in components if c.kind == "k8s_workload"]
    found = []
    for service in services:
        for workload in workloads:
            if (
                service.namespace == workload.namespace
                and PurePosixPath(service.manifest).parent
                == PurePosixPath(workload.manifest).parent
                and set(service.selector) <= set(workload.labels)
            ):
                found.append((service, workload))
    return found


def _names_image(image):
    """Whether an image reference names an image: its last path segment is
    known (a program's unknown parts are NUL characters)."""
    name = image_name(image).strip()
    return bool(name) and "\x00" not in name


def resolve_workload_deployments(components):
    """(workload, package component, rule): the package whose root is the
    workload's Skaffold context (resolved), or else, for each of the
    workload's images, the one package named like the image
    (name_matched); for a workload whose images name nothing, the one
    package named like the workload (name_matched)."""
    from .components import PACKAGE_KINDS

    packages = [c for c in components if c.kind in PACKAGE_KINDS]
    by_root, by_name = {}, {}
    for component in packages:
        by_root.setdefault(component.root, []).append(component)
        if component.name:
            by_name.setdefault(component.name.rsplit("/", 1)[-1], []).append(component)
    found = []
    for workload in components:
        if workload.kind != "k8s_workload":
            continue
        if workload.context is not None:
            for target in sorted(
                by_root.get(workload.context, []), key=lambda c: c.manifest
            ):
                found.append((workload, target, SKAFFOLD_CONTEXT))
            continue
        # Each container's image: a sidecar (a proxy, a log shipper) names
        # no package of the repository, the main container its own.
        linked = False
        for image in sorted(set(workload.images)):
            named = by_name.get(image_name(image), [])
            if len(named) == 1:
                found.append((workload, named[0], K8S_IMAGE_NAME))
                linked = True
        if not linked and not any(_names_image(i) for i in workload.images):
            # Images a program builds from parts it does not fix (Gitpod's
            # installer: repository, name and tag from its configuration)
            # name nothing; the workload's own name does.
            named = by_name.get((workload.name or "").rsplit("/", 1)[-1], [])
            if len(named) == 1:
                found.append((workload, named[0], K8S_WORKLOAD_NAME))
    return found


# Images (last path segment, see image_name) of database servers whose
# tables or collections data contracts read.
DATABASE_IMAGES = frozenset(
    {
        "cockroach",
        "libsql-server",
        "mariadb",
        "mongo",
        "mysql",
        "percona-server",
        "postgis",
        "postgres",
        "timescaledb",
    }
)


def _database_url(value):
    """(host, database) of a connection URL, or None. ``jdbc:`` is dropped
    first; the database is the first path segment ("" when there is none)."""
    from urllib.parse import urlsplit

    value = value.strip()
    if value.startswith("jdbc:"):
        value = value[len("jdbc:") :]
    if "://" not in value:
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        return None
    if not host:
        return None
    return host, parts.path.lstrip("/").split("/", 1)[0]


def compose_databases(projects):
    """(build context, database key) for each service of the Compose
    projects (deploy_facts) that builds a context here and has an environment value, as the loader interpolated
    it and with no unknown text, that is a connection URL whose host is a
    service of the same project running a database image. The key names the
    project's directory, the database service and the URL's database:
    ``compose:<dir>#<service>/<database>``."""
    found = []
    for project in projects:
        directory = str(PurePosixPath(project.file).parent)
        directory = "" if directory == "." else directory
        databases = {
            service.name
            for service in project.services
            if _image(service.image) and image_name(service.image) in DATABASE_IMAGES
        }
        for service in project.services:
            if service.context is None:
                continue
            for _, value in service.environment:
                if not isinstance(value, str) or PLACEHOLDER in value:
                    continue
                url = _database_url(value)
                if url is not None and url[0] in databases:
                    found.append(
                        (
                            service.context,
                            f"compose:{directory or '.'}#{url[0]}/{url[1]}",
                        )
                    )
    return sorted(set(found))


# The rule of a Kubernetes object read from a Go program's typed literal.
GO_KUBERNETES_LITERAL = "go-kubernetes-literal"


def go_kubernetes(root, skipped=frozenset()):
    """({manifest: [(GoObject, document)]}, diagnostics) of the Kubernetes
    objects the Go modules under ``root`` that require ``k8s.io/api`` build
    as typed literals: an installer or operator that renders the manifests
    it applies (``go_facts``, ``gofacts``'s "k8s_object" facts). Nothing of
    the module is built or run; its packages are type-checked from source.

    The objects of one module are declared under its go.mod, as a chart's
    are under its Chart.yaml. A document keeps the fields the source fixes;
    text it does not fix is PLACEHOLDER. A namespace that is not fixed is
    left out, and an object whose name is not fixed is skipped."""
    from . import go_facts
    from .indexers import go_modules

    root = Path(root)
    modules = []
    for module in go_modules(root):
        directory = "" if module == "." else module
        try:
            text = (root / directory / "go.mod").read_text("utf-8", "replace")
        except OSError:
            continue
        if any(
            verb == "require" and tokens and tokens[0].strip('"') == "k8s.io/api"
            for verb, tokens in go_facts._go_directives(text)
        ):
            modules.append(directory)
    if not modules:
        return {}, []
    nested = set(go_modules(root)) - {"."}
    files = []
    for directory in modules:
        base = root / directory
        for current, dirs, names in os.walk(base):
            relative = Path(current).relative_to(root).as_posix()
            dirs[:] = sorted(
                d
                for d in dirs
                if d not in skipped
                and not d.startswith((".", "_"))
                and d not in ("testdata", "vendor")
                and posixpath.join(relative, d).lstrip("./") not in nested
            )
            files += [
                posixpath.join(relative, n).lstrip("./") if relative != "." else n
                for n in names
                if n.endswith(".go") and not n.endswith("_test.go")
            ]
    try:
        facts = go_facts.collect(root, files, modules)
    except go_facts.GoMissing as exc:
        return {}, [("", f"Go Kubernetes objects not read: {exc}")]
    found = {}
    owner = sorted(modules, key=lambda d: (-len(d), d))
    for item in facts.objects:
        if item.file.endswith("_test.go"):
            continue
        document = _settled(item.object)
        if document is None:
            continue
        module = next((d for d in owner if not d or item.file.startswith(d + "/")), "")
        manifest = posixpath.join(module, "go.mod") if module else "go.mod"
        found.setdefault(manifest, []).append((item, document))
    diagnostics = [
        (file, f"gofacts could not type-check it completely: {error[:300]}")
        for file, error in sorted(facts.partial.items())
        if file in {i.file for items in found.values() for i, _ in items}
    ]
    return found, diagnostics


def _settled(document):
    """``document`` without an unfixed namespace, or None when its name is
    not fixed."""
    name = _path(document, ("metadata", "name"))
    if not isinstance(name, str) or not name or PLACEHOLDER in name:
        return None
    document = dict(document)
    metadata = dict(document["metadata"])
    namespace = metadata.get("namespace")
    if isinstance(namespace, str) and PLACEHOLDER in namespace:
        del metadata["namespace"]
    document["metadata"] = metadata
    return document
