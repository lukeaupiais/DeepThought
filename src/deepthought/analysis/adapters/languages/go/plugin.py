"""Go: the plugin manifest and what it registers.

So far it registers its refactoring engine (gopls and go/types) with the
refactor tool; its other parts still reach the tools directly while the
language is brought into the plugin template.
"""

from deepthought.analysis.tools.refactor.contributions import ENGINES
from deepthought.core.plugins import Plugin

from .refactor import ENGINE


def register(registry):
    registry.contribute(ENGINES, ENGINE)


PLUGIN = Plugin(
    name="go",
    kind="language",
    languages=("go",),
    documentation=(
        "https://go.dev/ref/spec",
        "https://go.dev/gopls/features/transformation",
        "https://pkg.go.dev/golang.org/x/tools/go/packages",
    ),
    register=register,
)
