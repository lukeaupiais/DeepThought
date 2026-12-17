"""Components AnalysisTool: build-manifest units, replacing weighted detection.

The original service detector added weighted points for Dockerfiles, exposed
ports, serialization calls and call-graph modularity, and reported a
confidence. This tool records only what manifests declare (see
deepthought.analysis.tools.components.manifests); each edge names the rule that made it.
"""

from hashlib import sha256
from pathlib import Path, PurePosixPath
import json
import re
import time

from deepthought._version import __version__
from . import dependencies as deps
from . import declared_areas
from . import deployments
from . import environment
from . import copies
from . import history
from . import workspaces
from .manifests import (
    COMPONENT_KINDS,
    PACKAGE_KINDS,
    Component,
    enclosing_components,
    scan_components,
)
from deepthought.common.path_patterns import matches_any
from deepthought.core.tools.base import AnalysisTool, ToolCapability, ToolMetadata
from deepthought.core.tools.contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.core.tools.evidence import EvidenceRule, register_rule
from deepthought.core.tools.registry import register_tool

CHANGED_WITH = "CHANGED_WITH"
CHANGED_WITH_RULE = register_rule(
    EvidenceRule(
        "components.history-changed-together",
        "resolved",
        "Version control records commits that changed both files: git log over "
        "the latest non-merge commits, each pair weighted 1 / (files in the "
        "commit - 1), commits of more than 50 files left out, each file's 10 "
        "strongest partners kept. It orders places a change reaches; it links "
        "no code by itself.",
    )
)
SHARES_CODE = "SHARES_CODE"
SHARES_CODE_RULE = register_rule(
    EvidenceRule(
        "components.shared-code",
        "resolved",
        "Both files hold the same run of at least 60 tokens (words, numbers "
        "and other single characters, case folded, blanks dropped; string "
        "contents count like code): winnowed token fingerprints (Schleimer, "
        "Wilkerson and Aiken 2003) over Python, Go, TypeScript and "
        "JavaScript sources outside tests, fingerprints more than 8 files "
        "hold left out, each file's 10 largest partners kept. The spans give "
        "the shared lines in each file. It marks code a change to its copy "
        "may also need; it links no calls by itself.",
    )
)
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
    deployments.DOCKERFILE_COPIES: register_rule(
        EvidenceRule(
            "components." + deployments.DOCKERFILE_COPIES,
            "resolved",
            "The Compose service's Dockerfile copies files of this component "
            "into the image it runs (its final stage, or a stage that stage "
            "copies from).",
        )
    ),
    deployments.MOUNTED_RUN: register_rule(
        EvidenceRule(
            "components." + deployments.MOUNTED_RUN,
            "resolved",
            "The Compose service builds nothing; its command runs this "
            "component's code (go run, python -m, node, a package manager "
            "script) from a directory of the repository a bind mount holds.",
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
    environment.COMPOSE_BARE_DNS: register_rule(
        EvidenceRule(
            "components." + environment.COMPOSE_BARE_DNS,
            "name_matched",
            "A literal environment value of the Compose service is a bare "
            "word (no scheme, port or dot) equal to the name of another "
            "service of the same Compose project. The word may be a user, "
            "database or password rather than a host, so the variable only "
            "NAMES_SERVICE the service, which a client whose address the "
            "code builds from the variable reaches; the unit gets no "
            "CONNECTS_TO.",
        )
    ),
    environment.KUBERNETES_BARE_DNS: register_rule(
        EvidenceRule(
            "components." + environment.KUBERNETES_BARE_DNS,
            "name_matched",
            "A literal environment value of the workload is a bare word (no "
            "scheme, port or dot) equal to the name of a Kubernetes Service "
            "in the workload's namespace, as for kubernetes-service-name. "
            "The word may be a user, database or password rather than a "
            "host, so the variable only NAMES_SERVICE the Service, which a "
            "client whose address the code builds from the variable "
            "reaches; the workload gets no CONNECTS_TO.",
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
    environment.COMPOSE_CODE_DNS: register_rule(
        EvidenceRule(
            "components." + environment.COMPOSE_CODE_DNS,
            "pattern_matched",
            "A quoted string literal of a source file (Python, Go, "
            "JavaScript, TypeScript) under the Compose service's build "
            "context, the nearest context above the file, is a URL, "
            "connection URI or host:port whose host is another service of "
            "the same Compose project, which the project's network resolves "
            "by service name. The property literal is the file and line.",
        )
    ),
    environment.KUBERNETES_CODE_DNS: register_rule(
        EvidenceRule(
            "components." + environment.KUBERNETES_CODE_DNS,
            "pattern_matched",
            "A quoted string literal of a source file under the build "
            "context of the Skaffold artifact the workload runs is a URL, "
            "connection URI or host:port that names a Kubernetes Service as "
            "for kubernetes-service-name. The property literal is the file "
            "and line.",
        )
    ),
    environment.COMPOSE_ARGUMENT_DNS: register_rule(
        EvidenceRule(
            "components." + environment.COMPOSE_ARGUMENT_DNS,
            "resolved",
            "An argument of the command line the Compose service runs (its "
            "command or entrypoint, as the last file of the project that "
            "writes one gives it), or the value of an option written as "
            "--option=value or --option value, is a URL, host:port or "
            "dotted host whose host is another service of the same Compose "
            "project, which the project's network resolves by service "
            "name. A value using a shell variable is not read. The property "
            "argument names the field, position and option.",
        )
    ),
    environment.KUBERNETES_ARGUMENT_DNS: register_rule(
        EvidenceRule(
            "components." + environment.KUBERNETES_ARGUMENT_DNS,
            "resolved",
            "An argument of a container's command or args (or the value of "
            "an option written as --option=value or --option value), as "
            "rendered, is a URL, host:port or dotted host that names a "
            "Kubernetes Service as for kubernetes-service-name. A value "
            "using a shell variable is not read. The property argument "
            "names the field, position and option.",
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
        "are written [] in the key. file_path and line are where the "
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


def _history(repo_path, include, exclude):
    """``history.history_ties`` over the selected files that still exist."""
    commits = history.read_commits(repo_path)
    if commits is None:
        return None
    root = Path(repo_path)
    present = {
        path
        for path in {f for files in commits for f in files}
        if matches_any(path, include)
        and not matches_any(path, exclude)
        and (root / path).is_file()
    }
    return history.changed_together(commits, present)


def changed_with(repo_url, ties):
    """CHANGED_WITH between files history changed together. Only files
    another tool puts in the graph keep them: the writer drops the rest."""
    return [
        RelationshipData(
            CHANGED_WITH,
            ["File"],
            {"qualified_name": file_name(repo_url, a), "repo_url": repo_url},
            ["File"],
            {"qualified_name": file_name(repo_url, b), "repo_url": repo_url},
            {**_evidence(CHANGED_WITH_RULE), "weight": weight, "commits": commits},
        )
        for (a, b), (weight, commits) in sorted(ties.items())
    ]


def shares_code(repo_url, pairs):
    """SHARES_CODE between files holding the same code
    (``copies.shared_code``), with the shared lines of each as flattened
    [first, last, ...] spans. Only files another tool puts in the graph
    keep them: the writer drops the rest."""
    return [
        RelationshipData(
            SHARES_CODE,
            ["File"],
            {"qualified_name": file_name(repo_url, a), "repo_url": repo_url},
            ["File"],
            {"qualified_name": file_name(repo_url, b), "repo_url": repo_url},
            {
                **_evidence(SHARES_CODE_RULE),
                "tokens": size,
                "spans": mine,
                "partner_spans": theirs,
            },
        )
        for (a, b), (size, mine, theirs) in sorted(pairs.items())
    ]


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
    if component.dockerfile is not None:
        # Where the image is built from, beside its context: a context at
        # the repository root with src/x/Dockerfile builds src/x.
        properties["dockerfile"] = component.dockerfile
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


def _workspace_files(repo_path, components):
    """{path: text} of the files that may hold a workspace member list: each
    package manifest, and pnpm-workspace.yaml or go.work beside one or at
    the repository root."""
    found = {}
    places = {""}
    for component in components:
        if component.kind in PACKAGE_KINDS:
            found[component.manifest] = None
            if component.root is not None:
                places.add(component.root)
    for place in places:
        for name in ("pnpm-workspace.yaml", "go.work"):
            found[f"{place}/{name}" if place else name] = None
    texts = {}
    for path in found:
        try:
            texts[path] = (Path(repo_path) / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return texts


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


def bind_shared_settings(nodes, relationships):
    """The CONNECTS_TO edges to leave out: those from a value written once
    for several units (``shared_by``) where none of the unit's code reads
    it.

    A unit's own code is the files under it (as bind_components finds
    them) and under the components it DEPLOYS. It reads the setting where a
    READS_ENV or READS_CONFIG edge from outside tests reaches the setting's
    node from: a function or method its own code declares or calls (CALLS,
    DISPATCHES_TO, REFERENCES_FUNCTION, in turn); else, for a read outside
    any function (a package variable, a config struct's tag), a file its own
    code imports (IMPORTS, in turn), so a shared client package reading
    every service's address counts only the clients each unit calls. The setting still NAMES_SERVICE the
    service, so the code reading it reaches the service. Run when tool
    outputs are combined, as the reads come from another tool.
    """
    from deepthought.core.source_roles import source_roles

    by_component, paths, functions = {}, {}, {}
    for node in nodes:
        p = node.properties
        if "Component" in node.labels and p.get("kind") in COMPONENT_KINDS:
            compose = p["kind"] in {"compose_service", "k8s_workload"}
            component = Component(
                p["kind"],
                p["manifest"],
                p.get("name"),
                context=p.get("root") if compose else None,
            )
            by_component[component] = p["qualified_name"]
        elif "File" in node.labels and p.get("path"):
            paths[p["qualified_name"]] = p["path"]
        elif node.labels and ({"Function", "Method"} & set(node.labels)):
            if p.get("file_path"):
                functions[p["qualified_name"]] = p["file_path"]

    def test(path):
        return "test" in source_roles(path)

    files, deploys, imports, reads, calls = {}, {}, {}, {}, {}
    declared = {}
    for name, path in functions.items():
        declared.setdefault(path, []).append(name)
    for path in paths.values():
        if test(path):
            continue
        for component in enclosing_components(path, by_component):
            files.setdefault(by_component[component], set()).add(path)
    for rel in relationships:
        if rel.type == "DEPLOYS":
            deploys.setdefault(rel.source_match["qualified_name"], set()).add(
                rel.target_match["qualified_name"]
            )
        elif rel.type == "IMPORTS":
            source = paths.get(rel.source_match["qualified_name"])
            target = paths.get(rel.target_match["qualified_name"])
            if source and target and not test(target):
                imports.setdefault(source, set()).add(target)
        elif rel.type in ("CALLS", "DISPATCHES_TO", "REFERENCES_FUNCTION"):
            calls.setdefault(rel.source_match["qualified_name"], set()).add(
                rel.target_match["qualified_name"]
            )
        elif rel.type in ("READS_ENV", "READS_CONFIG"):
            path = rel.properties.get("file_path")
            if path and not rel.properties.get("test_source") and not test(path):
                source = rel.source_match["qualified_name"]
                reads.setdefault(path, []).append(
                    (
                        source if source in functions else None,
                        rel.target_match["qualified_name"],
                    )
                )
    code = {}

    def closure(start, step):
        seen, pending = set(), list(start)
        while pending:
            item = pending.pop()
            if item in seen:
                continue
            seen.add(item)
            pending.extend(step.get(item, ()))
        return seen

    def read_by(unit):
        if unit not in code:
            own = {
                path
                for component in (unit, *deploys.get(unit, ()))
                for path in files.get(component, ())
            }
            imported = closure(own, imports)
            called = closure(
                [name for path in own for name in declared.get(path, ())], calls
            )
            code[unit] = {
                setting
                for path in imported
                for function, setting in reads.get(path, ())
                if function is None or path in own or function in called
            }
        return code[unit]

    return [
        rel
        for rel in relationships
        if rel.type == "CONNECTS_TO"
        and "shared_by" in rel.properties
        and rel.properties["setting"] not in read_by(rel.source_match["qualified_name"])
    ]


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


TABLE_OWNER_RULE = register_rule(
    EvidenceRule(
        "components.table-owner",
        "resolved",
        "The package (else the Compose service or Kubernetes workload whose "
        "build context is nearest above) holding the code that declares the "
        "table owns it: a schema or migration file that creates it, or a "
        "model class mapped to it, by a resolved declaration link. Several "
        "declarers in different packages give several owners.",
    )
)
TABLE_OWNER_PATTERN_RULE = register_rule(
    EvidenceRule(
        "components.table-owner-pattern",
        "pattern_matched",
        "As components.table-owner, where the declaring link of this owner "
        "is pattern or name matched (a migration builder call, a default "
        "table name): as weak as that link.",
    )
)
# How a table's declaring code is linked to it.
_TABLE_DECLARERS = ("DECLARES", "MAPS_TO")


def bind_table_owners(nodes, relationships, repo_url):
    """OWNS edges from components to the database tables their code
    declares (DECLARES from a schema or migration file, MAPS_TO from a
    model), each file counting in its nearest package, else in the
    deployment units whose build context is nearest above it. A table no
    code of the repository declares has no owner. Run when tool outputs
    are combined, as tables and components come from different tools.
    Returns (relationships, counts)."""
    nodes = list(nodes)
    packages, units, files, tables = {}, {}, {}, set()
    for node in nodes:
        p = node.properties
        if "Component" in node.labels and p.get("kind") in PACKAGE_KINDS:
            packages[Component(p["kind"], p["manifest"], p.get("name"))] = node
        elif (
            "Component" in node.labels
            and p.get("kind") in ("compose_service", "k8s_workload")
            and p.get("root") is not None
        ):
            units[
                Component(p["kind"], p["manifest"], p.get("name"), context=p["root"])
            ] = node
        if "DbTable" in node.labels:
            tables.add(p["qualified_name"])
        path = p.get("path") if "File" in node.labels else p.get("file_path")
        if path:
            files[p["qualified_name"]] = path
    if not tables or not (packages or units):
        return [], {"tables_owned": 0, "tables_unowned": len(tables)}
    cache = {}

    def owners(path):
        found = _nearest_packages(path, packages, cache)
        if found:
            return [packages[c] for c in found]
        enclosing = [c for c in units if c.root == "" or path.startswith(c.root + "/")]
        deepest = max(map(_depth, enclosing), default=None)
        return [units[c] for c in enclosing if _depth(c) == deepest]

    found = {}
    for rel in relationships:
        if rel.type not in _TABLE_DECLARERS:
            continue
        table = rel.target_match.get("qualified_name")
        if table not in tables:
            continue
        path = files.get(rel.source_match.get("qualified_name"))
        if path is None:
            continue
        resolved = rel.properties.get("evidence_type") == "resolved"
        for owner in owners(path):
            key = (owner.properties["qualified_name"], table)
            found[key] = found.get(key, False) or resolved
    edges = [
        RelationshipData(
            "OWNS",
            ["Component"],
            {"qualified_name": owner, "repo_url": repo_url},
            ["DbTable", "Contract"],
            {"qualified_name": table, "repo_url": repo_url},
            _evidence(TABLE_OWNER_RULE if resolved else TABLE_OWNER_PATTERN_RULE),
        )
        for (owner, table), resolved in sorted(found.items())
    ]
    owned = {table for _, table in found}
    return edges, {"tables_owned": len(owned), "tables_unowned": len(tables - owned)}


TABLE_HOST_RULE = register_rule(
    EvidenceRule(
        "components.compose-table-host",
        "resolved",
        "The Compose service runs the database that holds the table: the "
        "table is keyed to a database its project's services name in a "
        "connection URL whose host is this service, which runs a database "
        "image (data-contracts' compose:<directory>#<service>/<database> "
        "scope). Every Compose file of that directory declaring the service "
        "hosts it.",
    )
)
_COMPOSE_SCOPE = re.compile(r"compose:(?P<directory>[^#]*)#(?P<service>[^/]+)/")


def bind_table_hosts(nodes, repo_url):
    """HOSTS_TABLE edges from the Compose services that run a database to
    the tables data-contracts keyed to that database (a ``compose:`` scope).
    Run when tool outputs are combined, as tables and components come from
    different tools. Returns (relationships, counts)."""
    services, tables = {}, []
    for node in nodes:
        p = node.properties
        if "Component" in node.labels and p.get("kind") == "compose_service":
            directory = str(PurePosixPath(p.get("manifest") or "").parent)
            services.setdefault((directory, p.get("name")), []).append(
                p["qualified_name"]
            )
        elif "DbTable" in node.labels:
            match = _COMPOSE_SCOPE.match(p.get("scope") or "")
            if match:
                tables.append((match["directory"], match["service"], p))
    edges, hosted = [], 0
    for directory, service, table in tables:
        hosts = services.get((directory, service), ())
        hosted += bool(hosts)
        edges += [
            RelationshipData(
                "HOSTS_TABLE",
                ["Component"],
                {"qualified_name": host, "repo_url": repo_url},
                ["DbTable", "Contract"],
                {"qualified_name": table["qualified_name"], "repo_url": repo_url},
                _evidence(TABLE_HOST_RULE),
            )
            for host in sorted(hosts)
        ]
    return edges, {"tables_hosted": hosted, "tables_unhosted": len(tables) - hosted}


def _unit_name(repo_url, unit):
    kind, manifest, name = unit
    return component_name(repo_url, Component(kind, manifest, name))


def _unit_identity(unit):
    """A unit as the same workload in every rendering of it: a kustomize
    base its overlays render, or a chart rendered with several values
    files, declares one workload in each (kind and name, whatever the
    namespace), not several units sharing a value."""
    name = unit[2] or ""
    return (unit[0], name.split("/")[0], name.split("/")[-1])


def _written_once(setting):
    """Where a setting is written, the same for every unit it sets."""
    if isinstance(setting, environment.ConfigSetting):
        return (setting.config_map, setting.key, setting.path, setting.namespace)
    if isinstance(setting, environment.EnvSetting):
        # Only a line is one entry: a whole file (an overlay whose patch
        # is not placed) may hold each unit's own.
        if setting.name_at[0].line is None:
            return (setting.name, setting.name_at[0], setting.unit)
        return (setting.name, setting.name_at[0])
    return None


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
    for setting in scan.configs:
        if not setting.path:
            continue
        path = config_key_path(setting.path)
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
                **({"file_path": place.file} if place is not None else {}),
                **(
                    {"line": place.line}
                    if place is not None and place.line is not None
                    else {}
                ),
            },
        )
    edges.extend(set_config[k] for k in sorted(set_config))
    # A value written once for several units (one env_file line, one
    # ConfigMap key, one chart template) is each unit's setting, but it
    # names a service only for the units whose code reads it: the link
    # carries shared_by, and bind_shared_settings keeps it where it does.
    setters = {}
    for setting in (*scan.settings, *scan.configs):
        setters.setdefault(_written_once(setting), set()).add(
            _unit_identity(setting.unit)
        )
    for reference in scan.references:
        setting = reference.setting
        properties = {
            **_evidence(CONNECTS_RULES[reference.rule]),
            (
                "literal"
                if isinstance(setting, environment.CodeAddress)
                else "argument"
                if isinstance(setting, environment.CommandArgument)
                else "config"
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
        if isinstance(setting, (environment.CodeAddress, environment.CommandArgument)):
            # A literal in code or a command-line argument is no variable
            # or key code reads.
            key = (None, None, None)
        elif isinstance(setting, environment.ConfigSetting):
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
        shared = setters.get(_written_once(setting), ())
        if key[1] is not None and len(shared) > 1:
            properties["shared_by"] = len(shared)
            properties["setting"] = key[1]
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
        if reference.bare:
            # A bare word is no address by itself: only a client built from
            # the variable connects.
            continue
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

        diagnostics = list(scan.diagnostics)
        status = "succeeded" if not diagnostics else "partial"
        # What the services deploy also reads their Dockerfiles, which the
        # components alone do not show: a snapshot naming the same
        # components with other DEPLOYS links is another snapshot.
        deployed = deployments.resolve_deployments(scan.components, self.repo_path)
        area_nodes, area_edges, area_identity, area_counts = (
            declared_areas.declared_areas(
                repo_url, self.repo_path, scan.components, include, exclude
            )
        )
        identity = {
            "repository_id": repo_url,
            "analyzer": "components",
            "analyzer_version": __version__,
            "status": status,
            "include": include,
            "exclude": exclude,
            "manifests": scan.manifests,
            "diagnostics": scan.diagnostics,
            "lint_rendered": scan.lint_rendered,
            "stand_in_rendered": scan.stand_in_rendered,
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
                    c.profiles,
                ]
                for c in scan.components
            ],
            "areas": area_identity,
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
            "deployments": [
                [service.manifest, service.name, target.manifest, target.name, rule]
                for service, target, rule in deployed
            ],
        }
        # History is an input too: new commits give a new snapshot.
        ties = _history(self.repo_path, include, exclude)
        identity["history"] = sorted(
            [a, b, weight, commits]
            for (a, b), (weight, commits) in (ties or {}).items()
        )
        # So is the code's text: shared code is read from it.
        shared = copies.shared_code(self.repo_path, include, exclude)
        identity["shared_code"] = sorted(
            [a, b, size, mine, theirs]
            for (a, b), (size, mine, theirs) in shared.items()
        )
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
        outside = {
            (item.root, item.kind): item
            for item in workspaces.left_out(
                _workspace_files(self.repo_path, scan.components),
                [
                    (component.root, component.kind)
                    for component in scan.components
                    if component.kind in PACKAGE_KINDS and component.root is not None
                ],
            )
        }
        for component in scan.components:
            counts[component.kind] = counts.get(component.kind, 0) + 1
            node = _component_node(
                repo_url, component, dict(scan.coordinates).get(component.manifest)
            )
            item = outside.get((component.root, component.kind))
            if item is not None:
                # The workspace lists packages beside this one but not it.
                node.properties["left_out_of"] = item.workspace
                node.properties["listed_siblings"] = list(item.siblings)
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
        for service, target, rule in deployed:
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
        environment_nodes, environment_edges = _environment(repo_url, scan)
        nodes.extend(environment_nodes)
        relationships.extend(environment_edges)
        # Groups the repository declares above its services (owners,
        # namespaces, Compose profiles).
        nodes.extend(area_nodes)
        relationships.extend(area_edges)
        part_of, membership = bind_components(nodes, repo_url)
        relationships.extend(part_of)
        relationships.extend(changed_with(repo_url, ties or {}))
        relationships.extend(shares_code(repo_url, shared))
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
                    "component_counts": dict(sorted(counts.items())),
                    "environment": {
                        "settings": len(scan.settings),
                        "variables": len(environment_nodes),
                        "service_references": len(scan.references),
                    },
                    "membership": membership,
                    "declared_areas": area_counts,
                    "dependency_resolution": dependency_counts,
                    "history": (
                        {"pairs": len(ties)}
                        if ties is not None
                        else {"pairs": 0, "skipped": "no git history to read"}
                    ),
                    "scope": "components that build manifests declare and the "
                    "nearest enclosing root of each kind; no deployment, "
                    "network or call-graph inference",
                },
            ),
        )

    async def get_symbol_definitions(self):
        return {}
