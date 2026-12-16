"""SvelteKit: +server endpoints, read from the file system."""

from deepthought.analysis.tools.service_contracts.contributions import (
    PROJECT_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare


def register(registry):
    registry.contribute(PROJECT_ROUTE_READERS, prepare)


PLUGIN = Plugin(
    name="sveltekit",
    kind="framework",
    languages=("javascript", "typescript"),
    documentation=(
        "https://svelte.dev/docs/kit/routing#server",
        "https://svelte.dev/docs/kit/advanced-routing",
    ),
    register=register,
)
