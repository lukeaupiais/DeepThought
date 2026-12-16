"""AnalysisTool plugin port; optional grammars remain lazily provisioned."""

from ..core.tools.base import AnalysisTool, ToolCapability, ToolMetadata
from ..core.tools.contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from ..core.tools.registry import ToolRegistry, register_tool, tool_registry
from ..analysis.tools.tree_sitter.tool import TreeSitterTool
from ..analysis.tools.scip.tool import ScipAnalysisTool
from ..analysis.tools.components.tool import ComponentsTool
from ..analysis.tools.data_contracts.tool import DataContractTool
from ..analysis.tools.service_contracts.tool import ServiceContractTool

__all__ = [
    "AnalysisTool",
    "NodeData",
    "RelationshipData",
    "StandardizedOutput",
    "ToolCapability",
    "ToolExecutionMetadata",
    "ToolMetadata",
    "ToolRegistry",
    "TreeSitterTool",
    "ScipAnalysisTool",
    "ComponentsTool",
    "DataContractTool",
    "ServiceContractTool",
    "register_tool",
    "tool_registry",
]
