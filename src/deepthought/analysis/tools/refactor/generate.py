"""Run again the code generators that read a changed contract.

A contract (a .proto file, an OpenAPI or GraphQL schema, SQL queries) is
the source of code on both of its ends: server stubs and clients, typed
queries, models. After the contract's text changes, that code is not
edited, it is generated again, by the generator the repository itself
configures, with its configuration. This module finds those
configurations (the ``refactor.generators`` contributions and buf, which
reads protobuf for every language) and runs each one whose inputs include
the contract.

Running a generator runs the command the repository configures, as its
build does: regeneration happens only when a ``regenerate`` request asks
for it, in the workspace the requests edit.
"""

import fnmatch
import os
import shutil
import subprocess
from pathlib import Path

from .contributions import CodeGenerator, Generation, generators
from .model import Outcome

TIMEOUT = 1200
BUF_MODULE = "github.com/bufbuild/buf/cmd/buf"
BUF_VERSION = "v1.50.0"
SKIPPED = {"node_modules", ".git", "vendor"}


def configs(root, names):
    """Relative paths of files named one of ``names`` under ``root``,
    outside installed dependencies, sorted."""
    root = Path(root)
    out = []
    for directory, folders, files in os.walk(root):
        folders[:] = sorted(f for f in folders if f not in SKIPPED)
        out += [
            (Path(directory) / f).relative_to(root).as_posix()
            for f in files
            if f in names
        ]
    return sorted(out)


def _buf_command():
    found = shutil.which("buf")
    if found:
        return (found,)
    return ("go", "run", f"{BUF_MODULE}@{BUF_VERSION}")


def _buf(root):
    """buf.gen.yaml templates: version 2 names its inputs; otherwise the
    input is the module in the template's directory."""
    import yaml

    out = []
    for config in configs(root, {"buf.gen.yaml", "buf.gen.yml"}):
        folder = Path(config).parent
        try:
            settings = yaml.safe_load((Path(root) / config).read_text()) or {}
        except (OSError, yaml.YAMLError, ValueError):
            continue
        inputs = []
        for item in settings.get("inputs") or ():
            for key in ("directory", "proto_file"):
                if isinstance(item, dict) and isinstance(item.get(key), str):
                    inputs.append((folder / item[key]).as_posix())
        out.append(
            Generation(
                tool="buf",
                config=config,
                inputs=tuple(_norm(i) for i in inputs or [folder.as_posix()]),
                command=(*_buf_command(), "generate", "--template", Path(config).name),
                cwd=folder.as_posix(),
            )
        )
    return out


def _norm(path):
    return os.path.normpath(path).replace(os.sep, "/")


BUILT_IN = (CodeGenerator(tool="buf", find=_buf),)


def generations(root):
    """Every configured generation in the repository at ``root``."""
    out = []
    for generator in (*BUILT_IN, *(g for _, g in generators())):
        try:
            out += generator.find(Path(root))
        except Exception:  # noqa: BLE001, S112 - one unreadable config never stops the rest
            continue
    return out


def reads(generation, file):
    """Whether ``generation`` reads the contract ``file``."""
    file = _norm(file)
    for given in generation.inputs:
        if any(ch in given for ch in "*?["):
            # A glob (src/**/*.graphql): ** spans folders as * does here.
            if fnmatch.fnmatch(
                file, _norm(given).replace("**/", "*")
            ) or fnmatch.fnmatch(file, _norm(given)):
                return True
            continue
        given = _norm(given)
        if given in (".", "") or file == given or file.startswith(given + "/"):
            return True
    return False


def regenerate(root, request):
    """Run every generation that reads ``request.file``."""
    matched = [g for g in generations(root) if reads(g, request.file)]
    if not matched:
        return Outcome(
            False, f"no code generator the repository configures reads {request.file}"
        )
    notes, failed = [], []
    for g in matched:
        try:
            run = subprocess.run(
                list(g.command),
                cwd=str(Path(root) / g.cwd),
                capture_output=True,
                text=True,
                timeout=TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            failed.append(f"{g.tool} ({g.config}): {error}")
            continue
        if run.returncode != 0:
            detail = (run.stderr or run.stdout).strip().splitlines()[-3:]
            failed.append(f"{g.tool} ({g.config}): {' '.join(detail)}")
        else:
            notes.append(f"ran {g.tool} ({g.config})")
    if failed and not notes:
        return Outcome(False, "; ".join(failed))
    return Outcome(True, notes=notes + [f"failed: {f}" for f in failed])
