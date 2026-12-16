"""hapi: route configs, under the prefixes plugins are registered with."""

from deepthought.analysis.tools.service_contracts.contributions import (
    PROJECT_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare


def register(registry):
    registry.contribute(PROJECT_ROUTE_READERS, prepare)


PLUGIN = Plugin(
    name="hapi",
    kind="framework",
    languages=("javascript", "typescript"),
    documentation=(
        "https://hapi.dev/api/#-serverrouteroute",
        "https://hapi.dev/api/#-await-serverregisterplugins-options",
    ),
    register=register,
)
