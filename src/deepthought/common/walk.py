"""Which folders a walk of a repository's own files enters."""

import base64
import json
import os
import re
from functools import lru_cache
from pathlib import Path

# Folders that hold tools, environments or installed dependencies, never
# the repository's own code.
SKIPPED_DIRECTORIES = frozenset({".git", ".venv", "node_modules", "__pycache__"})


def is_go_vendor(path):
    """Whether ``path`` is a Go module's vendor directory: one named
    ``vendor`` holding the ``modules.txt`` that ``go mod vendor`` writes. It
    holds copies of the module's dependencies, not code of the repository."""
    path = Path(path)
    return path.name == "vendor" and (path / "modules.txt").is_file()


def is_nested_checkout(path):
    """Whether ``path`` is another repository's checkout inside this one: a
    folder holding ``.git``, as a clone, a ``git worktree`` or a submodule
    does. Its files belong to that checkout; walking them would index a
    second copy of code, once per worktree."""
    return (Path(path) / ".git").exists()


# Files a compiler or bundler writes with a source map (ECMA-426).
_COMPILED_SUFFIXES = (".js", ".mjs", ".cjs")
_SOURCE_MAP_URL = re.compile(rb"//[#@] sourceMappingURL=(\S+)\s*\Z")
_TAIL = 4096
_LARGEST_MAPPED = 32 * 1024 * 1024


def _mapped_sources(path):
    """The files the source map of the compiled file ``path`` names as its
    sources, resolved against the map's place and ``sourceRoot``; None when
    the file names no map or its map cannot be read."""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - _TAIL))
            tail = handle.read()
            found = _SOURCE_MAP_URL.search(tail.rstrip(b"\x00"))
            if found is None and b"sourceMappingURL=data:" in tail:
                if size > _LARGEST_MAPPED:
                    return None
                handle.seek(0)
                found = _SOURCE_MAP_URL.search(handle.read())
        if found is None:
            return None
        url = found.group(1).decode("utf-8", "replace")
        if url.startswith("data:"):
            header, _, data = url.partition(",")
            text = (
                base64.b64decode(data) if header.endswith(";base64") else data.encode()
            )
            place = path.parent
        elif "://" in url:
            return None
        else:
            target = path.parent / url.split("?", 1)[0].split("#", 1)[0]
            text = target.read_bytes()
            place = target.parent
        document = json.loads(text)
        root = document.get("sourceRoot") or ""
        sources = document.get("sources")
        if not isinstance(sources, list) or not isinstance(root, str):
            return None
        return [
            Path(os.path.normpath(place / root / source))
            for source in sources
            if isinstance(source, str) and "://" not in root + source
        ]
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        return None


@lru_cache(maxsize=4096)
def _build_output(path, _modified):
    present = False
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return False
    folder = Path(path)
    for name in names:
        if not name.endswith(_COMPILED_SUFFIXES):
            continue
        sources = _mapped_sources(folder / name)
        if not sources or any(
            source == folder or folder in source.parents for source in sources
        ):
            return False
        present = present or any(source.is_file() for source in sources)
    return present


def is_build_output(path):
    """Whether ``path`` holds what a build wrote from sources elsewhere in
    the repository: it has JavaScript files, and every one of them carries
    a source map (a ``sourceMappingURL`` comment, the map inline or beside
    it) whose sources all lie outside the folder, and one of those sources
    exists (a source since removed or kept out of version control leaves
    its compiled copy build output). tsc with
    ``sourceMap``, Babel, esbuild, webpack, Rollup and the CoffeeScript
    compiler write such maps, whatever the folder is called (dist, lib,
    build, out). The files are copies of those sources: analyzing them
    again would name every declaration, route and query twice. A folder
    with one JavaScript file of its own (no map, or a map to its own
    files) is kept."""
    try:
        modified = os.stat(path).st_mtime_ns
    except OSError:
        return False
    return _build_output(str(path), modified)


def kept_directories(directory, dirs):
    """The subdirectories of ``directory`` a walk of the repository's own
    files enters, sorted: neither one of ``SKIPPED_DIRECTORIES``, a Go vendor
    directory, a nested checkout, nor build output (``is_build_output``)."""
    return sorted(
        d
        for d in dirs
        if d not in SKIPPED_DIRECTORIES
        and not is_go_vendor(Path(directory) / d)
        and not is_nested_checkout(Path(directory) / d)
        and not is_build_output(Path(directory) / d)
    )
