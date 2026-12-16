"""The script of Svelte components (``.svelte``), as Svelte's own parser
reads it.

``native/blocks.js`` asks the pinned ``svelte`` compiler (the parser
Svelte's build tools and its language tools use) where each component's
module script (``<script module>`` or ``context="module"``) and instance
``<script>`` are and what language they are written in. The engine reads a
component as Vue components are read (``vue_sfc``): as TypeScript, its
source with every byte outside those blocks blanked (line breaks kept), so
offsets, lines and columns inside a block are the component's own. The
markup and styles are not read.

The package is a required dependency of reading ``.svelte`` files: a
missing or different version raises ``SvelteUnavailable``.
"""

from pathlib import Path

from deepthought.analysis.tools.tree_sitter.embedded_scripts import read_components
from deepthought.common.npm import locate_package

SVELTE_VERSION = "5.58.0"
SVELTE_TOOL = f"svelte@{SVELTE_VERSION}"
ENVIRONMENT_VARIABLE = "DEEPTHOUGHT_SVELTE"
SUFFIX = ".svelte"
_HELPER = Path(__file__).with_name("native") / "blocks.js"


class SvelteUnavailable(RuntimeError):
    pass


def locate(environ=None):
    """(node, the svelte package directory): ``$DEEPTHOUGHT_SVELTE`` if
    set, else the package installed globally beside node at the pinned
    version, else the pinned version that the engine installs into its
    cache. Raises ``SvelteUnavailable`` when none can be had."""
    return locate_package(
        "svelte",
        SVELTE_VERSION,
        ENVIRONMENT_VARIABLE,
        SUFFIX,
        SvelteUnavailable,
        environ,
    )


_components = {}


def read(sources, environ=None, timeout=600):
    """The Component of each of ``sources`` (bytes), in order, read in one
    run of Svelte's parser; components read before are kept by content."""
    return read_components(
        sources, _components, _HELPER, locate, SvelteUnavailable, environ, timeout
    )


def component(source, environ=None):
    return read([source], environ)[0]


def is_component(file):
    return str(file).endswith(SUFFIX)


def prefetch(root, files, environ=None):
    """Read the components ``files`` (workspace-relative) name in one run
    of Svelte's parser, so that reading each later is a lookup."""
    sources = []
    for file in files:
        try:
            sources.append((Path(root) / file).read_bytes())
        except OSError:
            continue
    if sources:
        read(sources, environ)
