"""GORM's default table and column names and field tag settings, from
GORM's own naming and tag-parsing code.

``native/main.go`` calls ``schema.NamingStrategy{}.TableName`` for each
model type name, and ``schema.ParseTagSetting`` and
``NamingStrategy{}.ColumnName`` for each requested struct field. It is
built inside a scratch copy of the analyzed module's
go.mod and go.sum, so the go command selects the gorm.io/gorm and
github.com/jinzhu/inflection versions that module selects (downloading
them when the module cache lacks them). Only the helper and the published
GORM packages it imports are compiled and run; nothing of the analyzed
module is. The binary is cached per (helper source, go.mod, go.sum, Go
toolchain).

A module whose graph selects no gorm.io/gorm (the helper never adds a
requirement), or whose helper cannot be built (a go.mod the go command
rejects outside its directory, no network for a download), gets no
default names, and the reason is returned for a warning.

A ``replace`` that points at a directory (``=> ./apps/advisor``) is
written into the copy as that directory's absolute path, so the go
command reads the same module graph from the scratch copy; those
directories' go.mod files are part of the cache key.
"""

from hashlib import sha256
from importlib import resources
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from deepthought.analysis.adapters.languages.go.facts import toolchain
from deepthought.common.cache import cache_directory


def _first_line(text, fallback):
    lines = (text or "").strip().splitlines()
    return lines[0][:300] if lines else fallback


def _local_replacements(go, directory, environment):
    """(``go mod edit -replace`` arguments, go.mod bytes of their targets)
    for each replace in ``directory``'s go.mod that points at a directory,
    with the directory made absolute."""
    edited = subprocess.run(
        [go, "mod", "edit", "-json", str(directory / "go.mod")],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env=environment,
    )
    arguments, targets = [], []
    for replace in json.loads(edited.stdout).get("Replace") or ():
        old, new = replace.get("Old", {}), replace.get("New", {})
        if new.get("Version") or not new.get("Path"):
            continue
        target = (directory / new["Path"]).resolve()
        version = f"@{old['Version']}" if old.get("Version") else ""
        arguments.append(f"-replace={old['Path']}{version}={target}")
        target_mod = target / "go.mod"
        targets.append(target_mod.read_bytes() if target_mod.is_file() else b"")
    return arguments, targets


def build(go, module_directory, timeout=600):
    """(path of the helper binary for this module, None), or (None, reason)."""
    source = resources.files(__package__).joinpath("native/main.go").read_bytes()
    directory = Path(module_directory).resolve()
    go_mod = (directory / "go.mod").read_bytes()
    go_sum = (
        (directory / "go.sum").read_bytes() if (directory / "go.sum").is_file() else b""
    )
    version = subprocess.run(
        [go, "version"], capture_output=True, text=True, timeout=60, check=True
    ).stdout.strip()
    environment = dict(os.environ)
    environment.update(
        GOFLAGS="-mod=mod", GOTOOLCHAIN="auto", GOWORK="off", GOTELEMETRY="off"
    )
    try:
        replacements, targets = _local_replacements(go, directory, environment)
    except (subprocess.CalledProcessError, ValueError) as error:
        return None, "go.mod not read: " + _first_line(
            getattr(error, "stderr", None), type(error).__name__
        )
    key = sha256(
        b"\0".join(
            [source, go_mod, go_sum, version.encode()]
            + [a.encode() for a in replacements]
            + targets
        )
    ).hexdigest()[:16]
    binary = cache_directory() / f"gormnames-{key}"
    if binary.is_file():
        return binary, None
    binary.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="deepthought-gormnames-") as scratch:
        (Path(scratch) / "go.mod").write_bytes(go_mod)
        (Path(scratch) / "go.sum").write_bytes(go_sum)
        (Path(scratch) / "main.go").write_bytes(source)
        output = Path(scratch) / "gormnames"
        try:
            if replacements:
                subprocess.run(
                    [go, "mod", "edit", *replacements],
                    cwd=scratch,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=True,
                    env=environment,
                )
            # The module's own graph must select GORM: the build must not
            # add a requirement of its own.
            subprocess.run(
                [go, "list", "-m", "gorm.io/gorm"],
                cwd=scratch,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                env=environment,
            )
        except subprocess.CalledProcessError as error:
            return None, NOT_SELECTED + ": " + _first_line(
                error.stderr, str(error.returncode)
            )
        except (OSError, subprocess.SubprocessError) as error:
            return None, f"gorm.io/gorm not listed: {type(error).__name__}"
        try:
            subprocess.run(
                [go, "build", "-trimpath", "-o", str(output), "main.go"],
                cwd=scratch,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                env=environment,
            )
        except subprocess.CalledProcessError as error:
            return None, "gorm naming helper did not build: " + _first_line(
                error.stderr, str(error.returncode)
            )
        except (OSError, subprocess.SubprocessError) as error:
            return None, f"gorm naming helper did not build: {type(error).__name__}"
        staged = binary.with_name(binary.name + f".{os.getpid()}")
        shutil.copy2(output, staged)
        os.replace(staged, binary)
    return binary, None


# The reason a module whose graph has no gorm.io/gorm gives: none of its
# code can call GORM, so it has no GORM names to read (not an unread one).
NOT_SELECTED = "the module graph selects no gorm.io/gorm"


def lookup(root, module_directory, tables=(), fields=(), *, go=None, timeout=600):
    """({"tables": {type name: GORM's default table name}, "fields": [...]},
    None) for the module at ``module_directory`` (relative to ``root``), or
    ({}, reason). ``fields`` are (struct tag, field name) pairs; each gets
    {"column", "prefix", "ignored", "embedded", "typed"} as GORM's own
    ParseTagSetting and NamingStrategy read them."""
    go = go or toolchain()
    if go is None:
        return {}, "the Go toolchain is not installed"
    if not tables and not fields:
        return {"tables": {}, "fields": []}, None
    try:
        binary, reason = build(go, Path(root) / module_directory, timeout)
    except (OSError, subprocess.SubprocessError) as error:
        return {}, f"gorm naming helper did not build: {type(error).__name__}"
    if binary is None:
        return {}, reason
    try:
        run = subprocess.run(
            [str(binary)],
            input=json.dumps(
                {"tables": sorted(set(tables)), "fields": [list(f) for f in fields]}
            ),
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        return json.loads(run.stdout), None
    except subprocess.CalledProcessError as error:
        return {}, "gorm naming helper failed: " + _first_line(
            error.stderr, str(error.returncode)
        )
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return {}, f"gorm naming helper failed: {type(error).__name__}"


def table_names(root, module_directory, names, *, go=None, timeout=600):
    """({type name: GORM's default table name}, None) for the module at
    ``module_directory`` (relative to ``root``), or ({}, reason)."""
    if not names:
        return {}, None
    found, reason = lookup(root, module_directory, tables=names, go=go, timeout=timeout)
    return found.get("tables", {}), reason
