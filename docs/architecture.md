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
`service_contracts` reads HTTP, gRPC and queues. `refactor` is the one
tool that writes rather than reads: it carries out the mechanical edits of a
settled plan through the refactoring tool each language contributes. A tool
says nothing about any particular language or framework.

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
  `AnalysisTool` subclass and registers it. `analysis/engine/tools.py` lists
  the tool packages, and `load_tools()` imports them, so that the registry
  holds every tool.
- No modules at the root of `deepthought` besides `__init__.py`,
  `__main__.py` and `_version.py`, and no folders besides the layers.

## Plugin and tool template

Every plugin and every tool has the same fixed layout, so the same thing is
always in the same place.

```
analysis/adapters/frameworks/<framework>/
  plugin.py        manifest (name, language, documented source) and register()
  <tool>.py        one module per tool it feeds, named after that tool:
                   service_contracts.py, data_contracts.py, calls.py, ...
  native/          helper programs, if any
  README.md        what it reads, from which documentation, known limits

analysis/adapters/languages/<language>/
  plugin.py        manifest and register()
  toolchain/       bridges to the language's own compiler or runtime
  dependencies/    how its packages install for indexing
  <tool>.py        contributions named after the tool they feed:
                   tree_sitter.py (grammar, rules), scip.py (indexer), ...
  native/   README.md

analysis/tools/<tool>/
  tool.py          the AnalysisTool: runs the stages in order
  contributions.py the interface plugins implement, and its registry
  model.py         the facts and graph elements the tool emits
  extract/  resolve/  emit/    the stages, language-free
  native/   README.md
```

To add a framework, a language or a tool, copy its `_template` folder and
follow the steps at the top of the copied `plugin.py` or `tool.py`:

- `analysis/adapters/frameworks/_template/`
- `analysis/adapters/languages/_template/`
- `analysis/tools/_template/`

The engine never loads a `_template` folder. Tests keep the templates
complete and loadable, so a copy starts from working code.

A folder holds at most ten loose modules (`__init__`, `__main__`,
`contributions`, `plugin` and `tool` not counted). Past that, the files are
grouped into named sub-packages. Tests mirror the source tree: the test of
`src/deepthought/<folder>/<module>.py` is `tests/<folder>/test_<module>.py`,
with an empty `__init__.py` in each test folder. The top-level `tests/`
folder takes no new test files.
`tests/test_layout.py` checks both rules; `CROWDED_FOLDERS` and
`PLUGINS_BEFORE_TEMPLATE` list what has not been brought into shape yet, and
both lists only shrink.

## Pull requests

- Keep each pull request to one move or one change, so it can be reviewed on
  its own. Moving a package is one pull request. Changing its code is
  another.
- A move changes no behaviour. Its description says what moved and why. It
  also shows that the tests give the same results as `main`, and that the
  graph output on sample repositories is byte-identical.

## Known exceptions

`KNOWN_EXCEPTIONS` in `tests/test_layout.py` lists every import that still
breaks a rule, with its reason. Most are tools and the engine reaching a
language or framework plugin directly, because the language and framework
parts of a tool have moved into their plugin but the tool does not yet read
them from a registry. Each exception goes when the plugin registers what it
contributes and the tool reads it from there. The test fails both on a new
crossing and on an exception that no longer happens, so the list only
shrinks.
