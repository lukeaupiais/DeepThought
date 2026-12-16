"""Turning source code into graph facts: the engine that runs the tools, the
plugin tools themselves, and the language and framework adapters they use.
"""

import importlib

from ..core.plugins import plugin_registry


def _load_plugins():
    importlib.import_module("deepthought.analysis.engine.tools").load_plugins()


# Plugins load the first time a tool reads a contribution, whichever way the
# tool was reached (the engine, a command, or a test using one tool).
plugin_registry.discover = _load_plugins
