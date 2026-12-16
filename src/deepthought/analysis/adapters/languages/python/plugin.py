"""Python: the plugin manifest and what it registers.

So far it registers its refactoring engine (rope) with the refactor tool;
its other parts still reach the tools directly while the language is
brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import ENGINES
from deepthought.core.plugins import Plugin

from .refactor import ENGINE


def register(registry):
    registry.contribute(ENGINES, ENGINE)


PLUGIN = Plugin(
    name="python",
    kind="language",
    languages=("python",),
    documentation=(
        "https://docs.python.org/3/reference/",
        "https://rope.readthedocs.io/en/latest/library.html",
    ),
    register=register,
)
