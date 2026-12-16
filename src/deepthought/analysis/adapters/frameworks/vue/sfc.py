"""The script of Vue single-file components (``.vue``), as Vue's own parser
reads it.

``native/blocks.js`` asks the pinned ``@vue/compiler-sfc`` (the parser Vue's
build tools and its language tools use) where each component's
``<script>`` and ``<script setup>`` blocks are and what language they are
written in. The engine reads a component as TypeScript: its source with
every byte outside those blocks blanked (line breaks kept), so offsets,
lines and columns inside a block are the component's own. The template and
styles are not read. A block written with ``src`` has no content in the
component and is left out.

The package is a required dependency of reading ``.vue`` files: a missing
or different version raises ``VueUnavailable``.
"""

from pathlib import Path

from deepthought.analysis.tools.tree_sitter.embedded_scripts import read_components
from deepthought.common.npm import locate_package

VUE_COMPILER_SFC_VERSION = "3.5.45"
VUE_COMPILER_SFC_TOOL = f"@vue/compiler-sfc@{VUE_COMPILER_SFC_VERSION}"
ENVIRONMENT_VARIABLE = "DEEPTHOUGHT_VUE_COMPILER_SFC"
SUFFIX = ".vue"
_HELPER = Path(__file__).with_name("native") / "blocks.js"


class VueUnavailable(RuntimeError):
    pass


def locate(environ=None):
    """(node, the @vue/compiler-sfc package directory):
    ``$DEEPTHOUGHT_VUE_COMPILER_SFC`` if set, else the package installed
    globally beside node at the pinned version, else the pinned version that
    the engine installs into its cache. Raises ``VueUnavailable`` when none
    can be had."""
    return locate_package(
        "@vue/compiler-sfc",
        VUE_COMPILER_SFC_VERSION,
        ENVIRONMENT_VARIABLE,
        ".vue",
        VueUnavailable,
        environ,
    )


_components = {}


def read(sources, environ=None, timeout=600):
    """The Component of each of ``sources`` (bytes), in order, read in one
    run of Vue's parser; components read before are kept by content."""
    return read_components(
        sources, _components, _HELPER, locate, VueUnavailable, environ, timeout
    )


def component(source, environ=None):
    return read([source], environ)[0]


def is_component(file):
    return str(file).endswith(SUFFIX)


def prefetch(root, files, environ=None):
    """Read the components ``files`` (workspace-relative) name in one run
    of Vue's parser, so that reading each later is a lookup."""
    sources = []
    for file in files:
        try:
            sources.append((Path(root) / file).read_bytes())
        except OSError:
            continue
    if sources:
        read(sources, environ)
