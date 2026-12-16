"""pyhumps: the plugin manifest and what it registers.

Its case-conversion functions, as name converters a serializer may run on
field names, for the service-contracts tool.
"""

from deepthought.analysis.tools.service_contracts.contributions import (
    NAME_CONVERTERS,
)
from deepthought.core.plugins import Plugin

from .converters import CONVERTERS


def register(registry):
    registry.contribute(NAME_CONVERTERS, CONVERTERS)


PLUGIN = Plugin(
    name="humps",
    kind="framework",
    languages=("python",),
    documentation=("https://github.com/nficano/humps",),
    register=register,
)
