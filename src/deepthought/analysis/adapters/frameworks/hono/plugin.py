"""Hono: the plugin manifest and what it registers.

The context its handlers send their body through, for the
service-contracts tool.
"""

from deepthought.analysis.tools.service_contracts.contributions import (
    SCRIPT_REPLY_OBJECTS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import REPLIES


def register(registry):
    for reply in REPLIES:
        registry.contribute(SCRIPT_REPLY_OBJECTS, reply)


PLUGIN = Plugin(
    name="hono",
    kind="framework",
    languages=("typescript", "javascript"),
    documentation=("https://hono.dev/docs/api/context#json",),
    register=register,
)
