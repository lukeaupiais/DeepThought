"""oapi-codegen: Go clients generated from an OpenAPI spec."""

from deepthought.analysis.tools.service_contracts.contributions import (
    GENERATED_CLIENTS,
    GeneratedClients,
)
from deepthought.core.plugins import Plugin

from .service_contracts import generated_requests


def register(registry):
    registry.contribute(
        GENERATED_CLIENTS,
        GeneratedClients(
            read=generated_requests,
            client="oapi-codegen",
            replaces=frozenset({"go-net-http"}),
        ),
    )


PLUGIN = Plugin(
    name="oapi_codegen",
    kind="framework",
    languages=("go",),
    documentation=(
        "https://github.com/oapi-codegen/oapi-codegen#generating-api-clients",
        "https://github.com/oapi-codegen/oapi-codegen#usage",
    ),
    register=register,
)
