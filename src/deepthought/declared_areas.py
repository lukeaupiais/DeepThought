"""Groups of components a repository declares: the level above its services.

People group the parts of a system by who owns them and by where they are
deployed together, and they write both down: a CODEOWNERS file names the
owners of each path, a Kubernetes object names the namespace it runs in,
a Compose service names the profiles that start it. Each of these is a
declaration in a file every language and framework shares, so reading it
needs no name, word list or naming convention.

This module turns those declarations into ``Area`` nodes, one per declared
group, each ``GROUPS`` the components it holds:

- ``owner``: a package whose files are mostly owned by one set of owners
  (more than half of the files whose nearest package root is the package's,
  by the last matching CODEOWNERS rule) is in that set's area. Ownership is
  declared per path, so a package is put in an area only when one owner set
  covers most of it. A package holding other packages (a workspace root)
  is owned by the owners of its manifest file instead: the files around its
  members are not its own.
- ``namespace``: a Kubernetes workload or Service with ``metadata.namespace``
  is in that namespace's area. The ``default`` namespace is where objects
  naming none go, and where charts are rendered, so it groups nothing.
- ``compose_profile``: a Compose service declared in profiles is in each
  profile's area.

Deploy units are grouped, not the packages they deploy: the viewer draws a
deploy unit as the package it deploys and carries the unit's groups with
it, and a graph query can follow ``GROUPS`` then ``DEPLOYS``.

Choosing which grouping to draw, and grouping by runtime links when nothing
is declared, is the viewer's (``architecture_view``): a stored area is a
declared fact, never a guess.
"""

from __future__ import annotations

import os
from collections import Counter
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path, PurePosixPath

from . import codeowners
from .analysis_tools.contracts import NodeData, RelationshipData
from .analysis_tools.evidence import EvidenceRule, register_rule
from .components import PACKAGE_KINDS, kept_directories

GROUPINGS = ("owner", "namespace", "compose_profile")
# Where Kubernetes puts an object that names no namespace, and the release
# namespace charts are rendered into (deploy_facts): naming it declares no
# group.
KUBERNETES_DEFAULT_NAMESPACE = "default"

OWNER_RULE = register_rule(
    EvidenceRule(
        "areas.codeowners-owner",
        "pattern_matched",
        "More than half of the files whose nearest package root is this "
        "component's are owned by this owner set: the last CODEOWNERS rule "
        "whose path pattern (gitignore syntax, as GitHub, GitLab and "
        "Bitbucket read it) matches the file names exactly these owners.",
    )
)
NAMESPACE_RULE = register_rule(
    EvidenceRule(
        "areas.kubernetes-namespace",
        "resolved",
        "The Kubernetes object declares this metadata.namespace, as written "
        "or as its chart or kustomization renders it; the default namespace "
        "groups nothing.",
    )
)
PROFILE_RULE = register_rule(
    EvidenceRule(
        "areas.compose-profile",
        "resolved",
        "The Compose service lists this profile under profiles, as the "
        "Compose loader reads the project.",
    )
)


def area_name(repo_url, grouped_by, name):
    return f"{repo_url}::area::{grouped_by}::{name}"


def _evidence(rule):
    return {"evidence_type": rule.evidence_type, "rule_id": rule.rule_id}


def _package_files(root, components, include, exclude):
    """({package root: [package components]}, {package root: [files]}):
    every selected file of the repository, under the nearest package root
    at or above it."""
    roots = {}
    for component in components:
        if component.kind in PACKAGE_KINDS and component.root is not None:
            roots.setdefault(component.root, []).append(component)
    by_root = {r: [] for r in roots}
    base = Path(root)
    for directory, dirs, names in os.walk(base):
        dirs[:] = kept_directories(directory, dirs)
        relative_dir = Path(directory).relative_to(base).as_posix()
        relative_dir = "" if relative_dir == "." else relative_dir
        # Nearest package root at or above this directory.
        here = relative_dir
        nearest = None
        while True:
            if here in roots:
                nearest = here
                break
            if here == "":
                break
            here = str(PurePosixPath(here).parent)
            here = "" if here == "." else here
        if nearest is None:
            continue
        for name in names:
            path = f"{relative_dir}/{name}" if relative_dir else name
            if not any(fnmatchcase(path, p) for p in include) or any(
                fnmatchcase(path, p) for p in exclude
            ):
                continue
            by_root[nearest].append(path)
    return roots, by_root


def _holds_packages(package_root, roots):
    """Whether other package roots lie below ``package_root``: it is a
    workspace (npm/pnpm/yarn workspaces, go.work, a uv or Cargo workspace)."""
    prefix = "" if package_root == "" else package_root + "/"
    return any(other != package_root and other.startswith(prefix) for other in roots)


def package_owners(root, components, rules, include=("*",), exclude=()):
    """{package component: (owners, owned files, files)}.

    A package is owned by the owner set that owns more than half of the
    files whose nearest package root is its root. A package holding other
    packages (a workspace) also holds everything its members leave out
    (folders of tools and languages without a manifest read here), so its
    files say nothing about it: it is owned by the owners of its own
    manifest file, when a rule names them."""
    roots, by_root = _package_files(root, components, include, exclude)
    found = {}
    for package_root, files in by_root.items():
        if _holds_packages(package_root, roots):
            for component in roots[package_root]:
                named = codeowners.owners(rules, component.manifest)
                if named:
                    found[component] = (tuple(sorted(named)), 1, 1)
            continue
        if not files:
            continue
        counted = Counter(codeowners.owners(rules, path) for path in files)
        counted.pop((), None)
        if not counted:
            continue
        top, owned = min(counted.items(), key=lambda item: (-item[1], item[0]))
        if 2 * owned <= len(files):
            continue
        for component in roots[package_root]:
            found[component] = (tuple(sorted(top)), owned, len(files))
    return found


def declared_areas(repo_url, root, components, include=("*",), exclude=()):
    """(nodes, relationships, identity, counts) of the declared areas.

    ``identity`` lists every area and its members, for the snapshot id."""
    from .analysis_tools.components import component_name

    areas = {}

    def add(grouped_by, name, component, rule, properties=None, declared_in=None):
        entry = areas.setdefault(
            (grouped_by, name),
            {"members": {}, "declared_in": declared_in},
        )
        entry["members"][component_name(repo_url, component)] = (
            rule,
            properties or {},
        )

    found = codeowners.read_rules(root)
    owners_digest = None
    if found is not None:
        place, rules = found
        owners_digest = sha256((Path(root) / place).read_bytes()).hexdigest()
        for component, (owner_set, owned, files) in sorted(
            package_owners(root, components, rules, include, exclude).items(),
            key=lambda item: component_name(repo_url, item[0]),
        ):
            add(
                "owner",
                " ".join(owner_set),
                component,
                OWNER_RULE,
                {"owned_files": owned, "files": files},
                declared_in=place,
            )
    for component in components:
        if (
            component.kind in ("k8s_workload", "k8s_service")
            and component.namespace
            and component.namespace != KUBERNETES_DEFAULT_NAMESPACE
        ):
            add("namespace", component.namespace, component, NAMESPACE_RULE)
        if component.kind == "compose_service":
            for profile in component.profiles:
                add("compose_profile", profile, component, PROFILE_RULE)
    nodes, relationships, identity = [], [], []
    counts = Counter()
    for (grouped_by, name), entry in sorted(areas.items()):
        qualified = area_name(repo_url, grouped_by, name)
        counts[grouped_by] += 1
        nodes.append(
            NodeData(
                ["Area"],
                {
                    "qualified_name": qualified,
                    "repo_url": repo_url,
                    "name": name,
                    "grouped_by": grouped_by,
                    **(
                        {"declared_in": entry["declared_in"]}
                        if entry["declared_in"]
                        else {}
                    ),
                },
            )
        )
        identity.append([grouped_by, name, sorted(entry["members"])])
        for member, (rule, properties) in sorted(entry["members"].items()):
            relationships.append(
                RelationshipData(
                    "GROUPS",
                    ["Area"],
                    {"qualified_name": qualified, "repo_url": repo_url},
                    ["Component"],
                    {"qualified_name": member, "repo_url": repo_url},
                    {**_evidence(rule), **properties},
                )
            )
    return (
        nodes,
        relationships,
        {"codeowners": owners_digest, "areas": identity},
        dict(sorted(counts.items())),
    )
