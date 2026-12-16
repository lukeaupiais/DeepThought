"""@hey-api/openapi-ts: the plugin manifest and what it registers.

It reads the request type a generated client function takes (its
``Data`` type: ``body``, ``path``, ``query``, ``url``) as the body it
sends, for the service-contracts tool.
"""

from deepthought.analysis.tools.service_contracts.contributions import WIRE_NAMES
from deepthought.core.plugins import Plugin

from .wire import WIRE_NAMES as REQUEST_SHAPES


def register(registry):
    registry.contribute(WIRE_NAMES, REQUEST_SHAPES)


PLUGIN = Plugin(
    name="hey_api",
    kind="framework",
    languages=("typescript", "javascript"),
    documentation=(
        "https://heyapi.dev/openapi-ts/output/sdk",
        "https://heyapi.dev/openapi-ts/output/typescript",
    ),
    register=register,
)
