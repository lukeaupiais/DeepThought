"""Go: the plugin manifest and what it registers.

So far it registers its refactoring engine (gopls and go/types), gofmt as
its formatter and its ``//go:generate`` directives as code generators
with the refactor tool,
the names encoding/json sends struct fields under with the
service-contracts tool, and the struct field writes that name no field with
the tree-sitter tool; its other parts still reach the tools directly while the
language is brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import (
    ENGINES,
    FORMATTERS,
    GENERATORS,
)
from deepthought.analysis.tools.service_contracts.contributions import WIRE_NAMES
from deepthought.analysis.tools.tree_sitter.contributions import (
    FILE_NAMES,
    TEMPLATE_READS,
    UNNAMED_FIELD_WRITES,
)
from deepthought.core.plugins import Plugin

from .format import FORMATTER
from .generate import GENERATOR
from .refactor import ENGINE
from .toolchain.templates import read as template_reads
from .tree_sitter import file_names
from .tree_sitter import scan as unnamed_field_writes
from .wire import WIRE_NAMES as JSON_NAMES


def register(registry):
    registry.contribute(ENGINES, ENGINE)
    registry.contribute(FORMATTERS, FORMATTER)
    registry.contribute(GENERATORS, GENERATOR)
    registry.contribute(WIRE_NAMES, JSON_NAMES)
    registry.contribute(UNNAMED_FIELD_WRITES, unnamed_field_writes)
    registry.contribute(FILE_NAMES, file_names)
    registry.contribute(TEMPLATE_READS, template_reads)


PLUGIN = Plugin(
    name="go",
    kind="language",
    languages=("go",),
    documentation=(
        "https://go.dev/ref/spec",
        "https://go.dev/gopls/features/transformation",
        "https://pkg.go.dev/cmd/gofmt",
        "https://pkg.go.dev/golang.org/x/tools/go/packages",
        "https://pkg.go.dev/encoding/json#Marshal",
        "https://pkg.go.dev/text/template",
    ),
    register=register,
)
