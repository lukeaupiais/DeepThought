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
| `analysis.adapters.*` | `core`, `common`, and its own package |
| `analysis.tools.*` | `analysis.engine` helpers, `storage`, `core`, `common`, its own package |
| `analysis.engine` | `analysis.tools`, `storage`, `core`, `common` |
| `query` | `analysis`, `storage`, `core`, `common` |
| `planning` | `query`, `analysis`, `storage`, `core`, `common` |
| `apps` | everything |

## Adapters are plugins

An adapter is self-contained. A language adapter (`python`, `go`,
`typescript`, ...) or a framework adapter (`django`, `prisma`, `gorm`,
`fastapi`, ...) holds everything specific to that language or framework: its
parser or compiler bridge, its pinned helper program, and the rules taken from
its own documentation. When the adapter is loaded, it contributes what it
brings to the engine through a registry in `core`, just as a tool registers
with `register_tool`.

- An adapter never imports another adapter. Code that two adapters need is
  shared, so it belongs in `core` or `common`.
- The engine and the tools reach an adapter only through what it registered.
  They never import an adapter module directly.
- No adapter holds logic that is not specific to it. Anything reusable goes
  below the adapters.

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
   reason. Exceptions are temporary. The registry step removes the ones
   where tools import adapters.
