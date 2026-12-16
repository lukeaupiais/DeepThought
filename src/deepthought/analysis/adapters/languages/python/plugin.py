"""Python: the plugin manifest and what it registers.

So far it registers its refactoring engine (rope) and formatter (black)
with the refactor tool,
and the names its fields travel under in JSON with the service-contracts
tool;
its other parts still reach the tools directly while the language is
brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import ENGINES, FORMATTERS
from deepthought.analysis.tools.service_contracts.contributions import WIRE_NAMES
from deepthought.core.plugins import Plugin

from .format import FORMATTER
from .refactor import ENGINE
from .wire import WIRE_NAMES as FIELD_NAMES


def register(registry):
    registry.contribute(ENGINES, ENGINE)
    registry.contribute(FORMATTERS, FORMATTER)
    registry.contribute(WIRE_NAMES, FIELD_NAMES)


PLUGIN = Plugin(
    name="python",
    kind="language",
    languages=("python",),
    documentation=(
        "https://docs.python.org/3/reference/",
        "https://rope.readthedocs.io/en/latest/library.html",
        "https://black.readthedocs.io/en/stable/usage_and_configuration/",
        "https://docs.python.org/3/library/dataclasses.html#dataclasses.asdict",
    ),
    register=register,
)
