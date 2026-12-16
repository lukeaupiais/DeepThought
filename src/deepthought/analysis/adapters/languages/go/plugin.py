"""Go: the plugin manifest and what it registers.

So far it registers its refactoring engine (gopls and go/types), gofmt as
its formatter and its ``//go:generate`` directives as code generators
with the refactor tool,
and the names encoding/json sends struct fields under with the
service-contracts tool; its other parts still reach the tools directly while the
language is brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import (
    ENGINES,
    FORMATTERS,
    GENERATORS,
)
from deepthought.analysis.tools.service_contracts.contributions import WIRE_NAMES
from deepthought.core.plugins import Plugin

from .format import FORMATTER
from .generate import GENERATOR
from .refactor import ENGINE
from .wire import WIRE_NAMES as JSON_NAMES


def register(registry):
    registry.contribute(ENGINES, ENGINE)
    registry.contribute(FORMATTERS, FORMATTER)
    registry.contribute(GENERATORS, GENERATOR)
    registry.contribute(WIRE_NAMES, JSON_NAMES)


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
    ),
    register=register,
)
