"""The package layout contract of docs/architecture.md.

Rules apply to modules that have moved into a layer package. Modules still at
the root of ``deepthought`` are listed in ``LEGACY_ROOT`` until they move; the
list may only shrink.
"""

import ast
from pathlib import Path
import unittest

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "deepthought"

# Modules at the package root that have not moved into their layer yet.
LEGACY_ROOT = frozenset()
ROOT_MODULES = frozenset({"__init__", "__main__", "_version"})

# Folders at the package root that have not moved yet: packages and the
# helper programs of root modules.
LEGACY_ROOT_FOLDERS = frozenset()
LAYERS = frozenset(
    {"common", "core", "storage", "analysis", "query", "planning", "apps"}
)
# Development tooling, outside the engine's layers.
TOOLING = frozenset({"evaluation"})

# What each layer may import, besides itself and legacy root modules.
ALLOWED = {
    "common": set(),
    "core": {"common"},
    "storage": {"core", "common"},
    "analysis": {"storage", "core", "common"},
    "query": {"analysis", "storage", "core", "common"},
    "planning": {"query", "analysis", "storage", "core", "common"},
    "apps": {"planning", "query", "analysis", "storage", "core", "common"},
}

# A folder holds at most this many loose modules (``__init__``, ``__main__``,
# ``contributions``, ``plugin`` and ``tool`` not counted); past it, files are grouped into named
# sub-packages (docs/architecture.md). Folders still over the limit, with
# their current count: a count may only fall, and a folder leaves the list
# once it is within the limit.
LOOSE_MODULE_LIMIT = 10
CROWDED_FOLDERS = {
    "analysis/tools/service_contracts": 47,
    "common": 12,
    "planning": 17,
    "tests": 374,
}
UNCOUNTED = frozenset({"__init__", "__main__", "contributions", "plugin", "tool"})

# Plugins (``analysis/adapters/<kind>/<name>``) not yet in the plugin template:
# a plugin.py that registers its contributions, and a README.md. Each leaves
# this list when it is brought into the template.
PLUGINS_BEFORE_TEMPLATE = frozenset(
    """
    frameworks/aspnet
    frameworks/aws_cdk
    frameworks/aws_sdk
    frameworks/connect
    frameworks/django_rest_framework
    frameworks/falcon
    frameworks/fastapi
    frameworks/fastify
    frameworks/faststream
    frameworks/faust
    frameworks/flask
    frameworks/flask_appbuilder
    frameworks/gorm
    frameworks/hapi
    frameworks/laravel
    frameworks/litestar
    frameworks/nextjs
    frameworks/nitro
    frameworks/oapi_codegen
    frameworks/observability
    frameworks/openapi_generator
    frameworks/prisma
    frameworks/pytest
    frameworks/redux
    frameworks/spring
    frameworks/spring_cloud_stream
    frameworks/sqlalchemy
    frameworks/sqlc
    frameworks/starlette
    frameworks/svelte
    frameworks/sveltekit
    frameworks/temporal
    frameworks/tornado
    frameworks/trpc
    frameworks/ts_rest
    frameworks/typeorm
    frameworks/vue
    languages/go
    languages/java
    languages/python
    languages/typescript
    """.split()
)

# Imports that break a rule today, each with the reason it is allowed for
# now: (importing module, imported module) -> reason. Remove an entry when
# the import goes.
KNOWN_EXCEPTIONS = {
    (
        "deepthought.analysis.adapters.frameworks.django.data_contracts",
        "deepthought.analysis.adapters.languages.python.dependencies",
    ): "reads the declared Django release; goes once Python registers it",
    (
        "deepthought.analysis.adapters.frameworks.gorm.naming",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "finds the Go toolchain; goes once Go registers it",
    (
        "deepthought.analysis.adapters.languages.python.ast_facts",
        "deepthought.analysis.adapters.frameworks.pytest.fixtures",
    ): "one ast pass for every Python reader; goes once frameworks register",
    (
        "deepthought.analysis.adapters.languages.python.ast_facts",
        "deepthought.analysis.adapters.frameworks.fastapi.dependencies",
    ): "one ast pass for every Python reader; goes once frameworks register",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.frameworks.pytest.fixture_probes",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.languages.go.callgraph",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.languages.go.dependencies",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.languages.python.dependencies",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.languages.python.protocols",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.languages.python.pyright_calls",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.languages.typescript.callgraph",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.scip.indexers",
        "deepthought.analysis.adapters.languages.typescript.dependencies",
    ): "language parts of indexing; move into plugins with registration",
    (
        "deepthought.analysis.tools.components.deployments",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "language and framework parts of the components tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.calls",
        "deepthought.analysis.adapters.languages.typescript.modules",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.syntax",
        "deepthought.analysis.adapters.frameworks.svelte.sfc",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.syntax",
        "deepthought.analysis.adapters.frameworks.vue.sfc",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.frameworks.fastapi.dependencies",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.frameworks.pytest.fixtures",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.go.callgraph",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.go.interfaces",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.go.types_implements",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.python.ast_facts",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.python.pyright_calls",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.python.runtime",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.python.value_calls",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.typescript.callgraph",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.typescript.implements",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.tree_sitter.tool",
        "deepthought.analysis.adapters.languages.typescript.modules",
    ): "language and framework parts of the tree-sitter tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.frameworks.django.data_contracts",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.frameworks.gorm.naming",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.frameworks.prisma.schema",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.frameworks.sqlalchemy.generic_models",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.frameworks.sqlc.models",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.frameworks.typeorm.naming",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.languages.typescript.dependencies",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.languages.typescript.modules",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.languages.typescript.receivers",
    ): "language and framework parts of the data-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.config_documents",
        "deepthought.analysis.adapters.languages.python.runtime",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.grpc",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.grpc",
        "deepthought.analysis.adapters.languages.typescript.dependencies",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.languages.go.callgraph",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.languages.typescript.callgraph",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.languages.typescript.dependencies",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.languages.typescript.facts",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.languages.typescript.modules",
    ): "language and framework parts of the service-contracts tool; move into plugins with registration",
    (
        "deepthought.analysis.engine.generated_files",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "language and framework parts of the engine; move into plugins with registration",
    (
        "deepthought.analysis.engine.grammar_gaps",
        "deepthought.analysis.adapters.languages.typescript.modules",
    ): "language and framework parts of the engine; move into plugins with registration",
    (
        "deepthought.analysis.engine.orchestrator",
        "deepthought.analysis.adapters.frameworks.svelte.sfc",
    ): "language and framework parts of the engine; move into plugins with registration",
    (
        "deepthought.analysis.engine.orchestrator",
        "deepthought.analysis.adapters.frameworks.vue.sfc",
    ): "language and framework parts of the engine; move into plugins with registration",
    (
        "deepthought.analysis.engine.orchestrator",
        "deepthought.evaluation",
    ): "the kept tool-output cache lives in evaluation; it moves into the engine",
    (
        "deepthought.query.blast_radius",
        "deepthought.analysis.adapters.frameworks.observability.libraries",
    ): "reads which libraries are observability; moves into a registry",
    (
        "deepthought.planning.contract_checks",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "builds its Go helper with the Go plugin's builder; the builder moves to a shared place",
    (
        "deepthought.planning.edit_check",
        "deepthought.analysis.adapters.languages.go.facts",
    ): "builds its Go helper with the Go plugin's builder; the builder moves to a shared place",
    (
        "deepthought.query.service",
        "deepthought.planning.check",
    ): "the query service serves the plan tools; they move to a planning service",
    (
        "deepthought.query.service",
        "deepthought.planning.gate",
    ): "the query service serves the plan tools; they move to a planning service",
    (
        "deepthought.query.service",
        "deepthought.planning.review",
    ): "the query service serves the plan tools; they move to a planning service",
    (
        "deepthought.query.service",
        "deepthought.planning.session",
    ): "the query service serves the plan tools; they move to a planning service",
    (
        "deepthought.apps.graph_cli",
        "deepthought.analysis.adapters.languages.go.callgraph",
    ): "starts the Go call graph early; becomes a plugin startup hook",
    (
        "deepthought.apps.graph_cli",
        "deepthought.evaluation.neo4j",
    ): "records queries for evaluation runs; the recorder moves into query",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.aspnet.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.aws_cdk.constructs",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.adapters.frameworks.aws_cdk.constructs",
        "deepthought.analysis.adapters.frameworks.aws_sdk.messaging",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.aws_sdk.messaging",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.spring_cloud_stream.bindings",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.adapters.frameworks.tornado.routes",
        "deepthought.analysis.adapters.frameworks.django.service_contracts",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.adapters.frameworks.django.service_contracts",
        "deepthought.analysis.adapters.frameworks.django_rest_framework.routers",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.falcon.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.fastify.plugins",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.faststream.brokers",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.faust.streams",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.flask_appbuilder.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.adapters.frameworks.flask_appbuilder.routes",
        "deepthought.analysis.adapters.frameworks.flask.views",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.flask.views",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.hapi.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.php",
        "deepthought.analysis.adapters.frameworks.laravel.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.laravel.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.litestar.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.adapters.frameworks.sveltekit.routes",
        "deepthought.analysis.adapters.frameworks.nextjs.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.nextjs.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.nitro.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.oapi_codegen.clients",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.openapi",
        "deepthought.analysis.adapters.frameworks.openapi_generator.gradle",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.adapters.frameworks.spring_cloud_stream.bindings",
        "deepthought.analysis.adapters.frameworks.spring.web",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.data_contracts.tables",
        "deepthought.analysis.adapters.frameworks.spring.web",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.data_contracts.tool",
        "deepthought.analysis.adapters.frameworks.spring.web",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.messaging",
        "deepthought.analysis.adapters.frameworks.spring.web",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.spring.web",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.starlette.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.sveltekit.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.adapters.frameworks.falcon.routes",
        "deepthought.analysis.adapters.frameworks.tornado.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.tornado.routes",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.trpc.procedures",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.script_proxies",
        "deepthought.analysis.adapters.frameworks.ts_rest.contracts",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.ts_rest.contracts",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.temporal.queues",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.redux.actions",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.tool",
        "deepthought.analysis.adapters.frameworks.redux.slices",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.datastores",
        "deepthought.analysis.adapters.frameworks.connect.clients",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.grpc",
        "deepthought.analysis.adapters.frameworks.connect.clients",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
    (
        "deepthought.analysis.tools.service_contracts.redis_pubsub",
        "deepthought.analysis.adapters.frameworks.connect.clients",
    ): "the service-contracts tool calls this framework's reader directly; goes once frameworks register readers",
}


def module_name(path):
    parts = list(path.relative_to(PACKAGE.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def engine_modules():
    for path in sorted(PACKAGE.rglob("*.py")):
        if "native" in path.relative_to(PACKAGE).parts:
            continue
        if path.relative_to(PACKAGE).parts[0] in LEGACY_ROOT_FOLDERS:
            continue
        yield path


def imported(path):
    """Every ``deepthought`` module ``path`` imports, as dotted names."""
    name = module_name(path)
    package = name if path.name == "__init__.py" else name.rsplit(".", 1)[0]
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - node.level + 1]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            if module != "deepthought" and not module.startswith("deepthought."):
                continue
            for alias in node.names:
                target = f"{module}.{alias.name}"
                found.add(target if _is_module(target) else module)
        elif isinstance(node, ast.Import):
            found.update(
                alias.name
                for alias in node.names
                if alias.name.startswith("deepthought.")
            )
    return found


def _is_module(name):
    path = PACKAGE.parent.joinpath(*name.split("."))
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def layer(name):
    """The layer of a dotted module name, or None for root modules."""
    parts = name.split(".")
    if len(parts) < 2 or parts[1] not in LAYERS | TOOLING:
        return None
    return parts[1]


def adapter(name):
    """('languages'|'frameworks', adapter name) of a module, else None."""
    parts = name.split(".")
    if parts[1:3] == ["analysis", "adapters"] and len(parts) >= 5:
        return parts[3], parts[4]
    return None


def part(name):
    """'tools', 'engine' or 'adapters' for a module of the analysis layer."""
    parts = name.split(".")
    return parts[2] if parts[1:2] == ["analysis"] and len(parts) > 2 else None


def violations():
    found = {}
    for path in engine_modules():
        source = module_name(path)
        source_layer = layer(source)
        if source_layer is None or source_layer in TOOLING:
            continue
        for target in imported(path):
            target_layer = layer(target)
            if target_layer is None:
                continue  # a root module that has not moved yet
            if target_layer in TOOLING:
                found[(source, target)] = "imports development tooling"
            elif target_layer != source_layer and target_layer not in ALLOWED.get(
                source_layer, set()
            ):
                found[(source, target)] = f"{source_layer} imports {target_layer}"
            elif adapter(target) and adapter(target) != adapter(source):
                found[(source, target)] = (
                    "a plugin imports another plugin"
                    if adapter(source)
                    else "reaches a plugin instead of what it registered"
                )
            elif adapter(source) and part(target) == "engine":
                found[(source, target)] = "a plugin imports the engine"
    return found


class LayoutTest(unittest.TestCase):
    def test_no_new_modules_at_the_root(self):
        root = {path.stem for path in PACKAGE.glob("*.py")} - ROOT_MODULES
        self.assertEqual(
            root - LEGACY_ROOT,
            set(),
            "new modules belong in a layer package (docs/architecture.md)",
        )
        self.assertEqual(
            LEGACY_ROOT - root,
            set(),
            "moved modules must leave LEGACY_ROOT",
        )

    def test_no_new_folders_at_the_root(self):
        folders = {
            path.name
            for path in PACKAGE.iterdir()
            if path.is_dir() and path.name != "__pycache__"
        }
        self.assertEqual(folders - LEGACY_ROOT_FOLDERS - LAYERS - TOOLING, set())
        self.assertEqual(
            LEGACY_ROOT_FOLDERS - folders,
            set(),
            "moved folders must leave LEGACY_ROOT_FOLDERS",
        )

    def test_no_module_beside_a_folder_of_the_same_name(self):
        pairs = []
        for directory in [PACKAGE, *PACKAGE.rglob("*")]:
            if not directory.is_dir() or directory.name == "__pycache__":
                continue
            folders = {
                path.name.replace("_", ""): path.name
                for path in directory.iterdir()
                if path.is_dir() and path.name != "__pycache__"
            }
            for module in directory.glob("*.py"):
                twin = folders.get(module.stem.replace("_", ""))
                if twin is not None:
                    pairs.append(f"{module.relative_to(PACKAGE)} beside {twin}/")
        legacy = [pair for pair in pairs if "/" not in pair.split(" beside ")[0]]
        self.assertEqual(sorted(set(pairs) - set(legacy)), [])
        for pair in legacy:
            module = pair.split(".py")[0]
            self.assertIn(module, LEGACY_ROOT, pair)

    def test_helper_programs_live_in_native_folders(self):
        misplaced = []
        for path in PACKAGE.rglob("*"):
            relative = path.relative_to(PACKAGE)
            if relative.parts[0] in LEGACY_ROOT_FOLDERS or not path.is_file():
                continue
            if "__pycache__" in relative.parts or "native" in relative.parts:
                continue
            if relative.parts[:3] == ("apps", "viewer", "app"):
                continue  # the viewer's built web app (web/), not a helper
            if path.suffix in (".go", ".js", ".cjs", ".mjs", ".mod", ".sum"):
                misplaced.append(str(relative))
        self.assertEqual(misplaced, [], "helper programs belong in native/")

    def test_layers_import_only_what_they_may(self):
        found = violations()
        unexpected = {
            pair: reason
            for pair, reason in found.items()
            if pair not in KNOWN_EXCEPTIONS
        }
        self.assertEqual(unexpected, {}, "see docs/architecture.md")
        self.assertEqual(
            sorted(set(KNOWN_EXCEPTIONS) - set(found)),
            [],
            "an exception that no longer happens must leave KNOWN_EXCEPTIONS",
        )

    def test_folders_hold_few_loose_modules(self):
        counts = {}
        for folder in [PACKAGE, *PACKAGE.rglob("*")]:
            relative = folder.relative_to(PACKAGE)
            if not folder.is_dir() or {"__pycache__", "native"} & set(relative.parts):
                continue
            loose = [p for p in folder.glob("*.py") if p.stem not in UNCOUNTED]
            counts[relative.as_posix()] = len(loose)
        counts["tests"] = len(list(Path(__file__).parent.glob("test_*.py")))
        too_many = {
            name: count
            for name, count in counts.items()
            if count > CROWDED_FOLDERS.get(name, LOOSE_MODULE_LIMIT)
        }
        self.assertEqual(too_many, {}, "group loose modules into sub-packages")
        within = sorted(
            name
            for name in CROWDED_FOLDERS
            if counts.get(name, 0) <= LOOSE_MODULE_LIMIT
        )
        self.assertEqual(
            within, [], "a folder within the limit must leave CROWDED_FOLDERS"
        )

    def test_plugins_follow_the_template(self):
        adapters = PACKAGE / "analysis" / "adapters"
        plugins = {
            f"{kind}/{folder.name}": folder
            for kind in ("languages", "frameworks")
            for folder in sorted((adapters / kind).iterdir())
            if folder.is_dir() and folder.name != "__pycache__"
        }
        missing = sorted(
            name
            for name, folder in plugins.items()
            if name not in PLUGINS_BEFORE_TEMPLATE
            and not all((folder / f).is_file() for f in ("plugin.py", "README.md"))
        )
        self.assertEqual(missing, [], "a plugin needs plugin.py and README.md")
        done = sorted(
            name
            for name in PLUGINS_BEFORE_TEMPLATE
            if name in plugins
            and all((plugins[name] / f).is_file() for f in ("plugin.py", "README.md"))
        )
        self.assertEqual(done, [], "a plugin in the template must leave the list")
        self.assertEqual(sorted(PLUGINS_BEFORE_TEMPLATE - set(plugins)), [])

    def test_templates_hold_the_template_files(self):
        """The folders copied to add a plugin or tool hold every part of the
        template (docs/architecture.md)."""
        analysis = PACKAGE / "analysis"
        expected = {
            "adapters/frameworks/_template": ("plugin.py", "README.md"),
            "adapters/languages/_template": (
                "plugin.py",
                "README.md",
                "toolchain/__init__.py",
                "dependencies/__init__.py",
            ),
            "tools/_template": (
                "tool.py",
                "contributions.py",
                "model.py",
                "extract/__init__.py",
                "resolve/__init__.py",
                "emit/__init__.py",
                "README.md",
            ),
        }
        missing = [
            f"{folder}/{name}"
            for folder, names in expected.items()
            for name in names
            if not (analysis / folder / name).is_file()
        ]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
