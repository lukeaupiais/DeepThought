"""TypeScript (and JavaScript): the plugin manifest and what it registers.

So far it registers its refactoring engine (the TypeScript language
service) with the refactor tool,
the names its fields travel under in JSON with the service-contracts
tool, the pass naming type literal members in scip-typescript's indexes
with the SCIP tool, and the field writes the index does not record with
the tree-sitter tool, with the fields and methods the templates of Vue
components read; its other parts still reach the tools
directly while the language is brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import ENGINES
from deepthought.analysis.tools.scip.contributions import INDEX_PASSES
from deepthought.analysis.tools.service_contracts.contributions import WIRE_NAMES
from deepthought.analysis.tools.tree_sitter.contributions import (
    FILE_NAMES,
    TEMPLATE_READS,
    UNNAMED_FIELD_WRITES,
)
from deepthought.core.plugins import Plugin

from .literal_members import INDEX_PASS
from .refactor import ENGINE
from .templates import vue as vue_templates
from .tree_sitter import file_names
from .tree_sitter import scan as unnamed_field_writes
from .wire import WIRE_NAMES as FIELD_NAMES


def register(registry):
    registry.contribute(ENGINES, ENGINE)
    registry.contribute(WIRE_NAMES, FIELD_NAMES)
    registry.contribute(INDEX_PASSES, INDEX_PASS)
    registry.contribute(UNNAMED_FIELD_WRITES, unnamed_field_writes)
    registry.contribute(FILE_NAMES, file_names)
    registry.contribute(TEMPLATE_READS, vue_templates.read)


PLUGIN = Plugin(
    name="typescript",
    kind="language",
    languages=("typescript", "javascript"),
    documentation=(
        "https://github.com/microsoft/TypeScript/wiki/Using-the-Language-Service-API",
        "https://tc39.es/ecma262/",
        "https://tc39.es/ecma262/#sec-json.stringify",
        "https://github.com/vuejs/language-tools",
    ),
    register=register,
)
