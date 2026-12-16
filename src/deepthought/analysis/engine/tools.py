"""The analysis tools the engine runs.

Each tool registers itself with ``register_tool`` when its ``tool`` module
is imported; ``load_tools`` imports every one, so that the registry (and the
evidence rules the tools declare) is complete in this process.
"""

import importlib

from ...core.tools.registry import tool_registry

TOOL_PACKAGES = (
    "tree_sitter",
    "scip",
    "components",
    "data_contracts",
    "service_contracts",
)


def load_tools():
    """The tool registry, with every analysis tool registered."""
    for name in TOOL_PACKAGES:
        importlib.import_module(f"deepthought.analysis.tools.{name}.tool")
    return tool_registry
