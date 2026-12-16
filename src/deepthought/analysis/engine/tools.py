"""The analysis tools and the plugins the engine loads.

Each tool registers itself with ``register_tool`` when its ``tool`` module
is imported; ``load_tools`` imports every one, so that the registry (and the
evidence rules the tools declare) is complete in this process.

Each package under ``deepthought.analysis.adapters.languages`` and
``deepthought.analysis.adapters.frameworks`` that has a ``plugin`` module
defines ``PLUGIN``; ``load_plugins`` imports every one and loads it into the
contribution registry, languages first, each kind in name order.
"""

import importlib
import importlib.util
import pkgutil

from ...core.plugins import plugin_registry
from ...core.tools.registry import tool_registry
from .. import adapters

TOOL_PACKAGES = (
    "tree_sitter",
    "scip",
    "components",
    "data_contracts",
    "service_contracts",
)

PLUGIN_KINDS = ("languages", "frameworks")


def load_tools():
    """The tool registry, with every analysis tool registered."""
    for name in TOOL_PACKAGES:
        importlib.import_module(f"deepthought.analysis.tools.{name}.tool")
    return tool_registry


def plugin_modules():
    """The dotted names of every plugin module, in load order."""
    names = []
    for kind in PLUGIN_KINDS:
        package = importlib.import_module(f"{adapters.__name__}.{kind}")
        for found in sorted(
            pkgutil.iter_modules(package.__path__), key=lambda m: m.name
        ):
            # ``_template`` is the folder to copy, not a plugin.
            if not found.ispkg or found.name.startswith("_"):
                continue
            name = f"{package.__name__}.{found.name}"
            if importlib.util.find_spec(f"{name}.plugin") is not None:
                names.append(f"{name}.plugin")
    return names


def load_plugins():
    """The contribution registry, with every plugin loaded."""
    for name in plugin_modules():
        plugin_registry.load(importlib.import_module(name).PLUGIN)
    return plugin_registry
