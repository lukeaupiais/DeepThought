"""Koa: the plugin manifest and what it registers.

The context its handlers set their reply body on, for the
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
    name="koa",
    kind="framework",
    languages=("typescript", "javascript"),
    documentation=("https://koajs.com/#response",),
    register=register,
)
