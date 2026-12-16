"""TypeScript (and JavaScript): the plugin manifest and what it registers.

So far it registers its refactoring engine (the TypeScript language
service) with the refactor tool; its other parts still reach the tools
directly while the language is brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import ENGINES
from deepthought.core.plugins import Plugin

from .refactor import ENGINE


def register(registry):
    registry.contribute(ENGINES, ENGINE)


PLUGIN = Plugin(
    name="typescript",
    kind="language",
    languages=("typescript", "javascript"),
    documentation=(
        "https://github.com/microsoft/TypeScript/wiki/Using-the-Language-Service-API",
        "https://tc39.es/ecma262/",
    ),
    register=register,
)
