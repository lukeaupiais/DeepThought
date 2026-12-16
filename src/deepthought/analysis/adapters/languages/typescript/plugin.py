"""TypeScript (and JavaScript): the plugin manifest and what it registers.

So far it registers its refactoring engine (the TypeScript language
service) with the refactor tool,
and the names its fields travel under in JSON with the service-contracts
tool; its other parts still reach the tools
directly while the language is brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import ENGINES
from deepthought.analysis.tools.service_contracts.contributions import WIRE_NAMES
from deepthought.core.plugins import Plugin

from .refactor import ENGINE
from .wire import WIRE_NAMES as FIELD_NAMES


def register(registry):
    registry.contribute(ENGINES, ENGINE)
    registry.contribute(WIRE_NAMES, FIELD_NAMES)


PLUGIN = Plugin(
    name="typescript",
    kind="language",
    languages=("typescript", "javascript"),
    documentation=(
        "https://github.com/microsoft/TypeScript/wiki/Using-the-Language-Service-API",
        "https://tc39.es/ecma262/",
        "https://tc39.es/ecma262/#sec-json.stringify",
    ),
    register=register,
)
