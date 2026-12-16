"""ASP.NET Core: controller and minimal API routes, read from C# syntax."""

from deepthought.analysis.tools.service_contracts.contributions import (
    FILE_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import aspnet_routes


def register(registry):
    registry.contribute(FILE_ROUTE_READERS, aspnet_routes)


PLUGIN = Plugin(
    name="aspnet",
    kind="framework",
    languages=("csharp",),
    documentation=(
        "https://learn.microsoft.com/aspnet/core/mvc/controllers/routing",
        "https://learn.microsoft.com/aspnet/core/fundamentals/minimal-apis/route-handlers",
    ),
    register=register,
)
