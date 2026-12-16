"""RedBeanNode: the tables code names as bean types."""

from deepthought.analysis.tools.data_contracts.contributions import (
    NAME_TEXT_FAMILIES,
)
from deepthought.core.plugins import Plugin

from .data_contracts import FAMILY


def register(registry):
    registry.contribute(NAME_TEXT_FAMILIES, FAMILY)


PLUGIN = Plugin(
    name="redbean_node",
    kind="framework",
    languages=("typescript", "javascript"),
    documentation=("https://github.com/louislam/redbean-node",),
    register=register,
)
