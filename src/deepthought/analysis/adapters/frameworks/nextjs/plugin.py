"""Next.js: API routes, read from the file system."""

from deepthought.analysis.tools.service_contracts.contributions import (
    PROJECT_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare


def register(registry):
    registry.contribute(PROJECT_ROUTE_READERS, prepare)


PLUGIN = Plugin(
    name="nextjs",
    kind="framework",
    languages=("javascript", "typescript"),
    documentation=(
        "https://nextjs.org/docs/pages/building-your-application/routing/api-routes",
        "https://nextjs.org/docs/app/building-your-application/routing/route-handlers",
    ),
    register=register,
)
