# Architecture

This is the layout contract for `src/deepthought`. Every change follows it,
and `tests/test_layout.py` enforces it. It keeps the shape of the original
engine (Code_to_Graph `libs/`). That engine had shared core libraries, an
analysis engine that runs plugin tools, and per-language configuration kept
apart from the engine.

## Layers

```
apps/          command lines, MCP server, viewer          (= applications/*)
planning/      change plans kept in the graph             (= libs/planning)
query/         reads over a stored graph                  (= analysis/engine/data_access, core/context)
analysis/      source code -> graph facts                 (= libs/analysis)
  engine/        runs the registered tools, composes their outputs
  tools/<tool>/  plugin tools: tool.py implements AnalysisTool
  adapters/
    languages/<language>/    what one language contributes
    frameworks/<framework>/  what one framework or library contributes
storage/       Neo4j writer, schema, connection           (= libs/storage)
core/          models, identity, the tool plugin interface (= libs/core)
common/        utilities with no DeepThought imports     (= libs/common)
evaluation/    benchmark and evaluation harness (development only)
```

A layer imports only from layers below it. Nothing imports from `apps`, and
`evaluation` is development tooling that nothing in the engine imports.

| Package | May import |
|---|---|
| `common` | nothing else in `deepthought` |
| `core` | `common` |
| `storage` | `core`, `common` |
| `analysis.tools.<tool>` | other tools, `storage`, `core`, `common` |
| `analysis.adapters.<kind>.<name>` | `analysis.tools`, `storage`, `core`, `common`, its own package |
| `analysis.engine` | `analysis.tools`, the `analysis.adapters` loader, `storage`, `core`, `common` |
| `query` | `analysis`, `storage`, `core`, `common` |
| `planning` | `query`, `analysis`, `storage`, `core`, `common` |
| `apps` | everything |

Plugins depend on tools and core, never the other way round. No tool and
no part of the engine imports a language or framework plugin. The engine
loads the plugins through `deepthought.analysis.adapters`, and each plugin
registers what it contributes.

## Three kinds of plugin around one core

**Core** (`core/`, `common/`) knows only general ideas: file, declaration,
call, route, table, message, component. It holds the graph model, the
evidence types and the plugin registries. It never names a language, a
framework or a tool.

**Analysis tools** (`analysis/tools/<tool>/`) answer "how do we get
facts?". Each tool is a mechanism that works across languages: `scip` reads
compiler indexes, `tree_sitter` parses syntax, `components` reads manifests
and deployment files, `data_contracts` reads tables and SQL, and
`service_contracts` reads HTTP, gRPC and queues. A tool says nothing about
any particular language or framework.

**Language plugins** (`analysis/adapters/languages/<language>/`) answer
"what does this language bring?". When one loads, it contributes to the
tools: its grammar to tree-sitter, its indexer (scip-python, scip-go,
scip-typescript) to SCIP, how its dependencies install, and its own
compiler facts (Go's type checker, the TypeScript checker).

**Framework plugins** (`analysis/adapters/frameworks/<framework>/`) answer
"what does this framework mean?". Each one is that framework's documented
behaviour, contributed to a tool: Django routes to service contracts,
Prisma models to data contracts, NestJS injection to calls. Each one
declares the language it builds on.

The rules:

- A plugin is self-contained. It holds everything specific to its language
  or framework: the parser or compiler bridge, the pinned helper program,
  and the rules taken from its own documentation.
- Plugins never import each other. A framework plugin declares its
  language, and does not import that language's plugin. Code that two
  plugins need is shared, so it belongs in a tool, `core` or `common`.
- Tools and the engine never import a plugin. They use only what plugins
  registered, so adding a language or a framework only ever adds a folder.
- No plugin holds logic that is not specific to it. Anything reusable goes
  into a tool, `core` or `common`.

Framework knowledge must come from the framework's documented behaviour.
It must work on every repository that uses the framework, never on one
codebase's names (see the first rule in `AGENTS.md`).

## Packages and files

- One package per concern. A module never sits beside a folder with the same
  name, or one that differs only by underscores (`prisma_schema.py` beside
  `prismaschema/`). The module and its helper files make one package.
- Helper programs in other languages (Go, JavaScript, a Python script run in
  another interpreter) live in a `native/` folder inside the package that
  runs them. A `native/` folder holds no Python modules of the engine.
- A module inside a package does not repeat the package name: use
  `adapters/languages/go/facts.py`, not `go/go_facts.py`.
- Plugin tools are packages: `analysis/tools/<tool>/tool.py` defines the
  `AnalysisTool` subclass and registers it.
- No new modules at the root of `deepthought`. The root keeps only
  `__init__.py`, `__main__.py` and `_version.py`. The modules still there are
  being moved, and the test lists them.

## Pull requests

- Keep each pull request to one move or one change, so it can be reviewed on
  its own. Moving a package is one pull request. Changing its code is
  another.
- A move changes no behaviour. Its description says what moved and why. It
  also shows that the tests give the same results as `main`, and that the
  graph output on sample repositories is byte-identical.

## Moving modules out of the root

The modules still at the root of `deepthought` move package by package. The
target of each is listed in the restructuring plan. Each move does the
following:

1. Move the files with `git mv`, so their history follows.
2. Rewrite every import and dotted reference in the source, tests, tools and
   docs.
3. Remove the moved modules from `LEGACY_ROOT` in `tests/test_layout.py`.
4. Add any import that still breaks a rule to `KNOWN_EXCEPTIONS`, with the
   reason. Exceptions are temporary. They go once the code moves to the
   plugin that owns it, or once the tool reads the plugin's contribution
   from a registry instead of importing it.
