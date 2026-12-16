"""GraphQL Code Generator: the plugin manifest and what it registers."""

from deepthought.analysis.tools.refactor.contributions import GENERATORS
from deepthought.core.plugins import Plugin

from .refactor import GENERATOR


def register(registry):
    registry.contribute(GENERATORS, GENERATOR)


PLUGIN = Plugin(
    name="graphql_codegen",
    kind="framework",
    languages=("typescript", "javascript"),
    documentation=(
        "https://the-guild.dev/graphql/codegen/docs/config-reference/codegen-config",
    ),
    register=register,
)
