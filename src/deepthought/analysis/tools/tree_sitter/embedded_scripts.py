"""Script blocks embedded in component files, such as Vue single-file
components or Svelte components: where each block is, as the framework's
own parser reports it, and the file read as its scripts alone.

A framework plugin supplies the parser (a node helper and the package it
runs with); this module runs it and keeps what it read by content.
"""

from dataclasses import dataclass
from hashlib import sha256
import json
import subprocess

# Block languages the TSX grammar reads; the others are read as TypeScript,
# which JavaScript is a subset of for the grammar.
_JSX = frozenset({"tsx", "jsx"})


@dataclass(frozen=True)
class ScriptBlock:
    start: int  # UTF-8 byte offset of the content
    end: int
    lang: str | None
    setup: bool


@dataclass(frozen=True)
class Component:
    blocks: tuple
    errors: tuple

    @property
    def jsx(self):
        return any(block.lang in _JSX for block in self.blocks)


def read_components(sources, cache, helper, find, unavailable, environ, timeout):
    """The Component of each of ``sources``, in order, from one run of the
    node ``helper`` with the package ``find(environ)`` locates; ``cache``
    keeps components read before by content."""
    sources = list(sources)
    keys = [sha256(source).hexdigest() for source in sources]
    missing = {key: source for key, source in zip(keys, sources) if key not in cache}
    if missing:
        node, package = find(environ)
        texts = [source.decode("utf-8") for source in missing.values()]
        completed = subprocess.run(
            [node, str(helper), str(package)],
            input=json.dumps({"sources": texts}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
        )
        if completed.returncode:
            raise unavailable("the component parser failed: " + completed.stderr)
        results = json.loads(completed.stdout)["results"]
        for key, result in zip(missing, results):
            cache[key] = Component(
                tuple(
                    ScriptBlock(b["start"], b["end"], b["lang"], b["setup"])
                    for b in result["blocks"]
                ),
                tuple(result["errors"]),
            )
    return [cache[key] for key in keys]


def script_source(source, component):
    """``source`` with every byte outside the component's script blocks
    blanked: line breaks are kept, so every offset, line and column of a
    block is unchanged."""
    masked = bytearray(b if b in b"\r\n" else 0x20 for b in source)
    for block in component.blocks:
        masked[block.start : block.end] = source[block.start : block.end]
    return bytes(masked)
