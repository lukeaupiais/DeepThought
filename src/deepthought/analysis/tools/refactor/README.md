# Refactor

Writes the mechanical part of a settled change: renames, parameters added
or removed, declarations and files moved. The tool itself is
language-free. It hands each request to the refactoring tool that a
language plugin contributes (rope for Python, gopls and the Go type
checker for Go, the TypeScript language service for TypeScript and
JavaScript), and returns everything they changed as one unified diff.

It adds nothing to the graph, so it has no `tool.py`: the planner calls
`run.run(root, requests)` when a plan is settled.

| Module | Does |
| --- | --- |
| `model.py` | `EditRequest` (op, declaration, arguments), `Parameter` with per-caller `CallValue`s, `Outcome`, `Result` |
| `contributions.py` | The `RefactorEngine`, `CodeGenerator` and `Formatter` interfaces and their registries |
| `run.py` | Runs requests in a workspace (or a copy of it, `run_on_copy`) and records them as one patch |
| `generate.py` | `regenerate`: runs again every generator the repository configures to read a changed contract (buf built in; others from plugins) |

## Contribution points

| Point | Interface | Contributed by |
| --- | --- | --- |
| `refactor.engines` | `RefactorEngine(tool, suffixes, operations, edit, available)` | language plugins |
| `refactor.generators` | `CodeGenerator(tool, find)`; `find(root)` gives `Generation(config, inputs, command, cwd)` | language and framework plugins (go:generate, sqlc, OpenAPI Generator, GraphQL Code Generator) |
| `refactor.formatters` | `Formatter(tool, suffixes, format)`; `format(root, path, text)` gives the text formatted | language plugins (black, gofmt) |

`edit(root, request)` performs one request in the workspace with the
language's own tool and returns an `Outcome`. A request an engine cannot
perform safely is declined with the reason (for example a parameter added
without a value for existing callers to pass), never guessed.

A new parameter's argument can differ per caller: `Parameter.values`
holds `CallValue(file, first, last, value)` spans, one per caller, and a
call inside a span passes that value; other calls pass `value`, or keep
their text when the parameter has a default. Every engine reads the call's
place the same way, so one request carries the plan's choice for each
caller. When a call is covered by neither and the parameter has no
default, the whole request is declined with the calls named, so no call
is left broken.

After the edits, a changed file is formatted again with the formatter its
project keeps it in: the first contributed formatter whose output was
exactly the file's text before the edits. So a long signature wraps as the
project's formatter wraps it, and a file kept in another style (or none)
keeps the engine's text.

A contract is not edited on its generated ends: after its text changes,
`regenerate` runs the generator the repository configures, with that
configuration, so server stubs, clients and typed queries follow it. That
runs the command the repository declares, as its build would, and only when
a request asks for it.

## Known limits

- Generators configured only in code (a build script, `codegen.ts`) or in
  package scripts are not found: nothing declares which contract they read.

- The patch is recorded from snapshots of the workspace, so files the
  workspace ignores (installed packages, build output) never appear in it.
- An engine sees what its tool sees: code the tool cannot type-check
  (missing dependencies, generated code not written yet) may keep a stale
  reference, which the engine reports in its outcome's notes.
