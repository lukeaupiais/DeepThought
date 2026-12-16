"""sqlc: typed query code generated from SQL.

So far it registers sqlc as a code generator with the refactor tool; its
model reader still reaches the data-contracts tool directly while the
plugin is brought into the template.
"""

from deepthought.analysis.tools.refactor.contributions import GENERATORS
from deepthought.core.plugins import Plugin

from .refactor import GENERATOR


def register(registry):
    registry.contribute(GENERATORS, GENERATOR)


PLUGIN = Plugin(
    name="sqlc",
    kind="framework",
    languages=("go",),
    documentation=("https://docs.sqlc.dev/en/latest/reference/config.html",),
    register=register,
)
