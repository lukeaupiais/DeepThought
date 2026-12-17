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
import re
import shlex
from pathlib import Path, PurePosixPath
import posixpath

from .dependencies import Dependency, join_directory
from .manifests import Component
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


def compose_declarations(facts, root=None):
    """{Compose file: (services, depends_on declarations)} for every Compose
    file a project read as its first or override file, and {Compose file:
    message} for the files of projects the loader could not load. With the
    repository ``root``, a service that builds an image also gets the
    mounted code its image's command runs (mounted_runs)."""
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
                    dockerfile=service.dockerfile
                    if service.context is not None
                    else None,
                    runs=mounted_runs(service, root),
                    profiles=tuple(sorted(service.profiles)),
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


_SHELLS = frozenset({"sh", "bash", "ash", "dash", "zsh"})
# Package managers whose script commands (``npm run dev``, ``pnpm dev``)
# run the package in the working directory, or the one an option names.
_PACKAGE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_PACKAGE_DIRECTORY_OPTIONS = frozenset({"--prefix", "-C", "--dir", "--cwd"})
# Python servers given ``module:app``.
_PYTHON_SERVERS = frozenset({"uvicorn", "gunicorn", "hypercorn", "daphne"})
_SEPARATORS = frozenset({"&&", "||", ";", "|", "&", "(", ")"})
_VARIABLE = re.compile(r"\$\$?(?:\{(\w+)\}|(\w+))")


def _commands(words):
    """The simple commands a container's entrypoint and command run, as
    word lists: a shell's ``-c`` script split at its separators, else the
    words themselves."""
    if len(words) >= 3 and posixpath.basename(words[0]) in _SHELLS:
        if words[1] == "-c" or (words[1].startswith("-") and "c" in words[1]):
            script = words[2]
        else:
            return [list(words)]
    else:
        return [list(words)]
    lexer = shlex.shlex(script.replace("\n", ";"), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    commands, current = [], []
    try:
        for token in lexer:
            if token in _SEPARATORS or set(token) <= set("&|;()"):
                if current:
                    commands.append(current)
                current = []
            else:
                current.append(token)
    except ValueError:
        return []
    if current:
        commands.append(current)
    return commands


def _expand(word, variables):
    """The values a word can take, through the script's assignments; None
    when it names a variable the script does not set."""
    names = [a or b for a, b in _VARIABLE.findall(word)]
    if not names:
        return [word]
    if any(name not in variables for name in names):
        return None
    found = [word]
    for name in names:
        found = [
            re.sub(r"\$\$?(?:\{%s\}|%s\b)" % (name, name), lambda _, v=v: v, w)
            for w in found
            for v in sorted(variables[name])
        ]
    return found


def _run_targets(command, cwd):
    """(container directory, package kind) of each directory one simple
    command runs code from: the
    package of ``go run PATH``, ``python -m MODULE`` or ``python FILE``,
    ``node FILE``, ``uvicorn MODULE:app``, or a package manager's script in
    the working directory."""
    if not command:
        return []
    tool = posixpath.basename(command[0])
    rest = command[1:]
    found = []

    def at(path):
        if path.startswith("/"):
            return posixpath.normpath(path)
        if cwd is None:
            return None
        return posixpath.normpath(posixpath.join(cwd, path))

    plain = [w for w in rest if not w.startswith("-")]
    if tool == "go" and plain[:1] == ["run"]:
        for word in rest[rest.index("run") + 1 :]:
            if word.startswith("-"):
                continue
            if word.startswith((".", "/")):
                found.append(
                    (
                        at(posixpath.dirname(word) if word.endswith(".go") else word),
                        "go_module",
                    )
                )
            break
    elif re.fullmatch(r"python[0-9.]*", tool):
        if "-m" in rest and rest.index("-m") + 1 < len(rest):
            module = rest[rest.index("-m") + 1]
            if module in _PYTHON_SERVERS:
                # ``python -m uvicorn app:api`` runs the server's argument.
                return _run_targets(rest[rest.index("-m") + 1 :], cwd)
            if re.fullmatch(r"[A-Za-z_][\w.]*", module):
                found.append((at(module.replace(".", "/")), "python_project"))
        elif plain and plain[0].endswith(".py"):
            found.append((at(posixpath.dirname(plain[0]) or "."), "python_project"))
    elif tool in _PYTHON_SERVERS:
        for word in plain:
            match = re.fullmatch(r"([A-Za-z_][\w.]*):[A-Za-z_]\w*(?:\(\))?", word)
            if match:
                found.append((at(match.group(1).replace(".", "/")), "python_project"))
                break
    elif tool in ("node", "tsx", "ts-node"):
        if plain and re.search(r"\.[cm]?[jt]sx?$", plain[0]):
            found.append((at(posixpath.dirname(plain[0]) or "."), "node_package"))
    elif tool in _PACKAGE_MANAGERS:
        directory = "."
        for option, value in zip(rest, rest[1:]):
            if option in _PACKAGE_DIRECTORY_OPTIONS:
                directory = value
        if plain and plain[0] not in ("install", "i", "ci", "add"):
            found.append((at(directory), "node_package"))
    return [(path, kind) for path, kind in found if path is not None]


def _image_command(root, context, dockerfile):
    """(ENTRYPOINT words, CMD words, WORKDIR, copies) of the stage a
    Dockerfile builds last, a stage it starts FROM giving what it does not
    set; copies are (repository path, container path) of what it COPYs or
    ADDs from the build context. None when the Dockerfile cannot be read."""
    from deepthought.analysis.tools.service_contracts.environment.deployed import (
        _image_path,
        _instructions,
        _words,
    )

    try:
        text = (Path(root) / dockerfile).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    stages, state = {}, None
    for instruction, arguments in _instructions(text):
        words = _words(arguments)
        if instruction == "FROM":
            base = stages.get(words[0].lower()) if words else None
            state = dict(base) if base else {"workdir": "/", "copies": ()}
            if len(words) >= 3 and words[1].upper() == "AS":
                stages[words[2].lower()] = state
            continue
        if state is None:
            continue
        if instruction in ("ENTRYPOINT", "CMD"):
            exec_form = arguments.strip().startswith("[")
            state[instruction] = words if exec_form else ["/bin/sh", "-c", arguments]
            if instruction == "ENTRYPOINT":
                state.pop("CMD", None)
        elif instruction == "WORKDIR" and words:
            state["workdir"] = _image_path(state["workdir"], words[0])
        elif instruction in ("COPY", "ADD"):
            if any(w.startswith("--from=") for w in words):
                continue
            plain = [w for w in words if not w.startswith("--")]
            if len(plain) < 2:
                continue
            *sources, target = plain
            into = _image_path(state["workdir"], target)
            copies = list(state["copies"])
            for source in sources:
                if any(c in source for c in "*?[$") or "://" in source:
                    continue
                source = source.strip("/").removeprefix("./")
                path = "/".join(p for p in (context, source) if p and p != ".")
                if (Path(root) / path).is_file() and (
                    target.endswith("/") or len(sources) > 1
                ):
                    held = posixpath.join(into, posixpath.basename(source))
                else:
                    held = into
                copies.append((path, held))
            state["copies"] = tuple(copies)
    if state is None:
        return None
    return (
        state.get("ENTRYPOINT"),
        state.get("CMD"),
        state["workdir"],
        state["copies"],
    )


# Scripts and files a container's command names that are followed, and how
# deep and how large.
_FOLLOWED_DEPTH = 4
_FOLLOWED_FILES = 20
_FOLLOWED_SIZE = 65536


def mounted_runs(service, root=None):
    """(repository directory, mounted directory, package kind) of each
    directory of the repository a Compose service runs code from that a
    bind mount holds: its command (``go run ./cmd/api``, ``npm run dev``,
    ``python -m app``) read through its working directory, ``cd``, the
    script's own variable assignments and the service's environment, at a
    container path a bind mount of a repository directory holds.

    A service that builds an image runs the image's ENTRYPOINT and CMD (as
    Compose's ``entrypoint`` and ``command`` replace them) in its WORKDIR.
    With the repository ``root``, a file the command names that a mount or
    the image's COPY holds (a start script, a watcher's configuration) is
    read as a script in turn, so a generic image running whichever mounted
    directory a variable names (``cd $SERVICE && go run .``) runs the one
    the service's environment sets."""
    binds = [
        (source, target.rstrip("/") or "/")
        for source, target in service.volumes
        if source is not None
        and not source.startswith(("/", "~"))
        and PLACEHOLDER not in source
    ]
    if not binds:
        return ()
    words = [*service.entrypoint, *service.command]
    cwd = service.working_dir
    copies = ()
    if service.context is not None:
        image = (
            _image_command(root, service.context, service.dockerfile)
            if root is not None and service.dockerfile is not None
            else None
        )
        if image is None:
            return ()
        entrypoint, cmd, workdir, copies = image
        if service.entrypoint:
            words = [*service.entrypoint, *service.command]
        else:
            words = [*(entrypoint or ()), *(service.command or cmd or ())]
        cwd = cwd or workdir
    if cwd is not None and (PLACEHOLDER in cwd or not cwd.startswith("/")):
        cwd = None
    variables = {
        name: {value}
        for name, value in service.environment
        if value is not None and PLACEHOLDER not in value
    }
    found, read = [], set()

    def held(path):
        """The repository file a container path holds, or None."""
        for mounts in (binds, copies):
            best = None
            for source, target in mounts:
                if path == target or path.startswith(target.rstrip("/") + "/"):
                    if best is None or len(target) > len(best[1]):
                        best = (source, target)
            if best is not None:
                rest = path[len(best[1]) :].strip("/")
                return join_directory(best[0], rest) if rest else best[0]
        return None

    def follow(word, cwd, variables, depth):
        if root is None or depth >= _FOLLOWED_DEPTH or len(read) >= _FOLLOWED_FILES:
            return
        if not word.startswith(("/", "./", "../")) or "$" in word:
            return
        path = posixpath.normpath(
            word if word.startswith("/") else posixpath.join(cwd or "/", word)
        )
        relative = held(path)
        if relative is None or relative in read:
            return
        file = Path(root) / relative
        try:
            if not file.is_file() or file.stat().st_size > _FOLLOWED_SIZE:
                return
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        read.add(relative)
        # Comment lines (a shebang) would hide the lines joined after them.
        script = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("#")
        )
        walk(_commands(["sh", "-c", script]), cwd, dict(variables), depth + 1)

    def walk(commands, cwd, variables, depth):
        for command in commands:
            cwd = run(command, cwd, variables, depth)

    def run(command, cwd, variables, depth):
        """Reads one simple command; returns the working directory after it."""
        while command and re.fullmatch(r"\w+=.*", command[0]):
            name, _, value = command[0].partition("=")
            values = _expand(value, variables)
            if values is not None:
                variables.setdefault(name, set()).update(values)
            command = command[1:]
        while command and command[0] in ("exec", "env", "nohup"):
            command = command[1:]
        words = []
        for word in command:
            expanded = _expand(word, variables)
            if expanded is None:
                words = None
                break
            words.append(expanded)
        if not words:
            return cwd
        if command[0] == "cd":
            if len(words) > 1 and len(words[1]) == 1:
                target = words[1][0]
                cwd = (
                    posixpath.normpath(target)
                    if target.startswith("/")
                    else posixpath.normpath(posixpath.join(cwd, target))
                    if cwd is not None
                    else None
                )
            return cwd
        variants = [[]]
        for options in words:
            variants = [v + [o] for v in variants for o in options][:16]
        for variant in variants:
            for path, kind in _run_targets(variant, cwd):
                best = None
                for source, target in binds:
                    if path == target or path.startswith(target.rstrip("/") + "/"):
                        if best is None or len(target) > len(best[1]):
                            best = (source, target)
                if best is None:
                    continue
                rest = path[len(best[1]) :].strip("/")
                directory = join_directory(best[0], rest) if rest else best[0]
                if directory is not None:
                    found.append((directory, best[0], kind))
            for word in variant:
                follow(word, cwd, variables, depth)
        return cwd

    walk(_commands(words), cwd, variables, 0)
    return tuple(sorted(set(found)))


def image_name(image):
    """The repository's last path segment, without tag or digest:
    ``registry:5000/team/api:1.2`` is ``api``."""
    image = image.split("@", 1)[0]
    last = image.rsplit("/", 1)[-1]
    return last.split(":", 1)[0] or None


BUILD_CONTEXT = "compose-build-context"
DOCKERFILE_COPIES = "compose-dockerfile-copies"
MOUNTED_RUN = "compose-mounted-run"


def dockerfile_sources(root, context, dockerfile):
    """The repository paths the image a Dockerfile builds holds from its
    build context: what its final stage copies (``COPY`` or ``ADD``) from the
    context, and what the stages it copies from (``COPY --from=stage``)
    copy, in turn. None when the Dockerfile cannot be read, or copies a
    path written with a pattern or a variable (what it holds is not known
    then)."""
    from deepthought.analysis.tools.service_contracts.environment.deployed import (
        _instructions,
        _words,
    )

    try:
        text = (Path(root) / dockerfile).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    stages = []  # (name, [context sources], [stages copied from])
    for instruction, arguments in _instructions(text):
        words = _words(arguments)
        if instruction == "FROM":
            name = (
                words[2].lower()
                if len(words) >= 3 and words[1].upper() == "AS"
                else None
            )
            base = words[0].lower() if words else ""
            stages.append((name, [], [base]))
            continue
        if instruction not in ("COPY", "ADD") or not stages:
            continue
        given = [w for w in words if w.startswith("--from=")]
        plain = [w for w in words if not w.startswith("--")]
        if given:
            stages[-1][2].append(given[0].split("=", 1)[1].lower())
            continue
        for source in plain[:-1]:
            if any(c in source for c in "*?[$") or "://" in source:
                return None
            source = source.strip("/").removeprefix("./")
            if source in ("", "."):
                source = ""
            if ".." in source.split("/"):
                return None
            stages[-1][1].append(source)
    if not stages:
        return None
    by_name = {}
    for index, (name, _, _) in enumerate(stages):
        by_name[str(index)] = index
        if name:
            by_name[name] = index
    found, seen, pending = [], set(), [len(stages) - 1]
    while pending:
        index = pending.pop()
        if index in seen:
            continue
        seen.add(index)
        _, sources, origins = stages[index]
        found.extend(sources)
        pending.extend(by_name[o] for o in origins if o in by_name)
    return ["/".join(p for p in (context, source) if p) for source in found]


# Files looked at before a copied folder is taken to hold no code.
_CODE_SCAN_LIMIT = 20000


def _holds_code(root, source, package_roots, limit=_CODE_SCAN_LIMIT):
    """Whether the repository path ``source`` is a file, or a folder holding
    a source file of a language the engine reads, outside folders that are
    package roots of their own. A folder too large to look through holds
    code."""
    from deepthought.common.walk import SKIPPED_DIRECTORIES
    from deepthought.analysis.tools.tree_sitter.syntax import LANGUAGES

    path = Path(root) / source
    if not path.is_dir():
        return True
    suffixes = {s for extensions, *_ in LANGUAGES.values() for s in extensions}
    seen = 0
    stack = [(path, source)]
    while stack:
        folder, relative = stack.pop()
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > limit:
                return True
            inner = f"{relative}/{entry.name}" if relative else entry.name
            if entry.is_dir():
                if entry.name not in SKIPPED_DIRECTORIES and inner not in package_roots:
                    stack.append((entry, inner))
            elif entry.suffix in suffixes:
                return True
    return False


def resolve_deployments(components, root=None):
    """(service, component, rule) for each package component a Compose
    service builds. When the service's Dockerfile copies parts of its build
    context into the image (``dockerfile_sources``), it builds the packages
    holding those parts: the nearest package root above each, within the
    context. A context shared by several packages (the repository root,
    with the Dockerfile under one package) then names the one the image
    runs; a file under a subdirectory no package holds names none, and an
    image of only such files deploys none. Otherwise, or with nothing read,
    its build context is the component's root."""
    from .manifests import PACKAGE_KINDS

    by_root = {}
    for component in components:
        if component.kind in PACKAGE_KINDS:
            by_root.setdefault(component.root, []).append(component)
    found = []
    for service in components:
        if service.kind != "compose_service":
            continue
        if service.runs:
            # Code of the repository the image runs from a mount.
            roots = set()
            for directory, mounted, kind in service.runs:
                parts = directory.split("/") if directory else []
                for end in range(len(parts), -1, -1):
                    above = "/".join(parts[:end])
                    if mounted and not (
                        above == mounted or above.startswith(mounted + "/")
                    ):
                        break
                    held = [c for c in by_root.get(above, ()) if c.kind == kind]
                    if held:
                        roots.update(held)
                        break
            mounted = sorted(roots, key=lambda c: c.manifest)
        else:
            mounted = []
        if service.context is None:
            found.extend((service, target, MOUNTED_RUN) for target in mounted)
            continue
        context = service.context
        roots, rule = set(), BUILD_CONTEXT
        sources = (
            dockerfile_sources(root, context, service.dockerfile)
            if root is not None and service.dockerfile is not None
            else None
        )
        for source in sources or ():
            parts = source.split("/") if source else []
            for end in range(len(parts), -1, -1):
                directory = "/".join(parts[:end])
                inside = directory == context or (
                    not context or directory.startswith(context + "/")
                )
                if not inside:
                    break
                if directory == context and source != context:
                    # A file under a directory of the context that no
                    # package holds (a shared .proto, a package in a
                    # language no component reads) is not the context's
                    # package; one directly in the context (its
                    # package.json) is.
                    own = source[len(context) + 1 :] if context else source
                    if "/" in own:
                        break
                    # A folder of the context holds the package's code only
                    # when it holds code (a folder of schemas or config
                    # does not).
                    if root is not None and not _holds_code(root, source, by_root):
                        break
                if directory in by_root:
                    roots.add(directory)
                    break
        if roots and roots != {context}:
            rule = DOCKERFILE_COPIES
        elif sources and not roots:
            # The image holds only files of no package component.
            roots = set()
        else:
            roots = {context}
        built = []
        for directory in sorted(roots):
            for target in sorted(by_root.get(directory, ()), key=lambda c: c.manifest):
                built.append(target)
                found.append((service, target, rule))
        # A mount over the image's code runs what the image would hold.
        found.extend(
            (service, target, MOUNTED_RUN) for target in mounted if target not in built
        )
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
    except (yaml.YAMLError, ValueError):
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


def resolve_workload_deployments(components):
    """(workload, package component, rule): the package whose root is the
    workload's Skaffold context."""
    from .manifests import PACKAGE_KINDS

    by_root = {}
    for component in components:
        if component.kind in PACKAGE_KINDS:
            by_root.setdefault(component.root, []).append(component)
    found = []
    for workload in components:
        if workload.kind != "k8s_workload" or workload.context is None:
            continue
        for target in sorted(
            by_root.get(workload.context, []), key=lambda c: c.manifest
        ):
            found.append((workload, target, SKAFFOLD_CONTEXT))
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


# The directory the official database images run every script mounted into
# when the database is first created (the postgres, mysql, mariadb and mongo
# images document it as their initialization directory).
INIT_DIRECTORY = "/docker-entrypoint-initdb.d"


def compose_init_scripts(projects):
    """(repository path, database key) for each bind mount of a repository
    file or directory into the initialization directory of a Compose
    service running a database image, keyed as ``compose_databases`` keys
    the database the project's other services connect to on it, when they
    name exactly one: the scripts create that database's tables."""
    keys = {}
    for _, key in compose_databases(projects):
        keys.setdefault(key.rsplit("/", 1)[0], set()).add(key)
    found = []
    for project in projects:
        directory = str(PurePosixPath(project.file).parent)
        directory = "" if directory == "." else directory
        for service in project.services:
            if not (
                _image(service.image) and image_name(service.image) in DATABASE_IMAGES
            ):
                continue
            named = keys.get(f"compose:{directory or '.'}#{service.name}", set())
            if len(named) != 1:
                continue
            for source, target in service.volumes:
                if source is None or source.startswith(("/", "..")):
                    continue
                if target.rstrip("/") == INIT_DIRECTORY or target.startswith(
                    INIT_DIRECTORY + "/"
                ):
                    found.append((source.strip("/"), next(iter(named))))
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
    from deepthought.analysis.adapters.languages.go import facts as go_facts
    from ..scip.indexers import go_modules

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
