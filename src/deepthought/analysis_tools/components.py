"""Components AnalysisTool: build-manifest units, replacing weighted detection.

The original service detector added weighted points for Dockerfiles, exposed
ports, serialization calls and call-graph modularity, and reported a
confidence. This tool records only what manifests declare (see
deepthought.components); each edge names the rule that made it.
"""

from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path, PurePosixPath
import json
import re
import time

from .._version import __version__
from .. import component_dependencies as deps
from .. import container_images
from .. import deployments
from .. import environment
from ..components import (
    COMPONENT_KINDS,
    DEPLOYMENT_KINDS,
    PACKAGE_KINDS,
    Component,
    enclosing_components,
    scan_components,
)
from .base import AnalysisTool, ToolCapability, ToolMetadata
from .contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from .evidence import EvidenceRule, register_rule
from .registry import register_tool

CONTAINS_RULE = register_rule(
    EvidenceRule(
        "components.repository-contains-manifest",
        "resolved",
        "The repository has this manifest file at this path.",
    )
)
DECLARES_RULE = register_rule(
    EvidenceRule(
        "components.manifest-declares",
        "resolved",
        "The manifest declares the component: pyproject.toml [project] or "
        "[tool.poetry] name, a package.json object, the go.mod module "
        "directive, Cargo.toml [package], the pom.xml project artifactId, a "
        "Compose file's services entry, or a Kubernetes workload or Service "
        "object.",
    )
)
PART_OF_RULE = register_rule(
    EvidenceRule(
        "components.nearest-root",
        "resolved",
        "The file is under the component's root directory and no other "
        "component of the same kind has a root nearer to it. This is the "
        "directory containment build tools use to find a file's manifest; "
        "it does not show that the build includes the file (for example "
        "files a manifest excludes, or Python modules outside its package "
        "discovery).",
    )
)

_REQUIRES_TEXT = {
    deps.PATH["cargo_package"]: "A Cargo.toml dependency's path is the "
    "directory of this Cargo package.",
    deps.PATH["go_module"]: "A go.mod require of a module that a replace "
    "directive points at this go.mod's directory.",
    deps.PATH["node_package"]: "A package.json dependency's file: or link: "
    "path is the directory of this package.",
    deps.PATH["python_project"]: "A pyproject.toml dependency whose "
    "[tool.uv.sources] or Poetry path is the directory of this project.",
    deps.WORKSPACE["cargo_package"]: "A Cargo.toml dependency with workspace = "
    "true, whose entry in the nearest enclosing [workspace.dependencies] has "
    "a path to this package's directory.",
    deps.PATCH: "A Cargo.toml dependency names a package that a [patch] table "
    "in an enclosing manifest replaces with a path to this package's "
    "directory.",
    deps.WORKSPACE["node_package"]: "A package.json dependency using the "
    "workspace: protocol names this package, the only one in the repository "
    "with that name.",
    deps.WORKSPACE["python_project"]: "A pyproject.toml dependency with a "
    "workspace = true uv source names this project, the only one in the "
    "repository with that (normalized) name.",
}
REQUIRES_RULES = {
    rule: register_rule(EvidenceRule("components." + rule, "resolved", text))
    for rule, text in _REQUIRES_TEXT.items()
}
REQUIRES_RULES[deps.NAME] = register_rule(
    EvidenceRule(
        "components." + deps.NAME,
        "name_matched",
        "A declared dependency's name (Maven groupId:artifactId, Go module path, "
        "normalized Python name, npm or Cargo package name) equals the name of "
        "exactly one component of the same kind in the repository. The build "
        "may take that name from a registry instead, at another version.",
    )
)

REQUIRES_RULES[deps.COMPOSE_DEPENDS_ON] = register_rule(
    EvidenceRule(
        "components." + deps.COMPOSE_DEPENDS_ON,
        "resolved",
        "A Compose service's depends_on names this service of the same file.",
    )
)
DEPLOYS_RULES = {
    deployments.BUILD_CONTEXT: register_rule(
        EvidenceRule(
            "components." + deployments.BUILD_CONTEXT,
            "resolved",
            "The Compose service's build context is this component's root directory.",
        )
    ),
    deployments.IMAGE_NAME: register_rule(
        EvidenceRule(
            "components." + deployments.IMAGE_NAME,
            "name_matched",
            "The Compose service builds nothing; the last path segment of its "
            "image name, without tag or digest, equals the name (or the last "
            "/-segment of the name) of exactly one package component. The "
            "image may be built from other sources.",
        )
    ),
}

DEPLOYS_RULES[deployments.SKAFFOLD_CONTEXT] = register_rule(
    EvidenceRule(
        "components." + deployments.SKAFFOLD_CONTEXT,
        "resolved",
        "The workload's container images name Skaffold build artifacts with one "
        "build context, and that context is this component's root directory.",
    )
)
DEPLOYS_RULES[deployments.K8S_IMAGE_NAME] = register_rule(
    EvidenceRule(
        "components." + deployments.K8S_IMAGE_NAME,
        "name_matched",
        "The workload has no Skaffold context; one of its container images' "
        "last path segment, without tag or digest, equals the name (or the "
        "last /-segment of the name) of exactly one package component (a "
        "sidecar's image names none). The image may be built from other "
        "sources.",
    )
)
DEPLOYS_RULES[deployments.K8S_WORKLOAD_NAME] = register_rule(
    EvidenceRule(
        "components." + deployments.K8S_WORKLOAD_NAME,
        "name_matched",
        "The workload has no Skaffold context and its container images name "
        "nothing (a program builds them from parts it does not fix); the "
        "workload's name equals the name (or the last /-segment of the name) "
        "of exactly one package component.",
    )
)
IMAGE_SHIPS_RULE = register_rule(
    EvidenceRule(
        "components.image-ships",
        "resolved",
        "A docker package of a Leeway BUILD.yaml builds this container image "
        "and lists, among its deps, a package of this component's root "
        "directory, whose build output the image's Dockerfile copies in.",
    )
)
IMAGE_COPIES_RULE = register_rule(
    EvidenceRule(
        "components.image-copies",
        "resolved",
        "A docker package of a Leeway BUILD.yaml builds this container image "
        "from sources under this component's root directory: a srcs glob of "
        "the package, or a COPY or ADD of its Dockerfile from the build "
        "context, names that directory or one above it.",
    )
)
IMAGE_NAMED_RULE = register_rule(
    EvidenceRule(
        "components.image-named-in-code",
        "name_matched",
        "Code of this component holds a constant whose name contains Image "
        "and whose value is the container image's name (or the last segment "
        "of exactly one image's name): the program builds the reference it "
        "starts the image by from it.",
    )
)
SELECTS_RULE = register_rule(
    EvidenceRule(
        "components." + deployments.SERVICE_SELECTOR,
        "resolved",
        "The Kubernetes Service's nonempty spec.selector is a subset of the "
        "workload's pod template labels, both declare the same namespace (or "
        "neither does), and both are declared in the same directory. This is "
        "the selection Kubernetes applies when that directory's objects are "
        "applied as written; overlays or charts that change them are not "
        "rendered, and objects in other directories are not matched.",
    )
)

SETS_ENV_RULES = {
    environment.COMPOSE: register_rule(
        EvidenceRule(
            "components.env-" + environment.COMPOSE,
            "resolved",
            "The Compose service's environment, as the Compose loader "
            "interpolates it, sets the variable; name_at is its environment "
            "entry in each file of the project, value_at the entry or the "
            ".env lines of the variables it is written with.",
        )
    ),
    environment.COMPOSE_ENV_FILE: register_rule(
        EvidenceRule(
            "components.env-" + environment.COMPOSE_ENV_FILE,
            "resolved",
            "The Compose service's environment, as the Compose loader reads "
            "it, sets the variable from an env_file; name_at and value_at "
            "are its line there.",
        )
    ),
    environment.KUBERNETES: register_rule(
        EvidenceRule(
            "components.env-" + environment.KUBERNETES,
            "resolved",
            "An env item of a container of the workload sets the variable, "
            "as written in the manifest.",
        )
    ),
    environment.HELM_VALUES: register_rule(
        EvidenceRule(
            "components.env-" + environment.HELM_VALUES,
            "resolved",
            "An env item of a container of the workload, as helm template "
            "renders the chart with its default values, sets the variable; "
            "name_at and value_at are the values.yaml defaults whose text "
            "the rendered name and value hold, found by rendering the chart "
            "again with values marked (a name the chart compares, such as a "
            "merge by name, is the sibling of the traced value), else the "
            "template the object came from.",
        )
    ),
    environment.HELM_TEMPLATE: register_rule(
        EvidenceRule(
            "components.env-" + environment.HELM_TEMPLATE,
            "resolved",
            "An env item of a container of the workload, as helm template "
            "renders the chart with its default values, sets the variable; "
            "the name is no values.yaml default, so name_at is the template "
            "the object came from.",
        )
    ),
    environment.KUSTOMIZE: register_rule(
        EvidenceRule(
            "components.env-" + environment.KUSTOMIZE,
            "resolved",
            "An env item of a container of the workload, as kustomize build "
            "renders the kustomization, sets the variable; name_at and "
            "value_at are the env items of that container in the files "
            "kustomize read that declare the object by kind and name "
            "(resources and patches).",
        )
    ),
    environment.GO_KUBERNETES: register_rule(
        EvidenceRule(
            "components.env-" + environment.GO_KUBERNETES,
            "pattern_matched",
            "An env item of a container of a Kubernetes object that the "
            "repository's Go code builds as a typed literal sets the "
            "variable, as gofacts evaluates the literal from source: every "
            "item any statement adds (also one a branch adds), through the "
            "module's own functions, and through a merge it cannot follow "
            "as the elements of its arguments. name_at and value_at are the "
            "line of the literal or of the helper call that names the object.",
        )
    ),
}
CONNECTS_RULES = {
    environment.COMPOSE_DNS: register_rule(
        EvidenceRule(
            "components." + environment.COMPOSE_DNS,
            "resolved",
            "A literal environment value of the Compose service (a URL, "
            "host:port, a host, or an item of a comma-separated list of "
            "these) names as its host another service of the same Compose "
            "project, which the project's network resolves by service name.",
        )
    ),
    environment.KUBERNETES_DNS: register_rule(
        EvidenceRule(
            "components." + environment.KUBERNETES_DNS,
            "resolved",
            "A literal environment value of the workload (a URL, host:port, "
            "a host, or an item of a comma-separated list of these) names as "
            "its host a Kubernetes Service declared in the same rendering or "
            "manifest directory: its name in the workload's namespace, or "
            "name.namespace[.svc[.cluster.local]], as cluster DNS resolves "
            "them. A Service selecting the workload itself is not counted.",
        )
    ),
    environment.KUBERNETES_CONFIG_DNS: register_rule(
        EvidenceRule(
            "components." + environment.KUBERNETES_CONFIG_DNS,
            "resolved",
            "A string of a configuration file (JSON or YAML, else the whole "
            "text) that a ConfigMap carries, which a container of the "
            "workload mounts as a volume (directly or projected, with its "
            "items when they are listed), names a Kubernetes Service as for "
            "kubernetes-service-name; the ConfigMap is one of the same "
            "rendering, manifest or Go program, in the workload's namespace. "
            "In objects Go code builds, a namespace the program does not fix "
            "is the workload's own (unfixed namespaces are all left out). "
            "The property config names the ConfigMap, key and path.",
        )
    ),
}


SETS_CONFIG_RULE = register_rule(
    EvidenceRule(
        "components.config-" + environment.MOUNTED_CONFIG,
        "resolved",
        "A configuration file (JSON or YAML) that a ConfigMap carries, which "
        "a container of the workload mounts as a volume (directly or "
        "projected, with its items when they are listed), sets the key path "
        "to a scalar value; the ConfigMap is one of the same rendering, "
        "manifest or Go program, in the workload's namespace. List positions "
        "are written [] in the key. A key of three or more segments also "
        "sets the key after its first segment (property under), since a "
        "program often reads one section of the file as its own "
        "configuration. file_path and line are where the "
        "ConfigMap is declared (its template, manifest document, or the Go "
        "code that builds it).",
    )
)


# Files read as deployment configuration, as opposed to source.
_CONFIG_SUFFIXES = frozenset({".yaml", ".yml", ".json", ".env", ".tpl"})


def config_key_path(path):
    """A configuration file's key path with list positions as [] and
    template text nothing sets (a key named by a variable) as *."""
    path = re.sub(r"\x00[^.\[]*\x00|\x00|\ue000", "*", path)
    return re.sub(r"\[\d+\]", "[]", path)


def environment_name(repo_url, name):
    return f"{repo_url}::environment-variable::{name}"


def config_key_name(repo_url, path):
    """A configuration key path ("redis.address"), lowercased: the same
    key in every service's configuration file is one node."""
    return f"{repo_url}::config-key::{path.lower()}"


def _evidence(rule):
    return {"evidence_type": rule.evidence_type, "rule_id": rule.rule_id}


def component_name(repo_url, component):
    if component.kind in {"compose_service", "k8s_workload", "k8s_service"}:
        # These files declare several units.
        return (
            f"{repo_url}::{component.manifest}::{component.kind}::"
            f"{component.name}::component"
        )
    return f"{repo_url}::{component.manifest}::{component.kind}::component"


def file_name(repo_url, path):
    return f"{repo_url}::{path}::file"


def image_component_name(repo_url, manifest, name):
    return f"{repo_url}::{manifest}::container_image::{name}::component"


def _images(repo_url, root, scan, images, named, digests):
    """Container image components, the BUILD.yaml files declaring them, and
    DEPLOYS edges: image -> the package components it ships, and the
    package component whose code names an image -> that image."""
    nodes, edges = [], []
    packages = {}
    for component in scan.components:
        if component.kind in PACKAGE_KINDS and component.root is not None:
            packages.setdefault(component.root, []).append(component)
    files = {}
    by_name = {}
    for image in images:
        key = image_component_name(repo_url, image.manifest, image.name)
        by_name.setdefault(image.name, set()).add(key)
        if key in files:
            continue
        files[key] = image
        if image.manifest not in digests:
            try:
                content = (Path(root) / image.manifest).read_bytes()
            except OSError:
                content = b""
            digests[image.manifest] = sha256(content).hexdigest()
            nodes.append(
                NodeData(
                    ["File"],
                    {
                        "qualified_name": file_name(repo_url, image.manifest),
                        "repo_url": repo_url,
                        "path": image.manifest,
                        "file_path": image.manifest,
                        "name": image.manifest,
                        "file_sha256": digests[image.manifest],
                        "deployment_config": True,
                    },
                )
            )
            edges.append(
                RelationshipData(
                    "CONTAINS",
                    ["Repository"],
                    {"qualified_name": f"{repo_url}::repository", "repo_url": repo_url},
                    ["File"],
                    {
                        "qualified_name": file_name(repo_url, image.manifest),
                        "repo_url": repo_url,
                    },
                    _evidence(CONTAINS_RULE),
                )
            )
    for key, image in sorted(files.items()):
        same = [
            i for i in images if i.manifest == image.manifest and i.name == image.name
        ]
        properties = {
            "qualified_name": key,
            "repo_url": repo_url,
            "kind": "container_image",
            "manifest": image.manifest,
            "file_path": image.manifest,
            "name": image.name,
            "display_name": image.name,
            "packages": sorted({i.package for i in same}),
            "images": sorted({r for i in same for r in i.references}),
        }
        if image.line is not None:
            properties["start_line"] = min(i.line for i in same if i.line is not None)
        nodes.append(NodeData(["Component"], properties))
        edges.append(
            RelationshipData(
                "DECLARES",
                ["File"],
                {
                    "qualified_name": file_name(repo_url, image.manifest),
                    "repo_url": repo_url,
                },
                ["Component"],
                {"qualified_name": key, "repo_url": repo_url},
                _evidence(DECLARES_RULE),
            )
        )
        shipped = {}
        for directory in sorted({d for i in same for d in i.ships}):
            for component in packages.get(directory, ()):
                shipped.setdefault(component, IMAGE_SHIPS_RULE)
        for directory in sorted({d for i in same for d in i.sources}):
            for root, found in packages.items():
                if root == directory or root.startswith(directory + "/"):
                    for component in found:
                        shipped.setdefault(component, IMAGE_COPIES_RULE)
        for component, rule in sorted(
            shipped.items(), key=lambda item: component_name(repo_url, item[0])
        ):
            edges.append(
                RelationshipData(
                    "DEPLOYS",
                    ["Component"],
                    {"qualified_name": key, "repo_url": repo_url},
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, component),
                        "repo_url": repo_url,
                    },
                    _evidence(rule),
                )
            )
    owners = [c for c in scan.components if c.kind in PACKAGE_KINDS]
    seen = set()
    for name in named:
        # The package whose code it is: the nearest enclosing root.
        found = enclosing_components(name.file, owners)
        deepest = max(
            (len(c.root.split("/")) if c.root else 0 for c in found), default=0
        )
        for owner in found:
            if (len(owner.root.split("/")) if owner.root else 0) != deepest:
                continue
            for key in sorted(by_name.get(name.value, ())):
                pair = (component_name(repo_url, owner), key)
                if pair in seen:
                    continue
                seen.add(pair)
                edges.append(
                    RelationshipData(
                        "DEPLOYS",
                        ["Component"],
                        {"qualified_name": pair[0], "repo_url": repo_url},
                        ["Component"],
                        {"qualified_name": key, "repo_url": repo_url},
                        {
                            **_evidence(IMAGE_NAMED_RULE),
                            "declared_in": name.file,
                            "declared_line": name.line,
                            "constant": name.constant,
                        },
                    )
                )
    return nodes, edges


def _component_node(repo_url, component, coordinates=None):
    properties = {
        "qualified_name": component_name(repo_url, component),
        "repo_url": repo_url,
        "kind": component.kind,
        "manifest": component.manifest,
        "file_path": component.manifest,
        "display_name": component.name or component.root or ".",
    }
    if component.root is not None:
        properties["root"] = component.root
    if component.image is not None:
        properties["image"] = component.image
    if component.kind in {"k8s_workload", "k8s_service"}:
        if component.namespace is not None:
            properties["namespace"] = component.namespace
        for key in ("labels", "selector"):
            if getattr(component, key):
                properties[key] = [k + "=" + v for k, v in getattr(component, key)]
        if component.images:
            properties["images"] = list(component.images)
    if component.name is not None:
        properties["name"] = component.name
    if component.line is not None:
        properties["start_line"] = component.line
    if coordinates is not None:
        properties["coordinates"] = coordinates
    return NodeData(["Component"], properties)


def bind_components(nodes, repo_url):
    """PART_OF edges from every File node to its enclosing components.

    Run when tool outputs are combined, so files from every tool are linked.
    Returns (relationships, counts).
    """
    components = []
    for node in nodes:
        p = node.properties
        if "Component" in node.labels and p.get("kind") in COMPONENT_KINDS:
            compose = p["kind"] in {"compose_service", "k8s_workload"}
            components.append(
                (
                    Component(
                        p["kind"],
                        p["manifest"],
                        p.get("name"),
                        context=p.get("root") if compose else None,
                    ),
                    node,
                )
            )
    relationships, linked, unlinked = [], 0, 0
    if not components:
        return relationships, {"files_linked": 0, "files_outside": 0}
    by_component = {c: node for c, node in components}
    for node in sorted(nodes, key=lambda n: n.properties["qualified_name"]):
        if "File" not in node.labels or not node.properties.get("path"):
            continue
        found = enclosing_components(node.properties["path"], by_component)
        if not found:
            unlinked += 1
            continue
        linked += 1
        for component in found:
            target = by_component[component]
            relationships.append(
                RelationshipData(
                    "PART_OF",
                    ["File"],
                    {
                        "qualified_name": node.properties["qualified_name"],
                        "repo_url": repo_url,
                    },
                    ["Component"],
                    {
                        "qualified_name": target.properties["qualified_name"],
                        "repo_url": repo_url,
                    },
                    _evidence(PART_OF_RULE),
                )
            )
    return relationships, {"files_linked": linked, "files_outside": unlinked}


UNIT_LOOKUP_RULE = register_rule(
    EvidenceRule(
        "components.unit-lookup",
        "pattern_matched",
        "Go code calls a function that looks up pods, Services or workloads "
        "(Find/Get/Lookup/WaitFor... Pod/Service/Deployment/Component) or "
        "forwards a port to them, with a string argument (a literal or a "
        "constant declared once) equal to a deployed unit's name; failing "
        "that, to a package's directory name, then to a package's name "
        "without its @scope. A name more than two components share links to none.",
    )
)


def _unit_names(node):
    """(tier, names) pairs a component answers to: a deployment unit's
    name, then a package's directory, then its name without its @scope."""
    p = node.properties
    if p.get("kind") in DEPLOYMENT_KINDS:
        return [(0, {p.get("name")})]
    name = p.get("name") or ""
    root = (p.get("root") or "").rstrip("/")
    return [
        (1, {root.rsplit("/", 1)[-1]} if root else set()),
        (2, {name, name.rsplit("/", 1)[-1]}),
    ]


def bind_unit_lookups(nodes, lookups, repo_url):
    """CONNECTS_TO edges from the code that looks a deployed unit up by name
    (``unit_lookups``: [source, name, file, line, callee] facts) to the
    components of that name: deployment units first, then package
    directories, then package names, and only when that tier has at most
    two (a workload and its Service)."""
    tiers = ({}, {}, {})
    for node in nodes:
        if "Component" not in node.labels:
            continue
        if node.properties.get("kind") not in COMPONENT_KINDS:
            continue
        for tier, names in _unit_names(node):
            for name in names - {None, ""}:
                tiers[tier].setdefault(name, []).append(node)
    relationships, seen = [], set()
    for source, name, file, line, callee in sorted(map(tuple, lookups)):
        found = next((t[name] for t in tiers if name in t), [])
        if not found or len(found) > 2:
            continue
        for target in found:
            key = (source, target.properties["qualified_name"])
            if key in seen:
                continue
            seen.add(key)
            relationships.append(
                RelationshipData(
                    "CONNECTS_TO",
                    ["Symbol"],
                    {"qualified_name": source, "repo_url": repo_url},
                    ["Component"],
                    {
                        "qualified_name": target.properties["qualified_name"],
                        "repo_url": repo_url,
                    },
                    {
                        **_evidence(UNIT_LOOKUP_RULE),
                        "file_path": file,
                        "line": line,
                        "call": callee,
                        "name": name,
                    },
                )
            )
    return relationships


CONTRACT_RULE = register_rule(
    EvidenceRule(
        "components.contract-consumer",
        "pattern_matched",
        "Code in this package uses a contract that code in that package "
        "provides: it REQUESTS an HTTP route the other HANDLES, CONSUMES a "
        "message destination the other PUBLISHES to, or READS a table the "
        "other WRITES. Each file counts in its "
        "nearest package: the package component (of any kind) whose root is "
        "deepest above it. As weak as the contract edges it joins, which "
        "match names and path templates, not traced values.",
    )
)
CONTRACT_UNIT_RULE = register_rule(
    EvidenceRule(
        "components.contract-consumer-build-context",
        "pattern_matched",
        "As components.contract-consumer, where code on one side is in no "
        "package: it counts in the Compose services and Kubernetes "
        "workloads whose build context (Compose build, Skaffold artifact "
        "context) is deepest above it. Copies of one build context are one "
        "service and never use each other.",
    )
)
# Contract edges by role: (provider relation, consumer relation).
CONTRACT_ROLES = (
    ("HANDLES", "REQUESTS"),
    ("PUBLISHES", "CONSUMES"),
    ("WRITES", "READS"),
)


def _depth(component):
    return len(component.root.split("/")) if component.root else 0


def _nearest_packages(path, packages, cache):
    if path not in cache:
        found = enclosing_components(path, packages)
        deepest = max(map(_depth, found), default=None)
        cache[path] = [c for c in found if _depth(c) == deepest]
    return cache[path]


def bind_contract_users(nodes, relationships, repo_url):
    """USES_CONTRACT_OF edges between package components.

    For each contract node (an HTTP route, gRPC method or message
    destination), every package holding a consumer (REQUESTS, CONSUMES)
    USES_CONTRACT_OF every other package holding its provider (HANDLES,
    PUBLISHES), once per contract. Code in no package belongs to the
    Compose services and Kubernetes workloads whose build context is
    nearest above it. Run when tool outputs are combined, since the contracts and
    components come from different tools. Returns (relationships, counts).
    """
    nodes = list(nodes)
    packages, units, files = {}, {}, {}
    for node in nodes:
        p = node.properties
        if "Component" in node.labels and p.get("kind") in PACKAGE_KINDS:
            packages[Component(p["kind"], p["manifest"], p.get("name"))] = node
        elif (
            "Component" in node.labels
            and p.get("kind") in ("compose_service", "k8s_workload")
            and p.get("root") is not None
        ):
            # A deployment unit that builds a directory with no package
            # manifest (a Python, C# or Gradle service) stands for its code.
            units[
                Component(p["kind"], p["manifest"], p.get("name"), context=p["root"])
            ] = node
        path = p.get("path") if "File" in node.labels else p.get("file_path")
        if path:
            files[p["qualified_name"]] = path
    if not packages and not units:
        return [], {"contract_links": 0}
    owners_cache, units_cache = {}, {}

    def owners(path):
        """The packages nearest above a file, else the deployment units
        whose build context is nearest above it."""
        found = _nearest_packages(path, packages, owners_cache)
        if found:
            return [packages[c] for c in found]
        if path not in units_cache:
            enclosing = [
                c for c in units if c.root == "" or path.startswith(c.root + "/")
            ]
            deepest = max(map(_depth, enclosing), default=None)
            units_cache[path] = [units[c] for c in enclosing if _depth(c) == deepest]
        return units_cache[path]

    roles = {}
    for provides, uses in CONTRACT_ROLES:
        roles[provides], roles[uses] = 0, 1
    sides = {}
    for rel in relationships:
        if rel.type in roles and "Contract" in rel.target_labels:
            path = files.get(rel.source_match["qualified_name"])
            if path is not None:
                sides.setdefault(rel.target_match["qualified_name"], ([], []))[
                    roles[rel.type]
                ].append(path)
    package_names = {node.properties["qualified_name"] for node in packages.values()}
    found = set()
    for contract, (providers, consumers) in sides.items():
        provided = {
            node.properties["qualified_name"]
            for path in providers
            for node in owners(path)
        }
        for path in consumers:
            # Copies of one unit (the same build context deployed by several
            # manifests) are one service, never each other's users.
            own = {node.properties["qualified_name"] for node in owners(path)}
            for consumer in own:
                for provider in provided - own:
                    found.add((consumer, provider, contract))
    edges = [
        RelationshipData(
            "USES_CONTRACT_OF",
            ["Component"],
            {"qualified_name": consumer, "repo_url": repo_url},
            ["Component"],
            {"qualified_name": provider, "repo_url": repo_url},
            {
                "contract": contract,
                **_evidence(
                    CONTRACT_RULE
                    if consumer in package_names and provider in package_names
                    else CONTRACT_UNIT_RULE
                ),
            },
        )
        for consumer, provider, contract in sorted(found)
    ]
    return edges, {"contract_links": len(edges)}


def _unit_name(repo_url, unit):
    kind, manifest, name = unit
    return component_name(repo_url, Component(kind, manifest, name))


def _environment(repo_url, scan):
    """EnvironmentVariable nodes, SETS_ENV edges from the units that set
    them and CONNECTS_TO edges to the services their values name."""
    nodes, edges = {}, []
    for setting in scan.settings:
        qualified = environment_name(repo_url, setting.name)
        nodes.setdefault(
            qualified,
            NodeData(
                ["EnvironmentVariable"],
                {
                    "qualified_name": qualified,
                    "repo_url": repo_url,
                    "name": setting.name,
                    "display_name": setting.name,
                },
            ),
        )
        first = setting.name_at[0]
        properties = {
            **_evidence(SETS_ENV_RULES[setting.rule]),
            "file_path": first.file,
            "name_at": [str(p) for p in setting.name_at],
            "value_at": [str(p) for p in setting.value_at],
        }
        if first.line is not None:
            properties["line"] = first.line
        for key in ("value", "value_from", "container"):
            if getattr(setting, key) is not None:
                properties[key] = getattr(setting, key)
        edges.append(
            RelationshipData(
                "SETS_ENV",
                ["Component"],
                {
                    "qualified_name": _unit_name(repo_url, setting.unit),
                    "repo_url": repo_url,
                },
                ["EnvironmentVariable"],
                {"qualified_name": qualified, "repo_url": repo_url},
                properties,
            )
        )
    # The keys of the configuration files the units mount: one node per key
    # path, one SETS_CONFIG edge per unit and key.
    set_config = {}
    keyed = []
    for setting in scan.configs:
        if not setting.path:
            continue
        path = config_key_path(setting.path)
        keyed.append((setting, path, None))
        # A program often decodes the file into a wrapper and reads one
        # section of it (ws-daemon's {"daemon": {...}} as daemon.Config):
        # the key under the first segment names that section's key too.
        head, _, rest = path.partition(".")
        if "." in rest and not head.endswith("[]"):
            keyed.append((setting, rest, head))
    for setting, path, under in keyed:
        qualified = config_key_name(repo_url, path)
        nodes.setdefault(
            qualified,
            NodeData(
                ["ConfigKey"],
                {
                    "qualified_name": qualified,
                    "repo_url": repo_url,
                    "name": path.lower(),
                    "display_name": path.lower(),
                },
            ),
        )
        key = (_unit_name(repo_url, setting.unit), qualified)
        if key in set_config:
            continue
        place = setting.value_at[0] if setting.value_at else None
        set_config[key] = RelationshipData(
            "SETS_CONFIG",
            ["Component"],
            {"qualified_name": key[0], "repo_url": repo_url},
            ["ConfigKey"],
            {"qualified_name": qualified, "repo_url": repo_url},
            {
                **_evidence(SETS_CONFIG_RULE),
                "config": f"{setting.config_map}/{setting.key}",
                "value": setting.value[:200],
                **({"under": under} if under else {}),
                **({"file_path": place.file} if place is not None else {}),
                **(
                    {"line": place.line}
                    if place is not None and place.line is not None
                    else {}
                ),
            },
        )
    edges.extend(set_config[k] for k in sorted(set_config))
    for reference in scan.references:
        setting = reference.setting
        properties = {
            **_evidence(CONNECTS_RULES[reference.rule]),
            (
                "config"
                if isinstance(setting, environment.ConfigSetting)
                else "environment_variable"
            ): setting.name,
            "value": setting.value,
            "host": reference.host,
            "file_path": setting.name_at[0].file,
            "value_at": [str(p) for p in setting.value_at],
        }
        if setting.name_at[0].line is not None:
            properties["line"] = setting.name_at[0].line
        # The variable or configuration key names the service, so the
        # code that builds a client from it (a Datastore ADDRESSED_BY it)
        # reaches the service.
        if isinstance(setting, environment.ConfigSetting):
            key = (
                ["ConfigKey"],
                config_key_name(repo_url, config_key_path(setting.path))
                if setting.path
                else None,
                config_key_path(setting.path).lower(),
            )
        else:
            key = (
                ["EnvironmentVariable"],
                environment_name(repo_url, setting.name),
                setting.name,
            )
        if key[1] is not None:
            nodes.setdefault(
                key[1],
                NodeData(
                    key[0],
                    {
                        "qualified_name": key[1],
                        "repo_url": repo_url,
                        "name": key[2],
                        "display_name": key[2],
                    },
                ),
            )
            edges.append(
                RelationshipData(
                    "NAMES_SERVICE",
                    key[0],
                    {"qualified_name": key[1], "repo_url": repo_url},
                    ["Component"],
                    {
                        "qualified_name": _unit_name(repo_url, reference.target),
                        "repo_url": repo_url,
                    },
                    {
                        **properties,
                        "unit": _unit_name(repo_url, setting.unit),
                    },
                )
            )
        edges.append(
            RelationshipData(
                "CONNECTS_TO",
                ["Component"],
                {
                    "qualified_name": _unit_name(repo_url, setting.unit),
                    "repo_url": repo_url,
                },
                ["Component"],
                {
                    "qualified_name": _unit_name(repo_url, reference.target),
                    "repo_url": repo_url,
                },
                properties,
            )
        )
    return [nodes[k] for k in sorted(nodes)], edges


@register_tool
class ComponentsTool(AnalysisTool):
    def __init__(self, repo_path):
        super().__init__(repo_path)
        self.last_scan = None

    def _get_metadata(self):
        return ToolMetadata(
            name="components",
            version=__version__,
            capabilities={ToolCapability.DEPENDENCY_ANALYSIS},
            # Languages whose build manifests it reads.
            supported_languages={
                "go",
                "java",
                "javascript",
                "python",
                "rust",
                "typescript",
            },
            requires_binary=False,
            binary_name=None,
            performance_class="fast",
        )

    async def check_availability(self):
        return self.repo_path.is_dir()

    async def analyze(
        self, repo_url, languages=None, file_patterns=None, skip_patterns=None
    ):
        """Components the selected manifests declare; ``languages`` is ignored
        because manifests belong to no source language."""
        started = time.monotonic()
        include = ("*",) if file_patterns is None else tuple(file_patterns)
        exclude = () if skip_patterns is None else tuple(skip_patterns)
        scan = scan_components(self.repo_path, include=include, exclude=exclude)
        self.last_scan = scan

        def keep(path):
            return any(fnmatchcase(path, p) for p in include) and not any(
                fnmatchcase(path, p) for p in exclude
            )

        images, image_diagnostics = container_images.leeway_images(self.repo_path, keep)
        named = container_images.image_names(self.repo_path, images, keep)
        diagnostics = list(scan.diagnostics) + image_diagnostics
        status = "succeeded" if not diagnostics else "partial"
        identity = {
            "repository_id": repo_url,
            "analyzer": "components",
            "analyzer_version": __version__,
            "status": status,
            "include": include,
            "exclude": exclude,
            "manifests": scan.manifests,
            "diagnostics": scan.diagnostics,
            "components": [
                [
                    c.kind,
                    c.manifest,
                    c.name,
                    c.line,
                    c.context,
                    c.image,
                    c.namespace,
                    c.labels,
                    c.selector,
                    c.images,
                ]
                for c in scan.components
            ],
            "dependencies": [
                [d.manifest, d.section, d.name, d.path, d.workspace]
                for d in scan.dependencies
            ],
            "coordinates": scan.coordinates,
            "artifacts": scan.artifacts,
            "kubernetes": scan.kubernetes,
            "settings": [
                [
                    list(x.unit),
                    x.name,
                    x.value,
                    x.value_from,
                    x.container,
                    [str(p) for p in x.name_at],
                    [str(p) for p in x.value_at],
                    x.rule,
                ]
                for x in scan.settings
            ],
            "references": [
                [list(r.setting.unit), r.setting.name, list(r.target), r.host]
                for r in scan.references
            ],
            "images": [
                [
                    i.manifest,
                    i.package,
                    i.name,
                    i.line,
                    list(i.references),
                    list(i.ships),
                    list(i.sources),
                ]
                for i in images
            ],
            "image_names": [[n.file, n.line, n.constant, n.value] for n in named],
            "image_diagnostics": image_diagnostics,
        }
        snapshot_id = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        repository = f"{repo_url}::repository"
        nodes = [
            NodeData(
                ["Repository"],
                {
                    "qualified_name": repository,
                    "repo_url": repo_url,
                    "name": repo_url,
                    "url": repo_url,
                },
            )
        ]
        relationships = []
        digests = dict(scan.manifests)
        for path in sorted({c.manifest for c in scan.components}):
            nodes.append(
                NodeData(
                    ["File"],
                    {
                        "qualified_name": file_name(repo_url, path),
                        "repo_url": repo_url,
                        "path": path,
                        "file_path": path,
                        "name": path,
                        "file_sha256": digests[path],
                        **(
                            {"deployment_config": True}
                            if PurePosixPath(path).suffix.lower() in (".yaml", ".yml")
                            else {}
                        ),
                    },
                )
            )
            relationships.append(
                RelationshipData(
                    "CONTAINS",
                    ["Repository"],
                    {"qualified_name": repository, "repo_url": repo_url},
                    ["File"],
                    {"qualified_name": file_name(repo_url, path), "repo_url": repo_url},
                    _evidence(CONTAINS_RULE),
                )
            )
        # The other configuration files the deployment was read from: Helm
        # values and templates, Compose and .env files, ConfigMap manifests.
        declared = {c.manifest for c in scan.components}
        configured = {
            place.file
            for setting in (*scan.settings, *scan.configs)
            for place in (*setting.name_at, *setting.value_at)
        } | {
            path
            for path, _ in scan.manifests
            if PurePosixPath(path).suffix.lower() in (".yaml", ".yml")
        }
        for path in sorted(configured - declared):
            if PurePosixPath(path).suffix.lower() not in _CONFIG_SUFFIXES and not (
                PurePosixPath(path).name.startswith(".env")
            ):
                continue
            try:
                content = (Path(self.repo_path) / path).read_bytes()
            except OSError:
                continue
            nodes.append(
                NodeData(
                    ["File"],
                    {
                        "qualified_name": file_name(repo_url, path),
                        "repo_url": repo_url,
                        "path": path,
                        "file_path": path,
                        "name": path,
                        "file_sha256": sha256(content).hexdigest(),
                        "deployment_config": True,
                    },
                )
            )
            relationships.append(
                RelationshipData(
                    "CONTAINS",
                    ["Repository"],
                    {"qualified_name": repository, "repo_url": repo_url},
                    ["File"],
                    {"qualified_name": file_name(repo_url, path), "repo_url": repo_url},
                    _evidence(CONTAINS_RULE),
                )
            )
        counts = {}
        for component in scan.components:
            counts[component.kind] = counts.get(component.kind, 0) + 1
            node = _component_node(
                repo_url, component, dict(scan.coordinates).get(component.manifest)
            )
            nodes.append(node)
            relationships.append(
                RelationshipData(
                    "DECLARES",
                    ["File"],
                    {
                        "qualified_name": file_name(repo_url, component.manifest),
                        "repo_url": repo_url,
                    },
                    ["Component"],
                    {
                        "qualified_name": node.properties["qualified_name"],
                        "repo_url": repo_url,
                    },
                    _evidence(DECLARES_RULE),
                )
            )
        links, dependency_counts = deps.resolve_dependencies(
            scan.components, scan.dependencies, dict(scan.coordinates)
        )
        for link in links:
            relationships.append(
                RelationshipData(
                    "REQUIRES",
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, link.source),
                        "repo_url": repo_url,
                    },
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, link.target),
                        "repo_url": repo_url,
                    },
                    {
                        **_evidence(REQUIRES_RULES[link.rule]),
                        "section": link.dependency.section,
                        "declared_name": link.dependency.name,
                        **(
                            {"declared_path": link.dependency.path}
                            if link.dependency.path is not None
                            else {}
                        ),
                    },
                )
            )
        for service, target, rule in deployments.resolve_deployments(scan.components):
            relationships.append(
                RelationshipData(
                    "DEPLOYS",
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, service),
                        "repo_url": repo_url,
                    },
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, target),
                        "repo_url": repo_url,
                    },
                    _evidence(DEPLOYS_RULES[rule]),
                )
            )
        for service, workload in deployments.resolve_selectors(scan.components):
            relationships.append(
                RelationshipData(
                    "SELECTS",
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, service),
                        "repo_url": repo_url,
                    },
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, workload),
                        "repo_url": repo_url,
                    },
                    _evidence(SELECTS_RULE),
                )
            )
        for workload, target, rule in deployments.resolve_workload_deployments(
            scan.components
        ):
            relationships.append(
                RelationshipData(
                    "DEPLOYS",
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, workload),
                        "repo_url": repo_url,
                    },
                    ["Component"],
                    {
                        "qualified_name": component_name(repo_url, target),
                        "repo_url": repo_url,
                    },
                    _evidence(DEPLOYS_RULES[rule]),
                )
            )
        image_nodes, image_edges = _images(
            repo_url, self.repo_path, scan, images, named, digests
        )
        nodes.extend(image_nodes)
        relationships.extend(image_edges)
        environment_nodes, environment_edges = _environment(repo_url, scan)
        nodes.extend(environment_nodes)
        relationships.extend(environment_edges)
        part_of, membership = bind_components(nodes, repo_url)
        relationships.extend(part_of)
        messages = [
            f"{path}: {message}" if path else message for path, message in diagnostics
        ]
        return StandardizedOutput(
            nodes,
            relationships,
            ToolExecutionMetadata(
                tool_name="components",
                tool_version=__version__,
                execution_time_seconds=time.monotonic() - started,
                languages_processed=[],
                files_processed=len(scan.manifests),
                warnings=messages,
                custom_metrics={
                    "snapshot_id": snapshot_id,
                    "analysis_status": status,
                    "model_tokens": 0,
                    "capabilities": ["components"],
                    "manifests": [list(item) for item in scan.manifests],
                    "diagnostics": [list(item) for item in diagnostics],
                    "container_images": len({(i.manifest, i.name) for i in images}),
                    "component_counts": dict(sorted(counts.items())),
                    "environment": {
                        "settings": len(scan.settings),
                        "variables": len(environment_nodes),
                        "service_references": len(scan.references),
                    },
                    "membership": membership,
                    "dependency_resolution": dependency_counts,
                    "scope": "components that build manifests declare and the "
                    "nearest enclosing root of each kind; no deployment, "
                    "network or call-graph inference",
                },
            ),
        )

    async def get_symbol_definitions(self):
        return {}
