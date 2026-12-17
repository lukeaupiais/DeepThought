"""Environment variables that deployments set, and the services they name.

A Compose service's ``environment`` (and ``env_file``) and a Kubernetes
container's ``env`` set environment variables for the code they run. The
values are the deployment tools' own (``deploy_facts``: the Compose loader's
interpolation, ``helm template``, ``kustomize build``); this module adds
where each name and value is written, so a change to a variable can be
followed to every file that sets it:

- Compose: the ``environment`` entry of the service in each file of the
  project that writes it (a file and its override, ``extends`` is not
  followed), else the line of the ``env_file`` that sets it. A value written
  with ``${VAR}``, or a bare name the loader takes from the project's
  ``.env``, is written where ``.env`` sets those variables (and the
  variables their values use).
- Kubernetes manifests: the ``env`` item of the container.
- Helm charts: the ``values.yaml`` defaults the rendered name and value
  hold (``deploy_facts`` FieldOrigin), else the template the object came
  from.
- Kustomizations: the ``env`` item of the container in the files kustomize
  read that declare the object (by kind and name), resources and patches
  alike.

A literal value whose host (a URL's host, ``host:port``, or each item of a
comma-separated list) is a service of the same deployment names it:
another service of the same Compose project, which Compose's network
resolves by name, or a Kubernetes Service of the same rendering or manifest
directory, written as ``name``, ``name.namespace``, ``name.namespace.svc``
or ``name.namespace.svc.cluster.local`` (a short name in the workload's own
namespace).

An environment value that is a bare word (``photoprism``: no scheme, port
or dot) is no address by its shape: database names, user names and
passwords often equal a service's name. Such a value only names the service
as the variable (rules ``*-bare-service-name``), which counts for a client
whose address the code builds from that variable; the unit does not connect
to the service.
"""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re

from . import deploy_facts
from .deploy_facts import PLACEHOLDER

COMPOSE = "compose-environment"
COMPOSE_ENV_FILE = "compose-env-file"
KUBERNETES = "kubernetes-env"
HELM_VALUES = "helm-values"
HELM_TEMPLATE = "helm-template"
KUSTOMIZE = "kustomize-env"

COMPOSE_DNS = "compose-service-name"
KUBERNETES_DNS = "kubernetes-service-name"
# An environment value that is a bare word equal to a service's name.
COMPOSE_BARE_DNS = "compose-bare-service-name"
KUBERNETES_BARE_DNS = "kubernetes-bare-service-name"
# A Service named in a configuration file a ConfigMap the workload mounts
# carries (ConfigSetting).
KUBERNETES_CONFIG_DNS = "kubernetes-config-service-name"
MOUNTED_CONFIG = "kubernetes-mounted-config"
# A service named on the command line a unit runs (CommandArgument).
COMPOSE_ARGUMENT_DNS = "compose-argument-service-name"
KUBERNETES_ARGUMENT_DNS = "kubernetes-argument-service-name"
# A service named by an address literal in the code a unit builds.
COMPOSE_CODE_DNS = "compose-code-service-name"
KUBERNETES_CODE_DNS = "kubernetes-code-service-name"
# The namespace label of a host whose namespace the program that builds the
# objects does not fix (an installer's ctx.Namespace): the workload's own,
# as the objects' unfixed namespaces are all dropped alike.
_UNFIXED_LABEL = "deepthought-unfixed-namespace"

_WORKLOADS = {
    "Deployment": ("spec", "template"),
    "StatefulSet": ("spec", "template"),
    "DaemonSet": ("spec", "template"),
    "ReplicaSet": ("spec", "template"),
    "Job": ("spec", "template"),
    "CronJob": ("spec", "jobTemplate", "spec", "template"),
    "Pod": (),
}
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)|\$([A-Za-z_][A-Za-z0-9_]*)")
_HOST = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$")


@dataclass(frozen=True)
class Place:
    """Where text is written: a repository file and a one-based line (None
    when only the file is known)."""

    file: str
    line: int | None = None

    def __str__(self):
        return self.file if self.line is None else f"{self.file}:{self.line}"


@dataclass(frozen=True)
class EnvSetting:
    """One environment variable a deployment unit sets."""

    unit: tuple  # (component kind, manifest, component name)
    name: str
    value: str | None  # the literal value; None when not literal
    # valueFrom of a Kubernetes env item: "fieldRef:status.hostIP",
    # "secretKeyRef:name/key", "configMapKeyRef:name/key".
    value_from: str | None
    container: str | None
    name_at: tuple  # Places
    value_at: tuple  # Places
    rule: str
    namespace: str | None = None  # Kubernetes: the workload's namespace


@dataclass(frozen=True)
class ConfigSetting:
    """A text value of a configuration file that a ConfigMap carries and a
    Kubernetes workload mounts: the file's text, or one string of it when
    it is JSON or YAML (``path`` names it, as ``a.b[0].c``)."""

    unit: tuple  # (component kind, manifest, component name)
    config_map: str
    key: str
    path: str
    value: str
    value_at: tuple  # Places of the ConfigMap
    rule: str
    namespace: str | None = None

    @property
    def name(self):
        return f"{self.config_map}/{self.key}" + (f" {self.path}" if self.path else "")

    @property
    def name_at(self):
        return self.value_at


@dataclass(frozen=True)
class CommandArgument:
    """An argument of the command line a deployment unit runs that is an
    address: a Compose service's ``command`` or ``entrypoint``, a Kubernetes
    container's ``command`` or ``args``. ``option`` is the option it is the
    value of (``--upstream=URL``, ``--upstream URL``), None for a positional
    argument."""

    unit: tuple  # (component kind, manifest, component name)
    container: str | None
    field: str  # command, args or entrypoint
    position: int
    option: str | None
    value: str
    value_at: tuple  # Places
    namespace: str | None = None

    @property
    def name(self):
        return f"{self.field}[{self.position}]" + (
            f" {self.option}" if self.option else ""
        )

    @property
    def name_at(self):
        return self.value_at


def _addresses(items, at=None):
    """(position, option, value) of each command-line argument whose value
    names an address (a URL, ``host:port`` or a dotted host): the argument,
    or what follows ``=`` in ``-o=value``; an argument after an option
    written without ``=`` is that option's value. An argument holding a
    shell script (``sh -c "..."``) is read word by word, at its own
    position. A value using a shell variable is left out."""
    import shlex

    for position, item in enumerate(items):
        if not isinstance(item, str):
            continue
        where = position if at is None else at
        if at is None and re.search(r"\s", item.strip()):
            try:
                words = shlex.split(item, comments=True)
            except ValueError:
                words = item.split()
            yield from _addresses(words, where)
            continue
        option, value = None, item
        if item.startswith("-") and "=" in item:
            option, _, value = item.partition("=")
        elif position and str(items[position - 1]).startswith("-"):
            previous = str(items[position - 1])
            option = previous if "=" not in previous else None
        if "$" in value or value.startswith("-"):
            continue
        if hosts(value, qualified=True):
            yield where, option, value


def _command_items(value):
    """A command as a list of arguments: a list as written, a string split
    as a shell would (None when it cannot be)."""
    import shlex

    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, (str, int, float))]
    if isinstance(value, str):
        try:
            return shlex.split(value)
        except ValueError:
            return None
    return None


def compose_arguments(root, project):
    """CommandArguments of the services of a Compose project: the
    ``command`` and ``entrypoint`` the last file of the project that writes
    one gives (a later file replaces them)."""
    root = Path(root)
    documents = {
        file: (_load_nodes(root / file) or [None])[0] for file in project.files
    }
    found = []
    for service in project.services:
        for field in ("entrypoint", "command"):
            written = None
            for file in project.files:
                node = _child(
                    _node_path(documents.get(file), ("services", service.name)),
                    field,
                )
                if node is not None:
                    written = (file, node)
            if written is None:
                continue
            file, node = written
            import yaml

            try:
                value = yaml.safe_load(yaml.serialize(node))
            except (yaml.YAMLError, ValueError):
                continue
            items = _command_items(value)
            if not items:
                continue
            lines = [_line(i) for i in _items(node)] if isinstance(value, list) else []
            for position, option, text in _addresses(items):
                line = lines[position] if position < len(lines) else _line(node)
                found.append(
                    CommandArgument(
                        ("compose_service", project.file, service.name),
                        None,
                        field,
                        position,
                        option,
                        text,
                        (Place(file, line),),
                    )
                )
    return list(dict.fromkeys(found))


def kubernetes_arguments(manifest, documents, place):
    """CommandArguments of the containers of Kubernetes documents declared
    under ``manifest``. ``place(index, path)`` gives the Places of the
    argument at ``path`` of a document."""
    found = []
    for index, document, kind, label, namespace, template, prefix in _workloads(
        documents
    ):
        for key, position, container in _containers(template):
            for field in ("command", "args"):
                items = container.get(field)
                if not isinstance(items, list):
                    continue
                for offset, option, text in _addresses(
                    [str(i) if isinstance(i, (int, float)) else i for i in items]
                ):
                    path = (*prefix, "spec", key, position, field, offset)
                    found.append(
                        CommandArgument(
                            ("k8s_workload", manifest, label),
                            container.get("name")
                            if isinstance(container.get("name"), str)
                            else None,
                            field,
                            offset,
                            option,
                            text,
                            tuple(dict.fromkeys(place(index, path))),
                            namespace,
                        )
                    )
    return list(dict.fromkeys(found))


@dataclass(frozen=True)
class CodeAddress:
    """A string literal of the source a deployment unit builds that is an
    address: a URL or connection URI (``postgres://u:p@db/app``) or
    ``host:port``."""

    unit: tuple  # (component kind, manifest, component name)
    file: str
    line: int
    value: str
    namespace: str | None = None

    @property
    def name(self):
        return f"{self.file}:{self.line}"

    @property
    def name_at(self):
        return (Place(self.file, self.line),)

    @property
    def value_at(self):
        return self.name_at


# Source files whose string literals are read, and the directories left out
# (dependencies, build output, hidden folders).
_CODE_SUFFIXES = (
    ".py",
    ".go",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
)
_CODE_SKIPPED = frozenset({"node_modules", "vendor", "dist", "build", "__pycache__"})
# A quoted literal that is a URL or connection URI, or host:port with an
# optional path.
_ADDRESS_LITERAL = re.compile(
    r"""(["'`])((?:[a-z][a-z0-9+.-]*://[^"'`\s$]+)|(?:[a-z0-9][-a-z0-9.]*:\d{1,5}(?:/[^"'`\s$]*)?))\1"""
)


def code_addresses(root, components):
    """CodeAddresses of the source files each deployment unit builds (its
    build context: a Compose service's, a workload's Skaffold artifact's),
    each file read for the units of the nearest context above it; test
    files (``source_roles``) are left out."""
    from deepthought.core.source_roles import source_roles

    root = Path(root)
    contexts = {}
    for component in components:
        if component.kind not in ("compose_service", "k8s_workload"):
            continue
        if component.context is None:
            continue
        contexts.setdefault(component.context, []).append(component)
    if not contexts:
        return []
    found = []
    for path in sorted(root.rglob("*")):
        if path.suffix not in _CODE_SUFFIXES or not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(
            part.startswith(".") or part in _CODE_SKIPPED
            for part in relative.parts[:-1]
        ):
            continue
        # Tests do not run in the deployed unit.
        if "test" in source_roles(relative.as_posix()):
            continue
        parts = relative.parts[:-1]
        units = next(
            (
                contexts["/".join(parts[:end])]
                for end in range(len(parts), -1, -1)
                if "/".join(parts[:end]) in contexts
            ),
            None,
        )
        if not units:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "://" not in text and ":" not in text:
            continue
        for match in _ADDRESS_LITERAL.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            for unit in units:
                found.append(
                    CodeAddress(
                        (unit.kind, unit.manifest, unit.name),
                        relative.as_posix(),
                        line,
                        match.group(2),
                        unit.namespace,
                    )
                )
    return found


@dataclass(frozen=True)
class ServiceReference:
    """A setting whose value names another service of its deployment."""

    setting: EnvSetting
    target: tuple  # (component kind, manifest, component name)
    host: str
    rule: str
    # The value is a bare word: no scheme, port or dot says it is an address.
    bare: bool = False


def _path(value, keys):
    for key in keys:
        if isinstance(key, int):
            value = value[key] if isinstance(value, list) and key < len(value) else None
        else:
            value = value.get(key) if isinstance(value, dict) else None
    return value


def _known(value):
    return None if value is None or PLACEHOLDER in value else value


# -- YAML with lines ---------------------------------------------------------


def _load_nodes(path):
    """The documents of a YAML file as PyYAML nodes, or []."""
    import yaml

    try:
        text = path.read_text(encoding="utf-8")
        return [n for n in yaml.compose_all(text, Loader=yaml.SafeLoader)]
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
        return []


def _child(node, key):
    """The value node under a mapping key, or None."""
    if (
        node is None
        or not hasattr(node, "value")
        or node.tag != "tag:yaml.org,2002:map"
    ):
        return None
    for k, v in node.value:
        if getattr(k, "value", None) == key:
            return v
    return None


def _items(node):
    if node is None or node.tag != "tag:yaml.org,2002:seq":
        return []
    return list(node.value)


def _scalar(node):
    if node is None or node.tag in ("tag:yaml.org,2002:map", "tag:yaml.org,2002:seq"):
        return None
    return node.value


def _line(node):
    return node.start_mark.line + 1


def _node_path(node, keys):
    for key in keys:
        node = _child(node, key)
    return node


# -- Compose -----------------------------------------------------------------


def _dotenv_lines(path):
    """{variable: (line, raw value)} of a .env file."""
    found = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return found
    for number, text in enumerate(lines, 1):
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=(.*)$", text)
        if match:
            found[match.group(1)] = (number, match.group(2))
    return found


def _variables_at(names, dotenv, file):
    """Places in a .env file of the variables named and of those their
    values use."""
    places, seen, queue = [], set(), list(names)
    while queue:
        name = queue.pop(0)
        if name in seen or name not in dotenv:
            continue
        seen.add(name)
        line, raw = dotenv[name]
        places.append(Place(file, line))
        queue += [a or b for a, b in _VARIABLE.findall(raw)]
    return places


def _compose_entries(node):
    """{name: (name line, raw value or None)} of a service's environment
    node, list or mapping form."""
    found = {}
    if node is None:
        return found
    if node.tag == "tag:yaml.org,2002:map":
        for k, v in node.value:
            value = _scalar(v)
            found[k.value] = (_line(k), None if v.tag.endswith(":null") else value)
    else:
        for item in _items(node):
            text = _scalar(item)
            if text is None:
                continue
            name, equals, value = text.partition("=")
            found[name.strip()] = (_line(item), value if equals else None)
    return found


def compose_settings(root, project):
    """EnvSettings of a Compose project (deploy_facts.ComposeProject)."""
    root = Path(root)
    directory = str(PurePosixPath(project.file).parent)
    directory = "" if directory == "." else directory
    dotenv_file = f"{directory}/.env" if directory else ".env"
    dotenv = _dotenv_lines(root / dotenv_file)
    documents = {
        file: (_load_nodes(root / file) or [None])[0] for file in project.files
    }
    settings = []
    for service in project.services:
        written = []  # (file, line, raw value)
        env_files = []
        for file in project.files:
            node = _node_path(documents.get(file), ("services", service.name))
            entries = _compose_entries(_child(node, "environment"))
            for name, (line, raw) in entries.items():
                written.append((name, file, line, raw))
            env_file = _child(node, "env_file")
            for item in [env_file] if _scalar(env_file) else _items(env_file):
                path = _scalar(item) if _scalar(item) else _scalar(_child(item, "path"))
                if path:
                    base = PurePosixPath(file).parent
                    target = (base / path).as_posix()
                    env_files.append(target[2:] if target.startswith("./") else target)
        for name, value in service.environment:
            name_at, value_at, rule = [], [], COMPOSE
            for key, file, line, raw in written:
                if key != name:
                    continue
                name_at.append(Place(file, line))
                if raw is None:
                    value_at += _variables_at([name], dotenv, dotenv_file)
                else:
                    used = [a or b for a, b in _VARIABLE.findall(raw)]
                    if used:
                        value_at += _variables_at(used, dotenv, dotenv_file)
                    else:
                        value_at.append(Place(file, line))
            if not name_at:
                for env_file in env_files:
                    lines = _dotenv_lines(root / env_file)
                    if name in lines:
                        name_at.append(Place(env_file, lines[name][0]))
                        value_at.append(Place(env_file, lines[name][0]))
                        rule = COMPOSE_ENV_FILE
            if not name_at:
                continue
            settings.append(
                EnvSetting(
                    ("compose_service", project.file, service.name),
                    name,
                    _known(value),
                    None,
                    None,
                    tuple(dict.fromkeys(name_at)),
                    tuple(dict.fromkeys(value_at)),
                    rule,
                )
            )
    return settings


# -- Kubernetes --------------------------------------------------------------


def _value_from(item):
    source = item.get("valueFrom")
    if not isinstance(source, dict) or len(source) != 1:
        return None
    kind, ref = next(iter(source.items()))
    if not isinstance(ref, dict):
        return kind
    if "fieldPath" in ref:
        return f"{kind}:{ref['fieldPath']}"
    if "resource" in ref:
        return f"{kind}:{ref['resource']}"
    return f"{kind}:{ref.get('name', '')}/{ref.get('key', '')}"


def _literal(item):
    value = item.get("value")
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return str(value)
    return value if isinstance(value, str) else None


def _workloads(documents):
    """(document index, document, kind, label, namespace, pod template)."""
    for index, document in enumerate(documents):
        if not isinstance(document, dict) or not isinstance(
            document.get("apiVersion"), str
        ):
            continue
        kind = document.get("kind")
        if kind not in _WORKLOADS:
            continue
        name = _path(document, ("metadata", "name"))
        if not isinstance(name, str) or not name or "{{" in name:
            continue
        namespace = _path(document, ("metadata", "namespace"))
        namespace = namespace if isinstance(namespace, str) and namespace else None
        label = "/".join(p for p in (kind, namespace, name) if p)
        template = document if kind == "Pod" else _path(document, _WORKLOADS[kind])
        yield index, document, kind, label, namespace, template or {}, _WORKLOADS[kind]


def _containers(template):
    for key in ("initContainers", "containers"):
        found = _path(template, ("spec", key))
        for position, container in enumerate(found if isinstance(found, list) else []):
            if isinstance(container, dict):
                yield key, position, container


def kubernetes_settings(manifest, documents, locate):
    """EnvSettings of Kubernetes documents declared under ``manifest``.
    ``locate(index, document, path, item)`` gives (name places, value
    places, rule) of the env item at ``path`` of a document."""
    settings = []
    for index, document, kind, label, namespace, template, prefix in _workloads(
        documents
    ):
        for key, position, container in _containers(template):
            env = container.get("env")
            for offset, item in enumerate(env if isinstance(env, list) else []):
                if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                    continue
                path = (*prefix, "spec", key, position, "env", offset)
                name_at, value_at, rule = locate(index, document, path, item)
                settings.append(
                    EnvSetting(
                        ("k8s_workload", manifest, label),
                        item["name"],
                        _literal(item),
                        _value_from(item),
                        container.get("name")
                        if isinstance(container.get("name"), str)
                        else None,
                        tuple(dict.fromkeys(name_at)),
                        tuple(dict.fromkeys(value_at)),
                        rule,
                        namespace,
                    )
                )
    return settings


def _strings(value, path=""):
    """(path, text) of each string, number and boolean in a parsed JSON or
    YAML value (``true``, ``8080`` as YAML writes them)."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, bool):
        yield path, "true" if value else "false"
    elif isinstance(value, (int, float)):
        yield path, str(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield from _strings(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for position, item in enumerate(value):
            yield from _strings(item, f"{path}[{position}]")


def _config_values(text):
    """(path, text) of each value of a configuration file: its scalars when
    it is a JSON or YAML mapping or list, else the whole text that names a
    host."""
    import yaml

    try:
        # The JSON a Go program writes escapes PLACEHOLDER as \u0000, which
        # YAML does not read raw.
        parsed = yaml.safe_load(text.replace(PLACEHOLDER, _UNFIXED_LABEL))
    except (yaml.YAMLError, ValueError):
        parsed = None
    if isinstance(parsed, (dict, list)):
        return [
            (path, value.replace(PLACEHOLDER, _UNFIXED_LABEL))
            for path, value in _strings(parsed)
            if path
        ]
    text = text.replace(PLACEHOLDER, _UNFIXED_LABEL)
    return [("", text)] if hosts(text, qualified=True) else []


def mounted_settings(manifest, documents, place):
    """ConfigSettings of the ConfigMaps the Kubernetes workloads of
    ``documents`` (declared under ``manifest``) mount as volumes, from a
    ConfigMap of the same documents and namespace. ``place(index)`` gives
    the Places of a document."""
    maps = {}
    for index, document in enumerate(documents):
        if isinstance(document, dict) and document.get("kind") == "ConfigMap":
            name = _path(document, ("metadata", "name"))
            namespace = _path(document, ("metadata", "namespace")) or None
            if isinstance(name, str) and name:
                maps[(namespace, name)] = (index, document)
    if not maps:
        return []
    settings = []
    for _, _, _, label, namespace, template, _ in _workloads(documents):
        mounted = {
            mount.get("name")
            for _, _, container in _containers(template)
            for mount in (container.get("volumeMounts") or ())
            if isinstance(mount, dict)
        }
        volumes = _path(template, ("spec", "volumes"))
        for volume in volumes if isinstance(volumes, list) else ():
            if not isinstance(volume, dict) or volume.get("name") not in mounted:
                continue
            sources = [volume.get("configMap")] + [
                source.get("configMap")
                for source in _path(volume, ("projected", "sources")) or ()
                if isinstance(source, dict)
            ]
            for source in sources:
                if not isinstance(source, dict):
                    continue
                found = maps.get((namespace, source.get("name")))
                if found is None:
                    continue
                index, document = found
                data = document.get("data")
                data = data if isinstance(data, dict) else {}
                items = source.get("items")
                keys = (
                    [i.get("key") for i in items if isinstance(i, dict)]
                    if isinstance(items, list)
                    else sorted(data)
                )
                for key in keys:
                    text = data.get(key)
                    if not isinstance(text, str):
                        continue
                    for path, value in _config_values(text):
                        settings.append(
                            ConfigSetting(
                                ("k8s_workload", manifest, label),
                                source["name"],
                                key,
                                path,
                                value,
                                tuple(dict.fromkeys(place(index))),
                                MOUNTED_CONFIG,
                                namespace,
                            )
                        )
    return list(dict.fromkeys(settings))


def manifest_locator(file, nodes):
    """locate for a plain manifest file whose documents' nodes are given."""

    def locate(index, document, path, item):
        node = nodes[index] if index < len(nodes) else None
        node = _node_path_indexed(node, path)
        if node is None:
            return [Place(file)], [Place(file)] if "value" in item else [], KUBERNETES
        name, value = _child(node, "name"), _child(node, "value")
        value = value or _child(node, "valueFrom")
        return (
            [Place(file, _line(name) if name is not None else _line(node))],
            [Place(file, _line(value))] if value is not None else [],
            KUBERNETES,
        )

    return locate


def _node_path_indexed(node, path):
    for key in path:
        if node is None:
            return None
        if isinstance(key, int):
            items = _items(node)
            node = items[key] if key < len(items) else None
        else:
            node = _child(node, key)
    return node


def helm_locator(rendering):
    """locate for a rendered chart: the values defaults its fields hold,
    else the template of the document."""

    def places(origin):
        return [Place(v.file, v.line) for v in origin.values]

    def locate(index, document, path, item):
        template = (
            rendering.templates[index] if index < len(rendering.templates) else ""
        )
        fallback = (
            [Place(template)] if template and not template.startswith("/") else []
        )
        name = rendering.origin(index, (*path, "name"))
        value = rendering.origin(index, (*path, "value"))
        if value is None and "valueFrom" in item:
            value = next(
                (
                    o
                    for o in rendering.origins.get(index, ())
                    if o.path[: len(path) + 1] == (*path, "valueFrom")
                ),
                None,
            )
        name_at = places(name) if name else fallback
        value_at = places(value) if value else []
        if value is None or value.partial:
            value_at += fallback if ("value" in item or "valueFrom" in item) else []
        return name_at, value_at, HELM_VALUES if name else HELM_TEMPLATE

    return locate


def kustomize_locator(root, rendering, inputs):
    """locate for a kustomization: the env items of the same container in
    the files kustomize read that declare the object (kind and name)."""
    cache = {}

    def nodes_of(file):
        if file not in cache:
            cache[file] = _load_nodes(Path(root) / file)
        return cache[file]

    def locate(index, document, path, item):
        kind = document.get("kind")
        name = _path(document, ("metadata", "name"))
        container = _path(document, path[:-2])
        container_name = container.get("name") if isinstance(container, dict) else None
        name_at, value_at = [], []
        for file in sorted(inputs):
            for node in nodes_of(file):
                if _scalar(_child(node, "kind")) != kind:
                    continue
                if _scalar(_node_path(node, ("metadata", "name"))) != name:
                    continue
                template = _node_path(node, _WORKLOADS.get(kind, ()))
                for key in ("initContainers", "containers"):
                    for c in _items(_node_path(template, ("spec", key))):
                        if _scalar(_child(c, "name")) != container_name:
                            continue
                        for e in _items(_child(c, "env")):
                            if _scalar(_child(e, "name")) == item["name"]:
                                name_at.append(Place(file, _line(_child(e, "name"))))
                                v = _child(e, "value") or _child(e, "valueFrom")
                                if v is not None:
                                    value_at.append(Place(file, _line(v)))
        if not name_at:
            name_at = [Place(rendering.source)]
        return name_at, value_at, KUSTOMIZE

    return locate


# -- Services named by values -------------------------------------------------


def hosts(value, qualified=False):
    """The host names a literal value names: a URL's host, ``host:port``, a
    bare host, or each item of a comma- or space-separated list of these.
    ``qualified`` leaves out a bare host without a dot, which in free text
    (a configuration file's labels and help strings) is a word, not an
    address."""
    from urllib.parse import urlsplit

    found = []
    for token in re.split(r"[,\s]+", value.strip()):
        if not token:
            continue
        if qualified and "://" not in token and "." not in token.split(":", 1)[0]:
            if not re.fullmatch(r"[^:/]+:\d+", token):
                continue
        if "://" in token:
            try:
                host = urlsplit(token).hostname
            except ValueError:
                continue
        else:
            host = token.split("/", 1)[0]
            head, colon, port = host.rpartition(":")
            if colon and port.isdigit():
                host = head
        if host and _HOST.match(host.lower()) and not host.replace(".", "").isdigit():
            found.append(host.lower())
    return found


def service_references(settings, services):
    """ServiceReferences of the settings. ``services`` are (kind, manifest,
    name, namespace, Compose service name or Kubernetes Service name) of
    every Compose service and Kubernetes Service."""
    compose, kubernetes = {}, {}
    for kind, manifest, name, namespace, short in services:
        if kind == "compose_service":
            compose.setdefault(manifest, {})[short] = (kind, manifest, name)
        elif kind == "k8s_service":
            directory = str(PurePosixPath(manifest).parent)
            kubernetes.setdefault(directory, []).append(
                ((kind, manifest, name), short, namespace)
            )
    found = []
    for setting in settings:
        if setting.value is None:
            continue
        kind, manifest, unit = setting.unit
        argument = isinstance(setting, CommandArgument)
        literal = isinstance(setting, CodeAddress)
        variable = isinstance(setting, EnvSetting)
        addresses = set(hosts(setting.value, qualified=True))
        for host in hosts(setting.value, qualified=not variable):
            bare = host not in addresses
            if kind == "compose_service":
                target = compose.get(manifest, {}).get(host)
                if target is not None and target[2] != unit:
                    found.append(
                        ServiceReference(
                            setting,
                            target,
                            host,
                            COMPOSE_CODE_DNS
                            if literal
                            else COMPOSE_ARGUMENT_DNS
                            if argument
                            else COMPOSE_BARE_DNS
                            if bare
                            else COMPOSE_DNS,
                            bare,
                        )
                    )
                continue
            directory = str(PurePosixPath(manifest).parent)
            parts = host.split(".")
            if len(parts) > 2 and parts[2:] not in (
                ["svc"],
                ["svc", "cluster", "local"],
            ):
                continue
            for target, short, namespace in kubernetes.get(directory, []):
                if parts[0] != short:
                    continue
                wanted = parts[1] if len(parts) > 1 else setting.namespace
                if wanted == _UNFIXED_LABEL:
                    wanted = setting.namespace
                if (namespace or None) == (wanted or None) or (
                    len(parts) > 1 and namespace is None and wanted == "default"
                ):
                    found.append(
                        ServiceReference(
                            setting,
                            target,
                            host,
                            KUBERNETES_CODE_DNS
                            if literal
                            else KUBERNETES_ARGUMENT_DNS
                            if argument
                            else KUBERNETES_CONFIG_DNS
                            if isinstance(setting, ConfigSetting)
                            else KUBERNETES_BARE_DNS
                            if bare
                            else KUBERNETES_DNS,
                            bare,
                        )
                    )
    return found


# -- All of a repository ------------------------------------------------------


def repository_settings(root, facts, manifests):
    """EnvSettings of every Compose project, rendering and plain manifest.
    ``manifests`` are the plain Kubernetes manifest files read on their own
    (repository-relative)."""
    root = Path(root)
    settings = []
    for project in sorted(facts.compose, key=lambda p: p.file):
        settings += compose_settings(root, project)
    for rendering in sorted(facts.renderings, key=lambda r: r.source):
        if rendering.tool == "helm":
            locate = helm_locator(rendering)
        else:
            directory = str(PurePosixPath(rendering.source).parent)
            directory = "" if directory == "." else directory
            inputs = {
                f
                for f in facts.inputs
                if f.endswith((".yaml", ".yml"))
                and (not directory or f.startswith(directory + "/"))
                and f != rendering.source
            }
            locate = kustomize_locator(root, rendering, inputs)
        settings += kubernetes_settings(
            rendering.source, list(rendering.documents), locate
        )
    import yaml

    for file in sorted(manifests):
        nodes = _load_nodes(root / file)
        try:
            documents = list(
                yaml.safe_load_all((root / file).read_text(encoding="utf-8"))
            )
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
            continue
        settings += kubernetes_settings(file, documents, manifest_locator(file, nodes))
    return settings


def repository_configs(root, facts, manifests):
    """ConfigSettings of every rendering and plain manifest (see
    ``repository_settings``), placed at the ConfigMap: its template in a
    chart, the kustomization, or its document in a manifest."""
    root = Path(root)
    settings = []
    for rendering in sorted(facts.renderings, key=lambda r: r.source):

        def place(index, rendering=rendering):
            template = (
                rendering.templates[index]
                if rendering.tool == "helm" and index < len(rendering.templates)
                else ""
            )
            if template and not template.startswith("/"):
                return [Place(template)]
            return [Place(rendering.source)]

        settings += mounted_settings(rendering.source, list(rendering.documents), place)
    import yaml

    for file in sorted(manifests):
        nodes = _load_nodes(root / file)
        try:
            documents = list(
                yaml.safe_load_all((root / file).read_text(encoding="utf-8"))
            )
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
            continue

        def place(index, file=file, nodes=nodes):
            node = nodes[index] if index < len(nodes) else None
            return [Place(file, _line(node) if node is not None else None)]

        settings += mounted_settings(file, documents, place)
    return settings


def repository_arguments(root, facts, manifests):
    """CommandArguments of every Compose project, rendering and plain
    manifest (see ``repository_settings``): placed at the argument's line
    in a manifest or Compose file, at the values default a chart's argument
    holds, else at the template or kustomization."""
    root = Path(root)
    found = []
    for project in sorted(facts.compose, key=lambda p: p.file):
        found += compose_arguments(root, project)
    for rendering in sorted(facts.renderings, key=lambda r: r.source):

        def place(index, path, rendering=rendering):
            if rendering.tool == "helm":
                origin = rendering.origin(index, path)
                if origin is not None and origin.values:
                    return [Place(v.file, v.line) for v in origin.values]
                template = (
                    rendering.templates[index]
                    if index < len(rendering.templates)
                    else ""
                )
                if template and not template.startswith("/"):
                    return [Place(template)]
            return [Place(rendering.source)]

        found += kubernetes_arguments(
            rendering.source, list(rendering.documents), place
        )
    import yaml

    for file in sorted(manifests):
        nodes = _load_nodes(root / file)
        try:
            documents = list(
                yaml.safe_load_all((root / file).read_text(encoding="utf-8"))
            )
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
            continue

        def place(index, path, file=file, nodes=nodes):
            node = nodes[index] if index < len(nodes) else None
            node = _node_path_indexed(node, path)
            return [Place(file, _line(node) if node is not None else None)]

        found += kubernetes_arguments(file, documents, place)
    return found


def go_arguments(objects):
    """CommandArguments of the Kubernetes objects Go code builds, placed
    where each object is built."""
    found = []
    for manifest, items in sorted(objects.items()):

        def place(index, path, items=items):
            return [Place(items[index][0].file, items[index][0].line)]

        found += kubernetes_arguments(
            manifest, [document for _, document in items], place
        )
    return found


GO_KUBERNETES = "go-kubernetes-env"


def go_settings(objects):
    """EnvSettings of the Kubernetes objects Go code builds
    (``deployments.go_kubernetes``: {manifest: [(GoObject, document)]}),
    placed where each object is built."""
    settings = []
    for manifest, items in sorted(objects.items()):
        documents = [document for _, document in items]

        def locate(index, document, path, item, items=items):
            place = [Place(items[index][0].file, items[index][0].line)]
            return place, place if "value" in item else [], GO_KUBERNETES

        settings += kubernetes_settings(manifest, documents, locate)
    return settings


def go_configs(objects):
    """ConfigSettings of the Kubernetes objects Go code builds, placed where
    the ConfigMap is built."""
    settings = []
    for manifest, items in sorted(objects.items()):
        documents = [document for _, document in items]

        def place(index, items=items):
            return [Place(items[index][0].file, items[index][0].line)]

        settings += mounted_settings(manifest, documents, place)
    return settings


__all__ = [
    "CodeAddress",
    "CommandArgument",
    "ConfigSetting",
    "EnvSetting",
    "Place",
    "ServiceReference",
    "code_addresses",
    "compose_settings",
    "deploy_facts",
    "go_arguments",
    "go_configs",
    "go_settings",
    "hosts",
    "kubernetes_settings",
    "mounted_settings",
    "repository_arguments",
    "repository_configs",
    "repository_settings",
    "service_references",
]
