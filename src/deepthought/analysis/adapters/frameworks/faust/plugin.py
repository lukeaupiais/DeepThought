"""Faust: the Kafka topics stream processors consume and send to."""

from deepthought.analysis.tools.service_contracts.contributions import (
    MESSAGE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare


def register(registry):
    registry.contribute(MESSAGE_READERS, prepare)


PLUGIN = Plugin(
    name="faust",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://faust-streaming.github.io/faust/userguide/agents.html",
        "https://faust-streaming.github.io/faust/userguide/tables.html",
    ),
    register=register,
)
