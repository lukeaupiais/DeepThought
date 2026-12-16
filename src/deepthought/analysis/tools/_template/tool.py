"""<Tool>: the AnalysisTool, running its stages in order.

To add a tool, copy this folder to ``tools/<tool>/``, then:

1. Name the tool in ``_get_metadata`` and add its package to
   ``TOOL_PACKAGES`` in ``analysis/engine/tools.py``.
2. Declare the points plugins contribute to in ``contributions.py``, and
   the facts and graph elements in ``model.py``.
3. Fill in the stages: ``extract/`` reads facts, ``resolve/`` links them by
   declared rules (register each with ``core.tools.evidence.register_rule``),
   ``emit/`` builds nodes and relationships. No stage names a language or a
   framework; that comes from plugins.
4. Decorate the class with ``core.tools.registry.register_tool``. (The
   template is not registered, so it never runs.)
5. Write the README and the tests (``tests/test_<tool>_*.py``).
"""

import time

from deepthought._version import __version__
from deepthought.core.tools.base import AnalysisTool, ToolCapability, ToolMetadata
from deepthought.core.tools.contracts import StandardizedOutput, ToolExecutionMetadata

from .emit import emit
from .extract import extract
from .resolve import resolve


class TemplateTool(AnalysisTool):
    def _get_metadata(self):
        return ToolMetadata(
            name="_template",
            version=__version__,
            capabilities={ToolCapability.DEPENDENCY_ANALYSIS},
            supported_languages={"*"},
            requires_binary=False,
            binary_name=None,
            performance_class="unmeasured",
        )

    async def check_availability(self):
        return self.repo_path.is_dir()

    async def analyze(
        self, repo_url, languages=None, file_patterns=None, skip_patterns=None
    ):
        started = time.monotonic()
        facts = extract(sources=[])
        nodes, relationships = emit(facts, resolve(facts))
        return StandardizedOutput(
            nodes,
            relationships,
            ToolExecutionMetadata(
                tool_name="_template",
                tool_version=__version__,
                execution_time_seconds=time.monotonic() - started,
            ),
        )

    async def get_symbol_definitions(self):
        return {}
