"""FastStream: the destinations services publish to and subscribe to."""

from deepthought.analysis.tools.service_contracts.contributions import (
    MESSAGE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare


def register(registry):
    registry.contribute(MESSAGE_READERS, prepare)


PLUGIN = Plugin(
    name="faststream",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://faststream.ag2.ai/latest/getting-started/subscription/",
        "https://faststream.ag2.ai/latest/getting-started/publishing/",
    ),
    register=register,
)
