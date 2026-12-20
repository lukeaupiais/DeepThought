"""Python: the plugin manifest and what it registers.

So far it registers its refactoring engine (rope) and formatter (black)
with the refactor tool,
the names its fields travel under in JSON with the service-contracts
tool, and the field writes the index does not record and the fields Jinja
templates read with the tree-sitter tool;
its other parts still reach the tools directly while the language is
brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import ENGINES, FORMATTERS
from deepthought.analysis.tools.service_contracts.contributions import WIRE_NAMES
from deepthought.analysis.tools.tree_sitter.contributions import (
    FILE_NAMES,
    TEMPLATE_READS,
    UNNAMED_FIELD_WRITES,
)
from deepthought.core.plugins import Plugin

from .format import FORMATTER
from .refactor import ENGINE
from .toolchain.templates import read as template_reads
from .tree_sitter import file_names
from .tree_sitter import scan as unnamed_field_writes
from .wire import WIRE_NAMES as FIELD_NAMES


def register(registry):
    registry.contribute(ENGINES, ENGINE)
    registry.contribute(FORMATTERS, FORMATTER)
    registry.contribute(WIRE_NAMES, FIELD_NAMES)
    registry.contribute(UNNAMED_FIELD_WRITES, unnamed_field_writes)
    registry.contribute(FILE_NAMES, file_names)
    registry.contribute(TEMPLATE_READS, template_reads)


PLUGIN = Plugin(
    name="python",
    kind="language",
    languages=("python",),
    documentation=(
        "https://docs.python.org/3/reference/",
        "https://rope.readthedocs.io/en/latest/library.html",
        "https://black.readthedocs.io/en/stable/usage_and_configuration/",
        "https://docs.python.org/3/library/dataclasses.html#dataclasses.asdict",
        "https://jinja.palletsprojects.com/en/stable/api/",
        "https://flask.palletsprojects.com/en/stable/api/#flask.render_template",
        "https://www.starlette.io/templates/",
    ),
    register=register,
)
