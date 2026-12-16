"""<Language>: the plugin manifest and what it registers.

To add a language, copy this folder to ``languages/<language>/``, then:

1. Fill in ``PLUGIN``: the name (the language), and the official
   specification and toolchain documentation.
2. ``toolchain/``: bridges to the language's own compiler, type checker or
   runtime. ``dependencies/``: how the project's packages are declared and
   installed for indexing.
3. Put what each tool needs in the module named after it
   (``tree_sitter.py``, ``scip.py``, ...), and register it in
   ``register`` at the point the tool declares in its ``contributions.py``.
4. Write the README and the tests (``tests/test_<language>_*.py``).

Framework plugins name their language; they never import it. Anything two
plugins need belongs in a tool, ``core`` or ``common``.
"""

from deepthought.core.plugins import Plugin


def register(registry):
    """Hand this language's parts to the tools: its grammar and rules to
    tree-sitter, its indexer to SCIP, and so on, each at the point the tool
    declares in its ``contributions.py``."""


PLUGIN = Plugin(
    name="_template",
    kind="language",
    languages=("_template",),
    documentation=("https://example.org/language/specification",),
    register=register,
)
