"""The modules a Go module requires, downloaded for scip-go.

scip-go type-checks a package with ``go/packages``, which reads a required
module from the module cache: a module not there leaves the package's types
unknown, and calls into it bind nowhere. Before scip-go runs, each Go module
of the workspace has the go command download what it needs to build and test
its packages (``go mod download``) into the engine's module cache
(``go_facts.module_cache``), which gofacts and the call graph read too, so
each module is downloaded once and kept for later runs, and the cache of the
machine running the engine is neither read nor changed. The go command reads its usual configuration (``GOPROXY``,
``GONOSUMDB``, ``GOPRIVATE``), so a mirror works. Downloading runs no code of
any module.

The workspace is left as it was: the go command is given a copy of the
module's ``go.mod`` and ``go.sum`` (``-modfile``), so checksums it adds go to
the copy. A module with ``vendor/modules.txt`` builds from its vendor
directory and needs nothing downloaded.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

# How the go command names a module it could not load: "go: path@version: ".
_NAMED = re.compile(r"^go: (\S+@v\S+): ", re.MULTILINE)
_MODULE_ERROR = re.compile(r"module|go\.sum")


def download(root, modules, scratch, *, environ=None, timeout=600):
    """Download what each of ``modules`` (workspace-relative directories of a
    go.mod, ``.`` for the root) requires into the engine's module cache;
    copies of their go.mod and go.sum are kept under ``scratch``.

    Returns ``{"modcache", "modules": {module: entry}}``. Each entry has
    ``status``: ``none`` (nothing required), ``present`` (vendored),
    ``downloaded``, ``partial`` (some required modules could not be
    downloaded) or ``failed``; ``go_sum_sha256`` (None without a go.sum);
    ``downloaded``, the number of modules in the cache for it; ``failed``,
    each ``path@version`` that could not be downloaded; ``detail``, the go
    command's output when it failed; and ``workfile``, a go.work to index
    with (``_joined``), when the module requires another module of the
    repository.
    """
    from .go_facts import module_cache

    root = Path(root)
    scratch = Path(scratch)
    env = dict(os.environ if environ is None else environ)
    modcache = module_cache(env)
    modcache.mkdir(parents=True, exist_ok=True)
    go = shutil.which("go", path=env.get("PATH"))
    # Downloaded files are left writable so that the cache can be removed;
    # each module is downloaded on its own, as scip-go indexes it.
    env.update(GOMODCACHE=str(modcache), GOFLAGS="-modcacherw", GOWORK="off")
    from .go_facts import held_modules

    texts = {}
    for module in modules:
        try:
            texts[module] = (root / module / "go.mod").read_text("utf-8", "replace")
        except OSError:
            continue
    held = held_modules(root, texts)
    found = {}
    for number, module in enumerate(modules):
        directory = root / module
        go_sum = directory / "go.sum"
        entry = {
            "status": "failed",
            "go_sum_sha256": (
                hashlib.sha256(go_sum.read_bytes()).hexdigest()
                if go_sum.is_file()
                else None
            ),
            "downloaded": 0,
            "failed": [],
            "detail": None,
        }
        found[module] = entry
        if not (directory / "go.mod").is_file():
            entry["status"] = "none"
            continue
        if (directory / "vendor" / "modules.txt").is_file():
            entry["status"] = "present"
            continue
        if go is None:
            entry["detail"] = "go is not installed"
            continue
        copy = scratch / "modfiles" / str(number)
        copy.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(directory / "go.mod", copy / "go.mod")
        if go_sum.is_file():
            shutil.copyfile(go_sum, copy / "go.sum")
        joined = _joined(root, module, texts, held)
        if joined:
            _download_joined(
                go, root, directory, joined, texts, copy, env, entry, timeout
            )
            continue
        try:
            result = subprocess.run(
                [go, "mod", "download", "-json", f"-modfile={copy / 'go.mod'}"],
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=env,
            )
        except subprocess.TimeoutExpired:
            entry["detail"] = "go mod download timed out"
            continue
        listed = _objects(result.stdout)
        entry["downloaded"] = sum(1 for o in listed if not o.get("Error"))
        # A module whose go.mod cannot be read stops the go command before it
        # lists anything; it names the module in its message instead.
        entry["failed"] = sorted(
            {f"{o.get('Path')}@{o.get('Version')}" for o in listed if o.get("Error")}
            | set(_NAMED.findall(result.stderr))
        )
        if result.returncode == 0:
            entry["status"] = "downloaded" if listed else "none"
        else:
            entry["status"] = "partial" if entry["downloaded"] else "failed"
            entry["detail"] = (result.stderr or result.stdout)[-4000:]
    return {"modcache": str(modcache), "modules": found}


def _joined(root, module, texts, held):
    """The directories of ``module`` and of the repository's other modules it
    requires, directly or through them, when it requires any: those a
    ``go.work`` joining the repository's modules would build it with, so
    that it is indexed against the code of its siblings beside it rather
    than a published release that lacks what they now declare. A module
    replacing a sibling itself, or vendored, is left as it is."""
    from .go_facts import _go_directives, module_path

    if (Path(root) / module / "vendor" / "modules.txt").is_file():
        return []
    directories = {path: Path(d) for path, d in held.items()}
    by_directory = {(Path(root) / m).resolve(): m for m in texts}
    own = module_path(texts.get(module, ""))
    order, pending = [module], [module]
    while pending:
        text = texts.get(pending.pop(), "")
        directives = list(_go_directives(text))
        replaced = {t[0].strip('"') for v, t in directives if v == "replace" and t}
        for verb, tokens in directives:
            path = tokens[0].strip('"') if tokens else None
            if verb != "require" or path == own or path not in directories:
                continue
            if path in replaced:
                continue
            sibling = by_directory.get(directories[path].resolve())
            if sibling is not None and sibling not in order:
                order.append(sibling)
                pending.append(sibling)
    return order if len(order) > 1 else []


def _workfile(root, joined, texts):
    """A go.work using ``joined`` (the first is the module indexed), at the
    newest go version any of them asks for."""
    from .go_facts import _go_directives

    versions = [
        tokens[0]
        for m in joined
        for verb, tokens in _go_directives(texts.get(m, ""))
        if verb == "go" and tokens
    ]
    newest = max(versions, key=lambda v: [int(p) for p in re.findall(r"\d+", v)])
    lines = [f"go {newest}", ""]
    lines += [f'use "{(Path(root) / m).resolve()}"' for m in joined]
    return "\n".join(lines) + "\n"


def _download_joined(go, root, directory, joined, texts, copy, env, entry, timeout):
    """Fill ``entry`` for a module built in a workspace with its siblings
    (``_joined``): a go.work using them is written beside the go.mod copy,
    and the go command fetches the modules providing what the module's
    packages and tests import as that workspace selects them, recording
    their checksums in go.work.sum there. A module it could not fetch is
    named in ``failed``."""
    workfile = copy / "go.work"
    workfile.write_text(_workfile(root, joined, texts))
    entry["workfile"] = str(workfile)
    try:
        result = subprocess.run(
            [
                go,
                "list",
                "-e",
                "-deps",
                "-test",
                "-f",
                "{{with .Module}}{{.Path}}@{{.Version}}{{end}}"
                "\t{{with .Error}}{{.Err}}{{end}}",
                "./...",
            ],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**env, "GOWORK": str(workfile)},
        )
    except subprocess.TimeoutExpired:
        entry["detail"] = "go list timed out"
        return
    modules, errors = set(), []
    for line in result.stdout.splitlines():
        module, _, error = line.partition("\t")
        if module and not module.endswith("@"):
            modules.add(module)
        if error:
            errors.append(error)
    # A package error about its module (not found, not downloaded, no
    # checksum) is a dependency the go command could not provide; one in
    # the code itself is not.
    missing = [e for e in errors if _MODULE_ERROR.search(e)]
    text = "\n".join([result.stderr, *missing])
    entry["downloaded"] = len(modules)
    entry["failed"] = sorted(set(_NAMED.findall(text)))
    if result.returncode != 0 or entry["failed"] or missing:
        entry["status"] = "partial" if modules else "failed"
        entry["detail"] = text[-4000:]
    else:
        entry["status"] = "downloaded" if modules else "none"


def _objects(text):
    """The JSON objects ``go mod download -json`` prints one after another."""
    decoder = json.JSONDecoder()
    objects, index = [], 0
    while True:
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            return objects
        try:
            value, index = decoder.raw_decode(text, index)
        except ValueError:
            return objects
        if isinstance(value, dict):
            objects.append(value)
