"""OpenAPI Generator: clients and servers generated from an OpenAPI spec.

So far it registers openapi-generator-cli as a code generator with the
refactor tool; its Gradle reader still reaches the service-contracts tool
directly while the plugin is brought into the template.
"""

from deepthought.analysis.tools.refactor.contributions import GENERATORS
from deepthought.core.plugins import Plugin

from .refactor import GENERATOR


def register(registry):
    registry.contribute(GENERATORS, GENERATOR)


PLUGIN = Plugin(
    name="openapi_generator",
    kind="framework",
    languages=("java", "typescript", "go", "python"),
    documentation=(
        "https://github.com/OpenAPITools/openapi-generator-cli#configuration",
    ),
    register=register,
)
