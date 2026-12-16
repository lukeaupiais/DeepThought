"""Nitro (Nuxt's server engine): server routes, read from the file system."""

from deepthought.analysis.tools.service_contracts.contributions import (
    PROJECT_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare


def register(registry):
    registry.contribute(PROJECT_ROUTE_READERS, prepare)


PLUGIN = Plugin(
    name="nitro",
    kind="framework",
    languages=("javascript", "typescript"),
    documentation=(
        "https://nitro.build/guide/routing",
        "https://nuxt.com/docs/guide/directory-structure/server",
    ),
    register=register,
)
