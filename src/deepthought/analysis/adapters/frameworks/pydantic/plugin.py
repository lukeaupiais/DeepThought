"""pydantic: the plugin manifest and what it registers.

It renames the fields of the models a route or message destination
carries to the names pydantic serializes them under (aliases and alias
generators), for the service-contracts tool.
"""

from deepthought.analysis.tools.service_contracts.contributions import (
    NAME_CONVERTERS,
    WIRE_NAMES,
)
from deepthought.core.plugins import Plugin

from .wire import CONVERTERS, WIRE_NAMES as ALIASES


def register(registry):
    registry.contribute(WIRE_NAMES, ALIASES)
    registry.contribute(NAME_CONVERTERS, CONVERTERS)


PLUGIN = Plugin(
    name="pydantic",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://docs.pydantic.dev/latest/concepts/alias/",
        "https://docs.pydantic.dev/latest/api/config/#pydantic.config.ConfigDict.alias_generator",
        "https://docs.pydantic.dev/latest/api/config/#pydantic.alias_generators",
        "https://sqlmodel.tiangolo.com/",
    ),
    register=register,
)
