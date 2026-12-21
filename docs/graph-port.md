# Core graph storage and query port

This ports the original DeepThought graph-storage and query responsibilities
into the OSS package. The existing SDK extractor, SCIP ingestion and portable
GraphSnapshot stay unchanged. Neo4j and MCP are optional extras.

## Original implementation mapping

Upstream paths are relative to Code_to_Graph/DeepThought; original MIT attribution
is retained in NOTICE and licenses/deepthought-original-MIT.txt.

| Original | OSS implementation | Retained responsibility |
|---|---|---|
| libs/storage/.../graph/connection.py | deepthought.storage.graph.connection | Neo4j driver lifecycle |
| libs/storage/.../graph/writer.py | deepthought.storage.graph.writer | Tool-independent node/relationship batching and write statistics |
| libs/analysis/.../engine/write_coordinator.py | deepthought.analysis.engine.write_coordinator | Repository management and ordered primary/supplemental tool contributions |
| libs/storage/.../graph/schema.py | deepthought.storage.graph.schema | Constraints, indexes and code_search fulltext index |
| libs/analysis/.../engine/data_access/graph_repository.py | deepthought.query.service | Calls/callers, imports/exports, hierarchy, paths, statistics and symbol lookup |
| libs/core/.../context/context_service.py | deepthought.query.service | File/line context, neighbouring relationships, fulltext search and file navigation |
| applications/unified-server/src/main.py MCP tools | deepthought.apps.mcp_server | getCodeContext (now with paged declaration source), getFileStructure and searchCodeElements |
| libs/storage/.../graph/updater.py and utils/git_utils.py `Repository.last_commit` | deepthought.core.revisions + WriteCoordinator.link_commit + GraphQueryService.list_snapshots | Each immutable snapshot lists the commits it was analyzed at, instead of one mutable last commit per repository (see below) |
| libs/storage/.../graph/updater.py file-level incremental update (`get_changed_files`, file hashes) | deepthought.analysis.engine.orchestrator `previous=` + `deepthought analyze --previous` + `deepthought-graph index --previous-artifact` | Unchanged files reuse an earlier analysis's facts; the result is a new snapshot equal to a full run, not an in-place update (see below) |
| libs/storage/.../graph/updater.py AST change detection (`apply_ast_diff`) | GraphQueryService.diff_snapshots | Read-only comparison of two immutable snapshots instead of mutating one graph (see below) |
| libs/analysis/.../engine/data_access/graph_repository.py calls/imports (not exposed to agents in the original) | deepthought.apps.mcp_server + graph_cli | getFunctionCallers, getFunctionCalls, getFileImports, getFileImporters and explainEdge (see below) |
| applications/unified-server/src/main.py `/api/v1/analysis/impact` (a chat prompt to the model) | GraphQueryService.get_impact/get_file_impact + graph_cli/graph_mcp | Bounded traversal of stored edges with each dependent's path and evidence; no model is asked (see below) |
| applications/unified-server/src/main.py /api/v1/graph/query | deepthought.query.service + graph_cli/graph_mcp | Cypher execution, adapted to CLI and optional queryGraph MCP transport |
| Original analyzer repository/file projection | deepthought.analysis.tools.tree_sitter.tool | Repository -> CONTAINS -> File -> DEFINES -> declaration |
| libs/analysis/.../parsers/builders/relationship_builder.py edge `confidence` and `resolution_status` | deepthought.core.tools.evidence | Replaced by evidence type plus rule ID on every relationship (see below) |
| libs/analysis/.../parsers/builders/import_processor.py import tracking | deepthought.analysis.tools.tree_sitter.syntax.extract_imports + deepthought.analysis.tools.tree_sitter.imports | Static import facts, then File -> IMPORTS -> File by declared rules (see below) |
| libs/analysis/.../parsers/builders/relationship_builder.py CALLS | deepthought.analysis.tools.tree_sitter.syntax.extract_call_sites + deepthought.analysis.tools.tree_sitter.calls | Named call sites, then CALLS by name-binding rules, all `name_matched` (see below) |
| libs/analysis/.../parsers/utils/base/core.py `create_containment_relationships` (parent `CONTAINS` child by `parent_qname`) | deepthought.analysis.tools.tree_sitter.tool + GraphQueryService.get_members/get_owner | Declaration -> CONTAINS -> nested declaration from parse-tree spans under a registered `resolved` rule (see below) |
| libs/analysis/.../parsers/utils/base/core.py `extract_inheritance_relationships` (INHERITS via `file_context.resolve_symbol`) | deepthought.analysis.tools.tree_sitter.syntax.extract_supertypes + deepthought.analysis.tools.scip.bases + deepthought.analysis.tools.tree_sitter.inheritance + GraphQueryService.get_base_types/get_subtypes | Declared bases, then INHERITS_FROM from the SCIP reference at each base (`resolved`), else by the call name-binding rules (`name_matched`); `get_class_hierarchy` follows classes and interfaces (see below) |
| libs/analysis/.../parsers/core/language_detector.py and import_processor.py JavaScript/JSX handling | deepthought.analysis.tools.tree_sitter.syntax `LANGUAGES["javascript"]` + deepthought.analysis.tools.tree_sitter.imports JavaScript rules | Opt-in JavaScript/JSX declarations, ES module imports and calls; relative specifiers resolve only to analyzed files (see below) |
| libs/analysis/.../parsers/utils/base/config.py `LanguageConfig["go"]` | deepthought.analysis.tools.tree_sitter.syntax `LANGUAGES["go"]` | Opt-in Go functions, receiver-named methods, named types and import facts; imports are not resolved to files (see below) |
| libs/analysis/.../tools/scip (indexing/indexer_runner.py, parsing/occurrence_processor.py) | deepthought.analysis.tools.scip.indexing + deepthought.analysis.tools.scip.tool + GraphQueryService.get_references/get_file_dependencies | Source-bound TypeScript index, Reference nodes, REFERENCES and file DEPENDS_ON edges with registered `resolved` rules instead of `confidence: 1.0` (see below) |
| libs/analysis/.../tools/scip/transformation/enhanced_relationship_mapper.py `is_implementation` | deepthought.analysis.tools.scip.tool + GraphQueryService.get_implementations/get_supertypes | Symbol -> IMPLEMENTS -> Symbol under a registered `resolved` rule; the original's doc-keyword EXTENDS guess and TYPE_OF mapping are not ported (see below) |
| libs/analysis/.../tools/api_contract (string-pattern endpoint detector with confidence tiers; client matching never implemented) | deepthought.analysis.tools.service_contracts + deepthought.analysis.tools.service_contracts.tool | HttpRoute nodes with HANDLES and REQUESTS edges from parsed Spring, Flask, FastAPI, Express and Go routes and client calls, linked by declared path-template rules instead of confidence scores (see below) |
| libs/analysis/.../tools/service_detector (weighted Dockerfile/compose/k8s/serialization/modularity score and `confidence`) | deepthought.analysis.tools.components.manifests + deepthought.analysis.tools.components.tool + GraphQueryService.list_components/get_file_components/get_component_files | Components that build manifests declare and File -> PART_OF -> Component by nearest root, all `resolved`; no score, port guess or clustering (see below) |

The CLI/MCP adapters call this shared query implementation. They do not implement
another analyzer or a separate query engine. The original hosted authentication,
Kubernetes, chat/model providers, UI, billing, other analyzers and vector/cache
backends are outside this port. It does not merge unrelated pending OSS PRs.

## Deliberate compatibility adaptations

The original orchestrator writes primary and supplemental tools into one shared
repository graph. `WriteCoordinator.write_outputs(outputs, repo_url,
snapshot_id=graph_revision)` retains that mechanism: shared nodes merge labels,
configured arrays, longer documentation, non-null types and later ordinary
properties; relationships resolve against all contributions. Each tool's metadata
and original source snapshot remain recorded. A single output uses
`write_tool_output(tool_name, output, repo_url)`.

Publication is now an atomic graph revision rather than exposing partially
written contributions. All data is scoped by repository/revision and queries
require a complete AnalysisSnapshot publication marker. Reimporting identical
facts is idempotent; conflicting content under the same revision is rejected.
A new revision preserves old facts for explicit selection, so removed definitions
cannot leak into queries for the new revision. Applications choose revision
retention; this port does not silently delete prior graphs. Failed or partial
analysis rejects the publication, and any write error rolls back the transaction.
A syntax error tree-sitter reports in a Go, JavaScript or TypeScript file the
language's own parser accepts is the grammar's gap, not broken source
(`deepthought.analysis.engine.grammar_gaps`): tree-sitter-go 0.25 rejects Go 1.26's
`new(expr)`, and tree-sitter-javascript 0.25 a call to a function named
`using` after `await`. `gofmt -e` (the Go toolchain's parser) and the pinned
TypeScript compiler's parser decide; a file they accept counts as analyzed,
and its `syntax_error` becomes a `grammar_gap` warning on the tree-sitter
run, since declarations and calls inside the unparsed part are missing. A file
they reject, or one with no such parser here, keeps its `syntax_error`. On
hatchet (9d73472) four files were grammar gaps and the analysis was `partial`.
A Vue or Svelte component is checked as the engine reads it: its script
blocks with the markup blanked, not the component file. Why: on immich
four Svelte components declaring `import('svelte').Snippet<[{ ... }]>`
props, which tree-sitter-typescript cannot parse, stopped the run from
publishing because the compiler was given the whole `.svelte` file.
The service-contracts and data-contracts tools parse the source themselves and
apply the same rule. They also leave out a file over `max_file_bytes` that the
repository's `linguist-generated` attributes or linguist's rules mark
generated or vendored, with a `generated_file_skipped` warning, instead of
counting the run `partial`: Gitpod's protoc output `WorkspaceOuterClass.java`
(2.7 MB) made every contract run there unpublishable, and twenty's vendored
Yarn release `.yarn/releases/yarn-4.13.0.cjs` every tree-sitter run. The
release a `.yarnrc.yml` names as its `yarnPath` (relative to that file) is
vendored wherever it is kept, as mlflow keeps `yarn/releases/yarn-4.12.0.cjs`
outside the path Linguist knows. The
tree-sitter and contract tools read up to 250,000 source files and 1 GB by
default (twenty has 26,918). Every source diagnostic a tool reports
as a warning names its file (`syntax_error: a/b.go: ...`).
Ruby files are checked with `ruby -c` where a ruby is on PATH:
tree-sitter-ruby 0.23 rejects Ruby 3.1's anonymous block argument `&` when it
ends a multi-line argument list (hatchet's `sdks/ruby/src/lib/hatchet/workflow.rb`).
A rejected publication names the tool's status and, for a partial run, the
warnings that say why (up to ten, grammar gaps and skipped generated files left
out).
A syntax error in a file of a language outside the engine's focus (Go,
JavaScript, Python, TypeScript), such as Ruby or Java, never makes a run
`partial`: the file counts as analyzed and the run warns
`outside_focus_syntax_error` on it, since what is inside the unparsed part is
missing. A focus language's syntax error that no parser settles still does.
A file with a syntax error where a template engine's tag (`{{ }}`, `{% %}`,
`{# #}`, `<% %>`) stands in place of code, outside every string and
comment, is a template, not source: a code generator's or scaffold's
template named for the file it renders (`from {{ module_name }} import`).
It is left out with its facts, and the run warns `template_source` on it.
Why: polar's SDK generator keeps 49 such `.py` and `.ts` templates, and
they stopped the whole repository from publishing.

Neo4j internal IDs and global caches no longer define portable identity. Original
qualified names remain primary identities within repository/revision. Nested
portable JSON properties use reversible encoding; native scalar fields stay
queryable. Complete imports and original metadata are independently readable.
APOC is not required. Merge policies are applied before persistence rather than
through the old APOC-dependent writer path.

The ambiguous alternate legacy MCP query direction is resolved to the original
shared ContextService schema: File -> DEFINES -> declaration. Typed query results
are structured bounded envelopes with scope, capabilities and truncation rather
than unbounded lists. No relationship means only that the selected analysis did
not supply it; declaration-only extraction does not establish absence of calls.

## Edge evidence

Every relationship records how its endpoints were linked, never how likely the
link is. `RelationshipData` and the storage writer both require two properties:

- `evidence_type`: `resolved` (exact identity, such as an indexer symbol or a
  parsed declaration inside a file), `pattern_matched` (a declared pattern such as
  a route string matched) or `name_matched` (equal names without proof of
  identity).
- `rule_id`: the registered rule that produced the edge, written
  `<producer>.<rule>` in lowercase, for example
  `tree-sitter.file-defines-declaration`.

Each rule is registered once with `register_rule(EvidenceRule(...))` and declares
a single evidence type. An edge whose `evidence_type` differs from its rule's is
rejected, so a tool cannot label a name match as resolved edge by edge. Unknown
rules are rejected, as are `confidence` and `probability` properties: the
original builder's confidence floats and its `resolved_method` label for a bare
method-name match are not carried over. The writer repeats the check because
records are mutable after construction.

TreeSitterTool registers `tree-sitter.repository-contains-file` and
`tree-sitter.file-defines-declaration`, both `resolved`. Typed queries already
return relationship properties, so results carry the evidence and rule of each
edge. Edge evidence is part of the snapshot's content fingerprint: a database
holding a revision published before this contract rejects a re-import of the
same source under the same revision as conflicting content. Select a new
revision with `--snapshot` or use a fresh database.

## File imports

Tree-sitter extraction records each static import statement as an `Import` fact
(analysis schema 3): Python `import` and `from ... import`, and TypeScript and
JavaScript `import ... from` and `export ... from`. A TypeScript or JavaScript
`import("x")` call (kind `dynamic_import`) and a JavaScript `require("x")` call
(kind `require`) are facts too, when the specifier is a string literal or a
template without substitutions: the calls the TypeScript compiler records as
imports. They bind no names, except a `require()` that initializes an object
destructuring (`const { a, b: c } = require("x")`), which binds `a` and `c` to
the module's exports `a` and `b`, as the compiler takes them (aliases of those
exports). A nested pattern, default value, rest element or computed key binds
none. It records `require()` in JavaScript files only, so the
parser does too. Other dynamic loads, such as `importlib`, are not facts here. Calls are numbered
apart from statements in their IDs, so each statement keeps the ID it had
before calls were recorded. `deepthought.analysis.tools.tree_sitter.imports.resolve_imports`
then matches specifiers against the analyzed files of the same result, without
reading files, and TreeSitterTool writes File -> IMPORTS -> File for each link
with the specifier, names, line, import ID and rule:

| Rule | Evidence | Links |
|---|---|---|
| `tree-sitter.python-relative-module` | resolved | `.m`, `..m`, `.`: the package `__init__.py` (preferred) or module file at that path; climbing above the importing directory requires a package |
| `tree-sitter.python-absolute-module-path` | name_matched | dotted name equals a file path under the repository root or `src/`; the runtime import path is not checked |
| `tree-sitter.python-from-import-submodule` | name_matched | `from pkg import x` where `pkg/x.py` exists; the package may define `x` instead. When `pkg/__init__.py` neither declares nor imports `x`, calls and bases read `x` as that module (`x.f()`) |
| `tree-sitter.go-module-package` | resolved | a Go import path inside the importing file's own module (nearest `go.mod`): the directory at that path below the module root, linked to every non-test file of its package; `main` packages are not importable, and `vendor/`, `replace` and `go.work` are not read |
| `tree-sitter.go-repository-module-package` | resolved | a Go import path inside another module of the repository: the directory at that path below that module's root, as above |

`tsconfig.json`, `jsconfig.json` and `package.json` files are read as
configuration facts (File nodes with no IMPORTS of their own) when TypeScript
or JavaScript is analyzed.

Anything else gets no edge. Python imports matching several roots, imports
beyond the repository root, self-imports and modules outside the analyzed files
are reported instead: each File node lists its `unresolved_imports` and
`ambiguous_imports` specifiers, and tool metadata counts linked, ambiguous and
unresolved imports.

JavaScript and TypeScript imports take their target from the TypeScript
compiler (`deepthought.analysis.adapters.languages.typescript.modules`); no hand rule resolves them. For each
file, `tsmodules/resolve.js` finds the project the language service would
use: the nearest `tsconfig.json`, else `jsconfig.json`, directory by
directory up to the workspace root, whose file list includes it, a solution
config's `references` followed. It builds a program for each project and
asks the compiler where every import resolves, with that import's resolution
mode, so `paths`, `baseUrl`, extensions, index files, `package.json`
`types`, `typesVersions` and `exports` are the compiler's. Configs above the
workspace are not read. A file that no project includes, because its
project excludes it or because the compiler took a file of the same name
with another extension (`a.js` over `a.jsx`), is resolved with the options
of the nearest config above it, `allowJs` added, in a program for that
config's such files, so its `paths` and `baseUrl` still apply. With no
config above it, it gets the options the language service gives a file
outside every project (`allowJs`, the latest target). Nothing is
type-checked or emitted. The compiler is the `typescript` package that the
pinned scip-typescript installs (`TYPESCRIPT_VERSION`). Any other version,
or a missing one, stops the run.

The edge has rule `typescript.compiler-module` (`resolved`) and
`producer: typescript@<version>`. An import resolves to the file itself,
with symbolic links followed, so a workspace package that is linked into
`node_modules` (as pnpm and yarn workspaces do) links to its source in the
repository. When it gets no edge, the reason is one of these:

- `compiler_module_not_found`: nothing resolves, such as a package that is
  not installed.
- `compiler_external_module`: the import resolves outside the workspace or
  into `node_modules`.
- `compiler_target_not_analyzed`: the import resolves to a file that was not
  analyzed, such as `.json`.
- `compiler_no_import`: the parser sees an import that the compiler does
  not record.

TreeSitterTool also binds JavaScript and TypeScript calls through the
compiler (`ts_modules.with_compiler_modules`). A call through an import binds
in the module the compiler resolves that import to, and the compiler says what
that module exports under the name. It follows `export ... from`,
`export *`, `export { x }` and `export =` to the declaration. A declaration
file (`x.d.ts`, `.d.mts`, `.d.cts`) describes the implementation beside it
with the same stem (`x.js`, `.mjs`, `.cjs`). When the compiler resolves an
import, or follows a re-export, to such a file and that implementation is
analyzed, the call binds to what the implementation exports under the name the
declaration file gives. A call that binds in the module it imports keeps its
parser rule. One that the compiler follows to another file is
`typescript.call-compiler-export` (resolved). One that ends in a declaration
file with no analyzed implementation is `typescript.call-declaration-file`
(resolved): it names what the call is typed against, not the code that runs.
The IMPORTS edge still names the file the compiler resolves, declaration file
included. Where the language rejects an export on the way, the compiler
reports an error and keeps one declaration, and the call links to it with its
own rule, `typescript.call-export-conflict` (resolved). The cases are two
export clauses, or a clause and a declaration, that give one name (TS2300,
TS2323, TS2484), and a name that two of a module's `export *` give as
different symbols while the module does not export it itself (TS2308). They
are found in the imported module, in each module the compiler follows the
export through, and in the implementation beside a declaration file. The
program does not link at run time, so the link names what the compiler kept,
not code that runs.

The compiler is required. `analyze_repository` itself never starts a process,
so its result carries no compiler view: callers attach one with
`ts_modules.with_compiler_modules(result, root)`, as TreeSitterTool, the
contract tools and the verification tools do. `resolve_imports`, and so call
binding, raise `imports.TypeScriptModulesRequired` for a result with
JavaScript or TypeScript imports and no compiler view, rather than fall back
to rules of their own.

An IMPORTS edge says which file a statement imports, not where an imported name
is defined; a package re-export links to the package's `__init__.py` or index
file. Schema 2 artifacts, including SCIP ingestion output, serialize exactly as
before, so their snapshot and graph identities do not change.

### Imports from the SCIP indexers

In a file a SCIP index covers, an import is resolved as the language's own
tooling resolves it, and the indexer records that module at the name the
statement writes. A module the index defines links the importing file to the
files defining it (IMPORTS); any other module is external and becomes an
IMPORTS_PACKAGE edge to an ExternalPackage node named with its package and
version as the index states them (`ecosystem` python, go or npm). The edge
lists the modules imported. Externally resolved specifiers are listed in the
File's `external_imports`, not `unresolved_imports`.

- Python: each Python project (a directory with a `pyproject.toml`,
  `setup.cfg` or requirements file) is indexed from its own directory with its
  `src`, so the FastAPI template's `backend/app` imports as `app`, and pyright
  searches those roots, the project's installed dependencies and the standard
  library. scip-python records the module at each name the statement writes,
  including the submodules `from a import b` names. Packages read
  `python-stdlib 3.13` or `pydantic 2.12.5`.
- Go: the go command's package loading through go.mod, replace directives and
  the module cache. The link reaches each non-test file whose package clause
  defines the package and that `go list` compiles on the engine's platform
  (linux/amd64; a `//go:build windows` file is not linked). Packages read
  `github.com/go-chi/chi/v5 v5.2.1`, at the version the importing module's
  go.mod requires (`go mod edit -json`, replace directives applied): scip-go's
  own form drops `+incompatible` and cuts a pseudo-version to its commit. The
  standard library is the Go repository's `github.com/golang/go/src` module at
  the go.mod's Go version (`go1.24`).
- TypeScript and JavaScript: the TypeScript compiler's module resolution
  through tsconfig, package.json, node_modules and workspaces. A module is a
  file, or an ambient module a declaration file declares (`declare module
  "node:buffer"` in `@types/node`). Packages read `@types/node 25.9.12`.

A package the workspace itself holds is the workspace's code whatever version
an index gives it (`indexers.unify_workspace_versions`): the release a
requiring Go module pins, the `.` a committed `go.work` gives, an npm
workspace package installed from the registry. Every symbol of a package that
exactly one version of the workspace's indexes defines takes that version,
so imports, calls, uses and implementations from one project into another
bind to the declarations the repository holds. Where nothing joins two Go
modules of the repository (the `go.work` that would is not committed),
gofacts type-checks each module with a copy of its go.mod that replaces every
other module of the repository it does not already replace with that
module's directory, as the `go.work` would. Every go.mod directory is a
module of its own even when several declare the same path (example
programs each named `main`): before, the service-contract reader kept one
directory per path, and gofiber/recipes lost the routes of 14 of its 15
`main` modules (186 of 225 route calls read, now 224).

| Rule | Evidence | Meaning |
| --- | --- | --- |
| `scip.python-import-module` | resolved | IMPORTS: the module is a document of the index, the analyzed file Python would load |
| `scip.python-import-package` | resolved | IMPORTS_PACKAGE: an installed distribution or the standard library |
| `scip.go-import-module` | resolved | IMPORTS: a package whose files the index defines, each non-test file of it |
| `scip.go-import-package` | resolved | IMPORTS_PACKAGE: a package of another module or of the standard library |
| `scip.typescript-import-module` | resolved | IMPORTS: the file the compiler resolves the specifier to |
| `scip.typescript-import-package` | resolved | IMPORTS_PACKAGE: a file or ambient module of an npm package |

A covered import with no module occurrence keeps a path rule's links if it has
them; otherwise it stays unresolved (`scip_no_occurrence`): the tooling found
no module, for example a dependency that is not installed, a stylesheet, or a
package's import of itself by name when its build output is missing. Python
relative imports keep the path rules, because scip-python 0.6.8 names the
module of `from .models import X` by the written remainder alone (``
`models`/__init__: ``), which is another project's top-level `models` or
nothing. A Python from-import of an in-repository package also keeps the path
rule's links to the submodules it names (`from flask import json`), which the
index records as attributes of the package. scip-python 0.6.8 also names a
module's package from the installed distributions' file lists rather than
from pyright's resolution, so a wheel that ships a top-level `tests` package
(msal-extensions does) labels the repository's own `tests` as its module. A
module that the same index defines links to its document instead: pyright
searched the local roots first and resolved the names to it. Files no index
covers keep the path rules throughout. Tool metadata counts the indexes'
decisions by language in `scip_imports` and the packages in
`external_packages`.

## Calls

Tree-sitter extraction records each call whose callee is a plain or dotted name
(`f()`, `a.b.f()`, `self.m()`, `new Box()`) as a `CallSite` with its innermost
enclosing declaration. In Python, JavaScript and TypeScript (and Go, below), a
method called on a call's, construction's or element's result, on `super` or
through an optional chain is recorded too, its receiver written with arguments
and indexes dropped (`f().g`, `new T().m`, `xs[].m`, `super.m`, `a?.b`,
`f?.().m`), and a parenthesized receiver no name describes as `(…)`
(`(a ? b : c).m()` is `(…).m`, `(a as T).m()` is `(…).m`); no name-binding
rule reads these, so they stay unlinked unless a SCIP index links them. Other
calls (`f()()`, `x[0]()`, `` `x`.trim() ``) are not recorded. `deepthought.analysis.tools.tree_sitter.calls.resolve_calls` matches names only,
so every CALLS edge it yields is `name_matched`; shadowing at runtime, rebinding,
inheritance and dynamic dispatch are not checked. Calls in files a SCIP index
covers take their targets from the index instead (below); the original's SCIP
tool did not write CALLS. The original builder's `confidence` floats and its `resolved_method` label
for a bare `obj.method` match are not carried over, and `obj.method()` on an
arbitrary object gets no edge.

A call site that no rule links to exactly one declaration is still stored: an
`UnresolvedCall` node with its `callee`, `name` (the callee's last name, `param`
for `c.req.param()`), file, line and column, `status` (`unresolved` or
`ambiguous`), the `resolver` that left it unlinked (`tree-sitter`) and the
`reason` it gives and, when ambiguous, the
`candidates`' qualified names. Its caller (the innermost enclosing declaration,
or the file) reaches it by `HAS_UNRESOLVED_CALL`, a structural edge with rule
`tree-sitter.call-site-unlinked`. Every CALLS edge also carries `name`. The
`line` and `column` of a CALLS edge, an `UnresolvedCall` and its
`HAS_UNRESOLVED_CALL` edge are where the callee's last name is written
(`CallSite.callee_at`), so each call of a member chain over several lines
(`new Hono()` then `.basePath('/api')` lines later) sits on its own line;
`end_line` and `end_column` still close the whole call. So one
query counts the linked, ambiguous and unresolved calls of a name:
`get_call_sites` (CLI `call-sites --name N [--file F] [--target T]`, MCP `getCallSites`)
returns those counts and the call sites, each linked one with its target and
rule. Each call site names its `caller`, the function, method or file around
it (qualified name, name, kind, `file_path`, `start_line`, `end_line` and
`signature`), and the `source_roles` of that file (`test`, `example`), so an answer about who calls
a name stops at the enclosing declarations rather than bare lines. Code outside
every declaration (module-level calls, anonymous callbacks) has its file as
caller, named `(top level of file)` with no line span and `top_level: true`;
the call keeps its own line. `get_function_callers`, `get_function_calls`,
`get_base_types` and `get_subtypes` describe each declaration they return the
same way, with its `source_roles`. Snapshots written before unlinked calls were stored have no UnresolvedCall nodes and answer
`unsupported_or_unobserved`. Calls made through another name (an alias, a
callback, dynamic dispatch) are not counted.

`target` keeps the call sites of one declaration, so a name shared by
members of other types (a `run` on two classes, `arrayBuffer` on a platform
type) does not mix their calls in: calls linked to it, and ambiguous calls
that list it among their candidates. Unresolved calls of the name may be
calls of it too, so `counts` still counts them; the items leave them out.

Every query about one declaration (`get_call_sites`'s `target`,
`get_function_callers`, `get_function_calls`, `get_impact`, `get_members`,
`get_owner`, `get_base_types`, `get_subtypes` and `get_class_hierarchy`)
takes its qualified name or a place, `file:line` (`src/app.py:42`): the
declaration named on that line, or else the innermost declaration around
it, so a line read in the source, a stack trace or a diff names exactly one
declaration. Qualified names always hold `::`, so the two never clash. More
than one declaration named on that line (`class P { a() {} b() {} }`) is
refused as ambiguous, listing their qualified names; a line no declaration
spans is refused too. A Python declaration's span starts at `def` or `class`, not at its
decorators, so a decorator line names the enclosing declaration (or none at
module level), as calls in decorators belong to the enclosing scope.

Python, JavaScript, TypeScript and Go call sites in a file that a SCIP index
covers are bound from the index (`deepthought.analysis.tools.scip.calls.bind_calls`).
`TreeSitterTool.analyze` runs the pinned indexers itself
(`deepthought.analysis.tools.scip.indexers.index_for_analysis`) into a scratch directory, so every
caller (the graph import, evaluation, `tools/check_impact.py`,
`tools/check_determinism.py`) binds through them, and a missing or failing
indexer raises `IndexerFailure`; the report is kept on `last_scip_report`. A
caller that already ran them passes
`scip_indexes=[(ingested index, receipt digest)]` instead. Indexes do not
depend on where the workspace lives: the default scip-python project name is
`workspace` and the index's `project_root` is fixed to `file:///workspace`.
Each call site records where the last name of its callee starts
(`callee_at`); the SCIP reference there names a symbol, and the symbol's SCIP
definition is read back to the innermost parsed declaration whose span holds it
and whose own name is the one written at it. Columns are converted between the
index's encoding and UTF-8 bytes; documents that leave the encoding unspecified
are read as scip-python and scip-typescript write them (UTF-16 code units) and
otherwise as bytes (scip-go). These edges carry `resolved` evidence, the
indexer as `producer` (`name@version`) and the index's `receipt` digest: the
digest of its receipt apart from the source files, the index bytes and the
documents it holds (`stamp_sha256` in the indexer report), so it names the
run (indexer, version, executable, arguments, project, module, dependencies)
and a source change leaves the facts it does not change as they were.
Several indexes of one indexer (a second pass, one index per Go module) share
their global symbols, so a call in one links to a declaration another defines:

| Rule | Links |
|---|---|
| `scip.call-occurrence` | the call to the declaration of the symbol the index records at its name |
| `scip.call-local-symbol` | the same, for a symbol the index declares local to the file (a nested function) |
| `scip.call-constructor` | `new C()` resolved to the class, or a class and its constructor resolved together, to the one constructor (of overloaded constructors, the implementation) |
| `scip.call-overload-implementation` | a call resolved to overload signatures (TypeScript overloads, `@overload`) to the one implementation beside them |
| `pyright.call-definition` | a Python call whose index target is suspect, or that the index records no occurrence for, or whose target no declaration names, to the declaration pyright's go-to-definition gives |
| `pyright.call-alias` | a Python call through a function local assigned once from a name or dotted name (`get = self.fetch`, `S = Segment`) to the declaration pyright gives for that name |
| `pyright.call-class-parameter` | `cls(...)` in a classmethod to its class |

A TypeScript namespace merged with a class, function or enum of the same name
(`class ApplicationError` and `namespace ApplicationError`) shares its symbol,
so the index resolves a call of that name to both. A namespace is never what a
call runs, so it is left out of the targets and the call links to the class's
constructor, the function or the enum as if it stood alone.

A covered call the index does not link stays unlinked, with `resolver: scip`,
the producer and receipt, and a reason: `scip_no_occurrence` (no reference at
the name), `scip_external` (a symbol defined outside the index),
`scip_target_not_declaration` (a definition no parsed declaration names, such
as a variable) or `multiple_declarations` (more than one target, with the
candidates). A scip-typescript symbol in a declaration file (`.d.ts`, `.d.mts`,
`.d.cts`) of a package the repository defines in source, at any version,
stands for the symbol of the same name in that package's source document
whose path below the output and source directories is the same
(`lib/client4.d.ts` for `src/client4.ts`), when exactly one shares the
longest path suffix (`scip_calls.SharedDefinitions`): a workspace package
whose `types` point at output its install builds, a shared package the
repository also installs from the registry resolve to the code the
repository holds. A symbol the indexes define, or one in a declaration
file the workspace holds, keeps the compiler's binding. In a Go file, a call with no reference is named for why:
`go_builtin` (a predeclared function or conversion such as `len`, `append`
or `string(b)`, `Error()` of the predeclared `error` interface, or a member
of the standard library's `unsafe`, which the compiler implements with no
source: the universe scope and `unsafe` have no declarations, so scip-go
records nothing there, and is counted as external), `scip_package_not_loaded`
(`pkg.Name` where the index names the package at `pkg`, a package of a module
the workspace's indexes define, but nothing at `Name`: scip-go could not load
the package's types). A package of any other module is outside the
workspace's code whether or not it loaded: such a call is `scip_external`. In any non-Python file whose indexer ran without some
of the project's dependencies (`go mod download` failed or was partial, the
run's `dependencies` record), the reason is `scip_dependencies_unavailable`;
the index carries a `dependencies_unavailable` diagnostic naming the module
and what failed, which goes into the snapshot's diagnostics, and the
startup map opens an `INCOMPLETE CALL GRAPH` line for both causes. The
parser's rules are not used for it. An index run first removes the scratch
directories (`deepthought-*` in the temporary directory, each marked with
its owning process) of runs that were killed, since gigabytes of abandoned
module caches leave the next run's `go mod download` without disk. Three scip-python 0.6.8
faults are guarded: in a Python file, a target whose name is not the name
written at the call, unless an import binds that name to it (the index may
follow a star re-export to the wrong function), an external target for
`self.x()` when the enclosing class or a repository base declares `x` (the
index may name a builtin), and more than one target (the index names a
function nested in a method by the class alone, `Group#decorator().`, so
same-named nested functions in different methods share one symbol). Those calls, and Python calls the index records no
occurrence for (scip-python skips code it treats as unreachable) or whose
target no declaration names (a local variable), are answered
by pinned pyright 1.1.409 instead (`deepthought.analysis.adapters.languages.python.toolchain.pyright_calls`): its
language server's go-to-definition at the callee's last name gives the
declaration, linked as `pyright.call-definition` with `producer:
pyright@1.1.409`. When pyright names a local instead (its own assignment), a
function local assigned exactly once from a name or dotted name is followed to
that name, up to three hops (`pyright.call-alias`), and a classmethod's first
parameter to its class (`pyright.call-class-parameter`); locals assigned more
than once, parameters, call results, module globals and class attributes stay
unlinked, or the call stays unlinked as `pyright_no_definition`,
`pyright_external` or `pyright_target_not_declaration`. The parser's link is
never kept over the index. Pyright is required: binding a covered Python file
without it fails (`$DEEPTHOUGHT_PYRIGHT` names the `pyright` executable, with
`pyright-langserver` beside it). In a JavaScript or
TypeScript file, a `scip_external` or `scip_target_not_declaration` call that
the TypeScript compiler binds
through an import (`call-imported-name`, `call-module-attribute`,
`typescript.call-compiler-export`, `typescript.call-declaration-file`) keeps
the compiler's link. scip-typescript 0.6.2 leaves a package that imports
itself by name (preact's `compat/` importing `preact`) to `node_modules`, and
calls those symbols external. The compiler resolves the same import to the
workspace file the package's `exports` name. scip-typescript also records a
name destructured from `require()` as a variable of its own, where the
compiler follows it to the module's export. Files no index covers
keep the parser's rules, which also run in shadow over covered files;
`tools/ground_truth.py score ... --scip INDEX --disagreements OUT.tsv` writes
the covered call sites where the two targets differ (file, line, callee, SCIP
target file and line, parser target file and line, reason, rule). The
tool's `call_resolution_by_resolver` metric counts call outcomes separately for
`scip` (the index decided, its "nothing here" included), `pyright` (a Python
call the index named wrongly or missed), `scip_suspect_parser` (the parser's
link kept over a suspect index target), `typescript` (the compiler's link kept
over an index target it does not follow) and `tree-sitter` (files no index
covers).

### Uses besides calls

Code also couples through names it does not call: a type in an annotation,
conversion or `isinstance`, a function passed as a value (a handler, a
callback, an entry in a lookup table), a field read or written. In a file a
SCIP index covers, every reference that is not at a call's name, not in an
import statement, not a base a class declaration names (its INHERITS_FROM
edge; the type arguments it gives the base, `Store<User>` or `Store[User]`,
are the class's uses) and not a declaration's own name (scip-python records a redefinition as
a reference) becomes a use edge
(`deepthought.analysis.tools.scip.uses`), from the innermost parsed declaration around it
(or its file), all `resolved`:

| Rule | Edge |
|---|---|
| `scip.use-type` | USES_TYPE to a parsed class, struct, interface, type alias or enum |
| `scip.use-function-value` | REFERENCES_FUNCTION to a parsed function or method named without being called |
| `scip.use-field-read` | READS_FIELD to a Field |
| `scip.use-field-write` | WRITES_FIELD to a Field: the reference is the target of an assignment, augmented assignment, `++`/`--`, `del`, or the key of a Go composite literal element (`T{Field: v}`; a bare name, not a map literal's key expression such as `{k.ID: v}`, which reads `k.ID`); also the key of a JavaScript or TypeScript object literal (`{postId: v}`, `{postId}`), unless the index marks it as only reading the member: the TypeScript plugin's checker marks the keys of a query filter, whose type maps each member to values it could not hold (`T[P] \| FindOperator<T[P]>`, a selector's `any`), while a literal of the type or of a partial of it (`Partial<T>`, `DeepPartial<T>`) writes) |
| `scip.use-field-copy` | COPIES_FIELD from a Field to a Field: a field write whose assigned value (the right side of an assignment, paired by position when both sides are lists; a Go composite literal element's value) is a field read, as a member access possibly in parentheses, awaited or asserted (`dto.Name = row.Name`, `View{Name: r.Name}`, `a.x, a.y = b.x, 0`). A call's result is never a copy (`Stub(self.channel)` constructs; a conversion cannot be told from a constructor by syntax), nor is a value computed from the field. Both fields hold one datum: blast radius from a field reaches the fields copied into it and their readers (COPIED_FROM, back to a copy's source's own source) and the fields it is copied into and their readers (COPIED_TO), never a copy's source's other copies. Only fields of types the analysis parses are linked, so a copy into a type of another repository or package outside the root is not one. A TypeScript object literal's keys (`{name: row.name}`) are not field writes yet. On Gitpod's public-api-server 5 copies and hatchet's Python SDK 3, all real once calls and map keys are left out (8 false copies before) |
| `scip.callback-member` | DISPATCHES_TO from a member to a function: a function value that is the whole value of a keyed entry (a JSX attribute `onSubmit={save}`, an object literal property `{onSubmit: save}` or shorthand `{onSubmit}`, a Go keyed composite literal element `Hooks{OnSave: save}`, a Python keyword argument `on_click=save`) whose key the index resolves to a method or field defined on a type in the workspace. A call of the member (`props.onSubmit()`, `h.OnSave(x)`) can run the function, as a call of an interface method runs an implementation, so blast radius from the function reaches the member and the code calling or taking it (a destructured `({onSubmit}) =>`). Each value pairs with its own key, so several attributes on one line stay apart. The edge has no line of its own; `passed_at` names the entry (`file:line`). Keys naming a library's members (React's `onClick`) are not linked. Untuned: readflow 15 links (props and React context values), astradesk 4, umami 56 (props, a component registry, formatter settings); every sampled link checked against the source |
| `scip.field-definition` | type CONTAINS Field |
| `scip.use-value-read` | READS_VALUE to a Value |
| `scip.use-value-write` | WRITES_VALUE to a Value: the reference is the target of an assignment, augmented assignment, `++`/`--` or `del` |
| `scip.value-definition` | File DEFINES Value: a term the index defines directly in a package, module or file namespace (`path/name.`: a TS/JS `const`/`let`/`var`, a Python module assignment, a Go package `var`/`const`), where no parsed declaration is named (a function held in a `const` stays a Function) and no import statement stands |
| `scip.use-external-symbol` | USES_PACKAGE to an ExternalPackage: a reference, calls included, to a symbol no index of the workspace defines, in a package that is not a standard library (Go's, Python's, TypeScript's own `lib` and `@types/node` are left out) |

USES_PACKAGE is one edge per declaration (or file) and package, with the
first site, the number of sites and `symbols`, the short names it uses
(`status.Error`, `grpc.ServerOption`, `createChannel`; at most 20, with
`symbols_total` past that). It joins the ExternalPackage node the file's
IMPORTS_PACKAGE edge names, or makes one. IMPORTS_PACKAGE says which files
import a library; USES_PACKAGE says which declarations use it, so a plan
that replaces the library (`checkPlan` with the package's name as target)
and a blast radius from it (`getBlastRadius` with the package name) reach
the interceptors, status codes, metadata and stream fields that use it.
On hatchet, 22 of the 29 places a gRPC library replacement must change
that the graph did not reach were such uses.

A field's declaration line is the field's own use: the type it declares
(`stream pb.Worker_ListenServer`, `credentials: ChannelCredentials`,
`GRPCInterceptors []grpc.UnaryServerInterceptor`, a Python class-level
`credentials: Credentials`) is a USES_TYPE or USES_PACKAGE edge from the
Field, not from the type that holds it. A field `__init__` or a constructor
body declares (`self.x = ...`, `this.x = ...`) stays its method's use.

A member of the object type a TypeScript type alias names (`type Routes =
{ plain: number }`, which scip-typescript names `Routes#typeLiteral0:plain.`)
is a field of the alias, as an interface's member is of the interface. A
member keyed by a string literal (`'/v1/rooms': {...}`,
`"settings.changed": T`) is named by the string, since `'x'` and `x` are one
key, and the members of a member's own object type (`'/v1/rooms': { GET:
() => R }`) are named under it (`Routes./v1/rooms.GET`), so maps keyed by
paths, event names or settings keep one declaration per key.

A member of a type written in place as another member's type is a field of
the declared type too, named by the members leading down to it, in every
language whose indexer names such members: an object type literal of
TypeScript (`meta?: { label: string }` gives `Bar.meta.label`, from
scip-typescript's `Bar#meta.typeLiteral0:label.`) and an anonymous struct of
Go (`Meta struct { Label string }` gives `Bar.Meta.Label`; scip-go names the
struct by a digest of its shape, `Bar#$anon_3f9e...#Label.`, so the member
it is the type of is the enclosing type's last member declared before it).
Go's were fields before but named as if the outer struct declared them
(`Bar.Label`), and TypeScript's were no fields at all. Python declares no
types in place. The Field keeps its own name for matching (tags, template
reads) and is contained by the declared type. On the Vikunja frontend 28
more template reads of Vue components bind (940 of 969); what is left are
members of parameter, return and union types written in place.

A member of an object type literal the alias writes inside an
intersection or union (`type Row = Base & { name: string }`) is a field of
the alias too (`Row#name.`). scip-typescript names such a member with a
symbol local to each file, so after it runs the TypeScript checker
(tsfacts in its `literal-members` mode, the same programs) finds the
declaration and every name it resolves to the member (member accesses,
object literal properties by their contextual type, destructuring
property names), and those occurrences take the alias member's symbol, as
the run spells the alias (a file another run indexed is named under that
run's package). A name written in more than one literal of one alias is
left local. On an untuned repository (umami) 138 such members become
fields, with 53 reads and 50 writes joined to them; a member whose alias
also names a type the checker cannot resolve (an ungenerated client) is
unknown to it and stays local.

A property of an object literal that a type takes its members from is a
field of that type too. The checker works such members out from the
value (a class built from a schema object, `class D extends
toClass(schema)`, or `type T = Infer<typeof schema>`, whichever library
makes the schema): the property is the member's declaration. In the same
`literal-members` pass, which loads the ES5 library so the standard
utility types these inferences go through resolve, the checker lists
each class, interface and alias whose members are declared by such
properties, and every name it resolves to one; those occurrences take the
symbol the property has as a member of the type (`D#ids.`), by place,
since scip-typescript may give same-named properties of several literals
in a file one symbol. A property several types take from one schema is
named under the one declared in the schema's own module, else the first of
them by file and line (a form type in a web app that reuses a shared
schema does not take its members' names). The field's owner is the
type its symbol names when the property sits outside the type's own
declaration. A type that writes no members of its own travels under the
names of the members the index gives it. On an untuned NestJS
application 1,444 schema properties become fields and its client and
server field pairs go from 14 to 1,518; on a second untuned application
300 become fields, with 2,571 reads in 284 files joined to them.

A TypeScript constructor parameter property (`constructor(private readonly
store: Store)`) is a field too: scip-typescript names it as the
constructor's parameter (``T#`<constructor>`().(store)``), and it is read as
a Field when an accessibility modifier or `readonly` is written before its
name, the language's own rule for a property; a plain parameter stays a
parameter. Its declared type is the Field's USES_TYPE or USES_PACKAGE use,
the constructor WRITES_FIELD it, and the members reading `this.store`
READS_FIELD it. So a class is linked to what it holds and where that is set,
as Python's `self.store = store` and Go's struct fields already are: a
change to `Store` reaches the field, its readers and the constructor that
takes it, and a plan that stops using a held dependency or starts using a
new one finds where the class receives it. On the NestJS realworld example
this adds 14 fields (each a `private readonly` service or repository) and 53
reads, none wrong.

A Python method that stores a parameter unchanged in its instance
(`def __init__(self, store: Store): self.store = store`) gives the field
that parameter's annotation: the annotation's references are the Field's
uses as well as the method's own signature use, read from Python's own
parser (an assignment `self.x = p` in a class's method, `self` its first
parameter, `p` an annotated parameter; static and class methods are
skipped). A value computed from the parameter (`self.x = make(p)`) is not
its type. On cosmicpython's code (not tuned on) this adds 5 field types
(a message bus's unit of work and handler maps, a product's batches), none
wrong.

Fields are not parsed declarations: each term the index defines on a type
(`T#name.`) inside a parsed class, struct, interface or enum is a
`Field`/`Symbol` node of that type (its name `Type.name`). Whether a use
writes is read from the file's tree-sitter syntax, since the indexers mark
every reference `ReadAccess` (scip-go, scip-python) or nothing
(scip-typescript). Uses of one kind from one source to one target are one
edge with the first site (`line`, `column`) and the number of sites
(`sites`), the producer and the receipt. A reference to a local variable has
no declaration to link and adds nothing; a declaration naming itself (a
recursive reference) neither. `get_impact` follows the four edges backwards,
and a type contains its fields, so a changed type reaches the readers and
writers of its fields. On chi (Go) the graph gains 108 fields and 859 use
edges (1,320 sites), on miniflux 1,596 fields and 10,914 edges (16,493
sites), on flask 1,119 edges; binding them takes under a second.

A field also records the name it travels under when its type is written
to a document (`wire_name`), read from its type's declaration by the same
language plugins (`WIRE_NAMES`) that pair fields across a contract
(`service-contracts.wire-field`): Go the `json` tag's name, else the field
name; TypeScript the property name; Python the attribute name, renamed by
the pydantic plugin (a literal alias, else the model's alias generator,
its own or one a repository base class sets, as the bases the index links
give them). A field the serializer leaves out (`json:"-"`, an unexported
Go field), one renamed by a generator the plugin can't run, and a member
of an inline type have none. The name is that of the field's own type: a
subclass that renames what it inherits may send it under another. On
shiori (Go) 413 of 584 fields get one; on fastapi-realworld (Python) 65
of 126, the rest under the app's own camel-case generator. The column a
field maps to is on the `MAPS_COLUMN` edge from its type (`field`).

| Rule | Links |
|---|---|
| `tree-sitter.call-lexical-name` | `f()` to a function or class declared in an enclosing scope of the same file; class bodies are not enclosing scopes. In JavaScript and TypeScript the scopes are blocks and functions as the language defines them (`let`, `const`, `class` and functions per block, `var` and parameters per function, `for` and `catch` bindings), so a declaration inside an anonymous callback is not seen from a sibling one. The call links only to the declaration its scopes give: a binding that declares no function (a parameter, `let f = make()`) leaves it `local_binding`, and a name no scope declares is `unbound_name`. Imports, `require`, `with`, functions declared in nested blocks (sloppy mode), names declared twice and files with syntax errors keep the name lookup |
| `tree-sitter.call-imported-name` | `f()` to the top-level declaration that an import binding (aliases applied) names in its linked module file. In JavaScript and TypeScript a default import (`import delay from './delay'`) names the function or class that module exports as `default`: written `export default function f`, `export default class C`, or a module-level declaration named by `export default f` or `export { f as default }` (`Definition.default_export`). An anonymous default (`export default () => {}`) declares no name and gets no edge. A module-level declaration that a local `export { f as g }` (no `from`) exports also counts as the module's top-level `g` (`Definition.export_aliases`), for imports, `mod.g`, re-exports and bases alike; a module that also declares `g` makes the name ambiguous. In JavaScript and TypeScript the compiler says what a module exports under each name (`typescript.call-compiler-export`) |
| `tree-sitter.call-module-attribute` | `mod.f()` where `mod` is a module import binding (`import m`, `import a.b as m`, `import * as m`); Python `import a.b.c` also binds `a` and `a.b` to the `__init__.py` of each package on the path |
| `tree-sitter.go-call-typed-receiver` | Go (`resolved`): `x.M()` or `x.f.g.M()` where `x` is declared in the function around the call or, when nothing in the function declares it, by exactly one top-level `var` of the package (a name declared twice, also in two files for different platforms, or a `var` with neither type nor value, gives no type). A variable of another file is named by `CallSite.receiver_variable`, and each Go file's `PackageClause.variables` lists its package-level variables with the type their declaration writes or a value `T{...}`, `&T{...}`, `new(T)`, `F()` or `pkg.F()` gives. `pkg.V.M()` follows the variable `V` of the package the file imports as `pkg`. The receiver may also be a call or index chain, `a.F().M()`, `a.f[i].M()` or `F().M()`: the call is then named after the chain (`CallSite.callee` `a.F().M`, `a.f[].M`) and each call or index is one receiver step. The receiver's type is followed from what is written. The innermost visible declaration of `x` gives a type: a parameter, receiver or named result (`c *Command`; a variadic `...T` is a slice of `T`), `var x T`, a typed `const`, or a value: `T{...}`, `&e`, `*e`, `new(T)`, `make(T, ...)`, `e.(T)`, another variable, `e.f` (the field's declared type), `e.M()` (the method's first declared result; `x, err := e.M()` too), `F()` or `pkg.F()` (the first declared result of the one function `F` of the caller's package, or of the package the file imports as `pkg`, when no variable in the function is named `F` or `pkg`; `CallSite.receiver_function` names it), `e[i]` and `for _, x := range e` (the element of a slice or array, or of a named slice type: `Definition.underlying_type` holds `[]T` for `type S []T`), `T(e)` (a conversion to the one non-alias type `T` of the package), `f()` where `f := func() T {...}` (the literal's first result). Fields and results are read from the declarations of the struct and method, so `Definition.fields` and `Definition.result_type` hold them, and the steps a call still needs are `CallSite.receiver_steps`. Each step must find one struct or method in the package that declares the type (the caller's, or for `pkg.T` the package that file imports as `pkg`). It links to the method `M` declared on the type, interface methods included. A step that finds nothing or more than one declaration, a map, channel or function type, or a type parameter leaves the call unresolved (`receiver_type_unknown`). Methods and fields promoted from embedded fields are not followed (`not_declared_on_type`), an embedded field by its own name is. A function that declares a local type of that name gets no link |
| `tree-sitter.python-call-reexport` | Python: `f()` or `mod.f()` where the named module does not declare `f` but binds it with exactly one module-level `from m import f` (as `click/__init__.py` does with `from .utils import echo`); that import is followed, step by step, to the module that declares `f` |
| `tree-sitter.call-self-method` | `self.m()` / `this.m()` to a method declared in the enclosing class body |
| `tree-sitter.python-call-super` | Python: `super().m()` written directly in a method of class `C` (not in a function nested in it) to the `m` that `C`'s declared bases declare or inherit, in the method resolution order after `C`; a class reached twice or a base that names no repository class leaves it unresolved (`diamond`, `base_not_resolved`) |
| `tree-sitter.python-call-self-inherited` | Python: `self.m()` where the class around it declares no `m`, to the `m` its declared bases declare or inherit, in the same order and with the same stops as `tree-sitter.python-call-typed-receiver`; a subclass's override is not followed |
| `tree-sitter.python-call-typed-receiver` | Python: `x.m()` where the binding of `x` the call sees names one repository class `T`: a parameter annotated `T`, `m.T`, `"T"`, `Optional[T]` or `T \| None`, or a local whose bindings in the function are all `x = T(...)` or `x: T = ...` for the same `T`, apart from assignments of `None`. The function must bind `x` in no other way and import nothing in its body. It links to `m` declared on `T` or inherited through its declared bases, depth first and left to right, which is the method resolution order when no class is reached twice; a class reached twice, or a base that names no repository class before `m` is found, leaves the call unresolved (`diamond`, `base_not_resolved`). A written `object` base is skipped. A name that is not one repository class (`str`, a factory function) leaves the call to the other rules |
| `tree-sitter.python-call-result-receiver` | Python: `x.m()` where the local `x`'s one binding in the function is `x = f(...)`, under the same conditions as `tree-sitter.python-call-typed-receiver`, and the call `f(...)` links to a function or method whose return annotation names one repository class `T` (as a parameter annotation does, looked up where that function is defined): `m` declared on `T` or inherited, with the same order and stops. Repeated while links are added, so `f(...)` may itself be such a call. On click this and allowing several same-class assignments confirmed 24 more calls (3,028), none contradicted, and raised impact from 742 to 750 of 1,080 |
| `tree-sitter.python-call-attribute-receiver` | Python: `x.a.m()` (any number of attributes) where `x` is the first parameter of an instance method directly in a class body (not a `staticmethod` or `classmethod`, not rebound), or has a class under the conditions of `tree-sitter.python-call-typed-receiver`. Each attribute's class comes from the first class in the method resolution order that declares that name: an annotation in the class body (`a: T`) or on `self.a: T = ...` decides it; without one, every assignment the class's instance methods make must be `self.a = p` from a parameter `p: T`, `self.a = T(...)`, or `None`, all naming the same `T`, as a type checker infers a member variable; anything else assigned, or an unannotated class-body assignment, leaves the attribute untyped. A class that declares anything else of that name, or a base that is no repository class reached first, stops the lookup. A generic annotation `C[...]` names `C` (for parameters too). On click this confirmed 18 more calls (3,046), none contradicted, and raised impact from 750 to 771 of 1,080 |
| `tree-sitter.js-call-static-method` | JavaScript/TypeScript: `C.m()` to the method `m` that the class `C` declares `static` (`Definition.static`), as ky's `Ky.create(...)` and `NonError.wrap(...)`. `C` is the class declared where the call's scopes see `C` (`CallSite.binding` records that declaration for `x.m` calls too), or the one class a named or default import binds to `C`, followed as for `call-imported-name`. A static method `C` inherits is not followed (`static_not_declared`), and a name a scope binds to anything else (a parameter, `const C = other`) leaves the call `attribute_call` |
| `tree-sitter.js-call-typed-receiver` | JavaScript/TypeScript: `x.m()` where the declaration of `x` the call sees (`CallSite.binding`) is a variable or parameter annotated `x: C`, `x: C<...>`, `x: C | undefined` or `x: C | null`, or a variable initialized with `new C(...)`. `C` is found as for `js-call-static-method`, from where `x` is declared (`CallSite.receiver_type` and `receiver_binding`), and must be one class, or one interface declared at the top level of the file or of the module an import of `C` names (re-exports are not followed for interfaces), that nothing else of that name merges with. For a class it links to the instance method `m` that `C` declares, or that it inherits through `extends`, class by class. For an interface it links to the method signature `m` that `C` declares, or else to those the interfaces it extends declare, all of them searched and one method reached twice counted once; an extended type that is no repository interface (a class, an external type) stops the lookup (`base_not_resolved`). An instance field or constructor parameter property named `m` on the way hides the method (`field_not_method`, `Definition.properties`), and a base that names no repository class stops the lookup (`base_not_resolved`), since it may declare `m`. A file that declares a type alias or type parameter named `C` anywhere, or an interface named `C` in a namespace or function, is not read, since that name may be the type. An interface is a type, so `C.m()` on one is not followed. Member chains and `this` follow `js-call-member-chain`. Receivers typed any other way (a function's result, a callback parameter typed by its context, a union of two types), private names `x.#m` and methods named on an object type stay `attribute_call` |
| `tree-sitter.js-call-member-chain` | JavaScript/TypeScript: `x.a.b.m()` where `x` is typed as for `js-call-typed-receiver`, or is `this` in an instance method or field of a class declaration (through arrow functions); and `y.m()` where `y` is declared from such a chain (`const y = x.a`) or destructured from it (`const { a } = x`, `const { a: y } = this`). `CallSite.receiver_type` holds the class (or `"this"`, the innermost class around the call) and `CallSite.receiver_steps` the property names. Each step reads `Definition.fields`: an instance field annotated with a class or initialized with `new` of one, a constructor parameter property annotated with one, or a getter whose return type is one, declared on the class or inherited through `extends`. The written name is the class's own scopes' declaration, or else what the file's import of it names, and must be one class or interface that nothing else of that name merges with. It links to the method `m` of the last class or interface, as `js-call-typed-receiver` does. A step that is untyped, a method, external, a property of an interface, an enum or a type parameter of the file leaves the call unresolved (`receiver_type_unknown`). Private names, computed or quoted keys, annotated patterns, static fields, `super`, a plain alias `const y = x` and the `this` of a function, a static method or a class expression are not followed |
| `tree-sitter.js-call-private-name` | JavaScript/TypeScript: `obj.#m()` to the private method `#m` that the innermost enclosing class declares, whatever `obj` is. A private name can only name a member of a class around it, so no type is needed; one the innermost class does not declare is `not_declared_in_class`, since a private field of that name in a class between would not be seen |
| `tree-sitter.call-package-name` | Go: `f()` to a function declared at top level by another file of the same package (same directory and package clause); build constraints are not evaluated |
| `tree-sitter.go-call-conversion` | Go: `T(x)` whose bare name is no function of the package but one type declared at top level by a file of the package (a named type, struct, interface or alias): a conversion, linked to that type. `pkg.T(x)` is not linked yet |

In JavaScript and TypeScript, a `new C(...)` that one of these rules links to
the class `C` links instead to the `constructor` that `C` declares, which is
the code the construction runs; the rule stays the one that found `C`. A class
that declares no constructor (one it inherits is not followed), or several
constructor overload signatures, keeps the link to the class.

A name bound both by an import and a local declaration, or declared more than
once, is ambiguous and gets no edge. Python `typing.overload` signatures
(`@overload`, `@typing.overload`, `@t.overload`, `@typing_extensions.overload`)
are recorded with `overload: true` and declare call forms only: when the
candidates are such signatures and one other declaration, the call links to
that declaration, the function that runs. TypeScript signatures without a
body (`f(a: string): void`) are recorded the same way when a function, or a
method of the same class body, of that name is implemented beside them. CALLS edges start at the calling
declaration, or at the File for module-level calls, and carry the call ID,
callee text, line and column. Tool metadata counts call resolutions by status
and reason. The `calls` capability is not advertised, so an empty callers or
callees result still says the relation was unsupported or unobserved.

`tools/compare_calls_with_scip.py` checks linked calls against SCIP references
at the callee name, matched as a whole identifier after the call's column. On
Django 5.1.4 `django/` (scip-python 0.6.8) the Python rules link 8,731 calls:
8,502 confirmed, 2 contradicted and 227 with no SCIP reference at the name.
`tree-sitter.python-call-typed-receiver` links 85, all confirmed.

### Test cases

JavaScript and TypeScript test runners (Jest, Vitest, Mocha, `node:test`,
Jasmine, Bun) declare tests by calling a function with a name and a callback,
so the calls a test makes would otherwise belong to no declaration and answer
as the whole file. A statement that calls `it`, `test`, `specify`, `bench`,
`fit`, `xit` or `xtest` (kind `Test`), or `describe`, `suite`, `context`,
`fdescribe` or `xdescribe` (kind `TestSuite`), optionally through modifiers
(`only`, `skip`, `todo`, `concurrent`, `sequential`, `fails`, `each`, `for`,
`skipIf`, `runIf`, with or without arguments: `it.each(rows)("x", fn)`), with
a string or substitution-free template name first and a function after it,
is a declaration. Its symbol is the callee as written, without modifier
arguments, and the name as a JSON string, joined to the enclosing suites
with `.`: `describe("add").it.each("adds %i")`. No identifier can be written
that way, so a test case is never a call's target. Its line is the line of
the call and its span the whole call, so suites contain their cases and the
calls inside a callback take the test case as their caller; `get_impact` and
`get_call_sites` then name the test case. The test case's own call (and a
modifier's, `it.each(rows)`) belongs to the enclosing suite or file. A name
with a substitution or with an escape other than a quote or backslash, a call
whose result is used other than as an array element (`await
Promise.all([it("a", fa), it("b", fb)])` declares both), and a call through
another object (`runner.it(...)`) declare no test case (they are named
function literals, below). This is a parser rule: listing a runner's tests
would load the project's test configuration, which runs its code. Python test
functions and Go `TestX` functions are declarations already.

### Named function literals

A function literal declares nothing by itself, so the calls in it belong to
the declaration around it, or to the whole file at its top. In Go, JavaScript,
TypeScript and Python, one rule gives two kinds of literal a name and a place
of their own (`syntax.function_literal`, kind `Function`, `function_value`
true):

- a function passed to a call whose first argument is a string written out
  whole (no substitution, no escape): `callee("text")`, the callee as written
  (a leading `this.` or `self.` dropped; a callee written over a call,
  `router.route("/x").post(...)`, by its last name). Go `t.Run("rejects
  expired", func...)`, `r.HandleFunc("/users", func...)`, `app.get("/users/:id",
  (req, res) => ...)`, `bus.on("saved", ...)`, `db.with("asset", qb => ...)`.
  The string is the name the code itself gives the function; no callee is
  singled out by its name. A JavaScript test case's function is the test
  case's.
- a function returned by the declaration around it: `return func...`,
  `return () => ...`, `return lambda: ...`, an arrow function's body:
  `(returned)`.

Its symbol joins the enclosing declaration's symbol with `.`
(`Server.Auth.(returned)`, `TestX.t.Run("rejects expired")`); no identifier
can be written that way. Its span is the literal, so calls, reads and writes
inside it take it as their caller. Declarations inside it keep the names they
had. The declaration around it (or the file, at its top) holds it as a value:
REFERENCES_FUNCTION at the literal's line under
`tree-sitter.function-literal-value` (`resolved`), so an impact walk that
reaches the literal goes on to that declaration and its callers as before,
and names the literal as the place where the change acts.

A JavaScript or TypeScript value declared at the top of a file and made by a
call from a function literal, `const sel = createSelector(getCards, (cards)
=> ...)`, `const handler = wrap(async (req, res) => ...)`, `const store =
create((set) => ...)` (an argument of the call, or of a call it is made from:
`connect(a)(fn)`), is declared as a `Function` named by the variable, as an
arrow function assigned there is. The calls, reads and writes in the literal
are the value's, so a memoized selector reads the state fields its literal
reads and a wrapped handler calls what its body calls; the input functions
handed to the call stay REFERENCES_FUNCTION from the value. No library is
singled out: any call given a function literal makes the value. Inside a
function body such a value stays part of the function.

## Declaration nesting

Each declaration is linked from the innermost other declaration whose span
encloses it in the same file, as Symbol -> CONTAINS -> Symbol under
`tree-sitter.declaration-contains-declaration` (`resolved`): a class contains
its methods and nested classes, a function its nested functions, a namespace
its members. The edge carries the inner declaration's line. Repository ->
CONTAINS -> File edges are unchanged; the source label tells them apart.
`deepthought-graph members|owner --symbol QUALIFIED_NAME` (MCP getMembers and
getOwner) return direct nesting.

The span rule agrees with the extractor's name scopes everywhere it was
checked: on Django 5.1.4 `django/` (7,932 edges), rxjs 7.8.1 `src/` (260) and
preact 10.25.4 (32), every inner name is its owner's name plus one or more
segments, every declaration whose name prefix is declared in the same file has
an owner, and none has two.

## Declaration source

Each tree-sitter Symbol node stores its declaration's text as analyzed:
`source_code`, `source_sha256`, and the text's span
(`source_start_line`/`source_start_column` to `source_end_line`/
`source_end_column`). The text runs from the declaration's decorators or
`export` keyword to its end, so a decorated Python method starts at its first
`@`. The name's position is stored as `[line, column, end line, end column]`
three times, with UTF-8, UTF-16 and UTF-32 code-unit columns
(`name_range_utf8`, `name_range_utf16`, `name_range_utf32`), for clients and
indexes that count columns differently. The projection reads each analyzed
file again and stores text only if the file's sha256 still equals the digest
the analysis recorded; files that changed in between are listed in the
`source_context` metric and get no text. Files reused by incremental
re-indexing get text like parsed ones.

Each Symbol also stores its `signature`: the head of the declaration as
written, from its decorators or `export` keyword (and the `const`, `let`,
`var` or Go `type` keyword of a statement that declares only it) to where its
body starts, such as `export async function g<T>(x: T): Promise<T>` or
`def f(a: int) -> bool:`. Comments just before the body are not part of it
(Python's parser keeps a body's leading comments outside its block). A declaration without a body (a type alias, an
interface member, a Go struct type) is its whole text. It is cut at 5 lines
or 400 characters, ending with `…`. When decorators would push the declaration past that
cut, the first decorator is kept, the rest become one `…` line, and the
declaration's own head follows (`@option('--o0')`, `…`, `def command(ctx, o0):`),
so a signature always shows the name it declares. With `start_line` and `end_line`, a
lookup of a declaration can end at the graph without reading the source.
Queries that return declarations keep it (`search_elements`,
`find_symbol_by_name`); the steps of a returned path leave it out.

`get_code_context` (CLI `context`, MCP getCodeContext) returns a page of each
declaration's text: `max_source_characters` (0 to 8,192, default 1,200)
Unicode code points from `source_offset`, with `source_characters` giving the
full length; `definition_id` selects one declaration. Other queries that
return whole nodes leave the text, its hash, its span and the name positions
out, so results such as class hierarchy paths keep their size; graph diffs
leave `source_code` out and list the `source_sha256` change.
Nested declarations repeat their text in their owner's, which costs 1.62 times
the analyzed bytes on Django 5.1.4 `django/` and 0.58 times on rxjs 7.8.1
`src/`.

Checked against independent parsers:

| Corpus | Parser | Declarations | Same text, span and name position | Differences |
|---|---|---|---|---|
| Django 5.1.4 `django/` | CPython `ast` (`tools/compare_declaration_sources_with_ast.py`) | 10,994 | 10,974 | 20 keep comments that end the body, which `ast` omits |
| rxjs 7.8.1 `src/` | TypeScript 5 parser (`tools/compare_declaration_sources_with_typescript.py`) | 937 | 880 | 57 overload signatures without the `;` the compiler's node ends with |

The TypeScript check finds each declaration by its UTF-16 name position, so it
also confirms those positions.

### Generated files

A Tree-sitter File node that a generator wrote carries `generated_by`:
- `linguist`: GitHub Linguist's rules, run by go-enry's port
  (`enry.IsGenerated`, `deepthought.analysis.engine.generated_files`). They read the file's
  name and content: generator headers such as "Code generated ... DO NOT
  EDIT.", protobuf, gRPC and Thrift outputs, minified or bundled JavaScript,
  source maps and lock files.
- `gitattributes`: the repository's own `linguist-generated` attribute, read
  with `git check-attr` when the workspace is in a git work tree.

An unset attribute (`-linguist-generated`) clears the rules' verdict, as it
does on GitHub. Other files have no `generated_by`.

The rules run in the `genfiles` Go program of the package. Its go.mod and
go.sum pin go-enry, and its first build downloads that module into the module
cache. An offline host installs it ahead, from that directory, with
`GOBIN=<dir on PATH> go install .`, which names it `deepthought-genfiles`.
`DEEPTHOUGHT_GENFILES` names another build.

### Build output

A walk of the repository's own files (`deepthought.common.walk.kept_directories`)
does not enter a folder holding what a build wrote from sources elsewhere in
the repository: every JavaScript file in it (`.js`, `.mjs`, `.cjs`) ends with
a `sourceMappingURL` comment whose source map (beside it or inline) lists
sources that all lie outside the folder, one of which exists. tsc with
`sourceMap`, Babel, esbuild, webpack, Rollup, ncc and the CoffeeScript compiler
write such maps whatever the folder is called. Such files are copies of their
sources, and reading them again would name every declaration, route and query
twice. A folder with one JavaScript file without a map, or whose map names its
own files, is read. On nestjs-realworld (a committed `dist/` of tsc output),
1,278 of the snapshot's 1,924 nodes were that copy; none remain and the edges
among the sources are the same. GitHub's typescript-action template (an ncc
bundle in `dist/`) is detected the same way. An `index --exclude` naming a
folder of the workspace also leaves out the files in it (`--exclude dist`).

### Indexer symbols and parsed declarations

Tree-sitter File nodes carry `file_sha256`, the digest of the analyzed bytes
(so a graph diff lists a File whose content changed). When one revision
combines SCIP and tree-sitter output (`write_outputs`, or `index` with both
tools), each SCIP definition whose occurrence covers exactly a parsed
declaration's name range, counted in SCIP's column encoding, in a file with
the same sha256, gets Symbol -> HAS_AST_DECLARATION -> Symbol under
`graph.indexer-symbol-declaration-name` (`resolved`). Different bytes never
bind, and a range two declarations share binds neither; the
`declaration_binding` metric counts bound, ambiguous and unmatched SCIP
definitions. `get_code_context` returns a bound SCIP symbol as its parsed
declaration, with the declaration's text and the SCIP symbols in
`native_ids`; `native_symbol` (CLI `--native-symbol`) selects by SCIP symbol.

On rxjs 7.8.1 with its scip-typescript index, 924 of 5,358 SCIP definitions
bind, none ambiguously, and no declaration binds twice. Every SCIP class (33),
interface (83), method (161), static method (7), constructor (31), function
(509), getter (2), type alias (37) and enum (1) binds; 60 of 566 constants
bind (arrow functions assigned to constants). Parameters, type parameters,
properties, variables, enum members and modules have no parsed declaration.
924 of the 937 tree-sitter declarations bind; the other 13 are 12
object-literal methods and one computed-name method, for which
scip-typescript records no definition.

## Impact

The original impact endpoint passed "Analyze the impact of changes to: ..." to
the chat model. The port answers from stored edges only:

- `get_impact(qualified_name)` (`deepthought-graph impact --symbol`, MCP
  getImpact): the change set is the declaration and every declaration it
  CONTAINS; dependents are found backwards over CALLS, INHERITS_FROM,
  IMPLEMENTS, DISPATCHES_TO, USES_FIXTURE, USES_DEPENDENCY and REQUESTS, and
  forwards over HANDLES. A test reaches the code its pytest fixtures call
  (see "pytest fixtures"), and an endpoint the FastAPI dependencies it
  injects (see "FastAPI dependencies"). A Go
  interface method DISPATCHES_TO each implementation (see "Interface
  implementations"), so a changed implementation reaches the interface
  method and its callers, but not the other implementations. A route a changed
  handler HANDLES is affected, and so is every declaration (or file) that
  REQUESTS that route, so impact crosses service boundaries along the HTTP
  contracts the `service-contracts` tool records (see "Service contracts").
  Message destinations and database tables work the same way: forwards over
  PUBLISHES and WRITES, then backwards over CONSUMES and READS, so a
  publisher or writer change reaches every consumer or reader (see
  "Database tables"). A table whose foreign key references a changed table
  depends on it too (backwards over REFERENCES_TABLE), and so do that
  table's readers.
  Those hops are `pattern_matched`, and the path's evidence says so. The
  traversal is a quantified path pattern, so this query needs Neo4j 5.9 or
  later.
- `get_file_impact(path)` (`deepthought-graph file-impact --file`, MCP
  getFileImpact): dependent files backwards over IMPORTS and DEPENDS_ON.
- `get_contract_impact(qualified_name)` (`deepthought-graph contract-impact
  --contract`, MCP getContractImpact) starts from a contract instead: an HTTP
  route, gRPC method, GraphQL field, message destination or database table.
  The change set is the contract and its providers, the declarations or files
  that HANDLE, PUBLISH, WRITE, map (MAPS_TO) or DECLARE it, which the answer
  lists under `providers` (at most 10, `providers_truncated` when more),
  each described as call sites describe their caller, with its `relations`,
  the sorted `lines` of those edges and its `source_roles`.
  Dependents are then found as for `get_impact`: the code that REQUESTS,
  CONSUMES or READS the contract or, for a table, the tables whose foreign
  keys reference it over REFERENCES_TABLE (direct), and the callers of that code, also
  through other contracts it handles (transitive). Providers and dependents
  share the byte budget, which must be at least 2048 here. Contract nodes are
  not declarations, so `search_contracts(query)` (`deepthought-graph
  contracts --query [--kind]`, MCP searchContracts) finds them: contracts
  whose name (`GET /api/x`), display name, path or qualified name contains
  the query, case-insensitively, optionally of one kind (`HttpRoute`,
  `GrpcMethod`, `GraphqlField`, `MessageDestination`, `DbTable`), each with
  its provider and client counts.

- `get_flows()` (`deepthought-graph flows [--flow TEXT] [--format json]`)
  reads the system as flows rather than functions
  (`src/deepthought/query/shape/`). A flow starts at a declaration that
  HANDLES or CONSUMES a contract, or at effect-holding code (it writes data
  or sends to a contract) that nothing in the code calls. It runs what that
  start reaches over CALLS and DISPATCHES_TO, test code left out. Where a
  value-flow analysis resolved a call site (`CALLS.dispatch`), the site's
  other links (to the interface method and its implementations by type)
  are not followed; through generic code the walk keeps the instantiation
  it entered with (`CALLS.instances`). It stays inside the start's
  process: a hop into a component the start's component neither requires
  nor is required by (from the build manifests, PART_OF and REQUIRES) is
  counted, not followed. The viewer's flows of one component are read with
  the same walk (`shape/walk.py`, rows from `shape/steps.py`). Each flow's signature is what it
  reads (READS, READS_COLUMN, READS_ENV, READS_CONFIG, READS_METADATA,
  USES_DATASTORE), checks (CALLS with `decides`, and the handler's
  `catch_handling`; READS_FIELD and READS_VALUE with `decides`, a branch on
  a field's or module value's value such as `if not user.is_superuser and
  item.owner_id != user.id: raise`; a library call, HAS_UNRESOLVED_CALL to
  an external symbol, with `decides`), each with what a stopping branch
  leaves by (`stops_with`: the return, raise, throw or panic as written,
  such as `raise HTTPException(status_code=404)`, so a reader sees what a
  stopped request answers), writes (WRITES, WRITES_COLUMN, SETS_METADATA), sends
  (REQUESTS, PUBLISHES; a publish built from a dict, object or map literal
  carries the literal's keys, `payload_keys`, so adding or dropping a key
  changes the signature) and answers or takes (the contract's CARRIES in
  the handler's process or a shared schema, never a copy in the code of a
  client that requests or publishes the contract), plus the calls in it nothing resolved for
  a reason other than a library (blind). A Go call the call graph shows
  running a function literal records the declarations holding the literals
  it can run (`UnresolvedCall.literal_in`): when the flow runs one of them,
  the literal's facts are already on the card and the call is not blind;
  JavaScript and TypeScript calls get the same from Jelly's call graph.
  Each literal's lines are recorded too (`literal_lines`): a flow that does
  not run the holding declaration (a callback set up at startup) shows the
  facts on the literal's own lines and those of the code it calls instead
  of a blind call. An
  unlinked call whose site a call graph linked after all (a CALLS link with
  the same `call_id`) is not blind either: the walk follows that link.
  Nor is a call whose function is read from a field that never holds one:
  the tree-sitter tool records which field read a call takes its function
  from (`UnresolvedCall.callee_read_line`, `callee_read_name`: `x.f(...)`,
  or the variable of a loop over `x.f`), and marks a `Field`
  `writes_complete` where every write of it names it, so the index has them
  all. A language plugin says where its code writes a field without naming
  it (`tree_sitter.unnamed_field_writes`); Go's are positional composite
  literals, `&x.f`, types defined from another (`type T U`), and exported
  fields of a package other modules may import. Python's are assignments
  where a field is defined (`self.x = v`, a class-level `x = v`) unless
  the value is `None`, `setattr` by name, public fields, and every field of
  a class whose constructor it does not define itself (a decorator, base or
  metaclass gives one, or its `__init__` hands arguments on); `setattr`
  with a computed name or a written `vars(o)` / `o.__dict__` makes every
  Python field of the repository count as written. TypeScript's and
  JavaScript's are every field that is not `private` or `#name` (any
  object can be given any public property), a private field's initializer
  unless it is `null` or `undefined`, constructor parameter properties,
  every field of a class that writes its own without a name
  (`Object.assign(this, ...)`, `Object.defineProperty(this, ...)`,
  `this[k] = v`), and the literal keys `Object.assign` copies; an
  `Object.assign` from anything but an object literal into anything but a
  new one makes every field of the language count as written. A field of a language
  with no such scan is never marked. WRITES_FIELD counts the sites that
  assign a null literal (`empty_sites`: `None`, `nil`, `null`,
  `undefined`). A field marked so is empty when each of its writes assigns
  a null literal at every site or copies a field that is empty
  (COPIES_FIELD at the same place), and a call through it runs nothing. Flows join across services: a send
  continues in the flows serving its contract, and a write is shared with
  the flows reading the same table or column. `signature(card)` gives a
  flow's signature without places, for comparing two versions of it.
  `deepthought-graph flow-changes --layer ID` (`shape/compare.py`) compares
  a plan layer's checkout with its snapshot flow by flow and marks each flow
  the change reaches: proven (signature differs, with what was added and
  removed), added or removed, blind (same signature, runs changed code that
  holds unlinked calls) or look here (same signature and runs changed code,
  or reads data a flow with a changed signature writes, or serves a
  contract such a flow starts or stops sending to). Text
  answers fold a table's columns into one line and count the failures a
  flow only hands back to its caller. The marks are rolled up
  (`shape/levels.py`): each changed function lists the flows that run it;
  each part (the package a build manifest declares, where a flow starts),
  each area the repository declares over its parts, and the system take
  the strongest mark of the flows they hold, with counts; a contract or a
  table or column is proven where a changed flow starts or stops sending to
  it or reading or writing it, and look here where a flow reads data a
  changed flow writes. The answer reads top down: system, areas, parts,
  contracts, data, changed code, then each flow.
  `deepthought-graph roll-down --subject S --kind K` (`shape/down.py`)
  goes the other way: a change stated on an area, a part, a contract, a
  table or column, or one flow lists the flows the subject holds and the
  functions that take the statement, as editPlan steps. Range, input,
  failure and order land where each held flow starts (on data, failure and
  order land on its writers, named by `data`); effects land on the code in
  those flows that writes or sends (on data, its writers); shape lands on
  the types a contract carries and asks for their new header. Data refuses
  range, input and shape, which are about what code answers or takes.
  `deepthought-graph flow-changes --layer ID --written SNAPSHOT`
  (`shape/versus.py`, `layer_checks.flow_check`) checks a plan against the
  code written for it, flow by flow: the written code is indexed as a
  snapshot and compared with the plan's snapshot the same way (a
  declaration changed where its text digest differs under the same
  qualified name). Each flow the plan or the code changes is done (same
  elements gained and lost), differs (both change it, not the same way:
  what only the plan says and what only the code does are listed), missing
  (the plan changes it, the code does not), unplanned (the code changes a
  flow the plan does not reach) or left (the plan only marked it to look
  at). A check is matched by the thing it tests, since how the branch reads
  is only written with the code. The verdicts roll up like marks, so a
  forgotten step shows on the part, contract and data it belongs to.

- `get_blast_radius(subject)` (`deepthought-graph blast-radius --subject`,
  MCP getBlastRadius) answers "what can this change reach, up to what runs
  it" compactly (`src/deepthought/query/blast_radius.py`). The subject is a
  qualified name, a place (`file:line`), a file path (all its declarations)
  or a contract (`GET /api/x`). It walks backwards breadth first, so each
  declaration is reached once, by a shortest chain, and the walk is linear in
  what it reaches (default and at most 30 hops: a failure reaches across services, and the answer orders places nearest first). A hop is CALLS,
  DISPATCHES_TO, REFERENCES_FUNCTION, USES_FIXTURE or USES_DEPENDENCY, and
  across services forwards over HANDLES, PUBLISHES, WRITES and WRITES_COLUMN
  and then backwards over REQUESTS, CONSUMES, READS and READS_COLUMN: code
  that writes a table or a column reaches the code that reads it, in any
  service, and that code's callers. What code reached only as a caller or
  reader of the change (CALLS, DISPATCHES_TO, REFERENCES_FUNCTION or a
  READS hop) publishes changes with it only where the change reaches the
  publish: on a line it is called or read on, through an argument whose
  `value_from` comes from such a line, at the declaration's own line (it
  publishes as a whole), or within the publish's `scope` (the code whose
  result it sends). A handler calling `load()` and publishing its value to
  `orders` and `other()`'s to `audit` reaches `orders` from `load`, not
  `audit`; a React component reading a changed selector no longer reaches
  every action it dispatches. Code reached through a message it handles in
  part of its code (a CONSUMES `scope`) follows only the publishes on those
  lines, and widens as other handled messages reach it. Data flows on through what that code
  writes: a reached declaration that reads the changed data (itself, or a
  function it calls directly) and writes another table through a function
  it calls (`reconcile` calling `find_stopped`, then the data-access helper
  `InsertUsage`) reaches that table and its readers too (`WRITES_VIA`); a
  test's writes, which set up its own data, do not. Type users and implementers are hops
  too (USES_TYPE, IMPLEMENTS, INHERITS_FROM): changing a type reaches the
  declarations that use it as a parameter, field or return type, and the
  types that implement or extend it. A reached field reaches the code that
  reads or writes it (READS_FIELD, WRITES_FIELD), so a library type held in
  a field reaches the methods using that field. A module-level value (a
  schema object, a registry, a constant) reaches the code that reads or
  assigns it (READS_VALUE, WRITES_VALUE); calling what a value or field
  holds reads it (`Session()` where `export const Session =
  createDecorator(...)`, `self._retrying_push(...)` on a field a wrapper
  assigned), since no declaration is there to call. The uses on a value's own
  declaration line (its initializer) start at the value, so a function
  registered in a table reaches the table's readers. So does one stored
  into a module-level or field container after its declaration: the
  container is a second source of the REFERENCES_FUNCTION or USES_TYPE edge
  when the function or type (directly, or inside a literal) is the value
  assigned to an element or member of it (`handlers[k] = f`, `table.k =
  f`), an argument of Go's builtin `append` to it, or an argument of a
  standard collection's storing method on it (JavaScript `Map.set`,
  `Set.add`, `Array.push`/`unshift`; Python `dict.setdefault`/`update`,
  `list.append`/`insert`/`extend`, `set.add`, `deque.append`/`appendleft`,
  read from the method's SCIP symbol). Passing it to any other call
  (`xs.map(f)`) holds nothing. The subject may also name an external
  package (`google.golang.org/grpc`): its USES_PACKAGE edges seed the walk,
  so a library replacement reaches exactly the declarations using its
  symbols.

  One more hop runs forwards, into work the change runs. A caller that
  passes a function literal to a reached declaration (`lock.using(k, async
  () => job.run())`, a Go `func() {...}` or a Python `lambda`) runs what the
  literal calls inside it: each call there records `runs_in`, the places of
  the calls its literals are passed to (nested literals too), on its CALLS
  edge. A place is where that call's own CALLS edge is: the last name of its
  callee (`using` in `this.mutex.using(...)`), else where the call starts. An interface method called there reaches each implementation it
  DISPATCHES_TO, so the jobs a runner runs inside a lock are reached when
  the lock changes.

  A changed value also flows forwards. When the walk reaches a value as
  changed (the subject is an environment variable, a configuration key, a
  field, a column or a table, or the change sets or writes one, or it is
  read from such a value), its readers are not the end. Each Python,
  JavaScript, TypeScript and Go call records `value_from` on its CALLS (and
  HAS_UNRESOLVED_CALL) edge: for each argument (`i:` by position, `*:` for
  a keyword or spread argument), the lines of its declaration whose values
  reach it (its own lines, and the right sides of the assignments to the
  names it reads, transitively, in any order) and `pN` when the
  declaration's own parameter N does (a Go `context.Context` is no value;
  a destructured parameter, `function f({ user })`, is its position).
  Besides assignments, a name takes what a loop or comprehension runs over,
  what `with ... as` and `except ... as` give, what is sent on a Go channel
  (to the channel) and what a Go type switch switches on. A function
  literal handed to a call (`xs.map(u => ...)`, `load().then(v => ...)`,
  `map(lambda u: ..., xs)`) takes, in its parameters, the call's other
  arguments and what the call is made on, and as an argument it gives its
  first line and what it reads from around it, not every line of its body
  (the calls in it are the declaration's own); one called where it is
  written (`func(x T) {...}(u)`) takes its arguments by position. A method call on
  a local whose result is dropped (`out.append(u)`, `out.push(u)`,
  `buf.WriteString(u)`) may store its arguments in the local, which then
  holds them. A store into a field of a name (`self.secret = v`,
  `req.Status = s`) is kept by field: `self.name` does not take it, `req`
  read whole does. A name a nested function, comprehension or catch clause
  declares for itself is not the outer name. Every line is followed to the
  end of a chain, and an argument lists at most 200 lines but every
  parameter.
  A call of a reader with an argument from a line where it reads the value
  passes the value on (PASSES_VALUE): the callee receives it in that
  argument, and passes it on through the calls whose arguments come from
  that parameter. A request a declaration sends from such a call (or from
  the line it reads the value on) carries the value to its contract
  (SENDS_VALUE), and the contract's handlers receive it (RECEIVES_VALUE).
  What receives the value changes with it, so the walk goes on from it only
  by value hops and into what it writes, publishes or sets (whose readers
  then change); not to its other callers, nor to the contract's other
  clients. A handler that holds the value (it reads it, or takes it from
  what it calls) answers its contract with it (RESPONDS_VALUE) when it
  returns it (one of its `return_sources` takes it) or writes it to the
  response it was handed: a call holding the value made on one of its
  parameters (`res.json(rows)`, `c.JSON(200, rows)`,
  `json.NewEncoder(w).Encode(rows)`; each call records `receiver_from`,
  the `pN` of the parameters what it is called on comes from) or given
  one of them beside the value (`render(request, ..., rows)`). Only a call
  into code outside the repository counts that way: a call into the
  repository's own code (`c.App.Save(c.AppContext, rows)`, made on a field
  of the context parameter) hands the value to that code, which the walk
  follows and judges itself. A handler
  that only posts the value elsewhere and returns something else does not
  answer with it. A function literal registered anywhere in the call that
  registers a route (`router.get(path, check, (req, res) => ...)` over
  several lines; HANDLES keeps the call's `end_line`) serves the route as
  its handler. The
  contract's clients get it back on the line of their request
  (RECEIVES_RESPONSE) and pass it on from there: a CLI that lists what a
  server's route returns. A handler that stores the value in a field
  (of its response message) answers with it there instead: the field's
  readers get it, not everything a client does with the whole response.
  A value put into a field only as a new object is built (a literal's key,
  `User{ID: id}`, `{ id: x }`, a constructor keyword `User(id=x)`) is held
  by that object and goes where the code takes it; the field's readers
  elsewhere read other objects, so they do not get it. A field of a message
  generated from a protobuf message is the exception: its readers read the
  message the contract carries.
  Chains show these hops as `(receives value from)`, and an end of
  them is the entry role `receives_value`.

  A receiver that stores the parameter it gets the value in (or a local
  holding it) in a field, as a constructor does (`return &Manager{C:
  config}`, `self.x = value`; the whole parameter, not a field of it such
  as `o.Title`), makes the field hold the value, and the
  field's readers read it. Each Python, JavaScript, TypeScript and Go
  function's Symbol node keeps `parameter_lines` for this: `"line:N,M"` for
  each line of its body that reads its parameters N and M or a local
  holding their value (as `value_from` traces locals). A Go
  `case x := <-ch` takes the value of the channel it receives from.

  A protobuf message held whole (what a generated getter returns, its
  callers, and what they pass the message to) holds the value in its
  fields too, so there a field read of the parameter counts:
  `parameter_part_lines` lists, in the same form, the lines that read a
  field or element of the parameters (`status.spec.exposedPortsList`).

  A store into a field reaches the code its object goes to, not every
  reader of the field: each function's Symbol node keeps
  `field_store_lines` (`"line:kinds"` for each line of its body that
  stores into a field or element of an object: `o.f = v`, `o[k] = v`, Go
  `*p = v`), by whose object it is: `pN` for one the function was handed as
  its parameter N (or a local holding one, `t := m[k]`, a loop name over
  it), `r` for its own object (a Go receiver, Python `self`/`cls` in a
  class body, `this`), `l` for one only it holds (a local it builds), `g`
  for any other (a package variable, a captured name, a
  call's result). A held value stored into a local's object goes on with
  that object by the code's own flow (STORES_VALUE is not added, as for a
  new object built with it). Stored into a parameter's object, it goes back
  to the callers that handed the object (FILLS_VALUE, through an interface
  method too): each holds it from the call on in the lines that object's
  variable takes its value from (`value_from` at that position), and when
  the object was its own parameter, its callers in turn. Stored into the
  declaration's own object, only the code of the field's own type reads it
  (a member named `Type.member` in the field's package directory for Go,
  its file otherwise): a request context's error field set by a helper
  method is not read by every handler checking its own context's error. A
  package variable, a write the index does not place (an older index), a
  protobuf message's field and a field of a value kept whole in a table
  column (a JSON document type that maps to no table itself) still reach
  every reader. So does a store into an object that came from outside the
  graph: one handed to a function no code of the graph calls (middleware,
  a handler a framework runs), or handed on unchanged by such a function.
  An object handed as a temporary (`fill(Holder(), v)`) carries nothing on.

  A caller that takes what a declaration holding the value returns holds
  it only where one of its return statements takes it: each function's
  Symbol node keeps `return_sources` (`"line:tokens"` per return statement,
  as `value_from` gives an argument's; `"0:"` when it returns nothing; a
  bare Go return returns its named results, and what a Go function returns
  in a result declared `error` is left out, as the error is not the value).

  An in-process hop (a call, a passed value, a stored field and its
  readers, an interface method's implementation) from code holding the
  value reaches only code of the same component or of the components it
  requires, transitively (REQUIRES): a field type a shared library declares
  is filled by every service using it, and its readers in other services
  handle their own values. From a library, a component requiring it is the
  process (an interface the library declares, implemented in a service).
  A field of a contract's message (its type is in the signature of a
  declaration that HANDLES, REQUESTS or CARRIES_MESSAGE a contract) holds
  no process: the message travels, so its readers anywhere are reached.

  A protobuf message field is one field in every language's generated
  code: protoc-gen-js's getX/setX accessors (in the module's .d.ts),
  protobuf-es's and ts-proto's properties and protoc-gen-go's struct
  fields are GENERATED_FROM the ProtoField
  (`service-contracts.generated-proto-field`). Members other than the
  accessors are matched by the wire name their language plugin reads (the
  property, the json struct tag) against the field's name or JSON name;
  the generated type's GENERATED_FROM edge lists them, and the member
  edges are bound once every tool's Field nodes are in
  (`rpc/generated_fields.py`, metric `generated_fields`). The
  ProtoField's `go_name` is the Go field protoc-gen-go generates. A value passed to a generated setter is stored in that
  field (SAME_FIELD, then STORES_VALUE), so the readers of the Go field in
  the service receiving the message are reached; such a field holds no
  process either.

  Receivers that only observe the value are counted, not listed
  (`left_out`): a declaration whose every call that passes the value out
  of the repository is on a line where it uses a logging, metrics, tracing
  or error-reporting library (`observability.LIBRARIES`, by package name;
  USES_PACKAGE keeps each use's `lines`), and whose receivers in the
  repository only observe it too (a log wrapper such as `log.WithError`);
  and receivers that are test doubles, by the `test` and `mock` source
  roles (`mock.go`, `mock_client.go`, `client_mock.go`, `api.mock.ts`,
  `mocks/`, `__mocks__/`, `fakes/`).

  The answer counts the dependents by depth and their files. It also counts
  the entry points by role:
  - `api`: handles an HTTP route, gRPC method or GraphQL field.
  - `consumer`: consumes a message destination.
  - `receives_value`: downstream of a changed value (the forward value flow
    above); for a handler, the contract it receives the value through.
  - `run`: a job or callback that runs inside the change (the forward hop
    above), listed whoever else calls it.
  - `interface`: an interface method nothing calls; its implementations run
    through it.
  - `managed`: an uncalled method of a class that carries decorators or
    annotations, or names a base type, read from the header and edges the
    parser stored. A framework, a DI container or an interface's caller runs
    it.
  - `main`.
  - `ui`: a `.tsx`, `.jsx`, `.vue` or `.svelte` file.
  - `module`: top-level code.
  - `uncalled`: nothing in the graph calls it.
  - `test`.

  `groups` gathers the entry points by role and by where they are: the class,
  or the file of a function, for api, consumer, receives_value, run, interface and managed; the
  component for the rest. A component is the innermost one a manifest
  declares, else the directory two levels down. Each group has an id, its
  count, the class header (cut to 100 characters) and examples with their
  chain to the change (`entry > ... > change`, a contract in brackets).
  There are `max_entries` examples in all, given out one per group in turn,
  so a small limit still shows every listed group.

  The largest group of every role is always listed; then the largest group
  of each role in each component, so the generic groups of one service do
  not crowd out another service's; then the rest by size, up to `max_groups`
  (default 12). The rest are counted by role in `more_groups`.
  `by_component` counts dependents, files and entry points for every
  component reached.

  A subject can be a shared resource: a datastore (`redis`), a message
  destination, a configuration key or a deployed service. One call on it
  reaches every place that uses it, where a call per file would need one for
  each user. A code subject's answer lists, under `shared_resources`, the
  datastores, message destinations and configuration keys the changed code
  itself uses (USES_DATASTORE, PUBLISHES, CONSUMES, READS_CONFIG), each with
  how many places use it, the deployed services its client address names, and
  the subject to pass (its name, or its qualified name when another contract
  or key has the same name). The startup map's "Shared resources" line names
  the most used datastores, message destinations and configuration keys
  (only keys the deployment sets and code reads, not code names like `id`),
  and the deployed services client addresses name, those a datastore client
  points at first (Gitpod's redis). Its example call is a datastore, else a
  message destination, else a deployed service, else a key. On Gitpod, G5's agent
  walked `mutex.ts` (1,357 dependents), `data-cache.ts` and `publisher.ts`
  one at a time and never the `redis` datastore that reaches them all.
  A code subject's answer also lists, under `same_data`, the tables the
  subject checks that two or more of its non-test callers read too: first
  the table of the model it is a method of (a class holding it, the Go
  type of its receiver), then tables it reads itself (three calls deep),
  nearest first; then the tables at
  least half of its non-test callers go on to read (themselves, or
  through what they call: two hops, an interface's implementations
  included, never through the subject: a lookup's callers reading its
  result are not reading the table on their own; callers include those
  calling an interface method dispatching to it), up to 3 in all, each
  with how many callers read it and the guarded
  call that lists the code reading it without the subject:
  "projects: read by 2 of the 2 callers; code reading it without allowed:
  getBlastRadius(subject=<table>, guard=<subject>)". It is keyed on the
  data, not on the subject's name or shape. Why: when the subject is a
  check, the missed places are the jobs, notifications and handlers that
  read the same data without it, and agents asked about the check did not
  think to pass `guard`. On healthchecks a project-access check names
  api_check and api_channel (33 of 38 callers); on immich an access check
  names asset (39 of 70); a time helper with 155 callers names none.
  On an untuned Go task manager, its project read check (a method of the
  project model, 16 callers through the generic handlers' interface,
  only 3 reading projects on their own) named nothing until the model's
  table counted; its guarded walk then lists 305 places in 146 files
  reading projects without the check (migrations, trash, admin overview,
  notification listeners). A map a finder fills (`Find(&map[int64]*T{})`)
  holds T, as a slice does (gofacts call arguments).

  A Redis pub/sub channel lives on the datastore: service-contracts links
  each MessageDestination whose broker is a datastore it reads (`redis`) to
  that Datastore with ON_DATASTORE (rule `service-contracts.datastore-channel`).
  From a datastore the walk reaches its channels, their subscribers
  (CONSUMES) and their publishers (`PUBLISHES_ON`). From a subscriber, the
  other methods of its class are dependents too (`DELIVERS`): a listener
  registry's `listen*` methods hand out what its subscription receives, so
  the streams that call them stop with it. On Gitpod, "redis down" had
  missed the watch/listen streams and dashboard live views registered with
  `RedisSubscriber`.

  `via` lists the code between the change and its entry points: each
  declaration 1 to 3 code hops from the change (contracts crossed are not
  hops) that is not an entry point, with how many entry points reach the
  change through it. The most used of each hop are listed in turn, up to 40,
  nearest first; `more_via` counts the rest. Agents named entry points but
  not the wrappers on the way (`TokenService.getTokenForHost`, the SCM token
  helpers, `ScmService.getToken`).

  How a failure of the change reaches each entry point: a JavaScript,
  TypeScript or Python call inside the body of a try with a catch (except)
  clause, or with a promise `.catch(...)` chained on it, carries `caught`
  (`"try"`, `"catch"`) on its CALLS edge (`CallSite.caught`; the handler, a
  finally block and a function literal's body are not guarded by the try).
  An example whose chain crosses such a call names the declaration that
  handles the failure, nearest the change, as `caught_at`: that entry point
  sees a fallback, not the error. `failure` counts the entry points whose
  chain is caught (`caught_on_chain`) and those it reaches (`propagates`).
  Only the shortest chain shown is judged; another path to the same entry
  point may not be guarded.

  What the handler then does is stored too, as `catch_handling` on the
  CALLS edge (`CallSite.catch_handling`, read from the handler's syntax):
  `rethrows [as X]`, `returns nothing`, `returns false` (or another empty
  value), `falls back to <value>`, `skips this iteration`, `logs and
  continues`, `ignores it`, `handles with <call>`, `passes to <function>`;
  one that leaves the caller with no error and nothing to show for it is
  marked `(silent)`. A Go call is caught when its error result is checked:
  it is the whole right side of `v, err := f()` (or `err = f()`) and an
  `if err != nil` follows it or is the `if` it initializes (`caught` is
  `"err"`); the block `returns the error` (itself, or wrapped with
  `fmt.Errorf`, `errors.Wrap`), `returns the error as status.Error` (a new
  error), `panics` (`panic`, `log.Fatal`, `os.Exit`), or falls back, skips,
  logs and continues as above. The facts revision went to 2, so a warm
  re-index parses every file again.

  By default the answer is in the shared answer format
  (`src/deepthought/query/answer_format.py`; `view="places"`): `says`, one
  sentence; `by_component`, one line per place, `file:line Name: how the
  change reaches it, what happens there` (`calls DataCache.get, falls back
  to the database`), where the line is the call or use that reaches the
  change; `completeness`, `next` and `paste` (`answer_format.paste`: a
  header with the count, then each listed place as `file:line Name`, to put
  into an answer line for line; a partial list says `Listed X of N` and how
  to get the rest). A
  place is code that uses the subject itself or across a contract (a route's
  client, a table's reader), code whose call toward the change is caught,
  an entry point, or a value hop; code that only calls on (CALLS,
  interface dispatch, function values, fixtures) is counted per component
  as passing it on, and `group=<component>` lists all of it. Tests are
  counted apart (`group="tests"`), and so are loggers, metrics,
  tracing and mocks (a file under `log`, `metrics`, `mocks` ... , a `Mock`
  name, or a value passed to `info`, `inc` and the like; `group="logging"`). A place's group line
  names its group (`group='server'`); `list_a_group` gives the whole call
  once. Each component's pass-on count names
  three of them. Each group lists first the catches a failure reaches,
  then where the change crosses into the component (it reads the data,
  consumes the message, or is called from another component), then its
  routes, consumers, jobs, programs and pages, then the plumbing nearest
  those, and uncalled methods and modules last. In a failure nothing is
  a pass-on: every caller sees the error or the stale data. An answer over
  about 60 lines describes fewer per group (at least 3) and says, per
  group, how many more there are; past the 20 largest groups a group is
  its count and its call. `paste`, right after `says`, names every place,
  those counted under "more" included, one line per file (`file: Name
  (line), ...`); in a change, files that act on it come first (they read
  the value or the data it went into, write, store or send it, answer
  with it), then files that only pass it on; within
  each, files come nearest the change first (links walked from
  the subject to the file's nearest place), and at one distance those
  with an entry point or a catch, then where the change crosses into a
  component, then plumbing, each line ending with what happens there and
  the code on the line where the change reaches the file's first place
  (``line 293: `cfg.RepoRoot + "/.gitpod.yml"` ``, at most 100
  characters). A file whose nearest place is only the end of the graph (a
  module that loads, a method nothing calls) comes after every file with
  an effect.
  The whole answer keeps near 40,000 characters. The paste block comes
  first: it gets what the rest leaves besides the component groups (at
  least 24,000), and the groups get what is left after it, the smallest
  described last becoming a count and a call. Over its room, each file
  keeps its first three names and says how many more it has; then files
  past the first 40 are their paths and counts; then the farthest files
  are one count with the call that lists them. The MCP tool has no depth
  argument: an agent always gets the full walk (30 hops). The startup map lists every deployed service by its bare name. The walk is a failure (`failure=true`, the default for a
  datastore or a deployed service; a message destination's failure is
  stale data and is walked as a change): the outcome is what the catch
  does, or that the error passes to the callers, or what fails at an entry
  point (`GET /x fails`, `the program fails`). Code reached across data
  (READS, READS_COLUMN, READS_FIELD, CONSUMES, the value hops) gets no
  error: it `works on stale or missing data`, and its catches stop
  nothing. In a change, a caught call is still a place (it decides what
  its callers see) but stops nothing. A caught call whose handler carries on (anything but
  rethrowing, returning the error, panicking or passing it to a named
  handler) is held back: the walk first reaches everything the failure
  reaches otherwise, then walks on from the handlers, and what it reaches
  only through one is counted under `behind_handled_errors` (`12 places in
  4 files behind DataCacheRedis.get (cache.go:40): they get its fallback
  (falls back to the database), not the error`), not listed. A change
  (`failure=false`) stops at nothing. `view="entry_points"` (CLI and
  library only; the MCP tool answers with places alone, so an agent has
  one answer to report from) keeps the answer below, with the same
  `paste`.

  `group=<id>` (from `groups` or `by_component`) answers with that group's
  entry points instead, `max_entries` from `offset`, and how many remain.

  `guard=<check>` (MCP `guard`, CLI `--guard`, repeatable: one or more
  declarations named as a subject is) answers "what reaches the subject
  without passing through the check": with the subject the protected data
  (a table, a model, a store method), the jobs, commands, notifications,
  search paths and handlers that skip an access, tenancy or feature check,
  which a walk from the check itself never reaches. The walk does not go
  past a declaration that calls a guard (directly, or through an interface
  method that dispatches to it) or calls one of its check wrappers: a
  caller of the guard that the walk from the subject, stopping at the
  guard's callers, does not reach (it checks and returns, so whoever calls
  it checks). Past the subject's own users it follows only code hops
  (CALLS, DISPATCHES_TO, REFERENCES_FUNCTION, fixtures and dependencies,
  REQUESTS, HANDLES, PUBLISHES and CONSUMES, RUNS): what reads data the
  reaching code writes, or receives a value from it, does not reach the
  subject. The answer's `guard` names the guards and counts and lists the
  guarded declarations met. The order of calls inside a declaration is not
  read, so one that calls the guard anywhere counts as guarding all it
  calls. A check applied without a call from the body is seen two ways:
  as a decorator, called or named on a line of the declaration's head
  before its own line (Python, whose head holds its decorators), or on a
  line of the holding class's source written `@...` (TypeScript, the next
  declaration in the class), a decorated class guarding all inside it; and
  as wrapping or route middleware, called or passed on the same line where
  the same code passes a handler as a value (Go's `auth(handler)`,
  `app.get(path, requireAuth, handler)`), which guards that handler.
  Middleware a route reader ties to a route guards its handler: the
  middleware stored on the `HANDLES` link (`middleware`, the declarations
  run before the handler). Go's gin, Echo, chi and Fiber routes take the
  route call's other handler arguments, the `Use` calls on the router
  written before the route (or before the group made from it), and the
  middleware arguments of the groups it is made under (`Group(prefix,
  mw...)`, chi's `With`); Express routes take the route's own middleware
  arguments and the router's `use` calls written before it (a `use` with a
  path applies to the routes at or under it), and, through every app or
  router their router is mounted on (Koa and Hono mounts too), the
  arguments ahead of the router in the mounting `use` call
  (`app.use("/api", auth, router)`) and that parent's `use` calls written
  before the mount that mount no router, with no path or a path the mount
  is under (`app.use(authenticate)`, `app.use("/api", limit)`), each
  resolved where it is written. On directus 249 of its 275 routes now
  carry its `authenticate` middleware (none before): every router mounted
  after `app.use(authenticate)`, not the public ones mounted before it;
  NestJS routes take the middleware a module applies with `consumer.apply(m...).exclude(...).forRoutes(...)` on the `MiddlewareConsumer` from @nestjs/common its `configure` takes: routes named by path (with a `RequestMethod`, or every method; `*` and `:param` as Nest's router matches them, without the global prefix) or by controller class, less the excluded ones, the middleware resolved where the module writes it (a class runs its `use`). On nestjs-realworld 13 of its 21 routes carry `AuthMiddleware.use`, exactly the ones its modules list, and the same holds on MikroORM's rewrite of that app. A JavaScript
  route's handler or middleware written as a name its file does not
  declare (an imported controller's `users.create`, an imported `auth`
  check) is the declaration the SCIP index resolves that reference to,
  following the name on where the index defines it in an exports object
  (`module.exports = { create }`); a name no parsed declaration holds
  (`const create = wrap(async (req, res) => ...)`) has its route handled
  by the file the index defines it in. On the untuned
  node-express-boilerplate, 13 of its 15 routes now carry their imported
  `auth`/`validate` middleware (none before) and each is handled by its
  controller's file rather than the route file. A function a CommonJS
  module exports by assignment (`exports.name = ...`, `module.exports.name
  = ...` at its top level) is a declaration of `name`; scip-typescript
  indexes those names only as locals, so a route's member access to one
  (`homeController.index`) takes the declaration on the line the
  TypeScript compiler gives for the assignment (tsfacts `assigned`). On
  the untuned hackathon-starter, 76 of 101 routes now have their
  controller function as handler (none before) and 25 carry
  `isAuthenticated` middleware; the rest are written in place or are
  library handlers. A FastAPI endpoint
  injecting the check (`Depends(check)`, in its parameters or its
  decorator's `dependencies`) calls it. On the untuned gin realworld app
  every route behind `v1.Use(AuthMiddleware(...))` carries it and the
  registration and login routes before it do not; on the FastAPI
  template, the `item` table is reached past `get_current_user` only by a
  migration and a helper the tests call, and the `user` table by the
  login, password recovery and sign-up endpoints, which are public by
  design. Naming healthchecks' API decorators `authorize` and
  `authorize_read` as guards too cuts its API entry points from 11 to 9
  (the decorated check views drop out); naming immich's `@Authenticated`
  guards the admin route below. Validated on an untuned Django app (healthchecks, guards
  `_get_check_for_user` and `_get_project_for_user`, subject the
  `api_check` table): 92 API entry points reach the table, 11 skip both
  checks, and every one is real by reading the code (public ping and badge
  URLs, API-key views, the user's own project listings, a channel view
  using the channel check), besides management commands, migrations and
  admin actions; 37 guarded declarations were met. On an untuned NestJS
  server (immich, guards the access utilities `requireAccess` and
  `checkAccess`, which the services reach through their base class's
  wrappers): of the asset lookup's callers, 7 guarded declarations stop
  the walk, and 9 entry points still reach it, all real (thumbnail,
  migration, duplicate and storage-template jobs, the job runner's
  completion hook, an admin route checked by a decorator); the album
  lookup is reached unguarded only by the album invite and update
  notification handlers.

  A guarded walk also says where the data goes once it is read
  (`goes_out`): the walk that only reaches the subject stops at code that
  checks, so a value read behind the check and then sent on (an email, a
  message to other users, a request to another service) is invisible to
  it. A second walk from the subject, not stopped at the guard, follows
  the value forward as an ordinary walk does (`value_from`, returns,
  received parameters; see below), and every declaration holding the
  value read from the subject itself (not through another table it was
  written to, or a request it was sent in) is asked where it hands the
  value out of the code: it answers its route with it (RESPONDS_VALUE),
  sends it in a request (SENDS_VALUE), publishes it or writes it to another
  table on a line it holds the value on (PUBLISHES, WRITES,
  WRITES_COLUMN), or passes it to a library the graph records as an
  ExternalPackage and keeps nothing of the result (the call's
  `result_use` is not returned, passed or stored, and no later argument
  or return of the declaration takes a value from its line). A call
  into a logging, metrics, tracing or error-reporting library
  (`observability`) is a way out too (`writes it to logging through
  <package>`): logs and traces leave the process and are read by other
  people, and the answer says how many of the listed ways are such
  writes. The call that reads the value, standard-library and built-in
  calls (the graph does not say which, and most compute or print; so
  standard-library logging is not seen) and the library calls of
  data-access code (code that reads or writes a table: its datastore
  client's, listed as its writes) are not ways out; nor is a write back to
  the subject or its columns. Nor are the calls of test support: code in
  test or mock files, and code only tests run (every caller is test code or
  itself only run by tests, such as shared test helpers outside test
  files), which is also no entry point that opens the code it calls. Nor
  is a call into a library the repository uses almost only from test files
  (nine in ten of the files using it are tests: an assertion or mocking
  library, told by where it is used, not by its name). A
  call into a package the repository builds itself (a `go.mod` module path,
  a `package.json` or `pyproject.toml` name, or a package inside one) is
  its own code, not a library the value leaves through. A Go call's
  trailing result (its error) holds none of the data the call read, so
  checking, wrapping or comparing the error hands none of it on. A library call of a route handler, or of
  code a route handler handed the value to, into a package the route is served through (one the
  route's own place uses: where it is declared or registered) is how it
  answers its request; a call into any other package (an HTTP client, a
  mailer) sends the value elsewhere. A way out skips the check when some
  way the value takes to it does: code reached from the read through code
  that neither calls the guard nor runs only from code that does (every
  caller, in the graph, either calls the guard or runs only from such
  callers; code nothing calls, a route handler or a consumer runs on its
  own). Every way counts, not only the one the walk took first: a caller
  handing it the value on a line it holds the value on, or a callee whose
  result it reads it from. A helper a checked handler and an unchecked job
  both hand the value to holds it unchecked. A reply
  after the check answers the caller the check asked about, so it is only
  counted; every other way out is listed, one line per declaration and
  kind (`file:line name: answers ... / sends it in a request to ... /
  publishes it on ... / writes it to ... / passes it to <package>`), those
  without the check first, at most 40. A Go call given a local's address
  (`Find(&rows)`, `json.Unmarshal(data, &cfg)`, `Scan(&id)`) is an
  assignment to it for `value_from` and `return_sources`, so a store
  method filling its result through a pointer returns what it read; a
  method call on a local that drops its result may store its arguments in
  it (see `value_from` above). On untuned gotify (guard `GetUserID`), the applications
  table goes out without the check only through a migration helper,
  and after it only by deleting the application's messages; the users
  table goes out without it through the user listing route, which an
  admin middleware guards instead. On healthchecks (guard
  `_get_check_for_user`, subject `api_check`) the 24 ways out are 12
  counted replies and 12 lines: the alert email builder, the public ping,
  badge and Prometheus metrics endpoints, the project pages using the
  project check instead, and the alert command and ping recorder writing
  the check to the flips and pings tables. Not seen: values held in an
  in-memory channel or hub that another goroutine or task drains, and
  emails or webhooks sent through the standard library. (Those counts
  predate the reply rule above, which counts a handler only where it
  returns the value or writes it to its response.) On the untuned
  Express RealWorld app, 16 of its 20 routes answer with the article,
  comment, user and tag tables, 10 of them registered over several lines
  with middleware before the handler (6 before `end_line`); the other 4
  answer with a status only (two deletes), read none of them (the root
  page) or only create the row (sign-up). On the gin RealWorld app the 15 answering
  routes are unchanged.
- **A plan step that changes a check opens its ways out** (`plan_session._check_exits`,
  `blast_radius.check_exits`): when a step changes existing code (any op but
  add, on a declaration, not a file or a contract), the data it guards is what
  `same_data` names for it, and the guarded and unguarded walks from each give
  the ways out of the code holding it. The ways out that skip the check become
  places of the plan, kind `exit`, tagged "skips the changed check" with what
  each reads and where the value goes; writes to logs, metrics or traces
  are counted, not made places (the check decides who may see the data, not
  what the code records of it). They are listed one by one in the
  step's answer (not folded into areas), `next` asks for them before re-test
  areas, and a note over a file or area does not settle them: each is decided
  by its own `file:line`. Ways out after the check are counted, not listed. A
  way out written on another file's line (a route's reply where the route is
  registered) is placed at the declaration. Validated on an untuned Django app
  (a lookup scoped to the user: 27 places, 3 s).
  Only a check opens them (`blast_radius._is_check`): code applied as a
  decorator or middleware; or code that writes no data and either stops its
  caller on a decision of its own (it raises, throws, panics or asserts under
  a condition, not when passing on a caught failure, not unconditionally,
  and not because a value it looked up itself is missing:
  `result_use.stops_its_caller`), or whose answer a caller branches on with
  a branch that stops with a failure (it raises, throws, panics, asserts or
  returns a value other than nothing; a flag or getter whose answer only
  picks what to do next is no check) (the
  call, or the names it is assigned to, in an if, loop, conditional or
  assertion condition; in Go the last of several results is the failure,
  so testing it is not branching on the answer, and neither is comparing
  it with nil, None, null or undefined: `result_use.tests_result`), or that
  passes another check's answer on: its own code branches on what a call to
  a check answers, and its callers test its result, a failure test
  included, since its failure is that check's "no" (a loader that returns
  an error when the user may not see the record). A call is found on its
  line in the caller's text whether or not that text begins with the
  definition's decorators, and a method stored as `Type.member` is found
  by its member name, as a call through a value writes it. A formatter or loader the
  checked code also runs is none of these: on the same app a model's
  `to_dict` went from 22 false ways out to none, the user-scoped lookup kept
  its 27. A step on a file or a type that names the declarations it changes
  (`parts`) checks each of them: those that are checks guard together (any
  of them counts as the check), the rest of the step's code does not. A
  step whose ways out could not be read (a timeout on a large repository)
  says so on its line instead of listing none. Each check and each piece of
  data it guards is read in a transaction of its own, so one that runs past
  the limit is named on the line ("where the data of X goes could not be
  read in time") while the others still list their ways out. A
  `getBlastRadius` walk the database times out is read once more under a
  longer limit; when a step's list of places across a contract still cannot
  be read, the step stands and says so. The reads of one tool call share a
  deadline (`call_budget`, 240 s, under a client's usual 300 s tool limit):
  a retry gets only the time left, and a read the call has no time left
  for ends as a timeout the call answers around (a step refused alone,
  data named as unread) instead of the client dropping the whole call.

  The same step also lists, past the check's direct users, the callers its
  decision reaches through what they hand it (`plan_session._deeper_reach`,
  `blast_radius.passed_on_callers`). A caller is met when a call of it
  hands the check, or a caller met before, one of the arguments that
  declaration is asked about (`value_from` at those positions, the
  receiver by `receiver_from`). The walk goes on above a caller only
  through what it hands on from its own parameters (`pN` tokens); a caller
  that picks the value itself (a literal, a lookup of its own) is met and
  ends the path. Through an interface call the declaration runs only for
  values of its own type, so above such a call a caller is met only if it
  uses that type (`SIGNATURE_USES`/`USES_TYPE` to the member's owner): a
  generic handler's callers for other record types are left out. Test code
  is left out. These callers are re-test places (`PASSES_ON`: "hands the
  changed check what it decides on, through X"), nearest caller levels
  first, whole levels while at most 200 places are added; the step line
  counts the places and levels beyond, and `reach` (a number of caller
  levels) on the step lists that many instead. Measured untuned: on a Go
  web service with a generic create/read/update/delete handler the type
  rule cut one check's passed-on callers from 294 to 195 (the handler's
  other record types out); on a Python web app the walk equals the plain
  callers (views are entry points).

  Production code that only tests call is an entry point too (beside the
  tests): a job or framework callback that a test drives is still run from
  outside the graph.

  `completeness` says:
  - whether the depth or size limit cut the walk;
  - how many ambiguous calls list one of the reached declarations as a
    candidate;
  - how many unresolved calls carry one of their names, counted by name;
  - which languages' calls are not all compiler-linked.

- `check_plan(plan)` (`deepthought-graph check-plan --plan PLAN.json`, MCP
  checkPlan) checks a proposed change before any code is written
  (`src/deepthought/planning/check.py`). A plan is a list of typed edits, each
  an `op` and a `target` (anything `get_blast_radius` takes), with an
  optional `id` and `note`. The ops are `change_signature`, `remove`,
  `rename`, `move` and `replace` (the target's users must change; a
  `replace` also names its `replacement`, which its users move to before
  the target goes), `change_behaviour` (they need re-testing), `deprecate`
  (they are listed under `to_migrate_later`, not forced) and `add`
  (recorded, not checked). The plan is checked against one complete
  snapshot and never written into it.

  For each breaking edit, the places that must change are its direct
  dependents over the relations `get_impact` follows; for a contract, also
  the providers that serve it; for a removed handler, also the clients of a
  route or RPC nothing else serves. A place is covered when another edit
  changes it, or a declaration or file holding it; the rest is the
  `scope_gap`, ordered by strongest evidence, then file and line, and its
  first place is the `first_unplanned_break`. Each edit other than `add`
  also gets its retest scope (dependents, files, entry points by role and
  contracts crossed) and `completeness` from `get_blast_radius`.

  A `change_signature`, `remove` or `rename` edit may name the `parts` of
  its target that change (a move or replace takes the whole target): the
  nodes the target CONTAINS (members of a class, interface, struct or
  module) or HAS_COLUMN (columns of a table). Then a dependent that uses
  only parts that stay is not a must-change place: it is counted under the
  edit's `parts.uses_of_parts_that_stay`, by part, and addPlanEdit lists it
  under `retest`, as is one that only names the target's type (USES_TYPE),
  which stays. A dependent that uses a changed part, or uses the target in
  another way no part explains (it calls its constructor, inherits it),
  still must change, so nothing is dropped silently. A
  part name the target does not have makes the plan `invalid_plan` (and
  addPlanEdit answer `unknown_part`) with the parts it has. For an
  outside package, the parts are the library names its users use, as the
  indexers record them on each USES_PACKAGE link (`symbols`, up to 200 per
  link; a user whose list was cut must change): `Connection` matches
  `Connection`, `Connection.query` and `typeorm.Connection`. Without
  `parts`, every user must change, as before. Why: a plan usually names the
  whole thing it changes, so a change to one method of an interface listed
  the users of every method as must-change.

  `verdict` is `gaps`, `not_fully_checked` (no gap found, but a walk was
  cut or calls naming a changed declaration were left unlinked),
  `no_known_gaps` or `invalid_plan` (an edit names nothing in the
  snapshot), and `summary` says it in one sentence. Gap and covered lists
  are cut at `max_sites` (default 50) and always counted in full.

  Through MCP, checkPlan answers in the shared answer format
  (`plan_session.check`): `says` whether the plan misses anything, `edits`
  gives each edit in one line (what it breaks, or its re-test scope with the
  entry points it reaches), `missed` lists each uncovered place as
  `file:line Name: how it uses the change`, grouped by component (`group`
  lists one in full, `max_items` lines per component), then `complete`,
  `next` (the edit to add to the list) and `copy`. reviewPlan's markdown
  lists edits and gap places in the same lines.

- `gate_plan(plan, diff)` (`deepthought-graph gate-plan --plan PLAN.json
  --diff CHANGE.diff [--workspace DIR]`, MCP checkPlanImplementation)
  checks code written for a plan against that plan
  (`src/deepthought/planning/gate.py`). The diff is the implementation against
  the snapshot's source; through MCP, with a workspace configured and no
  diff, it is the workspace's edits since its HEAD commit. Each removed or
  replaced line maps to the innermost declaration of the snapshot that
  holds it, else to its file; an insertion maps to a declaration only when
  it holds both lines around it. A line outside any declaration that the
  snapshot records as a use (a route decorator) maps to the declaration of
  that use.

  `planned_not_done` lists the edits whose target, or a declaration inside
  it, the diff leaves as it was; a contract edit is done when one of its
  providers changes. `done_not_planned` lists changed declarations and
  files no edit changes, with `in_plan_scope` when `check_plan` would have
  listed the place as one that must change. `users_left_unchanged` lists
  the must-change places of breaking edits that were carried out which the
  diff does not touch. `add` edits and new files are listed, not matched;
  changed files the snapshot did not analyze are listed as
  `unanalyzed_files`. With a workspace, `edit_check.check_edit` also runs
  on the diff and its result is under `compiler`.

  `verdict` is `matches_plan`, `diverges` (any of the three lists is
  nonempty, or the compiler found breaks), `not_fully_checked` (unanalyzed
  files, or a compiler check that did not cover every file) or
  `invalid_plan`.

- Plans in rounds (`src/deepthought/planning/loop.py`; MCP editPlan and
  checkPlan), following "Planning is refined in rounds" in `AGENTS.md`.
  `editPlan` makes exactly one recorded change per call: open a plan from an
  intent of any size, add a step (op and target, as for plan sessions), remove
  a step, decide places (`change` or `covered` by a step, by `file:line`,
  file or component; there is no not-affected verdict: places leave the plan
  only when its steps no longer reach them), or revert a commit.
  Each change is a commit (append-only; a revert is a new commit and replay
  skips the reverted one) in the history of the plan's layer
  (`src/deepthought/planning/layer.py`, on `src/deepthought/planning/layers.py`): the
  draft is a `Layer` whose `layer_id` is the plan id, what a person merged is
  `<plan id>@main`, and `Layer.log` holds the commits. The layer's code is
  what the plan proposes: changed copies of the code steps change and of
  places decided change or covered (`plan_change`, `plan_verdict`,
  `plan_steps`, `reason`), tombstones (`deleted`) for what steps remove, new
  nodes for what they add, the copies' links (stored as `LAYER_<type>`),
  and `(:Decision)-[:ABOUT]->` code for decision documents. The shared snapshot
  is never written. A checkout (`src/deepthought/query/checkout_cypher.py`) reads
  the snapshot with a layer chain applied; raw queryGraph on a repository
  that has layers reads the snapshot alone through the same rewrite. Each answer lists what the plan newly
  reaches with no decision, coarse first; `checkPlan` lists what changed since
  the last check (newly open places, newly contradicted or stale decisions,
  one line of counts) and `checkPlan(report=true)` the whole plan with
  `plan_places` for the final report. Contradicted decisions are (covered by a step that does not
  reach it) and stale ones (places no
  longer reached). Decisions follow their code to a newer snapshot. Each decision records a fingerprint of the code it was made on (`src/deepthought/core/code_identity.py`: the declaration's text without its shared indentation, blank lines, trailing spaces or its own name, so the rule is the same in every language). When the code at its `file:line` is gone or is other code, the decision moves to the one reached place holding the same fingerprint that is new since the decision (a declaration that already existed then, such as an identical twin, is never followed to); without one, to the reached place with the same name in the same file, else the only one with that name. Moves and renames are reported under `moved` (`old -> new (use renamed use_helper)`). Steps follow their code the same way: a step added on an earlier snapshot whose target is no longer there under that name (renamed, moved, or a `file:line` now holding other code) is pointed, in memory, at the same declaration on the newer snapshot (the same qualified name, else the one new declaration of the same kind with the same fingerprint); the stored step is unchanged, and the move is reported under `moved` as `step e1: old -> new`. On httpx commit 41597adf, steps on `obfuscate_sensitive_headers` and `parse_header_links` (moved from `_utils.py` to `_models.py` with a `_` prefix) follow to `_obfuscate_sensitive_headers` and `_parse_header_links`, and their callers' decisions follow down the file. A decision is stale only when its code's text changed (`code changed since the decision`), other code took its place (that code is open again), or it is no longer reached; ambiguous ones stay stale. Measured on refactoring commits of four untuned repositories (httpx, bubbletea, hono, full-stack-fastapi-template; 320 commits): of 1,339 declarations whose name vanished, 809 were followed to a unique new declaration (44 of them renames, all checked by hand as the same code), 41 were ambiguous, and for all 266,000 kept declarations the fingerprint changed exactly when the text did. A plan evicted from memory is rebuilt from its commits.
  A place a step makes a must change stays in the plan: the step says it
  changes, so the answer names the forcing step and its mechanism; to take
  it out, narrow the step
  (`parts=[...]` or a weaker op) or remove it, after which what no longer
  depends on it drops to re-test. (An earlier rule also reached every user
  of a library whose name a word of the intent matched. It was removed: an
  intent names the libraries it keeps as often as the ones it replaces
  (hatchet runs named protobuf, 1,300 users, while saying "preserve
  protobuf"), so on hatchet and grafana it added 900 to 2,000 places the
  change never touches, and agents settled them by deciding the whole
  library not affected, losing more than it found: TD1 62.75/97 with it
  against 69.5 without. A step on the library reaches its users.)
  `checkPlan` also reads the plan's layer for contracts it changes (the
  Contract node itself, or a handler or client link to it, as in
  `layer_checks.contract_changes`) and lists under `contracts_changed` each
  one whose other-side users the plan neither changes nor clears.
  CLI: `plan-export` (every reached place with its verdict or "open";
  `--format places` prints the plan as its answer: what its layer adds,
  changes or deletes and the places decided change or covered, then the
  places still open, grouped by file),
  `plan-log`, `plan-diff --base main --head draft`, `plan-merge --person`.
  The viewer reads the same history (`GET /api/plan/history`), and with
  `view --allow-merge` a person merges from it (`POST /api/plan/merge`, JSON
  from the viewer's own loopback page only). Agents have no merge tool.

- Plan overlay (`src/deepthought/planning/overlay.py`): a plan says what the code
  should become with five general moves on any node the graph holds or any
  link between two: add, remove, modify (name, location, signature or
  behaviour), link and unlink. rename, move, change_signature,
  change_behaviour, deprecate and replace are shorthands. The overlay never
  edits the code graph: the proposed changes are the plan's layer (a changed
  copy, a new node or a tombstone, with the links a step adds or removes). Impact comes from the plan-session walk of each change; the
  overlay's own checks flag a new link to code the plan removes or renames, a
  link to remove that the code does not have, and an added name already
  taken. The merge gate (`plan-conform --plan ID --snapshot AFTER`) compares a
  newer snapshot with the overlay: each change done or missing, plus the
  declarations added or removed that the plan did not propose (tests left
  out, reported as unplanned). A modification that leaves the node's graph
  facts unchanged is reported as missing with a note that a body edit may not
  show. The gate also checks every place the plan holds a verdict on
  against its declaration text in the newer snapshot (`plan_verify`):
  a place decided change whose text is unchanged is missed
  (an open place in a file the plan changes counts as a change, as in the
  final answer), and changed declarations no verdict names are unplanned,
  by file. Declarations match by file and name; same text found elsewhere
  counts as moved, not changed. Every plan text uses the shared words of `docs/plan-vocabulary.md`:
  why a place is in the plan (planned, must change, re-test), the decision
  (open, change, covered), proposed code (+ add, − remove,
  ~ modify, → link, ↛ unlink), after the code exists (done, missing,
  unplanned), and the warnings contradicted, stale and moved.
  Proposed code also changes what classes hold, read from the graph's own
  fields (`Field` nodes, `USES_TYPE`, `READS_FIELD`, `WRITES_FIELD`; the same
  for Python, Go and TypeScript): a link from a member of a class to a
  member of a type the class holds no field of, names in no signature and
  calls nowhere makes the class (or what writes its fields) a must change,
  "C holds no T: it must take one"; a field whose every reader the plan
  removes, and what writes it, are must changes too.

- Plan decision documents (`src/deepthought/planning/docs.py`): `editPlan`
  with `document` records why a plan changes what it changes: `title`,
  `context`, `rationale`, `constraints`, `acceptance` (criteria that say it
  is done), `about` (code, named as for a step target) and `steps` (the
  steps it motivates), with a `status` (proposed, accepted, superseded,
  rejected). Each version is a plan commit of kind `document`, so documents
  share the plan's history, revert and branches; a revision names the
  document's `id` and changes only the fields given. The documents in force
  are written as `Decision` nodes of the branch's layer (markdown, status,
  `steps`, `stale`), `ABOUT` the code on the plan's snapshot; on merge they
  are written on main too and stay as decision history. An
  anchor is the code's qualified name (a file's path) plus a fingerprint:
  the digest of its own text where the index recorded one
  (`source_sha256`, `file_sha256`), otherwise its properties other than
  positions, its outgoing links and what it holds. A document is stale when
  code it is about is gone or its fingerprint changed on the plan's
  snapshot, or a step it motivates left the plan; code that only moved is
  not. `checkPlan` lists newly stale documents (`stale_documents`);
  `plan-export --format markdown` prints the plan as a design document
  (decisions with stale flags, steps, places by verdict, history). Names the
  snapshot does not hold are kept as code the plan adds and never go stale. A declaration's anchor also records its code fingerprint (`code_identity`), so code renamed or moved to another module is found again on a newer snapshot: the one declaration of the same kind, new since the document's snapshot, holding the same code; the document then concerns it and is not stale. Checked on httpx commit 41597adf (utilities moved from `_utils.py` to `_models.py` with a `_` prefix): a document about `parse_content_type_charset`, `is_known_encoding` and `primitive_value_to_str` stays current and concerns `_parse_content_type_charset`, `_is_known_encoding` and the unchanged `primitive_value_to_str`.

- Contract checkers (`src/deepthought/planning/contract_checks.py`): a proposed
  change to contract files is checked by the standard tool for its format.
  Protocol Buffers: `buf breaking` with the FILE rule set (buf's default),
  on images protoc compiles from each side with the include roots contract
  extraction uses. OpenAPI 3 and Swagger 2 documents: `oasdiff breaking`,
  keeping ERR and WARN findings; a removed document removes every operation
  it declared. The sides are the workspace and the workspace with the diff
  applied (with no diff, the workspace's edits since HEAD and HEAD). Each
  break is placed on the element it is about: the innermost declaration of
  the new file whose source span holds buf's line, or, for a deletion buf
  reports on the enclosing declaration, the elements the old side has under
  it and the new side lacks; for OpenAPI, the operation oasdiff names. The
  graph nodes follow (`GrpcMethod` by full name, `ProtoMessage`,
  `ProtoEnum`, `ProtoField`, `HttpRoute` by method and path under the
  document's base path), and a break is covered when a plan step resolved
  to the element, a declaration holding it or its file. `checkPlan(diff=...)`
  and `plan-check --diff FILE | --own-edits` list `contract_breaks` with the
  covering step or "no step covers it"; the plan gate (`gate-plan`,
  checkPlanImplementation) adds `contracts` and reads a break no edit plans
  as divergence. buf (v1.61.0) and oasdiff (v1.42.0) are pinned in
  `bufcheck/go.mod` and `oasdiffcheck/go.mod` and built into the cache with
  Go (`DEEPTHOUGHT_BUF`, `DEEPTHOUGHT_OASDIFF` name prebuilt binaries); a
  checker that cannot run is reported and the result marked incomplete.

- Architecture rules (`src/deepthought/planning/arch_rules.py`): a rule forbids
  links from one set of graph nodes to another. A set is a selector of
  `path` (globs on the node's file), `component` (component name or root),
  `label` (node labels) and `name` (globs on the name); every key given must
  hold, any value of a list may. `via` lists the forbidden link types (by
  default every link but containment), `hops` (0 to 4) lets the source
  reach the link through calls, and `except` exempts sources. Rules name the
  person's own paths, components and labels; the engine knows none. They
  are kept per repository as `ArchitectureRule` nodes (`rules-set
  --repository-id R --file rules.yaml`). `rules-check --snapshot S` lists
  violations by rule (source with file and line, the link, the target, and
  the call it goes through), records an `ArchitectureCheck`, and reports
  drift against the last other snapshot checked with the same rules, or
  `--baseline`: violations added and gone. Plans are checked against the
  same rules through the links they propose: the overlay's added links
  (from where added code goes) and the links code the plan moves keeps from
  its new place. `editPlan` answers `breaks_architecture_rules` for the
  steps just added and `checkPlan` lists newly broken rules.

- Plan sessions (`src/deepthought/planning/session.py`; MCP openPlan,
  addPlanEdit, dropPlanEdit, getPlan) build a plan one edit at a time and
  answer each edit at once. `open_plan` pins a session to one complete
  snapshot. The MCP server keeps sessions for the life of its process, not
  of one client connection, since it opens a fresh service per connection.
  Why: a client that dropped its connection mid-plan (a hatchet plan run)
  reconnected to "no open plan session" and lost its plan before the final
  review. `add_edit` resolves that edit, reads its direct dependents and
  the calls naming it that no rule linked, and caches them; coverage is then
  recomputed from the cache, so an edit costs one bounded read and no walk.
  Answers follow the shared answer format (below): `says` (the edit as
  resolved and what it breaks, in places and files), `plan_now` (what the
  whole plan must change and how much its edits cover), `must_change` (the
  places this edit adds that no edit covers), `now_covered`, `reopened`,
  `retest` (direct users of a behaviour change; `check_plan` gives the
  transitive scope) or `to_migrate_later`, `step` (where the top-down walk
  stands: contracts and services, then files and components, then
  declarations), `complete` (whether every use was seen, and what to grep
  if not), `next` (one call to copy, `addPlanEdit(op=..., target="file:line")`)
  and `paste` (the places as `file:line Name` lines to paste into an answer,
  at most 300, then the call for the rest). An unknown target answers
  `did_you_mean`: declarations, contracts and packages whose names hold the
  target's words, contracts first, tests last. `drop_edit` answers with
  what reopens. `plan_status` (getPlan) returns the whole plan: its edits
  one line each, what is still `open`, `complete`, `next`, `paste` and
  `plan`, the edits as `check_plan` and `gate_plan` take them; `group`
  lists one component in full. A breaking edit on a gRPC method also
  changes the code a gRPC generator writes for its service (in generated
  files: every declaration whose name carries the service's name, such as
  its client and server types, constructors and registration, whatever the
  generator calls them, and that method's stream types), so their users
  must change too. Why no list of suffixes: a fixed list of what each
  protoc plugin names its types fits only the plugins it lists. `next`
  never points at generated code, which is regenerated. Places in
  tests are listed apart by file (`tests`), like generated code.
  A plan's title starts nothing: matching its words to contract and
  library names led runs to code the change does not touch (a plan to
  cap list sizes was sent to unrelated tables and calls named after the
  same word), and the start a change needs comes from its steps.
  An edit's re-test list (a behaviour change's users, or the users of a
  target's other parts) comes with `retest_paste`: every one of those
  places, one per line, and a cut list points at it. Why: the cut list
  pointed at getPlan's group, which lists the plan's open places, not an
  edit's re-test places; on twenty a behaviour change of the workflow
  version entity showed 40 of 79 users, and runs left out the 9 records
  hooks behind the cut.
  A remove, replace or move edit whose target holds declarations (a
  class, interface or module, through CONTAINS, or a file, through
  DEFINES) names them on its line:
  "remove Listener (…) with its 7 members (handleCreated, …)", up to 12
  and a count past that. Why: on twenty a plan that removed a listener
  class said only "remove" it, and answers written from the plan left
  out the seven methods that go with it.
  A change_signature edit on a field (its type changes) lists the fields
  its value is copied into (COPIES_FIELD) as places: "holds a copy of
  total". Other edits don't, since the copy site already reads the field.
  Why: a copy holds the same datum, so its declared type changes with the
  source's, in any language the copy rule parses.
  A replace edit whose replacement is already in the snapshot, and taken
  by at least one constructor (`constructor`, Python's `__init__`: how
  dependency injection hands a class what it uses, Nest and Angular
  providers, a Python class built with its dependencies), also lists the
  constructor of each class whose code uses the target: its own, else the
  nearest one it inherits (INHERITS_FROM, up to 3 levels), unless that
  constructor already takes the replacement. It reads "its class uses
  Task: inject the replacement here, as its users do (through
  TaskRecord)". A class whose constructor takes nothing (a static helper,
  a mapper) is left out, and so is a replacement no constructor takes or
  one the plan adds. Why: in traced runs that replaced an ORM entity with
  one of another layer, the methods using the old entity were found but
  the about 18 constructors that had to inject the new one were not; the
  graph reached the methods, never the constructors. On the untuned
  nestjs-boilerplate, replacing UserEntity with UserSchemaClass lists
  UsersRelationalRepository's and UserSeedService's constructors, the two
  that take UserEntity today; Go's NewX constructors are functions, not
  read yet.
  A method that implements an interface method and calls through it to
  the next implementation (a cache, decorator or authorization layer, an
  override calling its base) is a wrapper. Every edit but a remove on
  another implementation of that method lists the wrapper as a place:
  "implements the same method as X and calls through to it". In
  getBlastRadius places the wrapper reads "wraps X: implements it and
  calls it" and sorts with the places where the change crosses in,
  instead of being counted as a caller that only passes the change on.
  Why: a Go plan changing a store method's behaviour never showed its
  cache layer, which reached it only through the interface method (two
  hops) and then counted as plumbing. Wrappers found by the rule: 53 on
  gitpod, 10 on immich, 3 on vikunja, 1 on wild-workouts.
  A wrapper that caches the method it wraps changes what it keeps, so the
  code clearing that cache changes too (KEEPS): getBlastRadius lists the
  other readers of a field the wrapper keeps the result in ("uses what X
  keeps of the method it wraps") and stops there, not at their callers.
  The kept field is one of the wrapper's type's fields, or a field of what
  one of them holds (a root store's caches), that the wrapper reads both
  before the wrapped call and on a call after it taking the wrapped
  call's result (`cache.Set(id, result)`), or in the promise callback the
  statement returning the wrapped call runs; and the wrapper returns
  before the wrapped call with a value (what the cache found), not only
  constants or an error. Left out: a field holding the wrapper's own
  container (a root store whose field holds the wrapper), the field the
  wrapped call goes through, and readers that are themselves wrappers
  (each method of the same layer). Why: in traced runs a Go store change
  listed its cache layer's method but never the code invalidating the
  cache it fills. On an untuned TypeScript caching repository the
  repository's `find` and `findOne` list its `invalidateCache`; an
  authorization layer of 1,977 wrappers (its authorizer read before and
  after each call) and nine other repositories gain no place.
  A change_signature or rename edit on a method lists every method a call
  to it dispatches to (DISPATCHES_TO: an interface method's
  implementations, a method's overrides) as places: "implements
  Store.Get". A remove or a behaviour change doesn't. Why: they declare
  the same signature, so a wrapper or second store implementing the
  interface changes with it; before this only IMPLEMENTS links from an
  implementation reached them, and Go's type checker and the TypeScript
  checker record implementations as dispatch. On four untuned repositories
  (two Go, two TypeScript) a changed interface method now lists the 2 to
  196 implementations it left out before. In Go a type satisfies an
  interface by its methods alone, so a one-method interface (Name()
  string) lists every type with that method: a type assertion to the
  interface stops matching any of them that keeps the old signature.
  A change_signature or change_behaviour edit on a field that holds a copy
  of another field's value (a converter's `dto.Name = row.Name`) also
  answers `copied_from`: the other readers of the copied-from field, by
  component, up to 8 lines each, tests left out, besides the code making
  the copy. They are a hint, not places the plan takes: they change only
  if the copied datum itself does. A source field copied into more than 3
  fields is a key many records refer to (an id) and is left out. Why: in
  traced Sol runs on a Go repository every missed place read the stored
  value an API field is converted from; the agents opened the converter
  but never walked back to the source's other readers. On the untuned
  wild-workouts (Go) the hints name the HTTP handlers reading the same
  posted or stored values; on nestjs-boilerplate (TS) the other mappers
  and services reading the domain field (User.provider: 8 places, all
  real). Before the key limit vikunja's User.ID listed 384 readers.
  A name part is what a package name splits into at `@ / . _ : -`, so
  "grpc" matches grpcio and @grpc/grpc-js. Why: with a plain substring
  match, "mirror" in a twenty plan title listed four prosemirror
  packages, and the start reminder repeated them.
  With `group`, getPlan's and checkPlan's `paste` holds that group's
  places, every one; without it, every place, one per line up to 300 and
  one line per file past that (`answer_format.paste_by_file`). reviewPlan's
  `paste` is the whole plan, one line per file: each edit's target and the
  members a remove, move or replace takes, every forced place whether
  covered or open, and every place an edit leaves to re-test; its markdown
  puts that block first. Why the whole plan: the paste used to hold only
  open places, so a plan that covered them ended with no list, and runs
  dropped 42 to 59 places the tools had shown (mattermost, 139 edits).
  Why the first per-file block: the paste ignored `group`, so an
  agent asking for each component got the same first 300 places every
  time, called getPlan 13 times and wrote its own summary.
  reviewPlan's JSON answer reads like the rest: `scope` and `says` in
  words, the edits as lines, `places` (every forced place by component,
  each group cut at `max_elements` with the call for the rest), `paste`
  (every place, one line per file) and `complete`; no qualified names,
  no `verdict`. Why: on twenty an agent's JSON review was 131 KB of site
  records opening with `"verdict": "gaps"`; shown 46 of the answer's
  places, it wrote 6 it had "confirmed" and called its list incomplete.
  The plan's coverage line reads "N place(s) change with the plan: edits
  name X, the other Y are listed". Why: on twenty a run ended "8 of 115
  forced places not covered" and the agent refused to list the places
  shown. Unlinked calls by a changed declaration's name are always
  counted, however many declarations share that name: no count of
  declarations decides that a call is not one of them.
  addPlanEdit takes `targets`, one edit per target in one call (read at
  once; `added` lists each, `must_change` and `paste` hold every new
  place), and `next` says so when an edit adds more than one new place.
  Why: on Sol twenty runs made 80 to 106 addPlanEdit calls, one per place.
  addPlanEdit also takes `edits`, several edits of any ops in one call
  (each as for checkPlan), and answers briefly: the edit ids `added`,
  `not_added`, `new_places`, `open_places`, `complete` and `next`; getPlan
  lists the open places. Why: traced Sol runs added edits of different
  ops one call each and got the whole open list back every time.
  Removing, moving, replacing or renaming a target also lists up to four
  other declarations or contracts with the same name in any case ("also
  named alike: Task (class, entity.ts:1); target one of these if it is
  what changes"). Why: on Sol, twenty runs that replaced the table
  `workflowversion` broke 4 places and found 40 to 49 of 98; runs that
  replaced the same-named object broke 114 and found 60 to 61. A table,
  the object stored in it and the class holding its records often share
  a name in any ORM.
  The grep-the-unlinked-calls step and the "list every place" step also
  say to add the found edits in one addPlanEdit call with `targets=[...]`.
  Why: four Sol twenty runs still made no batched call; `next` there
  repeated the grep step dozens of times without naming `targets`, and
  agents added one edit per grep hit.
  addPlanEdit and dropPlanEdit give each blind-spot step once: the grep
  step names the next four unlinked names each time, and once every name
  was named (or the ambiguous calls were pointed out) `next` moves on to
  the open places; getPlan and reviewPlan still name every blind spot, and
  completeness still counts them. Why: on a Sol
  twenty run the same grep step came back on 60 of 101 addPlanEdit
  answers, because adding edits never links the calls it asks about.
  Unlinked calls count against an edit only by the names of callables it
  changes: not a field, type alias, interface, enum or namespace, and not
  `constructor`. Why: on twenty a change to a service's constructor and
  an entity's `id` field set `next` to "Grep for calls named constructor,
  id" for the rest of the plan, over calls that could not be theirs.
  Removing, moving or replacing a table also changes the
  entity class that maps to it, with its members, so what uses
  that class is forced too. Why: on twenty "replace workflowVersion" (the
  records object `openPlan` starts at) forced nothing, since code uses the
  object only through `WorkflowVersionWorkspaceEntity`; one run took that
  as the whole plan and listed 2 of 98 places.
  The planner holds no rule fitted to one repository or framework: it
  follows the graph's links (who uses, who serves, a table and the class
  mapped to it, generated code named for a service) and nothing else.
  Removed as special cases fitted to single examples: forcing the
  constructors of classes that use a moved store (from twenty), pointing
  `next` at "rpc" libraries when a gRPC method is replaced (from hatchet),
  and a note on tables no class maps to (the same-name list below covers
  it). Why: a rule built from one example scores on that example and
  nowhere else; the benchmark must measure the graph, not the rules.
  The places an edit forces are part of the plan, not a fault in it: the
  answers say how many the edits name and how many more must change with
  them, each listed, and the review's section is "Places the edits force
  to change", under a **Scope** line ("every place the plan changes is
  listed below") where the markdown said "Verdict: gaps", which agents
  still reported as a plan with gaps. Past 20 such places `next` says to put every listed line in
  the plan and to add an edit only where a place's own change reaches
  further. Why: on hatchet's gRPC-to-ConnectRPC migration the tools listed
  78 of the 97 places to change, but read as "the plan misses 689 places,
  709 still open" the agent called its plan unfinished and reported 7.
  Sessions live in the serving process, at most 32, oldest dropped first. The MCP instructions and the
  `plan-a-change` prompt give the workflow: contracts first, then
  components, then declarations, closing each layer before the next.

- The shared answer format (`src/deepthought/query/answer_format.py`) is how
  graph and planning answers read, so an agent reads them as it reads grep
  or a file. A plain opening sentence; then every place, one line each,
  `file:line Name: how it is touched, outcome` (`calls DurableTask`,
  `implements V1DispatcherServer`, `uses package google.golang.org/grpc`,
  `serves GET /api/x`), grouped by component (a component that spans many
  directories splits by directory), largest first, ordered by mechanism
  (shared resources, contracts served or called, implementations, calls,
  types and fields, packages, settings). Generated code (`File.
  generated_by`) is listed apart by file, to regenerate. Places that only
  pass the subject on, and lines past a group's cap, become a count with
  the call that lists them, never dropped. Then `complete`, one `next` and
  `copy`. Counts are in places and files; names are short, never qualified
  names, relation types or ids, except an id the agent passes back.

- `review_plan` (`src/deepthought/planning/review.py`, MCP reviewPlan) reviews a
  session or a plan file: `check_plan`'s verdict, coverage per layer, the
  scope gap, blind spots with the unlinked names, each edit's re-test
  scope, the plan by component (nearest package of each edited or gap
  file) with owners from the workspace's CODEOWNERS (last matching rule
  wins), and risks, each with its rule: `no_expand_step` (a breaking edit
  whose users reach it across a contract or store, in a plan that adds
  nothing, unless it is a `replace` whose replacement the snapshot already
  holds), `weak_evidence` (gap places on name or pattern matches),
  `blind_spot` and `component_without_edits`; and `waves`. With no
  breaking edit across a contract or store the plan is one change.
  Otherwise its edits split into expand (additions, deprecations and edits
  that touch neither side), migrate (edits that move users across the
  contract, one shard per component with its owners, and a count of users
  no edit moves yet) and contract (the breaking edits, with the edits on
  their own side of the contract). `format="markdown"` renders it as a
  design-doc section.

All three take `--max-depth` (1 to 5, default 3) and an optional evidence filter
that limits which edges may be crossed. Each dependent is listed once, with
the declaration or file it reaches in the change set, its depth, the edges of
its path (type, edge ID, evidence type, rule ID, the edge's `line`, and the
declarations it joins, `from` and `to`, described as call sites describe
their caller) and the path's evidence, which is its weakest edge. The
dependent itself carries its line span, `signature` and `top_level`, and
`lines`: the lines of every edge it starts toward the change on any path
(each call it makes that leads there), sorted. When several paths reach a dependent, the one with
the strongest evidence wins, then the shortest, then the first by edge IDs, so
the answer is the same on every run.

Each dependent also says what the change asks of it. `impact` is `direct`
when any one-hop path reaches it (it names the changed declaration or file
itself, so a signature change may need an edit there, even when its
strongest path is longer) and `transitive` otherwise (its behaviour may
change, so it needs re-testing). `action` refines that for the kind of
change. In `get_impact`, `change` (`--change`, MCP `change`) is `signature`
(default: the declaration's parameters or results change, so one-hop
dependents `must_change` and the rest `retest`) or `behaviour` (only its
body changes, so every dependent is `retest`). In `get_contract_impact` the
change is to the contract's messages: a dependent `must_change` when it uses
the contract itself (one hop: a client, or a caller of a provider that
carries the messages) or reaches it only through declarations that each
have a `CARRIES_MESSAGE` edge to it, since it builds or reads those
messages; it is `retest` otherwise when the contract has `message_types`
(the types are known, so a wrapper that hides them shields its callers),
and `unknown` when it has not (no type facts for that contract yet: HTTP
routes, GraphQL fields, message destinations, tables, and gRPC methods with
clients or handlers outside type-checked Go).

For a database column (`DbColumn`) the change is to the column itself
(renamed, dropped or retyped). Its providers, the change set, are the
migration files that declare it and the code whose SQL writes it
(`WRITES_COLUMN`); the code whose SQL reads it (`READS_COLUMN`) `must_change`,
and every caller of a reader or writer is `retest`. Paths through the
column's table are not followed, since they say nothing about the column:
code that reads only other columns is not affected. Code that reads or
writes the table where the statement's columns did not all resolve (no
`columns_resolved` on its READS or WRITES edge: SQL sqlglot does not parse,
a name that is no column of the table, JPQL, MyBatis, ORM calls) and ORM
classes mapped to the table are listed under `unresolved_users` (absent when
there are none): whether they use the column is not known. Foreign keys that
name the column are not yet followed column by column.

A column also reaches the payloads that hold it. The class or struct whose
field is the column `MAPS_COLUMN` it (the declaring class: an abstract
Django model, a SQLModel base, a GORM struct a model embeds). A type that
an HTTP route or message destination `CARRIES` and that is, or extends,
such a class is in the change set, but only as a payload: the route or
destination is a dependent at one hop and `must_change`, its clients
(`REQUESTS`, `CONSUMES`) `must_change` too, and their callers re-test. The
type's other users (code that constructs or converts it) are not reached
through it. A payload that holds the model as a field (`data:
list[ItemPublic]`) rather than extending it is not followed yet.

For gRPC methods in any language an index covers, the messages also come
from SCIP: the GrpcMethod node has protoc's `request_message` and
`response_message`, and each client's stub call (the CALLS edge from the
REQUESTS edge's declaration at the same line, to the method as written)
reaches the generated stub method, whose `SIGNATURE_USES` edges name the
message declarations (those named like protoc's types; `DeepPartial` or
`Metadata` beside them are not messages). A declaration whose signature
names one carries the messages as a `CARRIES_MESSAGE` edge does, and the
messages are known when every client's stub names one and every provider's
signature names one too. So a TypeScript client against grpc-tools'
generated `*_grpc_pb.d.ts` is decided like a Go one (other generators are
not checked yet); an untyped client (plain JavaScript, a
`proto-loader` client, Python's generated `*_pb2_grpc.py`, whose stub
methods are attributes) leaves the method `unknown`. `source_roles` lists `test` and `example`
by path (`deepthought.core.source_roles`: directories such as `tests/`,
`__tests__/`, `spec/`, `testdata/`, .NET `*.Tests/` projects,
`examples/`, `samples/`, Go's ignored `_examples/`, Maven's `src/test/`, and
test file names such as `*_test.go`, `test_*.py`, pytest's `conftest.py`,
Django's `tests.py`, `FooTest.java`,
`FooTests.cs`, `*.spec.ts`; other directories such as `benchmarks/` stay
unclassified), and `generated` when the dependent's File has `generated_by`
(see "Generated files"); `exclude_roles` (`--exclude-role`, repeatable) leaves those
dependents out in the query itself, before paging. Direct dependents come
first, then by depth, evidence and name; a response that exceeds its byte budget or its limit drops whole
items, says it was truncated and gives `next_offset`, where the next page
starts (`--offset`, MCP `offset`; a snapshot does not change, so pages do not
overlap or skip). Component impact pages the same way. The answer is a lower bound: dynamic dispatch, reflection,
unanalyzed files and relations no tool records are not seen, and a
`name_matched` path is only as good as its weakest name match.

`tools/check_impact.py` writes a workspace to Neo4j and compares `get_impact`
for a sample of declarations with a breadth-first recomputation over the
tool's own output that never reads Neo4j. Every compared seed matched exactly
(same dependents, depths and evidence) at `--max-depth 5`: 2,742 Django
5.1.4 declarations (every fourth; 3,213 dependents) and 925 of the 937 in rxjs 7.8.1 `src/` (627
dependents). 7 and 12 seeds with more than 100 dependents or 64 KB of output
were truncated and not compared.

### What an edit breaks

`deepthought check-edit WORKSPACE DIFF` (`edit_check.check_edit`) answers
what a proposed edit breaks from the language's own type checker, not from
the graph. Missing in both the original and the port until now. The unified
diff is applied with `git apply` to a scratch copy, and the checker of each
edited language runs on an unedited copy and on the edited one:

- Go: `gocheck/main.go` type-checks every package of each module that holds
  an edited file (and each workspace module whose go.mod requires one of
  them), with its tests, from source with go/types, after downloading the
  module's dependencies through a copy of its go.mod. `go build` and `go vet`
  stop at a package with errors and never check its importers or its tests,
  so an edit that breaks a caller in its own package would hide every other
  break; go/types returns the package as far as it typed it and importers are
  checked against that. Go files in directories no build reads (`_examples`)
  are listed in `unchecked_files`.
- TypeScript and JavaScript: `tsc --noEmit` of the nearest tsconfig.json of
  each edited file (a solution file's references instead) and of every
  project that references one of those, through a wrapper config beside the
  project that extends it. The compiler is the project's installed
  typescript, else its locked or declared release installed into the cache
  with `npm install --ignore-scripts` (`DEEPTHOUGHT_TYPESCRIPT` overrides).
  A `compilerOptions.types` entry that is not installed would stop tsc
  before it checks any file, so it is left out and named in the check's
  `notes`. A package the project's `extends` chain names that is not
  installed is installed into the cache and linked into the scratch copy.
  An error in a config file stops tsc before it checks any file, so it fails
  the check.
- Python: `pyright --outputjson` over every Python file under the nearest
  project (pyrightconfig.json, pyproject.toml, setup.cfg or setup.py), else
  the workspace, with the project's settings: a configured `include` often
  leaves out tests and examples, which call the edited code too
  (`DEEPTHOUGHT_PYRIGHT`, else `pyright` on PATH, else pyright 1.1.409
  installed into the cache).

A diagnostic only the edited copy has is a **break**, reported at its line in
the unedited source with the innermost declaration that holds it (Tree-sitter,
the same names as graph Symbols) or `(top level of file)`, so it can be
joined to the graph by file and line. Diagnostics on lines the edit wrote are
`edit_diagnostics`: mistakes in the edit, not code it breaks. Existing errors
(missing dependencies, a broken file elsewhere) appear on both sides and
cancel. A check that cannot run is `unavailable` or `failed` with its reason,
and the report is then not `complete`; files in other languages are listed in
`unchecked_files`. Exit codes: 0 nothing breaks, 1 breaks, 3 a check did not
run, 2 invalid input or a diff that does not apply.

The report never reads as "no breaks" for an edit that was not checked.
`verdict` is `breaks`, `no_breaks` (every edited file was read by a checker
that ran) or `not_fully_checked`, and `summary` says it in one sentence that
names each unchecked file and why. `files` gives, per edited file, whether a
checker read it (a file its nearest tsconfig.json does not include, from
`tsc --listFilesOnly`, is not checked) and which of its imports did not
resolve. A tsc run whose standard library did not load (TS2318, TS2468,
TS2583-TS2585, TS2697, TS2705: no `Promise`, typically a missing extended
config) types nothing, so it fails the check. New diagnostics caused by what
the checker could not find are listed under `environment`, apart from breaks
and edit mistakes: a bare package import that is not installed and is no
`paths` alias (TS2307/TS2792), missing type definitions (TS2580-TS2593,
TS2688, TS7016, and a test runner's other globals in a file tsc says lacks
its types), a Python import of a package that is not the workspace's own
(`reportMissingImports`), a Go package the checker could not import.

The checker sets up what it needs. With no `node_modules` from a TypeScript
project up, the workspace's dependencies are installed into the cache as its
lockfile pins them (pnpm, yarn or npm by lockfile; `npm ci`, scripts never
run), keyed by the manifests' content, and linked into both scratch copies;
a failed install is kept and reported. The workspace's own packages (a
monorepo's `packages/*`) are linked by name to the copy's own directories,
so a tsconfig extending a sibling package resolves without a registry and
the edited copy sees edits to sibling packages. Pyright resolves imports
through `DEEPTHOUGHT_PYTHON`, else a virtual environment (`.venv`, `venv`,
`env`) in the project or the workspace.

With a graph behind the MCP server, `same_calls` lists, for each function a
changed line calls, the calls of it the edit leaves as they were: caller,
file, line, `same_file`, and `identical` when the line reads as one of the
changed lines (whitespace aside), from CALLS links and the callers' analyzed
source. A function is listed when an unchanged call is in the edited file or
identical, or when it has at most ten calls. `checkEdit` takes
`format="text"` (default from `DEEPTHOUGHT_QUERY_FORMAT`) for short lines,
verdict first.

`edit_check.check_working_copy` checks edits already made in place: the
diff is the working copy against its git HEAD commit, new files included
(`git add -A` into a scratch index, so the repository's own index is not
touched; `node_modules` is left out), and the unedited side is the working
copy with that diff taken out again. A work tree whose git directory is
elsewhere is read with `git_dir=`. The MCP server serves both as `checkEdit`
when it has a workspace (`DEEPTHOUGHT_WORKSPACE`, with
`DEEPTHOUGHT_WORKSPACE_GIT_DIR` for a separate git directory): with no diff it
checks the working copy's edits, with one it checks that proposed edit on top
of the working copy as it is now. An agent that edits files directly no longer
has to write a diff of its own edits, which never applies to the files it
already changed.

Independent checks against compiler-derived call truth (verification): a
parameter added to chi's `NewRouter` breaks 115 of 115 call sites (67 in the
package and its tests, 48 in middleware), to ky's `cancelBody` 12 of 12, and
a required keyword to click's `echo` 431, including the 400 in tests and
examples outside its pyright include.

Measured against the graph's CALLS on the A/B development corpora: adding a
parameter to chi's `URLParam` breaks 47 call lines, the same 47 the graph
links. Adding one to hono's `getPath` breaks the 62 linked call lines plus
one the graph cannot hold as a call (the function assigned as a default
value in `Hono`'s constructor, now of the wrong type). The compiler side
covers value uses and type errors; the graph side covers callers past the
first break, other languages and other services.

### Answers against the working copy

A graph answer describes one snapshot, so after an edit its lines can point at
code that has since moved. When `GraphQueryService` is given the workspace the
snapshot came from (`workspace=`; `DEEPTHOUGHT_WORKSPACE` for the CLI and the
MCP server), every snapshot answer, raw Cypher included, carries `freshness`.
It covers the files the answer names under `file_path`, `path` or `file`, at
any depth, also as a raw query's unaliased column such as `f.path`:

- `current`: each named analyzed file still has the bytes the snapshot
  recorded (`File.file_sha256`);
- `changed`: `changed_files` were edited and `missing_files` are gone since
  the snapshot, so re-read those or re-index;
- `unverified`: the answer names no analyzed file it can read in the
  workspace. A file whose real path leaves the workspace (a symlink out of it)
  is not read and not counted.

`files_checked` counts the files compared. At most 500 files are checked and
20 of each kind are listed per answer; `files_listed_truncated` says when the
lists were cut. Digests are cached by size and modification time, so an edit
that keeps both (`cp -p`, an archive restore) reads as unchanged. Without a
workspace, answers carry no `freshness`.

## Components

The original service detector added weighted points for a Dockerfile (30), a
Kubernetes or Compose entry (10), serialization calls (10 to 20), schema files
(10), call-graph modularity (8 to 15), environment variables and config files,
then reported the total as a confidence; it named services after their
directory and typed them by port number. None of that is ported. The
`components` tool (`deepthought-graph index --tool components`) records only
what a build manifest declares:

| Manifest | Kind | Declared by |
|----------|------|-------------|
| `pyproject.toml` | `python_project` | `[project] name`, else `[tool.poetry] name`; tool configuration alone declares nothing |
| `package.json` | `node_package` | any JSON object, named by `name` when present (a package root without a name is still a root) |
| `go.mod` | `go_module` | the `module` directive |
| `Cargo.toml` | `cargo_package` | `[package] name`; a virtual workspace declares nothing |
| `pom.xml` | `maven_module` | the project's own `artifactId` |

Each is a Component node (root = the manifest's directory), and the manifest
File -> DECLARES -> Component (`components.manifest-declares`). When tool
outputs are combined into one graph revision, every File node from any tool
gets File -> PART_OF -> Component for the nearest enclosing root of each kind
(`components.nearest-root`): a Go file in a repository with a root
`pyproject.toml` belongs to its go.mod module and to that Python project. Both
rules are `resolved`: they state declarations and directory containment, not
whether a build includes the file (a manifest's excludes and Python package
discovery are not read). Directories the source analyzer skips (`.git`,
`.venv`, `node_modules`, `__pycache__`) are skipped here too. A manifest that
cannot be read makes the analysis `partial`, like a syntax error; exclude test
fixtures with `--exclude`.

`list_components` (`deepthought-graph components [--kind KIND]`, MCP
listComponents) lists components with their file counts,
`get_file_components` (`file-components --file`, getFileComponents) a file's
components with evidence, and `get_component_files` (`component-files
--component QUALIFIED_NAME [--after-path PATH]`, getComponentFiles) pages
through a component's files by path.

`tools/compare_components_with_build_tools.py` checks components and
membership against each format's own tool: `go list -m` names and `go list -e
./...` module directories, `cargo metadata --no-deps` packages and target root
files, Node's `module.findPackageJSON` for every JavaScript, TypeScript and JSON
file, and `mvn help:evaluate` artifact IDs. No contradictions:

| Repository | Components | Checked |
|------------|------------|---------|
| opentelemetry-go | 30 go.mod modules | 30/30 module paths, 1,396/1,396 Go files' modules |
| tokio | 12 Cargo packages | 12/12 packages, 307/307 target root files |
| babel | 207 npm packages | 29,128/29,128 files' package.json (2 deliberately invalid fixture manifests unchecked, reported as diagnostics) |
| guava | 14 Maven modules | 14/14 artifact IDs |
| spring-petclinic-microservices | 9 Maven modules | 9/9 artifact IDs, 34/34 files' package.json |

Python projects have no comparable resolver and are checked by tests only.
Deployment units (Compose services and Kubernetes workloads) and
cross-service contract edges are separate slices.

### Component dependencies

Each manifest's declared dependencies are read as written, and
Component -> REQUIRES -> Component links a declaration to the in-repository
component it names, with the manifest section (`dependencies`,
`dev-dependencies`, `require`, `project.optional-dependencies.EXTRA`, ...),
the declared name and any declared path on the edge:

| Rule | Evidence | Declaration |
|------|----------|-------------|
| `components.cargo-path-dependency` | resolved | Cargo dependency with `path` |
| `components.cargo-workspace-dependency` | resolved | `workspace = true`, whose nearest enclosing `[workspace.dependencies]` entry has a `path` |
| `components.cargo-patch-path` | resolved | a name an enclosing `[patch.*]` table replaces with a `path` |
| `components.go-replace-directory` | resolved | a `require`d module a `replace` points at a directory |
| `components.npm-file-dependency` | resolved | `file:` or `link:` specifier |
| `components.npm-workspace-protocol` | resolved | `workspace:` specifier naming the only package of that name |
| `components.python-path-source` | resolved | `[tool.uv.sources]` or Poetry `path` |
| `components.python-workspace-source` | resolved | uv `workspace = true` source naming the only project of that (PEP 503) name |
| `components.dependency-name` | name_matched | anything else whose name (Maven `groupId:artifactId`, Go module path, npm/Cargo/Python name) equals exactly one component of the same kind |

A name shared by several components is not linked (`ambiguous`), and one no
component declares is `external`; the counts are in the tool's
`dependency_resolution` metric. The name-matched rule is weak on purpose: a
registry may supply that name instead, at another version.

`get_component_dependencies` (`component-requires`/`component-required-by
--component`, MCP getComponentDependencies) lists either direction with the
declaration, and `get_component_impact` (`component-impact`, getComponentImpact)
follows REQUIRES, DEPLOYS and SELECTS backwards like the other impact queries:
a package change reaches the Compose services and Kubernetes workloads that
build or run it, and the Kubernetes Services that select those workloads,
each hop with its own evidence (a `name_matched` image-name deployment marks
the whole path `name_matched`).

When the `service-contracts` tool runs in the same revision, packages are also
joined by the contracts between them: a package USES_CONTRACT_OF another when
code in it REQUESTS an HTTP route that code in the other HANDLES, or CONSUMES a
message destination the other PUBLISHES to (`components.contract-consumer`,
`pattern_matched`, one edge per contract, with the contract's qualified name
on the edge). Each file counts in its nearest package, the package component
of any kind whose root is deepest above it, and contracts used within one
package make no edge. The edges are made when outputs are combined, like
PART_OF, since contracts and components come from different tools.
`get_component_impact` follows USES_CONTRACT_OF backwards, so a change to a
service's package lists the packages that use its routes and topics. On
spring-petclinic-microservices, its 2 linked requests give 2 edges,
api-gateway to customers-service and genai-service to vets-service, and both
match the calling code (`CustomersServiceClient` and
`VectorStoreController`).

Code in no package (a Python service with only `requirements.txt`, a C# or
Gradle service) counts in the Compose services and Kubernetes workloads
whose build context, the Compose `build` or Skaffold artifact context, is
deepest above it (`components.contract-consumer-build-context`). Copies of
one build context deployed by several manifests are one service and never
use each other. On GoogleCloudPlatform/microservices-demo `c7cb6d5` this
adds 5 component pairs to the 8 between its Go and Node packages:
loadgenerator to frontend (Locust HTTP), recommendationservice to
productcatalogservice, checkoutservice to emailservice, and frontend to
adservice and recommendationservice. Each one matches a gRPC stub or HTTP
call in the consuming service. `get_component_impact` from
productcatalogservice now lists the recommendationservice workload, and
from the emailservice workload it lists checkoutservice. Every edge on
those paths carries a rule ID. `get_impact` already crossed the same
contracts at declaration level: from currencyservice's Node `convert`
handler it reaches the `CurrencyService/Convert` method, then the Go
`convertCurrency` callers in checkoutservice and frontend and their own
callers.

Each table the repository's code declares (DECLARES from a schema or
migration file, MAPS_TO from a model) is OWNED by the package holding that
code, else by the Compose services and Kubernetes workloads whose build
context is deepest above it (`components.table-owner`, resolved, or
`components.table-owner-pattern` when the declaring link is pattern or name
matched). Several declarers in different packages give several owners; a
table only used, or declared outside every package and build context, has
none (`table_owners` counts both). Like USES_CONTRACT_OF the edges are made
when outputs are combined.

A table keyed to a Compose database (its `scope` is
`compose:<directory>#<service>/<database>`: the project's services name it
in a connection URL whose host is that service, which runs a database
image) is held by that service: HOSTS_TABLE runs from every Compose file of
the directory declaring the service to the table
(`components.compose-table-host`, resolved; `table_hosts` counts tables
with and without a host). Tables scoped to a package or a Spring datasource
get none.

The same comparison tool checks REQUIRES against `cargo metadata
--all-features` resolve graphs, `go mod edit -json` replacements and a Yarn
Berry `yarn.lock`: every resolved link must be one the build tool made, and
each in-repository link it made must be linked.

| Repository | Resolved component pairs confirmed | Build-tool pairs linked | Name matches |
|------------|--------------------------|------------------------|--------------|
| opentelemetry-go | 145/145 (go-replace-directory) | 145/145 | none |
| tokio | 25/25 (path and `[patch.crates-io]`) | 25/25 | none |
| babel (`--exclude '*/fixtures/*'`) | 786/786 (workspace: and link:) | 786/786 | 12, all refuted: the root's `@babel/*` dev dependencies resolve to registry versions |

The dependencies of the `link:` package in babel are not installed by Yarn
and stay unchecked; Maven name matches (guava: 5, plus 12 ambiguous between
`guava` and `android/guava`) have no oracle here.

### Compose services

Compose files (`compose.yaml`, `docker-compose.yml` and variants such as
`docker-compose.prod.yml` or `docker-compose-kafka.yml`) declare
`compose_service` components, one per service, as compose-go, the loader of
`docker compose`, loads them (`deepthought.analysis.tools.components.deploy_facts`; the Go toolchain is
required). In each directory, the default file and the override file that
compose-go's own discovery picks are one project, as `docker compose` reads
a directory, and its services are declared by the default file (the
override file declares nothing of its own); every other Compose file is a
project of its own, as `docker compose -f FILE` reads it. `extends`,
`include`, all profiles and `${VARIABLE}` interpolation from the project's
`.env` are the loader's; the process environment is never read, and text
no variable sets is unknown (an image keeps it as `{?}`, and an image
whose name is unknown is not recorded). A required variable
(`${DOMAIN?message}`, `${DOMAIN:?message}`) that nothing sets is unknown
text too, and listed under `missing`, rather than rejecting the file: the
run that deploys it sets it. A port mapping whose ports only unset
variables give (`${APP_PORT}:${APP_PORT}`, from a git-ignored `.env` an
example file seeds) is loaded with port 1 there: nothing read from the
project is a port, and an environment value shaped the same stays
unknown. Why: nestjs-boilerplate's compose files did not load, and the
whole repository could not be published. A file the loader still rejects
is a diagnostic and declares nothing. A service's root is its build context; one that only
names an `image`, builds from a remote URL or from a directory an unset
variable names has no root and no files. Files under a build context are
PART_OF every service built from it.

| Edge | Rule | Evidence |
|------|------|----------|
| service -> REQUIRES -> service | `components.compose-depends-on` (depends_on names a service of the same file) | resolved |
| service -> DEPLOYS -> package component | `components.compose-build-context` (build context is the component's root) | resolved |
| service -> DEPLOYS -> package component | `components.compose-dockerfile-copies` (the service's Dockerfile copies files of the component into the image: its final stage, or a stage that stage copies from; the nearest package root within the build context, used when it differs from the context itself, as with a repository-root context and a Dockerfile under one package; a file under a subdirectory no package holds, such as a shared .proto, names no package, nor does a copied folder of the context holding no source file of a language the engine reads (a folder of schemas or config); an image of only such files deploys none. The service component keeps its `dockerfile` path) | resolved |
| service -> DEPLOYS -> package component | `components.compose-mounted-run` (a service that builds nothing runs code of the repository from a bind mount: its entrypoint and command, a shell `-c` script split at its separators with its own variable assignments, `cd` and the working directory followed, run `go run PATH` (a Go module), `python -m MODULE`, `python FILE` or `uvicorn MODULE:app` (a Python project), `node FILE` or a package manager script such as `npm run dev` (a Node package); the container path maps back through the mount, and the nearest package of that kind within the mounted directory is deployed. A service that builds an image runs the image's own ENTRYPOINT and CMD (from the Dockerfile's last stage, as Compose's `entrypoint` and `command` replace them) in its WORKDIR, and the service's environment gives the variables; a file the command names that a mount or the image's `COPY` holds (an entrypoint script, a file watcher's configuration naming a start script) is read as a script in turn, up to 4 deep, so one image running whichever mounted directory a variable names (`cd $SERVICE && go run .`) deploys the one each service sets, and `python -m uvicorn app:api` runs its argument. A package the image also copies keeps its build rule. On an untuned Go example where one image runs 5 services from a mounted folder, each now deploys its own module (none before); a logistics project of the same shape likewise (2 services), and 24 other Compose repositories are unchanged) | resolved |

The weighted detector's port-number service types (80 -> HTTP API, 6379 ->
cache, and so on) are not ported.

`--compose` adds `docker compose -f FILE --profile '*' config --format json`
to the comparison tool: the services each file declares (all profiles), their
build contexts and depends_on. It reads every file on its own, so it agrees
with the components only for directories without an override file. Measured
before the components were loaded by compose-go, with no contradictions:

| Repository | Compose files | Services, contexts and depends_on confirmed |
|------------|---------------|---------------------------------------------|
| docker/awesome-compose | 39 | 39/39 files' service sets, 81/81 contexts, 81/81 depends_on |
| example-voting-app | 3 | 3/3, 17/17, 17/17 |
| spring-petclinic-microservices | 1 | 1/1, 11/11, 11/11; its 8 image-only services DEPLOY nothing (no build context; an image named like a module is not linked) |

### Kubernetes workloads

With PyYAML, every other `.yaml`/`.yml` file is read for Kubernetes objects
(including `List` items) and Skaffold configs; a file that holds neither, or
does not parse, is not a manifest and is skipped without a diagnostic. Helm
charts and kustomizations are rendered by their tools (see "Services named
by their deployments"): a chart's objects are declared by its `Chart.yaml`
and a kustomization's by its kustomization file, and the files the tool read
for them (a chart's tree, the resources a kustomization lists) are not
manifests of their own. A chart or kustomization its tool cannot render (a
chart dependency that cannot be fetched, a resource outside the
kustomization's tree) is a diagnostic, and the plain files next to that
kustomization are not read.

**Objects a Go program builds.** An installer or operator written in Go
often builds its manifests in code (`&appsv1.Deployment{...}`) and renders
them when it runs, so no YAML of them is in the repository. Each Go module
whose go.mod requires `k8s.io/api` is type-checked from source by `gofacts`
(nothing of it is built or run), which evaluates every outermost literal of
a Kubernetes API object type to the JSON it serializes to. An object type
embeds apimachinery's `TypeMeta` and is declared in an API package that
registers its group, as every `k8s.io/api` package and a custom resource's
own API package do: its `apiVersion` is the package's `GroupName` constant
(read by go/types) and the package name (`rbac.authorization.k8s.io/v1`;
the core group's is the version alone). The literal is evaluated as far
as the source fixes it: constants, nested literals
(fields named by their json tags), local variables (every value assigned
and every element appended in the function), `append`, `fmt.Sprintf`, and
calls of the module's own functions and the closures they return, with
their parameters bound to the call's arguments. A merge or filter it cannot
follow (`MergeEnv(a, b)`) gives the elements of its slice arguments. Text
the source does not fix is a placeholder. A literal whose name comes from
its function's parameters (a `GenerateService(component, ...)` helper) is
given at each call that names it instead. The objects of a module are
declared under its `go.mod`, as a chart's are under its `Chart.yaml`; an
object whose name is not fixed is left out, and a namespace that is not
fixed is dropped. On Gitpod's installer (`install/installer`) this gives 22
workloads with their containers' environment variables, where its YAML gave
7.

A module whose dependencies are all downloaded keeps gofacts' output in
the cache directory (`gofacts-results/`, gzipped), named by a SHA-256 over
the gofacts binary, the Go version, go.mod and go.sum, and every directory
`go list -deps -test` loads (a repository directory by its files' bytes). A
later run with the same inputs reads it instead of type-checking again.

gofacts type-checks a package under the module's own path from the module's
tree, except a path a `replace` directive maps elsewhere
(`github.com/gitpod-io/gitpod/registry-facade/api => ../registry-facade-api/go`),
which the go command resolves. Before, Gitpod's registry-facade looked for
`registry-facade/api` inside its own tree, so every package importing it
was only partly typed and its Redis client's address was unread.

- `k8s_workload`: Deployment, StatefulSet, DaemonSet, ReplicaSet, Job, CronJob
  and Pod, named `Kind/namespace/name` (or `Kind/name`), with the pod
  template's labels and the container images. Its root is the build context
  of the Skaffold artifacts its images name, when they name exactly one
  context; otherwise it has no files.
- `k8s_service`: Service, with its selector.

| Edge | Rule | Evidence |
|------|------|----------|
| Service -> SELECTS -> workload | `components.k8s-service-selector`: the nonempty selector is a subset of the pod template labels, same namespace as written, same directory | resolved |
| workload -> DEPLOYS -> package component | `components.k8s-skaffold-context`: the Skaffold context is the component's root | resolved |

A Compose service or workload whose image or name equals a package's name
is not linked to it: that is a naming convention, not a build. Only a build
context (Compose `build`, Skaffold) links a deployment to the code it runs.

Selection is limited to one directory because repositories often keep
alternative manifest sets (raw, release bundle, Kustomize base) for the same
application; mixing them would link every Service to every copy.

### Declared groups above the components

The groups a repository declares above its components are `Area` nodes
(`deepthought.analysis.tools.components.declared_areas`), each with `grouped_by` and `name` (and
`declared_in`, the file, for owners), and a `GROUPS` edge to each component
it holds. Only declarations are read, never names:

| Edge | Rule | Evidence |
|------|------|----------|
| owner Area -> GROUPS -> package component | `areas.codeowners-owner`: one owner set owns more than half of the files whose nearest package root is the component's, by the last matching CODEOWNERS rule (gitignore patterns, as GitHub, GitLab and Bitbucket read them); edge has `owned_files` and `files` | pattern_matched |
| namespace Area -> GROUPS -> workload or Service | `areas.kubernetes-namespace`: the object's `metadata.namespace`, as written or rendered; `default` (where objects naming none go, and the namespace charts are rendered into) groups nothing | resolved |
| Compose profile Area -> GROUPS -> Compose service | `areas.compose-profile`: the service lists the profile | resolved |

Deploy units are grouped, not the packages they deploy: follow `GROUPS`
then `DEPLOYS`. Choosing which grouping to draw is the viewer's
([viewer levels](viewer-levels.md)).

### Environment variables deployments set

Each environment variable a Compose service or a Kubernetes container sets
is an `EnvironmentVariable` node (one per name in the repository), and the
unit that sets it has a `SETS_ENV` edge to it (`deepthought.analysis.tools.components.environment`).
The values are the deployment tools' own (the Compose loader's
interpolation, `helm template`, `kustomize build`). The edge says where the
name and the value are written, so a change to the variable can be followed
to every file that sets it: `name_at` and `value_at` list `file:line`
places (`file` alone when no line is known), `file_path` and `line` are the
first of `name_at`, and `value` is the literal value (absent for a value
nothing sets, a `valueFrom`, which `value_from` gives as
`fieldRef:status.hostIP`, `secretKeyRef:name/key` or
`configMapKeyRef:name/key`, and for `$(VAR)` text).

| Unit | Where the name and value are written | Rule |
|------|--------------------------------------|------|
| Compose service | the service's `environment` entry in each file of the project that writes it (a file and its override); a value written with `${VAR}`, or a bare name the loader takes from `.env`, is written on the `.env` lines of those variables and of the variables their `.env` values use | `components.env-compose-environment` |
| Compose service | the line of the `env_file` that sets it, for a name no `environment` entry writes | `components.env-compose-env-file` |
| Kubernetes manifest | the container's `env` item | `components.env-kubernetes-env` |
| Go program's object | the line of the literal (or of the helper call) that builds the object | `components.env-go-kubernetes-env` |
| Helm chart | the `values.yaml` defaults whose text the rendered name and value hold (below) | `components.env-helm-values` |
| Helm chart | a name no default holds (written in a template): the template the object came from, as Helm's `# Source:` line names it | `components.env-helm-template` |
| kustomization | the container's `env` items in the files kustomize read that declare the object by kind and name: resources and patches | `components.env-kustomize-env` |

**Values provenance.** Helm renders a chart once with its defaults, then
again with every string default of the repository's `values.yaml` files
(the chart's and its subcharts' kept in the repository) wrapped in markers:
private-use characters around a number, which no template writes. A
rendered document that, with the markers taken out, holds the same data as
the plain render was rendered the same way, so each marked span in it is
text that default put there, through `tpl`, `include`, `toYaml` or any
pipeline. Data is compared as parsed YAML, a field that is itself YAML (a
ConfigMap's config file) by its data, and two hex digests of one length
count as equal (a checksum annotation over marked text). Defaults that
change how a document renders (an `eq` test, `b64enc`, `trunc`, a schema
enum) leave it different; the defaults are then split in halves, rendered
concurrently, down to single defaults, which give no provenance for that
document. What each render that leaves a document unchanged shows of it is
kept. A list item whose traced fields are each wholly one default of the
same values mapping takes that mapping's other fields for its untraced
ones when their text is equal: charts merge env lists by name, so a marked
name changes the merge, while its value is traced. A search that runs out
of its budget (600 renders) lists the documents it did not settle; their
untraced fields fall back to the template. On the opentelemetry-demo chart
(93 objects, 827 string defaults, about 50 seconds on four cores), 299 of
the 321 env names of its own workloads and 297 of their 298 literal values
are traced to their `values.yaml` lines; the other 22 names are written in
a template.

Helm dependencies from chart repositories (http, https and oci) are added as
`helm dependency build` adds them: the version `Chart.lock` pins (else the
highest the constraint accepts), downloaded once into
`$DEEPTHOUGHT_CACHE/helm` (by default `~/.cache/deepthought/helm`); nothing
is written into the repository. A repository named by alias (`@name`) is
not read, and a chart whose dependencies cannot be fetched is not rendered.

A chart that does not render with its own values (one that requires values
of its user, as opentelemetry-collector does with `fail "'mode' must be
set"`) renders, as chart-testing (`ct install`) installs it, with the first
of its `ci/*-values.yaml` files in name order that renders; the rendering
records that file (`values_file`, and a diagnostic on the chart), and the
fields its values give are traced to its lines.
A chart that renders with none of them (coder's charts `fail` without an
image tag, and ship no `ci/` values) is rendered as `helm lint` renders it:
Helm's engine in lint mode leaves a missing `required` value empty and does
not stop at `fail`, and the values schema is not checked. The rendering
records `lint_mode`, the scan names the chart under `lint_rendered`, and its
objects, templates and traced fields are read as usual; the values the user
would give are empty. It is not a diagnostic, since no values exist to
render it with.

A kustomization that does not render from the checkout because a file it
reads is missing (a generator's `envs` or `files` its user creates and
keeps out of the repository, such as `.env`, `.secrets` or TLS keys) is
rendered again with each file missing under the repository, in a directory
that exists, read as empty. When a replacement then fails because the value
it copies was in such a file, it is rendered once more with its
replacements left out (the fields they would set keep their committed
values). The rendering records `stand_ins` and `dropped_replacements`, and
the scan names the kustomization under `stand_in_rendered`; like
`lint_rendered`, it is not a diagnostic, since the files exist only where
the user deploys. A kustomization that still fails (a resource outside the
repository, a missing directory) stays unrendered with its diagnostic.

A chart is rendered for Helm's default Kubernetes release (v1.20.0 in a
library build), unless its `kubeVersion` excludes that release: then for
the first later minor release it accepts, as `helm template --kube-version`
would be given (coder's `ai-gateway`, `>= 1.23.0-0`, renders for v1.23.0;
before, `chart requires kubeVersion` left it unrendered and the components
analysis partial).

**Services that values name.** A literal value whose host (a URL's host,
`host:port`, a bare host, or each item of a comma-separated list of these)
is a service of the same deployment gives a `CONNECTS_TO` edge from the
unit to that service, with `environment_variable`, `value`, `host` and the
places of the value:

| Edge | Rule | Evidence |
|------|------|----------|
| service -> CONNECTS_TO -> service | `components.compose-service-name`: another service of the same Compose project, which the project's network resolves by name | resolved |
| workload -> CONNECTS_TO -> Service | `components.kubernetes-service-name`: a Service of the same rendering or manifest directory, as `name` in the workload's namespace or `name.namespace[.svc[.cluster.local]]`, as cluster DNS resolves them; a Service that selects the workload itself is not counted | resolved |

**Services that mounted configuration names.** Services often take their
addresses from a configuration file rather than the environment: a
ConfigMap carries it and the workload mounts it as a volume. Each string of
such a file (JSON or YAML, else its whole text) is read as an environment
value is, except that a bare word is not taken for a host (only a URL,
`host:port` or a dotted name: a config file's labels and help strings are
words), and a host that names a Service gives a `CONNECTS_TO` edge with
`config` (`ConfigMap/key path`, as `usage/config.json redis.address`)
instead of `environment_variable`, placed at the ConfigMap:

| Edge | Rule | Evidence |
|------|------|----------|
| workload -> CONNECTS_TO -> Service | `components.kubernetes-config-service-name`: a string of a file a ConfigMap carries, the ConfigMap being of the same rendering, manifest or Go program and namespace and mounted by a container of the workload (as a volume or a projected source, only its listed items when it lists them), names the Service as for `kubernetes-service-name` | resolved |

**A value written once for several units.** One `env_file` line every
Compose service loads, one ConfigMap key several workloads mount, or one
chart template or `values.yaml` entry several workloads render sets the
variable for each of them, but it names a service only for the units whose
code uses it: a project's shared `.env` holds every service's address, and
a database image loading it does not connect to them. Such an edge carries
`shared_by` (the number of units the place sets) and `setting` (the
variable or key node). When the tool outputs are combined, it stays only if
the unit's code reads that variable (a `READS_ENV` or `READS_CONFIG` edge,
outside tests). The unit's own code is the files under it and under the
components it `DEPLOYS`; a read counts from a function or method that code
declares or reaches through `CALLS`, `DISPATCHES_TO` and
`REFERENCES_FUNCTION`, or, for a read outside any function (a package
variable, a config struct's `env:` tag), from a file that code reaches
through `IMPORTS`. So a shared client package reading every service's
address counts, for each unit, only the clients it calls. Otherwise it is
left out, and the variable's `NAMES_SERVICE` edge still
leads the code that reads it to the service. A value only one unit's entry
writes (its own `environment` item, its container's `env`) links as before.
Without the service contracts tool (which finds the reads) nothing is left
out. A unit is one workload whatever renders it (a kustomize base and the
overlays building on it declare one), and a place known only by its file
(an overlay patch not placed on a line) is no shared line. On untuned
repositories: a Go example with one `.env` for 8 services, where one image
runs each service's mounted module (`compose-mounted-run`) and a shared
client package reads every address, keeps the 4 links whose clients its
services call (trainings to trainer and users, each HTTP service to its own
gRPC server) and loses 17 (a database and an emulator image loading the
file, and clients no code of the service calls; the Firestore emulator
address the client library reads by itself is lost too, as no code reads
it); a Go object store kept the 6 links its services and migrators
get from per-service env files, whose config structs read each variable by
`env:` tag; a kustomize repository with three overlays, Google's
microservices demo (155 links), Instana's robot shop and 8 other Compose
projects are unchanged.

The command line a unit runs names services too (a load generator's
`--target=http://frontend:8080`, an init container's `rpk cluster info
--brokers redpanda:9092`). Each argument of a Compose service's `command` or
`entrypoint` (as the last file of the project that writes one gives it) and
of a Kubernetes container's `command` or `args` (as rendered) is read as a
configuration string is: a URL, `host:port` or dotted name, not a bare word.
The value of an option written `--option=value` or `--option value` is that
value; an argument holding a shell script (`sh -c "..."`) is read word by
word, comments left out; a value using a shell variable is not read. A host
that names a service gives a `CONNECTS_TO` edge with `argument` (the field,
position and option, as `args[1] --backend`) instead of
`environment_variable`, placed at the argument (a chart's values default
when it holds the argument, else the template; a kustomization's source):

| Edge | Rule | Evidence |
|------|------|----------|
| unit -> CONNECTS_TO -> service | `components.compose-argument-service-name`: an argument of the Compose service's command line names another service of the same project | resolved |
| workload -> CONNECTS_TO -> Service | `components.kubernetes-argument-service-name`: an argument of a container's command or args names the Service as for `kubernetes-service-name` | resolved |

Locust's `--host` stays a framework rule on top: it also gives the host of
the Locust requests written without one (see the service contracts).

Code names services too, when an address is written in it
(`new Pool({connectionString: 'postgres://u:p@db/app'})`). Each quoted
string literal of a Python, Go, JavaScript or TypeScript file under a
unit's build context (a Compose service's, or the Skaffold artifact a
workload runs; the nearest context above the file, outside dependency,
build and hidden folders, test files left out) that is a URL, connection
URI or `host:port` is read as a configuration string is, and a host that
names another service gives a `CONNECTS_TO` edge with `literal` (the file
and line). A bare word (`Redis(host='redis')`) is not taken for a host: in
code it is as often a word as an address.

| Edge | Rule | Evidence |
|------|------|----------|
| unit -> CONNECTS_TO -> service | `components.compose-code-service-name`: an address literal in the code of the service's build context names another service of the same Compose project | pattern_matched |
| workload -> CONNECTS_TO -> Service | `components.kubernetes-code-service-name`: an address literal in the code of the workload's artifact context names the Service as for `kubernetes-service-name` | pattern_matched |

A ConfigMap that Go code builds (see "Objects a Go program builds") carries
the text `encoding/json` writes: `json.Marshal`/`MarshalIndent` of a value
gofacts evaluates (struct fields by their json tags, `json:"-"` left out),
through module functions that return it and `string(...)`, with `b, err :=
...` read as `b`. In such objects a namespace the program does not fix
(`redis.<namespace>.svc.cluster.local` with the installer's namespace
parameter) is the workload's own, as unfixed namespaces are left out of
every object alike. On Gitpod's installer this gives 15 links (none
before): server, usage and ws-manager-bridge to `Service/redis` through
the Redis address in their config files, and server, usage,
public-api-server, ws-manager-mk2, ws-proxy, agent-smith and
image-builder-mk3 to the services their config files address.

`get_component_impact` follows CONNECTS_TO backwards, so a service's impact
reaches the units whose environment or mounted configuration names it.

**Environment variables code reads.** The service-contracts tool links the
innermost declaration around each read (else the file) to the
`EnvironmentVariable` it names with a `READS_ENV` edge (`line`, `column`,
`function`, `file_path`, `test_source` for test files;
`service_contracts.environment_reads`), so a variable joins the units that
set it to the code that reads it:

| Language | Reads | Rule | Evidence |
|----------|-------|------|----------|
| Go | `os.Getenv`, `os.LookupEnv`, `syscall.Getenv`, which go/types resolves to the standard library (`gofacts`), with the name as gofacts folds it (constants, locals assigned once); and calls of the module's environment helpers, functions that pass a parameter unchanged to a lookup or another helper (`mustMapEnv(&addr, "CART_ADDR")`, edge `via`: the helper; 8 in otel-demo's checkout and product-catalog) | `service-contracts.env-go-os-getenv`, `-os-lookupenv`, `-syscall-getenv` | resolved |
| Python | `os.getenv(name)`, `os.environ[name]`, `os.environ.get`, `.setdefault`, `.pop` and `name in os.environ`, where the file's imports bind `os` (or `environ`, `getenv`); assignments to `os.environ[name]` are not reads | `service-contracts.env-python-*` | pattern_matched |
| JavaScript, TypeScript | `process.env.NAME`, `process.env[name]`, names destructured from `process.env`, and Vite's `import.meta.env.NAME`; `process` is Node's global when the file binds no other `process` (an import of `process` or `node:process` is Node's) | `service-contracts.env-script-process-env`, `-import-meta-env` | pattern_matched |
| Python settings classes | each field of a class whose bases, as the scip-python index names them through the repository's own classes, include pydantic's `BaseSettings` (pydantic v1 or pydantic-settings): the variable named by the class's `env_prefix` and the field name, or by its `Field` alias (`validation_alias`, `alias`, v1 `env`) as written, read at the field's name, so the field's readers read the variable as with Go struct tags. A class matching names without case (the default, unless it sets `case_sensitive`) reads the spelling the deployments running the file set, else the name in upper case | `service-contracts.env-python-pydantic-settings` | resolved |
| Go struct tags | a Field (from the SCIP index, `deepthought.analysis.tools.scip.uses`) whose tag is `env:"NAME"` or `env:"NAME,opts"`, the tag Netflix/go-env and caarlos0/env decode NAME into; the edge starts at the Field, so its readers (READS_FIELD) read the variable; the tree-sitter tool writes it | `tree-sitter.env-go-struct-tag` | pattern_matched |
| Go libraries | a call into a package outside the module and the standard library (resolved by go/types in the files gofacts checks; elsewhere `name.F(` where the file imports the package by that name or alias), a module the go command downloaded or vendored (not another module of the repository), whose own non-test files call `os.Getenv`/`os.LookupEnv` with a constant name (a literal or a constant the package declares) in code the called function reaches inside the package (`f()` to the package's function, `recv.M()` on a method's own receiver to the type's method; when go/types checks the package against its imports, any call it resolves to a function or method of the package, and a call through an interface to the method of every type of the package implementing it; calls into other packages and methods of unresolved values are not followed) or when the package loads (`init` functions, package-level variables); one edge per variable at the first such call in each function, `function` `library os.Getenv`, `via` the package and the line that reads it. Only variables a deployment of the repository sets (a Compose service's environment or env_file, a container's env) count: a library's own switches (logrus's `CLICOLOR`, protobuf's `GOPROTODEBUG`) are left out. On an untuned Go example, Firestore's client reads `FIRESTORE_EMULATOR_HOST` where its services call `NewClient`, so the services loading the shared `.env` keep their link to the emulator; an object store's services read `OTEL_SERVICE_NAME` through the OpenTelemetry SDK (its resource detectors are called through an interface) | `service-contracts.env-go-library` | pattern_matched |
| Python and JavaScript libraries | a reference, outside an import line, to a function or class the scip-python or scip-typescript index resolves to an installed distribution or npm package, whose own non-test files read the variable (Python `os.environ[...]`, `os.environ.get`, `os.getenv`, or `environ`/`getenv` imported from `os`, with a literal or a string constant the distribution binds at module or class level; JavaScript `process.env.NAME` or `process.env['NAME']`) when the file that declares it loads, or in code the function reaches inside the package. Python follows a call to the name its module defines or imports, `self`/`cls`/`super()` methods of the class and its bases, functions of imported modules and functions a module-level name is bound to (`init = wrap(_init)`); calling a class runs its `__init__`, `__new__` and `__post_init__`; `if TYPE_CHECKING:` blocks are skipped. JavaScript follows functions the file defines or imports by name from another of its files (relative `require`/`import`), functions of a module so imported, and `this.method()`; a declaration file's symbol starts at the JavaScript file beside it. A symbol scip-python places in the workspace because it only sees a stub (a class declared under `if TYPE_CHECKING:`) is read in the installed distribution that owns its module, and a stub class bound at run time to a function or alias follows that binding. Calls on values of unknown type and code in other packages are not followed. The packages are read while the index's install is on disk and the reads of each symbol the index names are kept in its receipt (`library_env`). What the declaring file reads when it loads is read where the code imports the symbol (once per file); what the function reaches, at the first other reference in each function. One edge per variable, `function` `library os.environ` or `library process.env`, `via` the package and the line that reads it; as for Go, only variables a deployment sets count | `service-contracts.env-python-library`, `service-contracts.env-javascript-library` | pattern_matched |

Code also sets variables for the processes it starts: a Go keyed literal
that go/types resolves to `k8s.io/api/core/v1.EnvVar` with a `Name` gofacts
folds (`corev1.EnvVar{Name: "GITPOD_WORKSPACE_CLASS", Value: ...}`, a
controller building a pod's environment) is a `SETS_ENV` edge from the
innermost declaration around it (`function: corev1.EnvVar`, rule
`service-contracts.env-go-set-corev1-envvar`, resolved). Unlike a unit's
SETS_ENV, it needs no complete Kubernetes object.

`getBlastRadius` walks from code that sets a variable (SETS_ENV) to the
variable and on to its readers (READS_ENV backwards), and from a variable
given as the subject to its readers. A variable reached from the service its
value names (NAMES_SERVICE) leads on through the clients it addresses
(ADDRESSED_BY), not to every reader.

Names are folded as the other contract readers fold strings. A name that
is a parameter of the function around the read makes the function a helper,
read at its calls with the value each passes and the edge's `via` naming
the helper: a Python function or method whose parameter reaches the lookup
unassigned, its calls the references the SCIP index (scip-python) resolves
to its name, by position (`self`/`cls` left out) or keyword, through
helpers of helpers; a JavaScript/TypeScript module-level function or class
method, its calls those the HTTP rules follow (`ScriptCalls`: its module,
the modules that import it, `this.name(...)`). Any other name with unknown
text gives no read. No tool gives the
Python and JavaScript reads: `os.environ` is an ordinary mapping to the type
checkers, and `process` is a global the runtime defines, typed only when a
project installs `@types/node`.

On opentelemetry-demo, the Compose files give 323 settings and 69
service links (`checkout` to `kafka` through `KAFKA_ADDR`, written at
`compose.full.yaml:132` and `.env:157-159`); its Helm chart in
opentelemetry-helm-charts gives 386 settings and 50 links
(`Deployment/checkout` to `Service/kafka`, `KAFKA_ADDR` at
`charts/opentelemetry-demo/values.yaml:403-404`).

**Datastore clients code calls.** The service-contracts tool links the
innermost declaration around each call on a Redis client (else the file)
to the repository's `Datastore` contract `redis` with a `USES_DATASTORE`
edge (`line`, `column`, `method`, `client`, `file_path`;
`service_contracts.datastores`), every command, not only pub/sub, so a
Redis outage or a change to what is stored there reaches the code that
reads and writes it. A Go call is one when go/types resolves the method to
go-redis (`github.com/redis/go-redis`, `github.com/go-redis/redis`, any
major version) on a client, ring, cluster, connection, transaction,
pipeline or pub/sub type (a command's result, `StringCmd.Result()`, is not
counted again), or to go-redsync, whose locks live in Redis. Every Go file
of a module whose `go.mod` requires one is checked, since a client
reaches files that do not import it through fields and parameters. A
JavaScript or TypeScript call is one when the scip-typescript index names
its method as an `ioredis`, `redis`, `@redis/*` or `redlock` method, in a
package that depends on one of them. A Python call is one when the
scip-python index names its method as a method of a class of a Redis client
distribution (`redis`, with redis-py's asyncio and cluster clients,
`aioredis`, `coredis`, `valkey`), in a file that mentions one. Rules
`service-contracts.datastore-go-redis`, `-go-redsync`, `-ioredis`,
`-node-redis`, `-redlock`, `-redis-py`; evidence resolved. `getBlastRadius redis` walks
USES_DATASTORE back from the datastore to every entry point that reaches
Redis. Which server a client talks to is decided where it is built, so the
repository has one `redis` datastore however many servers it runs.

Where the index names no method at a call (the client's package was not
installed, or the client came through a dependency-injection token), the
class's declarations say it: a field or constructor parameter property
declared with one type imported by name from ioredis, redis or
@redis/client (`@inject(Redis) protected redis: Redis`). Each method call
on `this.<field>` is a use, and so is each place the client is handed on
(an argument, an array element or an object property value: `new
Redlock([this.redis])`, `{ storeClient: this.redis }`, method `passed`).
Rule `service-contracts.datastore-script-declared-client`, evidence
`name_matched`; the index's reading of a call wins over it. A `publish` or
`subscribe` there is read as a channel site too (rules
`service-contracts.ioredis-publish-declared-client` and the like, client
`ioredis-declared`). On Gitpod, indexed without its dependencies, this
gives 13 uses in `components/server` and `components/gitpod-db` (cache,
mutex, rate limiter, liveness check, publisher, subscriber) and all three
channels.

Where a Go client is built, the address field of go-redis's options
(`Options.Addr`, `ClusterOptions.Addrs`, `UniversalOptions.Addrs`,
`RingOptions.Addrs`, `FailoverOptions.SentinelAddrs`) links the datastore
with an ADDRESSED_BY edge (`file_path`, `line`) to what the deployment sets
it from:

| Address | Node | Rule | Evidence |
|---------|------|------|----------|
| a chain of struct fields (`cfg.Redis.Address`), keyed by json (else yaml) tag or field name, lowercased; or one json- or yaml-tagged field of a struct the repository decodes from a file's contents (`cfg.SingleHostAddress`, `cfg *RedisCacheConfig`), keyed by that field alone; otherwise, through a configuration type (below), the key path its decoder gives (one `mapstructure:"redis_addr"` field: `redis_addr`) | `ConfigKey redis.address` | `service-contracts.datastore-address-config` | name_matched: the key joins the deployed files' key of that name |
| an environment lookup with a constant name (`os.Getenv("REDIS_ADDR")`), or a field an env library sets from the variable its tag names (see "A Go value read from an environment variable through a struct"); the edge's `default` is the text the code uses when it is unset (`envDefault:"localhost:6379"`). Such a field's chain keys no configuration file unless a decoder also fills its type from one | `EnvironmentVariable REDIS_ADDR` | `service-contracts.datastore-address-env` | resolved |

A JavaScript or TypeScript client is built where the SCIP index resolves a
call to a Redis client constructor (ioredis's `new Redis(...)` or `new
Cluster(...)`, node-redis's `createClient(...)` or `createCluster(...)`),
or to a repository function that passes its parameters to one. The address
is the value the library documents as the server's: ioredis's positional
port, host, path or URL and its `host`, `port` and `path` options, each
node of `new Cluster([...])`, and node-redis's `url` and `socket` `host`,
`port` and `path` (of each `rootNodes` entry for a cluster). Through a
factory, the option is followed to the parameter it reads and on to the
caller's argument (`newRedisClient({ host })` with `opts.host` inside). The
configuration chains and `process.env` reads that value is built from, and
the declared values of the names it uses (a destructured `const [host,
port] = config.redis.address.split(":")` included), give the address,
whatever they are called; a password or database option is not read:

| Address | Node | Rule | Evidence |
|---------|------|------|----------|
| a property chain, read whole without a method it calls, keyed by the chain after its root object (after `this` and its field), at least two keys, lowercased | `ConfigKey redis.address` | `service-contracts.datastore-address-script-config` | name_matched: the key joins the deployed configuration's key of that name |
| `process.env.NAME` | `EnvironmentVariable NAME` | `service-contracts.datastore-address-script-env` | name_matched: the variable joins the deployment's of that name |

A Python client is built where the scip-python index resolves a call to a
Redis client distribution's client or pool class (redis-py's `Redis`,
`StrictRedis`, `RedisCluster`, `ConnectionPool`, `BlockingConnectionPool`,
their asyncio forms, aioredis, coredis, valkey) or to `from_url`. The
address is `from_url`'s URL or `url`, a client's positional host and port
and its `host`, `port` and `unix_socket_path` keywords; a password or
database is not read. Its variables are the environment reads in that value
(`os.getenv`, `os.environ`, as above) and in the values of the names it
uses: a name the file binds once, and a name the index resolves to another
module's assignment or to a settings class field (whose read is the field's
variable, see "Environment variables code reads"; a field whose alias is
not literal gives none). The test of a conditional expression is not part
of its value. Rule `service-contracts.datastore-address-python-env`,
resolved, node `EnvironmentVariable NAME`.

The components tool links each setting whose value names a service (the
CONNECTS_TO links above) to that service with a NAMES_SERVICE edge, from
the `EnvironmentVariable`, or from the `ConfigKey` of a mounted JSON or
YAML file's key path (`usage/config.json redis.address` gives `ConfigKey
redis.address`), with the CONNECTS_TO properties and the `unit` that sets
it. `getBlastRadius` takes a deployment unit's qualified name too, and
walks NAMES_SERVICE, ADDRESSED_BY and USES_DATASTORE back from it, so
`Service/redis` reaches the code of every service whose client the
deployment points at it. A key the code and the files both name joins
them however many services use it; a Go client whose address is a local
variable or a parameter gives no ADDRESSED_BY yet.

A component (a service) as the subject also starts from what it produces,
since what stops when it is down is its output, whether or not anything
calls it: the tables and columns its code WRITES, the destinations it
PUBLISHES to, the routes and RPCs it HANDLES, and the variables,
configuration keys and Kubernetes metadata it sets are seeds of the walk,
so their readers, consumers and clients are reached. Its code writes and
publishes through helpers and shared data libraries, so the outputs of the
declarations it calls, up to 4 calls (CALLS, DISPATCHES_TO) down and 20,000
declarations, count too; the routes and RPCs only of its own code. A
deployment unit as the subject runs the packages it DEPLOYS: they are seeds
too (so code that CONNECTS_TO them is reached), and their code's outputs are
its outputs.
A declaration, or a file, as the subject starts from its outputs the same
way: what it and the declarations it calls (up to 4 calls down) write,
publish and set changes with it, so a handler that publishes through a
wrapper reaches the channel's consumers, and one that stores a row through
a data layer reaches the table's readers.
Outputs include the fields of stored records the code writes (WRITES_FIELD):
fields of a type mapped to a table or to columns (MAPS_TO, MAPS_COLUMN),
of what it implements or extends, or of a type its fields hold, a few
levels down (a JSON column's value). Code in any process reading such a
field back reads what was written, so `instance.status.exposedPorts = ...`
in one service reaches a reader of `status.exposedPorts` in another, as
working on stale or missing data.

**One Datastore per address.** Separate deployments run separate Redis
servers (Gitpod's openvsx-proxy has a sidecar at `localhost:6379`;
registry-facade an optional cache of its own; server, usage and
public-api-server the shared `Service/redis`). When projects (the nearest
build manifest above a file) build clients from different addresses, each
address is a Datastore of its own, `redis <key>` (`address`: the key),
ADDRESSED_BY its key and holding the uses (USES_DATASTORE) and channels
(ON_DATASTORE) of the projects that build their client from it. A
project that builds no client (gitpod-db, handed one) has its uses on
`redis (address unknown)`, ADDRESSED_BY every address (`possible`), since
its client may be any of them. Each is INSTANCE_OF the store's `redis`
Datastore (rule `service-contracts.datastore-instance`), which stays the
subject reaching every client, and the startup map counts its users
through them. A walk from a deployed service goes back through the keys
that name it to their Datastores only, so `Service/redis` no longer
reaches the sidecar's or the registry cache's clients. With one address,
or several in one project (which tell no use apart), the store keeps its
single `redis` Datastore.

### Deployed configuration keys

Every scalar of a JSON or YAML file that a ConfigMap carries and a workload
mounts (in a Helm or kustomize rendering, a plain manifest, or the objects
a Go installer builds) is a `ConfigKey` node, keyed by its path with list
positions written `[]` (`redis.address`, `workspaceClasses[].id`). The
workload sets it: `Component -[SETS_CONFIG]-> ConfigKey` (rule
`components.config-kubernetes-mounted-config`, resolved) with the
ConfigMap and file (`config`), the `value` (first 200 characters), and
where the ConfigMap is declared (`file_path`, `line`). A key is always
its full path in the file. A program that decodes only one section of the
file into its own configuration type reads keys relative to that section,
so its reads do not meet the file's keys; linking them needs the path the
decode starts from, which is not read yet.

Code reads a key with `READS_CONFIG`, from the innermost declaration around
the read:

| Read | Rule | Evidence |
|------|------|----------|
| Go: a chain of struct fields through a struct type the repository decodes from a file's contents, one field json- or yaml-tagged; keyed by tag (else name), lowercased (`cfg.Redis.Address`: `redis.address`). A type is decoded from a file when, in one function, a value `os.ReadFile`, `os.Open` or `os.OpenFile` returns (or one built from it, `bytes.NewReader(data)`) reaches a function or method of a JSON, YAML, TOML or XML package with the address of a variable of that type; every type its fields hold counts too. No type or variable name is read. | `service-contracts.config-read-go` | resolved (go/types) |

JavaScript and TypeScript reads of configuration are not linked: no rule
finds where a script's configuration object comes from without matching on
what it is called.

A Go message destination (a topic, subject, queue or task queue a client
call or literal names) read from such a chain takes its text from the
repository's own configuration documents: YAML, JSON and TOML files that
are not package, build, deployment, OpenAPI or JSON Schema files, outside
dependency, build and hidden directories. Here a configuration type is any
struct type the repository decodes configuration into, by the file
decoders above or by a library that reads configuration files itself
(viper `Unmarshal`/`UnmarshalKey`, koanf `Unmarshal`, cleanenv
`ReadConfig`, go-zero `conf.Load`/`MustLoad`), keyed by the struct tag
that decoder reads (`mapstructure`, `koanf`, `json`, `yaml`, `toml`, else
the field name; a viper decoder option written as a func literal setting
`TagName` to a constant names the tag, and any other option but viper's
own, such as `viper.DecodeHook`, leaves the keys unknown) from the
document's root, through a nested type placed at one key path.

The value a decoder or loader fills may come through the module's own
functions: one that hands its parameter of interface type on to it (`func
Load(path string, cfg any) error { ...; return viper.Unmarshal(cfg) }`, or
`viper.Unmarshal(&cfg)` of that parameter), or names its type parameter
(`func ReadJSON[T any](path string) (*T, error)` decoding into `var out
T`), is a wrapper, and the type decoded is the one each call of it passes
(`Load("config", &AppConfig{})`, `ReadJSON[FileConfig]("f.json")`), found
by go/types at static calls and, for a wrapper method, at calls of an
interface method of that name whose interface its receiver implements; a
wrapper of a wrapper too, and a key prefix the wrapper takes as a
parameter (`Scan(key string, to any)` around `UnmarshalKey(key, to)`) is
the constant its caller passes. A JSON, YAML, TOML or XML decoder still
counts only where the wrapper itself decodes text a file read gave. The key path is looked up without case in the documents
nearest the reading file (the deepest directory that holds both); one text
they agree on is the destination, and the PUBLISHES or CONSUMES edge
carries `config_keys` and `config_files` with
`service-contracts.config-document-value` (name_matched; `site_rule` names
the call's own rule). Documents that disagree, or none, leave the site
unread.

A Python message destination read from a configuration document the code
loads itself takes its text from that one document. The loader is a call
scip-python resolves to `yaml.safe_load`/`load`/`full_load`,
`json.load`/`loads`, or `load`/`loads` of `tomllib`, `tomli` or `toml`,
given a file opened for reading (`open`, `Path.open`), its contents
(`.read()`, `Path.read_text`) or, for `toml.load`, its path. The path must
be fixed in the code: text that folds (a default of an environment read
included), `__file__`, and `pathlib`/`os.path` joins, `parent`/`parents`
and `dirname` of them. A path anchored at `__file__` names one file; a
relative path is read from the working directory, taken to be the reading
file's directory or one above it, when exactly one of them holds the file.
A path from argv, a request or an environment variable with no value
where the file runs leaves the read unfolded. The mapping is followed
through names bound once to it (in the function, the module, the module a
name is imported from, or a module name assigned only to `None` at the top
level and once in a function declaring it `global`), the one `return` of a
function called with arguments that fold, subscripts with a key that folds
and `.get(key, default)` (the default when the document does not set the
key). Keys match with case, as a Python dict does; a scalar is its text as
Python formats it, a list of strings each item. The edge carries the same
`config_keys` (dotted, as written) and `config_files` with
`service-contracts.config-document-value`.

JavaScript and TypeScript settings read from a configuration package fold
the same way, wherever a value is folded (message, queue and Redis
destinations, request URLs). The TypeScript compiler facts (`ts_facts`,
`setting` lines) name each read and its key path: node-config's
`config.get("a.b")`, `config.a.b` and `config["a"].b`, and convict's
`conf.get("a.b")` and `conf.getProperties().a.b`. The package is the one
the compiler resolves the name to: a default or namespace import,
`import x = require()` or `require()` of `config` or `convict` that no
repository file answers, through const names and the repository's own
re-exports (`export default config`), never a name as written. The path
continues through a const holding part of the configuration, an object
destructuring of one, and a readonly field initialized with one or
assigned once by its constructor (`this.config = config.get("rabbitmq")`
then `this.config.queues.orders`).

- node-config (`config_documents.NodeConfig`): the configuration
  directory is `NODE_CONFIG_DIR`, by default `config` in the directory of
  the nearest `package.json` around the reading file (where the process
  starts). `default`, the deployment's files (`NODE_CONFIG_ENV`, else
  `NODE_ENV`; comma-separated in order), `local` and `local-<deployment>`
  override each other in that order, JSON before TOML before YAML; then
  the JSON of `NODE_CONFIG`; then a variable `custom-environment-variables`
  maps the setting to (a name, or `__name` without `__format`), where set.
  Variables are what the deployments running the file set (as for
  `process.env` reads). Where none sets the deployment name it is chosen
  at runtime: only `default` and `local` are read, plus the mapped
  variable. A file of a format not read here (`.js`, `.ts`, `.json5`,
  ...) under one of those names leaves every setting unknown. Instance
  (`NODE_APP_INSTANCE`) and host name files are not read. Keys are
  case-sensitive, as node-config matches them.
- convict: the setting is the schema entry at the key path (an object
  with `default`, in the object literal given to `convict()`), whose
  `env` variable where the deployments set it, else its `default`, is the
  text. An instance whose declaring file calls `load`, `loadFile` (other
  than of files named by a value chosen at runtime, `${env}.json`) or
  `set` on it is not read. Deployments that leave the variable unset take
  the `default`, so they agree with those setting it to the same text.
- @nestjs/config: `get(key)` and `getOrThrow(key)` of a `ConfigService`
  (the type the compiler gives the receiver, else its declared type or a
  const the container's `get(ConfigService)` returns). A key whose first
  part names a `registerAs(namespace, factory)` of the repository is the
  property the factory returns (its arrow body or its one `return`,
  nested objects followed): an environment read with its `||`/`??`
  fallback, or a literal. A key naming no namespace is the environment
  variable of that name, with `get`'s second argument as the default. A
  NestJS global prefix read this way (`app.setGlobalPrefix(configService
  .getOrThrow('app.apiPrefix'))`) now applies to the package's routes:
  brocoders' nestjs-boilerplate went from 0 routes (the prefix unread
  blocked the package) to 24 under `/api/v1`; hoppscotch's backend (25
  settings read, env-named keys) and amplication's build manager (settings
  read; its DSG_RUNNER_URL is only in a `.env` with no deployment, so it
  stays unknown) are otherwise unchanged, as is nestjs-rest-microservices.

Edges carry `config_keys` and `config_files` (the document that set the
text, or the schema's file) with the same rule; a value the deployments
set carries none.

| Repository | Before -> after | Note |
|---|---|---|
| Skydipper/doc-executor | 0 -> 2 amqplib publishes | `DOC-DATA`, `DOC-STATUS` from `config/default.json`; the queue held in a mutable field (`this.q`) stays unread |
| Skydipper/doc-writer | 0 -> 1 | `DOC-STATUS`; a queue passed to a base class constructor stays unread |
| DEFRA/fcp-sfd-comms-publisher-stub | 0 -> 2 (SNS publish, sqs-consumer) | convict defaults are null; the Compose service sets `AWS_SNS_TOPIC_ARN` and `AWS_SQS_QUEUE_URL`, read through `const { sns } = config.get('aws')` |
| DEFRA/fcp-sfd-crm, ahwr-message-generator-backend, IgorAugust0/micro-comms | unchanged | Compose passes `${VAR}` through (not literal), sites behind wrappers, or channels the amqplib reader does not recognise |

A client literal whose destination element is a parameter of the function
around it (a wrapper building a writer or reader from what it is given)
takes, like a call argument, each value the function's callers pass
(`argument_from`); a caller's argument that names a string constant takes
the value the type checker gives it (`constant_value` facts), and one that
reads a configuration chain the document value above.

A Go value read from an environment variable through a struct folds to
what the deployments running the file set it to (else the code's own
fallback), like a direct `os.Getenv`: a field an env library sets from the
variable its tag names (cleanenv `env`/`env-default`/`env-prefix`,
caarlos0/env `env`/`envDefault`/`envPrefix`, kelseyhightower/envconfig
`envconfig`/`default` under its prefix, sethvargo/go-envconfig
`env:"NAME, default=x, prefix=P_"`), read through a type such a call is
given the address of or the type argument (caarlos0/env
`ParseAs[Config]()`), under the `Prefix` an options literal gives
(`ParseWithOptions(&cfg, env.Options{Prefix: "APP_"})`; options from
elsewhere leave the names unknown), also through the module's wrappers
as above; a call of the module's own helper that passes a
parameter to a lookup and returns the value, with the parameter it returns
unchanged as the fallback (`getEnv("TOPIC", "orders")`); and a struct field
the module's non-test code writes in exactly one place (a keyed literal
element or an assignment) from such a read or a string constant, which no
code takes the address of, sets positionally, or decodes configuration
into. gofacts gives these as `env_value` (and `constant_value`) facts, so a
caller's argument and each element of a topic list (`GroupTopics:
[]string{cfg.Paid, cfg.Failed}`) fold too.

A field the module writes only from a parameter of the one function or
method that sets it (a constructor, `New(conn, subject) *Server` storing
`subject`) folds, where a method reads it (`s.conn.Subscribe(s.subject,
...)`), to each value the callers of that constructor pass, as a wrapper's
own parameter does (`field_param` facts; needs the SCIP index of the
callers). Every Go broker's destination argument folds through wrapper
callers this way, NATS subjects included.

A string field of a struct parameter (`options.BaseURL` in
`HandlerWithOptions(si, options Options)`, as generated OpenAPI servers
build their routes) folds to what the module's non-test calls of the
function pass for it: a composite literal's element (one the literal leaves
out is the empty string), or a parameter of the caller, followed the same
way through the caller's calls; a caller nothing calls adds nothing. It
stays unknown when no call gives a value, a function on the way is used as
a value (so not every call is static), or a call passes anything else. On
14 untuned Go repositories the generated servers' routes in owncast (241)
and wild-workouts (11) now read `/status` instead of an unknown base before
it (their base router still comes from the caller, so the unknown base
stays as the other alternative); gitea gets the empty string for 28 call
arguments whose fields every caller leaves out, and the others are
unchanged.

A Go router path the program reads at startup takes the value it has where
the file runs: a group, mount or route path argument that is a
configuration key of a type the repository decodes its configuration file
into (`r.Group(global.Config.System.RouterPrefix)`) or an environment read
(`os.Getenv`, an env-tagged field, a helper), whole or as the one operand
of a concatenation that is not fixed (`"/" + cfg.System.Prefix + "/v1"`,
gofacts `part`). The router reader marks the read in the path, and the
contract pass replaces it once the configuration documents and deployments
are known: the one text the documents nearest the file set at the key
(noted as a used configuration value), or what the deployments running the
file set the variable to (else the code's default; values that differ give
one path each). A read nothing gives one text for stays an unknown base, as
before. Python mounts and NestJS/node-config settings already folded their
environment and configuration values this way. On the untuned Go
repositories gin-vue-admin's 201 routes under `system.router-prefix` (set
empty in config.yaml) and go-ldap-admin's 63 routes under `"/" +
system.url-path-prefix` (`api`) now read their paths; the other 13 are
unchanged. A configuration value only the running program knows stays unknown: a
prefix taken from a function's result (`conf.Server().BasePath` behind an
atomic value, `url.Parse(...).Path`) or from a variable written twice.

`path.Join` of texts folds as the standard library joins and cleans them,
an element not known as an unknown part; a configuration or environment
read among its elements is the one part a startup value fills, as in a
concatenation (`path.Join(ui.Base, "static")`). A path with an unknown
part after known text stays unread.

A dependency that loads configuration for its callers counts like the
module's own wrappers: gofacts checks from source each package the module
imports that itself imports a decoder or configuration library
(`decoderPackages`, `configLoaders`, `envLoaders`), and finds there the
functions and methods that hand the value they are given to that library
(Apache Answer's framework `conf.Config.Parse(&c)`, whose implementation
calls `viper.Unmarshal`); a call of one, also through the interface it
implements, decodes the module type it is given. Wrappers one more
dependency away are not followed. On Apache Answer 215 of 237 routes now
read their `ui.api_base_url` prefix from `configs/config.yaml` (empty);
navidrome's routes under `path.Join(conf.Server().BasePath, "/auth")`
now read `/auth/login` after the unknown base (no configuration file in the
repository sets `basepath`), and its event stream route is read; on the 13
other untuned Go repositories no route changes, while gitea, vk and
nebraska gain texts for 49 other calls given `path.Join` results (file and
link paths with an unknown part).

A list of strings folds to its items: a list literal (`[]string{a, b}`,
`["a", b]`) and text split on a fixed separator (`strings.Split(s, ",")`,
`s.split(",")` in Python and JavaScript/TypeScript, Python's `s.split()` on
whitespace) when the text and separator fold. A destination given a list
is a site for each item, so `topics := strings.Split(cfg.KafkaTopics, ",")`
passed to a consumer's constructor gives each topic the variable's value
or default lists. confluent-kafka-go's `SubscribeTopics` and sarama's
`Consume` take a list the type checker does not fix from the callers of
the function around them.

A name that takes each item of a folded list in turn is a site for each
item: a loop variable (`for _, t := range topics`, `for t in topics`,
`for (const t of topics)`), a Python comprehension's variable
(`[consumer.subscribe(t) for t in topics]`), and the first parameter of a
callback given to a JavaScript array iteration method (`forEach`, `map`,
`flatMap`, `filter`, `find`, `findIndex`, `some`, `every`), so
`topics.map((topic) => consumer.subscribe({ topic }))` in a helper whose
callers pass the list subscribes to each topic. A string iterates over its
characters, so only a list gives items. A Go copy of a name into itself
(`t := t`, giving each closure its own loop variable before Go 1.22) holds
the value of the name it copies, so a site after it still takes each item.

A file runs where the units building its nearest directory run it. Where
some of those containers run a language's test runner (`go test`,
`pytest`, `python -m unittest`, `jest`, `vitest`, `mocha`, `npm|yarn|pnpm|bun
[run] test`, read from the Compose `entrypoint`/`command`, the service's
own Dockerfile or a Kubernetes container's command) and others do not, a
test file runs in the former and other code in the latter: an
integration-test container built from the service's directory does not
hide the service's environment or name.

The key the code reads and the key the deployment sets are one node, so a
key joins its readers to the workloads that set it. `getBlastRadius` walks
READS_CONFIG back from a ConfigKey, and takes a ConfigKey or
EnvironmentVariable by qualified name or name as its subject.

A subject that is no qualified name resolves by name: a service by its
name as the startup map shows it (`Deployment/bridge`), its package name,
its directory or the bare name after the slash (`bridge`, which takes the
package and every unit that deploys it together); a declaration by its
short name when only one has it; a configuration key by its path in any
case (`timeouts.regularWorkspace`), or by its last key as a config file
writes it (`regularWorkspace`) when only one key path ends with it. Several
declarations or keys with that name, or no match at all, fail with the
names to pass instead.

The deployment's other configuration files (Helm values and templates,
Compose and `.env` files, ConfigMap manifests) are `File` nodes with
`deployment_config: true`, so the startup map lists the tracked files left
outside the graph (CI, build and lint YAML) apart from them, with a
`Deployed configuration` line counting files, deployed keys, and deployed
keys some code reads.

`tools/kubernetes_selector_oracle` is a Go program that decodes every YAML
file with the Kubernetes API types (client-go scheme) and matches selectors
with apimachinery's `labels.SelectorFromSet`, under the same namespace and
directory scope. With `--kubernetes-oracle BINARY` the comparison tool checks
SELECTS in both directions. No contradictions:

| Repository | Workloads / Services | SELECTS confirmed | Oracle pairs linked |
|------------|----------------------|-------------------|---------------------|
| GoogleCloudPlatform/microservices-demo | 39 / 39 | 38/38 | 38/38 |
| kubernetes/examples | 89 / 56 | 39/39 | 39/39 |

In microservices-demo, 12 workloads take their root from `skaffold.yaml`, and
the one Service whose workload lives in another directory
(`.github/release-cluster`) is not linked.

## Declared bases

Tree-sitter extraction records each base a class or interface names as a
`Supertype` fact (analysis schema 3, `supertypes` capability): Python base
classes and TypeScript/JavaScript `extends` entries are `extends`, a TypeScript
class's `implements` entries are `implements`. Only plain or dotted names are
recorded, without type arguments (`Generic[T]` and `Base<T>` name `Generic`
and `Base`); keyword arguments such as `metaclass=`, splats and call
expressions such as mixins are not.

In files a SCIP index covers (Python through scip-python, TypeScript and
JavaScript through scip-typescript), `deepthought.analysis.tools.scip.bases` takes the base
from the reference the indexer records at the base's last name, as the
compiler or type checker binds it through imports, package re-exports and
aliases:

| Rule | Links |
|---|---|
| `scip.python-base` | a Python base to the one repository class scip-python references there |
| `scip.typescript-base` | an `extends` or `implements` entry to the one repository class or interface scip-typescript references there |

Both are `resolved` and carry the indexer as `producer` and its receipt. A
base the index references outside the repository (installed packages,
TypeScript's own library) gets no edge and counts as `scip_external`, even
when a repository class has the same name. In Python, a declaration of
another name is taken only where an import of the file binds the written name
to it, since scip-python follows `from m import *` re-exports to wrong
symbols. Where the index records no reference at the base, or names a
repository declaration these rules do not take, and in files no index covers,
`deepthought.analysis.tools.tree_sitter.inheritance.resolve_supertypes` applies the call name-binding
rules, whose INHERITS_FROM edges are `name_matched`:

| Rule | Links |
|---|---|
| `tree-sitter.base-lexical-name` | `Base` to a class or interface declared in the scope enclosing the declaration (a Python class body included), then in enclosing function and module scopes of the same file |
| `tree-sitter.base-imported-name` | `Base` to the top-level class or interface that an import binding (aliases applied) names in its linked module file, including one a local `export { C as Base }` exports under that name |
| `tree-sitter.base-module-attribute` | `mod.Base` where `mod` is a module import binding |

A name that is both imported and declared locally, or declared twice, is
ambiguous; builtins and library bases stay unresolved. Neither gets an edge.
INHERITS_FROM edges carry the supertype ID, the base as written, its
`heritage` kind, line and column. `deepthought-graph bases|subtypes --symbol
QUALIFIED_NAME` (MCP getBaseTypes and getSubtypes) return direct edges with an
optional evidence filter, and `get_class_hierarchy` follows them through
classes and interfaces. The original tool emitted the same relation for names
its symbol resolver found; it is now limited to these rules and marked with
its evidence. The SCIP tool's IMPLEMENTS edges add indirect supertypes and
overridden members.
Rust impl blocks and supertraits give `resolved` INHERITS_FROM edges of their
own (see "Rust impls").

`tools/compare_supertypes_with_scip.py` checks each base against the
declaration SCIP references at its last identifier:

| Corpus | Bases | Bases with an in-repository SCIP target | Linked | Confirmed | Contradicted |
|---|---|---|---|---|---|
| Django 5.1.4 `django/` (scip-python 0.6.8) | 1,819 | 1,612 | 1,363 | 1,361 | 0 |
| rxjs 7.8.1 `src/` (scip-typescript 0.6.0) | 55 | 47 | 47 | 47 | 0 |

The two Django links SCIP leaves unresolved are correct by inspection (a base
in an `os.name == "nt"` branch and one imported from `smartif`). Of the 251
Django bases with a SCIP target and no edge, 140 are `module.Base` through a
`from package import module` binding, which the rules do not follow, and 102
are names re-exported by a package `__init__`. Full and incremental analyses
of Django give identical facts.

## JavaScript

TypeScript sources are `.ts`, `.tsx`, `.mts` and `.cts` files, declaration
files (`.d.ts`, `.d.mts`, `.d.cts`) included: the extensions the TypeScript
compiler reads as TypeScript.

JavaScript and JSX sources (`.js`, `.jsx`, `.mjs`, `.cjs`) are analyzed when
`javascript` is selected (`--language javascript`, or `languages=` in Python)
and the `javascript` extra is installed. Go, JavaScript, Python and TypeScript
are analyzed when no language is selected (`syntax.DEFAULT_LANGUAGES`): they
are the languages the engine resolves with compilers, so a repository's files
in any of them are in its graph unless the caller narrows the set. A missing
grammar is reported for each file (`grammar_unavailable`). Compiled `.js` that a
checkout keeps next to its TypeScript sources is analyzed too; exclude it with
`--exclude` when it is not wanted. Declarations, call sites and call rules are the same
as for TypeScript. ES module `import ... from` and `export ... from` statements
are import facts, and so are CommonJS `require("x")` and dynamic `import("x")`
calls, so a CommonJS module gets IMPORTS edges as well.

A variable declared with an arrow function or an anonymous function
expression (`const walk = function* () {}`) is a `Function` declaration with
the variable's name, so calls inside it belong to it. A class field that holds
one (`fetch = async () => {}`, `static make = function () {}`, a `#private`
field too) is a `Method` of the class with the field's name (`static` when the
field is), so calls inside it belong to the field, impact reaches its
callers, and `this.fetch()` links to it. A named function expression keeps no
declaration of its own.

The original import processor returned `<specifier>.ts` for every relative
JavaScript or TypeScript specifier without checking that the file existed. Here
a specifier links only to an analyzed file, where the TypeScript compiler
resolves it (`typescript.compiler-module`, above).

Before the compiler resolved imports, the parser's own rules were checked
against scip-typescript 0.6.2 indexes (allowJs) of two public npm packages with
`tools/compare_imports_with_scip.py` and `tools/compare_calls_with_scip.py`.
The figures below are from those rules; the ground-truth gate now covers
preact with the compiler:

| Corpus | Files | IMPORTS file pairs confirmed by SCIP | Linked calls confirmed by SCIP | Contradicted |
|---|---|---|---|---|
| execa 9.5.2 `index.js`, `lib/` (Node ES modules, `.js` specifiers) | 105 | 257 / 257 | 684 / 684 | 0 |
| preact 10.25.4 `*src/` (bundler, extensionless specifiers) | 37 | 62 / 67 | 173 / 174 | 0 |

Each of the five preact pairs SCIP does not confirm goes to a `.js` file with a
`.d.ts` beside it. The compiler links to the declaration file, while the IMPORTS
edge names the module that runs. The unconfirmed call is `suspended()` in
`compat/src/suspense-list.js`. `suspense.d.ts` does not declare `suspended`, so
SCIP has no target for it. The call links to the function in `suspense.js`. SCIP found no file pair that
Tree-sitter missed in either corpus. Tarball sha256: execa
`9629a8a1dfd74f7c7c7b3b1bbf3a0f6b20ae29bbfae8c25256ad6025b4e62a3b`, preact
`93d4a374795c9b15b8b5edad9294a24cf210e99f3f0fb2b98d00bdb401e7c892`. The SCIP
indexes used a tsconfig with `allowJs`, `checkJs: false` and `nodenext`
(execa) or `bundler` (preact) module resolution. `tests/fixtures/javascript`
and its committed index repeat the check in CI.

### Calls through function values

Some calls go through a value rather than a declared name: a callback
parameter, a function taken from an array, a map or an object of plugins, or
a hook registered and run later. What such a call runs is whatever function
flows to it. The engine reads that from the pinned Jelly call graph
(`@cs-au-dk/jelly` 0.13.0: `DEEPTHOUGHT_JELLY`, else `jelly` on PATH at that
version, else the engine installs it itself, see "Pinned tools" below;
`src/deepthought/analysis/adapters/languages/typescript/callgraph.py`). Jelly is a static
points-to analysis of the analyzed JavaScript and TypeScript files (declaration
files left out). It is required where those languages are analyzed.

Jelly runs with these options:

- `--ignore-dependencies`: the result depends on the repository's files
  alone, with or without node_modules.
- `--no-callgraph-external`, `--no-callgraph-native`,
  `--no-callgraph-implicit` and `--no-callgraph-require`: Jelly reports only
  calls whose callee value its analysis finds. It reports no callbacks it
  assumes unanalyzed or native code makes, and no getter, setter or
  module-load calls.

Each call that no other rule links gets a CALLS edge `jelly.call-points-to`
(`resolved`, `dispatch: points-to`, `producer: jelly@0.13.0`) to each
function Jelly finds. A call whose import the TypeScript compiler finds binds
nothing (`imported_name_not_declared`) gets none. The call must be a parsed
call site that starts and ends where Jelly's call expression does. The
function must be a parsed function or method that ends where Jelly's function
does and holds its start; `const f = () => {}` counts. An anonymous callback
is not a declaration and adds nothing. A run that fails or reaches its
900-second limit adds no edges and is a `jelly_failed` warning. Jelly's
Node heap is limited to 60% of the memory free when it starts (the kernel's
`MemAvailable`, lowered to the room under a cgroup v2 limit), unless
`NODE_OPTIONS` sets one: a project too large for the machine stops Jelly
with a heap error, a `jelly_failed` warning, instead of the system killing
Jelly or the analysis around it. The metadata
counts `js_points_to_calls` (`sites`, `edges`, `error`).

On ky, 971 call sites gain 987 edges. Most are calls of the `ky` instance that
`createInstance` returns. On preact, 133 sites gain 139 edges: `h` aliased to
`createElement`, factory-made `suspend` functions and `c.render` on
components. Jelly takes about 3 seconds on each. Which callbacks Jelly
attributes to unanalyzed libraries (`expect(fn)`) was checked on preact's
tests before those options were set: such edges named the library call as the
caller, so they are left out.

### NestJS injection

A call `this.p.m()` in a class whose constructor parameter property `p`
NestJS injects reaches whatever class the module's providers bind to `p`'s
token. Before this, such a call linked only to the interface or abstract
method it names, so "who calls" the method the application actually runs
came back empty. The TypeScript compiler (`tsmodules/resolve.js`, in the same
programs as module resolution) reads:

- the token of each parameter property: the argument of its
  `@Inject(token)` (`Inject` imported from `@nestjs/common`; the import is
  read, so the package need not be installed), or else the class its type
  names (an interface names none, as in Nest's `design:paramtypes`);
- each class provider `{provide: token, useClass: C}` written anywhere in
  the program, including in arrays spread into a module's `providers`.

Tokens and classes are the symbols the checker resolves the names to
(imports, re-exports and a `const`/`interface` pair of one name followed),
never their spelling. Each such call then gets a CALLS edge
`typescript.call-nest-injected-provider` (`resolved`, `dispatch:
nest-injection`, `producer: typescript@<version>`) to `m` declared by each
provided class, or inherited through `extends`. This edge sits beside the
call's own link. A token bound in two modules to two classes links to both.
`useValue`, `useFactory` and `useExisting` providers, parameters that are
not properties, and properties assigned in the constructor body are not
read. The tool metadata counts `nest_injected_calls` (`sites`, `edges`).
On immich's server, 254 injected properties are bound and 603 call sites
gain an edge, each to one class.

### Pinned tools

The engine installs the pinned tools it runs when they are not configured or
installed at the pinned version: `@vue/compiler-sfc` 3.5.45, `svelte`
5.58.0 and `@cs-au-dk/jelly` 0.13.0 and Yarn 1.22.22 with `npm install --ignore-scripts`
into `<cache>/tools` (`src/deepthought/common/tool_provisioning.py`); the Go
programs it runs (gofacts, genfiles, gocallgraph) are built from their
source into the cache with `go build`, downloading their pinned modules once. The cache is `$DEEPTHOUGHT_CACHE`,
else `$XDG_CACHE_HOME/deepthought`, else `~/.cache/deepthought`. An install
goes into a scratch directory and is renamed into place, so concurrent runs
never see half of one, and a second run reuses it. A tool named by its
environment variable is used as named and never replaced. When an install
cannot run (no npm or go on PATH, no network, a failed install), the run
fails with the installer's error: no tool is skipped.

### Vue single-file components

A Vue component (`.vue`) is a TypeScript source: what the engine reads of it
is its script. Vue's own parser, `@vue/compiler-sfc` 3.5.45 (the parser Vue's
build tools and language tools use: `DEEPTHOUGHT_VUE_COMPILER_SFC` naming its
package directory, else the global package beside node at that version, else
the engine installs it itself, see "Pinned tools" above), finds the
`<script>` and `<script setup>` blocks and their `lang`
(`src/deepthought/analysis/adapters/frameworks/vue/sfc.py`, `vuesfc/blocks.js`). Every byte outside those
blocks is blanked, line breaks kept, so every line and column of a fact is the
component's own. The source is read as TypeScript, or as TSX when a block is
`lang="tsx"` or `"jsx"`. The template and styles are not read, and a block
written with `src` has no content in the component. The package is required
when a workspace has a component: a missing or different version is an error,
not an empty result.

The TypeScript compiler reads the same script as a file `X.vue.ts` (or
`X.vue.tsx`) beside the component, as Vue's language tools once did, and a
config's `include` matches components. Its own resolver then resolves
`import Comp from "./Comp.vue"` and aliases (`@/components/Comp.vue`) to the
component, and resolves the component's own imports with the options of the
config that includes it. Every path the compiler writes names the component.
scip-typescript does not index components, so their calls are bound as in any
file no index covers.

### Svelte components

A Svelte component (`.svelte`) is read the same way, through Svelte's own
parser, the `svelte` 5.58.0 compiler (`DEEPTHOUGHT_SVELTE` naming its
package directory, else the global package beside node at that version, else
the engine installs it; `src/deepthought/analysis/adapters/frameworks/svelte/sfc.py`,
`sveltesfc/blocks.js`). It finds the module script (`<script module>` or
`context="module"`) and the instance `<script>` with their `lang`; every
other byte is blanked, lines kept, and the source is read as TypeScript. The
markup and styles are not read. The TypeScript compiler reads the script as
`X.svelte.ts` beside the component, as for Vue, so `import Card from
"./Card.svelte"` and aliases resolve to the component and the component's own
imports resolve with its config's options.

## Go

Go sources (`.go`) are analyzed when `go` is selected (`--language go`) and the
`go` extra is installed; like JavaScript, it is one of the default languages. Declarations
are functions, methods, named types and interface method elements. A method is
named by its receiver type (`Server.Start` for `func (s *Server) Start()`,
`Box.Get` for `func (b Box[T]) Get()`), because Go declares methods at top
level, not inside the type. A named type's kind is `Struct`, `Interface` or
`Type` from its underlying type, and `type A = B` is a `TypeAlias`. Interface
method elements and types declared inside functions are nested by CONTAINS.

Import specs are facts (path, alias, `.` as `*`, `_` binds nothing). When Go
is selected, each `go.mod` file is read too: its `module` directive (line or
block form) becomes a `packages` fact of kind `module` and a `module` property
on its File node; a `go.mod` without one is `partial` with a `syntax_error`.
An import resolves by `tree-sitter.go-module-package` only inside the
importing file's own module, the nearest enclosing `go.mod`: the path after
the module path (whole path elements only) names a directory below that
`go.mod`, and the import links to every non-test file of the package there.
An import path under another module of the repository (the `go.mod` whose
module path is the longest whole-element prefix of it) resolves the same way
below that module by `tree-sitter.go-repository-module-package`: the copy the
repository holds, which a `replace` directive or `go.work` points the import
at (or the release it holds). On wild-workouts, navidrome, river and
nebraska this links 124, 14, 3,898 and 5 more calls (none lost); navidrome's
plugin modules add 278 ambiguous calls between build-tagged twins.
Other outcomes stay unresolved or ambiguous, with a reason:

| Reason | When |
|---|---|
| `outside_module` | the path is not under any module in the repository (standard library, third-party) |
| `other_repository_module` | the directory the path names lies in a nested module whose own module path does not prefix it |
| `multiple_repository_modules` (ambiguous) | more than one `go.mod` in the repository declares the module path |
| `no_analyzed_file` | no analyzed Go file of an importable package is in that directory |
| `main_package` | the directory holds only `package main`, which cannot be imported |
| `multiple_packages` (ambiguous) | non-test files in the directory declare more than one importable package |
| `go_module_path` | the importing file has no enclosing `go.mod` |

Calls are recorded as written, including selector calls such as `fmt.Println`.

Each Go file's `package` clause is a fact (`packages`, part of snapshot
identity) and a `package` property on its File node. A Go package is the files
of one directory that declare the same package, so an external test package
(`package x_test`) and a `//go:build ignore` generator declaring `package main`
are separate packages. A bare call `f()` links by
`tree-sitter.call-package-name` to a function another file of the same package
declares at top level. Build constraints are not evaluated: if
`plat_linux.go` and `plat_darwin.go` both declare `plat`, the call is ambiguous
and gets no edge.

A package-qualified call `pkg.F()` links by `tree-sitter.call-module-attribute`
when `pkg` is bound by a resolved import and a file of that package declares
`F` at top level. An aliased import binds its alias; an import without one
binds the imported package's declared name (from its `package` clause), not
its directory name. Imports outside the module bind nothing, and local
variables that shadow a package name are not checked (name_matched). Method
calls (`x.M()`) and conversions are not linked.

Checked against scip-go 0.1.26 indexes with
`tools/compare_go_declarations_with_scip.py` and
`tools/compare_calls_with_scip.py --language go`:

| Corpus | Declarations matched by scip-go (same file, line and name) | scip-go only | Receiver mismatches |
|---|---|---|---|
| cobra 1.8.1 | 580 / 585 | 0 | 0 |
| gorilla/mux 1.8.1 | 235 / 238 | 0 | 0 |

| Corpus | Linked calls confirmed (same file + package + qualified) | Contradicted | Calls with an in-repo SCIP target that are linked |
|---|---|---|---|
| cobra 1.8.1 | 998 / 998 (438 + 545 + 15) | 0 | 998 / 2,096 |
| gorilla/mux 1.8.1 | 404 / 404 (255 + 143 + 6) | 0 | 404 / 820 |
| go-chi/chi v5.0.12 | 416 / 416 (150 + 227 + 39) | 0 | 416 / 948 |
| spf13/viper 1.18.2 | 430 / 430 (113 + 286 + 31) | 0 | 430 / 1,061 |

A further 35 chi links are in `_examples/`, which scip-go does not index, so
nothing confirms or contradicts them.

The eight declarations scip-go has no global symbol for are five types declared
inside test functions, two interface method elements, and `preExecHook` in
`command_win.go`, which a Linux build excludes. The calls that stay unlinked
are mostly method calls and conversions.

Import links are compared per (file, package directory) pair across
directories with `tools/compare_imports_with_scip.py --language go`, against
directories scip-go saw a reference into:

| Corpus | Imports linked / in-module | Package pairs confirmed by scip-go | scip-go only |
|---|---|---|---|
| cobra 1.8.1 | 12 / 12 | 11 / 11 | 0 |
| gorilla/mux 1.8.1 | 4 / 4 | no cross-directory pairs | 0 |
| go-chi/chi v5.0.12 | 43 / 43 | 18 / 43 | 0 |
| spf13/viper 1.18.2 | 12 / 12 | 12 / 12 | 0 |

The 25 chi pairs scip-go lacks are all in `_examples/`, which the go tool, and
so scip-go, skips; they are ordinary imports of the chi packages. Every other
import in these corpora names the standard library or a third-party module
(`outside_module`).

### Go templates

A page an `html/template` or `text/template` template renders reads the
fields of the data the code hands it, and those reads are links like any
code's (`src/deepthought/analysis/adapters/languages/go/toolchain/templates.py`,
gofacts `template_read` and `template_execute`). gofacts follows each
`Execute` and `ExecuteTemplate` call back to:

- the template it runs: `ExecuteTemplate`'s constant name, or the root name a
  `Template` gets from `New(name)` or its first parsed file, followed through
  the module's own functions that pass the name on (a `Render(w, name,
  data)` helper the handlers call) a few calls up;
- the files the template was parsed from: `ParseFiles`, `ParseGlob` and
  `ParseFS` patterns (matched on the file's last path segments), through
  `template.Must`, chained `New`/`Delims`/`Funcs`, package variables, struct
  fields and locals assigned once, and module functions returning a
  template (their parameters bound to the call's arguments; when the
  patterns are computed from them, the file names the call hands over name
  the files). Constant `Delims` pairs are tried on every template file;
- the data: the type of the argument, or, for a map literal of string keys
  (in place or a local assigned one and filled with `m["k"] = v`), each
  key's value type.

The template's parse tree (`text/template/parse`) is then walked with that
type as its dot: field and method chains, `with` and `range` (which change
the dot, with their variables), `$` and declared variables, and each
`{{template}}` it calls, with the dot it hands that template. Each member
declared in the repository is reported with the file and line declaring it
(promoted fields at their own struct). A template file the code runs becomes
a File node (`language` `template`, `tree-sitter.repository-contains-template`),
which reads each field (`READS_FIELD`) and calls each method (`CALLS`) at the
line of the read (`gofacts.go-template-read`); the function or method holding
the call that names the template (or hands an `Execute` its data, outermost
through the module's functions) `CALLS` every template file the run enters
(`gofacts.go-template-execute`). So a field's readers include the pages that
show it, and their callers the handlers rendering them. Template file bytes
are part of the gofacts run key.

On go-shiori/shiori its three pages read 18 bookmark fields through a
`$$`-delimited set parsed from an embedded file system and a render helper
taking a `map[string]any`; on tailscale/golink seven pages built by a helper
from their file names read 57 fields of their typed page data, each page
through the base template it is rendered in. No field read was left unbound
and no other link changed. A template whose name or data the code computes
at run time (a name built from a request, data from an interface parameter
no caller fixes), templates parsed from strings, and renderers a framework
runs in its own code (gin's `HTML`, echo's `Renderer`) are not followed.

### Jinja templates

Python code renders Jinja templates the same way, and their reads are linked
the same way, through the type checker rather than by name
(`src/deepthought/analysis/adapters/languages/python/toolchain/templates.py`).
A render call is a call of Flask's `render_template` or `stream_template` or
of Starlette's (and so FastAPI's) `Jinja2Templates.TemplateResponse`, as
pyright resolves the callee (when the library is not installed, a file
importing it). Its template name must be a constant: the template is the
project's file (`.html`, `.htm`, `.jinja`, `.jinja2`, `.j2`, `.xml`, parsed
by Jinja 3.1.6) whose path ends with the name, nearest the calling file and
then the fewest folders deep. Its context is the call's keywords, or a dict
built in place, held by a local (with the keys set on it later), or returned
by a function of the project (each `return` of one, a few calls deep).

The template's syntax tree is then written back as Python that pyright reads
in place of the code (an edited copy handed to the language server, never
written to disk): before the statement holding the context, each key becomes
a variable assigned the key's own expression, and each expression of the
template becomes the Python it stands for: attribute and constant-key reads,
calls, `first`/`last`/`default`, `for` (its names bound to the loop),
`with` and `set`; included and extended templates are read with the same
context. Pyright's definition of each attribute is the field or method read.
The project's declared packages are installed for pyright as they are for
scip-python, so a value coming from a library (a SQLAlchemy query) has its
type. Reads and runs land as for Go (`jinja.template-read`,
`jinja.template-run`): the template File `READS_FIELD` each field and
`CALLS` each method, and the function holding the render call `CALLS` every
template file it enters.

On a FastAPI to-do app (SQLAlchemy models, contexts held by locals) its
three templates read 5 fields and six render calls link their pages; on
AutomationPanda/bulldoggy-reminders-app (pydantic models, contexts built by
helper functions, HTMX partials included in pages) 29 reads bind (2 do not:
library members) and 14 render calls link their templates. A name or
context computed at run time, macros' arguments, Django templates and
renderers called through the project's own wrappers are not followed.

### Vue component templates

A Vue single-file component reads the members its template names, and Vue's
own language tools already type that template as TypeScript, so the reads
are taken from them (`src/deepthought/analysis/adapters/languages/typescript/templates/vue.py`).
@vue/language-core (pinned through vue-tsc 3.4.3) writes each component as
the code vue-tsc checks: the script and every template expression in the
scope the template gives it (props, the bindings of `<script setup>` or the
Options API, `v-for` and slot variables, refs unwrapped), with a source map
back to the component. @volar/typescript serves that code to the TypeScript
compiler (the project's own when it installs one) for every tsconfig of the
workspace that includes components, and each name the map leads back into
the `<template>` block is resolved by the type checker. A property or method
declared by an interface, type literal or class of the project outside the
component is a read (`vue.template-read`): the component's File node
`READS_FIELD` the field (a SCIP field at that line) or `CALLS` the method.
The workspace's packages are read from the copy the run installs them into,
since `ref`, `defineProps` and stores are typed by the library.

On mutoe/vue3-realworld-example-app (generated API types, `<script setup>`
props) all 81 reads bind; on the Vikunja frontend (255 components, a
generated API client, composables) 912 of 969 bind, the rest being members
of nested inline object types, which have no Field node. Without installed
packages the component's context is untyped and nothing is read; which
parent component renders which child is left to the component imports.

### Files the code names by path

Code reaches many repository files by naming them in a string rather than
importing them: migration lists, SQL files it reads, templates, static assets,
configuration and test data. Each language plugin reads, from the syntax tree,
the string literals written in full (no interpolation or escapes; docstrings,
import sources and Go struct tags left out) and the patterns a language packs
into its build (Go `//go:embed`) (`tree_sitter.file_names` contribution point;
`src/deepthought/analysis/tools/tree_sitter/file_names.py` resolves them). A
string that reads as a relative path with a `/` or `.` in it is looked up
against the writing file's folder, then each folder a pattern in that folder
embeds, then each folder above it up to the repository root; the first folder
holding a file of that path wins. When none does and the name has a `/`, a
file whose path is the name plus one or more extensions is named (up to four),
for code that adds the extension itself, and the link is marked `completed`.
A pattern names every file it matches, and every file under a folder it
matches.

The innermost definition holding the name (else the file) gets `NAMES_FILE`
to the File (added, without a `language`, when no language tool reads it),
with `line`, `column`, `text`, `base` (the folder the name was read against)
and `completed` (`tree-sitter.code-names-file`; patterns
`tree-sitter.code-packs-files`). On go-shiori/shiori every migration file is
linked twice: from the embed pattern, and from the migration lists naming
`postgres/0002_created_time` without its `.up.sql`. On a Python app the
handlers serving a favicon and a logo and the settings loading `config.json`
get links; on djangoproject.com the RequireJS module names in its scripts
resolve to the module files. Names built at run time, names read against a
folder the code computes (a templates folder handed to a renderer) and files
outside the repository are not linked.

### pytest fixtures

pytest hands a test the fixtures its parameters name, so the test depends on
them without calling them (`deepthought.analysis.adapters.frameworks.pytest.fixtures`). Each test function
(`test*`), test method (`test*` in a class named `Test*`) and fixture in a
test module (`test_*.py`, `*_test.py`) or `conftest.py` has a USES_FIXTURE
edge to each fixture it requests, with the `line` and `name` written:

| Rule | Links |
|---|---|
| `pytest.fixture-parameter` | a parameter without a default value (after a method's `self`) to the fixture of that name |
| `pytest.fixture-usefixtures` | a string in `@pytest.mark.usefixtures(...)` on a test or test class to the fixture of that name |
| `pytest.fixture-autouse` | a test, at its `def` line, to each `autouse=True` fixture it sees and does not request by name |

A fixture is a function decorated `@pytest.fixture` or
`@pytest_asyncio.fixture` (or `fixture` imported from either), named by its
`name=` argument when that is a string. A name is looked up as pytest looks
it up: the test's class, its module, then `conftest.py` in the module's
directory and each directory above it, nearest first; a fixture requesting
its own name gets the one it overrides. A parameter that
`@pytest.mark.parametrize` on the test or its class gives values directly
(not `indirect`) requests no fixture. All three rules are `pattern_matched`.
This is a rule over the source read with Python's `ast`, because pytest's
own listing (`--fixtures-per-test`) imports the project and runs its
plugins. Fixtures from plugins and `pytest_plugins`, `pytestmark`,
`getfixturevalue`, fixtures inherited from a test class's base classes,
and `python_files` or `python_functions` settings in
configuration are not read, and neither is a file `ast` cannot parse (see
"Python versions" below). `get_impact` follows USES_FIXTURE backwards, so
a change to code a fixture calls reaches every test that requests it.

### FastAPI dependencies

`Depends(get_db)` and `Security(auth)` hand FastAPI a function or class to
call when an endpoint runs, so the endpoint depends on it without calling it
(`deepthought.analysis.adapters.frameworks.fastapi.dependencies`). Each such use is a USES_DEPENDENCY
edge to the dependency, with the `line` and UTF-8 byte `column` where it is
written, its `name`, the `injector` (`Depends` or `Security`), and the
indexer that resolved it (`producer`, `receipt`):

| Rule | Links |
|---|---|
| `fastapi.depends` | a declaration (or file) to the function or class a FastAPI `Depends` or `Security` call names |

Both ends come from the scip-python index, so the rule is `resolved`. A
call written `Depends(...)` or `Security(...)` (or under a name one of them
is imported `as`) counts only when the index resolves its callee to
FastAPI's own `fastapi.param_functions` `Depends` or `Security`, or to the
`fastapi.params` classes of those names. The dependency is the
first argument or `dependency=`. For a `Depends()` with neither, it is what
FastAPI calls: the parameter's annotation, or the `T` of
`Annotated[T, Depends()]`. It is linked only when the index resolves that
name to exactly one parsed declaration. The declaration that depends on it
is the function whose parameters or decorators (`dependencies=[...]`) hold
the call, else the innermost function around the call, else the file (an
app or router made with `dependencies=[...]`). Python's `ast` reads only that
placement; FastAPI itself is never imported or run. `get_impact` follows
USES_DEPENDENCY backwards, so a changed dependency reaches its endpoints.

A dependency written as a call (`Depends(get_current_user(required=True))`,
`Depends(get_repository(UsersRepository))`) is what that call returns, which
FastAPI then calls: each name the called function's own `return` statements
give (either arm of a conditional, any operand of `and`/`or`, a function it
defines inside) that the index resolves to one parsed declaration. The edge
keeps the factory's name and carries `factory` (its `file:line`). A factory
whose results the index does not resolve (a class called in place) stands
for them. Before, such a call linked nothing: on fastapi-realworld every
endpoint reached its login dependency only this way, and now 57 more edges
link endpoints to the functions that read the token and the repositories. On five of Airflow's API route modules, the 42 `Depends(requires_access_*(...))` permission checks now each reach the `inner` check the factory returns (none before).

A type alias of `Annotated[T, Depends(f)]` (`SessionDep = Annotated[Session,
Depends(get_db)]`, at module, class or function level, or a `type`
statement) injects `f` wherever a parameter is annotated with it. The index
resolves the annotation to the alias's definition, and the function holding
the parameter gets the edge, at the place the alias is written, with `alias`
set to the `file:line` that defines the alias. The alias line itself is not
a use.

Not read: a dependency given as an instance (`Security(scheme)` with
`scheme = HTTPBearer()`), whose class's `__call__` runs; dependencies built
at run time (`Depends(make_dependency())`, a loop variable); an alias of an
alias, or an alias written inside another annotation
(`Optional[SessionDep]`); files no scip-python index covers; and files `ast`
cannot parse (see "Python versions" below).

On fastapi 05e6df7 there are 412 uses: 391 `Depends` and 21 `Security`. 47
come through aliases, 21 are on an app or router, and 14 are `Depends()`
calls of the parameter's type. A text search for `Depends(`/`Security(` with
a plain name finds 475 sites. The ones not linked are instances (security
schemes), dependencies built at run time, and examples inside docstrings.
Samples of 15 direct links and 8 alias links, checked against the source,
were all correct. On the full-stack-fastapi-template backend (77e550a) 39
uses are linked: 20 `SessionDep` and 13 `CurrentUser` parameters through
their aliases, and 6 `dependencies=[...]`. The one `TokenDep` parameter
injects an instance and is not linked. That template's `app/api/deps.py`
uses Python 3.14 syntax (`except A, B:`), which the declared Python 3.14
reads (see below).
`tools/check_impact.py` matches on every compared seed: 117 of 117 (136
dependents) over fastapi's `docs_src/dependencies`, `docs_src/security` and
`docs_src/sql_databases`, and 152 of 152 (594 dependents, 3 seeds over the
output budget not compared) over the whole template backend.

### Calls through parameters

`def apply(f, x): return f(x)` called as `apply(double, 3)` runs `double`.
A call written as a parameter's name that no other rule links gets a CALLS
edge to each function, method or class passed to that parameter (rule
`python.call-parameter-value`, evidence type `resolved`, `dispatch:
parameter`; `src/deepthought/analysis/adapters/languages/python/value_calls.py`, facts read by
`python_parameter_calls.py` with Python's `ast`).

- A call that the index or pyright links to a parsed function binds its
  arguments as Python does: positional arguments in order, after `self` or
  `cls` for a method called through an instance or for a class method
  (not for one called through its class, nor for a `staticmethod`), to
  `__init__` for a class called, keyword arguments by name, and nothing
  after a `*` or `**` argument.
- An argument is a value of its parameter when the SCIP index resolves its
  name (or the last name of a dotted name) to a parsed function, method or
  class. A decorator written as a name gets the function it decorates.
- A caller that passes its own parameter on as a bare name (`def
  forward(g): apply(g)`) passes every value of that parameter, to any
  depth.
- The calls of a parameter are the calls written as its bare name in the
  function's body, including in nested functions and lambdas, unless one
  of them binds the name again. A parameter that the body rebinds anywhere
  (`f = f or default`) takes part in nothing.

No maintained tool answers this for Python. pyright and scip-python
resolve names, not values flowing into a parameter, and the points-to call
graph tools do not run on current Python (PyCG was archived in 2023 and
fails on 3.13; pytype was retired in 2024). The binding is therefore this
rule's, over names the index resolves. Not followed: values stored and read
back (`self.steps.append(step)`, then `for step in self.steps: step()`),
values taken from containers or returned from calls, and arguments passed
through `*args` or `**kwargs`. The tool metadata counts
`python_parameter_calls` (`sites`, `edges`).

The caller and callee queries (`getFunctionCallers`, `getFunctionCalls`)
also return the REFERENCES_FUNCTION edges of a function passed as a value
(a handler given to a router, a callback, a middleware, a table entry), in
every language, and each row's relationship type says which it is.

In `getBlastRadius`, code that passes the changed function as a value is a
place ("passes X as a value"), but when code of the graph calls that
function (a dispatcher holding the handler, a job runner calling the job
table's entry) the walk does not go on to the passer's own callers: the
change runs through the caller, and the passer only stores it. Before, a
handler's radius climbed from its route registration into server startup
and from there to every table startup touches. On vikunja the 25 sampled
functions with both kinds of user drop from 111 to 74 places
(`GetConfigValueFromFile`), 74 to 11 (`GetLegalLinks`: forty unrelated
`init` route registrars) and so on for 11 of them; on immich a job
handler's radius drops from 97 places (every service that queues a job) to
4 (the runner and the job service that calls it).

The walk does go on to the callers of code that returns a value built from
the changed function: the function is named inside a return statement or an
arrow function's expression body, directly or inside a call, literal or
chained method there (`return bindClientFunc({clientFunc: Client.patch})`,
`return partial(handler, 1)`, `return web.Handler{Fn: patch}`). Those callers
receive the function, so the change runs through them. The SCIP use binder
reads this from the syntax around each site and sets `returned: true` on the
REFERENCES_FUNCTION edge; a site where the name is called, or handed to a
call whose value is dropped (a route registration), does not count. On
immich 180 of 408 function references are returned (query helpers passed to
`.select()` in returned queries), on vikunja 84 of 4,332, on wild-workouts
none after excluding calls.

Code that runs the changed function only through a value it holds (a field,
a parameter or a variable the call graph tools resolve: `h.HandleFunc(c, w,
r)` running every registered handler, `fn()` in a list of pending
callbacks, a migration runner) is a place, but the walk does not go on to
its callers or its own effects: it runs whatever value it was given, so they
do not change with this one. A call through a value is a CALLS edge whose
dispatch is `vta`, `points-to` or `parameter` and whose written name is not
the target's. Two cases still walk on. Code that names the function, or an
interface method dispatching to it, as a value itself picked the value it
runs (`ref = skip ? skipLocked : updateLocked`, `write := storage.Write`).
And a passer the walk stopped at that also calls the running code
(`Each(ids, patch)`) hands the function on, so the walk goes on from it. On
vikunja a file blob's removal drops from 203 places to 114 (every request
handler that commits a transaction ran the pending-callback dispatcher), a
storage backend's Remove from 229 to 140, and a data directory helper passed
to a path resolver from 46 to 4 (the resolver's other callers pass another
helper); on immich nothing changes.

### Python versions

The pytest fixture and FastAPI dependency rules read sources with Python's
`ast`, which parses only the syntax of the interpreter it runs in
(`deepthought.analysis.adapters.languages.python.ast_facts`, `deepthought.analysis.adapters.languages.python.runtime`). So the
sources are read by the newest Python the repository declares: the first
entry of each `.python-version` file and each `pyproject.toml`'s
`requires-python` (virtual environments and `node_modules` are skipped).
When a declaration admits nothing newer than the running interpreter, the
running one reads them itself, since newer Pythons parse older syntax.
Otherwise uv (a pinned dependency of the `python` extra) finds that Python,
installing a managed CPython when none is present, and the facts are read
by a script run there that uses only the standard library. The
`python_interpreter` metric gives the version that read them, the
declarations, whether it was a managed interpreter, and any errors.

When no declared Python can be obtained (uv missing included), or it fails,
the running
interpreter reads the sources, and each reason is a
`python_interpreter_unavailable` warning. A file the chosen interpreter
still cannot parse is named in a `python_ast_unparsed: FILE: ...` warning
and listed with the interpreter version in the `python_ast_unparsed` metric.

On full-stack-fastapi-template (77e550a, `requires-python = ">=3.14,<4.0"`),
an analysis running under Python 3.13 reads the backend with a uv-managed
3.14.6. `app/api/deps.py` parses, and all 39 dependency uses and 147 fixture
uses are found with no warning.

### Interface implementations

Nothing in Go declares that a type implements an interface. scip-go, which
type-checks each package, records the answer as `is_implementation`
relationships on the symbols of named types and methods (ingested as
`Definition.implements`), and `deepthought.analysis.tools.scip.implements` links them
(`scip.go-implementation`, `resolved`, with the indexer and receipt as
`producer` and `receipt`): a struct or other named type IMPLEMENTS an
interface, and an interface method DISPATCHES_TO the method, when both are
declarations of the analyzed files. The type checker's method sets count
pointer receivers, promoted methods and embedded interfaces, so on chi this
adds 7 implementations (`middleware.WrapResponseWriter` by its five writers,
`LogFormatter`) and 5 dispatches that comparing method sets misses, and
loses none. An interface declared outside the repository (`io.Reader`,
`error`) has no declaration to link to.

gofacts, which type-checks every module of the repository from source,
asks the compiler's own question for every pair it can see
(`gofacts.go-types-implementation`, `resolved`, `deepthought.analysis.adapters.languages.go.toolchain.types_implements`):
for each named type and each interface with methods that the module's
packages, and the packages they import, declare in the repository,
`types.Implements` on the type or a pointer to it. Each interface method
DISPATCHES_TO the method the type's method set selects for it, promoted
from an embedded type or not. It reads each package and its test variant
(each imports the non-test variants of the others, so neither mixes types),
so in-package tests change nothing and fakes in `_test.go` files are read,
and it reaches across modules: an interface a consumer package declares for the
one method it needs (`type RuleReader interface{ GetRule(...) }`) is
implemented by a type of another module of the repository that a replace
directive points to, and by a type that gets that method from an embedded
type. Neither scip-go (one module per run) nor the method-set rule (one
module, no promotion) records those. A generic type is checked as
instantiated with its own type parameters, against every interface and
against each generic interface of as many type parameters instantiated with
the same ones (`commandLoggingDecorator[H]` implements `CommandHandler[H]`):
on wild-workouts, river and navidrome that adds 8, 53 and 10 pairs, none
lost. Constraint interfaces and interfaces declared inside a function are
left out. Its pairs and
scip-go's are both kept; where both record a pair, scip-go's stands.

The method-set rule below now stands only for files the type checker could
not read (no Go toolchain, a module that failed to download or check) and
for interfaces declared inside a function. Before the type checker's pairs
it stood wherever scip-go recorded nothing it could: for types of files no scip-go index covers; for interfaces declared
inside a function (scip-go reads only package-level types; miniflux's
`acceptEncoding.sizer`); for a type and an interface indexed by separate
scip-go runs (packages in directories `./...` skips, such as `testdata`, get a
pass of their own); and where the type and the interface are in
different packages and either package has in-package `_test.go` files.
scip-go 0.2.7 then reads that package's declarations from its test variant,
whose named types are not the ones the other package's signatures name, and
`types.Implements` fails: on simplebank, `mockdb.MockStore` is recorded for
no interface, though `var _ db.Store = (*mockdb.MockStore)(nil)` compiles,
and on grpc-go `grpc.Server` is recorded for none of the four interfaces of
other packages it implements. On grpc-go scip-go adds 363 implementations
and 243 dispatches, and on sqlc 1 implementation, with none lost. The type
checker's pairs cover that case, promoted methods included.

Elsewhere `deepthought.analysis.adapters.languages.go.interfaces` compares method sets
(`tree-sitter.go-interface-method-set`, `name_matched`). Each Go function,
method and interface method records `Definition.signature`, its parameter and
result types without names (`(string,[]byte)(error)`, `...T` for a variadic
parameter), and each interface records `Definition.embeds`, the elements it
embeds as written. A named type in a signature is tied to its package: a
package of the analyzed files by its directory, another by the one import of
the file whose alias, or conventional name (the last path element without a
`/vN` or `.vN` suffix or `go-` prefix), is the qualifier. `byte` and `uint8`,
`rune` and `int32`, and `any` and `interface{}` are the same type.

A struct or other named type (or a pointer to it) implements an interface of
its own module when, for every method of the interface, it declares exactly one
method of that name with the same signature; an unexported method matches only
in the interface's package. The interface's methods are its own and those of
what it embeds: an interface of the same module, `error`, or an exported
standard library interface listed in `src/deepthought/analysis/adapters/languages/go/std_interfaces.json`
(`go list std | grep -v -e internal -e vendor | go run
tools/go_std_interfaces.go`, written from go/types). The type IMPLEMENTS the
interface, and each interface method DISPATCHES_TO the type's method, so
impact reaches the callers of an interface method from a changed
implementation (see "Impact").

Each call through an interface method or a function value also gets the
targets the Go toolchain itself computes: the pinned `golang.org/x/tools`
call graph (`callgraph@v0.53.0 -algo=vta -test`, run per package offline from
the module cache, `deepthought.analysis.adapters.languages.go.callgraph`; `gocallgraph/main.go` runs its
analyses in one process) gives, for each dynamic call
site, the functions and methods that variable type analysis says may run
there. Each becomes a CALLS edge from the caller with rule `go.call-vta`,
`dispatch: vta` and `producer: callgraph@v0.53.0`; the site is the parsed
call whose callee's last name ends at the call's opening parenthesis, and the
target the parsed function or method of the callee's name whose span holds
the callee's position. Generics are instantiated before the analysis, so a
call made in or into generic code has an edge per instantiation; the CALLS
edge keeps them as `instances`, each "caller|callee" type arguments (full
type strings, "" for code that is not generic). A generic decorator's call
to what it wraps then names, for each command type, only that type's
handler, and a walk that entered the decorator with one instantiation
follows only that instantiation's calls (`query/shape/flows.py`). Calls of
function values (handlers, callbacks) are linked this way only. The tool is required where the analyzed files include a
`go.mod`. `$DEEPTHOUGHT_GO_CALLGRAPH` names it, else
`deepthought-gocallgraph` on PATH (`go install .` in
`src/deepthought/analysis/adapters/languages/go/native/gocallgraph`, as offline hosts need) if built from that
module with x/tools v0.53.0 (`go version -m`), else the engine builds it into
its cache (see "Pinned tools" under JavaScript); a binary it cannot have, or
one not built from that source and version, fails the run. (x/tools v0.31.0, pinned before, panicked building Go 1.27's standard library into SSA, so every package failed there; v0.53.0 builds it and gives the same edges on Gitpod.) Each
package of an analyzed Go file is its own program, loaded with its tests,
since a Go binary is one main package or one package's tests and what they
import: values of two programs never meet, so a type of one example's main
package cannot reach a call in another package's tests. VTA follows values
through every function of a program, code nothing calls included, so each
package is also analyzed with rapid type analysis (`-algo=rta`, from the
program's main or its tests) and only the edges both report are kept: on chi this drops
the example handlers' writes into the Compress middleware, which no example
installs. A library package with neither a main nor tests has nothing to
reach it from and keeps the VTA edges. Both analyses run on one load and
SSA build of the program, which prints only its dynamic calls under the
analyzed root: two `callgraph` runs loaded and built it twice and formatted
every edge, static calls included (gigabytes for a large program). On Gitpod
packages the edges are the same and a package takes a third to a half of the
time. RTA's edges are derived from its reachable functions and runtime
types without the call graph `rta.Analyze` would build (every static call
of every reachable function, none printed), each package's syntax trees and
type maps are freed once its SSA form is built, and memory goes back to the
system between the two analyses: on coder's `codersdk/workspacesdk/tunneler`
program (its tests and all they import) the peak resident size fell from
8.5 to 6.8 GB and the run from 557 to 347 seconds, with byte-identical
edges. Programs run side by side, one per CPU
(`DEEPTHOUGHT_GO_CALLGRAPH_WORKERS` overrides this), each starting only
while free memory (the kernel's `MemAvailable`, or less under a
container's cgroup v1 or v2 memory limit, page cache counted as free,
less what the running programs hold in swap) holds 4 GB for it and the
room each running one (what it holds, resident or swapped out) may still
grow into up to 4 GB, which is also each one's Go memory limit
(`GOMEMLIMIT`). A running program's swapped-out memory counts as held, not
free: on a 15 GB box with 8 GB of swap, counting only resident memory let
three programs of 4 to 6.5 GB each run at once and paged the analysis
itself out. The analysis's own swap does not count: it waits while the
programs run and takes nothing back, and counting it held a 15 GB box whose
analysis sat 4 GB in swap to one program at a time (16 hours for a prep
that took under 4 before). A program can still outgrow its share after it
starts (two of one repository's packages reached 7 GB each on a 14 GB box
and paged each other for hours): while several run and free memory (less
the running programs' swap) is under 512 MB, the youngest is stopped
(`SIGSTOP`), its pages swap out once and stay out, and no other program
starts; the oldest stopped one continues when no other runs. Its timeout
counts only the time it runs. The kernel is told to stop a call graph program before the
analysis that runs it (`oom_score_adj` 1000), and a program stopped by a
signal it did not ask for (not its timeout) runs again alone, so a crowded
moment costs time, not edges: reserving 6 GB for each running program on
top of what it held ran Gitpod's 322 programs one at a time, and two of its
installer's programs at 5.6 GB each still met and one was killed. Gitpod's
programs now take 36 minutes instead of 63, at most three at a time near
4 GB each, and no program is lost. A killed program runs again only when
free memory is more than a tenth above the room it had when killed (free
memory plus what it held, sampled every half second): otherwise it is a
failure ("stopped for memory"). Run again in no more room it is killed
again, and the kernel may then stop the analysis too: on grafana's backend
(a 14.3 GB box, the analysis at 8.4 GB) one 5.2 GB program was killed alone,
then its rerun, and the analysis with it.
A program killed again when it runs alone runs once more without its test
files (`GOCALLGRAPH_TESTS=0`): a package whose tests import most of the
module is a far larger program than the package, and its own dynamic calls
(within what it imports) are kept; `go_dynamic_calls.without_tests` and a
warning name each such package. Killed that way too, its failure says so
(`killed by signal 9 when run alone, and again without its test files`):
a killed program writes nothing, and three of coder's largest packages had
failed with an empty reason, their dynamic calls lost.
The programs depend only on the workspace's Go packages (the directories
of the .go files the analysis reads, outside `testdata`, each in the
innermost module), so a run starts them in a process of its own first,
beside its indexers, and waits for them before it ingests the indexes. A module that requires another module the repository holds is built against that module's directory, not a published release of it, as the `go.work` a developer joins the modules with does (often generated, not committed): each such module reads a copy of its go.mod replacing the held modules, with what that needs downloaded, as gofacts does. On river (eleven modules joined by a committed `go.work` the engine does not read) 68 of 72 programs failed to type-check against published releases with 1 edge; joined, 2 fail (a helper module's own missing dependency and a Go 1.17 module) with 9,064 edges. That process ends within a second of the analysis that started it, and each program with the process that started it (Linux `PR_SET_PDEATHSIG`), so an analysis stopped or killed for memory leaves no call graph starting programs for no one. The kernel stops a call graph program first when memory runs out (`oom_score_adj` 1000), then an indexer (500), and the analysis last: a program it kills gives its memory back a moment later, and an indexer asking for memory in that moment is stopped instead of the analysis (coder's main process was lost that way beside a 5 GB program and scip-typescript). An indexer stopped by SIGKILL while the early call graph runs runs again once the call graph is done (`rerun_after_call_graph` on its run); the
call graph stage then takes their result when the analysis found the same
packages, and runs them itself otherwise. Started after the analysis had
grown, they ran one at a time: coder's 375 packages, each program 4 to 6 GB
beside an 8 to 12 GB analysis on a 15 GB machine, took 7 hours.
A program's edges are kept in the cache directory
(`gocallgraph-results/`), named by a SHA-256 over what decides them: the
tool binary, the Go version and build settings, and every package the
program loads as `go list -deps -test` names it, a directory of the
repository by the bytes of its files and one of the module cache or the
toolchain by its path (which carries the version). A program whose inputs
are all unchanged is not run again; one that failed, or that the go
command cannot list, always is. Each program's edges are kept as soon as
it finishes, so an interrupted run keeps what it already analyzed.
Re-indexing unchanged Gitpod reads all of its programs from there.
Programs that share a run (`GOCALLGRAPH_EACH`) share one VTA: it runs once
over the union of the run's programs' functions, and each program keeps the
edges whose caller and callee are both its own functions (and, for a program
with a `main`, that RTA also reports). VTA only grows with the functions it
is given, so every edge a program's own VTA found is still found; the union
adds edges whose value reaches the call through another program's function
(a config type decoded by a YAML or reflection path in a shared package).
RTA still runs per program, as its roots differ. RTA's wrapper resolution
followed wrappers depth first and kept a partial answer for a wrapper met
again on a cycle, so which callees a call through a cycle of embedding
wrappers reached depended on map order: two runs of cmd/prometheus
differed by 127 lines. It now keeps only complete answers and gives the
same edges on every run. On prometheus (Go 1.26, 4 GB GOMEMLIMIT, 4 cores)
the step went from 1,464 s to 447 s, peak program memory from 13.0 to
12.1 GB, and edges from 42,532 to 43,317 with none of the earlier ones lost.
RTA is asked only about the edges VTA found: it follows only their call
sites, and finds an interface's implementations among the runtime types
having its rarest method before testing each, so the edges are the same
while argo-cd's `./cmd` program went from 354 s to 139 s (the earlier
answer spent most of its time testing every runtime type against every
interface and formatting edges nobody asked for, and the collector most of
the rest). A run the kernel kills (a crowded moment: the runs beside it
held memory too) runs its unfinished programs together once more after the
others, instead of one by one: alone, each loads again what they share.
On argo-cd (281 packages, 4 cores, 14.3 GB) one of three runs was killed
before it printed anything, and its programs, run one by one at 3 to 15
minutes each, left the step unfinished after 52 minutes with 154 programs
done; run together again it finished in 28 minutes.
A program whose live heap comes within a quarter of its Go memory limit
(4 GB) collects at GOGC=25 without the limit until the live heap falls
back: at the limit the collector runs back to back, and a prometheus batch
of 4.4 to 4.9 GB live spent four fifths of its CPU collecting while its
heap stood above the limit anyway. The batch went from 223 to 148 s (peak
6.3 to 6.9 GB) and argo-cd's step from 28 to 17 minutes, same edges.
Packages are named one by one, so directories `./...` skips (`_examples/`) are included;
`testdata` is not. A package the tool cannot load (a dependency missing from
the module cache, a type error) yields no edges and is reported in the
warnings and in the `go_dynamic_calls` metric (`sites`, `edges`,
`failed_packages`). The
method-set DISPATCHES_TO edges above stay until impact is switched to these
per-site edges.

Nothing is guessed. An interface is left out when an embedded element is a
type constraint, another module's or a third-party interface, or names no one
interface; when a method's signature names a type parameter, an instantiated
generic type, a struct or a non-empty interface literal; or when a named type
cannot be tied to a package (a qualifier no import binds, a bare name in a file
with a dot import). A type is left out when its name is declared more than
once in its package, as files for different platforms may. Methods promoted
from embedded fields are not counted, so a type that relies on them is missed,
not wrongly matched. `tools/go_interface_dispatch.go` lists the pairs go/types
gives, for comparison.

## Java

Java sources (`.java`) are analyzed when `java` is selected (`--language java`)
and the `java` extra is installed; like JavaScript and Go, the language is
opt-in. Declarations are classes, interfaces, enums, records (`Record`),
annotation types (`Annotation`), methods, constructors (`Constructor`, named
after their class, so `Outer.Outer`; a record's compact constructor too) and
annotation elements (`Method`, as javac declares them). Names are lexical:
nested and local types and their members are qualified by every enclosing
named declaration, and a method of an anonymous class (including an enum
constant body) belongs to the enclosing scope, since the class has no name.
Overloads are separate declarations with distinct identities. Lambdas and
fields are not declarations. A declaration's text starts at its first
annotation or modifier; a Javadoc comment before it is not part of it.

Each file's `package a.b;` declaration is a `packages` fact and a `package`
property on its File node. Imports are facts: `import a.b.C;` imports type
`a.b.C` and binds `C`; `import static a.b.C.m;` imports member `m` of type
`a.b.C`; `import a.b.*;` imports package `a.b` (or the member types of a type
`a.b`), named `*`. A file's source root is its directory above the path its
package names (`src/main/java` for `src/main/java/a/b/C.java` in package
`a.b`); files outside such a path or in the unnamed package cannot be found by
name and are not import targets. An import links to the file declaring the
type it names (top-level or nested; local classes are not importable), and a
package wildcard to every file declaring a type in that package
(`package-info.java` declares none):

| Rule | Evidence | When |
|---|---|---|
| `tree-sitter.java-package-member` | resolved | exactly one source root declares the package or type |
| `tree-sitter.java-same-source-root` | name_matched | several roots declare it (flavors, copies); the importer's own root is chosen, since which root a build puts on the class path is not read |

Other outcomes: `not_in_repository` (JDK, libraries), ambiguous
`multiple_source_roots` when several roots declare it and none is the
importer's, and ambiguous `multiple_declarations` when two files of one root
declare the same type. Build files (Maven, Gradle) are not read.

Java calls are method invocations (`m()`, `this.m()`, `T.m()`, `a.b.T.m()`)
and `new T()` expressions, with the number of arguments written; Java methods
and constructors record their parameter count, whether the last parameter
is variable-arity, and each parameter's type as written, without type
arguments (`parameter_types`: `List`, `int[]`, `T`, `String...`). Calls link
by Java's name lookup, and by a type only where a declaration writes it, so
every link is `name_matched`:

| Rule | Callee |
|---|---|
| `tree-sitter.java-enclosing-type-method` | `m()`: the innermost enclosing named type that has a method `m`, declared or inherited (Java stops at the first such type), when that type declares it |
| `tree-sitter.java-static-import` | `m()` declared by no enclosing type: a method of a type imported with `import static`, by name or `*` |
| `tree-sitter.call-self-method` | `this.m()`: the innermost enclosing type's `m` |
| `tree-sitter.java-type-member` | `T.m()`: `T` names a type by Java's type lookup (below), and that type declares `m` |
| `tree-sitter.java-type-name` | `new T()`: the constructor of the type `T` names, by the same lookup, that the arguments select (overloads chosen as for methods, below). When `T` declares no constructor, or the arguments leave none or more than one, the link is to the type |
| `tree-sitter.java-inherited-method` | `m()`, `this.m()` or `T.m()` where the type found does not declare `m` but inherits it through its declared bases |
| `tree-sitter.java-call-typed-receiver` | `x.m()` or `this.x.m()` where the declaration of `x` in scope writes a class type `T` (below): `m` declared on `T` or inherited through its declared bases |
| `tree-sitter.java-call-chained-receiver` | `e.m()` where `e` is itself a call (`a.b().m()`, `T.f().m()`, `f().m()`) whose link reaches a method declaring a class return type `T`, or `new T(...)`: `m` declared on `T` or inherited through its declared bases, overloads chosen as for other Java calls; a type-parameter or primitive return leaves it unresolved |
| `tree-sitter.java-call-static-field-receiver` | `T.F.m()` where no variable or field named like `T`'s first name can be in scope (none declared around the call, no type around it that may inherit one) and the type `T` declares the static field or enum constant `F` with a written class type `U`: `m` declared on `U` or inherited through its declared bases |

A type name is looked up as Java does, without types: member types of each
enclosing type from the innermost out, declared or inherited through the
type's declared bases (a member declared along two paths is one type);
local classes; then a single-type or static import, the package, wildcard
imports, and finally a fully qualified name (`a.b.T.Inner`). A single-type
import binds its name even to a type outside the repository (`import
java.util.concurrent.atomic.LongAdder;` hides a `LongAdder` in the
package). A type found in the importer's own source root is chosen; one
declared only in several other roots is ambiguous, since only the build
says which is on the class path.

A call inside an anonymous class body (`new T() {...}`, or an enum
constant's body, whose base is the enum) looks in that class first: the
methods its body declares, then those its base has. Anonymous and named
classes around a call are searched innermost first, by how their spans nest,
and `this.m()` means the innermost of them. An anonymous class whose base is
outside the repository (`new Runnable() {...}`) contributes only its own
methods, and the lookup goes on outward. Each Java call records the
anonymous classes around it (`anonymous`: base, the scope its methods are
named in, first and last line); other calls do not have the field.

A type's methods named `m` are the ones it declares, then those its
repository bases have (a `private` method is not inherited, so it counts
only in the type that declares it; Java methods and constructors record
`private`), followed in source order (a class's superclass
first) through every level. A nearer method with the same parameter shape (below)
overrides an inherited one, and a method declared in a class (the
superclass chain) also implements a same-shaped interface method; methods of
two interfaces with the same shape are both kept, since only types say which
wins. Bases outside the repository (`AbstractList`, `TestCase`) are not
read, so their methods stay unresolved.

Among same-named methods, only those whose parameters accept the argument
count are candidates (a variable-arity method accepts one fewer or more);
none is `no_matching_arity`. When several are left, the argument types the
call writes choose among them as javac does (JLS 15.12.2). An argument's type
is known when it is a literal (`"x"` is a `String`, `1` an `int`, `1L` a
`long`, `1.5f` a `float`, `X.class` a `Class`, `null`), `new T(...)`, a cast
`(T) e`, a `+` with a `String` operand (concatenation, JLS 15.18.1), an
operator expression (a comparison, `!`, `&&`, `||` and `instanceof`
give `boolean`; arithmetic, bitwise and shift operators on primitive numbers
give the type numeric promotion gives, JLS 5.6; `&`, `|` and `^` on two
`boolean`s give `boolean`), a conditional `c ? x : y` whose operands have
one type (not `null`), or a
variable whose declaration writes its type (as for `receiver_type` below,
primitives such as `int i` and `boolean flag` included); `var`, arrays and
other expressions are not typed; `CallSite.argument_types` records them. An
argument that is itself a method call (`a.j(box.get(0))`, recorded by its
span in `CallSite.argument_calls`) has the return type of the method that
call links to (`Definition.result_type`: the class or primitive type a Java
method declares, read where that method is declared; none for `void`,
arrays and type parameters). An argument `X.f` whose `X` no variable,
parameter or field declared around the call in its file names (recorded in
`CallSite.argument_fields`) is the static field or enum constant `f` of the
type `X` denotes, with the type that type declares for it
(`Definition.fields`: each static field, interface field and enum constant
whose type is a class or primitive). Only overloads that the other types
leave open use it, and a link it decides carries
`tree-sitter.java-overload-static-field-argument` (name_matched): a field
named `X` that the enclosing class inherits would denote the variable
instead, and inherited fields are not read. The phases
are tried in order: without boxing, with boxing, then variable arity. In the
first phase where some method applies, the most specific one is linked:
each of its parameter types is a subtype of the other's. Subtypes are known
for repository types through their declared bases, for primitives by
widening, and for the `java.lang` types a literal or boxing gives (`String`,
`Class`, the box types), which are listed with every supertype. A type outside
the repository has no other known supertype than `Object`, and a type
parameter has no known bound, so a check against either is unknown, with one
exception: a type a single-type import names in a `java.` package
(`import java.util.Map;`) is no subtype of a repository type, since only the
JDK defines `java.` classes. A link only that rule decides carries
`tree-sitter.java-overload-platform-argument` (name_matched). Other imported
types are not ruled out: one in a package no analyzed file declares may still
be built with the repository (an excluded module, generated sources). An
unknown argument or check makes a method possibly applicable, and the call is
linked only when the choice holds for every outcome of the unknown checks:
one method possible from that phase on, or a method that applies and is more
specific than every other possible one. A `private` method is not a
candidate outside the top-level class that declares it. Otherwise the call
stays ambiguous among the arity candidates.

When the overloads are still not told apart, the JDK's own supertypes are
used: `src/deepthought/analysis/adapters/languages/java/platform_types.json` lists every public type of 21 JDK
packages (`java.lang`, `java.io`, `java.util` and its subpackages,
`java.time`, `java.nio.file`, `java.sql` and others) with the simple names of
all its supertypes, taken from the JDK 21 classes themselves by
`java tools/JavaPlatformTypes.java > src/deepthought/analysis/adapters/languages/java/platform_types.json`. A
type name that no repository type in scope denotes is looked up there when a
single-type import names it, when it is a canonical `java.` name, or when
`java.lang` and the file's on-demand imports, all in listed packages, give it
exactly once; a static import of the name, or an on-demand import of any
other package, leaves it unknown. A repository enum or record then also has
the supertypes of `java.lang.Enum` or `java.lang.Record`, and a type whose
bases are all repository or listed JDK types has a complete set. A link only
this decides carries `tree-sitter.java-overload-jdk-supertypes`: on gson it
confirmed 331 links (10,904 of 11,050 in all), none contradicted, and impact
rose from 3,955 to 4,421 of 5,070.

A method declared in an enum constant's body (`ONE { int read() {...} }`) is
named as the enum's members are, but `Definition.constant_body` marks it and
it is no member of the enum type: a call through the enum
(`Policy.ONE.read()`, `p.read()`) binds the method the enum declares or
inherits, as javac does, and only a call inside that body reaches it. On gson
this removed the 6 ambiguous calls whose candidates were constant-body
methods and left out javac's, and confirmed 32 more links (10,936).

An argument `e.getClass()` or `getClass()` (no arguments) is a
`java.lang.Class`: `Object` declares `getClass()` final (JLS 4.3.2), so no
type can declare another without parameters, whatever `e` is. With the JDK
supertypes of `Class` (`Type`, `GenericDeclaration`, `AnnotatedElement`,
`Serializable` and others), that tells apart overloads such as gson's
`toJson(Object, Type)` and `toJson(JsonElement, Appendable)`. A link only this
decides carries `tree-sitter.java-overload-getclass-argument`: on gson it
confirmed 5 more links (10,941), none contradicted, and impact rose from
4,421 to 4,763 of 5,070, since `Gson.toJson(Object)` reaches most of the
library's callers.

A variable, parameter or field declared with an array type (`int[] xs`,
`Elem[][] grid`) gives an argument that array type, element without type
arguments; an array of a type parameter, and the C-style `Foo x[]`, stay
unknown. An array is assignable to `Object`, `Cloneable` and `Serializable`,
to an array of a supertype of its element, and to nothing else that is no
array (JLS 4.10.3), so `toJson(Object)` is chosen over `toJson(JsonElement)`
for one. Array types are recorded only for arguments: an array is no
receiver type. On gson this confirmed 32 more links (10,973), none
contradicted, and impact rose to 4,836 of 5,070.

For a call `x.m()`, the analysis looks for the declaration of `x` that is in
scope at the call, from the innermost scope out, and records the type it
writes as the call's `receiver_type` (`Foo`, `Map.Entry`; type arguments
dropped). Declarations that count:

- a method, constructor or record parameter, or a lambda parameter with a
  written type (`(Foo a) -> ...`);
- a local variable declared in an enclosing block before the call, a `for`
  initializer, an enhanced `for` variable, a `try` resource, or a `catch`
  parameter with a single type;
- `var x = new Foo()`;
- a field of an enclosing class body (`this.x` names the innermost class's
  field only).

The first declaration found decides. It gives no type, and the call stays
`attribute_call`, when it writes none that the lookup can use: a primitive,
an array (`Foo[] a`, `Foo a[]`, `Foo... a`), `var` without `new`, an
inferred lambda parameter, a multi-catch, an enum constant, or a type
parameter of an enclosing method or class. A name bound by a pattern
(`o instanceof Foo g`, `case Foo g`) anywhere in the method also gives no
type, because a pattern variable's scope follows control flow. A field is
not looked for past a class body that may inherit one of the same name: an
anonymous class, an enum constant's body, or a type with a superclass or
superinterfaces. `T` is then looked up as a type name (above). When it names
no repository type (`String`), the call is `receiver_type_not_declared`.
Calls on other expressions (`a.b().c()`, `x.f.m()`) need types and stay
unresolved (`attribute_call`).

A nearer method overrides an inherited one only when parameter count,
variable arity and each parameter type as written agree. A simple name
agrees with a qualified one that ends in it (`Entry`, `Map.Entry`), and
type arguments are not compared. A class's type parameter agrees only with
another class's type parameter, and a method's own only with another
method's own. Otherwise both methods are candidates, since only the types
say whether the nearer one overrides or overloads: `LongRange.fit(long)`
and `Range.fit(T)` are overloads, and so are `getOrDefault(..., String)`
and `getOrDefault(..., T)` when `T` is bound to an enum, but
`write(JsonElement)` overrides `write(T)` in a `TypeAdapter<JsonElement>`.

Checked against javac's own parser with
`tools/compare_java_declarations_with_javac.py`, which runs
`tools/JavaDeclarationOracle.java` (javac 21, parse only). A declaration matches
when file, qualified name, kind, start and end (UTF-16 offsets) are equal, and
every stored name range covers the declared name:

| Corpus | Declarations matched | javac only | Tree-sitter only |
|---|---|---|---|
| google/gson `d9b5079` | 4,360 / 4,360 | 0 | 0 |
| apache/commons-lang `1880038` | 13,105 / 13,108 | 3 | 0 |
| google/guava `b8eedaa` | 66,678 / 66,678 | 0 | 0 |
| junit-team/junit5 `68e59c0` | 19,441 / 19,447 | 6 | 4 |

The three commons-lang declarations are in `ClassUtilsOssFuzzTest.java`, which
the grammar cannot parse; the file is `partial` with a `syntax_error`. The
junit5 differences are two Java 25 compact source files: javac wraps their
top-level methods in an implicit class named after the file, while here they
are top-level methods. Guava's annotated varargs (`Object @Nullable ...`) make
13 files `partial`, but every declaration in them still matches.

Imports are checked against javac's own import resolution with
`tools/compare_java_imports_with_javac.py`. It runs
`tools/JavaImportOracle.java` once per source root: javac parses and enters
that root's files with the root first on the source path and every other root
after it (sorted), and reports the source files each import binds to.

| Corpus | Source roots | Links confirmed by javac | Contradicted | Ambiguous, javac's file among candidates | Neither in repository |
|---|---|---|---|---|---|
| google/gson | 12 | 1,115 / 1,115 | 0 | 0 | 1,655 |
| apache/commons-lang | 3 | 790 / 790 | 0 | 0 | 3,880 |
| junit-team/junit5 | 49 | 9,893 / 9,893 | 0 | 0 | 8,117 |
| google/guava | 25 | 8,596 / 8,597 | 1 | 8,457 | 22,189 |

No import javac binds to a repository file is left unlinked. In junit5, 21
links (27 imports) are not compared, because two imports share a line or javac
saw the file under two nested source roots. The guava
contradiction is an artifact of the oracle's source path order: `guava-tests`
imports `UnsignedBytes.ArraysCompareUnsignedComparator`, a nested type only
`guava/src` declares, and is built against `guava/src`; javac, given
`android/guava/src` first, finds that root's `UnsignedBytes`, which lacks it.
Guava's 8,457 ambiguous imports are test roots importing a package that both
`guava/src` and `android/guava/src` declare; only the Maven build says which.
The same-source-root rule is confirmed only for javac given the importer's
root first, as it is.

Calls are checked against javac's attribution with
`tools/compare_java_calls_with_javac.py`, which runs
`tools/JavaCallOracle.java` per source root in the same way. A link is
confirmed when javac binds the call to the same declaration (file, name and
line); a `new` binds the class it creates.

| Corpus | Links confirmed | Contradicted | javac bound none | Ambiguous, javac's among candidates | Missed (unresolved, javac bound) |
|---|---|---|---|---|---|
| google/gson | 7,282 / 7,285 | 0 | 3 | 2,160 | 124 |
| apache/commons-lang | 23,855 / 25,038 | 0 | 1,183 | 11,306 | 380 |
| google/guava | 55,814 / 55,981 | 0 | 167 | 65,144 | 3,439 |
| junit-team/junit5 | 22,595 / 23,271 | 8 | 668 | 9,624 | 1,987 |

`tree-sitter.java-call-typed-receiver` accounts for 3,123, 5,057, 7,280 and
3,649 of the confirmed links, and none of its links is contradicted. Most
missed calls are calls on expressions or on variables whose declaration
writes no usable type (`attribute_call`: 117, 378, 3,028 and 1,958).
Calls through a typed variable become ambiguous where the hierarchy has
several methods that only types can choose between, and where a type is
declared in both `guava/src` and `android/guava/src`; most of guava's
ambiguous calls are of that second kind. A few ambiguous calls leave out
javac's method: an inherited overload, a GWT super-source file javac binds
elsewhere, or a method whose own type parameter javac infers. javac binds
none for 1,183 commons-lang links because those test calls pass lambdas to
JUnit-typed parameters, and JUnit is not on javac's class path; the links go
to the statically imported `LangAssertions` methods of the same name.
junit5's 657 links to its statically imported `PreconditionAssertions`
methods are the same case. 74 guava links of the new rule are to repository
methods javac leaves unbound; they were sampled, not checked one by one.
Deciding overrides by parameter types (above) removes the commons-lang
contradictions (`Range.fit(T)` and `LongRange.fit(long)`) and 33 of
guava's (`putBytes`, `hashBytes`, `append`); not inheriting private
methods removes the last two (`getUninterruptibly` in `AggregateFuture`
had linked to `AbstractFuture`'s private method instead of the statically
imported `Uninterruptibles.getUninterruptibly`). junit5's 8 (`getFullyQualifiedMethodName`) pick a method
by name and arity where javac picks another of the same arity by argument
types. junit5 indents with tabs; the oracle counts a tab as one
column, as the analysis does, rather than expanding it to the next tab stop
as javac's `LineMap.getColumnNumber` would.

Calls on a call's result (`new GsonBuilder().setPrettyPrinting().create()`)
follow the linked method's declared return type
(`tree-sitter.java-call-chained-receiver`). On the gson call corpus this
raised confirmed links from 9,342 to 10,457 of 11,050 with none
contradicted; 22 of its links land where javac bound no call, mostly in the
proto tests, whose receivers involve classes built from `.proto` files.
Calls on a type's static field or enum constant
(`DefaultDateTypeAdapter.DateType.DATE.createAdapterFactory(...)`,
`JsonElementTypeAdapter.ADAPTER.read(...)`) follow the field's written type
(`tree-sitter.java-call-static-field-receiver`): 50 more confirmed links on
gson (10,517 of 11,050), none contradicted.
A variable an anonymous class, an enum constant's body or a class with bases
captures from around it (`longAdapter.read(in)` inside `new TypeAdapter<>() {...}`)
binds its declaration only when no base of those types may give them a field
of that name: every base is a repository type, none declares one, and the same
holds for its own bases (`Definition.properties` lists a Java type's fields).
Otherwise the call is left unresolved (`receiver_may_be_inherited_field`).
This confirmed 44 more gson links (10,561), none contradicted.

Each base in a class, interface, enum or record declaration (`extends`,
`implements`, and an interface's `extends`) is a `supertypes` fact with that
clause as its kind; type arguments are dropped (`Base<String>` is `Base`).
A base is looked up in the scope that encloses its declaration, by the same
type lookup as calls, and links with `tree-sitter.java-base-type`
(`name_matched`); one that names no repository type (`Object`,
`java.io.Serializable`) is `type_not_declared`. The same comparison with
`--bases` checks bases against the supertypes javac attributes:

| Corpus | Bases confirmed by javac | Contradicted | Ambiguous, javac's among candidates | Missed | Neither in repository |
|---|---|---|---|---|---|
| google/gson | 210 / 210 | 0 | 0 | 0 | 61 |
| apache/commons-lang | 588 / 588 | 0 | 0 | 0 | 159 |
| google/guava | 3,336 / 3,336 | 0 | 594 | 0 | 2,301 |
| junit-team/junit5 | 1,370 / 1,370 | 0 | 0 | 1 | 158 |

Guava's 594 ambiguous bases are test roots extending a type both
`guava/src` and `android/guava/src` declare. junit5's one missed base is in a
default-package file (`DefaultPackageTest extends VintageTest`, imported from
`com.example.vintage`); why its import is not followed is not yet explained.

## Rust

Rust sources (`.rs`) are analyzed when `rust` is selected (`--language rust`)
and the `rust` extra is installed; like JavaScript, Go and Java, the language
is opt-in. Declarations are functions, structs (`Struct`), enums, unions
(`Union`), traits (`Trait`), type aliases and associated types (`TypeAlias`),
modules (`Module`, both `mod name { ... }` and `mod name;`), `macro_rules!`
macros (`Macro`) and enum variants (`EnumVariant`, named by their enum:
`Shape.A`). A function in an `impl` or trait body is a `Method`; other
functions, including foreign functions in an `extern` block and functions
inside function bodies, are `Function`s. Names are lexical: items are
qualified by the inline modules, traits and functions around them, and an
`impl` block qualifies its items by the type it implements for, the last path
segment without references, pointers or type arguments (`impl<'a> Draw for
&'a outer::Shape` names `Shape.draw`). An impl for a type with no name (a
tuple, slice, array or trait object) adds no qualifier. A raw identifier
(`r#match`) names the bare word. Items in a file module are not qualified by
the module name, as a file's items in the other languages are not. Constants,
statics, fields, enum variants and closures are not declarations, and items
written inside a macro invocation (`ffi_fn! { fn f() {} }`) are not parsed,
except in item macros (see "Rust item macros" below).
A `mod name;` declaration is also an import fact: it includes a file as a
module (see "Rust module files" below), as are `Cargo.toml` crate roots and
`use` declarations. Calls and impl blocks are facts (see "Rust calls" and
"Rust impls" below).

Checked against rust-analyzer's SCIP index (`rust-analyzer scip`, rust-analyzer
1.97.0) with `tools/compare_rust_declarations_with_scip.py`. A declaration
matches when rust-analyzer defines a global symbol of the same name on the
same line of the same file, and a method's SCIP symbol must name the type or
trait it was qualified by. Every difference is classified from the parse tree,
and none is left unexplained:

| Corpus | Matched | Owner differs | Tree-sitter only: `mod name;` / inactive `#[cfg]` / file in no crate | SCIP only: file module / inside a macro invocation / macro-generated |
|---|---|---|---|---|
| BurntSushi/ripgrep `4a51093` | 3,511 / 3,636 | 2 | 84 / 30 / 11 | 83 / 843 / 7 |
| rust-lang/regex `fde4946` | 4,945 / 5,436 | 32 | 208 / 190 / 93 | 196 / 147 / 10 |
| serde-rs/serde `5dfc8b0` | 2,635 / 3,017 | 11 | 52 / 28 / 302 | 57 / 174 / 10 |
| tokio-rs/tokio `6bbeecf` | 7,994 / 10,577 | 15 | 536 / 1,091 / 956 | 402 / 413 / 1 |

rust-analyzer indexes one configuration: items behind an inactive `#[cfg]` and
files no crate builds (fuzz targets, compile-fail tests) have no SCIP
definition, while the declarations here cover every configuration. A
`mod name;` is declared where it is written; rust-analyzer defines that module
at line 1 of its file. Owner differences are methods of impls for unnamed
types (38), which have no qualifier here, and impls written through a type
alias (22: `impl OwnedDFA` in regex, `impl From<SignalKind> for c_int` in
tokio), which are qualified by the alias as written while rust-analyzer names
the aliased type. Items read from an item macro are classified in the body
as parsed, and count as behind an inactive `#[cfg]` when the macro adds one
(tokio's `cfg_rt!` without the `rt` feature). rust-analyzer leaves a `target`
directory with build output in the root; remove it before comparing.

### Rust item macros

Many crates gate groups of items with a macro that emits each item it is
given, adding attributes (`cfg_rt! { mod runtime; pub use runtime::Runtime; }`
in tokio, where `cfg_rt!` adds `#[cfg(feature = "rt")]`). Before extracting,
the analysis reads every `macro_rules!` definition in the selected Rust
sources. A macro is an item macro when each of its definitions has one rule
whose matcher is `($($i:item)*)`, optionally after `#![$m:meta]`, and whose
transcriber is `$( #[...]* $i )*`: the items, each after attributes, and
nothing else. The names are recorded as the analyzer input
`rust-item-macros`, and a change to them parses every Rust file again on an
incremental run.

An invocation of an item macro at module level (in a file or an inline
module, by its name or a path ending in it) is read as the items in its
body: the body is parsed on its own, in place, so positions are those in the
file, and the items count as written where the invocation is, for
declarations, `mod` and `use` facts and declaration text. Invocations inside
item macros are read the same way. A body that does not parse as items, an
invocation in a function body and a macro with any other definition are left
unread. The attributes a macro adds are not applied: as for `#[cfg]` written
out, every configuration is analyzed.

### Rust module files

Each `mod name;` (a module without a body) is an import of kind `module`
whose specifier is the module's path from the declaring file's module
directory (`outer/name` inside `mod outer { ... }`); with a `#[path = "..."]`
attribute it is of kind `module_path`, the specifier is the attribute's path
and `names` are the inline modules around it. The first `#[path]` counts, as
in rustc. Resolution follows Cargo's module layout and links the one file it
names with rule `tree-sitter.rust-module-file`:

- A crate root (a file a `Cargo.toml` target names, `lib.rs`, `main.rs`,
  `build.rs`, a file directly in `src/bin`, or a file directly in `tests`,
  `benches` or `examples` outside any `src` directory that no `mod`
  declaration names) and a `mod.rs`
  declare their modules beside them; any other file `a.rs` declares them in
  `a/`. Inline modules add a directory each.
- A module `m` is `m.rs` or `m/mod.rs` there. When both exist the import is
  ambiguous (`module_file_ambiguous`); when neither does it is unresolved
  (`module_file_missing`).
- A `#[path]` outside inline modules is read from the declaring file's
  directory, inside them from the inline modules' directory.

`#[cfg_attr(..., path = "...")]` is not read, a module declared inside a
macro invocation other than an item macro is not seen, and paths through
symbolic links are not followed (the analysis does not read linked files).

### Cargo manifests

When Rust is selected, each `Cargo.toml` is read (with `tomllib`, or `tomli`
on Python 3.10) and its package's crates become import facts from the
manifest to the crate root file, linked with rule
`tree-sitter.rust-crate-root` when that file exists:

- `crate_library`: the package's library, `[lib]` `path` (default
  `src/lib.rs`), named by `[lib]` `name` or the package name with `-` as
  `_`. A package without a library has an unresolved default
  (`crate_root_missing`).
- `crate_target`: each `[[bin]]`, `[[test]]`, `[[example]]` and `[[bench]]`
  that gives a `path`. Targets Cargo discovers by layout are not written in
  the manifest and are not facts; the module layout above covers them.

The specifier is the path from the manifest's directory, `names` are the
package name and target kind, and `local_names` the crate name; the fact is
located at the target's table header (`[package]` for an implied library).
A manifest without `[package]` (a virtual workspace) declares no crates, and
one that is not valid TOML is `partial` with a `syntax_error` diagnostic.

Checked with `tools/compare_rust_crates_with_scip.py`: rust-analyzer defines a
`crate/` symbol, named by the package, at line 1 of each crate root it
indexes.

| Corpus | Manifests | Confirmed (lib / other targets) | Package differs | Not indexed | No library | SCIP crate roots found by layout / unexplained |
|---|---|---|---|---|---|---|
| ripgrep | 11 | 9 / 3 | 0 | 1 | 2 | 8 / 0 |
| regex | 8 | 6 / 4 | 0 | 8 | 2 | 1 / 0 |
| serde | 7 | 4 / 0 | 0 | 0 | 2 | 25 / 0 |
| tokio | 13 | 7 / 38 | 0 | 2 | 5 | 260 / 0 |

Not indexed targets are fuzz binaries outside the workspace. Every crate root
rust-analyzer indexes is either named by a manifest here or sits where
Cargo's target discovery looks (`src/main.rs`, `src/bin`, `tests`,
`examples`, `benches`, `build.rs` of a package).

Checked against rust-analyzer's SCIP index with
`tools/compare_rust_modules_with_scip.py`: rust-analyzer references the
module's symbol on the declaration and defines that symbol at line 1 of the
file it includes, so a link is confirmed when it reaches that file.

| Corpus | Declarations | Confirmed | Contradicted | Missed | Not indexed (linked / unresolved) | Not compared |
|---|---|---|---|---|---|---|
| ripgrep | 84 | 83 | 0 | 0 | 1 / 0 | 0 |
| regex | 208 | 178 | 0 | 0 | 12 / 0 | 18 shared symbols, ours among them |
| serde | 52 | 48 | 0 | 1 `cfg_attr` path | 1 / 2 | 0 |
| tokio | 536 | 394 | 0 | 0 | 115 / 0 | 26 `#[cfg]` variants, 1 shared symbol |

Not indexed declarations are behind an inactive `#[cfg]` or in files no crate
builds; serde's two unresolved ones are `#[cfg(docsrs)]` paths through a
symbolic link. rust-analyzer gives a package's library and its test crates the
same module symbols (`regex-automata/src/dfa/mod.rs` and
`regex-automata/tests/dfa/mod.rs` are both `dfa/`), so a reference names two
files; the file linked here is one of them in all 18 cases. A module declared
twice in one file under different `#[cfg]`s (tokio's `process::imp`, unix and
`#[path = "windows.rs"]`) has one symbol for both declarations and is not
compared. Resolutions are identical across repeated runs, and every rule
above is covered by a test that fails when it is removed.

### Rust use declarations

Each leaf of a `use` tree is an import of kind `use` (a `path::*` glob is
`use_glob`), and `extern crate name [as alias];` is `extern_crate`. The
specifier is the full path joined by `::` (`a::{self}` is `a`, and a leading
`::` is kept), `names` are the inline modules around the declaration, and
`local_names` the name it binds, alias applied.

Resolution builds each crate's module tree. Crate roots are the files
`Cargo.toml` targets name, and `lib.rs`, `main.rs` and `build.rs` files and
undeclared files in Cargo target directories; every file reached from a root
through resolved `mod` declarations has a module path, and inline modules
extend it. A path starts at the crate root (`crate`), the declaring module
(`self`, `super`), a module or type declared in the declaring module, or a
workspace library by crate name (`name` or `::name`), and goes through
modules one segment at a time. A name in a module can be a child module, a
declared item, a name a use there binds, or, when nothing else, a name a glob
use supplies; declarations behind different `#[cfg]`s can give it several
meanings, and as every configuration is analyzed, each meaning is followed and
linked (a module declared once per `#[cfg]` links both files). A path that
continues past a name goes on only through modules and types. Each link is
to the file of the last module reached:

- `tree-sitter.rust-use-declared` when the path ends there or its next name
  is declared in that module (a function, type, trait, macro or module);
- `tree-sitter.rust-use-reexport` when the module binds the name with a use
  of its own (an `extern crate` or an explicit `use`, or the glob `use`s
  that supply it when there is none) and following those uses reaches the
  file that declares it, or a module the rest of the path continues from. A
  chain of uses in a cycle is not followed;
- `tree-sitter.rust-use-module` when the next name is neither declared nor
  bound there: a constant or static, or an item a macro generates. The link
  names the module the path goes through, not where the item is defined;
- `tree-sitter.rust-use-exported-macro` when the path ends at a crate root
  with the name of a `#[macro_export]` `macro_rules!` defined in any file of
  that crate (in any module), which the attribute places at the root. The
  link is to the file that defines it. Each Rust macro declaration records
  whether it carries the attribute (`macro_export`).

`extern crate` links to the library root (`tree-sitter.rust-extern-crate`),
and an `extern crate x as y;` in a crate root lets paths start with `y`.
A file in several crates is resolved in each and is ambiguous
(`use_context_ambiguous`) when they differ. Other outcomes: `external_crate`
(no workspace library has the name, as for `std`), `crate_ambiguous` (two
workspace libraries share it), `module_missing` (a module whose file is
unknown, or a module inside a function body), `super_outside_crate`, and
`module_context_unknown` (a file no crate root reaches, usually because its
`mod` declaration is written inside a macro invocation). A name that a `use`
brings into scope does not start another path, a `use` written in a function
body binds its name in that body only, and dependency renames in
`Cargo.toml` are not read.

Checked with `tools/compare_rust_uses_with_scip.py`: rust-analyzer has an
occurrence of the symbol each leaf names on the declaration's lines, defined
in some file.

| Corpus | Uses | Declared: confirmed / contradicted / not indexed | Re-export: confirmed / contradicted / not indexed | Exported macro: confirmed / contradicted / not indexed | Module: same file / defined elsewhere / not indexed or outside | `extern crate` | External: outside the repository / no symbol | Missed |
|---|---|---|---|---|---|---|---|---|
| ripgrep | 1,083 | 505 / 0 / 20 | 73 / 0 / 5 | 0 / 0 / 0 | 21 / 0 / 0 | 6 | 429 / 23 | 1 |
| regex | 1,808 | 900 / 0 / 135 | 183 / 0 / 27 | 1 / 0 / 0 | 28 / 0 / 6 | 0 | 491 / 37 | 0 |
| serde | 981 | 187 / 0 / 20 | 7 / 0 / 0 | 0 / 0 / 0 | 29 / 49 / 7 | 1 | 316 / 13 | 159 |
| tokio | 7,554 | 1,197 / 0 / 376 | 1,278 / 0 / 193 | 167 / 0 / 16 | 206 / 11 / 225 | 0 | 3,346 / 500 | 14 |

A use with several links (one per `#[cfg]` meaning) counts as confirmed when
rust-analyzer's file, from the one configuration it indexes, is among them
(regex 2, tokio 80).

Uses whose file no crate reaches and for which rust-analyzer has no
definition in the repository either are not counted above (serde 193, tokio
25).

No declared, re-export or exported-macro link is contradicted. Following re-exports moved
ripgrep's links to a re-exporting module from 73 to 0 (its `grep` crate
re-exports the others with `pub extern crate`) and regex's from 183 to 1 (a
`#[macro_export]` macro). Reading item macros moved tokio's misses from
1,311 to 14 and its links to a module the name is not declared in from 968 to
178, and placing `#[macro_export]` macros at the crate root moved them to
11 (and regex's last one to 0). The "defined elsewhere" links left are, in
tokio, macros defined inside another macro's invocation (`join!`,
`try_join!`) and a module declared in a macro that is not an item macro
(`runtime::signal`), and in serde, modules and re-exports inside
`crate_root!()`, a macro without arguments that is not an item macro. serde's misses are
`module_context_unknown` for the same reason: its modules are declared in
`crate_root!()`, so those files have no crate. The rest are a path through a
name another `use` bound (8, tokio), a file whose `mod` declaration is in a
macro that is not an item macro (6, tokio), a `use` of a type declared in a
function body (4, serde), a module chosen by `#[cfg_attr(..., path)]` (1,
serde), and one leaf name imported twice in one declaration whose other
occurrence the comparison matched (1, ripgrep).

### Rust calls

Each Rust call expression whose callee is a path is a call site, its callee
the path joined by `::` (`a::b::f`, `Type::new`, `::krate::f`; generic
arguments such as `f::<T>` and `Vec::<u8>::new` are dropped). A method call on
a receiver that is `self`, a name or a field of one is recorded as
`receiver.name` (`self.write`, `x.y.len`), and a method call on a call that
is itself a call site as that call's callee, `()` and the name
(`T::new().build`, `x.a().b`); other callees (`(f)()`, `x?.m()`,
`<T as Trait>::f`) and macro invocations are not call sites. Calls inside
item macro bodies are read as other calls are.

The arguments of a standard macro whose arguments are expressions (`assert!`,
`assert_eq!`, `assert_ne!`, their `debug_` forms, `dbg!`, `format!`,
`format_args!`, `print!`, `println!`, `eprint!`, `eprintln!`, `write!`,
`writeln!`, `panic!`, `todo!`, `unimplemented!`, `unreachable!` and `vec!`),
invoked by its name or through `std::`, `core::` or `alloc::`, are read as
expressions: the invocation's token tree is split on its top-level commas and
each argument is parsed on its own, in place, so its calls are call sites
like any other. Declarations around the invocation type receivers in it as
they would outside. An argument that does not parse as an expression is
skipped. `matches!` (a pattern argument), other macros, a macro of the same
name under another path, and an invocation with no `;` after it in the file
(the last tail expression of a file) are not read.

A call is resolved as a use path would be, from the caller's module, after
the names the function bodies around it bind:

- `tree-sitter.rust-call-local-item` when a single name is a function or
  tuple struct declared in a function body around the call, innermost first;
- `tree-sitter.rust-call-path` when the path names a function or tuple
  struct. A `use` written in a block binds its name in that block only, and
  ahead of the module's names (its explicit uses first, then the names its
  globs supply); then the path is read from the caller's module through
  child modules, declared items, uses and globs, re-exports and `#[cfg]`
  meanings, as for `use` declarations.

Calls of functions declared in impls read the impl facts (see "Rust impls"):

- `tree-sitter.rust-call-associated` when a path `Type::f` names a type (read
  as a call's path is) or `Self::f` names the type of the impl around the
  call, and the impls written for that type declare `f`: an inherent impl's
  first, else a trait impl's, or a provided method of a trait the type
  implements that the impl does not override;
- `tree-sitter.rust-call-self-method` when `self.m()` is written in an impl
  (read as `Self::m`), or in a trait body, where it names the trait's own
  method `m` (supertraits are not read);
- `tree-sitter.rust-call-typed-receiver` when `x.m()` is called on a local
  whose innermost declaration is a parameter (of a function or closure) or a
  `let` that binds `x` alone and writes a type: `A`, `m::A`, `A<T>`, `&A`,
  `&mut A` or `Self` (`CallSite.receiver_type`). The type is read as a call's
  path is, from the call (`Self` is the type of the impl around it), and `m`
  is looked up as for `Type::m`. A later untyped `let`, a pattern (`let (a,
  b)`, `W(a)`), `if let`, `while let`, `for` and match arms that may bind `x`
  give no type, nor do raw pointers, trait objects, `impl Trait` and a name
  the generic items around the call declare as a type parameter. A type with
  no impl declaring `m` (a derived, `Deref` or blanket-impl method) is
  `associated_item`, and one that names no workspace type is
  `receiver_type_unknown`.
- `tree-sitter.rust-call-result-receiver` when `x.m()` is called on the
  result of a call, written as the receiver (`T::new().m()`, `x.a().m()`) or
  bound by a `let` that is the innermost declaration of `x`, binds it alone
  and writes no type (`let x = T::new();`). `CallSite.receiver_call` holds
  that call's span. The call must link, by any rule (this one too, so builder
  chains are followed call by call), to a function with a body whose return
  type writes a type as for `rust-call-typed-receiver` (`Definition.result_type`):
  `Self` is the type of the impl around the function, and any other path is
  read where the function is declared, outside its own body. `m` is then
  looked up as for `Type::m`. A call that does not link, a return type that
  is a type parameter, a tuple, `impl Trait`, a trait's `Self` or a type of
  no workspace impl (`Option<T>`, `Result<T, E>`), and a value of any other
  kind (`T::new()?`, a struct expression) leave the call
  `receiver_type_unknown` or `method_call`.

- `tree-sitter.rust-call-enum-variant` when a path `E::V(...)` or
  `Self::V(...)` names an enum (read as for `Type::f`; `Self` is the type of
  the impl around the call) that declares the variant `V`: the call builds
  that tuple variant. A variant is named ahead of an associated function of
  the same name, as in Rust. A variant brought in by `use E::*` or `use E::V`
  is not read.

All seven are `resolved`: Rust has no overloading, so a path names one
declaration in each configuration. A function declared once per `#[cfg]`, or
by two trait impls, is `ambiguous` (`multiple_declarations`). Impls for a type
alias are keyed by the alias, since the aliased type is not read: a call
through an alias is `type_alias`, and so is a call that would otherwise take
a trait's function when an impl for some alias declares the same name. Other
outcomes: `method_call` (a receiver other than `self` whose declaration
writes no type: receiver types are not inferred), `associated_item` (a name inside a type that no impl declares, such
as a derived method), `unbound_name` (a single
name with no declaration or use in scope: the prelude, such as `Some`, or a
local closure), `external_crate` (the first name is not in scope and names no
workspace crate: a crate outside the repository, a standard type or a type
parameter), `not_declared` (the module reached does not declare the name),
`module_context_unknown` and `module_missing` as for uses. Each Rust `use`
written in a block records the block's span (`block`).

Checked with `tools/compare_rust_calls_with_scip.py`: rust-analyzer has an
occurrence of the symbol the callee's last name refers to on the call's line,
defined on the line of a declaration.

| Corpus | Call sites | Linked: confirmed / contradicted / not indexed or outside | Ambiguous, rust-analyzer's among the candidates | Missed: method call / associated item / type alias / other |
|---|---|---|---|---|
| ripgrep | 10,215 | 3,335 / 0 / 17 | 18 | 2,194 / 191 / 13 / 52 |
| regex | 17,373 | 5,689 / 0 / 503 | 48 | 4,102 / 303 / 26 / 69 |
| serde | 7,829 | 845 / 0 / 388 | 10 | 967 / 95 / 0 / 347 |
| tokio | 30,100 | 6,317 / 0 / 2,026 | 101 | 5,136 / 294 / 19 / 459 |

Seven tokio links differ from rust-analyzer's and are not counted as
contradicted. In five, rust-analyzer's occurrence names a module of the same
name that a `pub use m::m;` re-export brings in with the function
(`tokio_stream::once`), and a call cannot name a module. In one, its
declaration is written in a macro that forwards to another macro, which is
not read. In the last, it is another declaration of the same name in the same
module under a different `#[cfg]`. Missed calls are mostly method calls on
receivers other than `self`, which need receiver types, and associated
functions of types whose impls are generated (derives, `pin_project!`) or
not read (impls for a type alias, in regex's `impl OwnedDFA`). The other missed
calls are paths through a type parameter or a standard type that the
occurrence's line shares with a repository function (`external_crate`),
serde's files in no crate (`module_context_unknown`, 298), and enum variants
that a glob of an enum brings into scope (`unbound_name`). Resolutions are
identical across repeated runs.

### Rust impls

Each Rust `impl` block whose type is a path is an impl fact (`impls`, a fact
kind of its own): the type's path and the trait's path (None for an inherent
impl), each joined by `::` without type arguments, references or pointers (a
leading `::` kept), the impl's type parameter names (`generics`) and the
block's span. Impls written in item macro bodies are read as other impls are.
An impl for a tuple, slice, array, trait object or primitive type, an impl
whose trait is a qualified path (`<T as Trait>::Assoc`) and a negative impl
(`impl !Send for T`) are not facts.

The type and the trait are each resolved as a call's path is (see "Rust
calls"): from the impl's module, after the items and uses of the function
bodies around the impl. The type must name a struct, enum, union or type
alias, and the trait a trait, so a function sharing either name is not
taken. A type that is one of the impl's own type parameters (`impl<T> Trait
for T`) is `generic_parameter`; the other outcomes are those of calls. When
both resolve, an INHERITS_FROM edge runs from the type to the trait, with
`heritage` `impl`, the trait path as written (`base`), the impl's ID
(`impl_id`), line and column, and rule `tree-sitter.rust-impl-trait`, which is
`resolved`. The tool's `supertype_resolution` metric counts impls with a trait
by the trait's outcome, or by the type's (`type_...`) when the type is not
linked. `deepthought-graph bases|subtypes` and impact queries follow these
edges; `get_class_hierarchy` follows classes and interfaces only. Inherent
impls give no edge; calls of the functions impls declare read them (see "Rust
calls").

Checked with `tools/compare_rust_impls_with_scip.py`: rust-analyzer has an
occurrence of the symbol the last name of the type, and of the trait, refers
to on the impl's first line, defined on the line of a declaration. When the
name also occurs elsewhere on that line (`impl From<Instant> for Instant`),
the trait's occurrence is the last one before `for` and the type's the first
one after it.

| Corpus | Impls (with a trait) | Type: confirmed / contradicted / not indexed or outside / ambiguous | Trait: confirmed / contradicted / not indexed | Edges | Missed: type / trait |
|---|---|---|---|---|---|
| ripgrep | 439 (382) | 423 / 0 / 6 / 0 | 134 / 0 / 0 | 128 | 0 / 0 |
| regex | 902 (537) | 825 / 0 / 18 / 27 | 70 / 0 / 1 | 52 | 0 / 0 |
| serde | 408 (339) | 115 / 0 / 0 / 0 | 16 / 0 / 0 | 13 | 212 / 238 |
| tokio | 2,122 (1,727) | 1,496 / 0 / 252 / 40 | 316 / 0 / 56 | 242 | 4 / 0 |

Every ambiguous type is declared once per `#[cfg]`, with rust-analyzer's
declaration among the candidates. Most traits are outside the repository
(`Debug`, `From`, `Future`). The missed impls are in files whose module is
not known: serde's modules that `crate_root!()` declares and its tests that
reach `serde_core` through them, and two tokio files whose `mod` declarations
are written in `cfg_signal_internal_and_unix!`, which is not read as an item
macro. Another 203 tokio types are declared inside `pin_project!`
invocations, which are not read, so those impls stay unresolved
(`unbound_name`). Impls and resolutions are identical across repeated runs.

A Rust trait's supertraits are supertype facts of kind `extends`, owned by
the trait: the bounds after its name and the bounds of a `where Self: ...`
predicate, each a path joined by `::` without type arguments (a
higher-ranked bound `for<'a> Tr<'a>` names `Tr`); lifetimes and `?Sized` are
not. Each is resolved as an impl's trait is, from the trait's module, to a
trait (`tree-sitter.rust-supertrait`, `resolved`), and gives an
INHERITS_FROM edge with `heritage` `extends`. Checked with
`tools/compare_supertypes_with_scip.py --language rust`: rust-analyzer's
reference at the bound's last name confirms all 10 linked supertraits in
tokio (37 named), and the other corpora's are outside the repository (7 in
ripgrep, 28 in regex, 16 in serde, of which one, in a serde module that
`crate_root!()` declares, is `module_context_unknown`).

## C

C sources (`.c` and `.h`) are analyzed when `c` is selected (`--language c`)
and the `c` extra is installed (tree-sitter-c 0.24.1); the language is
opt-in. Declarations are those at file scope, in every preprocessor branch:
functions (`Function`, definitions and prototypes alike), structs, unions and
enums that are named and have a body (`Struct`, `Union`, `Enum`, including
those declared inside a struct's members, which C does not scope), typedef
names (`TypeAlias`) and macros (`Macro`, wherever they are defined, since a
macro holds for the rest of the file). Names are not qualified. Variables,
enumerators, fields, forward declarations, unnamed types and types and
prototypes declared in a function body are not declarations. A function
declared `static` records `Definition.static`, and a prototype (a function
declared without a body) records `Definition.prototype`. Other facts than
declarations, includes and calls are not recorded for C yet.

### C includes

Each `#include "path"`, in every preprocessor branch, is an import of kind
`include` whose specifier is the path as written. `#include <path>` and an
include computed from a macro are not recorded, since the compiler finds them
on the include path the build gives it. A compiler looks for a quoted path
first in the directory of the file that writes it, and that is the one place
resolution looks: the include links the file there with rule
`tree-sitter.c-include-relative` (`resolved`), and is unresolved
(`not_in_repository`) when no analyzed file is there. Include paths given to
the compiler (`-I`) are not known, so a header found only through one is
unresolved.

### C calls

Each call `f(...)` whose callee is a plain name is a call site, in every
preprocessor branch, its caller the function definition around it. Calls
through a field, a pointer expression or a parenthesized callee are not call
sites. `CallSite.shadowed` is True when the function's parameters or the
declarations in its body declare the name (a pointer to a function, or a
prototype written in the body), or when a declaration at file scope declares
it as a variable. A call is resolved as the linker binds it:

- `tree-sitter.c-call-static` when the calling file's translation unit
  declares a function `f` `static` (a prototype or a definition): the
  definition of `f` in that unit, since a later definition without `static`
  has internal linkage too;
- `tree-sitter.c-call-external` otherwise: the one definition of `f` without
  `static` among the repository's C files.

Both are `resolved`. Two definitions (one per program, such as a test's
`setUp`, or one per platform) are `ambiguous` (`multiple_declarations`), and
none (a C library function) is `not_defined`. A shadowed name is
`local_binding`, and a name any C file defines as a macro is `macro`, since
the macro may expand the call away.

A file's translation unit is the file and every file its resolved includes
reach, followed transitively, so a `static inline` function in an included
header or a `static` function in an included `.c` file binds there. A
definition in a file that declares its name `static` is never offered to
another unit, and an include that does not resolve adds nothing to the unit.

Four shapes the grammar gives to code it does not fully read are read
deterministically. A function declared after a macro the grammar does not
know (`API T f(...)`) has its name in an error node before the parameters.
`API int (f)(...)` parses as a function declarator applied to `int(f)`, which
C does not allow without parentheses, so the name is that inner list's one
type name. `namespace n {` in a C++ branch parses as a definition with no
parameters, and its body is read as file scope, as is text in an error node.
When the grammar cannot parse a stretch (braces opened in both branches of an
`#if`), a function's declarator can stand alone in the error node, with its
type and body as separate items: a function declarator found there declares a
function, while one inside a pointer (a pointer to a function) does not.
A macro that contains an error node (a comment in a continued line can make
the grammar take a later word as the name) is left out.

Checked against clang with `tools/compare_c_declarations_with_clang.py`
(libclang 18.1.1): every `.c` and `.h` file is parsed by clang as a
translation unit, with each directory holding a header, and each one above
it, on the include path. A translation unit with a fatal error (an include
not found, usually a header generated at build time) is left out, since what
clang recovers after one is not the program. A declaration matches when
clang reports one of the same kind and name at its name's line in the same
file, and every difference is classified. A difference is put down to a
grammar error only when the file-scope item holding it contains an error,
when it lies in an error node, or (clang only) when the item before it does,
since the grammar can end that item with a missing token and read the
declaration as an expression:

| Corpus | Translation units (fatal) | clang | Matched | Tree-sitter only: inactive `#if` / file not reported / clang error / name is a macro / grammar error | clang only: macro-generated / type in a function body / clang error / grammar error |
|---|---|---|---|---|---|
| lua/lua `c42d820` | 68 (0) | 2,909 | 2,904 | 322 / 0 / 0 / 0 / 0 | 0 / 0 / 0 / 5 |
| jqlang/jq `5c001b1` | 79 (2) | 3,017 | 2,671 | 502 / 191 / 4 / 122 / 0 | 171 / 5 / 130 / 40 |
| redis/redis `f1d498b` | 848 (278) | 19,610 | 18,284 | 1,723 / 6,564 / 12 / 3 / 161 | 1,024 / 19 / 182 / 101 |

Inactive `#if` branches are those clang skipped in every translation unit;
the declarations here cover every branch. A file is not reported when every
translation unit that reaches it has a fatal error (most of redis's vendored
jemalloc, which needs generated headers). A clang error on the line means the
translation unit is missing a type from such a header. A name that is a macro
(`#define yyrestart jq_yyrestart` before `void yyrestart(...)`, written by
flex) is declared by clang under the macro's expansion. Grammar errors are
regions tree-sitter-c does not parse, mostly macros that wrap declarations
(`JEMALLOC_ALWAYS_INLINE`); those declarations are missed (clang only) or may
be misread (Tree-sitter only, 161 in redis). Macro-generated declarations
(clang only) are written by a macro invocation, as in jq's `LIBM_DD(...)`.

## C++

C++ sources (`.cc`, `.cpp`, `.cxx`, `.c++`, `.hh`, `.hpp`, `.hxx`, `.h++`,
`.ipp`, `.inl`) are analyzed when `cpp` is selected (`--language cpp`) and the
`cpp` extra is installed (tree-sitter-cpp 0.23.4); the language is opt-in. A
`.h` header is read as C++ when `cpp` is selected, since C++ code includes it
and the C++ grammar reads C declarations too, and as C otherwise.

Declarations are those outside function bodies, in every preprocessor branch:
namespaces (`Namespace`, both parts of `namespace a::b`), classes, structs,
unions and enums that are named and have a body (`Class`, `Struct`, `Union`,
`Enum`), functions (`Function`) and member functions (`Method`, including
constructors, destructors, operators and conversion functions), definitions
and prototypes alike, type aliases (`TypeAlias`, from `typedef` and `using`)
and macros (`Macro`, wherever they are defined). Templates declare what they
wrap, and a declaration's source text starts at its `template` line. Symbols
join the enclosing namespaces and classes and any scope written before the
name with `.` (`n.C.f`); anonymous namespaces and unnamed types add no scope,
and operators are spelled as clang spells them (`operator==`,
`operator new`). A function declared in a class body is a `Method`, and so is
one defined out of line with a written scope (`void C::f() {}`), unless the
scope's last part is a namespace the file opens (`void n::f() {}` in a file
with `namespace n {`). The written scope is not looked up further. A friend
function is declared in the namespace around its class. Variables, fields,
enumerators, forward declarations and items in function bodies are not
declarations. Imports, calls and other facts are not recorded for C++ yet.

Before parsing, a word between a class key and the class's name (`class
TINYXML2_LIB XMLNode {`, `struct LEVELDB_EXPORT Options :`), which C++ only
allows when the word is a macro, is replaced with spaces; offsets and every
other byte are kept, comments and literals are skipped, and `final` is not
such a word. An elaborated type with a braced initializer (`struct S s{1};`)
has the same shape and is misread as a definition of `s`. Three other shapes
the grammar gives to code it does not fully read are read deterministically:
a member function annotated with a macro (`void f() REQUIRES(mu);`) has its
declarator in an error node, and that declarator is the one declared; a type
after an export macro (`API Status Get();`) is in an error node and the
declarator is kept, so a field annotated the same way (`int x
GUARDED_BY(mu);`) reads as a function named after the macro; and a
function's declarator standing alone in an error node declares a function,
as in C. A line holding only an upper-case name with an underscore
(`FMT_BEGIN_EXPORT`, or `FMT_CONSTEXPR` above a declaration) is a macro and
is replaced with spaces too, since the grammar would read it as the type of
the declaration after it. The same name at the start of a line before a
constructor or destructor (`FMT_CONSTEXPR explicit checker(...) : a(1) {`,
`FMT_CONSTEXPR20 ~buffer()`) is replaced too: read as a return type, it turns
the member initializers into a parse error that ends the class early. A
declarator standing alone in an error node with nothing before it (`M(a,
b);`) is a macro's invocation, not a function, unless it is in a class and
names it (a constructor whose initializers hold an `#if`). Two shapes declare no function: a declarator after
a class body in the same declaration (C++ does not allow a class defined in a
return type, so this is text after a body the grammar closed early), and a
declarator after a bit-field width (a constructor's member initializers,
`: size_(n), cap_(n)`, after a macro). An enum whose name the grammar reports
as missing (`enum : unsigned {`) is unnamed.

`tools/compare_c_declarations_with_clang.py --language cpp` checks this
against clang (libclang 18.1.1, `-std=c++20`), as for C, with namespaces and
class bodies visited, friend functions included and a class template's
constructors named without its arguments. A conversion function is compared
by kind and line only, since clang spells its type canonically. A matched
declaration whose symbol is not clang's qualified name (its named semantic
parents joined with `.`) is counted again by why: a namespace opened by a
macro (`FMT_BEGIN_NAMESPACE`), or a grammar error in or before it. Because
the scope of a C++ declaration depends on every brace before it, a function
that one side calls a `Method` and the other a `Function` at the same name
and line is put down to a grammar error when the grammar could not parse some
text before it.

| Corpus | Translation units (fatal) | clang | Matched (symbol differs: macro namespace / grammar error) | Tree-sitter only: inactive `#if` / file not reported / clang error / name is a macro / grammar error / kind after grammar error / namespace-qualified | clang only: macro-generated / in a function body / clang error / grammar error / kind after grammar error / namespace-qualified / read as an expression |
|---|---|---|---|---|---|
| leethomason/tinyxml2 `8224e42` | 4 (0) | 683 | 683 (0 / 0) | 32 / 0 / 0 / 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 / 0 / 0 / 0 |
| google/leveldb `2946558` | 132 (37) | 1,804 | 1,773 (0 / 68) | 10 / 934 / 3 / 42 / 4 / 0 / 0 | 0 / 8 / 0 / 20 / 3 / 0 / 0 |
| fmtlib/fmt `3be6709` | 74 (2) | 10,886 | 7,036 (2,259 / 856) | 742 / 50 / 0 / 781 / 84 / 0 / 13 | 3,511 / 124 / 0 / 133 / 67 / 14 / 1 |

No difference is unexplained. Most of fmt's macro-generated declarations
and names that are macros come from its bundled GoogleTest (`TEST(...)`
reads as a function named `TEST`). Namespace-qualified functions are fmt's
`test::open` and similar, defined in a test file that never opens `test`.
The expression is `int(fileno)(FILE*)`, which C++ allows to read either way.
The grammar errors are mostly `#if` branches inside a class or function that
leave braces unbalanced; from the first one on, the scope of later
declarations in the file may be wrong.

## Ruby

Ruby sources (`.rb`) are analyzed when `ruby` is selected (`--language ruby`)
and the `ruby` extra is installed (tree-sitter-ruby 0.23.1); the language is
opt-in. Declarations are modules (`Module`), classes (`Class`) and methods.
Symbols join the enclosing modules and classes and the path written in a
name with `.` (`class B::C` in `module A` is `A.B.C`; `class ::C` starts at
the top). A `def` in a class or module body, in its `class << self` or in a
block written there (`included do`, `Class.new do`) is a `Method`, whether it
defines an instance or a singleton method (`def self.m`); so is a `def` with
a receiver anywhere (`def YAML.load`, `def self.helper` at the top level),
which defines a method of that object, and so is a `def` in `class << obj`.
Any other `def` at the top level or in a block outside any class is a
`Function`. A class whose
name is not a constant path (`class self::Dynamic`) and what it holds are not
recorded. A `def` inside a method body is recorded under the same scope as
the method around it, since it defines its method when that method runs
(Ruby allows no class or module there). Methods made by metaprogramming (`attr_reader`,
`define_method`), constants, imports (`require`), calls and superclasses are
not recorded for Ruby yet.

`tools/compare_ruby_declarations_with_prism.py` checks this against Prism
(0.19.0, with Ruby 3.3.6), Ruby's own parser: `tools/ruby_declarations_prism.rb`
applies the same scoping rules to Prism's tree, and a declaration matches when
both report the same file, line and column of its name, name, kind and symbol.
A difference on a line where Prism reports a syntax error, or after one in the
same file, is put down to it; every other difference is unexplained.

| Corpus | Files (with syntax errors) | Prism | Matched | Tree-sitter only: syntax error / after one | Prism only: syntax error / after one |
|---|---|---|---|---|---|
| rack/rack `b432304` | 95 (0) | 1,014 | 1,014 | 0 / 0 | 0 / 0 |
| sinatra/sinatra `2e3f791` | 147 (0) | 1,168 | 1,168 | 0 / 0 | 0 / 0 |
| heartcombo/devise `05811fb` | 197 (9) | 1,040 | 1,035 | 6 / 0 | 2 / 3 |
| jekyll/jekyll `97c3bdc` | 162 (0) | 1,406 | 1,406 | 0 / 0 | 0 / 0 |
| mastodon/mastodon `fe9d150` | 3,342 (0) | 11,593 | 11,593 | 0 / 0 | 0 / 0 |

No difference is unexplained. devise's syntax errors are its generator
templates, `.rb` files holding ERB tags (`<% if ... %>`) that are not Ruby
until they are rendered.

## PHP

PHP sources (`.php`) are analyzed when `php` is selected (`--language php`)
and the `php` extra is installed (tree-sitter-php 0.25.2, read with its PHP
grammar, which allows HTML around `<?php` tags); the language is opt-in.
Declarations are classes (`Class`), interfaces (`Interface`), traits
(`Trait`), enums (`Enum`), functions (`Function`) and the methods of all four
class-like kinds (`Method`, abstract and interface methods included). Symbols
join the namespace and the enclosing class-like declaration with `.`
(`App.Http.Controller.handle`): a `namespace A\B;` statement scopes the
statements after it up to the next one, and a braced `namespace A\B { }`
scopes its body (`namespace { }` is the global namespace). A declaration in a
conditional block (`if (!function_exists('f')) { function f() {} }`, common
in WordPress) is recorded, once for each branch that declares it. So is one
in a function or method body or a closure: PHP declares it in the current
namespace when that code runs, so its symbol is namespace-qualified
(`App.Http.helper`, not `App.Http.Controller.make.helper`). The methods of
an anonymous class are named by the path to the class
(`App.Http.Controller.make.handle` for one in `Controller::make`).
Namespaces themselves, constants, properties, enum cases, calls and bases are
not recorded yet.

`tools/compare_php_declarations_with_php_parser.py` checks this against
nikic/PHP-Parser (v5.4.0, run with PHP 8.3.6), the parser PHPStan, Psalm and
Rector are built on: `tools/php_declarations_php_parser.php` applies the same
scoping rules to its tree, and a declaration matches when both report the
same file, line and byte column of its name, name, kind and symbol. A
difference on a line where PHP-Parser reports a syntax error, or after one in
the same file, is put down to it, and one in or after a part of the file the
grammar could not parse is put down to the grammar; every other difference is
unexplained.

| Corpus | Files (with syntax errors) | PHP-Parser | Matched | PHP-Parser only: grammar error |
|---|---|---|---|---|
| Seldaek/monolog `6d4cf3a` | 230 (0) | 1,929 | 1,929 | 0 |
| guzzle/guzzle `ba6574f` | 149 (0) | 3,380 | 3,380 | 0 |
| composer/composer `edc2b0d` | 653 (0) | 5,968 | 5,968 | 0 |
| WordPress/WordPress `e1cb5b9` | 2,072 (0) | 13,731 | 13,730 | 1 |
| laravel/framework `817f2fc` | 3,205 (1) | 38,123 | 38,123 | 0 |

No difference is unexplained, and no declaration is reported by tree-sitter
alone. The grammar error is WordPress's `function readonly()`, a fallback for
PHP before 8.1 where `readonly` is not a keyword: the grammar reads `readonly`
as one and leaves the function out.

Each clause of a `use` declaration is an import fact: its specifier is the
imported name as written, without a leading backslash and with a group's
prefix (`use A\{B, C as D}` imports `A\B` and `A\C`), its kind is `use`,
`use_function` or `use_const` (a `function` or `const` keyword applies to
every clause of a declaration, or to one clause of a group), and it binds its
alias or the name's last part. A trait `use` in a class body and a closure's
`use ($x)` are not imports. PHP compares class, function and namespace names
ignoring ASCII case, and so does resolution:

| Rule | Evidence | When |
|---|---|---|
| `tree-sitter.php-use-declared` | resolved | `use` names a class, interface, trait or enum, or `use function` a function, that exactly one analyzed file declares (one file declaring it in both branches of an `if` counts once) |
| `tree-sitter.php-use-namespace` | resolved | `use` names no such type but a namespace that analyzed files declare types or functions in; the link reaches every such file |

Other outcomes: `not_in_repository` (Composer dependencies, PHP's own
classes, and declarations in function bodies, which are not recorded),
ambiguous `multiple_declarations` when several files declare the name (test
fixtures, polyfills), and unresolved `constant` for `use const`, since
constants are not declarations here. Composer's autoload configuration is not
read: a name declared once is linked to that file wherever Composer would
look.

`tools/compare_php_imports.py` checks the facts against PHP-Parser's `use`
nodes, and resolution against Composer's class map (`composer dump-autoload
--optimize` into a temporary vendor directory, which maps each class Composer
can autoload to its file by Composer's own scan) or, for a class Composer does
not map and for a function, against the declarations PHP-Parser reads:

| Corpus | Imports (PHP-Parser) | Class map: confirmed / ambiguous including it | Declared: confirmed / ambiguous agreeing / namespace | Functions confirmed | Unresolved, nothing declares it | Contradicted |
|---|---|---|---|---|---|---|
| Seldaek/monolog `6d4cf3a` | 633 (633) | 436 / 0 | 1 / 0 / 0 | 0 | 196 | 0 |
| guzzle/guzzle `ba6574f` | 877 (877) | 379 / 0 | 19 / 0 / 1 | 0 | 478 | 0 |
| composer/composer `edc2b0d` | 3,225 (3,225) | 2,234 / 8 | 214 / 11 / 5 | 0 | 753 | 0 |
| WordPress/WordPress `e1cb5b9` | 859 (859) | no `composer.json` | 750 / 0 / 0 | 0 | 109 | 0 |
| laravel/framework `817f2fc` | 14,687 (14,687) | 9,144 / 0 | 409 / 0 / 3 | 126 | 5,005 | 0 |

Every import fact matches PHP-Parser's. The ambiguous imports are of
Composer's `ClassLoader` and `InstalledVersions`, which composer's test
fixtures declare again. A link from source to a test stub is still possible:
guzzle's `src/Handler/StreamHandler.php` imports `Openssl\Session`, which the
repository declares only in a test file (the real class comes from an
extension), and it is linked there.

## C#

C# is an opt-in language (`--language csharp`, the `csharp` extra with
tree-sitter-c-sharp 0.24.0). Declarations only so far
(`syntax.extract_csharp`): classes, structs, interfaces, records and enums,
and their methods and constructors. Symbols join the namespace (a braced
`namespace A.B { }`, or a file-scoped `namespace A.B;` for the declarations
after it) and the enclosing types with `.`, without type parameters. A
declaration starts at its first attribute, as a Java declaration starts at
its first annotation. Local functions, lambdas, properties, operators,
delegates and enum members are not recorded; imports and calls are not read
yet.

`tools/compare_csharp_declarations.py` checks this against an independent walk of the same trees (each declaration's
namespace and types read from its ancestors rather than the extractor's
scope stack, and declarations inside bodies dropped), and a lexical count of
type keywords with comments and strings removed:

| Corpus | Files | Declarations | Differences | Types: lexical / extracted |
|---|---|---|---|---|
| dotnet-architecture/eShopOnWeb `4da8212` | 254 | 724 | 0 | 255 / 257 (the 2 are generic interfaces with a `where` clause the keyword count misses) |
| jasontaylordev/CleanArchitecture `f7f9771` | 110 | 357 | 0 | 124 / 124 (2 files have grammar errors) |
| GoogleCloudPlatform/microservices-demo `src/cartservice` | 9 | 40 | 0 | 8 / 8 |

## SCIP indexers

SCIP indexes are the engine's primary source of symbol facts for Python,
TypeScript, JavaScript and Go. Each language has one pinned indexer, and the
indexers are required dependencies, not optional tools:

| Languages | Indexer | Version | Override | Columns |
|---|---|---|---|---|
| Python | scip-python | 0.6.8 | `DEEPTHOUGHT_SCIP_PYTHON` | UTF-16 |
| TypeScript, JavaScript | scip-typescript | 0.6.2 | `DEEPTHOUGHT_SCIP_TYPESCRIPT` | UTF-16 |
| Go | scip-go | 0.2.7 | `DEEPTHOUGHT_SCIP_GO` | UTF-8 |

scip-go is run as `scip-go index`. It is installed from
`src/deepthought/analysis/tools/scip/native/scipgo`, a go.mod that pins scip-go 0.2.7 with
golang.org/x/tools v0.53.0 (`cd src/deepthought/analysis/tools/scip/native/scipgo && go install
github.com/scip-code/scip-go/cmd/scip-go`). scip-go reads each imported
package from the export data the go command writes, through x/tools'
go/packages; the released 0.2.7 is built with x/tools 0.45, which cannot read
the export data Go 1.27 writes (version 5), so under Go 1.27 every call into
another package of the module or a dependency had no symbol. A scip-go on
PATH that `go version -m` says was built with an older x/tools is not used:
the engine builds the pinned one into its cache (`go_facts.build`), and
`deepthought indexers` reports it as not installed. A binary go cannot read
(and `DEEPTHOUGHT_SCIP_GO`) is used as is. CI runs the test suite on Go 1.26
and 1.27. 0.1.26 knew the standard library from a list built
into it, so the `uuid` package Go 1.27 added (imported by
`database/sql/driver`) was taken for a module's package without a module, and
every module importing `database/sql` failed with "Should not be possible to
have nil module for userland package: uuid uuid". 0.2.x reads the standard
library from the go command. 0.2.8 and later write only `typed_range`, which
the engine's SCIP reader does not decode yet, so 0.2.7 is pinned. On chi,
grpc-go, simplebank and miniflux the files covered are the same as with
0.1.26, and the chi and cobra ground truth has no regression; interface
methods now carry the method descriptor (`ResponseWriter#Write().`, was
`ResponseWriter#Write.`).

`deepthought indexers` lists them and whether each is installed (on `PATH`, or
at the override path); it installs nothing. `deepthought index-scip WORKSPACE
--output-dir DIR` runs each indexer the workspace's languages need and writes
`DIR/<indexer>.scip` with a `.sources.json` receipt (profile `<indexer>-v2`):
the index digest, the sha256 of every source and configuration input, the
producer and version, the indexer executable's digest and the arguments
without paths. `deepthought.analysis.tools.scip.indexers.validate_receipt` rejects an index whose
bytes or inputs changed. scip-go and scip-typescript indexes are also kept in
the cache directory (`scip-indexes/`), one slot per indexer, workspace,
module and settings; a later run whose receipt inputs, indexer executable
and Go version all match reads the kept index instead of indexing again.
An index built while its dependencies failed or only partly installed
(`dependencies.status` `failed` or `partial`) is never kept or reused, so
the next run installs them again.
Run settings keep symbols stable: scip-python gets
`--project-version 0` and the workspace and `src` on `PYTHONPATH` (so a
src-layout package resolves without being installed), plus the `src` of each
Python project below the root (a directory with a `pyproject.toml`,
`setup.cfg`, `Pipfile`, lockfile or requirements file), so a service's tests
bind to its src-layout package. Two of those `src` directories with a
top-level module or regular package of the same name are both left off, so
one module name never names two files; namespace packages (no `__init__`)
merge across them as Python merges them. A root holding a top-level module
of a standard-library name (a service's `src/operator` or `src/queue`) is
left off too: ahead of the standard library on `PYTHONPATH` it broke the
interpreter pyright asks for its import paths, so the whole Python index
failed, and once installed such a module is never imported under that name
anyway. A project's own directory is not
on the workspace's path; a nested Python project (a `pyproject.toml` or
`setup.cfg` below the root) whose files import one of its own top-level
modules by absolute name, as Python's `ast` reads the imports, gets a
scip-python run of its own instead: from the workspace root with
`--target-only <project>`, its own directory and `src` first on
`PYTHONPATH`, then the workspace's roots, and its declared packages
installed. A service imports its own modules by bare name (`from schemas
import ...` in src/OrderService) and two services' `schemas` cannot share one
path; running from the root keeps workspace symbols, since scip-python names
a file outside `--cwd` with a local symbol. A requirement on a distribution
the workspace itself builds (flask's examples require `flask`) is not
installed, so its source is read, and that project's own dependencies are
installed in its place; the receipt lists it under `provided`. Cross-file
references (non-local symbols defined in another document): flask
(49943b5) 3,017 to 3,135, joe0106/fastapi-microservices-orchestrator
0 to 71, AntonVagabond/OnlineStore 297 to 985, full-stack-fastapi-template
1,038 to 1,183; its SQLModel table gate stays 64/66. A fixture project that
never imports itself (poetry's 100 test fixtures) gets no run. On haystack-core-integrations (47d359e; `chroma`,
`pgvector` and `qdrant`, which share the `haystack_integrations` namespace),
references from the integrations' tests to definitions in their `src` go
from 5,403 to 6,473.

A pytest test gets a fixture's value through a parameter without an
annotation (`def test_x(app): app.route(...)`), which pyright cannot type,
so scip-python records nothing at `route` or at anything reached from it.
Each scip-python run whose documents include such tests indexes them a
second time (`deepthought.analysis.adapters.frameworks.pytest.fixture_probes`), in a copy of the workspace's
Python files where each parameter
that `deepthought.analysis.adapters.frameworks.pytest.fixtures` resolves to a module-level fixture defaults to that fixture's value (`def test_x(*,
app=_f0()):`, with the fixture imported at the end of an earlier line;
generator and async fixtures through helpers that give what they yield or
return). Fixtures that request fixtures are rewritten the same way, and the
fixture decorators are blanked, since pytest's `fixture` hides the function.
Pyright types a parameter from its default, so the types are the indexer's.
Every edit is at a line's end or inside a signature, and only global
symbols outside those spans are added, where the first index has no
occurrence. Parameters a test assigns, annotated ones, fixtures in classes
and plugin fixtures (`monkeypatch`) are left alone. The receipt records the
parameters rewritten and the occurrences added under `fixture_probes`; a
failed second run is recorded there and the first index is kept. On flask
(49943b5) the Python calls scip-python left without an occurrence go from
974 to 165 and the calls it links from 1,210 to 1,650, for about 9% more
indexing time; httpx gets 90 occurrences. Projects whose fixture parameters
are annotated (full-stack-fastapi-template) are unchanged.

scip-go gets
`--module-version 0`, and scip-typescript gets `--pnpm-workspaces` or
`--yarn-workspaces` from the workspace's manifests; `--pnpm-workspaces` only
for a `pnpm-workspace.yaml` that lists `packages` (one holding only
settings, as coder's root does, is no workspace, so each tsconfig project
is indexed from its own directory), `--yarn-workspaces` only
for a private root package, since Yarn refuses to list the workspaces of
any other ("Workspaces can only be enabled in private projects"). Neither is
passed when the root tsconfig.json compiles every file below it (no
`files`, `include`, `references` or `extends`): that configuration is the
project of each package without a tsconfig.json of its own, as the compiler
takes the nearest one above a file, and packages with their own are indexed
separately. Listed as workspaces, each package directory was a project
with no configuration: a NestJS monorepo (apps/* with only
`tsconfig.app.json`) got no index at all, and now gets 374 documents, as two
other such monorepos (0 to 66, 0 to 92) do. It runs
`yarn workspaces info` with the pinned Yarn 1.22.22, from PATH or else
installed by the engine into its cache, as is the Yarn that installs a
Yarn 1 `yarn.lock`. Yarn 1 refuses to run in a project whose
`packageManager` names another manager or Yarn 2+ (the hono examples
workspace says `npm@10.0.0`, and every file was `indexer_failed`), so the
listing runs with `SKIP_YARN_COREPACK_CHECK=1`: it reads only the
manifests, the same for any manager. An npm
workspace root that is not private (apollographql/spotify-showcase, 417
files that used to be `indexer_failed`) is indexed one tsconfig project at a
time. `--pnpm-workspaces` runs `pnpm ls`, and pnpm 9.7 and later first
switch to the release a package.json's `packageManager` names, downloading
it; hono pins `pnpm@12.6.0`, and where that download failed all 460 of its
files were `indexer_failed`. scip-typescript and every package install run
with `npm_config_manage_package_manager_versions=false`, so the pnpm on PATH
answers, except the package install described below, which tries the pinned
pnpm first. When the root's `engines.pnpm` names an exact release, `pnpm ls`
runs that release through corepack, as the install does, since any other
release refuses the project (umami: `ERR_PNPM_UNSUPPORTED_ENGINE`, every
file `indexer_failed`; now indexed). A workspace with neither
and no root `tsconfig.json` (JavaScript) is indexed as a project the engine
writes in a scratch directory: `allowJs`, every file outside
`node_modules`, recorded in the receipt as `project`. scip-typescript's own
`--infer-tsconfig` is not used: once `node_modules` holds TypeScript
declarations it infers `{}` instead of `allowJs` and indexes no file, which
left graphql-js, Ackee, node-express-boilerplate and robot-shop (424 files)
`indexer_failed`; all are now covered. A root `tsconfig.json` that selects
no file (`"files": []` with no `include`, `references` or `extends`: only
compiler options, kept for editors) is indexed the same way, extending it;
the compiler would stop with `error TS18002` instead (uptime-kuma, 527
files `indexer_failed`; now covered).
The pinned scip-typescript, and the engine's own checker programs on the
same `typescript` package (`receivers.js`, `resolve.js`, `implements.js`),
compile with TypeScript 6, which changed two defaults that decide what a
name resolves to: `types` is `[]` (no `@types` package's globals, such as
Node's `process`) and `moduleResolution` is `bundler` for CommonJS, which
finds no declarations in a package whose `exports` map lists its entry
under a `node` condition only. A configuration whose project is on an earlier
TypeScript (the `typescript` package installed nearest above it, else the
range the nearest package.json declares; for a configuration the engine
writes outside the workspace, its first file's project) gets those
options' earlier defaults back where it leaves them unset: every `@types`
package, and `node10` (with JSON modules) for CommonJS, `classic` for other
modules, as TypeScript 5 chose. A project on TypeScript 6 or later, or with
no known TypeScript, keeps the new defaults; options a configuration sets
are never changed. The preload `tools/scip/native/scip_typescript.js` does
this as each configuration is parsed, so workspace runs (pnpm, Yarn) and
referenced projects are covered too. nestjs-realworld (TypeScript 3.8,
typeorm 0.2.45, whose `exports` lists `node` entries only) resolved no call
on its injected `Repository<Entity>` fields, and its services read or wrote
no table but through their constructors; it now links 48 (rule
`data-contracts.typeorm-scip`). express-typescript-boilerplate and
node-express-boilerplate lose no resolved occurrence.
A configuration the compiler cannot read (`error TS5083`) that an `extends`
names inside the workspace, outside `node_modules`, and that does not exist
is written as an empty `{}` in the scratch copy and the run repeated; the
receipt lists each under `dependencies.placeholder_configs`. A SvelteKit
project's `tsconfig.json` extends `.svelte-kit/tsconfig.json`, which only
`svelte-kit sync` writes, by running the repository's own `svelte.config.js`;
the engine runs no repository code, as with install scripts. On immich
(8c2195c) all 117 web files were `indexer_failed` and stopped the run; they
now index, without the options the generated file adds (SvelteKit's `$lib`
alias stays unresolved). A workspace indexed in place (no packages to
install) is never written to, and such a run still fails.
Indexes are rewritten in a canonical order (documents, occurrences, symbols
and relationships sorted), since scip-go emits the same facts in a different
order from run to run.

The command reports every Python, TypeScript, JavaScript and Go source file
(outside `node_modules` and virtual environments) as `covered` or `uncovered`
with a reason:

| Reason | Meaning |
|---|---|
| `indexer_not_installed` | The pinned indexer is not on `PATH` or at its override |
| `indexer_failed`, `indexer_timeout` | The indexer exited non-zero, wrote nothing or ran past `--timeout` |
| `indexer_version_mismatch` | The index names another indexer version than the pin |
| `inputs_changed_during_indexing` | Inputs differed before and after the run |
| `no_go_module` | No `go.mod` in the file's directory or any directory above it |
| `build_constraints` | The go command builds the file on none of its platforms, and with none of the custom tags its constraint names (`//go:build ignore`) |
| `not_in_index` | The indexer ran but has no document for the file |

A known scip-python 0.6.8 fault makes one repository time out: its bundled
pyright builds unions in quadratic time, so a module holding a very large
tuple literal never finishes (netbox's `extras/data/un_locode.py`, about
111,000 entries; current pyright reads it in about two seconds). 0.6.8 is the
latest release, and the engine does not work around it: the run stops at
`--timeout` and every Python file of that run is `indexer_timeout`, named per
file.

Dependency installs (scip-typescript's packages, Go modules, Python
requirements) get their own limit: the run's timeout, at least 2,700 seconds,
or `$DEEPTHOUGHT_INSTALL_TIMEOUT`. A cold Yarn install of twenty's workspace
took longer than the indexer's limit for its files and failed as
"dependencies failed" with no reason. A failed or partial JavaScript install
now records `reason` in the receipt (each failed directory, its manager and
the last line of its output, or "timed out after N seconds"), and the
`dependencies_unavailable` warning names it.

scip-go indexes one module per run, so each `go.mod` in the workspace
(outside `vendor` and hidden directories; a `go.mod` below a directory whose
name starts with `_`, such as chi's `_examples/rest`, or below `testdata`,
such as sqlc's `internal/endtoend/testdata`, counts)
gets its own run from its
own directory, written to `scip-go.scip` for the root module and
`scip-go-<dir>.scip` (slashes as `__`) for a nested one. Document paths are
made workspace-relative and the receipt names the module. A Go file belongs to
the innermost module above it. Global symbols name the module, so a call from
one module into another binds across their indexes.

Go runs are pinned to `linux/amd64` with `CGO_ENABLED=0`, so the files a
module compiles do not depend on the machine or on a C toolchain; the receipt
records the platform and `go env GOVERSION`. A file the go command ignores on
that platform (`command_windows.go`) gets a scip-go pass for the first
platform in `go tool dist list` (first-class ports first) whose `go list`
compiles it, written to `scip-go[-<dir>]-<goos>-<goarch>.scip` with only those
files' documents; coverage says `pass: platform` and the platform. On cobra
this covers `command_win.go`.

A file still left out whose `//go:build` line names a custom tag (`e2e`,
`integration`; not a platform, toolchain, Go version, `cgo` or `ignore`) gets
one more scip-go pass per module with every tag those files name set
(`GOFLAGS=-tags=...`), written to `scip-go[-<dir>]-build-tags.scip`; coverage
says `pass: build_tags` and the tags, and the receipt records them. The files'
own constraint lines pick them, because `./...` does not even list a package
whose every file needs the tag (hatchet's `sdks/go/e2e`). Packages that do
not load with those tags are left out of the pass, as above. A file that
needs one of those tags off as well (`//go:build authdisabled && !e2e`) then
gets a pass with only the tags its own line wants, one per such set (at most
six passes a module), written to `scip-go[-<dir>]-build-tags<n>.scip`. A
`//go:build ignore` file stays `build_constraints`: by convention it never
builds (hatchet's `ocr_tesseract.go` needs the Tesseract C library).

The go command's `./...` skips directories whose name starts with `_`
(`_examples/hello`) and directories named `testdata`, but their packages
compile when named. The packages of a
module's files in such directories are checked with `go list -e`, and those
it loads without an error get a scip-go pass naming each one, written to
`scip-go[-<dir>]-ignored-directories.scip`; coverage says `pass:
ignored_directory`. One that does not load (an import nothing declares) is
left out of the pass, since scip-go fails a whole run on it, and stays
`not_in_index` with `ignored_directory_pass: does_not_load`. On chi
(c64ed7d) the 19 files of `_examples` used to be `not_in_index`; now 12 are
covered by this pass and 7 by the two `_examples` modules' own runs.
On grpc-go (9ad6d94), whose `testdata` package 42 files import, the 5 files
of `testdata/` and `security/advancedtls/testdata/` used to be
`not_in_index`; now this pass covers all 5. A `go.mod` inside `testdata` is
still not a module of the workspace (sqlc keeps 2,831 end-to-end fixture
files under such modules).

A tsconfig.json below the workspace root is a project of its own: scip-typescript
runs once for the root and once per nested project (`typescript_projects`),
each from the project's directory so its `baseUrl` and `paths` apply, written
to `scip-typescript-<dir>.scip` (slashes as `__`) with document paths made
workspace-relative and the receipt naming the directory as `module`. A file
belongs to the innermost project above it; the root run drops the documents
of nested projects. A workspace whose root indexes pnpm or yarn workspaces
(`--pnpm-workspaces`, `--yarn-workspaces`) leaves its packages to that run.
On immich v1.106.4, whose only tsconfig is `server/tsconfig.json`, the server
run covers its 487 files with the server's `baseUrl` imports resolved.

TypeScript and JavaScript files outside every tsconfig.json of the workspace
(Deno and Bun scripts, benchmarks, build configs) get a second scip-typescript
pass, written to `scip-typescript-uncovered.scip`: one project of exactly
those files that extends the root tsconfig.json (else jsconfig.json) when
there is one, with
`allowJs`, `allowImportingTsExtensions` and `noEmit`. Its receipt records that
project with workspace-relative paths, its coverage entries say
`pass: outside_tsconfig`, and it keeps only those files' documents, so the two
indexes never cover the same file. On hono it covers the 75 files the first
pass leaves out.

A JavaScript project keeps its compiler options in `jsconfig.json`, which
scip-typescript does not read. When the root has no tsconfig.json, the
project the engine writes (for the whole workspace, or for the files outside
every tsconfig) extends the root `jsconfig.json`. preact (1fbc07f) maps
`preact` to its own sources through the `paths` there; its only tsconfigs are
in `demo/` and its type tests, so its 246 core files are indexed by the
outside-tsconfig pass. Without the jsconfig, `import { options } from
'preact'` in `hooks/src/index.js` was `local 0`; now it binds to `options`
in preact's `src/index.d.ts`. Across that pass, references to a `local`
symbol fell from 30,233 to 27,002, and references into the preact package
rose from 15,543 to 18,205.

scip-python types a call into a library only when the library is importable,
so before it runs the project's declared dependencies are installed
(`deepthought.analysis.adapters.languages.python.dependencies`), read from the workspace root and every
directory below it (hidden directories, `node_modules` and virtual
environments aside): `requirements*.txt` (decoded by its byte order mark
as pip does, so a UTF-16 `pip freeze` from Windows PowerShell reads),
`pyproject.toml` `[project]` dependencies and optional dependencies,
`[dependency-groups]` and Poetry's dependencies, dev-dependencies and groups
(`^` and `~` constraints converted to PEP 440; path, git and URL entries
skipped), `setup.cfg` `install_requires` and `extras_require`, and Pipenv's
`Pipfile`. A directory with a lockfile (`uv.lock`, `poetry.lock`,
`Pipfile.lock`, chosen in that order) gives its pins (`name==version`, with
the lock's markers) in place of its `pyproject.toml`, `setup.cfg` and
`Pipfile` ranges, so the index types against the versions the project runs
and does not change when a package is released; packages from a path, a VCS
or a URL are left out. They are installed with
`pip install --only-binary :all:` into a scratch directory, so no package's
build or install code runs and the project itself is never installed. The
indexer's `python` is an empty virtual environment, so the packages of the
machine running the engine never reach the index. pip reads its usual
settings (`PIP_INDEX_URL`, `PIP_FIND_LINKS`, `PIP_NO_INDEX`). The run and its
receipt record `dependencies`: `status` (`none`, `installed`, `partial`,
`failed`), the interpreter version, the directories that declared
requirements (`projects`), the lockfiles read (`lockfiles`), the declared requirements, the installed
`name==version` set, the requirements no wheel satisfied (`failed`) and
those installed without their dependencies (`without_dependencies`). When any failed,
each covered Python file's coverage entry says
`warning: dependencies_unavailable` and is named on stderr, with the missing
requirements; the run does not fail, since the indexer ran. With SQLModel
declared, `session.add(obj)` resolves to SQLAlchemy's `Session#add`.

One scip-python run indexes the whole workspace, so a monorepo's services
share one set of packages: every directory's declarations are installed
together. When the combined install fails, pip checks each requirement for
a wheel (`--dry-run`), and the ones that have one are installed together
again, so they are still resolved as one set. Only when those conflict (two
services pin different versions) is each installed in turn, and the version
installed last is the one the index types against. On full-stack-fastapi-template
(77e550a), whose dependencies live in `backend/pyproject.toml`, the files of
`backend/app` had no occurrence of a FastAPI, SQLModel or SQLAlchemy symbol
before; now they have 205, 180 and 92. Its `emails` requirement has no wheel,
so the run is `partial` and names it. Its root `uv.lock` pins 79 packages:
the 77 with a wheel are installed at exactly the locked versions, and
`emails` and its `dkimpy` dependency (sdist only) are named.

A requirement whose own wheel exists but one of whose dependencies has none
is installed from its wheel alone (`--no-deps`) and named in
`without_dependencies`; the run is `partial`. Its source is what the indexer
reads, and nothing runs it. On instana/robot-shop (pinned corpus), `payment`
declares `instana`, whose wheel needs `fysom`, which has no wheel. Before,
`instana` was named as failed and `import instana` bound to nothing; now
instana 3.21.0 is installed and the import binds to it. `uwsgi` and
`opentracing` ship only sources, so they are still named in `failed`.

The TypeScript compiler likewise types a call into a package only when its
declarations are in `node_modules`. When the workspace declares packages and
`node_modules` is missing (`deepthought.analysis.adapters.languages.typescript.dependencies`), the workspace is
copied to a scratch directory (without `.git` and `node_modules`) and each
directory with a lockfile installs exactly what it pins, with scripts off:
`pnpm install --frozen-lockfile --ignore-scripts` (`pnpm-lock.yaml`), `bun
install --frozen-lockfile --ignore-scripts` (`bun.lock`, `bun.lockb`), `yarn
install --frozen-lockfile --ignore-scripts --ignore-engines` (a Yarn 1
`yarn.lock`) or `npm ci
--ignore-scripts` (`npm-shrinkwrap.json`, `package-lock.json`). A `yarn.lock`
with `__metadata` is Yarn 2 or later: the project's own release runs (the
`yarnPath` of `.yarnrc.yml`, else the `packageManager` version through
corepack, given the configured npm registry as `COREPACK_NPM_REGISTRY`, so
the release comes from the registry rather than `repo.yarnpkg.com`, which a
network serving the registry may not reach: outline's yarn@4.18.0 failed
with ENOTFOUND, and now its 1504 packages install) as `yarn install --immutable
--mode=skip-build`, with `YARN_ENABLE_SCRIPTS=false` and the `node-modules`
linker, since the compiler cannot read Plug'n'Play. A repository's own
policy never stops an install: Yarn 2+ runs with
`YARN_ENABLE_CONSTRAINTS_CHECKS=false` (twenty's `yarn.config.cjs` fails
post-install validation on any Node but the release its `engines` names),
Yarn 1 with `--ignore-engines`, and npm and pnpm with
`npm_config_engine_strict=false`; none of these changes what is installed.
A pnpm lockfile beside a package.json whose `packageManager` names a pnpm
release is installed first by that release
(`--config.manage-package-manager-versions=true`, downloaded from the
configured registry), then, if that fails, by the pnpm on PATH: pnpm 11 and
later write a lockfile of two YAML documents that pnpm 10 rejects as
`ERR_PNPM_BROKEN_LOCKFILE`, and a project's `engines.pnpm` may refuse any
other release. pnpm 11 and later read only `pnpm_config_*` settings, so each
`npm_config_*` setting is also given under that prefix. coder (pnpm@12.16.1)
installed no package before; now its four package directories install (184
packages). Without a `packageManager` pin, an exact `engines.pnpm` release
(`"12.3.4"`) runs through corepack (`corepack pnpm@12.3.4`), since pnpm
refuses a project whose `engines.pnpm` its own release does not meet,
whatever engine-strict says: umami installed nothing under pnpm 10 and now
installs. A directory inside a workspace root (`workspaces` in its
package.json, or a `pnpm-workspace.yaml` with `packages`) installs from
there, and one inside a directory with a lockfile does too unless it has a
lockfile of its own; a `pnpm-workspace.yaml` without `packages` (coder's
holds only `overrides`) configures its own project alone, as pnpm reads it,
so `site/` with its own lockfile installs where it is. Any other
directory whose package.json declares packages installs where it is, so a
repository of separate packages with no lockfile (grpc-node's `packages/*`)
gets each package's dependencies. Every install also runs with
`npm_config_script_shell` set to `true`: npm 10.9 runs a `file:`
dependency's `prepare` script even with `--ignore-scripts`, and a shell
that does nothing keeps it from running. A `link:` dependency (pnpm's and
Yarn's protocol) of a package npm installs is rewritten to `file:` in the
scratch copy, recorded under `rewritten_links`: npm stops on `link:` with
EUNSUPPORTEDPROTOCOL and installs nothing, and its `file:` on a directory
makes the same symlink (hatchet's `examples/serverless/cloudflare-workers`,
which has no lockfile). After a directory installs, each
package its package.json declares that ships no declarations (no `types`
or `typings`, no `types` export condition, no `index.d.ts`) and has no
`@types` package installed gets its DefinitelyTyped package, as the
TypeScript language server's automatic type acquisition gives one: the
pinned `types-registry` 0.1.794 (installed into the engine's cache) says
which packages DefinitelyTyped has and the exact version tagged `ts6.0`
(else `latest`); those are installed with npm, scripts off, into a scratch
prefix and moved into `node_modules` where nothing of that name is. The
install records them under `types`; a failed acquisition makes the run
`partial`, so its files carry `dependencies_unavailable`. Without it a
plain JavaScript Express or koa-router app has no library symbol at any
route call: node-express-boilerplate then gets 15 Express route methods
resolved in the index (0 before), koa-knex-realworld 19 koa-router ones (0
before). On grpc-node (ca7f83f) the
`grpc-js-xds` and `proto-loader` projects used to fail scip-typescript (their
tsconfig extends `./node_modules/gts/...`, never installed), leaving 542
files `indexer_failed`; now every file is covered. A directory without a
lockfile runs `npm install --ignore-scripts --no-package-lock`. A lockfile
counts only beside a package.json, so a stray one (Apollo's
fullstack-tutorial has a root `package-lock.json` and no root package.json)
neither installs nor keeps the packages below it from installing. A
directory with several lockfiles tries them in the order above until one
installs: a stale `yarn.lock` fails its frozen install, and the directory's
`package-lock.json` is tried next (nestjs-realworld-example-app). The
install record names the lockfile used and the `failed_attempts` before it.
`npm ci` is first run with `--replace-registry-host=always`, so every
pinned tarball comes from the configured registry and is still checked
against the lockfile's integrity hash; if that fails, it runs again with the
hosts the lockfile names, for packages only a private host serves.
When every frozen install fails and none timed out, the directory's first
manager installs once more without a frozen lockfile, keeping each version
the lockfile still pins: a lockfile behind its package.json (a dependency
added without relocking) makes `npm ci` stop with EUSAGE before installing
anything. nestjs-boilerplate (brocoders, `Missing: gcp-metadata@7.0.1 from
lock file`) installed nothing and its TypeORM entities were untyped; now it
installs.
An npm directory's last try adds `--legacy-peer-deps`: npm 7 and later stop
with ERESOLVE, before installing anything, on a peer dependency range no
installed release meets, where npm 6 warned and installed.
domain-driven-hexagon (no lockfile; ERESOLVE) installed nothing; now its
880 packages install.
nestjs-realworld-example-app (c1c2cc4) pins 194 tarballs to a third-party
mirror (`npm.styque.de`) the test environment cannot reach; npm retried it until the install timed out
after 15 minutes, and all 35 files were covered with
`dependencies_unavailable`. Now its 660 packages install in seconds and the
warning is gone.
A direct dependency fetched from a URL or a git host (`github:owner/repo`,
`owner/repo#ref`, `git+https://…`, `https://…/x.tgz`) that every install of
its directory failed on is left out of the copy's package.json when the
managers' failure lines name a URL it is fetched from (the same host, below
the same path; npm, pnpm and Yarn fetch a GitHub dependency's tarball from
`codeload.github.com`, which counts as `github.com`), and the directory
installs once more without a frozen lockfile. Where the npm registry
publishes a package of the same name, its release stands in instead of
leaving the dependency out: the version the spec's git ref names
(`#release/v0.1.3-novu.8`) when the registry has it, else its `latest`. Such
a dependency is usually a fork or a prerelease of that package, so the
release's declarations type the code using it, where leaving it out typed
nothing; the run is then `installed`, and nothing is marked as missing
dependencies. Each one left out or stood in for is recorded under
`unreachable_dependencies` (`package`, `name`, `spec`, `location`, and
`substitute`, the release's version) and in the run's `reason`
(`@maily-to/core installed as registry release 0.3.7`), and its index is
not kept for reuse, so the next run tries the host again. A run that left a
package out is `partial`; the rest of the project's packages install. When those packages are all the install missed
(every directory installed, with its declarations), the ingested index also
carries one `dependency_left_out` diagnostic per package, and only a file
that writes a module specifier of one of them (`'pkg'`, `"pkg/sub"`) gets
the `dependencies_unavailable` coverage warning, or has its calls without an
occurrence put down to `scip_dependencies_unavailable`; elsewhere such a
call is `scip_no_occurrence`, as in a complete install. novu left out two
editor packages and had 9,607 call sites in every project marked as missing
dependencies. Before, a git dependency whose tarball host answered 403 failed the
whole install, and every file of the project went without its packages.
A tsconfig may extend a package (ky's extends `@sindresorhus/tsconfig`), which
exists only once installed: without the install, scip-typescript stops with
`TS6053` and every file is `indexer_failed`; with it, all 98 of ky's files
are covered. scip-typescript then indexes
the copy, so the workspace is left as it was and document paths are the
same. Packages are installed once per `index_workspace`, for both
scip-typescript passes. The run and receipt record `dependencies`: `status`
(`none`, `present`, `installed`, `partial`, `failed`), each install's
directory, manager, command, lockfile digest and outcome, and the installed
package count; a failed install gives each covered file
`warning: dependencies_unavailable`.

scip-go loads each package with `go/packages`, which reads a required module
from the module cache. A missing module failed a whole module under 0.1.26; 0.2.7
indexes it but attributes its symbols wrongly. Before
scip-go runs, each Go module of the workspace has the go command download
what it needs to build and test its packages (`deepthought.analysis.adapters.languages.go.dependencies`):
`go mod download -json` from the module's directory, into the engine's own
module cache, with `GOWORK=off` and `-modcacherw`. That cache
(`$DEEPTHOUGHT_GO_MODCACHE`, else `go/mod` in the engine's cache directory;
`deepthought.analysis.adapters.languages.go.facts.module_cache`) is the one every go command the engine
runs reads and fills: the downloads for scip-go, gofacts and the call graph
are one set, kept between runs. Each run used to fill a module cache of its
own in a scratch directory for scip-go (4.2 GB on Gitpod) besides the
machine's, which gofacts and the call graph filled with the same modules
again; a module's files are checked against its `go.sum` whichever run
downloaded them. The go command is
given a copy of the module's `go.mod` and `go.sum` (`-modfile`), so the
checksums it verifies are the module's and any it adds go to the copy; the
workspace and the machine's own module cache (`GOMODCACHE`) are left as they were.

A module that requires another module the repository holds (directly or
through it, unless its `go.mod` replaces it) is built with its siblings
instead, as the `go.work` a developer joins the repository's modules with
does (often generated, not committed): a `go.work` in the scratch directory
uses the module and those siblings, `go list -e -deps -test ./...` under it
fetches what that workspace selects (checksums go to the `go.work.sum` beside
it), and scip-go runs with `GOWORK` naming it. Without it the module was
indexed against the published release its `go.mod` requires, which lacks
what the sibling beside it now declares: on mattermost, 98 calls from
`server/` into `server/public/model` functions newer than the required
v0.6.0 were `scip_package_not_loaded`. The receipt says `joined`; the
go.work's path stays out of it. Every other go command the indexers run
(and scip-go for a module with no sibling) has `GOWORK=off`: river commits
a `go.work` without its `go.work.sum`, and the go command wrote one into the
workspace while indexing, which failed the run
(`inputs_changed_during_indexing`). River without its `go.work` (as
mattermost ships): 2,024 `scip_no_occurrence` calls and the files of the
modules that failed to index before, none after; with its `go.work`, the
run that failed now gives the same answers. The go
command reads its usual settings (`GOPROXY`, `GOPRIVATE`, `GONOSUMDB`), so a
mirror works, and downloading runs no module's code. A module with
`vendor/modules.txt` downloads nothing: scip-go, gofacts and the call graph
build it from its vendor directory (`-mod=vendor`). The go command does that
by default only for a `go.mod` asking for go 1.14 or later, and
`-mod=readonly` turns it off, so an older vendored module failed to index
(go-gin-example, go 1.13: `module lookup disabled by GOPROXY=off`, the whole
index aborted) and the call graph loaded none of its packages. Its `vendor/`
holds the dependencies' copies, not repository code: the source walks of the
analyzer, the indexer coverage, the components scan and the Go call graph
leave it out, as they leave out `node_modules` (go-gin-example read 753
vendored Go files as its own before). A directory named `vendor` without
`modules.txt` is still read. Modules are downloaded once per
`index_workspace`, for every scip-go run, platform passes included, and
scip-go and the go command's package listing then read only that cache, with
`GOPROXY=off`. Before, scip-go downloaded what it lacked itself, into the
machine's cache, without a record. The run and receipt record
`dependencies`: `status` (`none`, `present`, `downloaded`, `partial`,
`failed`), the `go.sum` digest, the number of modules downloaded and each
`path@version` that could not be. A partial or failed download gives each of
the module's files `warning: dependencies_unavailable`, covered or not.

On full-stack-fastapi-template (77e550a), whose only JavaScript lockfile is
a root `bun.lock`, the install used to be an unlocked `npm install`: 103 of
386 packages landed at other versions than the lock's. bun now installs all
391 registry packages at the locked versions. A Yarn 4 project used to fail
its install (Yarn 1 refuses a project meant for corepack); it now installs.

The indexers are required engine dependencies and there is no opt-out. It
exits 3 when a file is uncovered because an indexer is missing, failed, timed
out, is another version or saw its inputs change, so a missing or failing
indexer is never read as a file without references. A file no compiler can
index (`no_go_module`, `build_constraints`, `not_in_index`) is named on
stderr with its reason and does not fail the run. On the
pinned hono, click and cobra corpora, two runs give byte-identical indexes, and
the indexes give the committed call truth again: equal for cobra, and a
superset for hono (`--pnpm-workspaces` also indexes `adapters/`) and click
(external targets the earlier environment left unresolved).

Without `--tool`, `deepthought-graph index` runs `tree-sitter`, `components`,
`service-contracts` and `data-contracts` (`graph_cli.DEFAULT_TOOLS`) into one
snapshot: the one the tree-sitter analysis names, unless `--snapshot` gives
another. Declarations and calls, the components that manifests and deploy
files declare (Compose, Helm, kustomize, with their environment settings and
links), the contracts between services and the tables code uses then come
from one command.

The tools after the first read only the workspace and the SCIP indexes the
run ingested, never another tool's facts, so each runs in a process of its
own, forked once those indexes are in memory, beside the first: one per CPU
(`DEEPTHOUGHT_TOOL_PROCESSES` overrides this; 1 runs them one after another
in the run's own process), each started only while the memory available
holds the run's resident size once for the run's own growth and once more
per child (a child may come to copy the pages it shares); none starts when
memory cannot be read. Children carry `oom_score_adj` 1000, so the kernel,
short of memory, stops a child rather than the run, and a child stopped by
a signal runs again in the run's process. A child hands its output back
pickled. On an unchanged Gitpod re-index the tools take 467 s instead of
781 s with all three beside tree-sitter, with identical facts; twenty beside
Neo4j on a 15.7 GB machine runs them in the run's own process.

A tool after the first that raises does not stop the run: the snapshot
holds the other tools' facts, its metadata lists the tool and its error
under `failed_tools` (also in the command's report), and the startup map
says that tool's facts are missing, so an agent searches for them as text.
The first tool gives the source graph the others attach to, so its failure
still stops the run.

`deepthought-graph index` always indexes, whichever tools the run selects. It
first runs the pinned indexers for the run's Python, TypeScript, JavaScript
and Go files, into a temporary directory or `--scip-output-dir DIR` to keep
them. The tree-sitter tool binds call sites in covered files through those
indexes (see Calls), and the `scip` tool reads them unless `--scip-index`
names stored indexes instead. Each analyzed file without an index is named on
stderr with its reason. When an indexer is missing or failed, the run stops
before importing anything; only files no compiler can index keep the parser's
call rules. The import report carries a
`scip` object: each indexer run, the covered file count and the uncovered
files with their reasons. The indexes a run writes are checked against their
receipts again before they are read, and are read whole: the 50 MB cap
`ingest_scip` keeps for an index from elsewhere does not apply to them
(scip-python writes over 100 MB for a large monorepo such as superset). The
SCIP analysis tool reads the indexes it is given the same way, once their
receipts validate (lobe-chat's 80 MB index used to fail there as "SCIP
producer differs from the source receipt"), and names an index it cannot
read with the reason.
`--include` and `--exclude` limit which files must
be covered; a run whose languages have no indexer (`--language rust`) indexes
nothing.

The `scip` AnalysisTool reads these indexes, one per indexer, into one
snapshot (`deepthought-graph index WORKSPACE --tool scip --scip-index
DIR/scip-python.scip --scip-index DIR/scip-go.scip`; SDK
`ScipAnalysisTool(root, index_paths=[...])`). Each index is checked against its
receipt before and after reading, each File node records its language, and two
indexes that cover the same file are refused. Documents outside the workspace
(scip-go's generated test mains in the Go build cache) are dropped before the
index is written. The TypeScript v1 index from `index-typescript` still reads
as before.

## SCIP references

The `scip` AnalysisTool stores compiler-backed references from SCIP indexes
(see [SCIP indexers](#scip-indexers) for Python, JavaScript and Go). It never
runs an indexer itself.
`deepthought index-typescript WORKSPACE --node NODE --indexer SCIP_TYPESCRIPT_MAIN`
runs a provisioned scip-typescript 0.6.0 and writes `index.scip` with a
`index.scip.sources.json` receipt: the index digest plus the sha256 of every
TypeScript, JavaScript and JSON input, taken before and after indexing. The tool
refuses an index whose bytes or inputs no longer match the receipt, before and
after it reads the index, so a stored reference always belongs to the source it
was computed from.

```sh
deepthought index-typescript ./checkout --node "$(command -v node)" \
  --indexer node_modules/@sourcegraph/scip-typescript/dist/src/main.js
deepthought-graph index ./checkout --tool scip --repository-id public-project
deepthought-graph references --repository-id public-project --snapshot REVISION \
  --symbol 'scip-typescript npm . . src/`api.ts`/handler().'
deepthought-graph dependencies --repository-id public-project --snapshot REVISION --file src/api.ts
deepthought-graph dependents --repository-id public-project --snapshot REVISION --file src/api.ts
```

Each definition occurrence becomes a Symbol node with its SCIP `native_id`
(returned by `search`), and every other occurrence becomes a Reference node.
All edges are `resolved`:

| Rule | Edge |
|---|---|
| `scip.repository-contains-file` | Repository -> CONTAINS -> File for each indexed document |
| `scip.file-defines-symbol` | File -> DEFINES -> Symbol for each definition occurrence |
| `scip.file-contains-reference` | File -> CONTAINS_REFERENCE -> Reference for each other occurrence |
| `scip.native-symbol-reference` | Reference -> REFERENCES -> Symbol when both carry the same native symbol; local symbols match only within their document |
| `scip.reference-dependency` | File -> DEPENDS_ON -> File when a reference's symbol is declared only in the other file, with the reference IDs as witnesses |

A symbol declared at several sites, such as an overloaded function or a merged
declaration, is one symbol: its references are `resolved` and link to every
site. The original tool wrote the same relationships with `confidence: 1.0`.
A native symbol defined by two different analyses is still `ambiguous` and gets
no edge, and an occurrence whose symbol has no indexed definition (a package,
or a name the indexer could not bind) is kept `unresolved` with no edge. The
queries return the stored facts only: `get_references` pages by `reference_id`
and needs `file_path` for `local` symbols, and both queries fail on a snapshot
that has no SCIP contribution instead of returning an empty answer.

`tools/typescript_reference_oracle.cjs` is an independent check. It runs the
TypeScript checker on the same workspace, without reading SCIP, and lists every
identifier whose symbol (aliases followed) is declared in the project.
`tools/compare_references_with_typescript.py` then compares each identifier
with the definitions its REFERENCES edges point to. On rxjs 7.8.1 `src/`
(251 files, TypeScript 6.0.3, scip-typescript 0.6.0):

| Outcome | Identifiers |
|---|---|
| Same declarations as the compiler | 8,951 |
| Extra declarations: one SCIP symbol for a parameter or type parameter across overload signatures (1,703), and `static now` and instance `now` of `Scheduler` sharing one symbol (10) | 1,713 |
| Fewer declarations: the compiler merges several declarations into one symbol and the index names one of them (an exported type and value of one name, 52; a property declared in several object types, 12) | 64 |
| `new X()` linked to the `constructor` instead of the class | 103 |
| Namespace import linked to the module's anchor instead of its file range | 10 |
| Overlapping (the `Scheduler.now` collision) | 1 |
| No SCIP occurrence, or occurrence left unresolved | 0 |

So every compiler-bound identifier has an edge. The 11 `Scheduler.now` links
are wrong at member level because the index gives static and instance members
of one name a single symbol; every other difference names the same declaration
at another granularity. These are properties of the index that the graph
reproduces faithfully, not corrections DeepThought makes. A further 1,533 linked
occurrences have no compiler identifier: module specifier strings (1,220),
shorthand properties and destructuring names that are their own declaration.
All 41,014 edges round-trip through Neo4j with their rule.

The work-in-progress branch also had a second reference source: a pinned
TypeScript 6.0.3 compiler run at index time that stored its own alias-closure
reference evidence beside SCIP and checked the current files again at query
time. It is not ported. The table above shows SCIP already gives every
compiler-bound identifier in rxjs an edge; the compiler adds only references
through a renamed re-export's import name, such as `outward` in the
`scip_alias_reexport` fixture, which the graph keeps unresolved rather than
guessed. A second compiler pipeline in the engine, pinned to one compiler
version, costs more than that gap. The compiler stays an offline oracle
(`tools/typescript_reference_oracle.cjs`).

## Signature types

`deepthought.analysis.tools.scip.signature_types` records which types each function's signature
names, for impact (see "Impact"). A signature is the declaration's span in
the parse tree up to its `body` (all of it for a declaration without one, such
as a `.d.ts` method or an interface method): receiver, type parameters,
parameters with their annotations and defaults, result type, and for a
function assigned to a variable (`const f = (a: A): B => ...`) the variable's
annotation too. Every SCIP reference an index records inside that span, other
than a definition, is read back to the parsed declaration its symbol is
defined at, as call binding does (see "SCIP references"); a class, interface,
struct, Go type, type alias, enum, record, trait or union becomes a
`SIGNATURE_USES` edge from the function to it (`resolved`, rule
`scip.signature-type-reference`, at the first reference's line and UTF-8
column). The edge's `roles` say where in the signature the type is named:
`returns` inside the result type (the grammar's `result` or `return_type`
field), `receiver` inside a Go method's receiver, `takes` anywhere else
(parameters, defaults, type parameters, a variable's annotation); a type named
in several parts has each role. A nested function's signature is its own, not its parent's. String
annotations (`point: "Point"`) and generic arguments (`Optional[Feature]`,
`ServerUnaryCall<Point, Feature>`) count, since the indexer resolves them.
Types declared outside the repository have no parsed declaration and are not
recorded; files no index covers get no edges. The tree-sitter tool's metrics
count them as `signature_types`.

## SCIP implementations

The same tool turns each SCIP `is_implementation` relationship into
Symbol -> IMPLEMENTS -> Symbol under `scip.symbol-implementation` (`resolved`)
when both symbols are declared in the analyzed files. A symbol declared at
several sites links from and to every site, and a `local` symbol matches only
within its document. A relationship whose target is not declared in the
analyzed files (a library type, or a file left out of the selection) gets no
edge and is counted in `implementation_relationships.external_target`.

```sh
deepthought-graph supertypes --repository-id public-project --snapshot REVISION \
  --symbol 'scip-typescript npm . . src/`dog.ts`/Dog#'
deepthought-graph implementations --repository-id public-project --snapshot REVISION \
  --symbol 'scip-typescript npm . . src/`base.ts`/Base#greet().'
```

The MCP tools are findImplementations and getSupertypes. Both queries need
`file_path` for `local` symbols and refuse a snapshot with no SCIP
contribution.

**Implementations through aliases and mapped types.** scip-typescript
records an implementation only when a class's `implements` clause names the
interface or class itself. A clause naming a type alias, a mapped type or a
utility type over it (Gitpod's `class GitpodServerImpl implements
InterfaceWithTraceContext<GitpodServer>`, `Partial<Server>`) records
nothing, though the checker gives the class the interface's members: a
mapped type over `keyof T` keeps the declarations of `T`'s members. The
tree-sitter tool asks the pinned TypeScript checker (`ts_implements`,
`tsmodules/implements.js`) for the members each `implements` type gives a
class, and the member of a class method's name DISPATCHES_TO the method
(`typescript.checker-implementation`, resolved, `producer` the compiler)
when both are declarations of the analyzed files and the index records no
such pair. A workspace package that is not installed or not built resolves
to its source (`@scope/pkg/lib/x` to `src/x.ts` by its tsconfig's `outDir`
and `rootDir`, `src` when it names no `rootDir`). When tsconfig.json emits
nothing there, a build config beside it (`tsconfig.build.json`,
`tsconfig.lib.json`, any `tsconfig.*.json`) gives the `outDir`, provided the
package.json's entry points (`main`, `module`, `types`, `typings`,
`exports`) sit inside it; a test config's output is not linked. An
`outDir` the package's own tsconfig.json searches (no `include`, so the
whole directory) is not linked: the compiler reads each file once by its
real path, and the excluded link (`dist/`, read before `src/`) took every
source with it, so the package's own run indexed no file (immich's server:
`no files got indexed`; now indexed). A linked package's `typesVersions`
targets inside the link lose their declaration extension in the scratch
copy (`./lib/*.d.ts` becomes `./lib/*`): through the link the compiler
found `lib/x.ts` for `lib/x.d.ts`, marked the resolution of `pkg/x` as
written with a TypeScript extension, and failed an internal assertion, so
scip-typescript abandoned the importing project part way through a file
(mattermost's `@mattermost/client` importing `@mattermost/types/*`:
`client4.ts` indexed only its imports, and 1,148 webapp calls of `Client4`
methods had no definition; now linked). So a JSON-RPC client
calling the shared interface (`server.getWorkspace(...)` on a proxy typed
`GitpodServer`) reaches the server method that implements it: on Gitpod's
server, 150 pairs, 116 of them `GitpodServer` methods. A member the class
inherits from a base class rather than declaring itself implements the
member too (`class UserRepo extends BaseRepository implements IUserRepo`:
`IUserRepo.findOne` DISPATCHES_TO `BaseRepository.findOne`), which scip
records only for the class's own members: on novuhq/novu 46 such pairs
(the repositories' base-class methods); immich and domain-driven-hexagon,
whose base classes name the interface themselves, gain none.

**Python overrides.** scip-python (pyright) records the same relationship
from a Python class method to the method it overrides in a class it extends,
and to the method of a `Protocol` the class implements. The tree-sitter tool
links each recorded pair whose two methods are declarations of the analyzed
files: the base or protocol method DISPATCHES_TO the method
(`scip.python-implementation`, resolved, `producer` the indexer), so a call
bound to an abstract or protocol method reaches the code it runs. Before,
these pairs were read only for TypeScript and JavaScript. Untuned:
fastapi-microservices-platform 9 pairs (two `Protocol` ports and their
implementations), Superset's tasks, commands and async events 54 (abstract
`TaskContext` methods in its core package to the host implementations,
`BaseCommand.run` to each command); a project with no class hierarchy
(contest-review-platform, a Flask-AppBuilder example) gains none.

A class also implements an interface it never names: TypeScript's types are
structural, so a class value put where the checker expects an interface or
object type is one (an argument, a return, an initializer, an assignment, an
object or array literal's element, an `as` or `satisfies`; `handlers:
ISmsHandler[] = [new BulkSmsHandler(), ...]`). The same helper reads every
analyzed file for such conversions, and the type's member DISPATCHES_TO the
class's method of its name, its own or inherited, when the class is
assignable to the type (`typescript.checker-conversion`, resolved, the
compiler the producer). A class only declared, never converted, gets no
pair. On novuhq/novu this links 94 pairs (the SMS, mail, chat and push
provider handlers behind their handler interfaces, and a repository behind
its interface) in 34 seconds; on hatchet's TypeScript SDK, 4 (a runs client
passed as the run-reference interface it fits).

A dependency injection provider binds a class to a token, and the code that
receives it names only the token and an interface: `{provide: TOKEN,
useClass: C}` (the provider shape NestJS and Angular share) and a parameter
or property decorated `@Inject(TOKEN)` declared with an interface or object
type `T`. The same helper reads both in every analyzed file, across
TypeScript projects (an application module provides a library's token), and
when the tokens are the same and the checker finds `C` assignable to `T`,
`T`'s members DISPATCH_TO `C`'s methods of their names
(`typescript.checker-di-provider`, resolved). Tokens match by value: a
string, or a const initialized with one, by its text; a Symbol or a class by
its declaration. A pair an implements clause also gives stays the clause's.
On novu, immich and domain-driven-hexagon every injected provider class also
names its interface, so all pairs are the clause's; the rule links providers
that do not.

A function put in an object literal's property is often called back through
a property of a type the literal reached by inference: redux's
`bindActionCreators({patchChannel}, dispatch)` read back through
react-redux's `ConnectedProps` as `this.props.actions.patchChannel(...)`, a
module's `export default {transaction, pagedQuery}` called as
`prisma.transaction(...)`, a hook returning `{captureException}`. The same
helper asks the checker for the root symbols of each call's property in
every analyzed file; where one is an object literal's property whose value
names a function of the analyzed files (`{f}`, `{k: f}`, `{k: o.f}`; a
function, a method, or a variable holding an arrow or function
expression), the call CALLS that function
(`typescript.checker-property-call`, resolved, dispatch `property-value`).
A property of a declared type that no literal fills links nothing. On
umami this links 45 calls (the query helpers its database modules export as
objects), on documenso 79 (an analytics hook's methods in 58 components),
on outline 5 (promise callbacks a test keeps in objects).

What scip-typescript 0.6.0 records decides what the edge means, so it is
stated here rather than refined by guessing:

- One relationship covers `extends` and `implements`, and includes indirect
  supertypes (a class implementing `Pet` also gets `Animal` when
  `Pet extends Animal`). IMPLEMENTS therefore means "is a subtype of", not
  "names in its own heritage clause".
- A class member that overrides or implements a supertype's member of the
  same name gets the same relationship.
- An interface gets none, so `interface A extends B` produces no edge.
- No `is_type_definition` is emitted, so the original tool's TYPE_OF mapping
  has no source. The original also guessed EXTENDS from words such as
  "extends" in hover documentation; that is not deterministic and is not
  ported. Direct heritage edges belong to a syntax rule instead.

`tools/typescript_supertype_oracle.cjs` is an independent check. It runs the
TypeScript checker on the workspace, without reading SCIP, and lists each class
and interface's transitive heritage supertypes and the same-named members of
those supertypes. `tools/compare_implementations_with_typescript.py` compares
them with the IMPLEMENTS edges. On rxjs 7.8.1 `src/` (251 files, 116 classes
and interfaces, TypeScript 6.0.3, scip-typescript 0.6.0):

| Outcome | Pairs |
|---|---|
| Same type pair as the compiler | 112 |
| Same member pair as the compiler | 88 |
| Missing because the source is an interface (20 type, 2 member pairs) | 22 |
| Any other missing pair | 0 |
| Edge the compiler does not list | 0 |

Every class-sourced pair matches and nothing is added; the 22 missing pairs
are the interface case above. All 200 edges round-trip through Neo4j with
their rule, and two runs produce identical edges.

## Service contracts

The `service-contracts` tool (`deepthought-graph index --tool tree-sitter
--tool service-contracts --language java --language go --snapshot REV`) links services
through the HTTP contracts their code declares. The original `api_contract`
tool scored string literals that looked like API paths (0.95 for `/api/v1/x`,
0.75 for `/x/{id}`) and inferred the method from nearby words; it never matched
clients to servers. None of it is carried over.

Facts are read from Java sources outside test source sets (`src/test/`).
From test sources only client requests are read (see "Test sources"
below):

- **Routes.** A method carrying `@GetMapping`, `@PostMapping`, `@PutMapping`,
  `@DeleteMapping`, `@PatchMapping` or `@RequestMapping` imported from
  `org.springframework.web.bind.annotation`, in a `@RestController`/`@Controller`,
  a class with `@RequestMapping`, or an interface. Paths are joined with the
  type's `@RequestMapping` path and the service's context path; each path and
  type path gives its own route, and `@RequestMapping` without `method` accepts
  any method. Each route is an `HttpRoute` node linked from its handler by
  `HANDLES`. The handler's declaring `File` node is written with it, since
  the tree-sitter pass parses Java only when asked: without it the handler
  had no file, and so no component, to be found by.
- **Requests.** Methods of a `@FeignClient` interface (its `name`, `path` and
  `url`, then each method's mapping), `RestTemplate`/`RestOperations` calls
  (`getForObject`, `postForEntity`, `exchange` with an `HttpMethod` argument,
  and the rest) on a name the file declares with that type only, and WebClient
  and RestClient `.get()/.post()/.method(HttpMethod.X)...uri(...)` chains that
  start at a name declared as `WebClient`, `WebClient.Builder`, `RestClient`
  or `RestClient.Builder`, or at `WebClient` or `RestClient` itself (clients
  `web-client` and `rest-client`).
- **HTTP interfaces.** Methods of an interface annotated with
  `@HttpExchange`, `@GetExchange`, `@PostExchange`, `@PutExchange`,
  `@DeleteExchange` or `@PatchExchange` from
  `org.springframework.web.service.annotation` (client `http-interface`),
  placed on the method's annotation. The URL is the interface's
  `@HttpExchange` URL joined with the method's (`url` or `value`); the
  method is the annotation's, or `@HttpExchange`'s literal `method`, else the
  interface's, else unknown. The base URL the proxy gets from its
  `RestClient`/`WebClient` (`baseUrl`, set where `HttpServiceProxyFactory`
  creates it) is not read, so a URL without a scheme starts with unknown text,
  as does a `${...}` property. Exchange annotations on controllers, which
  Spring MVC also serves as routes, are not read.
- **URL values.** String literals, `+`, `String.format` with `%s`/`%d`, String
  fields of the file with an initializer, no `@Value` injection and no
  assignment anywhere in the file, String locals declared once and never
  assigned, and calls to a method of the file whose body is a single `return`
  (arguments substituted). A local may also take its value from `=`
  assignments that come before the use: one statement in the declaration's own
  block replaces the value, and assignments in different branches of an `if`
  that ends before the use each give one alternative URL, plus the initializer
  when the branches do not cover every path (a `null` initializer gives none).
  Each alternative is its own request, and its edge records
  `url_alternatives`; more than 8 alternatives are unknown text. Everything
  else is unknown text. A route with
  unknown text is not read; a request keeps it as a placeholder, and URI
  template variables (`{id}`) are unknown text too.
- **Services.** A file belongs to the build module of its nearest `pom.xml` or
  `build.gradle`. The module's `spring.application.name` and
  `server.servlet.context-path` (or `server.context-path`) come from
  `src/main/resources/{bootstrap,application}.{yml,yaml,properties}`, plus the
  `<name>.*` and `application.*` files in the `classpath:` native search
  locations of any Spring Cloud Config server module in the repository. A key
  with several values or a `${...}` value gives none. Profile files,
  environment variables and remote config repositories are not read.

Python, JavaScript/TypeScript and Go sources are read too
(`deepthought.analysis.tools.service_contracts.routes.web`), outside test files (`test_*.py`,
`*_test.py`, `*_test.go`, `*.test.js`, `*.spec.ts` and the like), from
which only client requests are read:

- **Test sources.** A request or gRPC stub call in a test source file is
  read like any other and its `REQUESTS` edge carries `test_source: true`,
  so impact analysis reaches the tests that call a contract. Nothing else
  is read from those files: their routes, servers, messaging, GraphQL and
  repository-wide facts (constants, mounts, prefixes) are left out, so a
  test's stub server never becomes a route. A test's request whose base is
  unknown is not kept from its own project's routes, since tests usually
  call their own service. A test's request with no host or a loopback one,
  in a project that declares routes, matches only that project's routes:
  it calls the service under test, often in process through a router the
  test builds itself, so a path only another service serves (a Go test's
  `/catalog` served by its own test router, and by a UI elsewhere) stays
  unresolved instead of linking there. A test in a project with no routes
  of its own (an end-to-end suite) matches every route. The contract ground-truth scorer leaves
  `test_source` links out unless asked, because the labels cover
  application code.

- **Routes.** Flask and FastAPI route decorators (`route`, `api_route`, `get`,
  `post`, ...) on a `Flask`, `Blueprint`, `FastAPI` or `APIRouter` object
  imported from `flask` or `fastapi` and bound once in its scope, joined with a
  Blueprint's `url_prefix` or an APIRouter's `prefix` (Flask's `route` without
  `methods` is GET). Quart (`Quart`, `Blueprint`, `register_blueprint`) and
  Sanic (`Sanic`, `Blueprint`, `app.blueprint(bp, url_prefix=...)`) keep
  Flask's API and are read the same way, Sanic's `<name:type>` variables
  included (`<rest:path>` matches several segments); rules `quart-route`,
  `sanic-route`. Sanic examples: 49 of 63 decorators (the rest websockets
  and versioned blueprint groups); Quart examples 7 of 8. A decorator whose receiver is not bound in its file
  `methods` is GET). aiohttp's server (rule `aiohttp-route`): decorators of
  a `RouteTableDef` (`@routes.get(path)`, `@routes.route(method, path)`,
  `@routes.view(path)` for any method), `app.router.add_get(path, handler)`
  and the other `add_*` methods, and route definitions (`web.get(...)`,
  `web.route(...)`) listed in `app.add_routes([...])`, on an `Application`
  or `RouteTableDef` from `aiohttp.web` bound once in its scope;
  `add_subapp(prefix, app)` prefixes the sub-application's routes, and
  `{name:regex}` is a variable, and `router = app.router` is the
  application's router. aio-libs/aiohttp's examples give 37 of 45
  registrations. A router reaching a module-level function as an argument
  (`def setup_routes(app)`, called with `app = web.Application()`, or a
  Flask Blueprint passed to `register(bp)`) is that router inside the
  function, for every framework above: the calls of the function in its
  module or a module importing it pass it, followed through up to three
  functions passing the parameter on; parameters given routers of
  different frameworks are not read. aiohttp-demos: 28 of 34 registrations
  (none before; the rest call a bound method held in a name). Assigning to
  a subscript or attribute (`app["config"] = ...`) does not rebind the
  name. A decorator whose receiver is not bound in its file
  (`from app.api import bp`, then `@bp.route(...)`) is read when the
  scip-python index resolves the name to one such router another module
  binds; the route takes that router's full prefix, mounts included (rules
  `flask-route-imported-router`, `fastapi-route-imported-router`). Without
  an index those decorators are not read. A router made by a constructor
  this reader does not know (a subclass, or `APIRouter =
  router_class(...)`, a class a factory returns) is FastAPI's or Flask's
  when the index resolves its methods (`router.get`,
  `router.include_router`) to exactly one of their router classes; its own
  prefix and mounts are read as theirs. Litestar handlers
  (`service_contracts/litestar.py`, rule `litestar-route`) are functions
  decorated with `get`/`post`/`put`/`patch`/`delete`/`head` or
  `route(path, http_method=...)` imported from `litestar`; a path list is
  one route per path. A method's class is a Controller (Litestar reads
  handler methods only there, whatever base it reaches `Controller`
  through), so its `path` attribute comes first. Handlers, Controllers and
  Routers listed in `Router(path=..., route_handlers=[...])` take that
  Router's path, joined through the Routers listing it in turn, across
  imports; `{name:type}` is the variable `{name}`. Starlette routes
  (`service_contracts/starlette.py`, rule `starlette-route`) are
  `Route(path, endpoint, methods=...)` calls from `starlette.routing`: a
  function endpoint without `methods` serves GET, an `HTTPEndpoint` class
  the HTTP methods it defines (each its own handler). A route is under the
  path of every `Mount` holding it, through `Router`/`Starlette(routes=...)`
  apps, `Host`, lists and the names binding them (`routes = [...]`,
  `.append`/`.extend`, `+=`, a function returning them), in the file and
  across imports. Django Ninja routes (rule `django-ninja-route`, and
  `django-ninja-route-imported-router` for a receiver another module
  binds) are functions decorated with `get`/`post`/`put`/`patch`/`delete`
  of a `NinjaAPI` or `Router` imported from `ninja`. A Router takes the
  prefixes `add_router(prefix, router)` mounts it at, the router given or
  named by its dotted path (`"app.api.router"`, which Ninja imports);
  `{int:id}` is the variable `{id}` and `{path:name}` several segments. The
  Django URL that includes `api.urls` is not read, so every Ninja route's
  base is unknown, as is that of a Router mounted on an API the reader does
  not know (a parameter, a subclass from another library). On the untuned
  ArchiveBox all 66 Ninja endpoints are read with their router prefixes
  (none before); on django-nextjs-backend-api 5 of 7 (the other two are on
  a `NinjaExtraAPI`, a subclass from django-ninja-extra). A JavaScript or TypeScript call
  whose method the scip-typescript index resolves to a router library's
  registration method is a route whatever its receiver is called or
  where it was made: Express `get`/`post`/.../`all` of `IRouter`,
  `Application` or an `IRoute` chain (`router.route(path).get(h).put(h)`,
  path from `route`), and koa-router `get`/`post`/`put`/`patch`/`del`/
  `all` (rules `express-route-resolved-method`, `koa-router-route`). A call
  with no handler argument (`app.get("port")`) is none. koa-router routers
  join their `prefix` option and the paths they are mounted at with `use`,
  including `router.routes()` mounts and exports; the index decides what
  is a koa-router `Router` (`@koa/router` 13 and later ship their own
  types: the constant `Router` and the class `RouterImplementation`). A
  route path written without a leading slash joins its mount path as
  `/path`. An app that mounts routers with `use` (a Koa or Express app)
  holds them, so the path it is mounted at, with `use` or koa-mount's
  `mount(path, app)`, prefixes their routes. A mounted router imported
  through a module that re-exports it (`export { default } from`,
  `export { default as users } from`, `export * from`) is followed to the
  module that declares it. Plain JavaScript gets these symbols through
  the DefinitelyTyped packages acquired before indexing. Hono routes (rule
  `hono-route`) are `get`/`post`/.../`all` calls the index resolves to
  Hono's methods, under the app's `basePath` and the paths it is mounted
  at with `route(path, app)`, which the index resolves the same way; an
  app built as one chain of calls (`new Hono().get(...).post(...)`) is the
  app the chain is bound to, and one mounted in place is at the root. A
  parameter with a regular expression (`:id{[0-9]+}`) is a path variable
  like `:id`. `@hono/zod-openapi`'s `app.openapi(route, handler)` takes
  the method and path of the route object `createRoute({method, path})`
  makes, in place or followed through names, imports and namespace
  members to its declaration (as ts-rest contract routes are); one that
  is not followed is `route_object` unread. A router mounted under a
  prefix with unknown text (`` route(`/v${version}`, api) ``) keeps the
  paths after that text, with an unknown base. Fastify routes
  (`service_contracts/fastify.py`, rule `fastify-route`) are
  `get`/`post`/.../`all` and `route({method, url, handler})` calls on an
  instance the index resolves the method to Fastify's `FastifyInstance`
  for, or that is the first parameter of a plugin function the repository
  registers (`register(plugin, {prefix})`, inline, local or imported) or
  `@fastify/autoload` loads; Fastify always calls a plugin with the
  instance. Prefixes follow encapsulation: a plugin's routes take the
  prefixes of the plugin registering it plus its `prefix` option, a
  `fastify-plugin` wrapper takes none, and autoload, read as its
  `find-plugins` loads a directory (its `index` file, else every script but
  `autohooks`), adds the directory path below `dir` (unless
  `dirNameRoutePrefix: false`), a literal `autoPrefix` export in its place,
  and `options.prefix`. A prefix the code does not fix leaves the base
  unknown; a register call inside a function not (yet) known as a plugin
  waits until the known prefixes settle, whatever order the files are
  read in, so a plugin registered with a known prefix gets no unknown one
  too. A `dir` other than `path.join(__dirname | import.meta.dirname,
  "...")`, desm's `join(import.meta.url, "...")` or
  `fileURLToPath(new URL("...", import.meta.url))` is
  `autoload_dir_not_literal`. A module a package.json script starts with
  `fastify start [flags] <file>` (fastify-cli) exports the root plugin, so
  its routes take no prefix though nothing in the repository registers it. Tornado routes
  (`service_contracts/tornado_routes.py`, rule `tornado-rule`) are read
  where a rule is written, since its list is often built in one module and
  given to `Application` in another: a tuple `(pattern, Handler, ...)` or a
  call the index resolves to `tornado.web.url`/`URLSpec`, whose handler
  the index resolves to a repository class whose bases reach Tornado's
  `RequestHandler` or `WebSocketHandler`. The pattern is read as Django's
  `re_path` regexes are. Each method goes to the class's `get`, `post`,
  ... (its own or a repository base's); a class extending Tornado's
  `StaticFileHandler`, `RedirectHandler` or `WebSocketHandler` also
  answers what they answer (GET, and HEAD for static files). A handler
  with no method of its own is no route. Untuned: atxserver2 39 routes
  from its `urls.py` list (only a handler made by a factory call is not
  read), atxserver2-android-provider 2, tornado-sqlalchemy-template 2
  (through `url()` inside an `Application` subclass); CarbonDate pins
  Tornado 5, which does not install on the analysing Python, so its
  handler base is not resolved and it reads none. Falcon routes
  (`service_contracts/falcon_routes.py`, rule `falcon-add-route`) are
  `add_route(uri_template, resource, suffix=...)` calls the index resolves
  to Falcon's `App`/`API` (compiled Falcon wheels are named under the
  workspace package, so the `falcon.app` module says it, and a module the
  repository defines is not taken for it). The resource is a constructor
  call of a repository class, written there or bound once in the scope;
  each method goes to its responder `on_<method>` (`on_<method>_<suffix>`),
  the class's own or a repository base's, and template fields are
  parameters. Untuned: elixir 0->17 routes, vscodeoffline 0->7, promenade
  0->2 (its other routes are added in a loop over a list: `path_not_literal`).
  Django routes are
  URLconf entries (`service_contracts/django_urls.py`, rule
  `django-urlconf-route`): from a module's `urlpatterns` (with `+=` and
  `+` and the module's own lists), a call the scip-python index resolves
  to Django's `path`, `re_path` or `url` whose view the index resolves to
  a function or class of the repository (`View.as_view()` names its
  class) is a route. A function view takes any method. A class-based
  view has one route per handler, as `View.dispatch` sends each method to
  the handler named after it: `get`, `post`, ... methods of the class or
  its repository bases, the methods of Django's generic views
  (`TemplateView` GET, `FormView` GET and POST, ...) and of DRF's generic
  views among its bases, whose handler is the action the class overrides
  (`RetrieveAPIView` GET goes to `retrieve`, PATCH to `partial_update` or
  else `update`), else the class. A class with a base that is none of
  these keeps one route for any method (django-realworld-example-app: 10
  any-method routes on classes became 14 routes, each to its handler
  method). An `include` of a dotted module
  or of a list joins its pattern before the included entries. `path`
  converters are parameters; a regex is read with Python's own regex
  parser the way Django reverses it (groups are parameters, anchors and
  optional parts dropped), and any other construct is `path_not_literal`.
  A URLconf no other includes is at `/`; one included at a pattern the code
  does not fix keeps an unknown base. A view the index does not resolve to
  the repository (`admin.site.urls`) is `view_not_resolved`. An
  `include("package.urls")` of a module the repository does not hold reads
  the URLconf the installed package ships (`django/package_urls.py`, from
  the run's installed site-packages, `service_contracts/installed.py`):
  `path`/`re_path`/`url`/`include` are known by the module's own imports,
  `urlpatterns` additions at the top level and inside module-level `if`
  blocks count (settings decide them at run time), and string includes of
  other installed modules are followed. Each entry is a route of any method
  under the include's prefix, anchored by HANDLES at the repository file
  that includes it (no handler of the repository serves it), with
  `plugin_mount`, `package` and `package_file` ("file:line" in the
  package) on the route and its `name` registered for `reverse`. Django
  REST
  framework routers (`service_contracts/drf_routers.py`, rule
  `drf-router-route`) are read where a URLconf includes `router.urls` of a
  value whose `register` the index resolves to DRF's: each registered
  ViewSet has the routes `SimpleRouter` generates for its actions
  (`{prefix}/` GET list and POST create, `{prefix}/{lookup}/` GET retrieve,
  PUT update, PATCH partial_update, DELETE destroy, and each `@action` with
  its `detail`, `methods` and `url_path`), the actions read from the class,
  its repository bases and the DRF ViewSet and mixin classes the index
  resolves among them. A ViewSet with any other base is
  `viewset_base_not_resolved`. Flask routes registered in code
  (`service_contracts/flask_views.py`, rules `flask-add-url-rule`,
  `flask-restful-resource`, `flask-restx-resource`): an `add_url_rule`
  the index resolves to Flask's, on an app or Blueprint, with a view
  function or `View.as_view()` class; and Flask-RESTful / RESTX /
  RESTPlus `add_resource` calls and class `route` decorators on an `Api`
  or `Namespace`. A class view has one route per handler (`get`, `post`,
  ... of the class or a repository base), else the `methods` given, its
  `methods` attribute or GET. Prefixes join the Blueprint's (as composed
  for decorators), the `Api` prefix and the Namespace path (`/name`, or
  the `path` of `Namespace` or `add_namespace`), followed through names
  bound to other names (`api = UserDto.api`); an unknown part leaves the
  base unknown. Before, none of these were read: AI-Horde 0 -> 106 routes
  (72 of 73 resources), flask-restplus-boilerplate 0 -> 5 with full
  prefixes. Flask-AppBuilder views and APIs
  (`service_contracts/flask_appbuilder.py`, rule `flask-appbuilder-route`):
  a repository class reaching one of the library's view or API classes
  through its bases (as the index resolves them) serves each method
  decorated with the library's `expose` (its own or a repository base's)
  under its `route_base`, else `/api/<version>/<resource_name>` for an
  API and `/<class name>` for a view, lowercased as `create_blueprint`
  makes them; `ModelRestApi` adds its CRUD routes (`/_info`, `/<pk>`, `/`).
  `include_route_methods` / `exclude_route_methods` filter the routes
  when their names are known, through constants and unions
  (`RouteMethod.REST_MODEL_VIEW_CRUD_SET | {...}`). Classes only
  extended, and not passed to a call (`add_api(X)`), are shared bases and
  have no routes; a class on another library class (the security APIs,
  chart views) without its own `route_base` is unread
  (`base_not_known`) when it exposes methods of its own. Superset's server 0 -> 384 routes; the library's
  example apps and Airflow 2.10's webserver (115 routes) read right. Express `get`/`post`/.../`all` calls on an app or Router
  made from the `express` module and bound once; Go `HandleFunc`/`Handle` in a
  file importing `net/http` or `gorilla/mux`, with the methods of a chained
  `.Methods(...)` or a Go 1.22 `"METHOD /path"` pattern. A first argument
  that is literal text not starting with `/` is not a path (grpc-gateway's
  `mux.Handle("GET", pattern, h)` on its own ServeMux), and files
  protoc-gen-connect-go generates are not read for routes: their
  `mux.Handle("/pkg.Service/Method", ...)` serve the RPC, which the gRPC
  contract already stands for. On a `net/http` ServeMux the handler is the
  module function the type checker says the handler argument runs: the one
  it names, the one a factory call there returns, or the one function an
  adapter or middleware call is given as a value
  (`ToHTTPHandler(deps, api.HandleListTags, mws...)`,
  `s.requireAuth(s.handleInit)`); go-shiori/shiori's routes went from 0 to
  47 of 49 with a handler, coollabsio/jean's authenticated routes from none
  to all. Gin, Echo, chi
  and Fiber routes (rules `gin-route`, `echo-route`, `chi-route`,
  `fiber-route`) come from the Go type checker (`service_contracts/routes/go_routes.py`
  over gofacts): a route is a call whose receiver go/types types as one of
  the library's router types (Gin `Engine`, `RouterGroup`, `IRouter`,
  `IRoutes`; Echo `Echo`, `Group`; chi `Mux`, `Router`; Fiber v2 and v3
  `App`, `Group`, `Router`, and v3's `Register`). The calls are Gin and Echo
  `GET`/`POST`/.../`OPTIONS`, `Any`, `Handle`/`Add(method, path, ...)` and
  `Match([]string{...}, path, ...)`; chi `Get`/.../`Trace`,
  `Method`/`MethodFunc(method, path, handler)` and `Handle`/`HandleFunc`
  (any method); Fiber `Get`/.../`Patch`, `All` (any method) and `Add` (one
  method in v2, a `[]string` in v3), and the verbs of the `Register` a v3
  `Route(path)` returns, which take no path. The handler is the last
  argument in Gin and chi, and the first after the path in Echo.
  julienschmidt/httprouter routes (rule `httprouter-route`) are the verbs
  `GET`/.../`OPTIONS(path, handle)` and `Handle`/`Handler`/`HandlerFunc
  (method, path, handler)` on its `Router`, which has no groups; on four
  untuned repositories (audiodeck, open-local, go-auth, watchdog) they read
  27 routes (none before; watchdog's helper registering a path parameter
  is unread, the path not literal). PocketBase routes (the `pocketbase` framework plugin, through the tool's `GO_ROUTERS` contribution point; rule
  `pocketbase-route`, `tools/router` under either module path) are the
  verbs `GET`/.../`OPTIONS(path, action)`, `Any(path, action)` and
  `Route(method, path, action)` on a `Router` or `RouterGroup`; `Group
  (prefix)` adds a prefix and `Bind`/`BindFunc`/`Unbind` keep it; on an
  untuned repository (beszel) they read 25 routes (none before).
  gorilla/mux routes (rule
  `gorilla-mux-route`) are `Handle`/`HandleFunc(path, handler)` on its
  `Router`, with the methods of a `Methods(...)` call on the `Route` they
  return (any method without one), and `Handler`/`HandlerFunc(handler)` on
  the `Route` a `Path(path)` or `PathPrefix(prefix)` call returns (a
  `PathPrefix` route matches every path under the prefix, written as a
  trailing rest segment; `Methods(...)` before or after the handler names
  its methods); a `PathPrefix`/`Path(prefix)` route's
  `Subrouter()` is a router under the prefix (one made from `NewRoute()`,
  which adds no path, is under its router's prefixes), followed through
  the variables and struct fields it is held in. A route registered through
  the module's own functions is read where they are called: a function or
  method shaped like a registration (a string parameter, and a func or
  interface parameter or a slice or map of them) whose parameters a router
  call takes as its path (or the range variable over one), and as its
  method, handlers or router, registers a route at each call passing a
  literal path, with what the call passes; a function passing its own
  parameters to such a function is one too, up to four levels (a route
  group type's `GET(rel, h...)` calling its `handle(http.MethodGet, rel,
  h...)` calling the group's `Handle`; a helper looping over `paths
  ...string`). The router a wrapper value holds in a field is the one the
  function that made the value set the field from (`wrap(v1.Group("/x"))`,
  through copies such as `g.With(policy)`), else unknown unless the module
  sets the field to one value only. The router calls inside such functions
  are not reported as unreadable. On WeKnora (a route group type and a
  helper over Gin) this reads 415 more routes, on vikunja's CalDAV helper
  6; 11 other Go repositories read the same routes as before. A router
  the module writes itself (`go-own-router`) is read the same way: a
  method of a module type serving HTTP (a `ServeHTTP(http.ResponseWriter,
  *http.Request)` method) taking two strings and handlers, where the
  calls writing an HTTP method (or a comma-separated list) to one string
  write a path or nothing to the other, registers a route at each call
  (and through its wrappers, `Get(p, h...)` calling `Handle("GET", p,
  h)`). Routes kept as struct records and registered later (`for _, r :=
  range rr.routes { router.Handle(r.method, r.pattern, r.handlers) }`) are
  read where each record literal is made, from what its fields are made
  of: the making function's parameters, constants, `path.Join`, and the
  fields of the value it is called on. Such a field of a func literal's
  parameter is what the record the call's function makes sets it to (a
  group `Group("/api", func(api R) {...})` whose function makes
  `{prefix: rr.prefix + pattern}`). A call through an interface method
  reaches each module method the type checker says implements it; the
  router that method holds is then not known. The own router's prefix is
  never known (gitea keeps it on a stack), so each path gets an unknown
  base. On gitea this reads 1,223 routes (none before, its chi calls
  take built paths); pocketbase (records turned into `ServeMux` patterns
  in loops) reads none, and 13 other Go repositories read the same routes
  as before. In every
  framework, a handler argument that is a call given exactly one module
  function or method as a value (`auth(handler, false)`, `api.SessionRequired(handler)`) has that
  function as its handler. On statping's 70 gorilla routes all 70 get a
  handler (its five `pprof` routes on a `ServeMux` name library functions
  and keep none). Fiber
  (v2 and v3) runs a route's handlers in the order written and stops at
  one that does not call `c.Next()`, so the endpoint is the first handler
  argument that never calls `Next` on its context: the type checker gives
  each `Ctx.Next` call's receiver variable, a func literal argument calls
  it when that variable is its parameter, and a module function, method
  value or handler factory when the variable is declared inside it. Both
  `Post(path, Protected(), Logout)` and `Get(path, ctl.Show, Restrict())`
  are read. When a handler before the endpoint is a library's or not one
  declaration, whether it passes the request on is not known and the last
  argument is taken. Paths and methods are
  the values the type checker's constant and string folding gives; a
  method that is not literal leaves the route unread
  (`method_not_literal`), and a file importing a router package that the
  type checker could not read is unread as
  `not_type_checked:<reason>` (a failed build, a timeout).

  The router's prefix follows go/types objects, not names: the variable,
  `var` or struct field the router is assigned to (in any file of the
  module), the call it is (`r.Group("/v1").GET(...)`), the parameter of a
  module function that callers pass it to (one route per distinct prefix,
  across packages), and the first parameter of a func literal, or of a
  module function or method passed as a value (`api.ConfigureRouter`), or
  of the func literal a called module function returns from every return
  (`r.Route("/v3", routes(auth))`), that chi's `Route(prefix, fn)`/`Group(fn)` or Fiber v2's
  `Route(prefix, fn)` calls.
  `Group` (and chi/Fiber v3 `Route`) joins its prefix; Gin's and Fiber's `Use`, chi's
  `With`, chi's `Group` and a verb that returns a router keep it. A root
  router (Gin `Engine`, Echo `Echo`, chi `Mux`, Fiber `App`) adds no
  prefix, wherever it comes from, unless the variable or field holding it
  is mounted: chi's and Fiber's `Mount(prefix, sub)` gives `sub` the
  prefix. A router no assignment or caller gives
  is passed in from outside what is read, and its routes have an unknown
  base (`base_unknown`). Gin, Echo and Fiber `:id` are route variables and
  `*rest` matches the rest of the path; chi's `{id}` and `{id:regex}` are
  route variables and a trailing `*` matches the rest. The handler is the
  module function or method the handler argument names (`h.List`), or the
  one a call there calls when that call passes no function value: a handler
  factory such as `p.Create()` anchors to `Create`, while a call given a
  function or a func-typed value (a middleware such as `auth(token)`) is
  not followed. A conversion to a func type (`http.HandlerFunc(List)`) is
  its function, also through a variable assigned only that conversion and
  through that variable's `ServeHTTP` method value (`token.ServeHTTP`).
  A handler or middleware held in a variable the module writes exactly once
  (a local or a package variable, by its declaration or one assignment, its
  address never taken) is what that one value is, followed the same way:
  `reqSignIn := verifyAuth(opts)` anchors to `verifyAuth`, and a call of
  such a variable (`authorize := ac.Middleware(x); authorize(eval)`) to the
  factory that made it. A wrapper given a value whose type the wrapper's
  result takes (`routing.Wrap(hs.Notifiers())`) anchors to that value's
  factory, or, for a wrapper inside the wrapper
  (`Wrap(s.guard(s.create, "x"))`), to the one function the inner wrapper
  is given; a func-typed setting a middleware factory takes, which its
  result's concrete type does not, is not followed (a wrapper returning an
  empty interface takes either). On 12 untuned Go repositories this changes no
  route's paths, gives 17 routes a handler they lacked (gitea, WeKnora,
  gin-vue-admin) and 77 routes guard middleware held in variables (gitea
  48, vikunja 15, stash 12, WeKnora 2), all checked against the source.
  A group method that sets fields of its router (`r.prefix += pattern`,
  `r.use = append(r.use, middleware...)`) and then calls its func parameter
  gives the routes registered on the same router inside that callback
  (lexically, in the func literal passed to the group call) what it sets,
  for the fields the route's method reads (itself or through methods it
  calls on its receiver): the one string field is the prefix, joined from
  the groups around the route; handler fields add the middleware each
  group is given. On 14 untuned Go repositories this changes only gitea:
  1,029 of its 1,229 routes get their group prefixes
  (`/-/admin/system_status` instead of `/system_status`) and routes with
  middleware go from 315 to 1,011 (its sign-in and permission guards);
  the others are unchanged.
  A router mounted from a call of a module function
  (`r.Mount("/api", apiRouter())`) is the variable the function returns,
  so its routes take the mount's prefix. Not read: Fiber's optional `:id?` and `+`
  parameters, which are kept as written.
  Nitro routes (Nuxt's server engine; `service_contracts/nitro.py`, rule
  `nitro-route`) are files under `api` (at a literal `apiBaseURL`, else
  `/api`) or `routes` of a Nuxt server directory (`server`, or a literal
  `serverDir`) or a Nitro project's `srcDir`: `[x]` is a variable,
  `[...x]` the rest, `index` its directory, and a `.get`/`.post`/...
  suffix the method; the default export handles it, so the route belongs
  to the file. ofetch requests (`$fetch`, `$fetch.raw`, Nuxt's `useFetch`
  and `useLazyFetch` where no import shadows them, `ofetch` imported from
  `ofetch`) take the `method` and a literal `baseURL` option. Before,
  neither was read: nuxt.com 0 -> 100 routes and 40 linked requests;
  nuxt-todos-edge 6 routes, every `$fetch` linked.
  tRPC procedures (`service_contracts/trpc.py`, rule `trpc-procedure`):
  routers are calls of tRPC's `router`/`mergeRouters` (`t.router` of
  `initTRPC...create()`, or a name bound or imported as one) with an object
  literal of procedures (chains ending in `.query`, `.mutation`,
  `.subscription`), routers and nested objects; routers no other includes
  root the dotted procedure paths. A query or subscription is
  `GET {endpoint}/{path}`, a mutation `POST`, at the one endpoint of the
  repository (an `endpoint` option of an `@trpc/server/adapters` call, a
  path an Express `use` mounts an adapter at, or a Next.js
  `pages/api/<path>/[param]` file holding the adapter), else under an
  unknown base. Client requests are `x.a.b.useQuery()` (and the other
  query, mutation and subscription methods) on a tRPC value: a name bound
  to a call of an `@trpc/` function, destructured from one, bound to a call
  of another (`const trpc = useTRPC()`), or imported from a module binding
  one (relative or tsconfig `paths` imports). Before, none was read:
  create-t3-turbo 6 procedures, 8 calls linked; next-office-booking-app
  11 and 13; t3stack-todo-app 5 and 5; trpc's prisma starter 4 and 1.
  hapi routes (`service_contracts/hapi.py`, rule `hapi-route`): in a
  package depending on `@hapi/hapi` or `hapi`, `x.route(config)` with an
  object literal holding `path` and `method` (a verb, `*` or a list), or a
  list of them. A named function of the file as `handler` (or
  `options`/`config` `handler`) handles it, else the file. `{id}`/`{id?}`
  are variables, `{rest*}` the rest of the path. A plugin registered with
  `routes: {prefix}` (in `server.register` or a glue manifest, the plugin
  a relative module path or a name bound to `require` of one) prefixes
  its file's routes. Before, hapi was not read: jedireza/frame 0 -> 57
  routes, rjmreis/hapi-api 0 -> 3 under its `/api` plugin prefix.
  Next.js API routes (rule `nextjs-route`) are files of a
  package whose `package.json` depends on `next`: `pages/api/**` (or
  `src/pages/api/**`) is one route for any method, handled by the default
  export, with `index` naming its directory; `app/**/route.{js,ts}` (or under
  `src/app`) is one route per HTTP verb the module exports (a function, a
  `const`, or `export { local as VERB }`), handled by that definition (a
  `const` bound to a function's name, `export const GET = handler`, is
  handled by that function). Route
  groups `(name)` and parallel slots `@name` add no segment; `_private`
  directories and intercepting routes `(.)name` are not routes; `[x]` is a
  route variable and `[...x]`/`[[...x]]` match the rest of the path. A
  single literal `basePath` in `next.config.{js,mjs,cjs,ts}` prefixes every
  route; rewrites and middleware are not read. SvelteKit endpoints (rule
  `sveltekit-route`) are `src/routes/**/+server.{js,ts}` files of a package
  depending on `@sveltejs/kit`: one route per exported HTTP verb, and an
  exported `fallback` handles any method. Groups `(name)` add no segment;
  `[x]` and `[x=matcher]` are variables, also inside a segment
  (`[id].json`), `[...x]` matches the rest of the path, and an optional
  `[[x]]` gives the route with and without that segment. A single literal
  `paths.base` in `svelte.config.{js,mjs,cjs,ts}` prefixes every route; page
  loads and form actions are not routes. Flask `<id>`, Express
  `:id` and Go `{id}` are route variables; Flask `<path:x>`, FastAPI
  `{x:path}` and Go `{x...}` match the rest of the path. A Go path after a base
  path variable (`baseUrl + "/cart"`) is matched as if the base added no
  segments, as for requests, and its route records `base_unknown`. A handler
  that is a named function (or, in Go, a method name unique in the package
  directory) is linked by `HANDLES`; a closure's route hangs off its file.
  Python mounts compose across files: `parent.include_router(child,
  prefix=...)` joins the parent's prefix, the mount prefix and the router's
  own; `parent.register_blueprint(child, url_prefix=...)` joins the parent's
  prefix and the mount prefix, which replaces the blueprint's own. The child
  is a name bound once in its file, found through the file's imports
  (relative to its package, else under the nearest enclosing directory that
  holds the module, following re-exports). A router mounted twice gets a
  route per mount; one never mounted keeps its own prefix. A prefix the code
  does not fix at the start of the path (`prefix=settings.API_V1_STR`) keeps
  the route, matched on the rest of its path, and the route records
  `base_unknown`. Express mounts
  compose the same way: `parent.use([path,] ...routers)` joins the parent's
  prefixes with the path (each path of an array; a name bound to a string
  counts as a path). A mounted router is a name bound once to `express()`,
  `express.Router()` or an imported `Router()`, given directly, through
  `require(...)` or an import of a module's default (`module.exports = r`,
  `export default r`) or named (`exports.n = r`, `export const n = ...`)
  export. A router a function or getter builds and returns
  (`get router() { const router = express.Router(); ...; return router }`)
  is its own router, apart from those other functions of the file build
  under the same name; mounted as a member (`app.use("/_analytics",
  this.analytics.router)`), the SCIP index gives the getter or method the
  member names. A mount path may be a constant imported from another module.
  A path that is not literal is matched as if it added no segments,
  and the route records `base_unknown`; a segment written right after that
  unknown text (`webPath + "api"`, the base carrying its own trailing `/`)
  starts the route's path, as it does for a request. A destructured `require`
  (`const { Router } = require('express')`) binds each name to the module's
  export.
- **Requests.** Python `requests` and `httpx` module calls (`get`, ...,
  `request(method, url)`), the same calls on a client object (a
  `requests.Session`, `httpx.Client`/`AsyncClient` or `aiohttp.ClientSession`
  bound once to a name, named by an enclosing `with ... as`, or set once to
  `self.NAME` in the class), and Locust `self.client` calls in files importing
  `locust`. A literal `base_url` prefixes the path: httpx appends it to the
  base path and aiohttp joins it as a relative reference; an absolute URL, or
  a base that is not a literal, leaves the URL as written. JavaScript `fetch` (with `options.method`; options
  given as a name bound once to an object literal are read the same way,
  and options that are no object literal leave the method unknown),
  `axios`, `request` and `superagent` (`.get(url)`, `.del(url)` for DELETE,
  or `request({uri, method})`; an agent made by `superagent-promise` is
  superagent), and the same
  verb calls, `request({url, method})` or a call of the instance itself on an
  axios instance: a name bound once to `axios.create(config)`, `this.NAME`
  given that call as its one value in the class (a field initializer or a
  `this.NAME =` assignment), or a name imported from a repository module
  that exports one (`export default NAME`, `export const NAME =`, `export {
  NAME }` or `export default axios.create(...)`). The config's literal
  `baseURL` is joined to the request URL with one slash, unless the URL is
  absolute or protocol-relative, and a protocol-relative URL is read as
  http; a config that is not an object literal, or spreads one, gives an
  unknown base. PocketBase's JavaScript SDK (the `pocketbase` plugin, through `SCRIPT_CLIENT_METHODS`, for any client called as fetch is): `send(path, options)` where the
  SCIP index resolves the called name to the SDK's `Client#send()`, with
  `options.method` (GET without one), as fetch's options are read; on an
  untuned PocketBase application (beszel) 23 such calls reach their routes
  (none before). Angular `HttpClient` and `httpResource` (below); Go `http.Get`,
  `http.Head`, `http.Post`, `http.PostForm` and `http.NewRequest[WithContext]`.
- **Computed methods.** A method chosen by a value
  (`axios[method](url)`, `api[verb.toLowerCase()](url)`,
  `app[verb](path, handler)`) on one of the clients above, an Express app or
  router, or a router whose named calls in the same file the index resolves
  to a router library (`v1.get(...)` beside `v1[method](...)` on Hono) is a
  request or route for each HTTP method the value folds to: a literal, a
  conditional, a loop's element (`for (const verb of ["get", "delete"])`),
  or, for a request, each call of the function whose parameter it is
  (`useRequest({ url, method: "post" })`, including a module's default
  export imported under any name). Case conversions (`toLowerCase()`,
  Python `lower()`, Go `strings.ToLower` as written, not under an import
  alias) keep the known text. A name of no
  HTTP method (`axios["all"]`) is no request; a route whose method is not
  known (one per entry of a list built at run time) is unread (`method`),
  as is one on a receiver typed as more than one router library (`router`).
  A router held in an instance field (`this.app[verb](path, handler)`) is
  typed by the router constructor its class assigns to the field. Where the
  method and path are parameters of the method around the call (a router
  class of the code), they are folded together through each call of it, so
  every caller gives one route; a call whose method a value chooses on an
  instance of such a class (`this.router[verb](...)`) counts as a call of
  the class method the value folds to, the instance's class resolved by the
  index through the field's declared type or constructed value. A router
  field the file mounts under another router (`parent.app.route(child.base,
  child.app)`) is served under each instance's mount path, which is not
  read: its routes' base is unknown.
- **URL values.** String literals, `+`, template strings and f-strings,
  `str.format`, `%` and `fmt.Sprintf` (each field is unknown text), and names
  bound once in their function, else at module level, before the use (Python
  assignments, `const`/`let`/`var`, Go `var`/`const`/`:=`). A name bound more
  than once, assigned in another function, or declared `global` and assigned
  there is unknown text. A conditional (`c ? a : b`, `a if c else b`) whose
  two branches fold to the same text has that text, whatever the condition;
  otherwise it is unknown text. JavaScript and TypeScript also read
  `this.NAME` and constants shared between modules (below), `replace` and
  `replaceAll` (Python `str.replace`) with two strings on known text (or,
  in JavaScript, a regex literal Python's `re` reads the same way: first
  match, every match with `g`, no `$` patterns in the replacement),
  `Object.keys` of an object literal (computed keys included when they
  fold), and a parameter reassigned only under a guard the call's argument
  settles (`if (x === undefined) x = ...`, `if (!Array.isArray(x)) x =
  [x]`).
- **Unknown bases.** A URL that starts with unknown text keeps the path after
  it when the path follows directly (`base + "/orders"`), after a port
  (`host + ":" + port + "/orders"`, `host + ":8080/orders"`) or after the rest
  of an authority (`scheme + "://" + host + "/orders"`). Any other text after
  the unknown base (`prefix + "orders/" + id`) may continue a path the base
  started, so the request is unresolved with reason `base_not_separated`.
  dapr-quickstarts `service_invocation`: the Go and JavaScript checkouts post
  to `daprHost + ":" + daprHttpPort + "/orders"`; they now match the five
  `/orders` routes as the Python checkout already did, which is ambiguous
  because each language's order processor serves `/orders`.

#### Angular HttpClient

Angular services call `HttpClient` through a field, and keep the API root in
a constant another module exports (`deepthought.analysis.tools.service_contracts.routes.web`,
`script_constants`, `folding`):

- **Clients.** `get`, `post`, `put`, `delete`, `patch`, `head`, `options`
  and `request(method, url)` on an `HttpClient`: `this.NAME` where NAME is a
  field set to `inject(HttpClient)` or typed `HttpClient` without a value, or
  a constructor parameter property typed `HttpClient`, or a name bound once
  to `inject(HttpClient)`. `HttpClient` and `httpResource` must be imported
  from `@angular/common/http` and `inject` from `@angular/core`.
  `httpResource(fn)` (and `.text`, `.blob`, `.arrayBuffer`) is a request for
  each value `fn` returns: a URL, or a request object's `url` and `method`
  (GET by default); `undefined` is skipped. Relative URLs are read against
  the site root, as for AngularJS. `request(HttpRequest)` is not read.
- **`this.NAME`.** The initializer of the instance field NAME of the
  enclosing class, or of a base class declared in the same file. It is
  unknown text when any code of the file assigns `this.NAME`, when a
  constructor parameter property is named NAME, when a class of the file
  that extends the enclosing class declares NAME again, or inside a
  `function` or a static member (where `this` is something else). A
  subclass in another file is not seen.
- **`this.name(args)`.** An instance method (or a field holding an arrow
  function) of the enclosing class or a same-file base, whose body returns
  one expression on every path (an expression body, or a last `return`
  that is the body's only one): that expression, with the call's arguments
  for the method's parameters, up to eight calls deep. It is unknown text
  under the same conditions as `this.NAME`, or when a same-file subclass
  declares the method again. Focalboard's client reads five more request
  URLs this way (`this.teamPath() + '/boards'` is
  `/api/v2/teams/{?}/boards`); umami, documenso, owncast, outline and
  immich read the same requests as before.
- **`self.name(args)` (Python).** A method the enclosing class defines
  once, undecorated, whose body's last statement is its only `return`:
  that expression, with the call's arguments (positional after `self`, or
  by keyword) for its parameters and their defaults for the rest. It is
  unknown text when another class of the file defines a method of that
  name (an override) or code assigns `<x>.name`. A topic helper
  (`def topic(self, suffix): return f"fleet/v2/{self.serial}/{suffix}"`)
  gives the family `fleet/v2/+/order` at `publish(self.topic("order"))`:
  an MQTT topic whose unknown parts are whole levels is that family, unless
  its first level is unknown (a variable root may span several levels).
- **Constants across modules.** The TypeScript compiler resolves them
  (`deepthought.analysis.adapters.languages.typescript.facts`, `src/deepthought/analysis/adapters/languages/typescript/native/tsfacts/main.js`). The engine
  builds one program per `tsconfig.json`/`jsconfig.json` (the compiler parses
  `extends`, `paths`, `baseUrl`, `include` and `exclude`) and one inferred
  program (`allowJs`) for the other files. A config's project `references`
  are programs too: a solution-style `tsconfig.json` (`"files": []` and
  references, as Nx, Angular CLI and Vite write) holds no file itself, and
  its `tsconfig.app.json` holds the paths imports resolve through. Before,
  such files fell to the inferred program without those paths (ghostfolio:
  `@ghostfolio/common/config` unresolved, its queue names unread). The
  programs read the workspace with its declared packages installed: the
  graph import hands service-contracts the directory the SCIP step installed
  them into (`dependencies.prepare_once`, one install per run), so a type
  the compiler infers through a library (an awaited client call, a
  schema library's inferred type) resolves instead of being `any`
  (karakeep: unresolved reply types 51 -> 0). Without that directory the
  repository is read as it is. It asks
  the checker what each
  name or member access refers to, through imports, re-exports, aliases,
  namespace imports and path aliases. Its value is the constant of a string
  enum member, the initializer of a `const` (a string, a template or a `+`
  join, each part followed the same way), a property of an object literal
  that initializes a `const` (`as const` or not), or the single string
  literal type the checker gives it. A name two `export *` give is
  ambiguous (the compiler's TS2308) and has no value. `let` and `var` take
  none. A call without arguments of a function without parameters (a
  declaration, or a `const` arrow or function expression) whose body is
  one returned expression has that expression's value (a config getter,
  `apiBase()`). The folders of JavaScript/TypeScript files take the compiler's
  value before anything else. Node.js and the compiler are required:
  `typescript` (pinned, `ts_facts.TYPESCRIPT_VERSION`) is installed with npm
  into the cache directory on first use, or read from
  `DEEPTHOUGHT_TYPESCRIPT`, and without them the analysis raises
  `TypeScriptMissing`. Imports used to find `axios.create` instances are
  resolved by the compiler too. No lib or `@types` package is loaded, and
  nothing is emitted or type-checked in full.
- **Build-time globals.** An ambient `declare const NAME` without a value
  (`SERVER_API_URL`) takes the value the Angular CLI `define` option gives
  it in `angular.json` (the project's `build` target, options and every
  configuration), for files under the project's `sourceRoot` (else `root`).
  Only a string literal is read; a name defined differently in two
  configurations is unknown text. A name a file imports is not a global.

On jhipster/jhipster-sample-app (commit `6b000b5`) and
jhipster-sample-app-websocket (`410a632`), whose URLs are
`` `${serverApiUrl}api/...` `` with `serverApiUrl = SERVER_API_URL` exported
through a barrel and `SERVER_API_URL` defined as `''`, all 52 and 35
HttpClient and httpResource call sites are read. 42 and 23 link, every one
to the controller method with the same method and path. The rest stay
unresolved, correctly: Spring Boot Actuator `/management/*` endpoints and
Spring Security's login and logout filters have no controller, and two
clients have no server route (`PATCH /api/admin/users/{login}`, where the
server has only PUT, and `GET /api/users/{id}`, where it has only
`GET /api/users`). On darbyluv2code/fullstack-angular-and-springboot
(`e8832ee`, the auth0 order-history step), which injects `HttpClient` in the
constructor and keeps absolute URLs in fields, all 9 call sites are read;
the one `@RestController` route links, 7 Spring Data REST requests stay
unresolved because repository endpoints are not read, and one URL is a
method parameter. An `httpResource` request is placed on the
`httpResource` call. On the labelled contracts-jhipster-sample-app-websocket
corpus this scores http call sites 23 of 24 with no false positives (0
before); the miss is the SockJS handshake, whose URL goes through
`Location.prepareExternalUrl`. No edges changed
on the gated corpora.

These services have no `spring.application.name`, so their requests resolve
by path alone (`service-contracts.http-path`). A request path with no literal
text at all (`base + "/" + path`, or `"http://" + addr` with nothing after it)
is unresolved rather than matched against every route.

Each request is resolved by `deepthought.analysis.tools.service_contracts.resolve`:

| Rule | Evidence | Links |
|---|---|---|
| `service-contracts.spring-route-mapping` | pattern_matched | handler -> HANDLES -> HttpRoute |
| `service-contracts.flask-route`, `service-contracts.fastapi-route`, `service-contracts.express-route`, `service-contracts.go-handle-func` | pattern_matched | handler (or file) -> HANDLES -> HttpRoute |
| `service-contracts.http-service-path` | pattern_matched | the request names a service (a Feign client without `url`, or the URL's literal host) equal to exactly one service's `spring.application.name` or deployment name, or to a host name only that service's deployments answer to (see "Services named by their deployments"); only that service's routes are candidates |
| `service-contracts.locust-host-service-path`, `-path`, `-gateway` | pattern_matched | as the rule after `locust-host-`, for a Locust request written without a host that takes its deployments' `--host` (see below) |
| `service-contracts.http-path` | pattern_matched | the request names no known service; every route in the repository is a candidate, except that a request whose URL starts with unknown text (a base URL variable, sent to a host configured elsewhere) does not match the routes of its own project (the nearest directory above it with a build manifest: `package.json`, `composer.json`, `pom.xml`, `build.gradle(.kts)`, `go.mod`, `pyproject.toml`, `setup.py`, `requirements.txt`, `Cargo.toml`, `Gemfile` or a `.csproj`); a file with no manifest above it, or under a `go.mod` that holds more than one `package main` directory, has no known project and excludes nothing. The project roots a Nest CLI workspace declares (`nest-cli.json` `projects.<name>.root`) are projects of their own as well, since its applications share one `package.json` but run as separate programs. A request whose literal host is a public DNS name (dotted, not an IP address, not cluster-internal such as `.svc`, `.local`, `.internal`) that no service or deployed host names goes to an outside API (`api.linkedin.com`): it is unresolved with reason `external_host` and matches no route |
| `service-contracts.http-gateway` | pattern_matched | the request has no literal host and its path is forwarded by a gateway route; the route's target service (when known) narrows the candidates |
| `service-contracts.http-path-unknown-base` (`openapi-client-`, `openapi-feign-client-`, `locust-host-`, `oapi-codegen-client-` and `orval-client-` variants as above) | pattern_matched | no candidate fits the request's whole path, and the route is declared under a base written as text the source does not fix (a FastAPI prefix from settings, Go's `baseUrl + "/cart"`, an Express mount path in a variable), so its path is stored without that base. An ASP.NET route on a builder the reader could not follow (an `app` parameter) also has `base_unknown`, but that builder may add nothing, so it does not take part. The request's path fits the route once one or more leading literal segments, taken as that base, are skipped: the fewest skipped segments that fit any route win, the rest of the path must fix some text, and a route with no literal segment (`/{id}`) never takes part. A client calling `/api/v1/items/7` reaches FastAPI's `@router.get("/items/{id}")` under `settings.API_V1_STR`. Not for a request forwarded by a gateway, nor for one with a literal host, which names its server: only a relative path, or one under an unknown base of its own, takes part. Requests to routes of one mount are not yet required to skip the same text, so `/other-service/v1/items/3` reaches a route that `/api/v1/items/7` also reaches |

The URL's path is compared segment by segment with each candidate's
template, and the method must be accepted. A literal segment equal to a route
literal beats a route variable, unknown text fits a route variable better than
a route literal, `**` matches any rest, and an exact method beats a route that
accepts any method; ranks are compared from the left, as Spring orders its own
routes. Unknown text closing the path right after literal text
(`` `/api/events${buildQuery(params)}` ``, a query string built at run time)
may be empty, so `/api/events` + unknown text fits the route literal
`events` as well as equal text does. A single best route is linked by `REQUESTS` from the calling
declaration (the Feign method, or the declaration around a call) or the file;
a tie is ambiguous and a request with no route is unresolved. Neither gets an
edge: File nodes list them in `ambiguous_http_requests` and
`unresolved_http_requests`, and tool metadata counts resolutions and the
mappings that could not be read. A URL that begins with unknown text (a base
URL variable) is assumed to add no path segments; gateways, path rewriting and
routes registered in code are not followed.

Handlers and callers carry the tree-sitter declaration identities, so in one
revision with tree-sitter output the routes join the code graph; run alone,
the tool emits just the declarations and files its edges need.

#### Services named by their deployments

Routes whose language names no service (everything but Spring modules with
a `spring.application.name`) take the name of the deployments that run
their file (`service_contracts.deployed`), when those share one:

Deployment descriptions are rendered by the tools that define them
(`deepthought.analysis.tools.components.deploy_facts`, a Go helper built from pinned releases):
Compose projects by compose-go, the loader of `docker compose` (the default
file and override file compose-go discovers in a directory are one project,
every other Compose file is its own, as `docker compose -f FILE` reads it;
`extends`, `include`, profiles and
`${VARIABLE}` interpolation from the project's `.env`; the process
environment is never read and an unset variable is unknown text), Helm
charts by Helm's client-only install dry run (`helm template`: default
values, release `release-name`; `file://` dependencies inside the
repository and dependencies from chart repositories are added as `helm
dependency build` adds them, see "Environment variables deployments set")
and kustomizations by krusty (`kustomize
build`: no plugins, loading restricted to the kustomization's tree; a
`Component` only through the kustomizations using it). Manifests a
kustomization reads, and every file of a chart, are read only through the
rendering; a plain manifest next to a kustomization that does not list it
is read on its own. The Go toolchain is required: without it
`DeployToolsMissing` is raised. Descriptions a tool cannot render (a chart
whose dependencies cannot be fetched, an invalid Compose file) place nothing.

- A Compose service whose `build` context is the file's directory or an
  ancestor of it (the nearest one any deployment builds) is named after
  itself and answers to that name. When its Dockerfile publishes one .NET
  project, it runs that project's directory instead of the whole context,
  as Visual Studio's Dockerfiles build from the solution root. The
  Dockerfile is followed stage by stage: `WORKDIR` (a stage `FROM` an
  earlier stage keeps its directory and files), `COPY S D`/`ADD S D` of one
  context directory S (`.` for the whole context; not `--from`), and each
  `RUN dotnet publish [path/X.csproj]` (the project in the working directory
  when none is named), mapped back to the repository through those copies.
  Every publish must name the same directory, and it must hold a `.csproj`.
- A Kubernetes container whose image (without tag or digest) a Skaffold
  `build.artifacts` entry builds from exactly one context is named after
  its workload (`Deployment/frontend` gives `frontend`) and answers to the
  names of the Services in the same manifest directory and namespace whose
  selector its pod template labels match (`frontend`, `frontend-external`).
  Workloads of rendered charts and kustomizations count like plain
  manifests, under the Chart.yaml or kustomization file; images
  that no Skaffold artifact builds (a registry path in a release manifest)
  place nothing.
- A .NET Aspire AppHost (a C# file calling
  `DistributedApplication.CreateBuilder`) names the projects it adds:
  `AddProject<Projects.X>("name")` runs the one `.csproj` whose file name,
  with characters other than letters, digits and `_` replaced by `_`, is
  `X`; `AddProject("name", "path")` and `AddDotnetProject("name", "path")`
  run the project at `path` (directory or `.csproj`, relative to the
  AppHost's directory). Each answers to its name (`catalog-api`). Project
  paths that are not literals, and the environment the AppHost sets, are
  not read.

A host name that deployments of two different services answer to names
neither. A request whose literal host is one of these names has only that
service's routes as candidates (`http-service-path`).

**Locust's `--host`.** A Locust request written without a host (`self.client
.get("/cart")`) takes the URL that `--host` (or `-H`) gives on the `locust`
command line of the deployments running its file: a Kubernetes container's
`command` and `args`, else the `ENTRYPOINT` and `CMD` of the Dockerfile in
its build context (`args` replace `CMD`). `${VAR}` and `$VAR` take the
literal value the deployment sets (container `env` `value`, Compose
`environment`); an unset or non-literal variable gives no host. All the
deployments must give the same host, which the link records as `host_from`
(the deployments' labels) under the `locust-host-*` rules. Shell scripts the
command runs, `host` attributes of the user class and `LOCUST_HOST` are not
read.

Online Boutique: `kubernetes-manifests/loadgenerator.yaml` sets
`FRONTEND_ADDR=frontend:80`, and `src/loadgenerator/Dockerfile` runs
`locust --host="http://${FRONTEND_ADDR}"`, so its `GET /`, which the
cartservice's `MapGet("/")` made ambiguous, links to the frontend again: 9
of 9 labelled HTTP call sites. The edge diff against `main` over
robot-shop, train-ticket, the C# repositories and 16 other validation
repositories changes only these 9 Locust links (from `http-path` to
`locust-host-service-path`).

#### Apache HttpClient and fields set by constructors

Java code that builds a request with Apache HttpClient (`new HttpGet(url)`,
`new HttpPost(url)`, ... from `org.apache.http.client.methods` or the 5.x
`org.apache.hc.client5.http.classic.methods`) is a request with that
method, placed on the `new` (`service_contracts.spring`). The URL is folded
as for RestTemplate, and one more kind of name is folded for every Java
client: a String field with no initializer and no annotation that only
constructors assign, each time from one of their parameters
(`this.baseUrl = baseUrl;`). Its values are that argument of every `new` of
the class in the repository with as many arguments, folded in the file that
writes it (`java_constructions`). With none, or when one `new` passes wholly unknown text, or when another assignment (a literal in a second constructor, a setter) sets the field, it is unknown: the request is unresolved rather than linked through the values the other constructions give. robot-shop's
shipping service builds `new CartHelper(CART_URL)` with
`String.format("http://%s/shipping/", ...)`, so `new HttpPost(baseUrl + id)`
is `POST http://{?}/shipping/{?}` and meets the cart service's route.

### PHP: Symfony routes and curl

PHP files are read for routes and requests (`service_contracts.php`):

- **Routes.** A method carries a `@Route` annotation in its docblock or a
  `#[Route]` attribute, where `Route` is imported from
  `Symfony\Component\Routing\Annotation` or `...\Attribute`. The path is
  the first argument or `path`, joined with the class's own `Route`; the
  methods are `methods` (any method without it). A path that is not a
  literal is unread. Routes in YAML, XML or PHP config files, and a
  kernel-level prefix, are not read (rule `service-contracts.symfony-route`).
- **Laravel and Lumen routes** (`service_contracts.laravel`, rule
  `service-contracts.laravel-route`), in projects whose nearest
  composer.json requires `laravel/framework` or `laravel/lumen-framework`.
  Calls on the `Route` facade (imported from `Illuminate\Support\Facades`,
  or unqualified in a Laravel project) or, in Lumen, on `$router`: `get`,
  `post`, `put`, `patch`, `delete`, `options`, `any`, `match`, `view` and
  `redirect` with a literal path, and the actions of `resource` /
  `apiResource` (and the array forms), with `only`/`except` and dotted
  nested names (parameters are `{var}`). Groups nest: `prefix(...)`,
  `group(['prefix' => ...], fn)`, `controller(C::class)` and `namespace`.
  A route file's own prefix and controller namespace come from the code
  that loads it: `Route::prefix('api')->namespace(...)->group(base_path(...))`
  (a `$this->namespace` property default is read), `withRouting(api: ...,
  apiPrefix: ...)` (`api` by default), a Lumen `$app->router->group([...],
  function () { require ...; })`, or `loadRoutesFrom`. A file no loader
  names has no prefix. The handler is the controller method an action
  names (`[C::class, 'm']`, `'C@m'`, invokable `C::class`, a name in a
  `controller` group, `['uses' => ...]`), found in the same composer
  project by its qualified name or else its unique short name; closures,
  views and redirects hang off the route file. `{id?}` is `{id}`. A path
  that is not literal is unread.
- **Requests.** `curl_init($url)` is a request placed on that call. The URL
  is folded in its function: literals, `"...$x..."` and `"...{$x}..."`
  (each variable folded as below; other interpolations are unknown text),
  `.`, `sprintf` with `%s`/`%d`, and a local variable assigned once before
  the use; properties are unknown. The method is GET, or what
  `curl_setopt`/`curl_setopt_array` in the same function sets on the handle
  with a literal `CURLOPT_CUSTOMREQUEST` (POST for `CURLOPT_POST`); any
  other value makes it unknown. A handle whose URL is set with
  `CURLOPT_URL` is not read yet.
- **Guzzle and Laravel HTTP client requests** (clients `guzzle`,
  `laravel-http`). Guzzle: `get`, `post`, `put`, `patch`, `delete`, `head`,
  `options` (and their `...Async` forms) and `request($method, $url)` on a
  `GuzzleHttp\Client`, where the receiver is a local variable assigned
  once in its function to `new Client([...])`, a `$this->x` property
  assigned once in its class to one, or a parameter, property or promoted
  constructor parameter typed `Client` or `ClientInterface`. A literal
  `base_uri` is resolved as Guzzle does (RFC 3986: a rooted path replaces
  the base path, a relative one joins the base's directory); an absolute
  URL is kept. A base that is not literal is taken to start with its
  origin and to add no path of its own: a rooted path follows the unknown
  origin (`{?}/books`), a relative one the base's literal directory
  (`'%env(URL)%/api/'` and `books` give `{?}/api/books`), and a relative
  one against a base with no literal directory stays glued to the unknown
  text, so it is not matched. Laravel:
  `Http::get(...)`, ... and `Http::send($method, $url)`, also at the end of
  a chain (`Http::withToken(...)->get(...)`), on the facade imported from
  `Illuminate\Support\Facades\Http` or unqualified in a Laravel project;
  a literal `baseUrl(...)` in the chain is prepended (one that is not
  literal gives unknown text, as for Guzzle). A method that is not
  a literal is unknown; a dynamic method name (`->$method(...)`) is read
  when it folds to one of the verbs, else the call is not read.
- **Symfony HttpClient requests** (client `symfony-http`).
  `request($method, $url)`, its only request method, on a client that is a
  parameter, property or promoted constructor parameter typed
  `Symfony\Contracts\HttpClient\HttpClientInterface`, or a local variable
  or `$this->x` property assigned once to `HttpClient::create([...])` or
  `HttpClient::createForBaseUri($base)`. A literal base (`base_uri`, or the
  `createForBaseUri` argument) is resolved as for Guzzle (RFC 3986). A
  scoped client declared under `framework.http_client.scoped_clients` in the
  composer project's `config/packages/*.yaml` is autowired by argument name,
  as Symfony parses it (`orders.client` is `$ordersClient`, and so is
  `$orders_client`), so an injected parameter or promoted property with that
  name takes the client's `base_uri` when it is literal; a parameter or
  `%env(...)%` in the base is unknown text, resolved as for Guzzle. A parameter attribute
  `#[Autowire(service: 'id')]`, `#[Autowire('@id')]` or `#[Target('id')]`
  names the client instead (any other `#[Autowire]` gives no base);
  `services.yaml` bindings are not read. For Guzzle and Symfony clients
  alike, a `$this->x` property assigned once from a typed parameter is that
  parameter's client.
- **Values passed to a wrapper method.** Gateways often send every request
  through one method that takes the method and URL as parameters
  (`performRequest($method, $requestUrl)`, often in a trait), so they are
  fixed only where it is called. When a Guzzle, Symfony or Laravel client
  site's method or URL changes with the parameters of the method or
  function around it, which nothing there assigns again, the site takes,
  instead, each value a call of it passes, folded in the calling file. Calls
  are `$this->m(...)` in a class that declares `m` or uses a trait that
  does, and `$this->p->m(...)` where `p` is a property typed with a class
  (a typed property, a promoted constructor parameter, or a property
  assigned once from a typed parameter) that declares `m` or uses a trait
  that does. A class or trait name declared more than once in the
  repository is not followed. Arguments bind by position, named arguments
  by name, a left-out argument takes the parameter's default, and
  arguments from a spread on are unknown. One request is added per
  distinct method and URL, with `argument_from` listing the calls
  (`file:line`) that pass it. Parent classes, static calls and a value
  passed through two wrappers are not followed.

robot-shop `55292e2` ratings (Symfony 4 with annotations): both routes,
`PUT /api/rate/{sku}/{score}` and `GET /api/fetch/{sku}`, are found, so the
web front end and load generator reach ratings through the nginx
`/api/ratings/` location. Its curl call to `sprintf('%s/product/%s', ...)`
meets the catalogue's `GET /product/:sku`. With the Java change above, the
corpus scores 42 of 42 labelled call sites and 17 of 17 service pairs, none
wrong (37 and 14 before).

### ASP.NET Core routes

C# files are read for routes (`service_contracts.aspnet`):

- **Controllers** (rule `service-contracts.aspnet-controller-route`). A
  class counts when it carries `[ApiController]`, derives from
  `Controller`, `ControllerBase` or an Ardalis.ApiEndpoints base
  (`EndpointBaseAsync...`), or is named `...Controller`; `[NonController]`
  excludes it. An action is a method with `[HttpGet]`, `[HttpPost]`, ...
  (optionally with a template) or `[Route]`. Its template is joined with
  each of the class's `[Route]` templates unless it starts with `/` or
  `~/`. `[controller]` is the class name without `Controller`, `[action]`
  the method name without an `Async` suffix, `[area]` the class's `[Area]`.
  An action with no template on either level is conventionally routed
  (`MapControllerRoute`) and not read.
- **Minimal APIs** (rule `service-contracts.aspnet-minimal-api-route`).
  `MapGet/MapPost/MapPut/MapDelete/MapPatch(template, ...)` and
  `MapMethods(template, new[] { "GET", ... }, ...)` with a literal
  template; the methods of `MapMethods` are string literals or
  `HttpMethods.X` constants, anything else leaves it unread
  (`methods_not_literal`). `MapGroup(prefix)` in the receiver chain, or a local bound
  once to one, adds its prefix; builder calls such as `WithTags` or
  `NewVersionedApi` pass through. A receiver that is a `RouteGroupBuilder`
  or `IEndpointRouteBuilder` parameter gets an unknown base, joined with
  any known group prefixes after it. A template that is not a literal is
  unread (`path_not_literal`).

Constraints and defaults (`{id:int}`, `{id?}`, `{*rest}`) are read as plain
parameters. As in ASP.NET Core, a request meets these routes' literal
segments without regard to case (`/api/Orders` meets `[controller]` read as
`orders`); routes of other frameworks stay case-sensitive.

Checked by hand against a lexical count of route attributes and `Map*`
calls: eShopOnWeb `4da8212` 33 of 33 (26 attribute routes, 7 minimal API),
dotnet/eShop `669682e` 31 of 31 with the group prefixes it builds
(`/api/catalog/items`, `/api/orders/cancel`), grpc-dotnet `7c1a477` 5 of 5.
CleanArchitecture `f7f9771` maps its endpoints by reflection through its own
`MapGet(handler, template)` overloads; all 15 are unread rather than
guessed.

online-boutique's cartservice maps `GET /` to a notice that it only speaks
gRPC. The load generator's `l.client.get("/")` written without a host meets
both that route and the frontend's `GET /`; the host its deployment gives
it picks the frontend (see "Services named by their deployments").

### C# HttpClient requests

C# files are read for `HttpClient` and Refit requests
(`service_contracts.csharp_http`, client `dotnet-httpclient`):

- **Clients.** A call on a value of type `HttpClient`: a parameter (primary
  constructor parameters included), field, property or local declared with
  that type, or `new HttpClient(...)`, looked up in the innermost enclosing
  member, function or type that declares the name. `GetAsync`,
  `GetStringAsync`, `GetFromJsonAsync`, `PostAsync`, `PostAsJsonAsync`,
  `PutAsync`, `PatchAsync`, `DeleteAsync` and their JSON variants fix the
  method; `SendAsync` takes it from `new HttpRequestMessage(HttpMethod.X,
  url)`, in place or through a local bound once to one.
- **URLs.** Folded from string literals, interpolated strings, `+`,
  `new Uri(...)`, locals assigned once, fields of the class that nothing
  assigns but their initializer, `TrimEnd`/`TrimStart`/`Trim` with
  character literals, and calls of a method of the file (the only one of
  its name) that returns one expression, with its parameters bound to the
  call's arguments. Anything else is unknown text.
- **Typed clients.** `AddHttpClient<T>(o => o.BaseAddress = new("..."))`
  (or `new Uri(...)`, or `AddHttpClient<I, T>`) anywhere in the repository
  gives class `T` a base address. `T` is the one class of that name whose
  namespace is in scope at the registration (enclosing namespaces, `using`
  directives, and the `global using`s of the registering file's project,
  the nearest `.csproj` directory). The base applies to the `HttpClient`
  fields, properties and constructor parameters of `T`, not to locals. A
  relative URL is resolved against it as a URI (`https+http://` service
  discovery addresses count as `http://`). A class registered with a base
  that is not literal, or with different bases, has none, and its relative
  URLs are paths under an unknown base. A `BaseAddress` set in a
  `.ConfigureHttpClient(...)` chained on the registration counts too.
- **Refit** (client `refit`). Each method of an interface carrying
  `[Get("/path")]`, `[Post(...)]`, `[Put]`, `[Delete]`, `[Patch]`, `[Head]`
  or `[Options]` from the `Refit` namespace (`using Refit;`, a
  `global using` of the project, or `Refit.Get`) is a request, placed on
  the attribute and sent from the method. `AddRefitClient<I>()` with a
  `BaseAddress` (as for typed clients) or `RestService.For<I>("url")` gives
  interface `I` a base. Refit appends the path to the base, base path
  included; with no literal base the path is read as written. A path that
  is not a string literal is unknown text.

Requests are resolved like any other (`http-service-path`, `http-path`,
`http-gateway`). Wrappers that take the URL as a parameter of a public
method (eShopOnWeb's `HttpService`), `IHttpClientFactory.CreateClient`
results assigned to `var`, and API version query parameters are not
read.

dotnet/eShop `669682e`: the WebApp's `CatalogService` and
`OrderingService` (bases `https+http://catalog-api` and
`https+http://ordering-api`, registered in another project) and the
WebhookClient's `WebhooksClient` give 10 of 11 labelled call sites and 3 of
3 service pairs of `contracts-eshop-http`, none wrong. The miss is
`GET /api/catalog/items?...`, which both API versions of Catalog.API serve
at the same path; the version is chosen by a query parameter the client
adds through a message handler, so it stays ambiguous.

### NestJS controllers

In TypeScript files that import from `@nestjs/common`, a class decorated
`@Controller(path)` (a string, an array of strings, `{ path }`, or nothing)
declares a route for each method decorator `@Get`, `@Post`, `@Put`,
`@Delete`, `@Patch`, `@Options`, `@Head` or `@All` imported from that
package, under each controller path and method path. `:id` is a variable
and a final `*name` segment matches the rest. The handler is the method.
The application's global prefix comes from `setGlobalPrefix("literal")` in
a TypeScript file of the same Node package (nearest `package.json`), and
applies to every route of that package. The routes its `exclude` option
names keep no prefix; an entry is a path-to-regexp pattern as Nest matches
it, so `:id` stands for one segment and a wildcard (`*`, `*path`,
`{*path}`, `(.*)`, or `{/*path}` after a segment) for the rest of the path
(`internal/{*path}` leaves `/internal/orders/{var}` unprefixed). The rule
is `service-contracts.nestjs-route` (pattern_matched).

Versions are read when the package calls `enableVersioning` with a literal
options object: `type: VersioningType.URI`, `HEADER`, `MEDIA_TYPE` or
`CUSTOM`, an optional string `prefix` (`v` by default, none for `false`)
and an optional `defaultVersion` (a string, an array of strings or
`VERSION_NEUTRAL`). A route's versions are its method's `@Version(...)`,
else its controller's `version` option, else the default version. With URI
versioning each version adds a `{prefix}{version}` segment after the global
prefix, one route per version, and `VERSION_NEUTRAL` (or no version at all)
adds none. The other types select a version from the request's headers, so
they leave the path alone.

`RouterModule.register([...])` with a literal array of `{ path, module,
children }` entries gives each module class its path, children joined to
their parent's. A controller takes the path of the `@Module({ controllers:
[...] })` classes of its package that list it: the registered module's
path before the controller path (after the global prefix and version), or
none for a module the routes do not name.

Counted as unread instead of guessed, by reason:
- `version`: a controller or method whose version is not a literal (string,
  array of strings or `VERSION_NEUTRAL`), or that has a version in a
  package that does not enable versioning with literal options;
- `versioning`: every route of a package whose `enableVersioning` options
  are not a literal object of the form above, and `versioning_ambiguous`
  when the package enables versioning in two different ways;
- `router_module`: every route of a package whose `RouterModule` routes are
  not a literal array of literal paths and module classes, or that
  registers a module whose controllers are not a literal list; and a
  controller listed by modules with different paths;
- `router_module_ambiguous`: every route of a package that registers one
  module at two paths;
- `global_prefix_options`, `global_prefix_not_literal` and
  `global_prefix_ambiguous`: every route of a package whose global prefix
  is given more than an options object, is not a literal, or is set to two
  different values. A prefix with options applies to every route but the
  paths its `exclude` lists (paths, or `{path, method}` objects), which
  are served without it; exclusions that are not literal (a constant of
  another module) leave every route prefixed.

On the 39 samples of the NestJS repository (commit `fed38a71`), 81 routes
are read from 81 route decorators. The samples' own end-to-end tests make
83 requests with a literal path, leaving out GraphQL and Swagger JSON. 81
of them match a route of the same sample. The other two are not controller
routes: the Swagger UI page, and a test that expects 404 for `GET` on a
`POST` route.

### WebSocket endpoints

A WebSocket connection opens with an HTTP GET handshake. Each endpoint is
read as the `HttpRoute` of that handshake (`methods` GET), so clients are
linked by the usual HTTP resolution:

- **Spring.** In a method with a `StompEndpointRegistry` or
  `WebSocketHandlerRegistry` parameter (from
  `org.springframework.web.socket.config.annotation`), each literal path
  given to `addEndpoint(...)` or to `addHandler(handler, ...)` on that
  parameter is a route under the servlet context path, handled by the method
  (framework `spring-websocket`, rule `service-contracts.spring-websocket-endpoint`).
  SockJS fallback paths below the endpoint are not listed.
- **Jakarta / javax.** A class with `@ServerEndpoint` from
  `jakarta.websocket.server` or `javax.websocket.server` and a literal path is
  a route handled by the class (framework `jakarta-websocket`, rule
  `service-contracts.jakarta-websocket-endpoint`). Only a Spring module's
  context path is joined.
- **Clients.** In JavaScript and TypeScript, `new WebSocket(url)` and
  `new SockJS(url)` (or `SockJS(url)`, which SockJS accepts) are GET
  requests (client `websocket` or `sockjs`). The
  constructor is the browser's global when the file does not import it.
  Under any local name, it may also come from `ws`, `isomorphic-ws` or
  `sockjs-client`; a constructor imported from another module is not read.
  STOMP clients name their handshake in their options: `brokerURL` given
  to a `@stomp/stompjs` `Client` or `@stomp/rx-stomp` `RxStomp`
  constructor or `configure` call is a `websocket` request, and `host`
  given to an ng2-stomp-service `configure` call is a `sockjs` request (the
  library opens `new SockJS(host)`). The client is recognised as for STOMP
  destinations below.
  `ws://` and `wss://` URLs are read like `http://` ones. A relative URL is
  read against the site root.
- **Server-sent events.** `new EventSource(url)` (the browser's global, or
  from `eventsource` or `event-source-polyfill`) is a GET request of its
  URL (client `eventsource`), and `fetchEventSource(url, init)` from
  `@microsoft/fetch-event-source` a fetch whose `init` may set the method.
  Untuned: libratory links its 3 `EventSource` streams to the server's
  routes.

A path that is not literal is `route:path_not_literal`. Scripts inside HTML
pages are not parsed, so clients written there are not found; the script
blocks of `.vue` and `.svelte` components are read (Vue single-file
components and Svelte components, above).

Results on 15 repositories (13 cloned for this slice, plus the
apssouza22/java-microservice corpus):

| Repository | Server endpoints | Clients in parsed JS/TS | Outcome |
|---|---|---|---|
| mark-dev/chessfactory `b54acdb` | 1 (`/wchess`) | 1 literal | Linked to the endpoint |
| camunda-community-hub/zeebe-simple-monitor `0f80785`, zeebe-simple-tasklist `e24fddb` | 1 each | 1 each, `base_path + 'notifications'` | Unresolved: the base comes from the page template |
| manusa/yakd `203f051` | 1 (`/api/v1/pods/{namespace}/{name}/exec/{container}`) | 1, `${getWsUrl()}/pods/...` | Unresolved: the unknown base holds `/api/v1` |
| CodeDefenders `135180c`, m-reza-rahman/jakartaee-javascript `9ae218e` | 1 each | 1 each, URL from a field or constant built at run time | Unresolved |
| ocinpp/springboot-sockjs-stomp-vue-sample, ygunayer/realtime-messaging, ben-rampel/Poker, leansd/cotrip, LianTianNo1/wiki_vue3, zhaxal/java-chess (2), cryostatio/cryostat, apssouza22/java-microservice | 9 | Clients in HTML or `.vue`, or none | Endpoints found; the cotrip path comes from a constant |
| MicroIoT/iotplatform `8fa6874` | path from configuration | none | `path_not_literal` |

All 15 literal endpoints are found, and the one literal client URL is
linked to the right endpoint. No link is wrong. On the other corpora, the
only new edge is apssouza22's `/socket-todos` endpoint.

### GraphQL root fields

Each root field (`Query.x`, `Mutation.x`, `Subscription.x`) of a GraphQL
server is one `GraphqlField` node (labels `GraphqlField`, `Contract`;
`protocol` `graphql`), scoped to the Node package (the nearest
`package.json`) of the files that declare or resolve it, or, for a Python
server or a schema file outside any Node package, to its project (the
nearest directory with a build manifest) (`deepthought.analysis.tools.service_contracts.rpc.graphql`):

- Schema files (`*.graphql`, `*.gql`) declare the fields of `type Query`,
  `type Mutation` and `type Subscription`, including `extend type` blocks.
  Descriptions, comments, arguments and directives are skipped. The node
  records them as `declared_in`.
- NestJS resolvers: a method of a class decorated `@Resolver` that carries
  `@Query`, `@Mutation` or `@Subscription`, all imported from
  `@nestjs/graphql`, resolves the field named by the decorator's literal
  name (`@Query('cats')`), the `name` of its options, or else the method
  name. It links to the field by `HANDLES` (rule
  `service-contracts.nestjs-graphql-resolver`, pattern_matched).
- Resolver maps, in the JavaScript and TypeScript files of a Node package
  whose `package.json` depends on a server that takes them (`@apollo/server`,
  `apollo-server*`, `@apollo/subgraph`, `graphql-tools`,
  `@graphql-tools/schema`, `graphql-yoga`, `mercurius`): each member with a
  literal name of an object literal under a `Query`, `Mutation` or
  `Subscription` key resolves that field (rule
  `service-contracts.graphql-resolver-map`, pattern_matched). The map stands
  alone or is the server's `resolvers` option; the same keys nested under
  any other key (Apollo Client's `typePolicies` and `cacheRedirects`) are not
  resolvers. A member that is a function declared in the file
  (`{Query: {me}}`, `{tick: {subscribe: fn}}`) anchors the edge to that
  function, anything else to the file. A field's options object is read the
  same way whether its `subscribe` (preferred) or `resolve` option is a
  pair, a method (`subscribe() {...}`) or a shorthand (`{me}`), and
  `withFilter(fn, ...)` anchors to its first argument when that is a
  function or a name of one. A shorthand member bound to an options object
  of the same file (`const tick = {subscribe: fn}`) is followed once. A
  function expression passed as an argument has no definition of its own,
  so its edge stays on the file.
- A root key bound to a name is followed: to an object literal of the same
  file (`const Query = {...}`), or to a relative module of the repository
  bound by `require` (whole, destructured or `.Name`) or `import` (default,
  named or namespace). The module's `module.exports`, `export default`,
  `exports.Name` or `export const Name` object literal lists the fields,
  and a namespace import takes its exported functions and constants.
- In those packages, GraphQL templates declare fields as schema files do:
  templates tagged `gql` or `graphql`, marked by a `/* GraphQL */` comment,
  or starting with `#graphql`. A substitution (`${fragment}`) is not read.
- Python servers (`deepthought.analysis.tools.service_contracts.rpc.python_graphql`).
  Strawberry and Graphene build the schema from classes, and the schema
  call says which class is which root: `strawberry.Schema(query=Query,
  mutation=Mutation)` (and Strawberry's federation `Schema`),
  `graphene.Schema(query=Query, ...)`. The fields of the root class and of
  every class it inherits from (`class Query(UsersQuery, PostsQuery)`) are
  root fields; a class named in another module is followed to its
  definition as the scip-python index resolves the name, a name bound to
  Strawberry's `merge_types(name, (A, B))` merges its classes, and bases
  given as `*list` are unread (`bases_not_read`). Strawberry: a method
  decorated `field`, `mutation`, `subscription` or `connection` of
  `strawberry` or another `strawberry*` package (`strawberry_django`), and
  an attribute assigned one of those calls or only annotated; the edge
  anchors to the method or the `resolver=` function. Graphene: an attribute
  assigned a call (`users = graphene.List(User)`, `create_user =
  CreateUser.Field()`), resolved by the `resolve_<name>` method of the class
  or a base, else the `resolver=` function, else the mutation class's
  `mutate`. Both libraries name a field by camel-casing its Python name
  (their `to_camel_case`: `all_users` is `allUsers`) unless the schema
  turns it off (`auto_camelcase=False`, `auto_camel_case=False`); a literal
  `name=` wins. Ariadne: `@query.field("name")` and `query.set_field("name",
  fn)` on a name bound once to `QueryType()`, `MutationType()`,
  `SubscriptionType()` or `ObjectType("Query")` (and the other roots); its
  `gql("...")` schema text declares fields. Rules
  `service-contracts.strawberry-resolver`, `graphene-resolver` and
  `ariadne-resolver` (pattern_matched). Untuned: dagster's
  `dagster-graphql` server (Graphene, with the scip-python index) resolves
  its 65 query, 41 mutation and 3 subscription fields, each anchored to its
  `resolve_*` method or its mutation class's `mutate`, and the 220 root
  fields its TypeScript UI (`js_modules/ui-core`, Apollo Client) selects now
  link to those resolvers; before, the only server they could reach was the
  UI's own copy of the schema, which resolves nothing.

Clients: in a Node package that depends on a GraphQL client
(`@apollo/client`, `apollo-client`, `apollo-boost`, `react-apollo`,
`@apollo/react-hooks`, `urql`, `@urql/core`, `graphql-request`,
`react-relay`, `relay-runtime`), the operations of its GraphQL templates
(as above) and of its `*.graphql`/`*.gql` files request the root fields
they select. An alias requests its field, and `__typename` and fields marked
`@client` (resolved by Apollo Client itself) are not requests. Each
requested field links by `REQUESTS` (rule
`service-contracts.graphql-client-operation`, pattern_matched; properties
`request`, `operation_name`, `line`, `column`) from the declaration that
holds the operation, or its file, to a field of the servers nearest the
client. Those are the server packages (packages that depend on a GraphQL
server library, or that resolve fields) whose common directory with the
client's package is deepest. A client in `start/client` thus belongs to
`start/server` and not to `final/server`, while a top-level `client/` sees
every server. Among them, the edge goes to the one that resolves the
field, or else to the one that declares it. A `.graphql` document with
requests gets a `File` node (language `graphql`) that the repository
`CONTAINS` (rule `service-contracts.repository-contains-graphql`).

Schemas and operations are parsed by graphql-core (`graphql-core`, a
required dependency), the reference GraphQL parser for Python, and by
nothing else: root fields are the fields of the parsed object type
definitions and extensions, and of the parsed operations' first selection
level, with the lines and columns of their names. Template substitutions
(`${...}`) are blanked before parsing. Without graphql-core the tool raises
`GraphqlCoreMissing` instead of reading GraphQL another way; a source
graphql-core rejects is unread. On the 32 GraphQL validation repositories
removing the tokenizer fallback changes no link; one deliberately invalid
gqlgen test schema is now counted as `graphql:schema_not_parsed`.

Counted as unread:
- `graphql:schema_not_parsed` and `graphql:operation_not_parsed`: a schema
  file or an operation document (a `.graphql` file or a `gql` template)
  that graphql-core does not parse;
- `graphql:schema_root_renamed`: a schema definition that names a root
  type other than `Query`, `Mutation` or `Subscription`;
- `graphql:field_not_literal`: a resolver name that is not literal;
- `graphql:resolver_map_not_literal`: a `Query` (or other root) key whose
  value is not an object literal (`{Query: queries}`);
- `graphql:resolver_spread`: a spread or other member of a resolver map
  whose fields are not listed in place (`{...more}`);
- `graphql:source_not_parsed`: a script of such a package, naming a root
  type, that the grammar could not fully parse (for example one with Flow
  annotations); service contracts skip such files;
- `graphql:resolution_unknown`: a declared field without a read resolver in
  a package that has any of the three above, where it may be resolved by
  code the tool does not read;
- `graphql:declared_not_resolved`: a declared field that no resolver
  handles, in a package whose resolver maps are all read;
- `graphql:resolved_not_declared`: a resolved field missing from a package
  that has schema files;
- `graphql:client_fragment_root`: a fragment spread or inline fragment among
  an operation's root fields;
- `graphql:client_field_unknown`: a requested field that none of the
  client's nearest servers resolves or declares (an outside API, or drift);
- `graphql:client_field_ambiguous`: a requested field that several of them
  resolve.

Field resolvers of object types, and fragments at the root of an
operation, are not read yet. Clients link by field name among their
nearest servers, not by the server URL they are configured with.

On the NestJS samples (commit `fed38a71`), 26 root fields are read in seven
GraphQL servers, 23 of them also declared in schema files. The two
code-first samples commit the `schema.gql` that Nest itself generates from
the decorators, and its fields are exactly the ones read from the
resolvers. In the schema-first samples, every declared field has a
resolver and every resolver has a declaration. The four root fields that
the samples' end-to-end tests query (other than introspection) are all
among them.

Resolver maps were checked on two Apollo servers, against the fields their
schemas declare and the resolver files read by hand:

- `apollographql/fullstack-tutorial` (commit `fca98de`): the server's six
  root fields are declared in a `gql` template and all six are resolved, by
  the right functions. The client package depends on `@apollo/client` only
  and adds nothing.
- `howtographql/graphql-js` (commit `e0a3a21`): the resolvers are CommonJS
  modules (`module.exports = { feed }`) joined in `src/index.js` as
  `{ Query, Mutation, Subscription }`. Of the 8 root fields in
  `src/schema.graphql`, the 7 with a resolver are read, each from its
  module, and `Query.info`, which has none, is the one
  `declared_not_resolved`.
- `withspectrum/spectrum` (commit `e8ebdcb`): 30 root fields are declared in
  `/* GraphQL */` templates, 26 of which have a resolver in the code (the
  other four are the `dummy` fields of the root types and a removed
  `invoice` query). 19 are read, each by its right resolver, and none is
  wrong. The seven missed are in three resolver files whose Flow type
  annotations the JavaScript grammar cannot parse; such files are left out
  of every contract. They count as `graphql:source_not_parsed`, so the 11
  declared fields without a read resolver are `graphql:resolution_unknown`
  rather than reported as unimplemented. Apollo Client's `cacheRedirects` in
  the shared client code is not read as a resolver map.

Clients were checked the same way. On `fullstack-tutorial` the two client
packages hold 10 operations. Two are `@client`-only and request nothing.
The other 8 are read. The 7 in the finished client each link to the server
field they name. The starter client's `GetLaunch` is
`graphql:client_field_unknown`: its nearest server, the starter's own, does
not declare `launch` yet. On `apollographql/spotify-showcase` (commit
`5a9afc5`) all 46 client root fields link to the right one of its two
subgraphs. On `spectrum` the
four client operations in files the grammar parses fully are read. Three
link to their mutations, and `subscribeWebPush` is
`graphql:client_field_unknown`: the server no longer declares it.

### Payload types

A route or message destination CARRIES the types its handler, or a producer, writes for
what goes over it, so a change to such a type reaches the contract and,
through it, the clients that must change with it (`get_impact` follows
CARRIES backwards):

| Edge | Rule | Evidence | What fires it |
| --- | --- | --- | --- |
| HttpRoute -[:CARRIES {direction: request}]-> Symbol | `service-contracts.nestjs-body-type` | resolved | the type written on a NestJS route handler's parameter decorated `@Body()` of `@nestjs/common`; for `@Body('key')` the edge's `body_key` is that property of the body |
| HttpRoute -[:CARRIES {direction: response}]-> Symbol | `service-contracts.nestjs-response-type` | resolved | the return type written on a NestJS route handler; an inferred return type is not read |
| HttpRoute -[:CARRIES {direction: response}]-> Symbol | `service-contracts.script-reply-sent` | resolved | the value an inline JavaScript/TypeScript handler (or a declared one, as for request bodies) sends through the reply object its router library gives it (framework plugins contribute `SCRIPT_REPLY_OBJECTS`: Express `res.json`/`jsonp`/`send`, also after `res.status()`; Hono `c.json`; koa `ctx.body =`), typed by the TypeScript compiler, written or inferred (ES5 and promise library loaded). A type no repository declaration names (one a schema library infers from a schema object, or a spread of one) carries the repository types that take its members' object literal properties as their own members, the first by file and position for each property, as the literal-members pass names them (karakeep: 0 -> 30 replies on 25 routes) |
| HttpRoute -[:CARRIES {direction, document_path, wire_names}]-> InlineType | `service-contracts.inline-type` | resolved | a payload a route handler writes as a literal that no written type names: a TypeScript object literal (in place, held by a variable declared without a type, or returned by a repository function declared without a return type, or a value the compiler types as such a literal's own type, such as the elements of `rows.map((r) => ({...}))`, as the TypeScript compiler reads it; a literal written where a declared type is expected carries that type instead) or a Go map literal keyed by constant strings (`gin.H{"data": item}`, `map[string]any{...}`, as go/types reads it). The InlineType node (`repo::file::inline-type::line:column`) CONTAINS one `Field` per key, at the key's place, and the edge is marked with the names it sends, so its keys pair with a client's fields across the contract (`COPIES_FIELD`, `service-contracts.wire-field`). A key whose value is itself such a literal is an InlineType one `document_path` step deeper; what any other key's value carries is carried under the key with the route's own payload rule, and what a TypeScript literal spreads (`{...row, extra}`) is carried beside its keys. A Go value held as an interface counts in `payload_types_unresolved` |
| HttpRoute -[:CARRIES {direction: request}]-> Symbol | `service-contracts.script-request-received` | resolved | the request body an inline JavaScript/TypeScript handler (or one declared in another file that the SCIP index resolves the route's handler name to, read in its own file) reads from the request object its router library gives it (framework plugins contribute `SCRIPT_REQUEST_BODIES`: Express `req.body`, koa `ctx.request.body`, Hono `c.req.valid("json")`), typed by the TypeScript compiler: the read's own type, or the cast around it or the written type of the variable it initializes |
| HttpRoute -[:CARRIES {direction: request}]-> Symbol | `service-contracts.go-request-body-type` | resolved | the type of the argument a Go route handler (a declared function or method, or a func literal written as the route's handler argument, found by the position of its first parameter that the type checker gives) decodes the body into: gin's `Context.Bind`, `ShouldBind`, `BindJSON` or `ShouldBindJSON`, echo's `Context.Bind`, fiber's `Ctx.BodyParser` or, in Fiber v3, `Ctx.Bind().Body` (and `JSON`, `XML`, `Form`, `MultipartForm`, `MsgPack`, `CBOR`), a method a framework plugin contributes (`GO_HANDLER_BODIES`; the `pocketbase` plugin's router `Event.BindBody`, also promoted to the `core.RequestEvent` that embeds it), or `Decoder.Decode` of `encoding/json` on `json.NewDecoder(r.Body)` with `r` the handler's `*http.Request`, or go-chi/render's `Bind`, `Decode` (on the handler's request) or `DecodeJSON` (on its `Body`); `Bind` takes a `Binder`, and the argument's static type is the body |
| HttpRoute -[:CARRIES {direction: response}]-> Symbol | `service-contracts.go-response-body-type` | resolved | the type of the value a Go route handler encodes as the response: gin's `Context.JSON` (and `IndentedJSON`, `PureJSON`, `SecureJSON`, `AsciiJSON`), echo's `Context.JSON` or `JSONPretty`, fiber's `Ctx.JSON`, a contributed method (the `pocketbase` plugin's `Event.JSON`, also on `core.RequestEvent`), or `Encoder.Encode` on `json.NewEncoder(w)` with `w` the handler's `http.ResponseWriter`, or go-chi/render's `JSON`, `Render` or `Respond` on the handler's response writer (`Render` takes a `Renderer`, and the argument's static type is the body) |
| HttpRoute -[:CARRIES {direction: request\|response, via}]-> Symbol | `service-contracts.go-request-body-type-in-helper`, `service-contracts.go-response-body-type-in-helper` | resolved | the same body types, read in a function of the module the handler passes its request context to (gin's `*Context`, echo's `Context`, fiber's `*Ctx` or `Ctx`): the type checker gives the call, the callee and the parameter that receives the context, followed up to four calls deep; `via` lists the functions (`file::symbol`), outermost first. net/http's `*Request` and `ResponseWriter` are followed the same way. A value a helper takes as an interface parameter (`writeJSON(w, v any)`) has the static type of the argument each call gives it, also through further helpers; a value whose static type at the call is itself an interface stays unresolved. A helper call behind a type assertion (`if p, ok := v.(*Problem); ok`, or a type switch case naming one type) is not followed for a caller whose value has another named type |
| HttpRoute -[:CARRIES {direction: request}]-> Symbol | `service-contracts.fastapi-body-type` | resolved | the type of a FastAPI path operation's body parameter: one marked `Body`, `Form` or `File` of FastAPI, or unmarked, not in the path, and naming a model class (a base of `pydantic` or `sqlmodel`, or a dataclass); with more than one body, or `Body(embed=True)`, `body_key` is the parameter's name or literal `alias` |
| HttpRoute -[:CARRIES {direction: response}]-> Symbol | `service-contracts.fastapi-response-type` | resolved | the decorator's `response_model`, else the handler's return annotation; `response_model=None` carries nothing |
| HttpRoute -[:CARRIES {direction: response, side: client}]-> Symbol | `service-contracts.client-reply-type-argument` | resolved | what a client takes the reply of a route it requests as: a JavaScript or TypeScript request call written with type arguments (`http.get<Order>(url)`, a generated client's `client.get<Responses, Errors>`), or a call written with type arguments that the request's URL is passed to as an argument of its own (`fetchJson<{status: 200; data: Order}>("/orders", init)`), the repository types the first one names, as the TypeScript compiler resolves them |
| HttpRoute -[:CARRIES {direction: request, side: client}]-> Symbol | `service-contracts.client-body-sent`, `service-contracts.client-body-mapped`, `service-contracts.client-body-parameter` | pattern_matched | what a JavaScript or TypeScript client sends as the body of a linked request with a body (POST, PUT, PATCH): the values the innermost function holding the request serializes (`JSON.stringify`, as the compiler types them), else the types the mappers it calls write into a document take (`body: ItemToJSON(item)`, a `WIRE_NAMES` `mappers` function the index resolves the call to, taking a repository type and returning none), else the repository types its parameters' written types name (through type arguments, arrays and unions). A request made by a shared helper whose callers give it the URL (`argument_from`) is read in each caller's function, never in the helper, whose parameters are the request's options. That the function sends what it serializes or is given is assumed. The body type's fields are followed like a reply's, so its fields meet the server's request type at the route |
| HttpRoute -[:CARRIES {direction: response, side: client, document_path, wire_names}]-> InlineType | `service-contracts.client-reply-read` | pattern_matched | a JavaScript or TypeScript client whose call taking the reply (the linked request call; for a shared helper, the caller's call of it on its line; for a function that returns the request call, each call of that function the SCIP index resolves) the TypeScript compiler types `any`: the member paths code reads off its value (the variable it initializes, through `await` and parentheses, the names it is destructured into, a member read off the call itself; an array method's callback parameter reads the elements under the same path) are an InlineType at the call, each key a `Field` at its first read, nested reads one `document_path` step deeper. A method called on the value is not a field. It is read only where no type argument types the reply, and before the holding function's return type; that the value read is the reply is assumed |
| HttpRoute -[:CARRIES {direction: response, side: client}]-> Symbol | `service-contracts.client-reply-return-type`, `service-contracts.client-reply-python-return`, `service-contracts.client-reply-go-decode` | pattern_matched | the same, read from the innermost function holding the linked request (never a function around it): its written TypeScript return type, else return statements cast with `as` or `satisfies`; its Python return annotation (`list[T]`, `Optional[T]` carry T), else the classes its own return statements construct (scip-python resolves each name); a Go `encoding/json` decode into a value (Decoder.Decode on `json.NewDecoder(x.Body)` of a value that is not the function's own `*http.Request` parameter, or `Unmarshal`), the type checker giving its named type. That the function returns or decodes the reply is assumed. The fields of a client type are followed like a handler's (`side: client` on those edges too), so a reply's fields meet the server's type and the client's at the route. JavaScript without types gives nothing |
| HttpRoute -[:CARRIES {direction: request, side: client}]-> Symbol | `service-contracts.client-body-sent`, `service-contracts.client-body-mapped`, `service-contracts.client-body-parameter` | pattern_matched | what a JavaScript or TypeScript client sends as the body of a linked request with a body (POST, PUT, PATCH): the values the innermost function holding the request serializes (`JSON.stringify`, as the compiler types them), else the types the mappers it calls write into a document take (`body: ItemToJSON(item)`, a `WIRE_NAMES` `mappers` function the index resolves the call to, taking a repository type and returning none), else the repository types its parameters' written types name (through type arguments, arrays and unions). A request made by a shared helper whose callers give it the URL (`argument_from`) is read in each caller's function, never in the helper, whose parameters are the request's options. That the function sends what it serializes or is given is assumed. The body type's fields are followed like a reply's, so its fields meet the server's request type at the route |
| MessageDestination -[:CARRIES {direction: request}]-> Symbol | `service-contracts.nestjs-message-payload-type` | resolved | the type written on a NestJS `@MessagePattern` or `@EventPattern` handler's parameter decorated `@Payload()`, else on its first parameter when that has no decorator (Nest passes the data first) |
| MessageDestination -[:CARRIES {direction: response}]-> Symbol | `service-contracts.nestjs-message-reply-type` | resolved | the return type written on a NestJS `@MessagePattern` handler |
| MessageDestination -[:CARRIES {direction: request}]-> Symbol | `service-contracts.nestjs-client-data-type` | resolved | the value a NestJS `ClientProxy` sends with `send(pattern, data)` or `emit(pattern, data)`: the type written where `data`'s name is declared, else the compiler's type of it, and the types of an object or array literal's members (`{ shipment, audit }` carries both) |
| MessageDestination -[:CARRIES {direction: request}]-> Symbol | `service-contracts.kafkajs-message-value-type` | resolved | the value a kafkajs producer's `send()` message serializes: `JSON.stringify(x)` as a `value` written anywhere in `messages` (an array, or `rs.map((r) => ({ value: ... }))`), directly or inside `Buffer.from(...)`; x's types as for `nestjs-client-data-type`, with an array method's callback parameter and `rs[0]` carrying what `rs` carries. A value written another way, or typed `any`, counts in `payload_types_unresolved` |
| MessageDestination -[:CARRIES {direction: request}]-> Symbol | `service-contracts.go-kafka-message-value-type` | resolved | a Go Kafka message (kafka-go `Message`, sarama `ProducerMessage`, confluent-kafka-go `Message` around its `TopicPartition`) whose `Value` is `b` after `b, err := json.Marshal(v)`, read through conversions such as `sarama.ByteEncoder(b)`; go/types gives v's named type and declaration. A slice or pointer is read through to its element (`[]Order` carries `Order`, with nothing on the edge marking a list). A v whose static type is an interface is encoded as its dynamic type, which is not known: it counts in `payload_types_unresolved`. `b` must be assigned once, so `var b []byte; b, _ = json.Marshal(v)` is not read |

The TypeScript compiler (`tsfacts/main.js`, `declaredTypes`) resolves each
name written in such a type, through imports, re-exports and the project's
path aliases, to the repository's class, interface, type alias or enum
declaration, the tree-sitter Symbol the edge ends at. Arrays, unions,
intersections, the members of inline object types and type arguments are
read through (`{ user: IUser; id: string }` carries `IUser`; `Promise<T>`,
`Observable<T>`, `Page<T>` and `Partial<T>` carry `T`); primitives carry
no declaration. A name the compiler resolves to
no declaration at all, such as a type of a workspace package that is not
installed, is counted in the metric `payload_types_unresolved`, next to
`payload_types` (the edges written). Types declared only in `node_modules`
(Prisma's generated client, say) are not the repository's and give no
edge.

On the 11 NestJS repositories of the contract corpus, 200 edges are
written. Every written handler type that names a declaration of the
repository has its edge. The types not linked are of
`prisma-examples`, whose models come from the generated client outside the
repository, and of `travel_booking_microservice`, whose DTOs come from the
`building-blocks` workspace package, which only an install links.

For Go, the type checker (`gofacts`, `go/types`) gives, for each such
call in the handler's own body, the package and receiver declaring the
method, so a method of another type with the same name is not read, and
the named type of the argument through pointers, slices and arrays with its
declaration's position, which is the tree-sitter Symbol the edge ends at.
A decoder or encoder held in a variable counts when the handler assigns
it once from `json.NewDecoder(r.Body)` or `json.NewEncoder(w)`. Calls in
functions the handler calls are not followed, and a type declared in a
library gives no edge; a map literal keyed by constant strings (`gin.H{...}`,
`map[string]any{...}`) is an InlineType of its keys (`service-contracts.inline-type`).
A value whose static type is an
interface (a body bound into an `any`) holds a type that is not known and
counts in `payload_types_unresolved`.

For Python, the scip-python index of the run (`ScipReferences`) resolves
every name written in a FastAPI handler's annotations, so a model imported
under another name or through a module (`schemas.Order`) reaches its
class. Which parameter is the body follows FastAPI's own reading, told by
the SCIP symbols of the packages: a parameter marked `Depends`,
`Security`, `Query`, `Path`, `Header` or `Cookie` (as its default or in
`Annotated` metadata) is not, an enum or plain class is a query
parameter, and a model class is the body. `Annotated[T, ...]` gives T and
other subscripts are read through (`list[Order]`, `Page[Order]`). The
markers and the model bases resolve only when the indexer ran with the
application's dependencies installed (the engine installs them from its
requirements or project file); without them, or without an index, a
parameter that cannot be told and every name the index records no
reference for count in `payload_types_unresolved`, and nothing is guessed.
The `graph` command hands the indexes it ingested once to the
`service-contracts` and `data-contracts` tools as well as `tree-sitter`.

#### Field types

A carried type's fields carry their own types, transitively: the route or
destination CARRIES each type a field of a carried type holds, with the
same `direction` and `body_key`, `via` listing the fields followed from
the directly carried type and `via_field` the last of them. A field is
written `Owner.field`; a base the type extends, embeds or implements is
written `Owner(Base)`, its fields being the owner's. The edge's
`file_path` and `line` are the field's. The chain is followed breadth
first, so the shortest one is recorded, up to six fields deep; a type
already carried, directly or through another chain, is not added again,
which also ends cycles. Each field's type comes from the language's own
tool:

| Edge | Rule | Evidence | Fires on |
|---|---|---|---|
| HttpRoute or MessageDestination -[:CARRIES {via, via_field}]-> Symbol | `service-contracts.go-field-type` | resolved | an exported or embedded field of a carried struct (not tagged `json:"-"`) whose type holds this type of the module, through pointers, slices, arrays, maps, channels, type arguments, inline structs and named non-struct types (`type Labels []Label` carries `Labels` and `Label`); `json:"-,"` names a field "-", which is written; `gofacts` prints each package-level struct's fields from go/types |
| HttpRoute or MessageDestination -[:CARRIES {via, via_field}]-> Symbol | `service-contracts.ts-field-type` | resolved | a property or constructor parameter property (not static) of a carried class, interface or object type alias, written with a type naming this declaration, read as handler types are (a type written inside an inline object type, `credits: {cast: Cast[]}`, sits in the document under that object's member, `credits.cast`); or a class or interface it extends or implements |
| HttpRoute or MessageDestination -[:CARRIES {via, via_field}]-> Symbol | `service-contracts.python-field-type` | resolved | an attribute a carried class annotates in its body (not a `ClassVar`) whose annotation names this class, through the scip-python index as for handler annotations; or a class of the repository it derives from |
| Field -[:COPIES_FIELD {contract, direction, wire}]-> Field | `service-contracts.wire-field` | resolved | the serving side and a client of the same route or message destination carry a type at the same place of the document: the CARRIES edges of one contract, direction and body key whose `wire_path` (the names the fields followed from the carried type travel under; a Go embedded struct without a tag name, a TypeScript base and a Python base class add none) is equal. The field the sender writes under a name (the server for a response, the client for a request) is copied into the field the receiver reads under it. Each language plugin reads the fields of a carried type and the names they travel under from its declaration (`WIRE_NAMES`): Go per `encoding/json` (the `json` tag's name, else the field name; `-` and unexported fields never sent; decoding matches names case-insensitively), TypeScript the property name (instance fields, constructor parameter properties, the members of the object type literals of an alias's intersection or union, a name in two of them left out; a type keyed only by HTTP status codes, as OpenAPI-generated clients type a call's replies, is its 2xx entries' body; the hey_api plugin reads a request `Data` type @hey-api/openapi-ts generates, with a string-literal `url` and a `body`, as its body), Python the annotated attribute name, renamed by the pydantic plugin to the name pydantic serializes it under (a literal `alias`, `serialization_alias` when written, `validation_alias` when read, on `Field` from pydantic or sqlmodel; else the model's alias generator, its own or a base model's as the index resolves it, when it is one of `pydantic.alias_generators` run from the installed pydantic; a field under any other generator is left out). The contracts tool marks each CARRIES edge (`wire_path`, `wire_file`, `wire_names`, `wire_lines`, `wire_members`); the fields are SCIP nodes, so the edges are made when tool outputs are combined (`wire_fields` metric: `fields_linked`, `fields_unplaced`). |

Types declared in a library (`time.Time`, `datetime`, a type in
`node_modules`) are not followed. A field the Go type checker types as an
interface, a TypeScript property typed `any` or naming nothing the
compiler resolves, and a Python annotation name with no index reference
count in `payload_field_types_unresolved`, next to `payload_field_types`
(the edges added). A Python annotation written as a string (a forward
reference) is not read. A field read from a type outside the analyzed
languages (Go, TypeScript and JavaScript, Python) is not followed.

### Gateways

Browser and load-test code usually calls a gateway, not the service:
robot-shop's pages call `/api/cart/...`, which nginx forwards to the cart
service as `/...`. The tool reads four kinds of gateway route
(`deepthought.analysis.tools.service_contracts.routes.gateways`):

- **Spring Cloud Gateway.** `spring.cloud.gateway.routes` (or
  `spring.cloud.gateway.server.webflux.routes`) in the YAML configuration of
  a module (the same files as service names; profile documents are not
  read), with `Path=` predicates of literal segments ending in `/**`, a `uri`
  of `lb://service` or `http(s)://host`, and `StripPrefix` and `PrefixPath`
  filters, in shortcut or full form. A `RewritePath` that swaps a literal
  path prefix and keeps the rest (`/old/?(?<rest>.*), /new/${rest}` or
  `/old(?<rest>/?.*), /new${rest}`, optionally anchored, with `$\{rest}`,
  `${rest}` or `$1`) is read when it is the route's only path filter and its
  prefix starts the route's `Path=` prefix. A route with another rewrite
  (`RewritePath`, `SetPath`), a path pattern with wildcards before `/**`, or a
  `StripPrefix` longer than the prefix is counted as unread.
- **YARP.** The `ReverseProxy` section of `appsettings.json` (JSON with
  comments and trailing commas) in a .NET project with analyzed C# sources.
  A route's `Match.Path` must be literal segments followed by a catch-all
  (`/catalog-service/{**catch-all}`). Its path transforms apply in order:
  `PathRemovePrefix` (which must remove a prefix of the path so far),
  `PathPrefix`, and a `PathPattern` of literal segments followed by the same
  catch-all. Every destination of the route's cluster must have a literal
  `Address` with the same path, which YARP prepends; their host is the
  target when they share one. `PathSet`, other route values and other
  patterns leave the route unread. Environment overlays
  (`appsettings.Development.json`, ...) are not read, as with Spring
  profiles.
- **Ocelot.** `Routes` (or `ReRoutes`, before Ocelot 16) in a JSON file of
  a .NET project with analyzed C# sources that holds
  `UpstreamPathTemplate`s. The upstream and downstream templates must be
  literal segments followed by the same placeholders in the same order
  (`/merchant/api/{everything}` to `/api/{everything}`), and the upstream
  prefix is replaced by the downstream one. A template without placeholders
  takes only its own path; with placeholders, the last takes the rest of the
  path (Ocelot matches it with `.+`) and each other one segment. Query
  templates are ignored. `UpstreamHttpMethod` limits the methods the route
  takes; a request with another method, or a path the templates do not
  take, is not forwarded by it. The target is the `ServiceName` (service discovery), else the host
  every `DownstreamHostAndPorts` entry shares. Other templates (no literal
  prefix, a placeholder before literal text, reordered placeholders) are
  unread. A file `x.Env.json` beside `x.json` (`ocelot.Docker.json`) is an
  environment overlay and is not read, as for YARP.
- **nginx.** `location /prefix/ { proxy_pass http://host[:port][/uri]; }` in
  `*.conf` and `*.conf.template` files outside hidden, `node_modules` and
  `vendor` folders. A `proxy_pass` with a URI replaces the prefix with it, as
  nginx does; one without passes the path on. An exact location (`location
  = /path`) takes that path only. A `location /a` beside a `location /a/`
  takes `/a` itself, as nginx picks the longer prefix for paths under it; a
  location ending inside a segment is read for whole segments (its other
  matches, such as `/ab` for `/a`, are counted as unread). A
  `proxy_pass` naming variables the file `set`s to one literal value
  (`set $svc http://cart:8080; proxy_pass $svc;`) is read with the value put
  in; since nginx then sends a URI in it as the whole path, such a URI is
  read for exact locations only (`proxy_pass_variable_uri` otherwise).
  Regex locations, and URIs with other variables, are counted as unread; a
  host with a variable not set in the file (`${CART_HOST}`) leaves the
  target unknown.
- **Caddy.** In files named `Caddyfile`, `Caddyfile.*` or `*.caddyfile`
  (same folders), each `handle @matcher`, `handle /path*` or
  `handle_path /path*` block that sends requests on with `reverse_proxy`,
  written in the block or in a snippet it imports (`(name) { ... }`). The
  prefixes are the matcher's `path` patterns: `/a/*` and `/a*` take paths
  under `/a`, `/a` only itself, and a pattern ending inside a segment
  (`/v1.*`) is unread. `uri strip_prefix /x` removes `/x` from a prefix
  that starts with it (Gitpod's `@backend path /api/*` then reaches the
  server's `/auth/...` routes); `handle_path` removes its own prefix. A
  block that rewrites the path otherwise (`rewrite`, another `uri`
  directive) is unread. The target is the upstream's first host label when
  the other labels are placeholders (`server.{$KUBE_NAMESPACE}:3000` is
  `server`), else its host.
- **Gateways written in code.** JavaScript/TypeScript proxy middleware
  (`http-proxy-middleware`, `express-http-proxy`) mounted with Express
  `use` or NestJS `INestApplication.use`, both found by the compiler's
  symbol. A mount inside `forEach`/`map` over a route table written in the
  code (an array literal, or `Object.entries`/`keys`/`values` of an object
  literal, imported or not) is read once per element, with the callback's
  parameter (destructured too) set to that element; a `pathRewrite` key
  computed from it (`` [`^${route}`]: '' ``) is read for that element. The
  same reading serves both libraries, since only the mount and the loop are
  shared. A table known only at run time, a spread or an unfoldable
  computed key leaves the proxy unread (`proxy_mount_unknown`,
  `proxy_not_read`), recorded as a gateway gap rather than left out.

A request with no literal host that names no known service, whose path
starts with the literal prefix of a gateway route, is forwarded: the longest
prefix wins (two routes of that length forwarding differently make the
request ambiguous), the prefix is replaced, and the route's target narrows
the candidates as a host would. The link uses rule
`service-contracts.http-gateway` and records the gateway route as
`gateway` (`file:line`). AngularJS `$http` requests are read too, and their
relative URLs (`api/vet/vets`) are read against the site root, as for a page
served there.

### OpenAPI spec-first Spring services

A spec-first Spring service keeps its routes in an OpenAPI document, and
`openapi-generator-maven-plugin` turns the document into Java interfaces at
build time. Its controllers implement those interfaces, so the repository
holds no mapping annotations for these routes
(`deepthought.analysis.tools.service_contracts.routes.openapi`). For each plugin execution in a
`pom.xml` with generator `spring` (library `spring-boot` or none), plugin
version 7 or later, `interfaceOnly` true and no `delegatePattern`, every
operation of the `inputSpec` file (OpenAPI 3 or Swagger 2, YAML or JSON) is
read as a method of a generated interface:

- the interface is `apiPackage.<Group><apiNameSuffix>`, once
  per group (Spring's `toApiName` takes no `apiNamePrefix`), where the groups are the operation's tags with `useTags`
  (`default` when it has none) and its first path segment without it, as
  the generator's `addOperationToGroup` does;
- the method is the `operationId` with a lower-case first letter. Without
  one, it is the name the generator makes (`getOrGenerateOperationId`): the
  path segments without braces and then the HTTP method, the first with a
  lower-case first letter and the rest camelized (`/policies/{id}` GET is
  `policiesIdGet`). That name is read only when the first segment is letters
  and digits and the others are letters and digits joined by hyphens.
  Anything else is `openapi:operation_id`;
- `apiPackage`, `apiNamePrefix` and `apiNameSuffix` are read from the
  execution's configuration or its `configOptions`, as the generator reads
  both. Two different values are `openapi:config_conflict`.

A `@RestController`/`@Controller` class that implements the interface and
declares exactly one method of that name handles the operation. The route is
the operation's path joined with the class's `@RequestMapping` path and the
servlet context path, since version 7's default `requestMappingMode` puts no
base path on the interface. Its `HttpRoute` node records the operation's
`declared_in` spec location. The rule is
`service-contracts.openapi-spring-route` (pattern_matched).

Counted as unread instead of guessed:
- an execution with another generator or library (`spring-cloud` is a Feign
  client), an older plugin, a generated controller, a base path on the
  interface (`requestMappingMode` `api_interface`), or a spec that is not a
  file in the repository;
- an `operationId` that is not a plain Java identifier;
- a method that is overloaded or not overridden (the generated default
  answers 501);
- `openapi:operation_not_handled`, for each operation that no controller in
  the repository handles.

A module inherits the plugin's version and configuration (with
`configOptions` merged entry by entry) from its parent poms in the
repository, found through `<parent><relativePath>` (default `../pom.xml`)
when the artifactId there is the declared parent's. Properties are inherited
the same way. A `configurationFile` (JSON or YAML) supplies settings under the
pom's own. Without `apiPackage`, the generator's default applies
(`org.openapitools.api` for spring, `org.openapitools.client.api` for java).

Gradle builds that apply `org.openapi.generator` are read the same way
(`deepthought.analysis.adapters.frameworks.openapi_generator.gradle`): the `openApiGenerate { }`
block and each task of type `GenerateTask` (Groovy `task x(type: ...)`,
Kotlin `tasks.register<GenerateTask>`, `tasks.register("x", GenerateTask::class)`
and `by tasks.registering(GenerateTask::class)`), with comments skipped.

A setting is read when it is written `name = value`, `name.set(value)` or
`name value` at the block's top level, and its value is one of:
- a string literal (`.toString()` allowed), with `$rootDir`, `$projectDir`
  and their `${...}`/`project.`/`rootProject.` forms replaced; the root is
  the nearest `settings.gradle(.kts)`, and a relative `inputSpec` is
  relative to the project directory;
- a boolean;
- for `configOptions`, a Groovy map literal or a Kotlin `mapOf(... to ...)`.

Any other value of a setting that matters (generator, spec, package,
library, name affixes, options) makes the task `openapi:config_not_literal`.
The plugin version comes from a `plugins { id ... version ... }` block in
the build or its settings, or from a buildscript
`openapi-generator-gradle-plugin` classpath, with `gradle.properties`
values from the root down to the project replaced.

Checked on three public builds; each one is read as written:

| Build | Read as | Outcome |
|---|---|---|
| Guardian-Development/contract-first-service (`7be7d87`) | spring, plugin 4.3.1 | `generator_version` |
| maschnetwork/openapi-code-generator (`d2ebb3a`) | kotlin-spring, a relative spec | `not_spring_server` |
| The plugin's own `samples/local-spec` (v7.4.0) | all 5 tasks, version from `gradle.properties` | kotlin, go and csharp are not read; the java client is read |

#### Generated Java clients

An execution with generator `java`, plugin version 4 or later and a library
whose API classes send each operation from a method named after it (the
default `okhttp-gson`, `native`, `resttemplate`, `webclient`, `restclient`,
`apache-httpclient`, `jersey2`, `jersey3`, `feign`) generates, per tag, the
class `apiPackage.<apiNamePrefix><Tag><apiNameSuffix>`. A call of
`<operation>`, `<operation>WithHttpInfo`, `<operation>Async` or
`<operation>WithHttpInfoAsync` on a name declared once in the file with that
class as its type, or on a `new` instance, is an `HttpRequest` with client
`openapi-java`. Its method and path are the operation's, and its
`declared_in` is the spec location. Its base URL is the spec's first server
URL as the generator reads it: server variables take their defaults,
`http://localhost` goes before a relative URL and is used when there is no
server, and Swagger 2 uses scheme, host and basePath. When any Java file of
the caller's module calls `setBasePath`, `setServers` or `setServerIndex`,
the base is unknown and only the path is matched, under the usual
assumption that the unknown base adds no path segments.

The request is resolved like any other. A server URL host that is one
service's `spring.application.name` narrows the candidates to that service.
The `REQUESTS` edge carries `declared_in` and one of
`service-contracts.openapi-client-service-path`, `openapi-client-path` or
`openapi-client-gateway` (pattern_matched). These mirror the HTTP rules and
also state the generated-client step. Libraries such as `rest-assured`,
`retrofit2`, `vertx` and `microprofile` are unread as
`openapi:client_library`, older plugins as `openapi:generator_version`, and
an unreadable configuration file as `openapi:config_not_read`.

Results on three repositories:

| Repository | Call sites found | Outcome |
|---|---|---|
| happyride (`17a507f`) | 1 of 1 in main code | POST `http://localhost:8501/` is ambiguous between five POST `/` routes in different services, so no link is made (the ports are only in dev-profile config) |
| spring-boot-api-first-approach (`ed987c1`) | 1 of 1 | Unresolved: the server is generated by plugin 6.5, which is not read |
| openapi-generator-maven-plugin-demo (`7a86bda`) | 1 of 1 | Linked to the right operation, using library `feign` from the configurationFile and the default apiPackage |

No link is wrong. spring-petclinic-rest still gives 36 routes.

#### Generated Feign clients

An execution with generator `spring`, library `spring-cloud`, plugin version
7 or later and `interfaceOnly` false generates, per group (as for Spring
servers), the interface `apiPackage.<Group><apiNameSuffix>` and the Feign
client `<that name>Client` that extends it (`SpringCodegen` and
`spring-cloud/apiClient.mustache`, checked at v7.4.0 and v7.16.0). A call of
`<operation>` on a name declared once in the file with the client as its
type is an `HttpRequest` with client `openapi-spring-cloud` and the spec
location as `declared_in`. The client's `@FeignClient` URL is the
`<api var>.url` property with the server URL as its default, or service
discovery by the `<api var>.name` property without `useFeignClientUrl`. Both
are run-time settings, so the base is unknown and only the path is matched.
The `REQUESTS` edge carries `service-contracts.openapi-feign-client-path` or
`openapi-feign-client-gateway` (pattern_matched). With `interfaceOnly` no
client is generated (`openapi:client_not_generated`). Calls on the plain
interface type are not read, because a server may implement it too.

| Repository | Call sites in main code | Outcome |
|---|---|---|
| TPE-TicketYa (`cdf3173`, 6 services, plugin 7.16) | 7 | 7 linked, each to the controller method of the operation (precision 7/7, recall 7/7) |
| oficina-agua-pagos (`0040a10`, plugin 7.21) | 2 | 2 requests found, unresolved: the bank and ERP servers are JSON mock definitions, not code in the repository |
| cf-kaizen (`449d8d0`, plugin 7.18) | 75 | 75 requests found, using generated operation names and `apiPackage` from `configOptions`. All are unresolved: the servers, cf-butler and cf-hoover, are other repositories |

On spring-petclinic-rest (commit `220f4ba8`), 36 of the spec's 37 operations
become routes, each on the controller method named by its operationId. The
37th, `failingRequest`, has no implementing controller and is reported as
not handled. The project's own MockMvc tests request 36 distinct method and
path pairs under `/api`, and they are exactly the 36 routes.

### Contract coverage

The contracts a repository's query returns are only those its readers
found, so the graph also says which readers ran. For each contract edge
family and protocol, and each language of the repository's source files,
there is one `EdgeCoverage` node (`qualified_name`
`<repo>::edge-coverage::<family>::<protocol>::<language>`), in the shape the
call and import coverage uses too:

- `family` and `protocol`: `HANDLES` or `REQUESTS` with `http`, `grpc` or
  `graphql`, and `PUBLISHES` or `CONSUMES` with `messaging`;
- `language` and `files`, the number of the repository's files in it, for
  every language the engine recognises by suffix (C, C++, C#, Go, Java,
  JavaScript, PHP, Python, Ruby, Rust, TypeScript), counted by
  `engine.source_languages` over the same selection as the analysis; other
  languages get no statement;
- `status`: always `not_linked`. Every contract site rule is
  `pattern_matched`: the engine's own readers find the sites, and a reader
  counts only the sites it recognises, so it can neither say every site was
  decided by a deterministic tool (`linked`) nor that there are none
  (`no_sites`). The `reason` is `parser_rules` when this tool reads the
  family in that language, `sites` 0 included, and `not_supported` when it
  has no reader;
- `resolver`: `["service-contracts@<version>"]` where a reader ran, else
  empty; `files_linked`: 0;
- `sites`: the routes, handlers, calls, resolvers, operations or endpoints
  found; for `REQUESTS` also how many were `linked`, `ambiguous` and
  `unresolved`.
- `unread` and `files_unread`: the sites a reader saw but could not read,
  and the files holding them: a route or request path, GraphQL field or
  message destination that is not a literal, a gRPC handler without its
  declaration, a GraphQL operation that does not parse, a Go file the type
  checker could not check (counted for both messaging families). An unread
  site is one where no route, request, field or endpoint could be formed at
  all; a request whose URL is not literal is still formed, with the unread
  part as a placeholder, and when it matches no route it is counted in
  `unresolved`, not `unread`. With
  `sites` and the `REQUESTS` resolution counts they say how much of what
  the readers recognised is in the graph. Unread sites of specs and
  generator configs have no source language and are only in the run's
  `unread` metric. So are those of gateway configs (nginx `location` blocks,
  Spring Cloud Gateway, YARP, Ocelot): a gateway route is not an edge of its
  own but a hop a `REQUESTS` link is resolved through, so a gateway route
  that is not read shows up as `unresolved` requests behind it. A call no reader recognises (a client the readers
  do not know, C# gRPC calls through `using static`) is in no count, so
  `unread: 0` is not a proof that every site is in the graph.

The readers per family are `CONTRACT_READERS` in
`analysis/tools/service_contracts/tool.py`:

| Family | Languages read |
| --- | --- |
| `HANDLES`/`REQUESTS` `http` | Python, JavaScript, TypeScript, Go, Java, C#, PHP |
| `HANDLES`/`REQUESTS` `grpc` | Go, Python, Java, C#, JavaScript, TypeScript |
| `HANDLES`/`REQUESTS` `graphql` | JavaScript, TypeScript |
| `PUBLISHES`/`CONSUMES` `messaging` | Java, Python, Go, JavaScript, TypeScript |

A contract query can return the coverage of the languages present next to
what it found:

```cypher
MATCH (c:EdgeCoverage {family: 'REQUESTS', protocol: 'grpc'})
RETURN c.language, c.status, c.reason, c.files, c.sites, c.linked
```

`no_sites` means the reader ran and found nothing it recognises, not that
the language has no such calls. In online-boutique, the C# cart service's
tests call `new CartServiceClient(channel)` where the client type comes from
`using static Hipstershop.CartService;`, which the C# stub reader does not
follow, so `REQUESTS grpc csharp` is `no_sites`.

### OpenAPI Go clients (oapi-codegen)

oapi-codegen turns an OpenAPI 3 document into Go code. With `client` among
the kinds it generates, each operation gets a request builder,
`New<Operation>Request` (or `New<Operation>RequestWithBody` when the
operation has a body), which builds the request for the operation's method
and path under the server URL the client is given at run time. The builder's
own `http.NewRequest` call has an unknown URL, so the request is read from
the spec instead, through the `//go:generate` directive that runs the
generator (`service_contracts/oapi_codegen.py`):

- the program is `oapi-codegen`, `go tool oapi-codegen`, or `go run` of
  `github.com/oapi-codegen/oapi-codegen/v2/cmd/oapi-codegen` or
  `github.com/deepmap/oapi-codegen[/v2]/cmd/oapi-codegen` at any version. A
  bare name counts as that generator only when the go.mod files it runs
  under pin one of those modules and no fork: for `go tool`, the nearest
  go.mod above the directive (or `-modfile`); for a program on `PATH`,
  every go.mod in the repository;
- `-config`, `-generate` and `-o` are read the way Go's flag package reads
  them, as are the config file's `generate`, `output` and
  `output-options.name-normalizer`. Paths are relative to the directive's
  directory, where `go generate` runs. Without `-generate` or a config
  `generate`, the generator's default kinds apply, and they include
  `client`;
- the spec is the first argument, a JSON or YAML file in the repository.

Each operation in the spec's `paths` is named the way the generator names it
(`ToCamelCase` of its operationId, or of the method and path segments joined
by `-`, with `N` before a name that starts with a digit). It is read only
where the generated output, which must carry the generator's `Code
generated by` header, declares that operation's builder. The request is an
`HttpRequest` with client `oapi-codegen` at the builder function, with
`declared_in` set to the spec location and an unknown base. The generic
`go-net-http` requests in that output file are dropped. Requests are
resolved like any other. The `REQUESTS` edge carries one of the
`service-contracts.oapi-codegen-client-*` rules (pattern_matched), which
mirror the HTTP rules and also state the generator step.

These are counted as unread under `oapi_codegen:<reason>`:

- `generator`: another generator or a fork, such as `oapi-codegen-dd`;
- `name_normalizer`: a name normalizer other than the default;
- `config_file`, `spec_file`, `output_file`: a file that is not in the
  repository, or not readable; output written to standard output also
  counts as `output_file`;
- `ref`: an operation in a `$ref` path item;
- `not_generated`: an operation that the output does not declare, such as
  one left out by tag or operationId filters.

Results on twelve repositories that use oapi-codegen. No existing edge
changed on the rest of the validation corpus.

| Repository | Requests read | Outcome |
|---|---|---|
| flightctl (`7d09c1b`) | 153 | 131 linked, each to the route the server generated from the same spec serves |
| databasus (`543545d`) | 121 | 117 linked to the module servers generated from the same specs |
| kubev2v/migration-planner (`d0c6361`) | 66 | 62 linked to the generated servers of the same specs |
| guacsec/guac (`e130b87`) | 11 | 11 linked to the chi strict server |
| 0xERR0R/blocky (`bb16004`) | 7 | 7 linked to the chi strict server |
| l7mp/stunner (`ea262a0`) | 4 | 4 linked to the generated server |
| MarioCarrion/todo-api-microservice-example | 5 | Unresolved: the server's routes take a base path from options, which is not read |
| sablier (`c4040f6`) | 0 | The directive generates types only |
| cvhariharan/flowctl (`288d9ae`) | 0 | `name_normalizer` (ToCamelCaseWithInitialisms) |
| kenn-io/roborev (`b83047d`) | 0 | `generator` (the oapi-codegen-dd fork) |
| sksmith/go-micro-example | 0 | The client is generated from a Makefile, not a go:generate directive, so it is not read |
| oapi-codegen itself (`977b0d4`) | 1549 | 2 linked; see below |

In the generator's own repository, the authenticated-api example clients
send `GET /things`. Their example servers are in the same Go module, so
under `http-path` they are not candidates (a request with an unknown base
goes to another program). The one other `GET /things` route belongs to an
unrelated test fixture, and both requests are linked to it. Those are the
only links made outside a real system, and they follow from `http-path`
itself, not from this reader.

### OpenAPI TypeScript clients (orval)

orval turns an OpenAPI document into TypeScript functions, one per
operation. With a mutator configured, each function calls it with the request
config orval builds, `{url, method, params, data, headers, signal}`:

```ts
export const showPet = (petId: string) =>
  customInstance<Pet>({ url: `/pets/${petId}`, method: 'GET' });
```

In a file whose header comment says `Generated by orval`, a call of a plain
name whose first argument is an object literal with both `url` and `method`
keys is an `HttpRequest` with client `orval`. The method and URL are folded
as for any other request; the mutator is the project's own function, usually
wrapping an axios instance whose base URL is set at run time, so the URL is
the path orval wrote, with an unknown base. Links carry the
`service-contracts.orval-client-*` rules (pattern_matched).

This reads the generated file, not the spec, because orval's configuration
(`orval.config.ts`) is code that only orval can evaluate, and running it
would run the repository's code. Without a mutator, orval's clients call
axios or `fetch` directly and are read by those readers. Output that is not
committed is not read.

Results on the ten repositories in the orval corpus (all `HttpRequest`s, not
only linked ones). No other request changed.

| Repository | Requests before | After | Linked before | After |
| --- | --- | --- | --- | --- |
| Embucket/embucket-labs (`08dd93f`) | 16 | 47 | 0 | 0 |
| Game-as-a-Service/Game-Lobby-Web (`9fa7910`) | 1 | 29 | 0 | 0 |
| Sunagatov/Iced-Latte-Frontend (`656707c`) | 8 | 73 | 2 | 2 |
| appstorecat/appstorecat (`0a6df47`) | 19 | 67 | 6 | 8 |
| canonical/rebac-admin (`99c7fde`) | 0 | 40 | 0 | 0 |
| legacy-use/legacy-use (`28c650c`) | 12 | 67 | 6 | 6 |
| emqx/emqx-dashboard5, fleetyards/fleetyards, yurisldk/realworld-react-fsd | 18 | 18 | 0 | 0 |
| pingcap/tidb-dashboard (`b30fe33`) | 38 | 38 | 12 | 12 |

Each repository's new requests equal the number of `url:` configs in its
generated files. Most stay unlinked because the API is served elsewhere; in
legacy-use the FastAPI routers are mounted under a prefix read from settings
at run time, so their routes are not read. emqx, fleetyards and
realworld-react-fsd do not commit orval's output, and tidb-dashboard's
generated files are server stubs.


### OpenAPI TypeScript clients (@hey-api/openapi-ts)

@hey-api/openapi-ts also turns an OpenAPI document into TypeScript functions,
one per operation, each sending through the client it generates:

```ts
public static readItem(options: Options<ReadItemData>) {
  return (options.client ?? client).get({ url: '/api/v1/items/{id}', ...options });
}
```

In a file whose header comment says `This file is auto-generated by
@hey-api/openapi-ts`, a call `<expression>.<method>(config)`, where the method
is an HTTP method in lower case and `config` is an object literal with a `url`
key, is an `HttpRequest` with client `hey-api` and that method. So is a call
`f(OpenAPI, config)` whose `config` has `url` and `method` keys, as its legacy
clients write `__request(OpenAPI, {method, url, path})`. Each `{parameter}`
in the URL is filled in at run time, and the base URL is the client's run-time
configuration, which is not read. Links carry the
`service-contracts.hey-api-client-*` rules (pattern_matched).

As for orval, this reads the generated file, not the spec: the spec is often
not committed (fastapi/full-stack-fastapi-template generates it from the
backend), and running the generator would run the repository's configuration
code. In full-stack-fastapi-template (`77e550a`) all 23 operations of
`frontend/src/client/sdk.gen.ts` are read. Each links to the FastAPI route it
calls through `http-path-unknown-base`, since those routes sit under
`settings.API_V1_STR`; on main without unknown-base routes they are
unresolved as `no_route`.
### OpenAPI TypeScript clients (openapi-fetch)

openapi-fetch clients are typed by the `paths` that openapi-typescript
generates from a spec, and send each request through a method named for its
HTTP method:

```ts
import createClient from "openapi-fetch";
const api = createClient<paths>({ baseUrl: "http://pets:8080/" });
api.GET("/pets/{petId}", { params: { path: { petId } } });
```

A client is read as an axios instance is: a name bound once to a
`createClient(...)` call (imported from `openapi-fetch`, as its default or
named export), `this.NAME` given exactly one such value in its class, or a
name imported from a repository module that exports one. Its `baseUrl`
option is the base URL (unknown when the config is not an object literal or
spreads another object). A call of its `GET`, `POST`, `PUT`, `DELETE`,
`PATCH`, `HEAD` or `OPTIONS` method is an `HttpRequest` with client
`openapi-fetch`; the URL is the path appended to the base without its
trailing slashes, and each `{parameter}` of the path is unknown text.

A client reached through something other than such a binding (made by a
factory of another module or package, an object spreading the client) is
read when the scip-typescript index resolves the called method to
openapi-fetch's `Client` method; its base URL is not known there, so the
URL is the path alone. Without an index (the repository's dependencies not
installed), such a client, an object of clients (`providers.tmdb.GET`), a
function that returns one (`getApiClient().GET`) or a wrapper class whose
getters return the client's methods are not read.

A path held in a constant is read through it, also when the constant is
checked with `satisfies` (`"/v1/x" satisfies keyof paths`): the values of
TypeScript's `as`, `satisfies` and non-null (`!`) expressions are those of
their expressions, for every reader that folds values.

Results on ten repositories that use openapi-fetch (all `HttpRequest`s).
No other request or edge changed.

| Repository | Requests before | After | Linked before | After |
| --- | --- | --- | --- | --- |
| Clawdi-AI/clawdi (`b667836`) | 181 | 443 | 17 | 71 |
| LombokApp/lombok-web (`a62f95a`) | 122 | 130 | 7 | 15 |
| TeamMeanMachine/MeanScout (`0280389`) | 2 | 10 | 0 | 0 |
| lichess-org/broadcaster (`e5a3091`) | 6 | 8 | 0 | 0 |
| neondatabase/db-per-tenant (`b73c850`) | 1 | 5 | 0 | 0 |
| nzoschke/codon (`769c1bd`) | 2 | 3 | 0 | 0 |
| databasus, riven-frontend, tutorial-conduit, comuline/web | 205 | 205 | 121 | 121 |

The 8 new lombok-web links go from `packages/auth-utils` to the NestJS
controllers of `packages/api` that serve them. The 54 new clawdi links go
from its deploy-API clients to `backend/scripts/mock_deploy_api.py`, the
repository's FastAPI stand-in for that external API; they are correct for
the path, and the stand-in is the only server of it in the repository. Of
clawdi's 520 `api.METHOD(` calls, most of the rest go through the
`ApiClient` wrapper class, which is not read. riven-frontend reaches its
clients through an object of clients, and databasus through a function that
returns one (`getApiClient().GET(...)`); neither is read.

### OpenAPI clients of any generator, from the repository's document

The generator-specific readers above read a client from the shape its
generator writes. Generators are many (openapi-generator's `javascript`,
`typescript-fetch` and `typescript-axios`, swagger-typescript-api, oazapfts,
NSwag and more) and each sends differently, but every one writes each
operation's path template and HTTP method into the code it generates for
that operation. When the repository keeps the OpenAPI document (an OpenAPI 3
or Swagger 2 file, YAML or JSON, with `openapi` or `swagger` at its top and
`paths`), that is enough to read the client whichever generator wrote it
(`service_contracts.openapi_specs`, `web.spec_requests`):

- A string literal of a JavaScript/TypeScript file that is an operation's
  path template, compared segment by segment with each `{parameter}`, or a
  segment interpolated at run time (`` `/pets/${id}` ``), as any one
  segment, and a query string appended at run time ignored;
- in a function that also writes one of that path's HTTP methods as a string
  literal (`callApi('/pets', 'GET', ...)`, `{path: '/pets/{id}', method:
  'DELETE'}`, `localVarPath = '/store/order'` beside `{method: 'POST'}`),
- is an `HttpRequest` with client `openapi-spec`, that method, and the
  document's path under its base path: Swagger 2's `basePath`, or the path
  of the URL every entry of `servers` gives (`https://{host}/api` gives
  `/api`; a path with a variable is no base).

GET is the default of every HTTP client, and some generators (oazapfts) leave
it out: in a file with at least one request read this way, a GET operation's
path in a function that writes no method is that GET. A function where
another reader already found a request or a route is left to that reader,
so a hand-written `fetch` is not read twice. Links carry the
`service-contracts.openapi-spec-client-*` rules (pattern_matched).

Not read: a client generated from a document the repository does not keep
(see the generator-specific readers), and an operation whose path has no
literal segment (`/{id}`).

| Repository | Generator | Requests before | After | Linked before | After |
| --- | --- | --- | --- | --- | --- |
| ThreeDotsLabs/wild-workouts-go-ddd-example (`8ecfcdf`) | openapi-generator `javascript` | 13 | 24 | 0 | 11 |
| immich-app/immich (`d7d96d4`) | oazapfts | 23 | 314 | 5 | 5 |
| KubaJastrz/openapi-generator-example (`4f8ffcc`) | openapi-generator `typescript-fetch` | 2 | 7 | 0 | 0 |
| goharbor/harbor (`6e7c5c2`) | not committed | 328 | 330 | 10 | 10 |
| fastapi/full-stack-fastapi-template (`c2a128a`) | @hey-api, no document kept | 23 | 23 | 23 | 23 |

All 11 wild-workouts operations link from the web client to the Go handlers
oapi-codegen generated (under their run-time base URL). All 291 new immich
requests are in its generated SDK, one per operation the client sends; its
NestJS routes were not read in this run, which had no TypeScript compiler
facts, so none link here. The example repository keeps no server. Harbor
generates its portal's client at build time; its two new requests are test
expectations (`httpMock.expectOne(base + '/systeminfo')` beside `'GET'`),
marked as test sources. No other request changed.

### gRPC

The same tool reads gRPC contracts from `.proto` files and from Go, Python,
Java, JavaScript and C# sources (`deepthought.analysis.tools.service_contracts.rpc.grpc`).

- **Methods.** Every `rpc` of a `service` in a `.proto` file (directories
  `node_modules`, `vendor` and hidden ones skipped) is a `GrpcMethod` node
  with labels
  `["GrpcMethod", "Contract"]` and qualified name
  `{repo}::grpc::{package}.{Service}/{Method}`. The identity is the fully
  qualified protobuf name, which is what goes on the wire, so the copies of
  one proto that each service vendors give one node; `declared_in` lists
  every `file:line`, and `file_path`/`line` name the first. Proto files are
  not part of the analysis coverage; their SHA-256 digests are recorded in
  the `proto_files` metric. `streaming` is `unary`, `client`, `server` or
  `bidi`, from `stream` on the request or response of the `rpc`. It is left
  out when the copies of the proto disagree.
- **Reading .proto files.** protoc reads them, from `grpcio-tools` (the
  `grpc` extra, also in `languages`;
  `deepthought.analysis.tools.service_contracts.rpc.protoc`): each file compiles to a
  `FileDescriptorSet` with source info, and the services, rpcs, streaming
  kinds and the lines of the rpc names come from the descriptor. protoc
  needs the files a proto imports, under include roots the repository does
  not name: an import `a/b.proto` is matched against the repository's
  `.proto` paths, and what is left in front of it is a root; the roots the
  imported files' own imports need are added too, since protoc opens
  them as well (Envoy and xDS protos vendored in grpc-java import across
  five roots). A file that
  another file imports takes that importer's root as its own, else its
  directory; the well-known types come from `grpcio-tools`. Files under the
  same root compile in one run, split in halves when it fails, so a broken
  file costs only itself. protoc is the only reader of `.proto` files:
  `grpcio-tools` and `protobuf` are required, and without them the
  analysis fails with `ProtocMissing` instead of reading nothing. A file
  protoc does not compile (an import the repository and the include
  directories do not hold, or a syntax error) declares nothing and is
  counted as `grpc_proto:not_compiled`. The `proto_readers` metric counts
  compiled and rejected files. On the 441 `.proto` files of the 26 gRPC
  validation repositories, protoc compiles 437: three are proto-loader and
  reflection test inputs, and Prisma's gRPC example names an rpc and a
  message `Post`, which protoc rejects (protobuf.js loads it at run time),
  so that example's 14 server links are no longer drawn.
- **Messages, fields and enums.** Each `.proto` file protoc compiles is a
  `File` node (`language` `protobuf`, `file_sha256`; the Repository
  `CONTAINS` it, rule `service-contracts.proto-file`), and the message and
  enum types its descriptor declares are nodes: `ProtoMessage`
  (`{repo}::proto::message::{full name}`), `ProtoEnum`
  (`{repo}::proto::enum::{full name}`, with `values` as `NAME=number`) and,
  for each field of a message, `ProtoField`
  (`{message}::field::{name}`) with `number`, `type` (a scalar's name, or
  the full name of the message or enum it holds), `type_kind` (`scalar`,
  `message` or `enum`), `label` (`repeated`, `optional`, `required`),
  `map_key` (a `map<k, v>` field: `type` is the value's), `oneof`,
  `json_name`, `deprecated` and the line of the field. Edges, all
  `resolved` from the descriptor (rule `service-contracts.proto-type`
  unless named): the File `DECLARES` each top-level type; a message
  `CONTAINS` its nested types and `HAS_FIELD` each field; a field
  `USES_TYPE` the message or enum it holds when a compiled file of the
  repository declares it (rule `service-contracts.proto-field-type`;
  well-known types such as `google.protobuf.Timestamp` stay a name in
  `type`); and a `GrpcMethod` `CARRIES` its request and response messages
  with `direction` `request` or `response` (rule
  `service-contracts.grpc-method-message`). Like methods, the copies of one
  type that services vendor are one node with every copy in `declared_in`
  and a `DECLARES` from each file; when the copies' fields or values
  disagree the node has `copies_disagree` and no fields. Map entry messages
  are their field's map, not types. The `proto_types` metric counts the
  types read and `grpc_proto_message_edges` the `CARRIES` edges.
- **Generated Go types.** The Go type that protoc-gen-go generates for a
  message or enum is `GENERATED_FROM` that type (rule
  `service-contracts.go-generated-proto-type`, resolved, with the Go type's
  `file_path` and `line`). The Go type checker reads the
  `protoimpl.TypeBuilder` in the generated file's init. Its `DescBuilder`
  holds the file's serialized descriptor (a `[]byte` literal, or since
  protoc-gen-go 1.36 a string constant through `unsafe.Slice`), which
  protobuf decodes. Its `GoTypes` gives the Go type of each enum and then
  each message, in protobuf-go's flattened ordering: top-level
  declarations first, then, for each message in depth-first order, the
  enums or messages nested directly in it. Map entries have no Go type.
  `NumEnums` and `NumMessages` must match the descriptor. So the link does
  not depend on how protoc-gen-go names types, or on where the code was
  generated to (`go_package` often names another import path than the
  directory the code is committed in). A type links only when a compiled
  `.proto` file of the repository declares its full name. The
  `proto_generated_types` metric counts the links.
- **Services from a dependency's generated Go code.** A repository that
  imports its stubs from another module (a shared API module or a
  published SDK) has no `.proto` file for them. The Go type checker reads
  the `protoimpl.TypeBuilder` of every `.pb.go` file in the packages the
  module imports from other modules, resolved as the go command resolves
  them (module cache, `replace`, vendoring). The services those
  descriptors declare join the repository's own as `GrpcMethod` nodes, so
  registrations and stub calls link as they do for in-repository protos.
  A service a repository `.proto` file declares keeps that declaration,
  and the first dependency file declaring a service wins. The method's
  `file_path` is `<import path>/<file>.pb.go`.
- **Generated Python modules.** A module that protoc's Python generator
  writes registers its file's serialized descriptor: a bytes literal passed
  to `AddSerializedFile` of a descriptor pool (protobuf 3.20 and later), or
  as `serialized_pb` to `FileDescriptor` (earlier), on a name the module
  imports from `google.protobuf`, read with Python's `ast`. protobuf
  decodes it, and the module's File is `GENERATED_FROM` each message and
  enum of that descriptor that the repository's `.proto` files declare
  (rule `service-contracts.python-generated-proto-module`, resolved). The
  classes are built at import time, so no class declaration links.
- **Generated JavaScript and TypeScript.** The TypeScript compiler reads
  each generator's own registrations, with names bound to their modules
  through the checker:
  - protoc-gen-js (google-protobuf, as grpc-web and grpc-tools use it):
    the module's File is `GENERATED_FROM` each type it registers with
    `goog.exportSymbol('proto.<full name>')`, `goog` bound to
    `require('google-protobuf')` (rule
    `service-contracts.js-generated-proto-module`, resolved).
  - protobuf-es 2: `fileDesc` embeds the file's descriptor (base64, which
    protobuf decodes), and `messageDesc(file, i, ...)` /
    `enumDesc(file, i, ...)` index into it; the type that schema's
    `GenMessage<X>` / `GenEnum<X>` names is `GENERATED_FROM` the indexed
    message or enum, as is a type alias `Message<"<full name>">`.
    protobuf-es 1: a class extending `Message` with
    `static typeName = "<full name>"`, and an enum passed to
    `proto3.util.setEnumType` (rule
    `service-contracts.ts-generated-proto-type`, resolved). The schema
    consts are no graph symbols.
  - ts-proto embeds no descriptor or type names, only
    `export const protobufPackage`. A type, interface or enum of that file
    named as ts-proto names a type of that package (nested path joined
    with `_`) is `GENERATED_FROM` it (rule
    `service-contracts.ts-proto-generated-type`, name_matched).
- **HTTP annotations.** An rpc's `google.api.http` option, read from its
  protoc descriptor (with `googleapis-common-protos` supplying
  `google/api/annotations.proto` when the repository does not vendor it),
  is an `HttpRoute` (framework `grpc-http-annotation`) per binding,
  `additional_bindings` included: grpc-gateway and Kratos generate an HTTP
  handler for each. `{x}` and `{x=*}` are variables, `{x=**}` the rest of
  the path, `{x=shelves/*}` its own segments, and a `:verb` suffix stays
  literal. The `GrpcMethod` `HANDLES` the route (rule
  `service-contracts.grpc-http-annotation-route`), so impact runs from the
  route to the rpc and on to its servers. The route is served by the Go
  files that call the generated `RegisterXHTTPServer` (Kratos) or
  `RegisterXHandler[FromEndpoint|Server|Client]` (grpc-gateway) of its
  service, which matters for loopback requests (below).
- **Loopback ports.** A request whose literal host is `localhost`,
  `127.0.0.1`, `0.0.0.0` or `[::1]` and whose literal port a program of the
  repository is configured to listen on goes to that program: only routes
  served from files under its directory are candidates (rule
  `service-contracts.http-local-port`), else it is unresolved as
  `no_route_on_port`. Ports come from Kratos configuration
  (`configs/*.yaml` with `server.http.addr: host:port`; the program is the
  directory holding `configs`). A port no program declares changes nothing.
  In go-kratos/beer-shop the admin frontend calls `localhost:8100`, the
  admin service; its stale `/v1/login` call is left unresolved instead of
  linking to the shop service's `/v1/login` on port 8000, while its
  `/admin/v1/...` calls link to the admin rpcs.
- **Servers.** Each rule ties a declaration to an rpc by `HANDLES`:

  | Rule | Server |
  |---|---|
  | `service-contracts.grpc-go-register` | `pb.RegisterXServer(s, impl)` where `impl` is `&T{}`, `new(T)` or a name bound once to one of those; the methods of `T` named as X's rpcs, declared in the same package directory |
  | `service-contracts.grpc-go-register-constructor` | `pb.RegisterXServer(s, f(...))` (or a name bound once to that call), where `f` is declared in one file of the same package directory and its only result is `T` or `*T` for a struct type `T` of that package; the methods of `T` as above |
  | `service-contracts.grpc-go-register-typed` | `pb.RegisterXServer(s, v)`, read by the Go type checker (gofacts "grpc_server" facts): `v`'s static type `T`, however `v` was made (a constructor of another package, `v, err := ...`, a field); the method of `T`'s method set (with `*T`'s, so promoted from an embedded type too) named as each of X's rpcs, wherever the module declares it. A `v` whose static type is an interface goes to `service-contracts.grpc-go-server-implementer` |
  | `service-contracts.grpc-go-server-implementer` | `pb.RegisterXServer(s, v)` or `xconnect.NewXHandler(v, ...)` where `v`'s static type is an interface `I` (a struct field or option of type `dispatcher.Dispatcher`): every concrete type the module declares, outside tests and generated files and other than generated `Unimplemented...` stubs, whose value or pointer implements `I` (go/types `Implements`, once every package is checked) serves each rpc by its method of that name. Several implementers each serve it; an implementer also read as a registered type serves once, under the typed rule. With no implementer the site is unread as `implementation_interface`. hatchet registers every Connect service from fields of interface type: 0 rpcs had a Go handler before, 41 after (DispatcherImpl.Listen serves Dispatcher/Listen) |
  | `service-contracts.grpc-go-generated-registration` | a call, outside generated code, of a function declared in a generated file, passing `v` to a parameter of interface `I` that generated code dispatches the rpcs to: a generated function holds an rpc's wire name (`"/pkg.Agent/GetManifest"`, a literal or a constant) and calls `I`'s method of that rpc's name (`srv.(AgentServer).GetManifest(...)`, a method value or expression too). Whatever the generator names `I` or the function (drpc's `DRPCRegisterAgent(mux, impl)`), `v` serves the service of those wire names, read as the typed rule reads it (implementers when `v`'s static type is an interface). A handler a generator's own rule above reads serves once, under that rule |
  | `service-contracts.connect-go-handler` | `xconnect.NewXHandler(v, ...)`, the handler protoc-gen-connect-go generates (a function of a package whose name ends in `connect`, whose first parameter is the interface `XHandler`), read as above; Connect serves the same proto rpcs |
  | `service-contracts.grpc-python-servicer` | methods named as X's rpcs of a class inheriting `XServicer`, or of a class of the same file inheriting such a class |
  | `service-contracts.grpc-java-impl-base` | methods named `lowerCamel(rpc)` of a class extending `XGrpc.XImplBase` |
  | `service-contracts.grpc-csharp-service-base` | methods named as X's rpcs of a C# class deriving from `X.XBase` (written with or without its namespace; Grpc.Tools nests `XBase` in the static class `X`), or of a class of the same file deriving from such a class |
  | `service-contracts.grpc-node-add-service` | `server.addService(pkg.X.service, {key: handler})`; `key` names the rpc (lowerCamel accepted) and `handler` is a function or `Class.method` (also `.bind(this)`) declared in the same file |
  | `service-contracts.grpc-node-static-add-service` | `server.addService(m.XService, {key: handler})` for grpc-tools static codegen: `m` is bound by `require`, a default or a namespace import to a `*_grpc_pb` module, or `XService` is imported by name from one; handlers as above |

  A Go registration the type checker reads is read only from its facts;
  the two syntax rules above cover the files it cannot check.

  C# servers, against a lexical reference (classes written `: ....X.XBase`,
  their `override` methods named as an rpc of X in the repository's protos):
  grpc/grpc-dotnet `7c1a477` `examples` 49 of 49 handlers, none extra;
  online-boutique's cartservice 3 of 3, which takes its labelled servers to
  20 of 20 and service pairs to 14 of 14.

- **Clients.** `service-contracts.grpc-stub-call` links the calling
  declaration (or the file) by `REQUESTS` when a method is called on a stub of
  service X: built in place by its generated factory (`pb.NewXClient(conn)`,
  `pkg_pb2_grpc.XStub(channel)`, `XGrpc.newStub/newBlockingStub/newFutureStub`,
  `new pkg.X(addr, creds)`, and grpc-tools' `new m.XClient(addr, creds)` for a
  `*_grpc_pb` module `m` or an `XClient` imported from one), or a name
  (local, field or attribute) bound in
  the same file only to stubs of X. For JavaScript, where any `new a.B()`
  looks the same, `B` must be a service some proto declares. The call is
  placed at the method's name.

  Go calls are also read from the type checker
  (`service-contracts.grpc-go-typed-client-call`, pattern_matched): a
  method call whose receiver's static type is a generated client type
  `XClient` (protoc-gen-go-grpc's `XServiceClient`, protoc-gen-connect-go's
  in `xconnect`) of a service X some proto declares, outside generated
  files, however the client reached the caller (a struct field, a
  parameter, a constructor's or a function's result). Every Go file is
  checked when the repository holds generated `_grpc.pb.go` or `.connect.go`
  files, else those of modules whose go.mod requires gRPC or Connect. On
  Gitpod's usage, public-api-server and their API modules this takes the
  Go-requested rpcs from 35 to 130 (135 more calls).

  Go stubs are also read by what they send, whatever the generator names
  them (`service-contracts.grpc-go-wire-stub-call`, pattern_matched): a
  method of a type declared in a generated file (a `// Code generated ...
  DO NOT EDIT.` header) whose body holds the wire name of the rpc of its
  own name (`"/pkg.Agent/GetManifest"` in `GetManifest`, a literal or a
  constant, as the type checker evaluates it) is that rpc's client stub. A
  call outside generated code of such a method, or of a method of that
  name through an interface a stub type implements (a hand-written subset
  of the client), sends the rpc the wire name gives, service and all, so no
  simple-name lookup is involved. A call through an interface generated
  code dispatches the server's rpcs to (see the generated registration
  rule) is a local call, not a client. A call another rule already reads
  stays that rule's. Every Go file is also checked when a generated Go file
  holds a wire name. Only generated code of the module being checked is
  read (a separate module of the repository that a `replace` reaches is
  typed from source, without its bodies). coder generates drpc stubs
  (`NewDRPCAgentClient`, `DRPCRegisterAgent`) that no name rule reads: its
  59 rpcs had no Go client or server before.

  C# stubs are values of the generated client type `X.XClient` (with or
  without its namespace, or through a `using A = ...;` alias):
  `new X.XClient(channel)`, a parameter (primary constructor parameters
  included), field, property or local declared with that type (`var` takes
  the type of a `new`), `this.x` for a field or property, or a call to a
  method of the same file whose return type is `X.XClient`. A name is looked
  up in the innermost enclosing member, function or type that declares it,
  so two locals named `client` in different methods can hold different
  services; a name declared there with another type, or with clients of
  two services, is not a stub. `MAsync` denotes rpc `M` when the proto has
  no rpc `MAsync`. Clients registered with `AddGrpcClient<X.XClient>` and
  injected into a constructor are read through that parameter's type.
  Clients of a `using static` import (`XClient` alone) are not read.

  C# clients, against a lexical reference (names assigned
  `new ...X.XClient(` or declared with that type, then `name.M(`):
  grpc-dotnet `7c1a477` 82 of 131 reference sites extracted plus 1 the
  reference missed; each of the 49 others is a `client` local assigned
  from `TestClientFactory.Create(...)`, which the reference's file-wide
  name match takes for a stub. 72 sites link; 11 are unresolved because
  their service (`Counter`, `Racer`, `ServerReflection`) is declared by several
  proto packages of the repository. dotnet/eShop `669682e`: the WebApp's
  injected `Basket.BasketClient` and the MAUI ClientApp's
  `GetBasketClient()` give 6 of 6 calls, linked to `BasketApi.Basket`.

- **Connect and nice-grpc clients (TypeScript, JavaScript).**
  `service-contracts.grpc-connect-client-call` reads the client by its
  generated descriptor, which names the service in full, so two packages
  that declare the same simple name stay apart. A descriptor is a top-level
  `export const X = { typeName: "pkg.X", methods }` (protoc-gen-connect-es)
  or `{ name, fullName: "pkg.X", methods }` (ts-proto's nice-grpc output,
  whose `XClient` interface names the same service; a proto without a
  package gives the bare `fullName: "X"`). A client is
  `createPromiseClient`, `createClient`, `createCallbackClient` or
  `factory.create` called with a descriptor first; a call of a repository
  function that returns such a call on its first parameter (a
  `createServiceClient(type)` wrapper, `new Proxy(...)` around it included);
  or a value declared `PromiseClient<typeof X>`, `Client<typeof X>`,
  `CallbackClient<typeof X>` or `XClient` (an injected constructor parameter
  reads as `this.name`); a call of a repository function declared to
  return one of these types (`function createEventsRpc(t):
  EventsServiceClient`); `new XClient(address, credentials)` of a grpc-js
  client class made by `makeGenericClientConstructor(definition, "pkg.X")`,
  as ts-proto's grpc-js output declares it beside a same-named `XClient`
  interface (which types values as above; the OpenTelemetry demo's Next.js
  gateways gain all 10 of their calls into six services, which were
  unlinked); or `this.x` and `this.x.y` where the enclosing
  class declares field `x` (or a `private`/`readonly` constructor
  parameter) with such a type, or with a repository class type whose field
  `y` has one. The declared field type holds whatever is assigned to it
  (`this.client = worker.client`), so the field is read even when the file
  binds the same name otherwise. Descriptors, wrappers and exported clients
  (`export const workspaceClient = ...`) are followed through barrel
  re-exports (`export * from "./x"`, `export { a as b } from "./x"`) and
  through relative,
  tsconfig `paths` and workspace-package imports. A workspace package
  resolves through the `workspace:` protocol, or, under npm and Yarn
  `workspaces`, through a version range (exact, `^`, `~`, `*`) the member's
  version satisfies; a `lib/` import maps back to the `src/` file the
  package's tsconfig `outDir`/`rootDir` compiles it from. Gitpod `main`: 140
  calls across the dashboard and server, all linked, to 105 distinct rpcs
  (before: 4 rpcs had a client). protobuf-es v2 descriptors
  (`serviceDesc(file, 0)`) carry no name and are not read. hatchet's
  TypeScript SDK (package-less protos, barrel `index.ts` files, clients
  held in typed fields): linked (file, rpc) pairs outside tests went from 1 to 40,
  covering the Dispatcher, V1Dispatcher, EventsService, WorkflowService
  and AdminService clients, streams (`listen`, `subscribeToWorkflowRuns`)
  included.

- **TypeScript servers.** `service-contracts.grpc-ts-service-impl`: a class
  declared `implements ServiceImpl<typeof X>` (the value a Connect router's
  `router.service(X, impl)` or `connectNodeAdapter` takes; `Partial<...>` too)
  or ts-proto's `XServiceImplementation` (what nice-grpc's `server.add`
  takes) serves X, with X's descriptor followed through imports as for the
  clients above; its method named as an rpc (lowerCamel) handles it. Test
  files (`.spec`, `.test`, `__tests__`) are not read, and where the class is
  registered is not checked. Gitpod `main` (server, dashboard, public API):
  107 rpcs gain a server handler, and 81 of them now link a dashboard or
  server client to the server method that answers it.
  `service-contracts.grpc-js-server-interface` (pattern_matched): a class
  declared to implement an imported grpc-js server interface, `IXServer`
  (grpc-tools' typings) or `XServer` (ts-proto's grpc-js output), with X a
  service of the repository's protos in one package, serves X the same way:
  the value `server.addService(XService, impl)` takes. The generated typings
  are not read (generated files are skipped), so the name is the evidence.
  Gitpod: ws-manager-bridge's `ClusterService implements
  IClusterServiceServer` now handles ClusterService's 4 rpcs, the provider
  the Go clients' REQUESTS had lacked.
- **NestJS gRPC.** `service-contracts.grpc-nest-client-call`: in a file
  importing from `@nestjs/microservices`, `x.getService(name)` (ClientGrpc)
  makes a client of the proto service `name` (a string literal, or a string
  constant followed through imports such as ts-proto's `X_SERVICE_NAME`); the
  client is followed like the Connect clients above (`this.x = ...getService`
  then `this.x.m()`, names bound only to it, exported values), and the method
  names an rpc as the proto writes it or in lowerCamel, as NestJS's
  proto-loader client exposes both. `service-contracts.grpc-nest-method`: a
  method decorated `@GrpcMethod(service?, rpc?)` (or `@GrpcStreamMethod`,
  `@GrpcStreamCall`) imported from `@nestjs/microservices` serves the rpc
  NestJS routes to it: the service defaults to the class's name and the rpc
  to the method's name with its first letter capitalized, matched as the
  proto writes it or in lowerCamel (so a default `findAll` does not serve a
  proto rpc written `findAll`, and NestJS does not route it either).
  `service-contracts.grpc-nest-controller-methods`: a class decorated with a
  function whose body applies GrpcMethod for one service (ts-proto's
  generated `XControllerMethods()`) serves each of the service's rpcs by its
  method named lowerCamel. Untuned NestJS repositories, none linked before:
  a REST-gateway-plus-three-services monorepo gains 9 handlers and 12
  gateway calls, a three-service example 4 handlers and 4 calls, and
  ts-proto's own NestJS integration project 6 controller handlers and 5
  client calls (all checked against the source).

A simple service name must belong to one proto package and the written
method must be one of its rpcs (exactly, or as the only lowerCamel match);
otherwise there is no edge, and File nodes list the call in
`unresolved_grpc_calls` (metrics count `grpc_call_resolution` by reason:
`no_proto_service`, `several_proto_packages`, `no_proto_method`). A server
that cannot be tied to a declaration is counted in `unread` as
`grpc_server:implementation_not_read`, `handler_not_declared` and so on.
Generated code (`*.pb.go`, `*_pb2_grpc.py`, `*_grpc_pb.js` and the like) is
neither server nor client; test source files (Go `_test.go`, Python
`test_*.py`, `src/test/` and the like) are clients only, their calls marked
`test_source`. The channel's target address is never read, so a stub links to
the method wherever it is served; interceptors, reflection and dynamically
loaded service definitions are not followed. Every HANDLES and REQUESTS
edge is `pattern_matched`.

**Message carriers.** For impact (see "Impact"), the Go type checker
(`go_facts`, go/types) reads which protobuf messages each linked Go stub call
passes and receives: the named types of its arguments and results, through
pointers, slices, maps, channels and the type arguments of generic stream
types (`grpc.ClientStreamingClient[Point, RouteSummary]`), that have
protoc-gen-go's `ProtoReflect` method. The method's GrpcMethod node lists
them as `message_types` (import path and name, such as
`google.golang.org/grpc/examples/route_guide/routeguide.Point`) when every
linked client call and every handler of the method is in a fully
type-checked Go file and every call matches the checker's call at the
method's name; otherwise the property is absent. Each Go function or method
whose parameter or result types are built the same way from one of those
types gets a `CARRIES_MESSAGE` edge to the method, listing the types it
carries (`resolved`, rule `service-contracts.go-signature-carries-message`).
A wrapper such as route_guide's `printFeature(client, point *pb.Point)`
carries GetFeature's `Point`; `runRecordRoute(client)`, which builds its
points inside, carries nothing. On grpc-go `9ad6d94` (`examples/` module,
route_guide), all 4 methods get message types and every client wrapper,
server handler and helper whose signature names a message carries it; the
generated getters and stubs carry theirs too. Other languages' clients and
handlers are not read yet, so their methods have no `message_types`.

On Online Boutique (`evals/fixtures/service_contracts/online-boutique.json`,
20 labelled gRPC links, all direct; `--kind grpc` scores a call site by client
location and contract, and servers separately):

| Level | Predicted | Correct | Labelled | Precision | Recall |
|---|---|---|---|---|---|
| Call sites | 21 | 20 | 20 | 0.95 | 1.00 |
| Service pairs | 12 | 12 | 14 | 1.00 | 0.86 |
| Servers at labelled locations | | 15 | 20 | | 0.75 |

The five missed servers and both missed service pairs are `cartservice`,
written in C#. The one wrong call site is adservice's own developer client
(`AdServiceClient.java:66`), which the corpus marks as a don't-care site at
line 60, outside the 3-line tolerance. Four more
calls at don't-care sites (test clients inside currencyservice,
recommendationservice and emailservice) are linked and count for neither side.

Streaming rpcs link like unary ones in every language, since servers and
stubs name them the same way. On the route_guide examples of grpc-go
`9ad6d94`, grpc-java `6336333`, grpc (Python) `b7bc645` and grpc-node
`ca7f83f` (dynamic codegen), each of the 4 rpcs (one of each kind) is linked
to its server and its client call. Before the constructor rule, the Go server
was unread because it is registered as `newServer()`. Across all grpc-go
examples, the rule adds 6 correct `HANDLES` edges, from 2 registrations. The
3 registrations still unread are a library health server from another
package (2) and a loop variable (1).

grpc-tools static codegen (`*_grpc_pb.js`) is read too. In grpc-node's
`examples/` (`ca7f83f`), the 4 files that use it (route_guide and helloworld,
servers and clients) give 11 new edges: 5 `HANDLES` and 6 `REQUESTS`, all
correct. Destructured requires (`const {XClient} = require(...)`) are not
read.

### Kubernetes annotation and label keys

A program often hands a value to another through an object's metadata: a
controller sets an annotation on a pod and an agent on the node reads it
back. Each key is a `MetadataKey` node (`kind` `annotation` or `label`,
qualified name `<repo>::k8s-<kind>::<key>`; rule
`service-contracts.k8s-metadata-key`, pattern_matched), read from the Go type
checker (gofacts `metadataUses`) in every module whose go.mod requires
`k8s.io/apimachinery`. A metadata map is:

- an `ObjectMeta`'s `Annotations` or `Labels` field of apimachinery's
  `meta/v1` (also promoted, as `pod.Annotations`);
- the result of apimachinery's `GetAnnotations()` / `GetLabels()` (of
  `ObjectMeta`, the `metav1.Object` interface, or an `Unstructured`);
- a local variable the same file stores into such a field or passes to
  `SetAnnotations` / `SetLabels`.

`SETS_METADATA` comes from the innermost declaration around `m[K] = v` on a
metadata map, or around a key of a map literal that is an `ObjectMeta`'s
`Annotations:` / `Labels:` value, is stored into one, is passed to a setter,
or initializes such a variable. `READS_METADATA` comes from the one around
any other `m[K]`. A map that only has the name `labels` or `annotations` is
not one. `K` is any string constant the type checker folds (a literal, a
constant of any package, or `string(K)`), or an unexported package
variable only ever given one string. `getBlastRadius` walks from a
writer to the key and back to its readers, and takes a key's name as its
subject.

Status conditions pass state the same way: a controller sets
`metav1.Condition{Type: string(v1.ConditionReady)}` on a resource's status,
and other code reads it with `meta.IsStatusConditionTrue(obj.Status.Conditions,
...)`. Each condition type is a `MetadataKey` of kind `condition` (rule
`service-contracts.k8s-status-condition`, pattern_matched). A condition type is
apimachinery's `metav1.Condition`, or a struct with a string `Type` field
and a `Status` field (the required condition fields of the Kubernetes API
conventions) that is declared in a package that also declares a Kubernetes
object type (one embedding `TypeMeta`), as a custom resource's API package
does:

- `SETS_METADATA` comes from the declaration around a literal of a
  condition type with `Type: K`.
- `READS_METADATA` is given only for a type some code sets. It comes from
  the declaration around a call of apimachinery's condition helpers
  (`k8s.io/apimachinery/pkg/api/meta`), or of any function passed a slice
  of conditions, with `K` as an argument; or around a comparison of a
  condition's `Type` with `K`.

Every `MetadataKey` lists the Go constants its key is written as
(`constants`), and a subject resolves by one of them
(`v1.ConditionReady` or `ConditionReady`).

### JSON-RPC methods

A JSON-RPC method is a `JsonRpcMethod` contract named by the method's name
(`qualified_name` `<repo>::jsonrpc::<name>`; `service_contracts.jsonrpc`),
one namespace per repository:

| Edge | Rule | Evidence | What it reads |
|---|---|---|---|
| code -[:REQUESTS]-> JsonRpcMethod | `service-contracts.jsonrpc-go-call` | resolved | a Go call go/types resolves to `Call`, `Notify` or `DispatchCall` of `github.com/sourcegraph/jsonrpc2` (a `*Conn` or the package's interfaces), the method argument folded by gofacts (`gp.C.Call(ctx, "getWorkspace", params, &res)`); `request`, `function`, `line`, `column` |
| interface method -[:HANDLES]-> JsonRpcMethod | `service-contracts.jsonrpc-proxy-interface` | pattern_matched | each method of a TypeScript interface named as the type argument of `JsonRpcProxy`, `JsonRpcProxyFactory`, `RpcProxy` or `RpcProxyFactory` imported from `@theia/core` (or the bound of a type parameter given there: `type P<S extends Server> = JsonRpcProxy<S>`), and of the interfaces it extends: Theia's messaging proxies call the target's methods by name. A repository's own type of one of those names is not read. Interfaces are found by name and read when declared once |
| declaration -[:HANDLES]-> JsonRpcMethod | `service-contracts.jsonrpc-go-handler` | pattern_matched | a `switch` on, or an `==` comparison with, the `Method` field of `github.com/sourcegraph/jsonrpc2`'s `Request` (go/types), each case value folded by gofacts (`switch req.Method { case "initialize": ... }`); the innermost declaration around the case; `function` `go`, `line`, `column` |
| code -[:REQUESTS]-> / declaration -[:HANDLES]-> JsonRpcMethod | `service-contracts.jsonrpc-script-connection` | pattern_matched | in a script importing `vscode-jsonrpc` (or `vscode-languageserver`, `vscode-languageserver-protocol`, `vscode-languageclient`), a call of `sendRequest` or `sendNotification` (a request) or `onRequest` or `onNotification` (a handler) whose method is a string, a folded string, or a vscode-jsonrpc message type (`new RequestType("m")`, `ProtocolNotificationType`, ...; a `const`, or `namespace X { export const type = ... }` read as `X.type`, its method a string or a string constant of the scope) the file declares or imports from a module the TypeScript compiler resolves (a linked directory read as the file it holds). The receiver is not type-checked; a message type from an unresolved package is not read |

A request to a method nothing in the repository serves is not linked
(`jsonrpc_requests_unserved`): a server or client outside the repository,
or one the rules do not read. An implementation reaches its interface
method backwards over DISPATCHES_TO, so `getBlastRadius` from a server
method walks to the JSON-RPC method and on to every client that requests it
in any language. On Gitpod, the Go client of `GitpodServer`
(`components/gitpod-protocol/go`), which supervisor, gitpod-cli and
local-app call, requests the methods `GitpodServerImpl` implements.
Checked on two other codebases: mattn/efm-langserver (Go) gets all 18
methods its `switch req.Method` dispatches; microsoft/vscode-eslint
(TypeScript) gets 8 handlers and 11 of 12 sends, all paired, the missed
send using a message type from `vscode-languageclient` itself.

### Message destinations

The same tool reads where code publishes messages and where it consumes them
(`deepthought.analysis.tools.service_contracts.brokers.messaging`). Each destination is one
`MessageDestination` node (labels `MessageDestination`, `Contract`;
`protocol` is `kafka`, `amqp` or `redis`), and publishers link to it by `PUBLISHES`
and consumers by `CONSUMES`, from the enclosing declaration (a listener
method is its own) or the file. Publishers and consumers of one destination
meet at its node: the link between them is the shared broker and name, not
a traced value, and consumer groups, brokers and clusters are not checked.

| Client | Publish | Consume |
|---|---|---|
| Spring Kafka | `KafkaTemplate.send(topic, ...)` or `send(new ProducerRecord<>(topic, ...))` on a name declared only as `KafkaTemplate` | `@KafkaListener(topics = ...)` |
| Spring AMQP | `convertAndSend`/`send(exchange, key, ...)`, or `(key, ...)` with the template's exchange | `@RabbitListener(queues = ...)` |
| kafka-python | `send(topic, ...)` on a name bound once to `KafkaProducer(...)` | `KafkaConsumer(topic, ...)` |
| pika | `basic_publish(exchange, routing_key)` | `basic_consume(queue)` |
| confluent-kafka (Python) | `produce(topic, ...)` on a name bound once to `Producer(...)` or `SerializingProducer(...)` | `subscribe([topics])` on a `Consumer`/`DeserializingConsumer` |
| aiokafka | `send`/`send_and_wait`/`send_batch(topic, ...)` on an `AIOKafkaProducer` | `AIOKafkaConsumer(topic, ...)` (`*topics` gives each item of the list), or `subscribe(topics=[...])` on one |
| aio-pika | `publish(message, routing_key)` on `<channel>.default_exchange` or a name bound once to `declare_exchange(name)`/`get_exchange(name)` | `consume(...)` or `iterator()` on a name bound once to `declare_queue(name)`/`get_queue(name)`, with its `bind(exchange, routing_key)` calls (the key defaults to the queue's name) |
| FastStream (Kafka, RabbitMQ, NATS, Redis) | `broker.publish(message, ...)`, `publish` on a `broker.publisher(...)` object, `@broker.publisher(...)` | `@broker.subscriber(...)` |
| Faust (`faust`, `faust-streaming`) | `send`/`send_soon` on an `app.topic(...)`, an agent's `send`/`cast`/`ask`/`map`/`join`..., `app.send(channel)`, an agent's `sink=[...]` | `@app.agent(channel)` |
| Go `amqp` (streadway, amqp091-go) | `Publish(exchange, key, ...)` | `Consume(queue, ...)` |
| kafkajs | `send({topic})` or `sendBatch({topicMessages: [{topic}]})` on a name every assignment binds to `producer()` of a kafkajs `Kafka` | `subscribe({topic})` or `subscribe({topics: [...]})` on a `consumer()` of one; `topics` held in a name or passed in (`subscribe({topics})`) gives each item of the list it folds to |
| amqplib (promise and callback APIs) | `publish(exchange, key, ...)` or `sendToQueue(queue, ...)` on a channel | `consume(queue, ...)` on a channel |
| segmentio/kafka-go | a `Writer`, `WriterConfig` or `Message` literal with `Topic` | a `ReaderConfig` literal with `Topic` or `GroupTopics` |
| sarama (IBM, Shopify) | a `ProducerMessage` literal with `Topic` | `ConsumePartition(topic, ...)`, or a group's `Consume(ctx, []string{...}, handler)` |
| confluent-kafka-go | a `TopicPartition` literal with `Topic` (`&name` is read as `name`) | `Subscribe(topic, ...)`, `SubscribeTopics([]string{...}, ...)` |
| ioredis, node-redis | `publish(channel, ...)`, `spublish(channel, ...)` | `subscribe(channel, ...)`, `ssubscribe(channel, ...)` |
| go-redis (`redis/go-redis`, `go-redis/redis`) | `Publish(ctx, channel, ...)`, `SPublish` | `Subscribe(ctx, channel, ...)`, `SSubscribe` |

Each publish rule is `service-contracts.<client>-send`/`-publish` and each
consume rule `-listener`/`-consumer`/`-consume`; all are pattern_matched.

An AMQP destination is `exchange/routing-key`. A consumed queue `q` receives
`/q` (every broker binds each queue to the default exchange by its name) and
`x/k` for each `queue_bind`/`QueueBind(q, k, x)`/`bindQueue(q, x, k)` in
the same file; a Go
queue may be named by `q.Name` of a `q, err := ch.QueueDeclare("q", ...)`.
A Go queue an app's own helper takes as a parameter (`Consume(queueName,
...)`, or `q.Name` of a `QueueDeclare(queueName, ...)` there, with the
`QueueBind(q.Name, key, exchange)` it makes) takes each value the helper's
callers pass, as a wrapper's publish destination does. Untuned:
Go-booking-microservices-example 0 to 4 consumes (two cross-service links),
feedsystem_video_go 0 to 8, ByteRhythm 0 to 4.
Binding keys with `*` or `#` (topic exchange patterns) are counted as unread,
not matched. A Spring template given only a routing key sends to
`spring.rabbitmq.template.exchange` from the module's configuration, or to
the default exchange when that key is not set; a module whose Java code calls
`setExchange` has no fixed template exchange.

Destinations are folded like URLs. In addition, Java names a constant of
another class (`Queues.queueName`) through the file's imports or package
when exactly one file declares that class with a `static final String` the
file fixes, and Python reads `self.NAME` for a class attribute assigned
once in the class body and never through an attribute assignment. A
destination with unknown text is counted as unread.

A Python destination that names another module's constant (`TOPIC` after
`from app.config import TOPIC`, or `config.TOPIC`) takes the value that
module gives it (`service_contracts.python_constants`): the scip-python
index resolves the reference, and when its definition is a name another
analyzed module binds exactly once at its top level by an assignment, the
name folds to that assignment's value as it folds in that module (its own
constants, and its environment reads resolved where the importing file
runs, as below). Names bound more than once and files no index covers are
not followed, nor are class attributes, except the fields of a settings
class: a class whose bases, as the index names them through the
repository's own classes, include pydantic's `BaseSettings` (pydantic v1 or
pydantic-settings). Such a field reads the environment variable named by
the class's `env_prefix` and the field name, or by its `Field` alias
(`validation_alias`, `alias`, v1 `env`) as written, matched without case
unless the class sets `case_sensitive`; where the deployments leave it
unset, the field's default. The prefix and case come from
`model_config = SettingsConfigDict(...)` (or a dict) or v1's `class Config`
when written as literals, inherited from base settings classes. A member
of a string enum (a class whose bases, as the index names them, are the
standard library's `enum.StrEnum`, or `str` and an `enum` class) folds to
its string: enum members cannot be rebound, and the `str` mix-in makes the
member that text wherever it is passed. A plain `Enum` member is not its
value and is not folded, but its `value` (`Topic.SAVE_USER.value`) is the
value the class body gives it, for any class deriving from the standard
library's `enum` classes, in the same module or another. On 1nsidell/RMQ-notifications, whose FastStream
queues are named `RabbitQueue(name=RabbitQueues.ADD_RECIPIENT)` from a
`StrEnum` in another module, all six subscribers now name their queue.

A destination read from an environment variable takes the value the
deployments running the file set (Compose services and Kubernetes
containers that build its directory, see "Environment variables deployments
set"), and, where they leave it unset or none runs the file, the code's own
fallback; when the deployments set text that is not literal, or disagree,
or the variable is unset with no fallback, the destination is unknown. The
reads are those of `environment_reads`:

- Python: `os.getenv(name, default)`, `os.environ.get(name, default)` and
  `os.environ[name]`, also in Redis list queues and Python task queues.
- JavaScript and TypeScript: `process.env.NAME`, `process.env[name]`,
  `import.meta.env.NAME`, and those written `read || text` or
  `read ?? text`; also, as the TypeScript compiler resolves them through
  imports and re-exports (`ts_facts`), a const initialized with such a
  read and a call without arguments of a function without parameters
  whose body returns one (`export const getTopic = () =>
  process.env.TOPIC || "orders"` in a config module).
- Go: `os.Getenv(name)` (and `os.LookupEnv`, `syscall.Getenv`) given
  directly; a call of a module function without parameters whose every
  return gives either one variable's lookup (direct, or a local that the
  lookup defines and nothing writes again) or one constant string, the
  constant being the fallback (`func topic() string { if t :=
  os.Getenv("TOPIC"); t != "" { return t }; return "orders" }`); or a
  package variable such a call initializes that nothing in the module
  assigns or takes the address of.

Dotenv files beside the code (`dotenv_files`) fill the variables a
deployment leaves unset. A request whose URL holds a value one of these
sets lists it as `environment_from` ("file VARIABLE": the dotenv file, or
the deployment "file:unit", setting each value it holds). When only an
example file (`.env.example`, `.env.sample`, `.env.template` and the
like, read where a directory has no other dotenv file) sets one of them,
the URL holds the value the repository documents for the variable, not
one shown in use: the edge takes
`service-contracts.example-environment-value` (pattern_matched) and keeps
its own rule as `site_rule`.

In Node, the `Kafka` class must be imported from `kafkajs`, by `import` or
by a `require` (destructured too). An amqplib channel is a name, in a file
that imports `amqplib` or `amqplib/callback_api`, of one of these kinds:

- a name that every assignment binds to `createChannel()` or
  `createConfirmChannel()`, awaited or not;
- the channel parameter of the callback of either call;
- the parameter of its `.then`.

A Redis pub/sub site in JavaScript or TypeScript is a `publish` or
`subscribe` call whose method the scip-typescript index (run with the
project's dependencies installed) names as an `ioredis`, `redis` or
`@redis/*` client method, however the client reached the caller (an
injected constructor parameter, a factory's result). Its channel is a
string literal, a `const` holding one (followed through the index into
other files and workspace packages), an array of them, or the variable of a
`for (const c of ...)` over such an array. Where the index does not define
the name (a workspace package whose built `lib/` is absent), the `const`
is found by syntax: the loop or declaration around the call, a top-level
`const` of the file, or the exported `const` of the module its import names
(relative, tsconfig `paths` or workspace package, as for Connect clients),
following a barrel's `export * from` and `export { a as b } from`. The same
syntax reading takes over when the index defines the name somewhere no
`const` is read (a declaration file of a built package). A workspace
package whose entry point (`main: ./lib/index.js`) is unbuilt resolves to
its source through the tsconfig's `outDir`; without a `rootDir`, the one
directory `include` names (`["src"]`) is the compiler's root, as `tsc` infers
it. On Gitpod (`components/gitpod-db` publishing and `components/server`
subscribing to `@gitpod/gitpod-protocol`'s channel constants, re-exported by
its `src/index.ts`) the three channels were unread before. A tsconfig
`paths` entry that maps the package's name into its own build output
(`"@ecommerce/types": ["../libs/dist"]`, committed or built) reads the
source the entry was built from instead: the declarations there widen
`LOGIN: "Auth.Login"` to `LOGIN: string`. On erhanfirat/nest-my-commerce
(every service mapping the shared `libs` package that way) 46 NestJS
patterns were unread before; 45 are read now.
A template string or `+` join of such parts is read too. A Go go-redis site
is read from go/types facts, where a `+` join is read the same way.

A channel built from a fixed prefix ending in `:`, `.`, `/`, `-`, `_` or `#`
and a variable rest (`` `chan:workspace:${id}` ``, `"chan:" + topic`) is the
channel family `chan:workspace:*`, and `psubscribe`/`PSubscribe` consumes
the pattern as written, so a pattern subscriber and publishers of the
family meet at one destination. Any other channel not fixed this way is
`destination_not_literal`. The rules are
`service-contracts.ioredis-publish`/`-subscribe`, `node-redis-...` and
`go-redis-...`.

A Redis list used as a queue is a destination of broker `redis-list`, the
list's key, apart from any pub/sub channel of the same name. A push
(`LPUSH`, `RPUSH`, `LPUSHX`, `RPUSHX`) publishes to it; a pop (`LPOP`,
`RPOP`, `BLPOP`, `BRPOP`) consumes from it; a move (`LMOVE`, `BLMOVE`,
`RPOPLPUSH`, `BRPOPLPUSH`) consumes from its source and publishes to its
destination. These are the server's documented commands; each client
exposes them as methods of its client (go-redis `LPush`, ioredis `lpush`,
node-redis `lPush`, redis-py `lpush`), compared without case or
underscores, and only on a call the language's type facts name as a Redis
client's method (go/types for Go, the SCIP index for JavaScript, TypeScript
and Python). Go passes a context first and the blocking pops take the
timeout before their keys; a key given as a list or tuple of constants
names each. The rules are `service-contracts.redis-list-push` and
`service-contracts.redis-list-pop`.

A Redis stream used as a queue is a destination of broker `redis-stream`,
the stream's key (`service_contracts/brokers/redis_streams.py`). `XADD` publishes to
it; `XREAD`, `XREADGROUP` and the consumer-group commands (`XGROUP CREATE`,
`XACK`, `XCLAIM`, `XAUTOCLAIM`) consume from it, on calls the same type facts
name as a Redis client's method. The key is read where each client's
documentation puts it: go-redis `XAddArgs.Stream`, the first half of
`XReadArgs`/`XReadGroupArgs.Streams` (keys, then ids) and the argument after
the context of `XAck`/`XGroupCreate`; redis-py's first argument or the keys
of the `streams` mapping; node-redis's first argument or the `key` of its
`{key, id}` stream entries (after `commandOptions(...)` when given); ioredis's
first argument, the key of `xgroup("CREATE", key, ...)` or the first half
of the arguments after `"STREAMS"`. node-redis 4 clients are recognized by
the index symbols of their command map
(`.../commands.d.ts/_default.typeLiteralN:xAdd.`), for every Redis command
read here. In JavaScript and TypeScript a Redis key built from parameters of
the module-level function around the call takes each value the function's
calls pass (as for requests). The rules are
`service-contracts.redis-stream-add` and `service-contracts.redis-stream-read`.

A NATS subject is a destination of broker `nats`
(`service_contracts/brokers/nats.py`). Publishing and requests publish to it:
nats.go `Publish`, `PublishMsg` (the `Subject` of a `nats.Msg` literal),
`PublishRequest`, `PublishAsync`, `Request`, `RequestWithContext` (subject
after the context), the `jetstream` package's `Publish(ctx, subject, ...)`;
nats-py and nats.js `publish` and `request`. Subscriptions consume from it:
nats.go `Subscribe`, `QueueSubscribe`, `ChanSubscribe`, `ChanQueueSubscribe`,
`PullSubscribe` and the Sync forms; nats-py `subscribe` (also by `subject=`)
and `pull_subscribe`; nats.js `subscribe`. The calls are recognized by type
facts, as for Redis: go/types for nats.go (`Conn`, `EncodedConn`,
`JetStreamContext`, `jetstream`), scip-python for the nats-py, nats-core and
nats-jetstream distributions, and scip-typescript for the `nats` and
`@nats-io/*` packages. A subject whose variable parts are whole tokens
(`"orders." + id`) is the family with `*` there (`orders.*`). A subscription
with wildcards (`*` one token, a final `>` one or more) stays a destination
as written and also consumes each subject published in the graph that it
matches, as the server delivers. The rules are
`service-contracts.nats-go-publish`/`-subscribe`, `nats-py-...` and
`nats-js-...`.

A job queue of Bull or BullMQ is a destination of broker `bull` or `bullmq`
(the two store jobs differently, so never share one), named by the queue
(`service_contracts/jobs/script_jobs.py`). These are the libraries' documented
APIs, read where the file imports them: BullMQ `new Queue(name)` and its
`add`/`addBulk` publish, `new Worker(name, processor)` consumes; Bull's
default export `new Queue(name)` and its `add`/`addBulk` publish, its
`process` consumes; through `@nestjs/bullmq` or `@nestjs/bull`, a class
decorated `@Processor(name)` (or `{name}`) consumes, and a constructor
parameter or field decorated `@InjectQueue(name)` is that queue, whose
`this.<field>.add` publishes. A queue is one constructed in the file or
injected there; the name folds with the TypeScript compiler's values of
imported constants. Rules `service-contracts.bull-add`,
`service-contracts.bull-process` and the `bullmq-` pair. Untuned: ghostfolio
(`@nestjs/bull`, queue names imported from a shared library) links its 3
queues, 4 `add` sites to their 3 processors.

pg-boss, graphile-worker and Agenda jobs (`service_contracts/jobs/script_queues.py`)
are read through scip-typescript, run with the project's dependencies
installed: a call is a site when the index resolves its method or function
to the library's own declaration, however the receiver reached the call (an
instance another module exports, an injected parameter, a task's `helpers`).
The job's name sits in a fixed argument of each documented call. pg-boss
(broker `pg-boss`): `PgBoss#send`, `sendAfter`, `sendThrottled`,
`sendDebounced`, `schedule` and `insert(name, jobs)` publish to the queue of
their first argument, `insert(jobs)` to each job's `name`; `work` and `fetch`
consume. graphile-worker (broker `graphile-worker`): `addJob` of the worker
utilities, a runner or a task's helpers publishes the task of its first
argument and `quickAddJob` of its second; each key of the `taskList` a runner
is given (written there, or the object a `const` in scope holds) is a task it
consumes. Agenda (broker `agenda`; also its forks `@hokify/agenda` and
`@whisthub/agenda`, which keep its API): `define` consumes, `now` and
`create` publish the job of their first argument, `every` and `schedule` of
their second (each name of an array). Names fold with the compiler's values
of imported constants; any other name is `destination_not_literal`. A SQL
string calling `graphile_worker.add_job(identifier, ...)` also publishes: the
identifier written as a quoted literal, or the value the enclosing call binds
to its `$N` or `?` parameter (`query(sql, [name, payload])`), folded. Not
read: `taskDirectory` task files (no untuned repository to check them on
gave a run with one), task objects spread in from elsewhere, and `add_job`
in `.sql` files. Rules `service-contracts.pg-boss-send`/`-work`,
`graphile-worker-add-job`/`-task` and `agenda-schedule`/`-define`. Untuned:
Spoke (graphile-worker) reads 25 tasks, 7 of 7 `addJob` sites and 3 SQL
`add_job` strings (one name bound through a parameter), each
linked to its task; elmo (pg-boss 12) links 7 workers and 7 sends, its
names imported from a workspace package stay unread; vincent-starter-app
(`@whisthub/agenda`) links its job's `define` and `create`.

Inngest events are read by the same module, broker `inngest`, the event name
as destination. A call scip-typescript resolves to the Inngest client's
`createFunction(options, trigger, handler)` consumes each trigger's `event`
(one object, an array, or the options' `triggers`; a cron trigger names
none), and each `waitForEvent(id, {event})` of the step tools its handler
is given (the handler parameter the index resolves to Inngest's `step`);
the client's `send(payload)` and the handler's `sendEvent(id, payload)`
publish each payload's `name` (one object or an array). Rules
`service-contracts.inngest-send` and `service-contracts.inngest-function`.
Untuned: changes-page reads its 9 functions and 9 of its 10 sends, each
linked to its function (the tenth sends a list built at run time, unread);
OpenStock links its 2 functions and its one send.

In-process event buses are read the same way, as message destinations of
their own broker; their events never leave the process, but a repository
with two services using one event name joins them, as for any broker.
EventEmitter2 (`eventemitter2`, the emitter NestJS's `@nestjs/event-emitter`
injects; `service_contracts/jobs/script_queues.py`): a call scip-typescript
resolves to `EventEmitter2#emit` or `emitAsync` publishes the event of its
first argument; `on`, `once`, `many`, `addListener` and the prepend forms,
and a method decorated with `@nestjs/event-emitter`'s `OnEvent`, consume it
(the decorated method is the listener). An array (one namespaced event,
split by the emitter's delimiter) is unread, a wildcard name a
`topic_pattern`. Rules `service-contracts.eventemitter2-emit` and
`-listener`. The TypeScript compiler's values now also fold a call of a
static method without parameters whose body only returns a constant
(`OrderPaidEvent.getName()`), as calls of such functions already
did; an instance method may be overridden, so it does not fold. Untuned:
ghostfolio links its 2 listeners to 13 emits.

A browser app's Redux store is an in-process bus too (broker `redux`,
`service_contracts/store_actions.py`), read in files of a package whose
nearest `package.json` depends on `redux` or `@reduxjs/toolkit`. The store's
reducers are the functions given to a call scip-typescript resolves to
Redux's `combineReducers`, `createStore` or `legacy_createStore`, or Redux
Toolkit's `configureStore` (its `reducer` option); an anonymous default
export imported by default (SCIP gives it no symbol) is found through its
module. An object literal's `type` property publishes an action of that
type, and a `case` under `switch (<x>.type)`, or `<x>.type === K`, inside a
reducer consumes it. The type is the folded text (a string, a string
constant or enum member), else the declaration scip-typescript resolves the
name to (`keyMirror({RECEIVED: null})` gives no string), so the creator
that builds the action and the reducers handling it meet whichever module
each imports the name through. Only types both a publisher and a consumer
name are kept, since most objects with a `type` are not actions. Not read:
Redux Toolkit's `createSlice`/`createReducer` (their types come from the
slice name), and reducers a custom registry combines. Rules
`service-contracts.redux-action` and `-reducer-case`. Untuned: the
RealWorld React/Redux example links 33 action types from its components
and middleware to the reducers handling them, goalert's web app its
`AUTH_LOGOUT`; `type` tests outside reducers (form fields, a service
worker's messages) add nothing. A type that is a property no declaration
names (`APP.INIT` of an object a helper builds from strings at run time) is
the declared object's symbol plus the property: the same property of the
same object holds the same value. Rocket.Chat's React Native app links 84
action types this way (3 without it).

The state those reducers build is read through slices (broker
`redux-state`, `service_contracts/store_slices.py`). `combineReducers({a: f,
b: combineReducers({c: g})})` gives `f` the slice `a` and `g` the slice
`b.c`; a reducers map (an object literal of names, bound or exported) nests
the same way when it holds a combined reducer, so a map merged into the
store at run time still names its keys. Values follow the declaration
scip-typescript resolves them to (an anonymous default export through its
module); a map no other holds is a root. A selector is a function given to
react-redux's `useSelector` or `connect`, or reselect's or Redux Toolkit's
`createSelector` inputs, resolved by SCIP (DefinitelyTyped `@types/`
declarations count as their package) or, for a library without types, by
its named import; in TypeScript also any function whose first parameter has
the type such a function annotates its state with, and functions given to a
variable that holds the hook (`const useAppSelector: TypedUseSelectorHook<S>
= useSelector`). A property chain on a
selector's state parameter consumes the longest slice its path starts with;
the reducer publishes its slice. Destinations are `<package dir>:<path>`,
since each package builds its own store, and only slices both written and
read are kept. Untuned: the RealWorld example links its 8 slices to 20
reads in `mapStateToProps`; Rocket.Chat's app 27 slices to 353 reads, 253
of them through its `useAppSelector` alias of `useSelector` (a variable
initialised with the hook, or with its `withTypes()`, is the hook too);
goalert's one selector is never used, and adds
nothing. Not read: custom reducer registries.

Slices are written and read field by field. A reducer's cases (the reducer
function itself, or a Toolkit slice's case reducers and `addCase`,
`addMatcher` and `addDefaultCase` callbacks) publish `<path>.<field>` for
each field of the state they are given that they assign, update, delete or
change in place with an Array, Map or Set method (`state.items.push(x)`),
and for the keys of a returned object that spreads the state
(`{...state, open: true}`); any other new state they return (a computed
key, `action.payload`, the initial state) publishes the whole slice there.
A selector chain longer than its slice (`state.users.me.id`) reads the
field (`users.me`). A site writing or reading a whole slice stands for
every field and nested slice of it that the other sites name, and a case
handling an action without a field write that was read writes the whole
slice on its first line. Each action consume site carries the lines of
the code that handles it (`scope` on CONSUMES: a switch case with the cases
falling into it, the branch an `x.type === T` test guards, a case
reducer): the blast radius walk entering a reducer through an action
follows only what that code publishes, so `users/setMe` reaches the readers
of `users.me` and `users.loggedIn`, not every reader of `users`. A
`createAsyncThunk(P, creator)` publishes `P/rejected` with the lines of
`creator` as its `scope` (a failure anywhere in it rejects), and
`P/fulfilled` with `value_lines`: the lines whose values reach its returns
(`return {team}` after `const [me, team] = await Promise.all([...])` carries
`getTeam()`'s line, not `getMe()`'s). Untuned: RealWorld's classic reducers
(`return {...state, redirectTo: '/'}`) write the fields each case lists;
on focalboard the blast radius of `OctoClient.getMe` falls from 111 to 58
places, its component noise gone (see the walk's publish rule) and its
start-up thunk reaching only the error slice it fails into.

Redux Toolkit generates action types (`store_actions.Toolkit`, read in files
importing `@reduxjs/toolkit`): `createSlice({name: N, reducers: {K: f}})`
handles `N/K` in `f` and makes its creator (`slice.actions.K`, usually
destructured and exported), `createAction(T)` makes one of type `T`, and
`createAsyncThunk(P, ...)` a thunk dispatching `P/pending`, then
`P/fulfilled` or `P/rejected`. A call of a creator or thunk publishes its
types (broker `redux`, so a classic reducer's `case 'N/K':` meets it too);
a slice's case reducer, and a `builder.addCase(creator, ...)` or
`{[creator]: f}` in a slice's `extraReducers` or in `createReducer`,
consume them. Calls are resolved through SCIP to Redux Toolkit, in every file of the package (one importing `createSlice` through a module of its own is read too), and through names an app binds to a Toolkit function (`const createAppSlice = buildCreateSlice(...)`, or a plain alias); a slice's
`reducer` (`slice.reducer`, or `export const {reducer} = slice`) placed in
the store gives the slice its store key, also when the module exports it as
its default (`export default slice.reducer`) and the store imports that
default: a default import names the module's default export, since
scip-typescript resolves it to the library's `Slice#reducer` property
instead (untuned: the TypeScript Redux essentials app's `auth` and
`notifications` slices, unread before). scip-typescript gives a
destructured export, and an import renamed with `as`, only a local symbol,
so both readers follow such names through the module's export of that name;
local symbols are never compared across files (they repeat in every
document, and matching them linked a zustand store's `current.server` to a
Redux slice before). Untuned: focalboard's web app links 45 action types
(92 dispatches to 50 case reducers) and its 16 slices to 59 reads.

Socket.IO (broker `socket.io`, the same module) carries events between a
browser and a server, or between servers: a call scip-typescript resolves
to `emit`, `emitWithAck` or `serverSideEmit` of `socket.io`'s `Socket`,
`Namespace`, `Server`, `BroadcastOperator` or `RemoteSocket`, or of
`socket.io-client`'s `Socket`, publishes the event of its first argument;
`on` and `once` (the server's `StrictEventEmitter`, the client's
`@socket.io/component-emitter`) consume it. Socket.IO's own events
(`connect`, `connection`, `disconnect`, `connect_error`, `disconnecting`,
and the client manager's `open`, `close`, `error`, `ping`, `packet`,
`reconnect*`) are skipped; namespaces are not told apart. Rules
`service-contracts.socket-io-emit` and `-listener`. Untuned: outline links
32 of the 57 events its web app listens to to the server's emits (the
others are emitted with `event.name` where the name's type is a union of
several events, unread); uptime-kuma links 20 server-to-browser events,
while its browser's emits (an untyped `let socket` in JavaScript) and the
server handlers given an untyped socket stay unread. An event name a
parameter gives (a helper wrapping `emit`, `on` or a queue call) takes each
value the helper's callers pass, in Python through scip-python's calls and
in JavaScript and TypeScript through the compiler's, or, for a method called
from another class (an injected repository's `clientSend(event, ...)`),
through the calls scip-typescript resolves to it. immich: 0 of its
server's emits were read (all go through such helpers); now 36 are, linking
17 events to the web app's listeners.

Python servers and clients join the same events
(`service_contracts/brokers/python_sockets.py`, broker `socket.io`), so a browser's
`emit` links to a Python handler: a call scip-python resolves to `emit` or
`call` (the event of the first argument) or `send` (the `message` event) of
python-socketio's servers, clients, namespaces and client managers (the
classes the library documents, listed by name, with the bases that declare
their members; the admin instrumentation and test client are not among
them) or of Flask-SocketIO's `SocketIO` and `Namespace`, or to Flask-SocketIO's `emit`
and `send` functions, publishes; a function decorated with their `on(event)`
or `event` (the function's name is the event), a handler given to
`on(event, handler)`, and an `on_<event>` method of a class deriving from
one of their `Namespace` classes consume. Untuned: open-webui links 9 of
its 23 events across Python and TypeScript (the browser's `heartbeat`,
`user-join` and `ydoc:*` to the Python handlers, the server's `events` to
four TypeScript listeners); the rest are emitted from Svelte components,
which this reader does not open, or through a server object held in an
untyped attribute or parameter. chainlit links all 14 events its TypeScript
client emits to the Python handlers; its server's own emits go through a
function stored on the session at connect time, unread.

Django and blinker signals (`service_contracts/brokers/python_signals.py`, brokers
`django-signal` and `blinker`): the signal object is the destination, named
by the dotted path of the name it is bound to (`shop.signals.order_paid`).
A call scip-python resolves to the library's `Signal.send` (Django's
`send`, `send_robust`, `asend`, `asend_robust`; blinker's `send`,
`send_async`) publishes; `Signal.connect`, blinker's `@signal.connect` and
Django's `@receiver(signal)` (or a list of signals) consume, the decorated
function being the receiver. Signals the library itself defines (Django's
model signals, which the ORM sends) are not read, nor a receiver that is
not a bound name. Rules `service-contracts.django-signal-send`/`-receiver`
and `blinker-send`/`-connect`.

Go job queues are read from go/types facts as the brokers above are. asynq
(`github.com/hibiken/asynq`): `asynq.NewTask(type, payload)` and
`NewTaskWithHeaders` publish a job of that type (gofacts reports these
package functions' first argument), and `HandleFunc`/`Handle(type, ...)` on
its `ServeMux` consume it, matched exactly (the mux also matches by
prefix, which is not read). machinery (v1 and v2): a `tasks.Signature`
literal's `Name` publishes, `Server.RegisterTask(name, function)` consumes.
Brokers `asynq` and `machinery`; rules `service-contracts.asynq-new-task`,
`asynq-handle`, `machinery-signature`, `machinery-register-task`. A type
passed in from a caller of a wrapper is not read: shellhub and convoy wrap
both sides behind their own queue interface, so theirs stay unread
(convoy: 10 enqueue and 4 handler sites, each `publish`/`consume:destination_not_literal`).

River (`github.com/riverqueue/river`) jobs are keyed by their kind, which
River takes from the job arguments' `Kind()` method. gofacts emits a
`constant_method` fact for every method with no parameters whose body is a
single `return` of a constant string, so the kind of an arguments type is
known wherever go/types sees the type. `river.AddWorker[T]` and
`AddWorkerSafely[T]` consume the kind of their type argument
(`service-contracts.river-worker`); `Client.Insert` and `InsertTx` publish the
kind of their arguments' static type, and an `InsertManyParams{Args: ...}`
literal publishes the kind of its `Args` value (`service-contracts.river-insert`),
broker `river`. An arguments type without a constant `Kind()` is left as
`destination_not_literal`. `NewPeriodicJob(schedule, constructor, opts)`
publishes the kind of each job its constructor returns: gofacts gives the
static type of every `return`'s first result in a function-literal
constructor (a named constructor function is unread). goalert links all 9 of
its periodic jobs.
Validated on three untuned repos: google-maps-scraper (6 workers, 4 inserts
linked), goalert (14/14 workers, all 4 non-periodic insert sites linked) and
bcda-app (4 kinds, 7 consume and 3 publish sites).

Temporal (`go.temporal.io/sdk`) task queues are read the same way, broker
`temporal`. `worker.New(client, taskQueue, options)` consumes its task queue
(gofacts reports this function's first two arguments); a
`client.StartWorkflowOptions`, `workflow.ChildWorkflowOptions` or
`workflow.ActivityOptions` literal whose `TaskQueue` element is set
publishes to that queue (go/types names the type, so aliases in `client`
and `workflow` of the SDK's `internal` types match). A child workflow or
activity without `TaskQueue` runs on its parent's queue and adds nothing.
Rules `service-contracts.temporal-task-queue-send`, `temporal-worker`.
Untuned: monoid links `DOCKER_RUNNER_QUEUE` (1 worker, 3 starts),
rocketship `test-workflows` (1 worker, 4 starts); csghub-server links one
worker, and its other workers are created behind its own `NewWorker`
wrapper, whose queue argument comes from callers and stays unread.

In Python (`temporalio`, service_contracts/temporal_queues.py) every SDK call
that names a task queue takes it as a `task_queue` keyword, and scip-python
names that keyword as the parameter of the callable it resolves the call to:
`Worker`'s constructor consumes the queue, every other callable
(`Client.start_workflow`/`execute_workflow`, `workflow.execute_activity` and
its forms, `start_child_workflow`, `continue_as_new`,
`ScheduleActionStartWorkflow`, ...) publishes to it. For an overloaded
callable whose keyword scip-python leaves unnamed, the temporalio class or
function the call resolves to names it. In TypeScript and JavaScript the
queue is a `taskQueue` property of an options object, and scip-typescript
names it as the property of the options type an `@temporalio/*` package
declares: `@temporalio/worker`'s `WorkerOptions` consumes, every other one
(`WorkflowOptions`, `ActivityOptions` given to `proxyActivities`, child
workflow and schedule options) publishes. A `taskQueue` of any other type is
not read. Same broker `temporal` and rules as Go, so a starter in one
language and a worker in another link.

Watermill (`github.com/ThreeDotsLabs/watermill` and its Pub/Sub modules,
`watermill-kafka`, `watermill-amqp`, `watermill-sql` and the rest) is read
the same way. Every Pub/Sub implements `message.Publisher` and
`message.Subscriber`, so a call go/types resolves to `Publish(topic,
messages...)` or `Subscribe(ctx, topic)`, on the interface or on a Pub/Sub's
own type, publishes to or consumes that topic; a `message.Router` handler
consumes its subscribe topic (`AddHandler`, `AddNoPublisherHandler`,
`AddConsumerHandler`) and publishes its results to `AddHandler`'s publish
topic, the fourth argument (gofacts describes it for that method alone). The
CQRS component's buses are left out: their topic is generated from the
message's name. A topic is Watermill's own name, which each Pub/Sub maps to
its broker in its own way (a Kafka topic, an AMQP exchange and queue, a SQL
table), so the destination's broker is `watermill`: it does not meet a
Kafka topic of the same name written by another client, and two Pub/Subs of
one program that reuse a topic name share the destination. Rules
`service-contracts.watermill-publish` and `watermill-subscribe`. Untuned:
Watermill's own examples (one repository of 34 small modules) give 85
links; the realtime feed's producer publishes `posts_published`, which the
consumer's two handlers read, one publishing `posts_count`.

Dapr pub/sub is read from its SDKs in Python, JavaScript and Go
(`extract_python_dapr`, `extract_javascript_dapr`, and `extract_go` for the
Go SDK). Every Dapr publish and subscription names a pub/sub component and
a topic, so the destination is `component/topic` of broker `dapr`, which
meets across languages: a Go publisher and a Python subscriber of
`orderpubsub/orders` share it. Publishing: Python `publish_event(s)`
(`pubsub_name`, `topic_name`) on a name every assignment or `with ... as`
in the file binds to `DaprClient` (sync or `dapr.aio`); JavaScript
`X.pubsub.publish(Bulk)(pubsub, topic, ...)` on a name or `this.NAME`
bound to `new DaprClient` from `@dapr/dapr`; a Go call go/types resolves to
`PublishEvent`, `PublishEvents` or `PublishEventfromCustomContent` of the
go-sdk `client` package. Subscribing: Python `@app.subscribe` on the gRPC
`App` (`pubsub_name`, `topic`) or the FastAPI or Flask `DaprApp` (`pubsub`,
`topic`), and the streaming `subscribe(_with_handler)` on a `DaprClient`;
JavaScript `X.pubsub.subscribe` on a `DaprServer` or `DaprClient`, and
`subscribeWithOptions`, `subscribeToRoute`, `subscribeBulk` on a
`DaprServer`; a Go `common.Subscription` (what `AddTopicEventHandler`
takes) or `client.SubscriptionOptions` (the streaming `Subscribe`) literal.
Subscriptions declared outside the SDK (a `Subscription` YAML resource, or
the JSON an app returns from `/dapr/subscribe`) are not read yet. Rules
`service-contracts.dapr-publish` and `dapr-subscribe`. Untuned: the
dapr-quickstarts `pub_sub` sample links its Python, JavaScript and Go
publishers and its three SDK subscribers on `orderpubsub/orders`; the
SDKs' own examples give 5 publishes and 7 subscriptions (Python), 5 and 6
(Go), 8 and 5 (JavaScript), every one checked against the source, and the
topics they read from arguments or the environment are unread
(`destination_not_literal`).


A background job of a Python task queue is a destination named by the job,
of broker `celery`, `rq`, `dramatiq` or `huey` (`service_contracts/jobs/python_jobs.py`).
A worker runs the function registered under the job's name, and code
anywhere, often another service, enqueues it by that name; one model covers
each library, whose documented API says which decorator declares a job, its
name, and which calls enqueue it. Celery: `@app.task` and `@shared_task`,
named by their `name` keyword or `<module>.<function>`, enqueued by
`delay`, `apply_async` and the signatures `s`, `si`, `signature` on the task,
or by `app.send_task(name)`. RQ: `@job(queue)`, enqueued by `delay`, and any
function given to `Queue.enqueue`, `enqueue_call`, `enqueue_in` or
`enqueue_at` (or its dotted name there), named `<module>.<function>`.
Dramatiq: `@actor`, named by `actor_name` or the function's name, enqueued by
`send` and `send_with_options`. Huey: `@huey.task`, `@huey.periodic_task`,
`@huey.context_task` and `huey.contrib.djhuey`'s task decorators, named
`<module>.<name keyword, else the function's name>` (Huey's registry key),
enqueued by calling the task itself (a Huey task, called, enqueues rather
than runs; `call_local` runs it and is not read), `schedule` and the
signature `s`. Which decorator, method and function a call
names is the scip-python index's answer (the symbol at the decorator, at the
method, at the job reference), never the text, and a function's module is
the one scip-python names it by. The worker's function consumes; the
enqueueing call publishes. Rules `service-contracts.<library>-job` and
`service-contracts.<library>-enqueue`. A job name that is not a constant is
`consume:job_name` or `publish:destination_not_literal`. Class-based Celery
tasks and a project's own decorator wrapping a library's are not read.
scip-python names some decorated functions after the type their decorator
returns (`` `celery.app.task`/f# ``): that symbol still keys the job, and its
module is the file's own, from the deepest import root holding it. Untuned
repositories: paperless-ngx (Celery, `@shared_task`) has 26 tasks and 42
enqueue sites, every one linked to its task (17 task names enqueued, none
without a worker); fastapi-celery links its one `delay` to
`@celery.task(name=...)`; redash links `Queue.enqueue(execute_query)` to
the function, while its own `@job` wrapper around RQ's is not read.
Huey, untuned: Hawkeye links 3 of its 5 tasks (2 are periodic, which nothing
enqueues) through 3 calls and a `schedule`; filewizard links 8 tasks through
19 calls; brightsky links its `process` task.

A job method called on a parameter (`task.apply_async(...)` inside
`def enqueue(task, ...)`, or inside a closure there) publishes the jobs the
callers pass for that parameter: the call sites come from the SCIP index,
each argument that resolves to a job of a library with that method is
enqueued there (`argument_from` names the caller's line), and an argument that
is itself a parameter is followed up to three helpers out. Untuned: ocpdb
(`celery_helper.delay(task, ...)`) 0 to 2 publishes, goatza-backend
(`enqueue` to a closure to `_dispatch` to `apply_async`) 28 to 56.

Celery beat, the scheduler Celery ships, enqueues the tasks of its schedule
by name, so each entry of the `beat_schedule` setting publishes, broker
`celery`, the task its `task` names (client `celery-beat`, rule
`service-contracts.celery-beat-schedule`). The setting is read under the
names Celery reads it by: `beat_schedule`, the old `CELERYBEAT_SCHEDULE`, and
`<NAMESPACE>_BEAT_SCHEDULE` for each literal `namespace` a call scip-python
resolves to the app's `config_from_object` or `config_from_envvar` gives
(Django's `CELERY_BEAT_SCHEDULE`); a module or class body assigns it, whole
or one entry at a time (`SCHEDULE["key"] = {...}`), or the code sets the
app's `conf.beat_schedule` or calls `conf.update(beat_schedule=...)`. A
schedule built at run time, or an entry whose task is not a constant, is
unread (`destination_not_literal`). `add_periodic_task(schedule, task.s())`
needs nothing new: the signature already enqueues. Untuned: froide (a
django-configurations class attribute) links all 10 entries to their tasks,
squest its 2 conditional entries; paperless-ngx builds its schedule in a
function, unread.

Django-Q (broker `django-q`, `service_contracts/jobs/python_jobs.py`) has no
decorator: its cluster runs any function, named by its dotted path, as RQ
does. A call scip-python resolves to `django_q.tasks`' `async_task`,
`schedule` or `async_iter`, the `AsyncTask` class, or a row of its
`Schedule` model (`Schedule(...)`, `Schedule.objects.create`,
`get_or_create`, `update_or_create` and their `defaults`) publishes the
function its `func` refers to or names, and its `hook`, which the cluster
runs with the task's result; that function consumes. Rules
`service-contracts.django-q-enqueue` and `-job`. A job named by a dotted
name, for Django-Q and RQ (`q.enqueue("pkg.tasks.archive")`), is the
module-level function scip-python names by that path, or the one that
module imports under that name (`from .emails import send` makes
`pkg.tasks.send` the function in `pkg.emails`); one function keeps one
name. Untuned: vas3k.club links all 49 `async_task`/`schedule` sites to
their 32 functions, Archery all 23 (8 functions, hooks included);
ChiefOnboarding links 19 of 21, the 2 others named in old migrations by
module paths that no longer exist.

arq (broker `arq`) has no decorator: a worker runs the functions it is
given. `func(f, name=...)` names one by its `name` keyword, else by the
function's name, and so does a bare function in a worker's `functions` list:
the `functions` keyword of arq's `Worker` (the index resolves the keyword to
arq's parameter), or the `functions` attribute of a worker settings class,
arq's documented way to give the `arq` command its worker's keywords (a class
whose body references arq; a list bound once at module level is followed).
`ArqRedis.enqueue_job(name)` (or `function=`) enqueues by name. For every
library, a job name built from parameters of the function around the
enqueue (a helper each caller passes the job's name to) takes what each call
of that function passes, as the scip-python index resolves the calls
(`indexed_calls`), like request URLs. Python constant folding also reads a
class attribute through a class with no base but `object` (`Names.SEND`),
bound once in the class body to a fixed text and never assigned again
there; an Enum member or an attribute read through an instance is not
folded. A call of a module-level function the index resolves takes the
value the function returns when its last statement is its only `return`:
statements before it (a guard raising on a bad argument, a local name)
are followed, so `"/api/cases/" + case_id` after an id check still gives
`/api/cases/{?}`. Untuned repositories: dograh's 9 worker functions (a settings class
mixing `func(...)` and bare functions) all link to the 9 job names its
`enqueue_job(FunctionNames.X, ...)` helper is called with across 12 files;
LongParser's 6 settings-class functions are read and the 2 job names its
queue backend's `enqueue(task_name, ...)` method is called with through a
typed receiver link, while the 2 calls through an abstract backend attribute
and the enqueue on the worker's `ctx["redis"]` dict stay unread.

taskiq (broker `taskiq`): `@broker.task` on any broker (the index resolves
the decorator to taskiq's `AsyncBroker.task`, whatever subclass or
third-party broker the object is) declares a task named by its first
argument or `task_name` keyword, else `<module>:<function>`, as taskiq names
it; `broker.register_task(f, task_name)` does the same. `task.kiq(...)`,
`task.kicker()` and `task.schedule_by_time`/`schedule_by_cron` enqueue it,
and `AsyncKicker(task_name, broker, labels)` enqueues by name. A task method
called on a task the index cannot name (a parameter, an item of a list) is
`publish:destination_not_literal`. Job declarations are read in every Python
file of a repository that uses a task queue library: a task is often
declared on a broker or app another module builds, in a file that never
names the library (Celery's `@app.task` after `from .celery import app`
too). Untuned repositories: aiogram_bot_template's 4 tasks and its 3
enqueues (`kiq`, `schedule_by_time`) link; overfast-api's 8 tasks are read,
and its one `AsyncKicker(task_name, ...)` stays unread because its
`enqueue` method is only called through a port interface; FastAPI-boilerplate
links `email:send` both ways and reads its scheduled `prune_usage`;
WorkflowAI's 35 tasks are read, and its 3 `job.kiq(event)` calls on tasks
taken from an event's job list are unread.

Procrastinate (broker `procrastinate`): `@app.task` and a blueprint's
`@task` declare a task named by its `name` keyword, else
`<module>.<function>`; `defer`, `defer_async` and `configure(...).defer`
enqueue it, and `app.configure_task(name)` enqueues by name (scip-python
sometimes names procrastinate's package after the workspace; the module
path `procrastinate.` still says which library it is). saq (broker `saq`):
a worker runs the functions given to saq's `Worker(functions=...)` or the
`"functions"` entry of a settings dictionary (saq's documented way to give
the `saq` command its worker) in a file that references saq, named by the
function's name or by the name of a `(name, function)` pair;
`Queue.enqueue(name)` and `Queue.apply(name)` enqueue by name. A job name
written as another module's constant (`name=settings.TASK_NAME`) now folds
in declarations too. Untuned repositories: vorarbeiter (Procrastinate) reads
its 18 tasks, 7 of them named by another module's constants, and links 15 of
them to the enqueues through its `defer_job(task, ...)` helper and
`configure_task(TASK_NAME)` calls; the other 3 are periodic. phaze (saq)
reads 21 worker functions and 4 enqueues by name; its other enqueues go
through queues typed `Any` or taken from the worker's `ctx` dictionary, so
the index resolves no `enqueue` there and they are not read. crossbill-web (saq)
reads its 3 worker functions and links the one enqueue written by name.

A FastStream service (`service_contracts/faststream_brokers.py`, rules
`service-contracts.faststream-subscriber` and `faststream-publish`) has the
same API on every broker it supports: `@broker.subscriber(...)` consumes,
`@broker.publisher(...)` publishes what the function returns, a
`broker.publisher(...)` object's `publish` sends, and `broker.publish`
(`publish_batch`, `request`) sends one message. The arguments name Kafka
topics (`faststream.kafka`, `faststream.confluent`), NATS subjects, Redis
channels, lists (`list=`) or streams (`stream=`), or RabbitMQ queues,
exchanges and routing keys, written as text or as schema objects
(`RabbitQueue`, `RabbitExchange`, `PubSub`, `ListSub`, `StreamSub`) inline
or bound once to a name. A RabbitMQ queue consumes `/queue` and, bound to
an exchange, `exchange/key` (its routing key, else its name); a publish
goes to `exchange/key` with the default exchange empty. A fanout exchange
ignores keys, so its queues and publishes meet at `exchange/`; a headers
exchange (`consume:headers_exchange`) and a binding key with `*` or `#`
(`key_pattern`) are counted as unread. A FastStream router built with a
prefix (its first argument, or `prefix=`) prefixes its names (the FastAPI integration's prefix is
the HTTP one and is not). Which call, broker and object a name refers to is
the scip-python index's answer, in any module. A Kafka subscriber by
`pattern=` is `consume:destination_not_read`. Untuned repositories: two
FastAPI services (orders and products) over RabbitMQ link both ways
(`order_created` from orders to products, `order_items_reserved` and
`order_items_unavailable` back); a notification service links its
`@publisher("notifications.email")` handlers to its email subscriber; an
aiogram bot's subscriber links to the FastAPI service publishing to it;
FastStream's own examples and docs give 113 consumed and 80 published
destinations on all four brokers, 61 published ones with a consumer (the
rest are examples of a publisher alone, or meet topic-exchange patterns),
router prefixes and fanout exchanges included.

A Faust stream processor (`service_contracts/faust_streams.py`, rules
`service-contracts.faust-agent` and `faust-send`) consumes Kafka topics in
agents. As Faust documents it, `app.topic(*names)` describes topics,
`@app.agent(channel)` consumes a topic, a topic name, or, given no channel,
the agent's own topic `<app id>-<agent name>` (the `name` keyword, else
`<module>.<function>`), and `sink=[...]` publishes what the agent yields.
Sends are `send`/`send_soon` on a topic, `app.send(channel)`, and an
agent's `send`, `cast`, `ask`, `ask_nowait`, `send_soon`, `map`, `kvmap`,
`join` and `kvjoin`. A table from `app.Table(name)` (or `GlobalTable`,
`SetTable`, `SetGlobalTable`) publishes each write (`table[key] = value`,
`+=`) to its changelog topic: `changelog_topic=`, else
`<app id>-<name>-changelog`. Which call is Faust's and which topic or agent a name
refers to, in any module, is the scip-python index's answer; the broker is
`kafka`, so an agent meets any other Kafka client of the same topic. A
`pattern=` topic is `consume:channel_not_read`; `app.channel()` is in
memory and has no destination. Faust must be installed for the index to
resolve its API; a project whose dependencies the indexer does not find
gets no Faust sites. Untuned repositories: grillazz/fastapi-faust links the
FastAPI service's `events.send` to the worker's agent; faust-streaming's
examples give 32 agents and 34 sends (including six table changelogs and
cross-module sends such as the FastAPI project's timer to its agent), with
the topics named from configuration counted as unread; a Udacity streaming
project's agent consumes `postgres-stations` and its table writes publish
`transformed-stations`; Speccy-Rom/async_microservices_kafka_faust's four
services read their topic names from YAML through their own loader, so
their six sites are `destination_not_literal`.

A kafkajs topic given as a regular expression is `consume:topic_pattern`.
A `Kafka` may also be a name typed `Kafka` (a parameter `kafka: Kafka`,
say).

A client the file binds no name to (a `Producer` passed to a constructor
and kept in a field, a `Consumer` a helper in another package returns, a
`Channel` parameter) is read when the scip-typescript index resolves the
called method to the library's client type: kafkajs `Producer` (its
`Sender` and `Transaction` types declare `send` and `sendBatch`) or
`Consumer`, amqplib `Channel` or `ConfirmChannel` (the library's own
typings or `@types/amqplib`). The site takes the `-symbol` variant of the
client's rule (`service-contracts.kafkajs-send-symbol`, say). A method of
any other type with the same name is not a client call.

#### Values passed to a wrapper function

Services often wrap a send, a subscribe or an HTTP request in a function that
takes the destination or URL as a parameter (`publishEvent(topic, payload)`,
`api(path, options)`), so it is fixed only where the function is called
(`script_constants.ScriptCalls`, `fold_through_calls`). This covers every
JavaScript/TypeScript messaging client (kafkajs, amqplib, the STOMP clients,
NestJS `ClientProxy`) and every JavaScript/TypeScript HTTP client site
(fetch, axios, superagent, request, `$http`, Angular `HttpClient` and
`httpResource`, WebSocket and SockJS handshakes). When the destination, URL
or method at a site is built from parameters of the module-level function
around it (a `function` declaration, a top-level `const` whose value is
the function, or a member of an object literal a top-level `const` holds,
`const requests = { get: url => ... }`) that the function never assigns
again, the site takes,
instead, each value a call of that function passes:

- **Calls.** Calls in the function's own module, and in modules that import
  it by name (`import { publishEvent as send } from './broker'`) or as a
  namespace (`ns.publishEvent(...)`), resolved as for constants across
  modules. An import through modules that re-export the function
  (`export { publishSafe as publish } from './kafka/producer'`, `export *
  from './kafka/consumer'`, up to eight) reaches it too: a shared package's
  index re-exporting its helpers. A workspace package whose entry names its
  source (`"exports": {".": "./src/index.ts"}`, run from source and never
  built) resolves to that file without an install (helio, elmo,
  micro-service, ADITISONIC: Temporal task queues, pg-boss queues, HTTP
  calls and Kafka topics given by the services that call the shared
  helpers). A member of an object literal takes `holder.key(...)` in its own
  module and `local.key(...)` where the holder is imported by name. A local
  name that shadows the function is not a call of it. A
  class method (not static, not an accessor) takes the calls
  `this.method(...)` in its own class body, where `this` is the instance:
  directly in a method or in an arrow function, not in a plain `function`
  or a nested class (`private getProducts(url)` of an Angular service). An
  instance field holding an arrow function or function expression
  (`doFetch = async (url, options) => ...`, not `static`) is a method the
  same way. An awaited call with type arguments (`await this.doFetch<T>(url,
  options)`) is read as the call it is. A `fetch` whose options are a
  helper's parameter takes the `method` each caller's options literal
  gives, and `GET` when that literal has no `method`. The same holds when
  the options reach `fetch` copied: spread into a literal (`fetch(url,
  {...options, signal})`, the last part setting `method` wins), through a
  name bound once to such an object that no code writes a property of by
  that name, or through a `this.method(...)` returning one (`fetch(url,
  this.getOptions(options))` with `const copy = {...options}; return
  {...copy, headers}`). A part that is not known leaves the method unknown
  rather than `GET`. An options object bound to a name before the call
  (`const request = {method: 'post', body}; this.doFetch(url, request)`)
  passes its literal like an inline one. With the SCIP index, a field
  holding a function (`post = (path, data) => this.fetch(path, 'POST')`)
  also takes the calls on instances elsewhere (`client.post(...)` in another
  module), as a method does. A function bound to a name inside another
  function (`const apiCall = async (url, options) => ...`, also given first
  to a callback wrapper such as `useCallback(fn, deps)`, whose result calls
  it with the same arguments) takes its calls in that function and, through
  the index, the calls of the object property it is handed out as (`{
  apiCall }` given to a React context or returned by a hook, called after
  `const { apiCall } = useAuth()`). A call of a wrapper's result or of a
  conditional (`(again ? retry(send) : send)(url, init)`) is a call of the
  function the wrapper is given first, and of each branch. Options a helper
  fills in (`opts = opts || {}`, `??`, `||=`, `??=` as a statement of its
  own body) keep what the caller passes, and the fallback when the caller
  leaves them out; options copied without some keys (`const { headers,
  ...rest } = opts; fetch(url, { ...rest })`) keep the other keys. A
  function reached any other way (a subclass or another object calling the
  method, a default-exported object's member, a value passed around) is not
  followed.
- **Values.** Each argument is folded in the calling module, with its own
  constants; arguments after a spread are unknown. An argument the call
  leaves out takes the parameter's default (`method = 'GET'`). An object
  literal argument with fixed keys gives its properties to `options.key`,
  and `options.key ?? fallback` (or `||`) takes the fallback when the
  literal has no such key (`api(path, { method: 'POST' })`,
  `options.method ?? 'GET'`). A destructured parameter (`send({ method,
  path })`) takes the literal's property, or the pattern's default. A
  parameter written without parentheses (`url => ...`) is a parameter too.
- **Values the helper's own code settles.** A field the class constructor
  assigns once (`this.baseUrl = options.baseUrl || '/api'`, assigned nowhere
  else and declared without an initializer) holds that value; built from
  the constructor's parameters, it takes what the module's own `new
  Client(...)` calls pass, when the module does not export the class (so
  nothing else constructs it) and they all give one value. A parameter a
  call passes as undefined (one its own caller leaves out) takes its
  default. A variable declared without a value (`let modifiedPath;`) is
  still undefined where every assignment before the read sits in a branch
  the read is not in, or under an `if` the folded values decide against
  (`if (method === 'GET')` with the method `POST`), so `modifiedPath ||
  path` is the path. An `if`/`else` whose condition the folded values
  decide runs one branch: a known string compared, tested with
  `startsWith`/`endsWith`/`includes`, or matched by a regex literal
  (`path.match(/^http/)`, `/re/.test(path)`; text with unknown parts only
  for a plain pattern anchored at the start, by its known start).
- **Levels.** An argument that is itself built from parameters of one
  function around the call takes, in turn, what calls of that function pass,
  up to three levels (`api.get('articles')` → `get(path)` →
  `send({ method: 'GET', path })` → `fetch`); `argument_from` names the
  outermost calls. Only the arguments the value reads are followed out: a
  call that fixes them (`progress(room, 'started')` for an event read from
  the second parameter) gives the value itself, however many of its other
  arguments are unknown, so `argument_from` names that call and not the
  callers of the function around it.
- **Members a subclass gives.** A base class may read a member it leaves
  to its subclasses: `this.topic` declared `abstract`, declared without an
  initializer, or not declared at all (JavaScript), or Python `self.topic`
  that the class body only annotates (`topic: str`) or never assigns, with
  nothing in the class assigning `<object>.topic`. Such a member is treated
  like a parameter of the class: each concrete subclass the SCIP index
  resolves as extending it, at any depth (through re-exports and path
  aliases; without an index, JavaScript/TypeScript subclasses in modules
  importing the class by name or as a namespace), gives the value of the
  nearest field initializer (`topic = TOPICS.ORDERS`) or class-body
  assignment (`topic = "orders"`) from the subclass up, folded in the
  subclass's module. A subclass that assigns the member through `this` or
  `self`, or declares it as a constructor parameter property, gives none.
  `argument_from` names the subclass declaration, where the edge starts.
  Go has no inheritance; its dispatch through interfaces is the call
  graph's.
- **Edges.** One site is added per distinct value, with `argument_from`
  listing the calls (`file:line`) that give it. A message site takes rule
  `service-contracts.destination-argument` (its own rule is kept as
  `site_rule`); an HTTP request keeps its path-matching rule and gains
  `argument_from`. The edge (REQUESTS, PUBLISHES, CONSUMES) starts at the
  function or method around each of those calls, at that call's `line`,
  the helper making the call kept as `sent_through` (its line
  `sent_line`): a request every client method sends through
  one `doFetch(url)` is each method's own, so a route reaches its callers
  and not every caller of the helper (on mattermost's webapp client, two
  routes reached the same 1,353 places through `doFetchWithResponse`). A call that leaves the value as unknown as before is not
  listed; a call passing unknown text adds an unread site, and a function
  that no call reaches keeps its site unread as before.

| Repository | Wrapper calls | Outcome |
|---|---|---|
| 19EB/microservices-base-kafka `9facb7f` (labelled corpus) | 6 `KafkaPublish(kafka, 'x-topic', ...)` in 3 services | 6 of 6 labelled links, none wrong (none before) |
| simbolmina/nodejs-microservices-demo `7734f36` | 8 `publishEvent('...')` in the same module | 6 topics read from the 8 calls, all correct. A 9th call through a default-imported object passes a parameter, so it would be unknown anyway |
| Rabin18Glan/gantabya `f90b2bc` | 2 `produceEvent('trip-events', ...)` in a controller | The send takes `trip-events` and meets the consumer |
| Yash-op7/Distributed-Payments-Processing-System `8e4a6f5` | the only call is commented out | Unread, as before |
| Dario213987/TPE-TicketYa `cdf3173` (front end) | 36 `api<T>(path, { method, body })` calls of one fetch helper | 32 requests linked to the right Spring route and method, all checked by hand (none before). The other 4 append a query string built at run time; since a built query string may close the path they link too (`/api/devoluciones`, `/api/eventos`, `/api/lugares`, `/api/tickets/mis-entradas`, each the GET list route) |
| outline, documenso, umami, immich, gin-vue-admin (untuned) | no request sent through an instance field helper | Unchanged (62, 67, 15, 9 and 208 request facts, the same as before) |
| mattermost webapp `c4eb22c` (Client4) | 517 requests through `doFetch` → `doFetchWithResponse` → `fetch(url, this.getOptions(options))` | Method known for 515 (445 were unknown: 387 parked as ambiguous among the routes of their path) |
| darbyluv2code/fullstack `e8832ee` (45 copies of an Angular `ProductService`) | `this.getProducts(searchUrl)` twice per copy | Each copy's `GET {?}` becomes the two Spring Data REST search URLs (`/api/products/search/findByCategoryId?id={?}`, `.../findByNameContaining?name={?}`), 90 in all, every one the URL the caller builds. They stay unresolved because Spring Data REST repository endpoints are not read yet |

Python and Go HTTP request sites (requests, httpx, aiohttp and the other
Python clients above; net/http's `Get`, `Head`, `Post`, `PostForm`,
`NewRequest` and `NewRequestWithContext`) are followed the same way, with
the language's SCIP index (scip-python, scip-go) saying which calls reach
the function (`service_contracts.indexed_calls`). A Go function or method
declaration takes its calls' arguments in order (a method's receiver is not
a parameter; arguments from a variadic parameter on, or after a spread
`args...`, are not read); a function literal is not followed. Go folding
also fills `fmt.Sprintf`'s plain `%s`, `%v` and `%d` with the argument each
consumes (others stay unknown) and reads net/http's `http.MethodPost`-style
constants as their method. For Python: when a
request's URL (or `request`'s method) is built from parameters of the `def`
around the site, each call whose callee name the index resolves to that
`def` gives its arguments: positional ones in order, keyword ones by
parameter name, a call through an object (`self._get(path)`,
`client.fetch(...)`) filling the parameters after `self` or `cls` (not for
a `@staticmethod`). The arguments fold in the calling file, and an argument
built from the calling function's own parameters takes, in turn, what calls
of that function pass, up to three levels. A function nested in another is
not followed, nor are arguments after a `*args`; a keyword the function has
no parameter for is left out. A call in a test file gives values only to
sites in test files. Folding in Python also fills `str.format` fields
(`{}`, `{0}`, `{name}`) and f-string fields with the arguments' values (a
field with a conversion or format spec stays unknown), and takes
`NAME["key"]` from a dictionary literal bound once to `NAME`, unless the
file assigns an item of it or calls `update`, `setdefault`, `pop`,
`popitem` or `clear` on it.

| Repository | Wrapper calls | Outcome |
|---|---|---|
| istio/istio `samples/bookinfo` | `send_request(url)` called with `reviews['name'] + "/" + reviews['endpoint'] + ...`, the dictionaries built by `"http://{0}{1}:{2}".format(...)` | The one request site becomes three: `GET .../details/{?}`, `.../reviews/{?}`, `.../ratings/{?}` (the host is read from the environment, so unknown). The services are Ruby and Java, so they stay unresolved |
| getredash/redash | `self._get(path)`-style helpers in 5 query runners | 5 request sites become 12 URLs from 14 calls, every one the path the caller builds (all external APIs, so unresolved) |
| Haidra-Org/AI-Horde | request helpers in its load and stress tests, and f-string URLs | 13 test and tool request sites take the Horde API paths their callers pass or their f-strings build; 5 more requests linked to the Horde's own routes, none lost |
| full-stack-fastapi-template, ycc140/fastapi_messaging, otel-demo (Python services), KERELKO/microservices, Sprint-Log backend | no request built from a parameter | Unchanged |
| frain-dev/convoy (Go) | `makeRequest[T](ctx, client, config, method, path, body)` in its billing client, and e2e test helpers | The billing requests take each caller's method (the path is rewritten inside the helper, so the URL stays unknown); 3 e2e helper requests take the query URLs their tests build |
| shellhub-io/shellhub (Go) | request helpers in its gateway and end-to-end tests | 33 request sites become 53: the helpers take the paths each test passes (`/info`, `/api/namespaces`, `/healthz`), and one more request links to the gateway's own `/healthz` route |
| ory/keto (Go) | the generated client's `prepareRequest(ctx, path, method, ...)` and the e2e REST client helpers | The generated client's two request sites take each operation's method (its paths are built by `strings.Replace`, so they stay unknown); the e2e helpers take `/namespaces` and the methods their callers pass. No link changes |
| GoogleCloudPlatform/microservices-demo, ThreeDotsLabs/wild-workouts, go-microservices, distributedJobscheduler (Go) | no request built from a parameter | Unchanged |

Go is read from the type checker's facts (see "Go facts from the type
checker"), not from import patterns: a call counts when go/types resolves
its method to the client package (`Publish` of an `amqp.Channel`, `Consume`
of a `sarama.ConsumerGroup`, also through wrappers and embedded fields),
and a literal when its struct type is the client's. Destinations are the
string values gofacts gives: constants (also from other packages), locals
assigned once, `+` joins, the elements of a `[]string` literal, `&name` as
an element of a literal, and a queue's `Name` after `q, err :=
ch.QueueDeclare("name", ...)`. A Go file importing a client that the type
checker did not check is `go_types:not_type_checked` (a file of no module,
say); one in a package it checked only in part is
`go_types:partly_type_checked`, since an untyped call is not read. A
producer or consumer is placed where the literal or call is written, which is not always
where messages are sent: a kafka-go `Writer` built in a constructor publishes
from that constructor. A confluent-kafka-go topic that starts with `^` is a
pattern (`consume:topic_pattern`). Kafka has no empty topic, so a topic that
folds to `""` is `empty_topic` for every client; a package variable (one a
flag sets at run time, say) has no value and is not literal.

| Repository | Literal sites | Outcome |
|---|---|---|
| rabbitmq/rabbitmq-tutorials `6deb41d` `javascript-nodejs` (callback API) | 14 publish and consume calls | 8 read, and `hello`, `task_queue` and `rpc_queue` meet. The 6 unread take the routing key from arguments, reply to `msg.properties.replyTo`, or consume a server-named queue (`q.queue`) |
| redpanda-data/redpanda-labs `77f0ca6` | 3 sends, 2 subscribes | The chat-room producers and consumers (docker and cloud variants) meet on `chat-room`, and the OIDC client's send is found. The 2 sites with a topic variable are unread |
| n8n-io/n8n `9254759` Kafka and RabbitMQ nodes | topics and channels from node parameters | Nothing linked, which is correct |
| tulios/kafkajs `55b0b41` `examples` | | Not read: they import the library from `../index` |

No edge is wrong. On the corpora, nothing changes.

| Go repository (`examples/`) | Outcome |
|---|---|
| segmentio/kafka-go `2e0b396` | 4 sites, all with topics from environment variables, so unread |
| IBM/sarama `66eb733` | 2 `ProducerMessage` topics read, both correct. 2 flag-set topics are `empty_topic` and 6 are not literal |
| confluentinc/confluent-kafka-go `eb0eb14` | 6 sites read (5 produces, 1 subscribe), all correct. 40 take their topic from arguments or flags and are unread |

No Go edge is wrong. On the corpora, nothing changes.

Reading Go from go/types instead of import patterns, on the 18 Go
repositories with a broker client (the three client repositories fully
checked out): 3 links are gained and 4 lost. The gains are confluent-kafka-go
examples whose consumer topic is a local the old rule could not follow.
The losses were robot-shop's `dispatch` service, a GOPATH-era program with
no `go.mod`, counted twice because the corpus holds two copies of it. They
are kept by checking such packages as modules of their own:

- **GOPATH-era packages.** The Go files of a directory outside every module
  are copied to a temporary module with a generated `go.mod`, and their
  imports resolve to the latest versions when the analysis runs, which is
  what `go get` gave such a package.
- **Recorded resolution.** Because those versions change over time, each
  such directory is listed in the run metadata (`go_gopath_packages` for
  service contracts, `go_type_facts.gopath_packages` for data contracts)
  with status `gopath_latest`, the module versions the check required and
  the SHA-256 of the `go.sum` it produced, so a result can be traced and
  reproduced. For robot-shop's `dispatch` these include
  `github.com/streadway/amqp v1.1.0`.

#### NestJS microservices

NestJS microservice patterns are read with broker `nestjs`:

- **Consumers.** A method of a class decorated `@Controller` (from
  `@nestjs/common`) that carries `@MessagePattern(pattern)` or
  `@EventPattern(pattern)` from `@nestjs/microservices` (rule
  `service-contracts.nestjs-message-pattern`).
- **Publishers.** `send(pattern, ...)` (a message) and `emit(pattern, ...)`
  (an event), on a name the file declares only with a client type from
  `@nestjs/microservices`: `ClientProxy`, `ClientKafka`, `ClientRMQ`,
  `ClientNats`, `ClientRedis`, `ClientMqtt` or `ClientTCP` (rule
  `service-contracts.nestjs-client-send`). The name can be a field, a
  constructor parameter property such as `private client: ClientProxy`, or a
  local.

The destination is `message:<route>` or `event:<route>`. Nest matches messages
and events separately, so `emit` never reaches a `@MessagePattern`. The route
is the pattern as Nest's `transformPatternToRoute` writes it:

- A string or an integer is kept as written.
- An object becomes `{"key":value,...}`, with string values quoted and `"`
  and `\` escaped. A `const` object declared once in the file counts as
  written in place.
- A name or member the SCIP index resolves to one declaration, in this
  module or another (`PATTERNS.LOGIN` where a shared package declares
  `PATTERNS = {LOGIN: {cmd: 'auth.login'}}`, or `{cmd: AUTH.Login}` where
  `Login: 'Auth.Login'`), is that declaration's value: an object, a string
  or a number, followed through a `const` that names another declaration
  (up to four). A string held in a name is quoted inside an object, as
  `JSON.stringify` writes it.
- Nest sorts keys with `localeCompare`. Only keys of ASCII letters and
  digits, whose order does not depend on case, are read, because that is
  where code-point order is known to agree. Other keys are
  `destination_not_literal`.

The transport (TCP, Kafka, RabbitMQ and so on) is configured elsewhere and is
not checked.

| Repository | Sites | Outcome |
|---|---|---|
| Denrox/nestjs-microservices-example `112c1d3` | 13 patterns, 15 client sends | All 28 read, and every one of the 13 patterns has a sender and a handler. The gateway reaches the user, task, token and permission services, and the user service reaches the mailer. supertest's `.send()` in the e2e tests is not read |
| Leroyalle/letube-backend | patterns in a shared constants module | 5 -> 43 sites read; every handler pattern has its sender |
| batuubasar/ecommerce-microservice-project | `{cmd: X_PATTERNS.Name}` from a shared `libs/` package | 0 -> 64 sites read (66 unread before, 2 left: Kafka producers whose topic is a runtime value); every pattern has a sender and a handler |
| nestjs/nest `sample/03-microservices` | 1 pattern, 1 send | The send (a `const pattern = { cmd: 'sum' }`) meets its handler |

No edge is wrong. On the corpora, nothing changes.

#### Amazon SQS and SNS

`deepthought.analysis.adapters.frameworks.aws_sdk.messaging` reads SQS queues (protocol
`sqs`) and SNS topics (protocol `sns`). Code sites are the AWS SDK's own
request shapes, which every SDK names the same way:

| Client | Publish | Consume |
|---|---|---|
| boto3, aioboto3 | `send_message`/`send_message_batch` with `QueueUrl=`; `publish`/`publish_batch` with `TopicArn=` or `TargetArn=`; `send_message`/`send_messages`/`publish` on a `Queue(url)`, `get_queue_by_name(QueueName=)`, `create_queue(QueueName=)`, `Topic(arn)` or `create_topic(Name=)` of a `resource("sqs")`/`resource("sns")` | `receive_message` with `QueueUrl=`; `receive_messages` on such a queue |
| AWS SDK for JavaScript v3 and v2 | `new SendMessageCommand({QueueUrl})`, `SendMessageBatchCommand`, `PublishCommand({TopicArn})`, `PublishBatchCommand` imported from `@aws-sdk/client-sqs`/`client-sns`; `sendMessage`, `sendMessageBatch`, `publish`, `publishBatch` called with an object holding `QueueUrl`/`TopicArn` | `ReceiveMessageCommand`, `receiveMessage`; sqs-consumer's `Consumer.create({queueUrl})` |
| aws-sdk-go v1 and v2 | `sqs.SendMessageInput`/`SendMessageBatchInput` literals with `QueueUrl`, `sns.PublishInput`/`PublishBatchInput` with `TopicArn`/`TargetArn` (gofacts; `aws.String(s)` and any other `func(string) *string` is read as `s`) | `sqs.ReceiveMessageInput` with `QueueUrl` |

The destination is the queue's name, the last segment of its URL or the last
field of its ARN, or the topic's name, the last field of its ARN. A request
object passed by name (`const params = {QueueUrl}; new
SendMessageCommand(params)`) is followed to its literal. A
`get_queue_url(QueueName=n)["QueueUrl"]` names `n`.

A value read from an environment variable (`os.environ`, `os.getenv`,
`process.env`, `os.Getenv`) takes what the deployment template sets for the
Lambda functions that run the file: the functions whose handler is in the
file, else every function whose code directory holds it. Templates are
CloudFormation and SAM (YAML with the short-form tags, or JSON) and the
Serverless Framework's `serverless.yml`. A queue or topic the template
declares (`AWS::SQS::Queue`, `AWS::SNS::Topic`) is named by its `QueueName`
or `TopicName`, else its logical id; `Ref`, `Fn::GetAtt` and a `Fn::Sub` of
only `${X}` refer to it. A variable the reader does not resolve keeps its
text (`${sls:stage}`, `${AWS::StackName}`): within one deployment it has one
value, so names written with the same variables are the same name.
Serverless `${self:...}` references are resolved in the file, and
serverless-lift `queue` constructs declare a queue, its worker function and
`${construct:name.queueUrl}`.

Each SQS or SNS event source of a function (SAM `Events` of type `SQS` or
`SNS`, Serverless `sqs`/`sns` events, `AWS::Lambda::EventSourceMapping`,
`AWS::SNS::Subscription` with protocol `lambda`) makes the handler a
consumer (rule `service-contracts.aws-lambda-consume`). The handler is the
function the `Handler` names in the code directory (`module.function`; a
TypeScript re-export `export { default as h } from "./x"` is followed), and
for Go the function passed to `lambda.Start`. A subscription with protocol
`sqs` delivers its topic to the queue: every consumer of the queue consumes
the topic too (`service-contracts.aws-sns-to-sqs`). A value with no
template setting is counted as `destination_from_environment`.

EventBridge events (protocol `eventbridge`) are named `source detail-type`.
A PutEvents entry publishes: a dict or object literal holding `Source` and
`DetailType` in a file that calls `put_events`, `PutEventsCommand` or
`putEvents` (keys set later on the name the literal is bound to, as
`entry["DetailType"] = ...`, count), and a Go `PutEventsRequestEntry`
literal. A value is a string, or a variable of the function assigned only
strings, each of which is published. A rule consumes the events its
pattern names: a SAM `EventBridgeRule`/`CloudWatchEvent` event, a
Serverless `eventBridge` (or `cloudwatchEvent`) event, an
`AWS::Events::Rule` with a function target, or a CDK `events.Rule` with
`targets.LambdaFunction`. Each pattern lists exact `source` and
`detail-type` values; a field it leaves out is `*`, and such a consumer
also consumes every published event it matches. A rule targeting a queue
or topic delivers its events to that queue's or topic's consumers
(`service-contracts.aws-eventbridge-target`). A pattern that matches by
content (`prefix`, `anything-but`) or names neither field is unread. Event
buses are not told apart.

AWS CDK apps in TypeScript, JavaScript and Python are read the same way
(`deepthought.analysis.adapters.frameworks.aws_cdk.constructs`): each stack file is one
template. `aws_sqs.Queue` and `aws_sns.Topic` are named by `queueName`/
`topicName`, else the construct id. Functions are `aws_lambda.Function`
(`Code.fromAsset(path)`, `handler`, `runtime`), `NodejsFunction` (`entry`,
or `<stack file>.<id>.ts`), `PythonFunction` (`entry`, `index`, `handler`)
and `GoFunction` (`entry`), with `environment` and `addEnvironment`. Event
sources are `SqsEventSource`/`SnsEventSource` given to `addEventSource` or in
`events`, `EventSourceMapping` and `addEventSourceMapping`; topics deliver
through `addSubscription(new SqsSubscription(q))` or `LambdaSubscription`.
References are names bound once (`const q = new Queue(...)`, `self.q =
sqs.Queue(...)`) and their attributes (`queue.queueUrl`, `topic.topic_arn`).
Paths are strings relative to the app (the directory holding `cdk.json`),
`path.join`/`path.resolve` of `__dirname`, `os.path.join(os.path.dirname(
__file__), ...)` and `Path(__file__).parent / "x"`. Constructs passed from
one file to another (a stack's props, a path from `app.py`) and Go or Java
CDK apps are not read.

| Repository | Sites | Outcome |
|---|---|---|
| aws-samples/aws-serverless-shopping-cart | 1 boto3 resource send, 1 SQS event | `migrate_cart` sends to `CartDeleteSQSQueue` through `DELETE_FROM_CART_SQS_QUEUE`, which `delete_from_cart.lambda_handler` consumes |
| serverless/examples (4 SQS/SNS services) | 4 sends, 4 event sources | All 8 read and paired: `QUEUE_URL: !Ref JobsQueue`, a lift construct, a topic ARN and `topicName` written with `${sls:stage}`, and a handler re-exported from `./sqs/receiver` |
| aws-samples/serverless-patterns (`lambda-sqs`, `sqs-lambda`) | 2 sends, 1 event source | All read |
| aws-samples/serverless-test-samples `apigw-sqs-lambda-sqs` | 1 send, 2 event sources | All read; the API Gateway's direct SQS integration is not code and is not read |
| aws-samples/serverless-patterns (`sns-sqs-lambda`, `lambda-sns-lambda`, `apigw-sqs-lambda`, `apigw-sqs-lambda-ddb`, `cwlogs-lambda-sns-sqs`; CDK) | 3 sends, 5 event sources, 1 subscription | All read; senders reach their topics through `environment`, and the SQS subscription delivers the topic to the queue's consumer |
| aws-samples/serverless-test-samples `apigw-lambda-sqs-sns-datadog` (CDK) | 1 send, 1 event source, 1 subscription | All read: the publisher's topic reaches the worker through the queue |
| aws-samples/aws-cdk-examples (4 TypeScript and Python SQS/SNS apps) | 1 send, 3 event sources | 3 read; the Python chain takes its code path from `app.py` and is not read |
| aws-samples/aws-serverless-ecommerce-platform (EventBridge) | 3 publishing files (6 event types), 13 rule targets | The delivery, warehouse and users services' events are read, including detail types assigned in branches and set after the entry is built; 9 consumer links across services. The orders service builds its events in a shared helper from parameters and is not read; the platform listener matches every event of the account and is unread |
| aws-samples/serverless-patterns (`eventbridge-lambda`, `eventbridge-sns-lambda`, `lambda-eventbridge`) | 2 sends, 3 rules | All read |

No edge is wrong.

### STOMP destinations

STOMP over WebSocket is read as messaging with broker `stomp`. A destination
is the full STOMP destination a client names, and publishers and consumers
meet at the `MessageDestination` of the same name:

- **Consumers (Spring).** A method with `@MessageMapping` (from
  `org.springframework.messaging.handler.annotation`) consumes each literal
  path. The path is joined with the class's `@MessageMapping` path as
  `AntPathMatcher.combine` joins slash paths, then put under each prefix that
  the module's `MessageBrokerRegistry.setApplicationDestinationPrefixes`
  sets (rule `service-contracts.spring-stomp-message-mapping`). A module that
  sets no prefix uses the path itself. When the prefixes are not literal or
  are set in more than one file, the mapping is `consume:application_prefix`.
  A path that does not start with a slash is `consume:destination_not_literal`.
- **Publishers (Spring).** `@SendTo` destinations, `@SubscribeMapping`
  methods (they answer a subscription to the prefixed path), and
  `convertAndSend(destination, ...)` on a name declared only as
  `SimpMessagingTemplate`, `SimpMessageSendingOperations` or
  `SimpMessageOperations` (rule `service-contracts.spring-stomp-send`).
  `@SendToUser` and `convertAndSendToUser` are `publish:user_destination`. A
  `@MessageMapping` method's default reply destination, used without
  `@SendTo`, is not read.
- **Clients (JavaScript/TypeScript)** (`deepthought.analysis.tools.service_contracts.brokers.stomp_clients`).
  The call must be on a name (`x`, or `this.x` for a class member) that
  every declaration and assignment in the file gives the same client kind.
  A value gives a kind when it is a factory call or `new` of the client
  class. In TypeScript a declaration typed with the class also gives the
  kind: a variable or field without a value, a parameter (and `this.x` for
  a constructor parameter property), or a getter's return type.
  - `stompjs`: `Stomp.over`, `Stomp.client`, `webstomp.over`/
    `webstomp.client`, a `@stomp/stompjs` `Client`, the browser bundle's
    global `StompJs.Client` (when the file does not bind `StompJs`), or
    AngularJS ngStomp's `$stomp`. `send` and `subscribe` with a destination
    first, and `publish({destination})` (rules
    `service-contracts.stompjs-send` and `stompjs-subscribe`).
  - `rx-stomp`: a `@stomp/rx-stomp` `RxStomp` (or the global
    `RxStomp.RxStomp`). `publish({destination})` and `watch(destination)`
    or `watch({destination})` (rules `service-contracts.rx-stomp-publish`
    and `rx-stomp-watch`).
  - `ng2-stomp-service`: an ng2-stomp-service `StompService`, usually an
    injected constructor parameter. `send(destination, body)` and
    `subscribe(destination, callback)` (rules
    `service-contracts.ng2-stomp-service-send` and
    `ng2-stomp-service-subscribe`).

Destination patterns with `{variables}` are kept as written. A client
destination with unknown text is not read, so it never meets them.

| Repository | Literal STOMP sites | Outcome |
|---|---|---|
| mark-dev/chessfactory `b54acdb` | 14 server mappings (2 prefixes), 10 client sends and subscribes | 9 of the 10 client sites meet their handler or publisher. The 10th subscribes to `/user/queue/chesslobby`, whose publisher is a `convertAndSendToUser` (unread). The 7 client sites built from variables are unread |
| ben-rampel/Poker `025a147` | 1 mapping, 1 ngStomp send | Linked. The topic is built from a variable on both sides, so it is unread |
| spring-guides/gs-messaging-stomp-websocket `45228a1` (labelled corpus) | 1 mapping, 1 `@SendTo`, `StompJs.Client` bundle global | Handshake, send and subscribe all link: 3 of 3 labelled links, none wrong (none before) |
| chriswhite199/spring-boot-angular2-stomp `78ade07` (labelled corpus) | 1 mapping, 1 `@SendTo`, injected ng2-stomp-service | 3 of 3 labelled links, none wrong (none before) |
| jhipster/jhipster-sample-app-websocket `410a632` | 1 mapping, 2 publishers, RxStomp behind a typed getter | `watch('/topic/tracker')` meets both server publishers and `publish('/topic/activity')` meets the mapping. The SockJS handshake URL goes through `Location.prepareExternalUrl`, so it is unknown |
| leansd/cotrip, ygunayer/realtime-messaging | 1 mapping + 1 `@SendTo` each | Found; the clients are in HTML |
| ocinpp/springboot-sockjs-stomp-vue-sample | 2 `convertAndSend` | Found; the client is in HTML |
| apssouza22/java-microservice (corpus) | 1 mapping, 1 `@SendTo`, 1 `convertAndSend` | Found; its messaging ground-truth score is unchanged |

No meeting is wrong. On the other corpora, apssouza22's 3 edges are the only
change.

### GraphQL subscription pubsub

GraphQL subscriptions are usually fed through a pubsub object: a mutation
publishes to a topic, and the subscription resolver returns an iterator over
that topic. These are read as messaging:

- **In-memory `PubSub`.** The class comes from `graphql-subscriptions`, or the
  copy that `apollo-server`, `apollo-server-express`, `graphql-yoga` or
  `@nestjs/graphql` re-exports. `publish(topic, ...)` publishes (rule
  `service-contracts.graphql-pubsub-publish`). `asyncIterator(topic)`,
  `asyncIterableIterator(topic)` and `subscribe(topic, ...)` consume, and an
  array of topics names each one (rule `graphql-pubsub-subscribe`). The
  broker is `graphql-pubsub`. An in-memory PubSub delivers only to listeners
  on the same instance, so the destination is `<file>#<name>/<topic>`, and two
  PubSub objects never meet even when their topics match.
- **`RedisPubSub`** from `graphql-redis-subscriptions` uses the same calls.
  Its destination is the Redis channel, with broker `redis`, so publishers and
  subscribers in different services meet (rules `graphql-redis-pubsub-publish`
  and `graphql-redis-pubsub-subscribe`).

The call must be on a name (`x` or a class field `this.x`) that every
assignment in the file binds to a `new` of one of these imported classes. A
topic with unknown text is `publish:destination_not_literal` or
`consume:destination_not_literal`. These are not read:

- a PubSub that is created in one file and imported or passed in elsewhere,
  such as `export default new PubSub()` or `context.pubsub`;
- a PubSub injected by Nest's dependency injection;
- other pubsub APIs, such as mercurius's `publish({topic, payload})`.

| Repository | Literal pubsub sites | Outcome |
|---|---|---|
| notiz-dev/nestjs-prisma-starter `225e5a9` (corpus) | 1 publish, 1 subscribe | Linked |
| nestjs/nest `fed38a7` samples 12, 22 and 23 | 3 publishes, 3 subscribes | All 3 pairs linked |
| nestjs/nest sample 33 (mercurius) | 1 publish | Not read: a different API |
| the-road-to-graphql/fullstack-apollo-express-postgresql-boilerplate `77875c6` | 1 publish, 1 subscribe | Not read: the PubSub is a default export from another file |
| howtographql/graphql-js (corpus) `e0a3a21` | 2 publishes, 2 subscribes | Not read: they go through `context.pubsub` |
| davidyaha/graphql-redis-subscriptions `537c79d` | none (the library itself) | Nothing read, which is correct |

No edge is wrong. Of the 15 literal sites, 8 are read and all 8 are linked
correctly. Of the others, 6 use a PubSub passed in from another file and 1 is
mercurius. Across all corpora, nestjs-prisma-starter's 2 edges are the only
change.

### Spring Cloud Stream

Spring Cloud Stream code names a binding and each service's configuration
names its destination (`deepthought.analysis.adapters.frameworks.spring_cloud_stream.bindings`). Read
sites, in Java:

- consume: a `@StreamListener` method whose value or `target` names a
  binding (`Sink.INPUT` and `Processor.INPUT` are `input`);
- publish: `send(...)` on `x.output()` where `x` is declared only as
  `Source` or `Processor`, or on a name assigned only such a call; `@SendTo`
  on a stream listener; `StreamBridge.send("binding", ...)`.

The code runs in its own Maven module when that module names a service
(`spring.application.name`), else in every repository module whose `pom.xml`
depends on that module's artifact and names a service. Each such service
gives one endpoint: its destination is
`spring.cloud.stream.bindings.<binding>.destination` from the service's
configuration (the config-server sources included), or the binding name when
the key is not set. The broker is Kafka or RabbitMQ by the
`spring-cloud-stream-binder-*` (or `spring-cloud-starter-stream-*`)
dependency of the service module or a repository module it depends on. The
Kafka binder's destination is a topic; the RabbitMQ binder publishes to a
topic exchange named by the destination and binds each consumer group's
queue to it with `#`, so both sides meet at `destination/#`. Rules are
`service-contracts.spring-cloud-stream-output` and `-listener`.

Unread, by reason: `no_target` (a listener bound by `@Input` parameters),
`binding_not_literal`, `no_service`, `binder_unknown` (neither binder or
both) and `destination_not_literal` (a placeholder in the configured
destination).

The functional style is read too. A `@Bean` method (from
`org.springframework.context.annotation`) that returns a
`java.util.function` type is a binding site:

- `Consumer<T>` consumes `<bean>-in-0`, and `BiConsumer` also consumes
  `<bean>-in-1`;
- `Supplier<T>` publishes `<bean>-out-0`;
- `Function<T, R>` does both, and `BiFunction` consumes two inputs.

The bean is the method name, or the literal `name`/`value` of `@Bean`. It is
bound in a service that runs it when the service's
`spring.cloud.function.definition` (or the older
`spring.cloud.stream.function.definition`) lists it. Without that key, it
is bound only when it is the service's only functional bean, as Spring
Cloud Stream does. `spring.cloud.stream.function.bindings.<binding>` renames
a binding before its destination is looked up as above. Rules are
`service-contracts.spring-cloud-function-input` and `-output`. Further
unread reasons:

- `function_not_bound`: not in the definition, or one of several beans
  without one;
- `function_composed`: part of a composition such as `a|b`;
- `function_outputs`: a `KStream[]` result, whose branch bindings are not
  read;
- `function_curried`: a function returning a function;
- `function_definition_not_literal`, and `bean_name` for a `@Bean` name
  that is not a literal.

A functional bean in a module without a stream binder binds nothing and is
not counted. When the build that would show a binder is not fully read,
for example a Gradle `project(':x')` the settings do not lead to, the bean
is `build_not_read`. A bean in a stream module that no service runs (no
`spring.application.name`) is `no_service`, like any other site.

Gradle builds are read like Maven ones. A `build.gradle(.kts)` without a
`pom.xml` gives its quoted `group:artifact` coordinates and its
`project(':path')` dependencies, resolved from the nearest
`settings.gradle`; comments are skipped.

A service with both binders uses, for each binding, the binder named by
`spring.cloud.stream.bindings.<binding>.binder` or else by
`spring.cloud.stream.default-binder` (`defaultBinder`). These are read only
from configuration documents that activate on no profile, and a name is
mapped to its broker by `spring.cloud.stream.binders.<name>.type` or the
standard names (`rabbit`, `kafka`, `kstream`). Without such a name the
site is `binder_unknown`. This applies to every Spring Cloud Stream site,
not only the functional ones.

Checked on `spring-cloud/spring-cloud-stream-samples` (commit `2ff1168`):
I labelled by hand every binding of the nine function-based applications
that name a service (`spring.application.name`), 24 in all. The 19 read
all have the configured destination. The other 5 are unread, not wrong:

- the three branch outputs of `kafka-streams-branching`, one
  `function_outputs` fact;
- two bindings of `kafka-streams-to-rabbitmq`, which uses both binders.
  The other three name their binder per binding and are read. The
  remaining `process` function names none, so it is `binder_unknown`.

Samples without a `spring.application.name` are not services here and give
nothing.

A `StreamBridge.send(binding, ...)` whose binding is a parameter of a
`private` method takes the literal value of the argument that each direct
call in the file passes (`m(...)` or `this.m(...)`, inside lambdas too). The
send site gets one binding per distinct value, and a caller's own parameter
is followed the same way, at most three methods deep. The binding stays
`binding_not_literal` when the method:
- is not private;
- assigns the parameter, or declares a local that shadows it;
- is used as a method reference;
- has an overload of another arity;
- is never called;
- gets any argument that is not literal.

On the Packt chapters this resolves product-composite's `sendMessage("products-out-0", ...)`
helper. With the Compose identity below, `contracts-packt-chapter07` and
`contracts-packt-chapter23` each score 3/3 labelled links with no false ones.

#### Services that Compose builds

A Compose service whose `build` context is a module's directory runs that
module (`deepthought.analysis.tools.service_contracts.environment.compose`). Each Compose file is a
deployment of its own, and every file name of the `compose*.yml` /
`docker-compose*.yml` family counts, `docker-compose-kafka.yml` included.
Such a module is a running service even without its own
`spring.application.name`, and its name is, in this order:

1. its own `spring.application.name`;
2. the name every Compose service that builds it gives it:
   `SPRING_APPLICATION_NAME`, or `spring.application.name` read under the
   service's active profiles in its `SPRING_CONFIG_LOCATION` files;
3. the Compose services' name, when they all have the same one;
4. the module's directory name, when they have several (for example the
   replicas `product` and `product-p1`).

Message edges of Spring Cloud Stream sites record which step applied as
`service_identity_rule`: `service-contracts.service-spring-application-name`,
`service-compose-name` or `service-module-name`. They also record the
Compose services that deploy them as `deployed_as` (`file:service`).

`SPRING_CONFIG_LOCATION` entries are followed to repository files.
- A `file:` entry goes through the service's bind mounts. A relative
  source is relative to the Compose file, and `$PWD` is taken to be the
  Compose file's directory.
- A `classpath:` entry is looked up in the module's resources.
- An `optional:` entry that does not exist is skipped.

When every Compose service that builds the module sets a location, the
module's own config files are not read, as at run time.

The binder keys are then read per Compose service, with its
`SPRING_PROFILES_ACTIVE`: the last document that applies decides. So a
binding gives one endpoint per broker its deployments use, each with its
own `deployed_as`. A service is `binder_unknown` when:
- its profiles or location are not literal;
- a profile expression decides the value;
- its location cannot be followed.

Environment overrides of other keys are not read.

On PacktPublishing/Microservices-with-Spring-Boot-and-Spring-Cloud-Fourth-Edition (commit `db9e0fa`)
(Chapter07 and Chapter23), the three core services had been `no_service`,
since neither chapter sets a name in the module config. Each now consumes
its destination twice:
- on RabbitMQ, in `docker-compose.yml` and `docker-compose-partitions.yml`;
- on Kafka, in `docker-compose-kafka.yml`, whose `kafka` profile switches
  the default binder.

Chapter23 takes the names (`product`, `recommendation`, `review`) and
destinations from `config-repo/` through the mounted config location.
Chapter07 has replicas under two names, so its services are named after
their module directories. No edges changed on the gated corpora,
spring-petclinic-rest, train-ticket or the stream samples, apart from the
two new properties.

### Validation

`tools/check_contracts_ground_truth.py CORPUS.json CHECKOUT` scores the tool
against labelled corpora kept in `evals/fixtures/service_contracts/`. They were
built independently of the extractor from each project's source, docs and the
microSecEnD dataset (Schneider et al., MSR 2023), pinned by commit, with every
client and server line checked against the checkout (see that README). A
predicted link is a true positive when its client and server lines are within
3 lines of a labelled link; predictions at labelled don't-care sites (tests,
external APIs) count for neither side. Direct service-to-service calls:

| Corpus | Labelled direct HTTP links | Predicted | Correct | Missed |
|---|---|---|---|---|
| piggymetrics (Feign, config-server context paths) | 3 | 3 | 3 | 0 |
| apssouza22/java-microservice (Feign; one client has no server) | 3 | 3 | 3 | 0 |
| spring-petclinic-microservices (WebClient) | 2 | 1 | 1 | 1: the base URL field has a setter, so its value is not fixed |
| Online Boutique (Locust to Go gorilla/mux under a `baseUrl` variable) | 9 | 9 | 9 | 0 |
| robot-shop (Express `request`, Python `requests` with `.format`) | 6 | 4 | 4 | 2: shipping's Apache HttpClient call takes its whole URL from a constructor argument, and ratings is PHP |

No prediction was wrong. gRPC links are scored separately. Online
Boutique's frontend calls the shopping assistant at `"http://" + addr`, which
fixes no path, so it stays unresolved.

Links through a gateway (the `all` score, which adds labelled browser and
load-test calls through the gateway or proxy):

| Corpus | Labelled HTTP links | Predicted | Correct | Missed |
|---|---|---|---|---|
| robot-shop (AngularJS and Locust through nginx) | 42 | 36 | 36 | 6: ratings is PHP, and shipping's HttpClient URL |
| spring-petclinic-microservices (AngularJS through Spring Cloud Gateway) | 14 | 13 | 13 | 1: the WebClient base URL with a setter |

Again no prediction was wrong. On train-ticket, 32 AngularJS requests of the
dashboard link through its Spring Cloud Gateway; a sample of ten was checked
by hand against the gateway routes and controllers.

Labelled message links (`--kind messaging`):

| Corpus | Labelled direct links | Predicted | Correct | Missed |
|---|---|---|---|---|
| ewolff/microservice-kafka (Spring Kafka, two consumers) | 2 | 2 | 2 | 0 |
| robot-shop (pika publish to Go `amqp` consumer) | 1 | 1 | 1 | 0 |
| apssouza22/java-microservice (Spring Cloud Stream, RabbitMQ binder, library publisher) | 1 | 1 | 1 | 0 |

Train-ticket has no labelled messages; its four publish-to-consume pairs
(food to delivery on `food_delivery`, and preserve, preserve-other and
notification itself on `email`, each through a `Queues` constant of its
own service) were checked by hand against the constants and listeners.

Train-ticket (FudanSELab, commit `313886e9`, 41 Spring services using
RestTemplate) has no labelled corpus, so its predictions were audited instead
(`evals/fixtures/service_contracts/train-ticket-audit/`). A reviewer who did
not see the extractor checked a random sample of 40 links against the source by
hand and found all 40 correct, then checked every unlinked request. Ten build
their URL in an `if`/`else` with a literal in each branch; with branch
alternatives all ten now link to exactly the two handlers the reviewer named
(20 links). Of 157 requests outside tests, 153 link. The other four are rightly
unlinked: one calls an external host, one a path no service serves, and one
call site posts to `.../order/{id}` in two services that accept only GET and
DELETE there, which leaves the request ambiguous among POST routes.

### Error codes

A server raises a failure mode with a typed code and a client reacts to the
same code, often in another package or service: `throw new
ApplicationError(ErrorCodes.NOT_FOUND, "...")` on one side, `if (err.code
=== ErrorCodes.NOT_FOUND)` on the other. In JavaScript and TypeScript
(outside tests):

| Role | Site |
| --- | --- |
| `CATCHES` | a comparison (`===`, `==`, `!==`, `!=`, either side) of a `.code` (`err.code`, `err?.code`, the property Node and the web platform give errors) with a member (`X.Y`), or a `case X.Y:` of a `switch` on a `.code` |
| `RAISES` | a member passed to a `new` expression (`new ApplicationError(ErrorCodes.NOT_FOUND)`), when code somewhere compares an error's `.code` with the same declaration |

Both link the innermost declaration around the site (else the file) to the
`ErrorCode` contract node `{repo}::error-code::Owner.CODE`. The code is the
descriptor of the SCIP symbol the index records at the member (rules
`service-contracts.error-code-raise` and `-catch`, `resolved`), so an alias
or a re-export still names the declaration; a site no index resolves is
dropped. No class, object or member name is read. These are not contract
sites: contract coverage does not count them.

Blast radius follows `RAISES` forward from the changed declarations only (a
caller's other codes do not change with it) and `CATCHES` backward, so a
change to code that raises a code reaches the UI and clients that react to
that failure mode. On Gitpod (beb925e, indexed without its dependencies)
612 raises and 74 reactions name 38 codes; 30 codes are both raised and
handled, and 18 dashboard declarations react to one.

## Database tables

Neither the original engine nor the port linked code to the database tables
it uses. The `data-contracts` tool (`deepthought-graph index --tool
tree-sitter --tool data-contracts --language java --language python --language typescript --language go --language ruby --language php --snapshot
REV`) records
tables as `["DbTable", "Contract"]` nodes, so they join impact and the
component roll-up like HTTP routes and message destinations:

| Edge | Rule | Evidence | Read from |
|---|---|---|---|
| File -[:DECLARES]-> DbTable | `data-contracts.sql-create-table` | resolved | `CREATE TABLE` in a `.sql` file, parsed by sqlglot (PostgreSQL, MySQL, SQLite, T-SQL, Oracle, ClickHouse, then generic) one statement at a time, split by sqlglot's tokenizer (in the first of those dialects that tokenizes the file, else the first of sqlglot's other dialects, in name order, so a warehouse's load script with Snowflake stage names still splits); a file not UTF-8 or no dialect tokenizes is named in a `sql_file_unread` warning and the run stays complete, as for syntax errors outside the focus languages; temporary tables, comments, strings and function bodies skipped. A CREATE TABLE no dialect parses is read by PostgreSQL's own parser (libpg_query, through pglast; `postgres` in the `ddl_readers` metric), else from sqlglot's tokens (name after the modifiers, `TABLE` and `IF NOT EXISTS`) and counted as `tokens_not_parsed`. Each migration set (see `data-contracts.sql-foreign-key`) is replayed in order: `DROP TABLE` removes a table (`ddl_tables_dropped`), `ALTER TABLE ... RENAME TO` moves it, declared at the rename (`ddl_tables_renamed`), and a table created twice keeps its first declaration. Rollback migrations declare nothing. A drizzle-kit folder is its own set; on lobe-chat the replayed tables equal the last drizzle-kit snapshot's 256 |
| File -[:DECLARES]-> DbTable, File -[:DECLARES]-> DbColumn | `data-contracts.alembic-create-table`, `data-contracts.alembic-column` | resolved | a table an Alembic revision creates: a Python module importing `alembic.op` and assigning `revision`, whose `upgrade()` (or a function of the module it calls) runs `op.create_table(name, Column(...), ...)`. Each `Column("name", ...)` argument is a column; a table given columns any other way (`*timestamps()`) is not complete (`columns_read` false). The revisions of one versions folder are replayed in the order their `down_revision` ids chain them (not by file name, which Alembic makes a hash), with `op.drop_table`, `op.rename_table`, `op.add_column`, `op.drop_column` and `op.alter_column(new_column_name=...)`, as SQL migrations are; `downgrade()` is not read. On fastapi-realworld-example-app (`app/db/migrations`) all 7 tables are read; on full-stack-fastapi-template its 5 revisions give `user` and `item` with the 12 columns its SQLModel models declare |
| File -[:DECLARES]-> DbTable, File -[:DECLARES]-> DbColumn | `data-contracts.go-code-create-table`, `data-contracts.go-code-column` | resolved | a table Go code creates: the type checker resolves a call of the `go-sql-types` list whose SQL text gofacts computes (one text: a call that may run several, or text the code does not fix, is left out) and the text holds `CREATE TABLE`, `ALTER TABLE` or `DROP`. The text is read as a SQL file's (CREATE TABLE, DROP TABLE, RENAME TO, ADD / DROP / RENAME COLUMN), placed at the call. A directory's Go files are one migration set, replayed in file order and, in a file, in the order the calls are written (a migration list written in code, such as a slice of migration functions). miniflux (its schema in `internal/database/migrations.go`) went from no column to 263 columns, with 512 column reads, 326 column writes and 158 Scan-to-column mappings following; keratin/authn-server (one migration file per database back end) gained the 25 columns of its 4 tables; none lost |
| File -[:DECLARES]-> DbColumn, DbTable -[:HAS_COLUMN]-> DbColumn | `data-contracts.sql-column`, `data-contracts.table-has-column` | resolved | each column of a table read by `data-contracts.sql-create-table`, as a `["DbColumn", "Contract"]` node (`{table}::column::{column}`, named `table.column`). The columns are the `CREATE TABLE` column definitions sqlglot (else PostgreSQL's parser) reads, replayed with the tables through each migration set: `ALTER TABLE ... ADD [COLUMN]` adds one, `DROP COLUMN` removes it, and `RENAME COLUMN` and MySQL's `CHANGE` rename it in place, declared at the rename. An ALTER sqlglot does not parse (`ADD CONSTRAINT ... USING INDEX`, `ALTER COLUMN ... SET STATISTICS`) is read by PostgreSQL's parser. A `DO` block runs with its migration, so the statements its PL/pgSQL body runs, in every branch, are read from libpg_query's PL/pgSQL parse at their own lines; a column change in a function or procedure body is not applied (it runs only if called) and leaves its table unknown, and so does a dynamic `EXECUTE` whose expression holds `ALTER` (for the whole migration set). A table that takes columns from elsewhere (`AS SELECT`, `LIKE`, `INHERITS`, `PARTITION OF`, `OF type`) is not complete. A quoted name keeps its case, as PostgreSQL keeps it, and an unquoted one is folded to lower case; a drop or rename matches the exact name, else the one name equal to it ignoring case. A table whose `CREATE TABLE` neither parser reads, or that an `ALTER TABLE` neither parser reads may change (its words include ADD, DROP, RENAME, CHANGE, MODIFY or COLUMN), gets no columns and no `columns_read` property (`ddl_tables_columns_unknown`, `ddl_alter_unparsed`); an unparsed ALTER whose table cannot be read marks the whole migration set. Tables with `columns_read: true` list every column. On lobe-chat all 256 tables are read (7 by PostgreSQL's parser, whose identity sequence options sqlglot rejects), with 3,598 columns: 3,597 equal drizzle-kit's last snapshot and the extra one, `channel_jobs.delivery_key`, is a column migration 0197 keeps on purpose while the snapshot omits it. On simplebank the 74 columns equal the fields of the `models.go` sqlc writes. On Mattermost's PostgreSQL migrations all 88 tables are read, with the columns its migrations add inside `DO` blocks |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | the SQL rule of the statement (`data-contracts.go-sql-types`, `data-contracts.python-sql`, ...) | as that rule | the columns a SQL statement that code runs names, for the tables of it whose columns are all known (`columns_read`, see `data-contracts.sql-column`). sqlglot reads the statement in the dialect that parsed it and its optimizer (`qualify`, over the replayed columns as the schema) attributes each column reference to a table through aliases, joins, subqueries and common table expressions; a `*` expands to every column. UPDATE, DELETE and INSERT are read as the query their values, conditions and RETURNING make over the target: `SET c =` and an INSERT's column list (every column without one) and `ON CONFLICT ... DO UPDATE SET` write, everything else reads, and `EXCLUDED.c` is the inserted row. Code that may run one of several statements (one per path) uses the columns of each. The statement's READS or WRITES edge to a table carries `columns_resolved: true` when every column reference of the statement that could belong to that table resolved to one of its columns; a name that is no column of the table, a reference sqlglot cannot attribute to one table, a `*` over a table without known columns and a statement sqlglot does not parse leave it off. Counted in the `sql_columns` metric. On simplebank all 20 statements sqlc compiles resolve, with 142 column uses. JPQL, MyBatis and ORM calls name no columns here |
| DbTable -[:REFERENCES_TABLE]-> DbTable | `data-contracts.sql-foreign-key` | resolved | a foreign key in a `.sql` file, parsed by sqlglot: a column's `REFERENCES t (c)` constraint or a `FOREIGN KEY (...) REFERENCES t (...)` constraint, in `CREATE TABLE` or added by `ALTER TABLE ... ADD [CONSTRAINT] FOREIGN KEY`, with `columns`, `referenced_columns` and `on_delete`. Temporary tables are left out. A statement with a REFERENCES token that no dialect parses is not read (no token fallback): it is named in a `foreign_key_not_parsed` warning and counted in `foreign_keys.sql_not_parsed`. Keys are the state after each migration set runs: the SQL files under one folder named `migrations`, `migration` or `migrate` apply in natural name order (V2 before V10), each file in line order (a child folder of it holding a file whose leading version number a file of another child folder holds too is a set of its own: a migration tool refuses two migrations of one version, so `migrations/mysql/0001_*.sql` beside `migrations/sqlite/0001_*.sql` are the same schema for two databases, each declaring the tables it creates; go-shiori/shiori's three back ends now each declare their 5 tables, and authelia's 34 tables, before declared once with no column, are declared by each of its three back ends with their columns), and `ALTER TABLE ... DROP CONSTRAINT` / `DROP FOREIGN KEY` (by the key's constraint name, or the `<table>_<columns>_fkey` name PostgreSQL gives an unnamed key) and `DROP TABLE` (the keys of and to the table) remove keys read before them (`foreign_keys.sql_dropped`); a file outside such a folder is its own set. The statements are replayed from sqlglot's parse because running the migrations against a database would run the project's code. Rollback migrations (`*.down.sql`, Diesel's `down.sql`, and any SQL file in a `down`, `rollback(s)` or `undo` folder of a migrations folder, as Umzug and plain SQL runners keep them) are not read for keys or tables (`sql_rollback_files`). Within a file, the undo section that runners keeping a migration's undo in the same file mark (goose `-- +goose Down`, sql-migrate `-- +migrate Down`, dbmate `-- migrate:down`, up to the next up marker, and tern's `---- create above / drop below ----` to the end of the file, the markers sqlc's own schema reader stops at) is blank, so its drops and renames do not undo the migration's tables, columns and keys. A drop that names no key read before it (most are primary, unique or check constraints) is counted in `sql_drops_naming_no_key`. This holds except in two kinds of migration folder whose tool records the current schema: a drizzle-kit folder (`meta/_journal.json`, see `data-contracts.drizzle-foreign-key`) and a Prisma Migrate folder (`<dir>/migrations/migration_lock.toml` with a schema in `<dir>` that Prisma's engine read), whose keys `data-contracts.prisma-foreign-key` gives; those folders' SQL is not read for keys (`prisma_migration_files_superseded`) |
| DbTable -[:REFERENCES_TABLE]-> DbTable | `data-contracts.code-foreign-key` | resolved | a foreign key of a table the code builds, read where its table is: an Alembic revision's `create_table` (`Column(..., ForeignKey("t.c", ondelete=...))`, `ForeignKeyConstraint([...], ["t.c"])`) and `create_foreign_key`, replayed in revision order with `drop_constraint(name, table, type_="foreignkey")` and `drop_table`; a REFERENCES or FOREIGN KEY constraint (sqlglot) in the schema statements Go code runs (`data-contracts.go-code-create-table`), replayed per directory with their DROP statements; and one in a CREATE TABLE in SQL text the code runs (`data-contracts.code-create-table`). `downgrade()` is not read. fastapi-realworld's Alembic migration now gives its 9 keys and miniflux's Go migration list its 14. PostgreSQL's `ALTER TABLE t RENAME a TO b` (no COLUMN), which sqlglot reads as a table rename, renames the column, so the table keeps its name and keys |
| DbTable -[:REFERENCES_TABLE]-> DbTable | `data-contracts.drizzle-foreign-key` | resolved | the `foreignKeys` of drizzle-kit's snapshot for the last entry of a migrations folder's `meta/_journal.json` (the schema after every migration), so a key a later migration drops is gone and one added inside a `DO $$ ... $$` block is present. The edge's `file_path` and `line` point at the key in the snapshot. When that snapshot cannot be read, the folder's migrations are read as any SQL file and a `drizzle_snapshot_unread` warning says so |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.jpa-table-annotation` | pattern_matched | a JPA `@Entity` (jakarta or javax.persistence) with `@Table(name = ...)`, folded like contract strings |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.jpa-default-table-name` | name_matched | an `@Entity` without a table name, named by Spring Boot's default physical naming (`LineItem` is `line_item`) |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.jpa-join-table` | pattern_matched | a field or getter of an entity with `@JoinTable(name = ...)` or `@CollectionTable(name = ...)`; the edge names the member |
| Symbol -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.spring-data-repository` | pattern_matched | an interface extending a Spring Data CRUD repository (READS and WRITES) or paging-and-sorting repository (READS) whose entity type argument is a mapped entity |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.django-db-table` | pattern_matched | a Django model (a `django.db.models.Model` base, directly or through repository models named by unique class name) whose own `Meta.db_table` names the table |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.django-default-table-name` | pattern_matched | a concrete model without `db_table`: `{app_label}_{class name lower case}`, the app label being `Meta.app_label`, else the literal `label` of the app's `AppConfig` in `apps.py`, else the package holding the models module; a proxy uses its concrete base's table, an abstract model has none |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.django-many-to-many-table` | pattern_matched | a `ManyToManyField` without `through` on the model or an abstract model it extends: its `db_table`, else `{model table}_{field}`; the edge names the field |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.django-scip-manager-call` | resolved | a `Model.objects...` call chain (the model may be module-qualified, `models.Post.objects`) with a reading (`filter`, `get`, `all`, `count`, ...) or writing (`create`, `update`, `delete`, `bulk_create`, ...) QuerySet method, where a scip-python index resolves the written `Model` to a Django model class. There is no name rule: a file no scip-python index covers is not read, it is counted `no_scip_index` and named in a warning, and the run is partial. Instance `save()`/`delete()` (and `save(update_fields=...)`), custom and related managers (`post.comments`), many-to-many `through` models (`Post.tags.through.objects`), querysets and `Q()` objects held in variables or built by helpers, and raw SQL are not read |
| Symbol\|File -[:READS {relation, loaded_with}]-> DbTable | `data-contracts.django-relation-load` | resolved | a chain linked by `django-scip-manager-call` that calls `select_related` or `prefetch_related` also reads the table of each model a named lookup path walks to (`"author__user"` reads the author's and the user's tables), through forward relations and reverse ones (by `related_query_name`, else the related name), as Django documents; `relation` is the path up to that model, `loaded_with` the queried model's table. `Prefetch` objects, `select_related()` without names and querysets not started from `Model.objects` are not read. djangoproject.com (not tuned on): 13 loads |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.django-historical-manager-call` | pattern_matched | the same call chain where the index resolves `Model` to a variable assigned `<registry>.get_model("label", "Model")` (or `"label.Model"`), as data migrations take historical models from the migration state: the model of that app label and class name. Why not a tool: the migration state's registry is built at run time and no index types it; `get_model`'s arguments name the model |
| Symbol -[:MAPS_COLUMN]-> DbColumn | the column rule of the ORM (`data-contracts.django-column`, `-sqlalchemy-column`, `-gorm-column`, ...) | as that rule | the class or struct whose field (`field`, at `line`) is the column: the class declaring the field, which may be an abstract model, a mixin or an embedded struct that several tables share. A field declared outside the repository, or not at all (Django's implicit `id`), has none. Column impact reaches the routes and messages that carry the class or a class extending it |
| DbTable -[:HAS_COLUMN]-> DbColumn, File -[:DECLARES]-> DbColumn | `data-contracts.django-column` | resolved | a field of a Django model, or of an abstract model it extends, assigned a Django field class (`django.db.models` or `django.contrib`; a project's own `...Field` class counts as Django's `Field`). Its column is what Django's own `Field.get_attname_column()` gives (`db_column`, else the attname: `author_id` for a `ForeignKey` named `author`), run by `deepthought.analysis.adapters.frameworks.django.naming` (`djangonames/names.py`) with the Django release the project declares (lockfile pin, else the requirement pip resolves), installed from wheels with `pip install --only-binary :all: --target` into the cache; only Django is imported. A model without a `primary_key=True` field (and no concrete parent) gets Django's implicit `id`. `ManyToManyField`, `GenericForeignKey` and `GenericRelation` hold no column of the table. Fields a model inherits from an installed package's abstract model (django-taggit's `TagBase.name`) are not read. Columns are declared, as Django migrations are Python, unless SQL migrations give the table's columns, which they then map to. A project declaring no Django gets no columns and a `django_naming_unread` warning. Counted in `django_columns` |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.django-scip-column-access` | resolved | an attribute the scip-python index resolves to a model field (`django-column`): an assignment to it (`post.title = ...`) writes the column, an augmented assignment (`post.views += 1`) reads and writes it, any other access reads it; a relation field reads its foreign key column. Attributes reached through a relation (`post.author.name`) read the related column only where the index resolves them. A field an abstract model declares for several tables is not attributed (`reads_unattributed` on its columns) |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.django-column-key` | pattern_matched | the lookups and field names of a manager call chain (`django-scip-manager-call`) or of a `Model(...)` constructor the index resolves to a model. Keyword lookups of `filter`, `exclude`, `get` and of `Q()`, and field names of `values`, `values_list`, `only`, `defer`, `order_by`, `distinct`, `select_related`, `prefetch_related`, `earliest`, `latest`, `F()` and aggregates (`Count`, `Sum`...) read; a path follows relations (`author__name` reads `author_id` and the author's column) and reverse relations by `related_query_name`, else `related_name`, else the model name (`Count("post")` reads `post.author_id`; a `+` name has none); `pk` is the primary key and `author_id` the foreign key. Keywords of `update` and `create`, the `defaults` of `get_or_create`, `bulk_update`'s field names and a constructor's keywords write; the lookups of `get_or_create` and `update_or_create` both read and write (they filter, and create a row with them). scip-python does not resolve keyword lookups or field-name strings, so they are read against the model's fields. The chain's READS/WRITES edge carries `columns_resolved: true` when every argument was read (no `**kwargs`, variables or unknown methods) and the chain returns no whole rows (`values`, `values_list`, `only`, `count`, `exists`, `aggregate`, `update`, `delete`, `create`) |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.sqlalchemy-tablename` | pattern_matched | a class in a module importing SQLAlchemy, Flask-SQLAlchemy or SQLModel that sets `__tablename__` (plain or annotated) to a string literal |
| File -[:DECLARES]-> DbTable | `data-contracts.sqlalchemy-table` | pattern_matched | a call of SQLAlchemy's `Table` (imported from `sqlalchemy`, or through an imported SQLAlchemy module such as `sa.Table` or `db.Table`) with a literal name |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sqlalchemy-session-query` | pattern_matched | `.query(Model)` or `.query(Model.column)`, `Model` being the one mapped class of the repository with that name; the receiver is not checked to be a session. A legacy Query (or `Model.query`) writes where `delete()` or `update()` is called on it |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sqlalchemy-statement` | pattern_matched | SQLAlchemy's `select` (READS) or `insert`, `update`, `delete` (WRITES) on a mapped class |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sqlalchemy-scip-core-table` | resolved | SQLAlchemy Core: `select`, `query` or `select_from` (READS), `insert`, `update` or `delete` (WRITES) on a name, or that name's own `select()` (READS) or `insert()`, `update()`, `delete()` (WRITES) called without positional arguments, where a SCIP index resolves the name to the variable a `Table(...)` is assigned to (`users = Table("users", metadata)`); column references (`users.c.id`) name the variable too. Counted as `core_table_scip` in `sqlalchemy_access_resolution`, and a Table method on a name that is no Table as `core_not_a_table` |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sqlalchemy-core-table` | pattern_matched | as `sqlalchemy-scip-core-table`, in a file no SCIP index covers: the name is the one Table variable of the repository with that name, imported into or assigned in the file, and no mapped class has that name (a parameter of the same name is not told apart). On opendatacube/datacube-core 51 statements link to the 5 tables of its Core schema, each through the variable that names it (PRODUCT is `dataset_type`) |
| File -[:DECLARES]-> DbColumn | `data-contracts.sqlalchemy-core-column` | pattern_matched | the columns a `Table("t", metadata, ...)` call lists as `Column("name", ...)` arguments; the table is then declared with them (rule `sqlalchemy-table`). SQLAlchemy's lightweight `table("t", ...)` and PyPika's `Table("t")` name a table without declaring it |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.pypika-scip-table` / `data-contracts.pypika-table` | resolved / pattern_matched | PyPika: `Query.from_(t)` and a query's joins (`join`, `left_join`, ...) READ, `Query.into(t)` and `Query.update(t)` WRITE (a `from_` chain that calls `delete()` writes), on any Query class imported from `pypika`, where `t` is a variable a PyPika `Table("name")` is assigned to (also `a, b = Table("a"), Table("b")`), resolved as the SQLAlchemy Core rules resolve Table variables |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.builder-scip-column` / `data-contracts.builder-column` | resolved / pattern_matched | a column named on a table object: `t.c.name`, `t.c["name"]` or `t.columns.name` on a SQLAlchemy table, `t.name` or `t.field("name")` on a PyPika table, keywords and dict keys of `values()` on a Core statement, and string columns of PyPika's `columns()` and `set()`. WRITES_COLUMN for `values()` keys and the column `set()` or `columns()` takes, else READS_COLUMN. The table variable may be written as a member of an imported module (`db.users.c.id`, `select(db.users)`). It may also be a self attribute its class assigns one table to (`self.t = Table("t", ...)`), or a local name a method binds to that attribute (`t = self.t`). Linked only to columns the table's declaration lists (SQL schema, migrations or the Core `Table` call); counted in the `builder_columns` metric |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.sqlmodel-default-table` | pattern_matched | a class with the `table=True` class keyword and no `__tablename__` that inherits from `sqlmodel.SQLModel` (bases followed through a SCIP index, or by name in the same file): SQLModel's default name, the class name lowercased |
| Symbol\|File -[:READS]-> DbTable | `data-contracts.flask-sqlalchemy-model-query` | pattern_matched | Flask-SQLAlchemy's `Model.query` (an attribute read, not a call) on the one mapped class of the repository with that name |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sqlalchemy-generic-binding` | resolved | a generic repository's lookups on the model it holds (`select(self.model)` after `self.model = model` for an `__init__` parameter typed `type[M]`) give their table to each class binding `M` through its bases and each function constructing the repository with a model argument; every name resolved through the scip-python index |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sqlalchemy-scip-query`, `-scip-statement`, `-scip-model-query`, `-scip-get` | resolved | the same `.query(Model)`, statement and `Model.query` forms, and `.get(Model, key)` or `.select_from(Model)`, where a scip-python index resolves the written name to a mapped class; they replace the name rules in the files the index covers |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sqlalchemy-scip-instance` | resolved | `session.add(x)`, `delete(x)`, `merge(x)` (WRITES) or `refresh(x)` (READS) with one variable argument, where the scip-python index resolves the method to SQLAlchemy's `Session`, `scoped_session`, `AsyncSession` or `async_scoped_session` and `x` is a mapped class: the type scip-python documents for the local, else its declared type (a parameter's or variable's annotation, through `Annotated`, `Optional`, `T \| None` and module-level aliases, the return annotation of the function it is assigned from, or `Session.get(Model, ...)`), every name resolved through the index; there is no name rule for it |
| Symbol\|File -[:READS {relation, eager, loaded_with}]-> DbTable | `data-contracts.sqlalchemy-relation-load` | pattern_matched | a reading query or statement on a mapped class named whole (`query(User)`, `select(User)`, `User.query`, `session.get(User, ...)`; not `select(User.id)`, and not a chain ending in `count`, `exists`, `with_entities`, `values`, `value`, `delete` or `update`), linked by the session-query, statement or model-query rules (or their `-scip-` forms), also reads the table of each relationship it loads, as SQLAlchemy documents: the class's `relationship()` (or SQLModel `Relationship()`) attributes set to load eagerly (`lazy="joined"`, `"selectin"`, `"subquery"`, `"immediate"`, also through `sa_relationship_kwargs`), those its `options()` name with `joinedload`, `selectinload`, `subqueryload`, `immediateload` or `contains_eager` (chained options, `.options(...)` on a loader and dotted strings follow a relationship of a relationship; a `defaultload` step is walked but not loaded), and the eager relationships of each class so loaded. The related class is the one mapped class with the name the relationship's argument, else its annotation, gives. Relationships declared on a base class are not read. CTFd (not tuned on): 298 loads outside tests (teams load their members, users their brackets and field entries, challenges their modules) |
| DbTable -[:HAS_COLUMN]-> DbColumn, File -[:DECLARES]-> DbColumn | `data-contracts.sqlalchemy-column` | pattern_matched | an attribute of a mapped class (`sqlalchemy-tablename`, SQLModel's default name, or a single-table subclass: no `__tablename__` and no primary key of its own, mapped to its base's table), or of a mixin or single-table base it inherits, assigned `Column(...)` or `mapped_column(...)` (also wrapped in `column_property(...)` or `deferred(...)`), annotated `Mapped[...]` alone, or an annotated field of a SQLModel `table=True` class (including the fields of the non-table SQLModel classes it extends; `sa_column=Column(...)` names its column). The column is the name written in the call (first string argument or `name=`), else the attribute's name: SQLAlchemy computes no column name, and running its declarative mapper would import the project's models. `relationship`, `synonym`, `association_proxy`, `ClassVar`, dunder names and SQLModel private attributes hold no column (an underscored column attribute such as `_password = Column("password")` is a column); a joined-inheritance base keeps its own table's columns. Columns are declared unless SQL migrations give the table's columns, which they then map to. Counted in `sqlalchemy_columns` |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.sqlalchemy-scip-column-access` | resolved | an attribute the scip-python index resolves to a column attribute (`sqlalchemy-column`): an assignment to it (`user.name = ...`) or a key of a dict passed to `values()` or `update()` (`update(User).values({User.name: x})`) writes the column, an augmented assignment reads and writes it, any other access (`select(User.name)`, `.where(User.id == x)`, `user.email`) reads it. A keyword the index resolves to the attribute (a synthesized `__init__`) is left to `sqlalchemy-column-key`. A mixin column several tables share is not attributed (`reads_unattributed`) |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.sqlalchemy-column-key` | pattern_matched | the keywords and dict keys of a query or statement on one mapped class the index resolves (`sqlalchemy-scip-query`, `-scip-statement`, `-scip-model-query`): `filter_by` keywords read; `values()` keywords and dict string keys of `insert`/`update` and the string keys of `Query.update({...})` write. Reading stops at a `join` (`filter_by` then names the joined entity), and several entities (`select(A, B)`) give none. Keywords of a mapped class's constructor the index resolves write, unless the class or a base defines `__init__` (counted `constructor_custom_init`). A key is read against the class's column attributes and those of its joined-inheritance bases (`Solve.query.filter_by(ip=...)` reads the base table's `ip`), as scip-python does not resolve keyword names. Hybrid properties, `table.c.name` columns of `Table(...)` objects, querysets held in variables and the columns of `__table__ = Table(...)` classes are not read |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.spring-data-query` | pattern_matched | a method's Spring Data `@Query`: JPQL entity names resolve to the one entity with that name (`@Entity(name)` or class name), `nativeQuery = true` SQL names tables |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.jpa-query` | pattern_matched | `createQuery` (JPQL) or `createNativeQuery` (SQL) text in a file importing `jakarta.persistence` or `javax.persistence` |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.jdbc-sql` | pattern_matched | SQL passed to `JdbcClient.sql` or a JdbcTemplate `query*`, `update`, `batchUpdate` or `execute` call on a field or local, in a file importing `org.springframework.jdbc` |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.jpa-entity-manager` | pattern_matched | on a variable or field declared as a jakarta or javax `EntityManager`: `persist`, `merge` or `remove` (WRITES) of a parameter, local or field declared as a mapped entity, or `find`/`getReference` (READS) of its class literal |
| Symbol\|File -[:WRITES]-> DbTable | `data-contracts.jdbc-insert-table` | pattern_matched | `withTableName(...)` of a `SimpleJdbcInsert` in such a file |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.mybatis-mapper-xml` | pattern_matched | a `<select>`, `<insert>`, `<update>` or `<delete>` of a MyBatis mapper XML file (root `<mapper namespace>`), with every dynamic branch (`<if>`, `<choose>`, `<foreach>`, `<where>`, `<set>`, `<trim>`) kept, `<sql>` fragments of the same mapper included and `<selectKey>` left out; `#{}` is a bind marker and `${}` text the code does not fix; the edge starts at the mapper interface method that the namespace and id name, else at the XML file |
| File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sql-file-query` | pattern_matched | a `SELECT`, `INSERT`, `UPDATE`, `DELETE`, `MERGE` or `WITH` statement of a SQL file (rollback migrations left out), read by sqlglot. In a file of named queries, a `-- name: x` (aiosql, sqlc, yesql) or `-- :name x` (HugSQL, PugSQL) comment names the statement below it, which a query library turns into one function for code, and the edge's `statement` is that name; the file is cut at each such comment, so a query needs no semicolon. One edge per file, name, kind and table (a seed or dump file inserting many rows has one, at its first line). Before, a SQL file's queries read and wrote nothing: simplebank's sqlc queries now give 20 edges, each the table the query uses; harbor's migrations 101 (their data inserts and updates); domain-driven-hexagon's seeds 2 |
| Symbol -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.query-library-call` | pattern_matched | code using a query of an aiosql or PugSQL query object: `x = aiosql.from_path(path, ...)` or `x = pugsql.module(path)` assigned to a module name (visible where it is imported from that module), a function's local, or `self.x` (visible in the class), and `x.name` (called or not, `x.ns.name` for a query in subdirectory `ns`) naming a query of the SQL files the path holds, hyphens read as underscores. The path is evaluated from `__file__`, string literals (relative to the module's directory or an ancestor, the working directory it runs from), `Path()`, `.parent`, `/`, `os.path.join`/`dirname`/`abspath`, and the module, local or imported constants they name. The edge belongs to the innermost declaration holding the use; columns resolve as for code SQL. Before, such code reached no table: fastapi-realworld-example-app 24 uses, LambdaIITH Dashboard 44, disinfoRG ZeroScraper 38, AbsaOSS EventGate 5, midir99 fastproject 8 |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.mybatis-annotation` | pattern_matched | a mapper method's `@Select`, `@Insert`, `@Update` or `@Delete` (`org.apache.ibatis.annotations`), array strings joined with spaces and a `<script>` value read as mapper XML |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.gorm-table-name` | pattern_matched | a Go type of the same package whose `TableName() string` method returns a string literal (GORM's `Tabler`), in a file importing a Go SQL package |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.gorm-default-table-name` | name_matched | a GORM model without `TableName`, that is a struct embedding `gorm.Model` or passed as `&T{}` or `new(T)` (T of the file's package or another, `new(models.User)`) to `AutoMigrate` or `Model` in a file importing `gorm.io/gorm`: the name GORM's own `schema.NamingStrategy{}.TableName` gives (`UserModel` is `user_models`, `Human` is `humen`), computed by a helper (`deepthought.analysis.adapters.frameworks.gorm.naming`, `gormnames/main.go`) built in a scratch copy of the model's module's go.mod and go.sum, so it runs the gorm.io/gorm and jinzhu/inflection versions that module selects; nothing of the module is compiled or run. None when the repository configures a `NamingStrategy`. A module whose graph selects no gorm.io/gorm or whose helper does not build gets none, named in a `gorm_naming_unread` warning, and the run is partial. A module whose graph selects no gorm.io/gorm cannot call GORM, so its types (a `TableName` method serves other Go SQL libraries too) get no GORM names and the run stays complete: they are counted in `gorm_table_names.module_without_gorm` and `gorm_columns.module_without_gorm` |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.sqlc-model` | resolved | a struct sqlc generated for Go: a struct of the models file (`output_models_file_name`, `models.go` by default) in the `out` folder of a Go package of a sqlc config (`sqlc.yaml`, `sqlc.yml` or `sqlc.json`; version 1 `packages` or version 2 `sql` entries with `gen.go`), linked to the one table of that package's `schema` files or folders whose columns, replayed as `data-contracts.sql-column` says, give exactly the struct's fields: by each field's `db` tag when every field has one (`emit_db_tags`), else by sqlc's StructName of each column (the config's `rename` map first, then letters and digits only, compared without case). Neither name is compared: a struct two tables fit gets no link (`sqlc_models.ambiguous`), and one no table fits (views, sqlc's `Null<Enum>` types) gets none (`sqlc_models.no_table`) |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.gorm-call` | pattern_matched | `First`, `Last`, `Take`, `Find`, `FirstOrInit` (READS), `Create`, `CreateInBatches`, `Save`, `Delete` (WRITES) or `FirstOrCreate`, or `Model(x)` (or `Table((&T{}).TableName())`, also inside `fmt.Sprintf`) chained with a reading (`Count`, `Pluck`, `Find`, ...) or writing (`Update`, `Updates`, `Delete`, ...) method before any `Association`, also when the chain is continued on a variable of the function that holds it (`q := db.Table(...).Where(...); q = q.Where(...); q.Find(&r)`: every chain on `q` has its model, and a chain that neither reads nor writes still names it for `gorm-column-key`), whose model argument is a GORM model: `&T{}`, `T{}`, `[]T{}`, `new(T)`, `make([]T, n)`, or a parameter or local of the function declared with such a type (a variadic `records ...T` and the element of `for _, r := range records` over a slice parameter or local too), else the static type the Go type checker gives the argument of a `*gorm.DB` method (a function's result, a field: `db.Create(newUser())`); a qualified `pkg.T` resolves through `go.mod` module paths; the receiver is not checked to be a `*gorm.DB` |
| Symbol\|File -[:READS {relation, loaded_with}]-> DbTable | `data-contracts.gorm-preload` | pattern_matched | a reading chain linked by `gorm-call` that calls `Preload` also reads the table of each association it names, as GORM documents: a field of the model struct (or of the association before it, for a dotted name such as `"User.Orders"`, every step loaded) whose type is another GORM model; `Preload(clause.Associations)` loads each direct association. `relation` is the path, `loaded_with` the chain's model table. Promoted fields of embedded structs and a Preload on a chain held in a variable (`db = db.Preload(...)`) are not read. gin-vue-admin (not tuned on): 26 loads |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.gorm-generic-binding` | resolved | a `gorm-call` whose model is a type parameter of the generic function or generic type it is in (`var m E; r.db.First(&m)` in `func (r *Repo[E]) Get()`, `db.Model(new(M))` in `func Count[M any]`) names no table (`gorm_access_resolution.generic`); each place go/types records instantiating that declaration with a GORM model (`*store.Repo[models.User]` embedded or as a field, `NewRepo[models.Note](db)`, inferred instantiations too), following declarations that pass the parameter on (`NewRepo[M]` returning `&Repo[M]{}`), reads (and writes) the model's table, from the declaration holding that place, with the generic declaration (`generic`) and the `model` on the edge (`generic_bindings` counts them). gofacts emits each instance (`instance`) with its type arguments. On an untuned microservices repository using generic GORM repositories and helpers, 23 lookups on type parameters bind at 21 places, each to the table of the model it names; a model a call returns (`typeMapper.GenericInstanceByT[T]()`) is typed `T` by the type checker. Without that, 8 places bound; with it, 15 |
| DbTable -[:HAS_COLUMN]-> DbColumn, File -[:DECLARES]-> DbColumn | `data-contracts.gorm-column` | resolved | a field of a GORM model struct (one mapped by `gorm-table-name`, `-table-name-types` or `-default-table-name`), or of a struct it embeds, that GORM's schema parser stores. The Go type checker (gofacts' `struct` facts) gives each field's name, tag, embedding and type: a data type is a bool, number or string kind, `[]byte`, `time.Time` (or a type defined on it), or a type with a `Value` or `GormDataType` method; a `type:` or `serializer:` tag makes any field a column; other structs and slices of structs are relations. GORM's own `schema.ParseTagSetting` and `NamingStrategy{}.ColumnName`, built at the gorm.io/gorm version the module selects (`gorm_naming`, `gormnames/main.go`), give the column (`column:` tag, else the default name), `embedded` and `embeddedPrefix` (the prefix is put before every embedded column) and ignored fields (`-`, `-:all`). Unexported fields hold no column; `gorm.Model` gives `id`, `created_at`, `updated_at`, `deleted_at`. A NamingStrategy that is not a `schema.NamingStrategy{...}` literal, or that sets `NoLowerCase` or `NameReplacer`, leaves every column unread (`naming_strategy_configured`); table settings such as `SingularTable` do not. Columns are declared unless SQL migrations give the table's columns, which they then map to. Counted in `gorm_columns` |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.gorm-scip-column-access` | resolved | a field selector (`u.Name`) or composite literal key (`User{Name: x}`) the scip-go index resolves to a column field (`gorm-column`): an assignment (`=`) writes, `++`, `--` and `op=` read and write, and any other selector reads. A literal key writes, except in a literal passed to `Where`, `Not`, `Or` or `Having`, or after the destination of `First`, `Last`, `Take`, `Find`, `Delete` or `FirstOrInit` (inline conditions), where it reads; after the destination of `FirstOrCreate` it reads and writes. A field of a struct several models embed (`gorm.Model`'s fields, a shared base) is not attributed (`reads_unattributed`). `_test.go` files are not read |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.gorm-column-key` | pattern_matched | a column a `*gorm.DB` call (gofacts: the method GORM declares on `DB`) names in a string, in a chain whose model `gorm-call` gives (every call of a chain starts where the chain does; a chain with several models gives none). The SQL fragments of `Where`, `Or`, `Not`, `Having` (`SELECT 1 FROM t WHERE ...`), `Select`, `Pluck`, `Distinct` (`SELECT ... FROM t`), `Group` and `Order`, with the string values the Go type checker folds, are parsed by sqlglot and their columns resolved by its optimizer against the model table's columns: they read, and `Select` in a chain that writes names written columns. `Update` and `UpdateColumn`'s column and the string keys of a `map[string]...` literal passed to `Updates`, `UpdateColumns` or `Create` write; those of one passed to `Where`, `Not`, `Or`, `First`, `Last`, `Take` or `Find` read. A chain whose `Table` (and `Joins`) arguments read as SQL (string literals, `fmt.Sprintf` with `%s`, `(&T{}).TableName()` as T's table) resolves its fragments against those tables with their aliases (`wsi.phasePersisted` in `Table("t as wsi")`), without the join conditions, and its `Table` model is the chain's even when a finder's argument names another type; a chain continued on a same-file helper's result (`q(db).Where(...)`, `func q(db *gorm.DB) *gorm.DB { return db.Table(...).Joins(...) }`) is that helper's chain. Column names match case-insensitively (SQL folds unquoted names). Every call of a chain is read, told apart by where its name is. `Joins` fragments' own conditions, and chains whose variable is assigned chains of different models, are not read (`chain_model_unknown`) |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.gorm-table-name-types` | resolved | the Go type checker finds a `TableName()` method of the type with one return of a constant string (a literal, a named constant, a constant expression), in a module whose `go.mod` requires `gorm.io/gorm` or `github.com/jinzhu/gorm` |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.xorm-table-name` | resolved | the Go type checker finds a `TableName()` method of the type (on the value or its pointer) with one return of a constant string, in a module whose `go.mod` requires `xorm.io/xorm` or `github.com/go-xorm/xorm` and not GORM (GORM's call patterns never apply to these types) |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.xorm-call` | resolved | a call gofacts resolves to a method xorm declares (`Session` or `Engine`, any major version path): `Get`, `Find`, `FindAndCount`, `Count`, `Exist`, `Iterate`, `Rows`, `Sum`, `Sums`, `SumInt`, `SumsInt` read, `Insert`, `InsertOne`, `InsertMulti`, `Update`, `Delete` write the table of an `xorm-table-name` model the go/types static type of one of the first three arguments names (through pointers, slices and arrays: `Get(&n)`, `Find(&[]*T{})`, `Update(&T{}, cond)`), with the `model` and `method` on the edge; `xorm_access_resolution` counts links and calls naming no model. On an untuned xorm task-management repository: 216 tables, 319 reads, 321 writes (before: no xorm table and 3 readers); a sample of 12 links all correct |
| Symbol -[:MAPS_COLUMN]-> DbColumn | `data-contracts.go-row-scan` | resolved | the Go type checker resolves a `Scan` of database/sql, pgx or sqlx (a Row or Rows) called on the result of a `go-sql-types` call, either on the call itself or on a variable it is assigned to (the last such assignment above the Scan in the file; a query run on a prepared statement stands for its `Prepare`), and an argument `&x.F` to a field of a named struct. Scan copies the row's columns in the order the query returns them, which sqlglot's optimizer gives (the outermost SELECT list or RETURNING, through aliases and derived tables, `*` expanded from the table's known columns). The struct maps the column at that position (`field`, at `line`; the Scan at `scan_file`, `scan_line`); a computed value maps none, and a Scan whose argument count differs from the row's maps nothing. Needs the table's columns (migrations). Counted in `row_mappings`. SQL a helper receives as a parameter is the text its callers pass (see `go-sql-types`) |
| Symbol -[:MAPS_COLUMN]-> DbColumn | `data-contracts.go-named-row` | resolved | a `go-sql-types` call is sqlx's `Get` or `Select` (or their `Context` forms, as methods or as sqlx's package functions given the database first) and the Go type checker types an argument before the SQL as a named struct of the module (or a pointer or slice of one): sqlx fills each exported field from the output named by its `db` tag, else by the field's name in lower case, skipping `db:"-"` and holding an untagged embedded struct's fields at the same level (the outer struct's own fields first). Each field named as an output of the statement maps the column that output passes on (`statement_row`, as `go-row-scan`; `field`, at `line`; the call at `scan_file`, `scan_line`); a computed value maps none. shiori's account, bookmark and tag structs map 15 columns; a module interface wrapping sqlx counts as sqlx when sqlx's types implement it (see `go-sql-types`) |
| Symbol -[:MAPS_COLUMN]-> DbColumn | `data-contracts.script-row-type` | resolved | a JavaScript or TypeScript call linked by `script-sql` or `typeorm-sql` names its row type in its first type argument (node-postgres' `query<Row>`, mysql2's `query<Row[]>`, a tagged ``sql<Row[]>`...` ``; `Row[]`, `Array<Row>`, parentheses and intersections such as `Row & RowDataPacket` looked through), a SCIP index resolves the name to an interface, object type alias or class of the repository, and one of its properties is named as an output of the statement. A driver gives each row a property per output named as the database names it (the alias, else the column), so the type maps the column that output passes on (`statement_row`: sqlglot's optimizer, as `go-row-scan`; `field`, at `line`; the call at `scan_file`, `scan_line`). A computed value maps none. Counted in `row_mappings` |
| Symbol -[:MAPS_COLUMN]-> DbColumn | `data-contracts.psycopg-class-row` | resolved | a Python call linked by `python-sql` runs on a cursor made with `row_factory=class_row(C)` (`with x.cursor(row_factory=...) as cur`, `cur = x.cursor(row_factory=...)`) or given one (`cur.row_factory = class_row(C)`) earlier in the same function; a scip-python index resolves `class_row` to `psycopg.rows.class_row` and `C` to a class of the repository. psycopg builds each row as `C(**row)`, so each of C's annotated class-level names (not `ClassVar`) named as an output of the statement maps the column that output passes on (`statement_row`; `field`, at `line`; the call at `scan_file`, `scan_line`). A computed value maps none. Counted in `row_mappings` |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.go-sql-types` | pattern_matched | the Go type checker resolves a call to a method of the `go-sql` list declared in a database/sql, sqlx, pgx, GORM or bun package (also when promoted from an embedded field), or to an interface method returning one of their types (sqlc's `DBTX`), or to one of sqlx's package functions (`sqlx.Get(db, &dest, query)`), or to a method of an interface the module declares that a type of a database package implements (gofacts `implementers`: the exported named types of the packages the interface's package imports, checked with `types.Implements` on the type and its pointer; a store's own `GetContext` interface that `*sqlx.DB` satisfies), and computes SQL text for one of its first three arguments (four for a package function, which takes the database first): a constant, a local whose value is followed through the function's statements (`=`, `:=`, `+=`, `if`/`switch`/`select` branches; each path's text kept), `+` joins (other operands unfixed), `fmt.Sprintf` of a known format (each verb's argument text, a constant's printed value, `%q` quoted, an unknown argument unfixed; explicit argument indexes give none) or sqlx's `Rebind`; one of its texts starts with a reading or writing verb, and the call links the tables of every such text. When the SQL argument is a parameter of the module's function or method holding the call (a helper such as `fetch(ctx, query)`), its texts are those every call of the helper passes there where gofacts knows them (`text_param` facts); the helper's call links each one's tables. SQL a query builder built and assigned to the argument's variable is that statement's text (see `go-query-builder`) |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.go-query-builder` | pattern_matched | the Go type checker resolves a call to a method or package function declared in a SQL query builder's own package (squirrel; goqu, any major version) whose first argument names a statement's table: `From` and the `Join` methods read it, `Insert`, `Replace`, `Into`, `Update`, `Table`, `Delete` and a delete builder's `From` write it. gofacts computes the argument's text (constants, locals, `+` joins, every path's); its first word, without quotes, schema, alias or join condition, is the table. A name the code completes at run time and a subquery give none; goqu's `T(name)` (with or without `.As(...)`) names `name`. Counted as `builder` in `sql_text`. On flatcar/nebraska (goqu) 80 calls link 20 tables and on ncarlier/readflow (squirrel) 49 link 7, all of them tables the migrations create. A package with squirrel's API is the builder whatever its path or name (a fork, a copy): gofacts checks with go/types that it has package functions `Insert`, `Update` and `Delete` taking a string (or `...string`) and returning a named type of the package, and `Select(...string)` returning a named type whose `From(string)` returns that type (a `query_builder` fact); a package merely named like a builder is not one. An untuned log UI using a fork went from no builder link to 13 reads of 5 tables, each the table its `From` names (its writes go through the repository's own wrappers taking the table as a parameter: see below); a module using another fork (whose `Update` takes `...string`) links its `From`, `Insert` and `Delete` tables. A module function passing one of its string parameters on as a builder call's table (`func Update(table string) sq.UpdateBuilder { return sq.StatementBuilder.Update(table) }`) is a wrapper: each call of it giving a constant names the table there, read or written as the builder method does (gofacts `builder_table`, one level). The log UI's two `Update` calls through its wrapper now write their tables; ncarlier/readflow and a goqu media server are unchanged. A builder or table held elsewhere is followed too (gofacts `builder_table` without a callee): a builder kept in a struct field or package variable that a constructor builds (`s.postsQuery.Where(...)`), a table name or `T(...)` kept in a variable or field (`qb.table.table` set in a composite literal), and a module function returning a builder (`q.groupsQuery().Where(...)`) give their chain's `From`/`Join` tables at the call using them. A field or variable is followed only when every write sets one value (or the field is read off a literal of known value); parameters never resolve, so a generic `table.find` used with several tables names none. A goqu media server went from 2 to 251 builder links (13 sampled, all right), flatcar/nebraska from 38 to 55 reads (the new ones through functions returning queries), ncarlier/readflow and the log UI unchanged. A package declaring a SQL statement builder type is a builder too, whatever its entry points: gofacts checks with go/types for an exported type with a method returning the statement's SQL text and its bind arguments (`(string, []any)`, an `error` after them allowed: go-sqlbuilder's `Build`, squirrel's `ToSql`, goqu's `ToSQL`, ent's `Query`) and a method named for a clause that names a table (`From`, `InsertInto`, `ReplaceInto`, `Into`, `Update`, `DeleteFrom`, `Insert`, `Delete`, `Table`) whose first parameter is a string (or the one `...string`). A type that only formats text has no bind arguments, and an ORM session taking the models it saves (xorm's `Insert(beans ...any)`) names no table, so neither is one. `InsertInto`, `ReplaceInto` and `DeleteFrom` write their table; a method named for a join with its options (`JoinWithOption(option, table, ...)`) reads it, the table being the first argument that is not one of the builder's own types; `Table` writes only on a writing statement's builder (its type named for `Insert`, `Replace`, `Update` or `Delete`) and otherwise names the table a query selects from (ent's `Table`). go-shiori/shiori (go-sqlbuilder) went from none to 54 builder links of 4 tables across its three database back ends, and gitploy-io/gitploy's ent queries read their 11 tables; none lost. A builder's calls also make one statement, written out as SQL so its columns are read like any statement's (`READS_COLUMN`/`WRITES_COLUMN`, see the column row above): the calls of one statement are those the type checker ties together, each called on the builder another returned or a variable holds (`sb.Select(...)`, `sb.From(...)`, `sq.Select(...).From(...)`; gofacts gives every argument of a builder call and the references of package functions starting a chain). The table clauses give the tables (`From`, joins with their string conditions as `ON`, the writing clauses), and the clauses named for SQL's column clauses give the columns: `Select`, `SelectMore`, `Columns`, `Column` and `Cols` the select list (an insert's columns on a writing builder), `Set`, `SetMore`, `SetMap` and `Assign` assignments (a column and its value, a raw `col = expr`, or a map literal's constant keys), `Where` and `Having` conditions (raw SQL, or a map literal of columns compared with values). Only text gofacts computes is used (a string slice's elements too); a statement with no column, mixed kinds, or a table the code does not fix is not written, and conditions built by builder helpers (go-sqlbuilder's `sb.Equal(...)`) are left out. When the built text is assigned to a variable (`query, args := sb.Build()`) that a `go-sql-types` call runs, it is that call's SQL (the last such assignment above it in the file), so its columns and the struct it fills (`go-named-row`) are read there; otherwise the columns are linked at the builder's first call. shiori gained 93 column links across its back ends (reads of the bookmark and tag lists, the bookmark and tag updates, the tag inserts) and gitploy 4 reads of a table its ent queries join, none lost |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.go-sql` | pattern_matched | SQL starting with a reading or writing verb in one of the first three arguments of a database/sql, sqlx, pgx, GORM (`Raw`, `Exec`) or bun query method (`Query*`, `Exec*`, `Prepare*`, `Select`, `Get`, `Named*`, `MustExec*`, `NewRaw`), in a file importing one of those packages or a SQL driver: string literals, `+` joins (other operands unfixed) and `x.Rebind(literal)` |
| File -[:DECLARES]-> DbTable | `data-contracts.laravel-migration-table` | resolved | `Schema::create('name', ...)` or the target of `Schema::rename(..., 'name')` (`Illuminate\Support\Facades\Schema`) with a fixed string, in PHP outside `test/`, `tests/` and `spec/` |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.eloquent-table-name` | pattern_matched | an Eloquent model (a class whose `extends` chain, resolved through `namespace` and `use` statements, reaches `Illuminate\Database\Eloquent\Model` or `Illuminate\Foundation\Auth\User`) with a fixed `protected $table`, its own or the nearest ancestor's in the repository |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.eloquent-default-table-name` | name_matched | an Eloquent model without `$table`: Laravel's `Str::snake(Str::pluralStudly(class_basename))`, the last word pluralized by doctrine/inflector 2.0's English rules (`PlaylistFolder` is `playlist_folders`, `Person` is `people`); a `Pivot` without `$table` is left unresolved, because Laravel names it from the relation |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.eloquent-call` | pattern_matched | a static call `Model::method(...)` on an Eloquent model, reading (`find`, `where`, `all`, `first`, `count`, ...) or writing (`create`, `insert`, `upsert`, `destroy`, `updateOrCreate`, ...); a reading start whose chain reaches `update`, `delete`, `increment`, ... also WRITES |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.laravel-db-table` | pattern_matched | `DB::table('name')` (`Illuminate\Support\Facades\DB`) with a fixed string, its alias (`as x`) and schema dropped, READS, and WRITES when the chain reaches a writing method |
| File -[:DECLARES]-> DbTable | `data-contracts.sequelize-migration-table` | pattern_matched | `createTable('name', ...)` or `createTable({ tableName })`, or the new name of `renameTable`, called on `queryInterface` or `getQueryInterface()` with a fixed name, as Sequelize migrations do; the receiver is not type-checked |
| Symbol\|File -[:MAPS_TO]-> DbTable | `data-contracts.sequelize-table-name` | pattern_matched | a Sequelize model with a fixed `tableName` option: a class whose `extends` chain reaches `Model` of `sequelize`, `@sequelize/core` or `sequelize-typescript` and that is decorated with `@Table` or initialized by `X.init(attributes, options)` in its file, or a `define('Name', attributes, options)` call in a file importing Sequelize or on a receiver named `sequelize`; the edge starts at the class, else at the declaration holding the `define` |
| Symbol\|File -[:MAPS_TO]-> DbTable | `data-contracts.sequelize-default-table-name` | name_matched | a Sequelize model without `tableName`: Sequelize 6's name, the model name (`modelName`, else the class or `define` name) pluralized by the inflection package 1.13.4 (`Person` is `People`), underscored with `underscored` (`user_profiles`) and kept with `freezeTableName`, the model's options over the `define` options of `new Sequelize` or `config/config.json`; options that are not literals, spread, or set differently in several places leave the name unresolved |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sequelize-call` | pattern_matched | a static query (`findAll`, `findOne`, `findByPk`, `count`, ...) or persistence (`create`, `bulkCreate`, `update`, `destroy`, `upsert`, ...) method, `findOrCreate` both, on a model named by a local or imported binding (`User.findAll`, `db.User.create`, `sequelize.models.user.count`): the one model with that model, class or variable name in the caller's namespace, else in the repository |
| Symbol\|File -[:READS {relation, loaded_with}]-> DbTable | `data-contracts.sequelize-include` | pattern_matched | a reading static call linked by `sequelize-call` whose options object (the first argument, or the one after the key for `findByPk`) has an `include` naming a model (the model, `{ model }`, an array of them, and nested `include`s) also reads that model's table, as Sequelize documents; the model name resolves as the call's own receiver does. `relation` is the path of model names, `loaded_with` the called model's table. Includes by association name (`{ association: 'x' }`, a string) are not read. sequelize/express-example (not tuned on): both include sites |
| Symbol\|File -[:MAPS_TO]-> DbTable | `data-contracts.doctrine-table` | pattern_matched | a Doctrine entity (`#[ORM\Entity]` attribute, `@ORM\Entity` docblock annotation, or `<entity>` of a `.orm.xml` mapping, which takes precedence over the class) with a fixed `Table` name; a subclass in a `SINGLE_TABLE` hierarchy takes its root entity's table, a `JOINED` subclass its own, and mapped superclasses and embeddables give none. Also a fixed `JoinTable` name on a property. Names resolve through `namespace` and `use` statements |
| Symbol\|File -[:MAPS_TO]-> DbTable | `data-contracts.doctrine-default-table` | name_matched | a Doctrine entity without a `Table` name: its short class name under the configured naming strategy, read from the `naming_strategy` of the Symfony `doctrine` configuration or a bootstrap's `setNamingStrategy(new UnderscoreNamingStrategy(...))`. The default strategy keeps the name (`BlogPost`), `underscore` snake-cases it (`blog_post`), number aware (`oauth2_client`) with `underscore_number_aware` or from ORM 3, whose version comes from `composer.lock`, else `composer.json`. A custom strategy, or a `loadClassMetadata` listener that calls `setPrimaryTable`/`setTableName`, leaves the repository's Doctrine tables unresolved |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.doctrine-call` | pattern_matched | READS: a repository's own `createQueryBuilder` and finders (the repository's entity from `parent::__construct($registry, X::class)` or the entity's `repositoryClass`), finders (`find`, `findBy`, `findOneBy`, `findAll`, `count`, `matching`, magic `findByX`) on a property or parameter typed with the repository class, unless the repository declares that method, `getRepository(X::class)` finders, `find(X::class, ...)` and query builder `from(X::class, ...)`. WRITES: `update(X::class, ...)`, `delete(X::class, ...)`, and `persist`/`remove` of a variable typed with the entity (a parameter, a property, or `new X()` in the method) |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.doctrine-dql` | pattern_matched | DQL passed to `createQuery` or `setDQL`, read as PHP text is (literals, heredocs, `.` joins, local variables) with `X::class` parts resolved: the entities its FROM and JOIN clauses name are read, the target of UPDATE or DELETE is written. Names are fully qualified or `Bundle:Entity` aliases, which resolve through the bundle class of that name in the repository (`AppBundle:Post` is `App\Entity\Post` when `AppBundle` is in `App`); association joins (`JOIN p.tags t`) are not followed |
| Symbol\|File -[:MAPS_TO]-> DbTable | `data-contracts.mongoose-collection` | pattern_matched | a Mongoose model (`model('Name', schema)` on mongoose, a connection from `createConnection`/`useDb`, the `model` import of mongoose, or a parameter typed `typeof import('mongoose')`, `typeof mongoose` or `Mongoose` whose name no other parameter or variable of the file declares; declared anywhere, including a factory's `return`) with a fixed `collection` argument (a literal or a `const` of the file), or whose schema (`new Schema(fields, options)` or `Schema(fields, options)` in the file, or imported from a repository file) sets a fixed `collection` option; options are read through literals, spreads, constants of the file or imported from a repository file, and `Object.assign`/lodash merges. NestJS models are read too: `MongooseModule.forFeature([{name, schema, collection}])` declares a model, and a schema made by `SchemaFactory.createForClass(C)` takes the `collection` of `C`'s `@Schema(options)`. A discriminator (`Base.discriminator('Name', schema)`) maps to its base's collection and carries `discriminator_of`. A MongoDB collection is a DbTable |
| Symbol\|File -[:MAPS_TO]-> DbTable | `data-contracts.mongoose-default-collection` | name_matched | a Mongoose model without a collection: the model name lowercased and pluralized by mongoose's default pluralize (`UserHistory` is `userhistories`, `Person` is `people`), the same under every mongoose major the `package.json` files allow (mongoose 6 added `goose`, 7 added `human`); a name the allowed majors disagree on, a collection or schema the code does not fix, or a custom `mongoose.pluralize(fn)` leaves the model unresolved |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.mongoose-call` | pattern_matched | a static query (`find`, `findOne`, `findById`, `countDocuments`, `aggregate`, ...) or write (`create`, `insertMany`, `updateOne`, `deleteMany`, `bulkWrite`, ...) method, `findOneAndUpdate` and its kin both, on a model: a binding of it in the file, an import or `require` that resolves (through `module.exports`, `export`, re-exports and namespace members) to the file exporting it, `mongoose.model('Name')`, `mongoose.models.Name`, `this` inside the schema's statics (`schema.statics`, `schema.static()`, static methods of a class given to `schema.loadClass()`), or `this.prop` where `prop` is a constructor parameter or field of the class decorated `@InjectModel(name)` (a string or `X.name`) from `@nestjs/mongoose` |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.mongoose-repository-call` | pattern_matched | a model held in a field of a repository class: a subclass's constructor passes the model to `super(...)` and a base class sets the field from that constructor parameter (`constructor(protected model: Model<T>)` or `this.f = model`). It links `this.field.find()` in the subclass, and a method the subclass inherits, called on `this` or on a property whose declared type is the class (a typed constructor parameter or field, or `= new X()`), with the reads and writes of that method's body and of the methods it calls on `this`, dispatched from the subclass. `const doc = new this.field(data)` followed by `doc.save()` is a write. The base class's own calls are not linked, since they act on every subclass's model; a method the subclass declares is not linked at its callers, because its body carries the edges |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.mongodb-collection` | pattern_matched | a MongoDB driver collection opened by its literal name, `<db>.collection('name')`, in a file importing `mongodb`, `mongoose` or `mongoskin` (or typing `typeof import('mongoose')`) or below a `package.json` that depends on one (Node resolves the module from there; NodeBB keeps its manifest in `install/package.json` and stays unread), on a database handle: `x.db`, `x.db(...)`, `x.connection`, `a \|\| b` or `a ?? b` of handles, or a name the file binds (declarations and plain assignments; `let db;` alone binds nothing) only to handles or types as mongodb's `Db`. The method on the collection, directly, through a variable holding it in the same function, or through `this.f` anywhere in the file when the collection is assigned to `this.f`, gives READS (`find`, `aggregate`, `watch`, `stats`, ...) or WRITES (`insertOne`, `updateMany`, `drop`, `ensureIndex`, `initializeUnorderedBulkOp`, ...), and any other use both. On Countly (labels of #197) this links 577 of 1,148 accesses with 0 wrong, up from 16; the rest go through function parameters and names bound to values the file cannot see (`countlyDb = dbs[0]`). The collection is the same DbTable as a Mongoose model's |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.document-collection` | resolved | One model for document databases across languages: a type system resolves the call to a driver's method (Go: go/types; Python: the scip-python index) and the drivers' documented API says whether it opens a collection, reads or writes (MongoDB: `Database.Collection`/`get_collection`; `Collection.Find`, `find_one`, `aggregate`, `InsertOne`, `update_many`, `delete_one`, `find_one_and_update`, ... in Go, pymongo and motor; Firestore: `Client.Collection`/`collection`, `DocumentRef.Collection`, `CollectionGroup`; `DocumentRef` get, set, update, delete, `CollectionRef` stream, add, `Query.Documents`, and a `Transaction`'s, `WriteBatch`'s or `BulkWriter`'s get, set, create, update, delete). Type and method names compare without case, underscores, `Async`/`AsyncIOMotor`/`Base` prefixes, with `Reference` read as `Ref`. A read or write is tied to the collection its receiver or arguments start from: an opener with a constant name (a path counts by its last collection segment); a name whose declaration (the SCIP index, across modules; else an assignment before it in the function, a closure seeing its enclosing function's) assigns it from one; a call of a repository function whose body opens exactly one collection, itself or through another such function; and, for pymongo, where the driver opens a collection by attribute or item access on a database, the collection receiver's own value when it is such an access (`db.users`, `db["users"]`) whose name the repository does not declare. A name read from configuration opens no known collection. Checked on repositories nobody tuned on: wild-workouts-go-ddd-example (Go, Firestore) 15 links, a Go MongoDB service 5, a FastAPI pymongo app 16 (`users` through `User = db.users` in another module, `posts`), a Flask Firestore app 4; none wrong. |
| File -[:DECLARES]-> DbTable | `data-contracts.knex-create-table` | pattern_matched | `K.schema.createTable('t', ...)` or `createTableIfNotExists` (also after `withSchema`) on a Knex instance as `data-contracts.knex-query` defines one; `K.schema.table` (an alter) is not a declaration. Used only for a table the file's schema builder replay (`knex-schema-table`) does not declare, such as one created with no column calls |
| File -[:DECLARES]-> DbTable | `data-contracts.knex-schema-table` | pattern_matched | Knex schema builder migrations of a directory (`schema.createTable`/`createTableIfNotExists`, `alterTable` or `table`, `dropTable(IfExists)`, `renameTable`, outside a migration's `down`), written out as SQL (`extract_knex_schema`) and replayed in file order as SQL migration files are: the tables left. A table name is a string literal or a module-level constant of the file |
| File -[:DECLARES]-> DbColumn | `data-contracts.knex-schema-column` | pattern_matched | the columns those migrations leave: a column type method on the callback's table parameter (`t.string('c')`, `t.integer('c')`, `t.uuid('c')`, the others Knex documents; `increments()` names `id`; `timestamps()` adds `created_at` and `updated_at`), less `dropColumn(s)`/`dropTimestamps`, renamed by `renameColumn` |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.kysely-scip` | resolved | a scip-typescript index resolves the called method to Kysely's own `selectFrom`, a join (`innerJoin`, `leftJoin`, `rightJoin`, `fullJoin`, `crossJoin`, lateral joins), `insertInto`, `replaceInto`, `updateTable`, `deleteFrom` or `mergeInto`; its first argument is a string literal (alias dropped) or an array of them; selects and joins READ, the others WRITE |
| File -[:DECLARES]-> DbTable | `data-contracts.kysely-schema-table` | pattern_matched | in a file importing `kysely`, schema builder migrations (`.schema.createTable('t')`, `alterTable` with `addColumn`/`dropColumn`/`renameColumn`/`renameTo`, `dropTable`, outside a migration's `down`) written out as SQL and replayed per directory in file order, as Knex schema migrations are: the tables left |
| File -[:DECLARES]-> DbColumn | `data-contracts.kysely-schema-column` | pattern_matched | the columns those migrations leave (`addColumn('c', type)` on `createTable` or `alterTable`, less `dropColumn`, renamed by `renameColumn`) |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.kysely-scip` | resolved | a Kysely statement the index resolves (no `with`, `union` or second statement in the chain) written out as SQL from its clauses (`select`, `where`, `whereRef`, `having`, `orderBy`, `groupBy`, the joins, `values`, `set`, `returning`) and read by sqlglot as Knex queries are; table and column names go through the package's `CamelCasePlugin` when one is constructed (its `upperCase`, `underscoreBeforeDigits` and `underscoreBetweenUppercaseLetters` options read from the call, matching Kysely's own output), and the same mapping applies to its schema migrations. Clauses added where a variable or a function's return holds the query (`tables.script_method_chain`) count too; one of those the statement cannot take (a callback, maybe not run) is left out instead of the statement |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.knex-query` | pattern_matched | in a file importing `knex` or below a `package.json` depending on it, a Knex query names the table by a literal, or by a name bound to one by a module-level `const` of the file or imported by name from the one project module that declares it (when no function around the use declares that name again): `K('t')` (type arguments allowed), `K.table('t')`, `K.batchInsert('t', ...)`, or `table`, `from`, `into` and the `*join` methods in a builder chain rooted at a Knex instance outside `K.schema`. An instance is a name `knex` or a `.knex`/`.#knex` property, a name bound to a call of the imported knex factory, a parameter, property or constructor parameter property typed `Knex`, `Knex.Transaction`, `Knex.QueryBuilder`, a type alias the file declares once for one of them, or a union of them (and a name destructured as such a property, or cast `as Knex.Transaction`), or the parameter of a callback passed to an instance's `transaction()`. Alias (`t as x`) and schema are dropped, and names of common table expressions the file defines (`.with('x', ...)`) are not tables. `insert`, `update`, `del`/`delete`, `truncate`, `increment`, `decrement`, `upsert` or `merge` on the chain (or on a variable holding the query, in the same function) gives WRITES, plus READS with `select`, `first`, `pluck` or an aggregate; anything else gives READS, and a joined table is always READS. Query-builder callbacks (`function () { this.from('t') }`, `qb => qb.from('t')`) and builders kept in other object fields (Ghost's seeders' `this.transaction`) are not read. The position is the table argument's |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.knex-query` | pattern_matched | a Knex query (no raw clause) written out as SQL, with its joins (`join`, `leftJoin` and the others, on two columns or an object of them; table aliases kept) and, for a query held in a variable, the calls made on the variable later in the function (Knex builders change in place: a read with every clause but the writes, a write with all of them), every name written as the package's configured identifier mapper writes it (objection's `knexSnakeCaseMappers`, its options read from the call; the same mapping applies to schema builder migrations; a package configuring two different mappers gets none), and read by sqlglot against the table's columns: the selected columns (`select`, `first`, `pluck`, `column`, `distinct`, `returning`; none selected reads every column), the columns conditions name (`where` and its forms, as a column and value or an object of columns; `having`, `orderBy`, `groupBy`), and the columns a write sets (keys of the objects `insert`/`upsert`/`update` take, `update('c', v)`, `increment('c')`). A clause whose columns the code does not fix (a variable, a spread, a nested condition callback) leaves the query's columns unread |
| Symbol -[:MAPS_TO]-> DbTable, DbTable -[:HAS_COLUMN]-> DbColumn | `data-contracts.bun-table`, `data-contracts.bun-column` | resolved | a struct the Go type checker reads embedding `bun.BaseModel` (`schema.BaseModel`) whose bun tag names its table (`table:` option, else the tag name; schema dropped; bun's inflected default is not read); its exported fields are columns: the `column:` option, else the tag name, else bun's `internal.Underscore` of the Go name (fields tagged `-`, `rel` or `m2m` hold none), declared where migrations give none |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.bun-query` | resolved | `Model(x)` (x through pointers and slices a bun model type) or `Table("t")` (a name the code fixes) on a bun query builder the type checker types: `SelectQuery` reads, `InsertQuery`/`UpdateQuery`/`DeleteQuery`/`MergeQuery` write. Builders behind an app's own interface are not followed |
| Symbol -[:MAPS_TO]-> DbTable, DbTable -[:HAS_COLUMN]-> DbColumn | `data-contracts.beego-table`, `data-contracts.beego-column` | resolved | a struct the Go type checker types as a value given to a beego ORM method (`github.com/beego/beego/v2/client/orm`, `astaxie/beego/orm`) or registered with `RegisterModel*`: its table is its `TableName()` constant, else beego's `snakeString` of the type name, with a `RegisterModelWithPrefix`/`WithSuffix` literal or constant around it (a prefix from configuration leaves the plain name); columns as `getColumnName` names them (`column(...)` tag, else `snakeString`, `_id` for `rel(fk)`/`rel(one)`; `-`, `reverse` and `m2m` fields hold none; only tagged names when the repository sets a name strategy) |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable, -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.beego-query` | resolved | an `Ormer` method given such a model (`QueryTable`, `Read`, `LoadRelated` read; `Insert`, `Update`, `Delete` write; `ReadOrCreate` both) or `QueryTable` given a name the code fixes (after an unknown prefix, the model table of that name); a `QuerySeter` `Update`/`Delete` writes the table its chain's `QueryTable` names, and `Filter`/`Exclude`/`OrderBy`/`Values*` expressions read their first column; `Read`/`Update` column arguments are read/written. A `QuerySeter` reached through a variable, a reassignment or a module function's return (gofacts `return`/`held_call` facts joined by `tables.go_held_values`) counts as its chain; one passed in as a parameter is not followed |
| File -[:DECLARES]-> DbTable, DbTable -[:HAS_COLUMN]-> DbColumn | `data-contracts.ent-table`, `data-contracts.ent-column` | pattern_matched | a Go file ent generated (`// Code generated by ent, DO NOT EDIT.`) with a `Table` string constant declares the schema type's table; its `Field*` constants are the columns (under the Go field name: `FieldCreatedAt` is `CreatedAt`), declared where migrations give none |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable, -[:WRITES_COLUMN]-> DbColumn | `data-contracts.ent-builder-call` | resolved | outside generated files, the Go type checker types a call's receiver as a builder ent generated for that type in the package above it (`UserClient`, `UserQuery`, `UserSelect`, `UserGroupBy` read; `UserCreate`, `UserCreateBulk`, `UserUpdate`, `UserUpdateOne`, `UserDelete`, `UserDeleteOne` write): a method running the statement (`Only`, `All`, `First`, `Count`, `Exist`, `IDs`, `Scan`, `Get`, `Save`, `Exec` and X forms) reads or writes the table, and `Set*`/`SetNillable*`/`Add*`/`Clear*` on a writing builder write the field's column |
| Symbol\|File -[:READS_COLUMN]-> DbColumn | `data-contracts.ent-predicate` | pattern_matched | a call of a generated field predicate (`user.NameEQ`, `user.AgeGT`: the field's Go name and `EQ`, `NEQ`, `In`, `NotIn`, `GT`, `GTE`, `LT`, `LTE`, `Contains`, `HasPrefix`, `HasSuffix`, `EqualFold`, `ContainsFold`, `IsNil`, `NotNil`) from a file importing the type's package by its import path |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.mikro-orm-table`, `data-contracts.mikro-orm-default-table-name` | pattern_matched | a class decorated `@Entity` from a `@mikro-orm` package, not abstract: `tableName` (or `collection`), else MikroORM's default naming strategy: the class name in snake_case (`UnderscoreNamingStrategy`), kebab-case below a package depending on `@mikro-orm/mongodb` (`MongoNamingStrategy`); a configured `namingStrategy` is not read |
| DbTable -[:HAS_COLUMN]-> DbColumn | `data-contracts.mikro-orm-column` | pattern_matched | properties of the entity and the classes it extends decorated `Property`, `PrimaryKey`, `SerializedPrimaryKey`, `Enum`, `ManyToOne` or an owning `OneToOne`: `fieldName`, else the strategy's `propertyToColumnName` (`_id` after a SQL join column). Declared where migrations give the table no columns |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable, -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.mikro-orm-call` | pattern_matched | in a file importing `@mikro-orm` or below a package depending on it, an EntityManager or repository method (`find`, `findOne`, `findAll`, `findAndCount`, `count`, ... read; `create`, `insert`, `nativeUpdate`, `nativeDelete`, `upsert`, ... write) on an entity of a unique class name: an EntityManager call's first argument, or the entity of the repository its receiver holds (`EntityRepository<X>` or a project class extending it, `@InjectRepository(X)`, `em.getRepository(X)`). `persist`/`persistAndFlush`/`remove`/`removeAndFlush` write the entity of the instance they take (`new X()`, `create`/`findOne` results, or typed `X`). Where-object keys read their columns, data-object keys write them. Repositories typed only in another file's object type are not followed |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.tortoise-table`, `data-contracts.tortoise-default-table-name` | pattern_matched | a Python class extending Tortoise ORM's `Model` (from `tortoise` or `tortoise.models`, directly or through project classes of a unique name), not abstract: `Meta.table`, else the class name in lower case as Tortoise names it (a configured `table_name_generator` is not read) |
| DbTable -[:HAS_COLUMN]-> DbColumn | `data-contracts.tortoise-column` | pattern_matched | each field assigned a tortoise field class (inherited ones too): `source_field`, else the field name, with `_id` for `ForeignKeyField`/`OneToOneField`; an implicit `id` without a primary key field; many-to-many and backward relations hold none. Declared where migrations give the table no columns |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable, -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.tortoise-query` | pattern_matched | a queryset method on a class written by a Tortoise model's unique name (`User.filter(...)`, `models.User.create(...)`; the chain's methods decide reads and writes as Django's do, plus `get_or_none`), or `save()`/`delete()` on an instance (`self` in a model method, a name its function assigns only from the model's constructor or queries, or types as the model). Keyword arguments of `filter`/`exclude`/`get`/`get_or_none`/`get_or_create`/`update_or_create` read the fields they name (before `__`), those of `create`/`update` write them |
| (all Python query chains above) | `data-contracts.django-*`, `tortoise-query`, `sqlalchemy-*session-query`/`model-query` | as each rule | a query value held in a variable (`qs = M.objects.filter(...)`; `qs = qs.exclude(...)`; `qs.delete()`) or returned by a function of the module (`def active(): return M.filter(...)`, called as `active()`, `self.f()` or `cls.f()`) goes on as if chained (`tables.python_chain_segments`): methods called in the same function count for the original access, those called in another function give that function its own read or write. Loops over a query and values passed as parameters are not followed |
| Symbol -[:MAPS_TO]-> DbTable, DbTable -[:HAS_COLUMN]-> DbColumn | `data-contracts.peewee-table`, `data-contracts.peewee-default-table-name`, `data-contracts.peewee-column` | pattern_matched | a class extending peewee's `Model` or a playhouse model class (imported by name, with `*`, or through the module), directly or through project classes of unique names: `Meta.table_name` (`db_table` in peewee 2), else peewee's default (lower-cased name, or its snake case under `legacy_table_names = False`); `table_function` models and field-less base classes other models extend get none. Columns: `column_name`, else the field name (`_id` added for `ForeignKeyField`), implicit `id` unless a field or `Meta.primary_key` sets one; `ManyToManyField` holds none |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable, -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.peewee-query` | pattern_matched | a query method on a class written by a peewee model's unique name (`select`/`get`/`filter`/`count` read; `create`/`insert*`/`replace*`/`update`/`delete*`/`bulk_*` write; `get_or_create` both), `save()`/`delete_instance()` on an instance, and models given to `join`/`switch`/`select` of a chain starting at a model (read). `Model.field` anywhere reads the column; a `Model.field` dict key given to `update`/`insert`/`replace` writes it; keyword arguments of `get`/`filter` read and of `create`/`update` write the fields they name |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.objection-model-table` | pattern_matched | a class extending objection's `Model`, directly or through classes of the project (bases followed through the file, the project modules its imports resolve to, and relative `require`s), whose static `tableName` is a string (a static property or a getter returning one); the name goes through the package's identifier mapper as Knex queries do |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable, -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.objection-query` | pattern_matched | `X.query()` on a name standing for such a model (declared in the file or imported from the project module declaring it), on a field or parameter typed `ModelClass<X>` (objection's) or `typeof X`, or `this.query()` in a static method of a model, starts a Knex query on its table, read as `data-contracts.knex-query` reads one. objection's writing methods (`patch`, `insertAndFetch`, `patchAndFetch(ById)`, `updateAndFetch(ById)`, `deleteById`, `insertGraph`, `upsertGraph`, `relate`, `unrelate`) write it; `findById` and the `*ById` methods compare the model's `idColumn` (`id` unless the class sets a string). Graph writes leave their columns unread. `X.relatedQuery('r')` and `inst.$relatedQuery('r')` run on the related table (and a many-to-many relation's join table, `join.through.from`): the relation is read from the model's `relationMappings` (an object, a getter returning one or a function returning one), its table the `modelClass` model's or `join.to`'s; an instance's model is `this` in a method of the model, a name its function types as the model or assigns only from a query of it, else the one model declaring that relation. `inst.$query()` runs on the instance's model table. An eager load (`withGraphFetched`, `withGraphJoined`, `eager`, `joinEager`, `fetchGraph`) with a literal relation expression (`'[pets, children.[toys]]'`, modifiers and aliases dropped) reads each relation's table along each path |
| File -[:DECLARES]-> DbTable | `data-contracts.prisma-model` | resolved | a model of a `.prisma` schema as Prisma's own schema engine reads it (`get_dmmf` of the `@prisma/prisma-schema-wasm` build the project's Prisma pins, or, for Prisma 4.16 and earlier, which pin engines no wasm build was published for, the oldest build of the same major version): its `@@map` name, else the model name. A schema with no Prisma version up its tree, a build npm cannot fetch, or a schema the engine rejects is unread and named in a `prisma_schema_unread` warning, and the run is partial |
| DbTable -[:REFERENCES_TABLE]-> DbTable | `data-contracts.prisma-foreign-key` | resolved | a relation field with `fields` and `references` as Prisma's schema engine reads it (`relationFromFields`, `relationToFields`, `relationOnDelete` of `get_dmmf`): the model's table holds a foreign key to the related model's table. Column names are the `@map` names. Implicit many-to-many join tables (`_AToB`) are not read |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.prisma-client` | pattern_matched | `<client>.<model>.<method>(...)` in TypeScript or JavaScript, `<model>` being a model's client name (first letter lower case) and `<method>` a reading (`findMany`, `findUnique`, `count`, ...) or writing (`create`, `update`, `upsert`, `delete`, ...) method; the model of the caller's own namespace wins, else the one model of the repository with that name |
| Symbol\|File -[:READS {relation, loaded_with}]-> DbTable | `data-contracts.prisma-relation-load` | pattern_matched | a Prisma Client call linked by `prisma-client` whose `select` or `include` returns a relation (set to `true` or to its own query arguments, at any depth) also reads the related model's table, as Prisma documents; `relation` is the dotted path, `loaded_with` the called model's table. nestjs-prisma-starter (not tuned on): `include: { author: true }` reads the user table |
| DbTable -[:HAS_COLUMN]-> DbColumn, File -[:DECLARES]-> DbColumn | `data-contracts.prisma-column` | resolved | a scalar field of a Prisma model as Prisma's schema engine lists it in the DMMF, under its `@map` name, for a model table whose migrations give no columns (no Prisma Migrate SQL, `db push` projects). The DMMF leaves out `Unsupported(...)` and `@ignore` fields, so the table is not marked `columns_read`. Where the migrations give the columns, each field maps to the table's column of its `@map` name (exactly, else case-insensitively) and none is declared; a field with no such column is counted `field_not_a_table_column`. Counted in `prisma_columns` |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.prisma-column-key` | pattern_matched | a key of a Prisma Client call's arguments (`data-contracts.prisma-client`) that names a field of the model in Prisma's DMMF. Keys of `where`, `cursor`, `having` (with `AND`/`OR`/`NOT`, compound unique keys and relation filters `some`/`every`/`none`/`is`/`isNot` on the related model), `select`, `orderBy`, `distinct`, `by` and aggregates read; keys of `data`, `create` and `update` write, and a relation key there writes the foreign key fields the model holds, its nested `create`, `createMany`, `connectOrCreate`, `upsert`, `update` and `updateMany` writing (and `connect`, `delete`, `disconnect`, `set` reading) the related model's fields. A relation in a `select` or `include` reads its foreign key fields. Objects are read through conditionals (both branches), spreads of object literals and `.map` callbacks returning them. The same keys are read in objects written for a Prisma input type outside a call, where a scip-typescript index resolves the type name to the client's (`const where: Prisma.UserWhereInput = {...}`, later `where = ...`/`where.name = ...` assignments to it, a function declared to return one, `satisfies`, `Prisma.validator<...>()`; counted `typed_inputs`). Prisma Client types these objects by the model's fields, which scip-typescript records as local keys, not references. The call's READS or WRITES edge carries `columns_resolved: true` when every key is read and names a field, and, for a read, the call returns only selected fields (a `select` without whole relations, or a count, aggregate or groupBy). Counted in `prisma_columns` |
| Symbol\|File -[:READS_COLUMN]-> DbColumn | `data-contracts.prisma-scip-column-read` | resolved | a reference a scip-typescript index resolves to a scalar of a model's payload type in the Prisma Client `prisma generate` writes (`$UserPayload` scalars: `user.email` on any row type of the model) or of its groupBy row (`UserGroupByOutputType`); the model of the reader's namespace wins. A row read through a `select` has no such symbol and is covered by the select's keys |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.typeorm-entity-name` | pattern_matched | a class decorated with TypeORM's `@Entity("name")` or `@Entity({ name })` (imported from `typeorm`, aliases followed); with `schema: 's'` the table is `s.name`, the name raw SQL gives it (a default-named entity's too) |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.typeorm-default-table-name` | name_matched | `@Entity()` without a name: the name TypeORM's own `DefaultNamingStrategy.tableName` gives the class (`HTTPRequestLog` is `http_request_log`), run by `deepthought.analysis.adapters.frameworks.typeorm.naming` (`typeormnames/names.js`) at the typeorm release the entity's project pins: installed `node_modules/typeorm`, else a lockfile entry (npm, pnpm, yarn, bun), else the newest release of the declared range (`npm view`), installed into the cache with `npm install --ignore-scripts`. Custom naming strategies are not read. An entity whose release cannot be found or installed gets no table, named in a `typeorm_naming_unread` warning, and the run is partial |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.typeorm-child-entity` | pattern_matched | a class decorated with `@ChildEntity` (single-table inheritance): the table of the entity it extends by name, through any number of child levels |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.typeorm-repository` | pattern_matched | `getRepository(Entity)` or `@InjectRepository(Entity)` in a file importing `typeorm` or `@nestjs/typeorm`, resolved like Prisma models by class name. A repository called with a read method (`find`, `findOne`, `count` and the like) only READS, one called with a write method (`save`, `update`, `delete`, `remove` and the like) only WRITES, and any other use does both. Where a scip-typescript index resolves the `getRepository` or `@InjectRepository` name, `typeorm-scip` reads each call, and this rule gives way in a file where that reading linked the entity's table and typed every repository call's entity (`typeorm_name_rule_replaced` counts them); elsewhere in such a file (the checker typed no `Repository<E>` receiver) it still links, as weaker evidence (`typeorm_name_rule_kept`); where the index covers the file but records no symbol, or only a local one, there (its imports did not resolve) it read nothing, and the use is counted as `typeorm_index_unresolved` |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.typeorm-scip` | resolved | each call whose method the scip-typescript index resolves to a read (READS) or write (WRITES) method of TypeORM's `Repository`, `TreeRepository`, `MongoRepository` or `EntityManager`, at the method's name; the entity is the receiver's declared type `Repository<E>`, or a project class the index resolves it to that extends `Repository<E>` (a property, constructor parameter property, parameter or variable, or `this` in a class extending it), TypeORM's `getRepository(E)` called on a `DataSource`, `Connection` or `EntityManager` (or a variable holding it), or an entity manager method's first argument, every name resolved through the index. `create`, `merge` and other methods that touch no table give no edge. A query builder (`createQueryBuilder` that the index resolves to TypeORM's, on a repository, entity manager, data source, connection or query runner) gives one edge on that line to its root table: the repository's entity, the entity argument, else the entity class or literal table name of the chain's first `from`, `into` or `update` (a name the chain declares with `addCommonTableExpression` is not a table). It is WRITES when the chain calls TypeORM's `insert`, `update`, `delete`, `softDelete` or `restore`, else READS; joined relations give no edge. A `relation(...)` builder writes the related side (a foreign key, or a many-to-many junction table), not its root, so it gives no edge (`relation_builders`). The metric `typeorm_scip` counts `linked`, `no_scip_index`, `not_typeorm`, `entity_unknown`, `not_an_entity`, `builders` (linked query builders), `relation_builders` and `generic_bindings` (`typeorm-generic-binding`). The TypeScript checker types the receivers only with TypeORM's declarations in `node_modules`: a workspace without them (a fresh checkout: the indexers install into a copy they remove) is copied and installed as for scip-typescript, and the checker reads the copy; `receiver_packages` says how (`present`, `installed`, `partial`, `failed`). On Gitpod, without it, 192 repository calls had no entity and 17 linked; with it 3 and 206. An `@Entity` imported from a `typeorm/...` deep path counts as TypeORM's |
| Symbol\|File -[:READS {relation, eager, loaded_with}]-> DbTable | `data-contracts.typeorm-relation-load` | resolved | a find linked by `data-contracts.typeorm-scip` that returns entities (`find`, `findOne`, `findBy` and the like) also reads the table of each relation it loads, as TypeORM documents: the relations its entity marks `eager: true` (unless the find sets `loadEagerRelations: false`), those its `relations` option names (object keys, or strings with a dotted name for a relation of a relation), and the eager relations of each entity so loaded. `relation` is the path from the found entity, `eager` whether the last step is an eager relation, `loaded_with` the found entity's table. A relation named in a string array also reads the foreign key it holds, as the object form did. Query builders' joins give no edge. nestjs-realworld: 9 loads (the comments handler now reads the comment table through the article's eager relation); nestjs-boilerplate (not tuned on): 30 on 9 finds, nested eager session -> user -> role/status/photo |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.typeorm-sql` | resolved | a `query` call that the scip-typescript index resolves to TypeORM's (`Repository`, `EntityManager`, `DataSource`, `Connection` or `QueryRunner`), whose SQL (string literals, template strings and `+` joins, unfixed parts dropped) names the table, read by the statement reader; no SQL driver import is needed |
| DbTable -[:HAS_COLUMN]-> DbColumn, File -[:DECLARES]-> DbColumn | `data-contracts.typeorm-column` | resolved | a property of a TypeORM entity, or of a class it extends, decorated with a column decorator (`@Column`, `@PrimaryGeneratedColumn`, `@CreateDateColumn` and the like), or a `@ManyToOne` (or `@OneToOne` with `@JoinColumn`) holding a foreign key. Its column is the name its options give, else the name TypeORM's own `DefaultNamingStrategy` gives at the release the project pins (`columnName`, or `joinColumnName` of the related entity's single primary column: `role` gives `roleId`), run by `deepthought.analysis.adapters.frameworks.typeorm.naming`. Where the table's migrations give its columns, the property maps to one of them (exactly, else case-insensitively; else counted `not_a_table_column`) and none is declared; else the column is declared. A project that sets a `namingStrategy` to `new X()` gets X's names instead (`naming_strategy_run`): X's file alone is compiled with the project's typescript and evaluated in a fresh context whose imports are the pinned typeorm's own modules (anything else is an empty module), under Node's permission model. When X cannot be found once (several strategy classes, none exported, no typescript), only the names its options give (`named_by_project_strategy`; the reason in `typeorm_naming_strategy_unread`). Counted in `typeorm_columns` |
| Symbol -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.typeorm-generic-binding` | resolved | a generic class's repository calls (as `typeorm-scip` reads them, query builders aside) whose receiver the TypeScript checker types by one of the class's own type parameters (`Repository<T>` in `class Store<T>`) have no entity of their own (`entity_unknown`); each workspace class that binds that parameter to a TypeORM entity by extending the generic class, directly or through generic bases (`class Users extends Scoped<User>` with `class Scoped<T> extends Store<T>`), as the checker resolves it, READS (and WRITES) the entity's table for the generic class's read (and write) calls. The edge is the binding class's, with the generic class (`generic`) and its methods (`methods`) on it: what calls the binding class's inherited lookups reaches the table through it. On crud (`TypeOrmCrudService<T>` holding a `Repository<T>`), 12 service classes bind it to 9 entities: 9 lookups the index left without an entity now reach their tables |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.typeorm-scip-column-access` | resolved | a reference the scip-typescript index resolves to a column property (`typeorm-column`): an assignment to it writes the column; an object key naming it reads it under a find option (`where`, `order`, `select`...), in an object a TypeORM find option type is declared for (an annotation, `as`, `satisfies`, or the parameter type of the project function called, as the index resolves them: `FindOptions*`, `Find*Options`), and in the criteria or arguments of a method the index resolves to TypeORM's `Repository` or `EntityManager` that reads (`update`'s first argument after the entity); it writes in values (`save`, `create`, `update`'s second, `DeepPartial`/`QueryDeepPartialEntity`, or a project's own method such as `update(values)`); a destructured name and any other access read it; a reference inside `typeof` is a type, not an access. A property a base class declares for several entities is not attributed (`reads_unattributed` on its columns) |
| Symbol\|File -[:READS_COLUMN]-> / -[:WRITES_COLUMN]-> DbColumn | `data-contracts.typeorm-column-key` | pattern_matched | a key of a TypeORM repository call's arguments (`typeorm-scip`) naming a column property of the call's entity: find options `where` (arrays of objects too, relations followed to the related entity), `select` (objects and string arrays), `order` and `relations` (the foreign key a joined relation holds) read; an `EntityManager` call's arguments are read after its entity argument; the criteria of `findBy`, `countBy`, `delete`, `softDelete`, `update` and the like read; the values of `save`, `insert`, `upsert` (through a nested `create(...)`) and `update` write, a relation there writing the foreign key it holds. A value that is not an object literal (a variable, a member, an awaited or non-`create` call, or a spread of one) is a whole entity object: it writes every column the entity maps (`entity_written_whole` on the edge). A query builder's `values()` and `set()` objects write and an object given to `where()`, `andWhere()` or `orWhere()` reads (SQL text is not read). Objects are read through conditionals and `...(cond && {...})` spreads. scip-typescript does not resolve keys of TypeORM's mapped option types (FindOptionsWhere and the like) to the entity's properties, so they are read against the entity's metadata; a key the index already resolved is not repeated. The call's READS or WRITES edge carries `columns_resolved: true` when every argument is an object literal whose keys name properties or find options, and, for a find, a `select` limits the row; a query builder's edge carries it only for a write |
| File -[:DECLARES]-> DbTable | `data-contracts.drizzle-table` | pattern_matched | a variable holding a Drizzle table: `pgTable`, `mysqlTable`, `sqliteTable` or `singlestoreTable` imported from drizzle-orm's core modules, a schema's `.table`, or a `*TableCreator` whose function only wraps the name in fixed text (`` (name) => `app_${name}` ``), called with a literal name |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.drizzle-query` | pattern_matched | `from` and the joins (READS), `insert`, `update` and `delete` (WRITES) with a table variable, and `db.query.<name>.findMany`/`findFirst` (READS); the variable is followed through the file's declarations and its imports (relative, tsconfig `paths` aliases and workspace packages), aliases, re-exports and `export *` included. A module that holds the name but no table (a client-side collection called `posts`) gives no edge. An import the reader cannot follow to its end (an outside package, or a file it could not parse), a property of an imported object (`schema.users`) or a query key resolves to the one table variable of that name in the caller's namespace, else in the repository. Not used in files a scip-typescript index covers, where `drizzle-scip` reads each use; there it runs only where the index records no symbol, or only a local one, at the method (it could not type the call), and the metric `drizzle_scip` counts those as `index_unresolved` |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.drizzle-scip` | resolved | each use in a file a scip-typescript index covers whose method the index resolves to drizzle-orm (`from` and the joins READS, `insert`, `update` and `delete` WRITES, a relational query's `findMany`/`findFirst` READS), at the method's name; the table is the definition the index gives for the written name (the argument, the property of `schema.users` or the `db.query` key), matched to a variable holding a Drizzle table (`drizzle-table`), so imports, aliases, re-exports, `export *` and workspace packages are followed by the TypeScript checker. A method of another library (`cache.from(users)`) gives no edge. The metric `drizzle_scip` counts `linked`, `no_scip_index`, `index_unresolved`, `not_drizzle` and `not_a_table` |
| Symbol\|File -[:READS_COLUMN]-> DbColumn | `data-contracts.drizzle-scip-column-read` | resolved | a reference a scip-typescript index resolves to a property of a Drizzle table's columns object: `users.email`, `eq(users.id, x)`, or a selected row's `row.email` (Drizzle's inferred row types keep the property). The property's column is its builder's name argument (`text("email_address")`), else the name a helper builder it calls gives (`createdAt: createdAt()`, the helper found through the index and returning `timestamptz("created_at")...`), else its key; it must be a column of the table (`data-contracts.sql-column`), else it is counted `not_a_table_column` (a `casing` option, a column the migrations do not create). Columns spread into the table (`...timestamps`, `...softDeleteColumns()`) are found through the index too. A property such a spread shares between tables is attributed by the access's receiver (`posts.updatedAt`); a row's (`row.updatedAt`) names no one table, so it gives no edge, is counted `reads_unattributed`, and every column of that property gets `reads_unattributed: true`, which puts its tables' users under contract impact's `unresolved_users`. Counted in `drizzle_columns` |
| Symbol\|File -[:WRITES_COLUMN]-> / -[:READS_COLUMN]-> DbColumn | `data-contracts.drizzle-column-key` | pattern_matched | a key of the objects an insert's `values` (one or an array), an update's `set` or `onConflictDoUpdate`'s `set` writes, or of a relational query's `columns` reads, on a use `data-contracts.drizzle-scip` resolves to a table: Drizzle types those objects by the table's column keys, and the index records the keys as new properties, not references. The use's READS or WRITES edge carries `columns_resolved: true` when its table's columns are all mapped (no unresolved spread, a migration-known column set) and every key names a column of it; an object built elsewhere (`values(rows)`), a spread, an unknown key, or a relational query with an object `where`/`orderBy` or `extras` leave it off |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.python-sql` | pattern_matched | SQL starting with a reading or writing verb passed to `execute`, `executemany`, `executescript`, `exec_driver_sql`, `fetch`, `fetchrow`, `fetchval` or `raw`, in a module importing a DB-API driver, asyncpg, SQLAlchemy or `django.db`: a literal, implicit concatenation, an f-string or a `%`/`format` template (interpolated parts unfixed), or SQLAlchemy `text(...)` of one |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.script-sql` | pattern_matched | SQL starting with a reading or writing verb passed to `query`, `execute`, `raw`, `prepare`, `exec`, `run`, `all`, `get`, `each` or a pg-promise query method, in a JavaScript or TypeScript file importing a Node SQL driver (`pg`, `mysql`, `mysql2`, `mariadb`, `sqlite3`, `better-sqlite3`, `mssql`, `oracledb`, `@libsql/client`, ...) or `knex`: a literal, a template string or `+` concatenation (unfixed parts dropped), or pg's `{ text }` config. In such a file, or one importing a client whose queries are tagged templates (`slonik`, `postgres`, `@databases/*`, `sql-template-strings`, `sql-template-tag`), a tagged template whose text starts with such a verb is read the same way, whatever its tag (`sql\`...\``, `sql.type(schema)\`...\``): the template is the statement |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.sql-text` | pattern_matched | SQL written as text anywhere in a Python, JavaScript, TypeScript or Go file, whatever runs it (a driver call, a helper in another file, a constant, a request to another service): each outermost string expression (a literal, a template, `+` joins, Python's implicit concatenation, f-strings and `%`/`format` templates) is linked from the innermost declaration holding it when its text is whole SQL naming a table. The text must start with a statement verb written in one case (`SELECT` or `select`, never a sentence's `Select`); parts the code does not fix read as bind parameters, and a name holding one (`level${n}`) is unknown; sqlglot must parse it strictly (no token reading); and each statement needs the clauses prose lacks: a query's FROM (in lower case also a condition, join, order, grouping, limit, `*`, a function, a qualified name or more than one column), an insert's rows, an update's SET, a delete's condition unless written in capitals, a merge's source, and a truncate only in capitals. A name any text of the file defines as a common table expression (`WITH x AS (`, `, x AS (`, a fragment starting `x AS (`) is not a table there. When the whole text does not parse, a line holding only text the code does not fix is read as a fragment the code joins in (a join, a filter) and the text is read again without it. Tables another SQL rule already links from the same declaration are not linked again (two SQL texts of one declaration each keep their own links); counted in the `sql_text_anywhere` metric (`linked`, `linked_already`) |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable (and READS_COLUMN / WRITES_COLUMN) | `data-contracts.sql-file`, `data-contracts.sql-file-name` | pattern_matched, name_matched | SQL kept in a `.sql` file of the repository and read at run time: a Python, JavaScript, TypeScript or Go string that is a relative path to the file, or a Go `//go:embed` directive naming it, is the file's text, read as `sql-text` reads a string and linked from the declaration holding the path (the embedding variable for a directive). `sql-file`: the path resolves from the folder of the file writing it (`__dirname`, `Path(__file__).parent`, `go:embed`) or from the repository root. `sql-file-name`: it ends exactly one `.sql` path of the repository (read from a package or folder the code names elsewhere, as `importlib.resources.files(package)` does); a name two files end with links nothing. Files holding only DDL link nothing (`sql-text` reads queries and data changes). What reads the file is not checked |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.php-sql` | pattern_matched | SQL starting with a reading or writing verb passed to a PDO or mysqli `query`, `prepare` or `exec` method, a Doctrine DBAL `execute*`, `fetch*` or `iterate*` method, a `mysqli_*` or `pg_*` query function, or Laravel's `DB::select`, `DB::statement` and the like (also on `DB::connection(...)`): string literals, heredocs and nowdocs, `.` joins and `sprintf` templates (interpolated parts unfixed), or a local variable built from them; a variable's text is its last assignment in a block enclosing the call, or of an `if`/`else` whose every branch assigns it, plus every later assignment in a branch (each an alternative) and every `.=` append; the receiver is not type-checked |
| File -[:DECLARES]-> DbTable | `data-contracts.rails-schema-table` | resolved | `create_table` (and Scenic's `create_view`) with a literal name in a Rails schema file, `db/schema.rb` or `db/<name>_schema.rb` |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.active-record-table-name` | pattern_matched | an ActiveRecord model whose own `self.table_name`, or its STI base class's, is a literal (schema prefix dropped) |
| Symbol -[:MAPS_TO]-> DbTable | `data-contracts.active-record-default-table-name` | name_matched | a concrete model without `self.table_name`: ActiveRecord's `compute_table_name`, the demodulized class name underscored and pluralized by ActiveSupport 8.0's English rules plus the app's literal `acronym`, `irregular`, `uncountable` and string `plural`/`singular` inflections; prefixed as `full_table_name_prefix` does: with the literal `table_name_prefix` of the innermost enclosing module that defines one or of the innermost enclosing model, else with the class's own (a `self.table_name_prefix` method or literal assignment, inherited from its superclasses), or with the singular table name of an enclosing model; an STI subclass uses its base class's table |
| Symbol\|File -[:READS]-> / -[:WRITES]-> DbTable | `data-contracts.active-record-call` | pattern_matched | `Model.<method>` with an ActiveRecord query (`where`, `find`, `pluck`, `count`, ...) or persistence method (`create`, `insert_all`, `update_all`, `destroy_all`, ...), `Model` resolved by Ruby's lexical constant lookup (`Module.nesting`, then the top level) to a model of the repository; instance methods, associations and scopes are not read |

Tables are told apart by name (case-insensitive, without schema or quotes)
within a namespace. A module whose Spring configuration
(`src/main/resources/application.*`, as for service names) fixes one
`spring.datasource.url` uses that URL as its namespace, so services that
point at the same persistent database share its tables. Otherwise, and for
in-memory URLs (`:mem:`, `:memory:`), which give each process its own
database, a file whose deepest enclosing Compose build context is built
by services that name exactly one database in their `environment` uses that
database as its namespace: a connection URL (`jdbc:` dropped) whose host is a
service of the same Compose project (as compose-go loads it, see "Compose
services") running a database image (`postgres`,
`postgis`, `timescaledb`, `mysql`, `mariadb`, `percona-server`, `mongo`,
`cockroach`, `libsql-server`), keyed by the Compose file's directory, that
service and the URL's database. On openstatus (3836510) this puts the Go
`private-location` service's SQL (`DB_URL=http://libsql:8080`) on the same
`monitor`, `private_location` and `private_location_to_monitor` tables as the
TypeScript Drizzle schema the `server`, `dashboard` and `workflows` services
use (`DATABASE_URL=http://libsql:8080`); before, it read tables of its own
`go.mod`. Values are read as the loader interpolates them from the
project's `.env`; a value holding text no variable sets is not read, nor are
`env_file` entries, host/port/name variables split
across several keys and URLs fixed in code are not read. Otherwise the
namespace is the nearest package. One service's private
`owners` is therefore not another's. A table a package uses but does not
declare (no CREATE TABLE, migration, schema model or table definition of
its own) resolves to the nearest enclosing package, or the repository's top
level, that declares it, the way a name resolves to its nearest enclosing
definition: services below a shared schema meet on its tables, in any
language (`tables_resolved_to_enclosing_declaration` counts them). When no
enclosing package declares it (its migrations run in another repository,
or in code the rules do not read), the nested users share the outermost enclosing user's table,
marked `creator_unresolved`, rather than being split without evidence of
different databases (`tables_merged_without_declaration`). A nested package
that declares its own table of the name keeps it. A table a package still
uses without a declaration, where other packages use or declare one of the
same name, is linked with `POSSIBLY_SHARED` (both ways, rule
`data-contracts.possibly-shared-table`, name_matched) to a
`<repo>::?::db-table::<name>` node (`possibly_shared`, and
`creator_unresolved` when nothing declares it) that also links those
packages' tables and the repository's one declared table of the name, when
exactly one package declares it (`tables_possibly_shared` counts the
nodes). A table of a datasource or Compose database joins the node only
when the repository's one declared table of the name belongs to no named
database (a schema file kept outside every service), never another named
database's table. A SQL file or directory a Compose database service
bind-mounts into `/docker-entrypoint-initdb.d` (the official PostgreSQL,
MySQL and MariaDB images run it at first start) creates its tables in that
service's one database, so it shares the namespace of the code that
connects to it. Each package keeps its own table node, so a datasource URL or
Compose database that tells two databases apart is not overridden;
`get_impact` crosses the link both ways and shows the hop as `(possibly
the same table as)`, so a change to one service's table reaches its
siblings' readers as a possible, not a proven, effect. URLs written with `${...}`, profiles and
environment variables are not resolved, and migrations kept in a separate
package from their entities meet them only through a shared datasource URL.
SQL and JPQL text is read where the code fixes it: literals, text blocks,
concatenation and the constants and single-assignment locals that service
contract paths are folded through. In Python only the call's own argument is read,
not variables holding SQL, and driver parameter markers (`%s`, `%(name)s`)
never name a table. Fixed SQL text is parsed by sqlglot (a required
dependency), trying the PostgreSQL, MySQL, SQLite, T-SQL and Oracle dialects
and then the generic one; JPA's `?1` markers and named parameters (sqlc's `@name`, T-SQL's `@p`, MySQL's `@var`; not `@@x`) are read as `?`. The targets of
`INSERT`, `UPDATE`, `DELETE` (with its `USING` tables, aliases resolved),
`MERGE` and `TRUNCATE` are written and every other table the parse names is
read. Common table expressions, `dual`, catalog names, functions in `FROM`
and the `FOR UPDATE OF` lock list are not tables. A CTE name hides a table only where SQL makes the CTE visible: in the CTEs after it and the statement it belongs to, and in its own body only under `RECURSIVE` (`WITH t AS (UPDATE t ... RETURNING *) SELECT * FROM t` writes and reads the table `t`). sqlglot's scope builder builds no scopes for data-modifying CTEs, so this rule is applied by `_visible_ctes`. The hand-written token
reader is kept only where no parser can read the text: SQL holding a part the
code does not fix (that name is dropped), JPQL, and statements sqlglot cannot
parse (PostgreSQL 18's `RETURNING WITH`, SQLite's `VARYING CHARACTER`). The
`sql_text` metric counts each reader (`sqlglot`, `tokens` for holes and JPQL,
`tokens_not_parsed` for statements no dialect parses), so a fall to the token
reader shows in every run. The token reader names tables after `FROM`, `JOIN`,
`USING`, `INSERT`/`MERGE`/`REPLACE INTO`, a statement's `UPDATE`, `DELETE
FROM` and `TRUNCATE`, writing the targets of the last five and skipping
common table expressions, functions in `FROM`, comments and string literals. SQL built at run time, entities passed
through expressions other than a declared variable, named queries and other persistence frameworks
are not read yet.
Test sources (`src/test/`, Go's `_test.go` files, and for Ruby and PHP `test/`,
`tests/`, `Tests/` and `spec/`) and vendored code (`vendor/`, for Ruby and PHP) are skipped.
The tool reads at most 250,000 source files (1 GB) by default (`graph index --tool
data-contracts --max-files N` raises it). When a file count or byte limit
stops the walk, the run is `partial`, the `source_limits` metric names the
limit, and a warning says tables, models and calls in the unread files are
missing.

ActiveRecord models are the classes whose superclass chain reaches
`ActiveRecord::Base` through classes of the repository; the superclass and
`Model.method` constants resolve the way Ruby looks constants up, so in
`class Admin::Panel` the name `User` is `Admin::Panel::User` or `::User`,
never `Admin::User`. A class reopened in several files is one class, and is
left out when its declarations disagree on the superclass or table name.
Abstract classes (`self.abstract_class = true`, `primary_abstract_class`)
give no table. A model whose name the code does not fix is left out and
counted under `active_record_unresolved`: a `table_name` that is not a
literal, a `table_name_prefix` that is not a literal, or
`table_name_suffix`/`pluralize_table_names` assigned on its chain, or an application whose `config/` sets those or
changes inflection in a way that is not read (regular expression rules,
`clear`). Rails apps have no package manifest that the components scan
reads, so their tables share the nearest enclosing package's namespace.

`get_impact` goes forwards over WRITES and backwards over READS, so a change
to a repository that writes a table reaches the repositories that read it.
The component roll-up treats WRITES as providing a table and READS as using
it.

Shared-database coupling has no API contract to show it, so
`get_shared_tables` (`shared-tables`, getSharedTables) lists it directly:
every table that code in two or more packages declares, maps, reads or
writes, with each package's roles and edge counts, tables written from
several packages first. A package is the nearest one enclosing the code, as
for `USES_CONTRACT_OF`, so the snapshot needs the components tool too. Two
packages share a table only within one namespace (a common persistent
datasource URL), so services pointed at one database through unresolved
configuration are not joined.

On spring-petclinic-microservices the tool finds 7 tables, declared by 14
`CREATE TABLE` statements in the hsqldb and mysql schema files of three
services. All 6 entities map to a table that their own service's DDL
declares, with no unmatched mapping. Vet's `@JoinTable` maps
`vet_specialties`, so all 7 declared tables are mapped. All 4 repositories
resolve to their entity.

On spring-framework-petclinic, which implements its repositories three
times (JDBC, JPA and Spring Data JPA), the tool reads all 24 statements that
`grep` finds (13 `JdbcClient.sql`, 5 `createQuery`, 3 `@Query` and 3
`withTableName` calls) with no unfixed text and no unknown entity. Each
links to the tables its text names: for instance the JDBC
`loadPetsAndVisits` reads `pets` and `visits`, the owner and pet `save`
methods write their tables, and the constructors that set up a
`SimpleJdbcInsert` write `owners`, `pets` and `visits`. All 7
`EntityManager` calls of the JPA variant resolve: `find` reads `pets` and
each `save` writes its entity's table.

On spring-petclinic-microservices the 2 `@Query` methods of
`PetRepository` read `types`, which its CRUD repository of pets did not
reach.

On Superset's `superset/` package the Python rule reads 34 statements.
12 build their table names at run time (`f"SELECT {cols} FROM {table_name}"`)
and are left unlinked; the other 22 name what their text names, from the
`tasks` heartbeat `UPDATE` to the catalog queries of the Postgres,
Snowflake and DuckDB engine specs, and statements such as `SELECT 1` name
none. In Django's own `django/` package, 71 statements are read: 23 are
built at run time, and the rest name the system catalogs the backends'
introspection queries (`pg_class`, `sqlite_master`, `user_constraints`,
...).

On prisma/prisma-examples, outside `node_modules`, the tool reads all 147
`model` blocks of its 83 schemas. It links 490 client calls outside the
test sources (548 with them) to their
example's own model and leaves 6 whose name several models of the repository
share outside the caller's package.

Prisma's own schema engine now reads those schemas, each with the
prisma-schema-wasm build its example's Prisma pins (7 builds). At `45d6bf6` it reads 129 models of 75 schemas, the same model and
table names the earlier pattern read for them, and leaves 8 schemas unread,
each named in a warning: 5 `contract.prisma` files of Prisma 8 release
candidates, whose `@prisma/engines` no longer pins a prisma-schema-wasm
build, and 3 schemas whose datasource has no `url`, which the Prisma they
pin (6.9, 6.15, 6.19) rejects as `prisma validate` 6.19.0 does. The calls
of those examples are no longer linked (23 counted as
`prisma_schema_unread`, none sent to another example's model of the same
name), so 467 calls are linked, each also linked before. Against a `grep` for
`x.model.method(` it finds 554 calls to grep's 525: the extra ones are
chains split over lines or with a call as receiver
(`this.prismaService.extendedPrismaClient().post.create`), and the 9 grep
hits it does not take are not Prisma Client calls (`db.orm.public.User`,
or a property that names no model). On nestjs/nest's `sample/` apps it maps
both TypeORM entities (`user`, `photo`) and links both
`@InjectRepository` services and the 5 Prisma calls of the GraphQL sample.

A project's own repository helper (a `getRepository(ctx, Entity)` method
on a connection class of its own) is not TypeORM's API and is not read by
its name: where a scip-typescript index covers the file, `typeorm-scip`
reads each call on the helper's result through the TypeScript checker,
which types it as `Repository<Entity>` whatever the helper's signature;
without an index such calls are not linked.

On three Rails applications, every table that the tool names for a model is
one that the application's schema file declares, except models of tables
that no longer exist:

| Corpus | Models | In the schema | Not in the schema | Calls linked / not a model |
|---|---|---|---|---|
| lobsters/lobsters `d23941f` | 42 | 42 | 0 | 324 / 5 |
| rubygems/rubygems.org `6f51e32` | 45 | 45 | 0 | 167 / 9 |
| mastodon/mastodon `fe9d150` | 276 | 272 | 4 | 970 / 43 |

Mastodon's 4 are two `StreamEntry` classes declared inside old migrations
and a CLI maintenance task's `AccountIdentityProof`, whose tables later
migrations dropped, and a migration helper mapped to
`information_schema.role_table_grants`. rubygems.org's acronyms (`GitHub`,
`OIDC`) and module prefixes give `admin_github_users` and
`oidc_trusted_publisher_github_actions`; without the acronyms they would be
`git_hub`. The schema tables no model maps are gems' own tables
(Solid Queue, GoodJob, Doorkeeper, Blazer, Flipper), join tables and tables
whose model was removed. Against a single-line `grep` for
`Model.method` with the mapped class names, outside `test/` and `spec/`, the
tool takes every line `grep` finds, plus the calls split over lines
(`Account\n  .where(...)`). The inflector reproduces all 181 singular/plural,
underscore and table-name cases of Rails' own `inflector_test_cases.rb`
(8.0.2).

On openstatusHQ/openstatus `3836510`, a Drizzle monorepo with its schema in
`packages/db` and its queries across `apps/` and `packages/`, the tool reads
all 62 table declarations that `grep` for `= *Table(` finds. It links 867
query-builder calls outside the test sources; every one of the 2,050 edges
that skipping JavaScript and TypeScript tests removed came from a test
source. Before that skip it linked 2,917 calls: a single-line `grep` for those methods with a table
variable name finds 2,888 lines; the tool takes all but 24: 16 are in
`src/test/` directories, which are skipped as test sources, 6 are in a test
file that tree-sitter-typescript does not parse
(`original<typeof import(...)>()`), and 2 name a table through
`await import(...)`. Of the 53 calls `grep` misses, 30 put the table on the
next line and 23 use an imported alias (`page as pageTable`). On
jackblatch/OneStopShop `31208da` the tool reads all 6 tables and its 59
calls are exactly the lines `grep` finds.

On mx-space/core `06e732e`, whose app re-exports its Drizzle schema from a
workspace package (`export * from '@mx-space/db-schema/schema'`), the tool
reads all 69 `pgTable` declarations. A single-line `grep` for the
query-builder methods with a table variable finds 821 lines outside the
test sources. The tool links 778 of them. Following the workspace
re-export added 14 edges that it missed before, and no edge went away. The
others are 30 calls in scripts that load the schema through
`await import(...)`, and 13 `tx.update(posts, ...)` calls in the admin
frontend on client-side collections named like tables, which are rightly
not linked. Openstatus, OneStopShop, the nest samples and prisma-examples
are unchanged.

On mybatis/jpetstore-6 `b7433c2` the tool reads all 25 mapper statements,
ties each to its mapper interface method, and every table they name is one
that the application's DDL declares. On macrozheng/mall `dcaa93b`, 906
statements in 104 mapper files (MyBatis Generator's dynamic
`Example_Where_Clause` fragments included) are all read with fixed tables;
904 belong to a mapper method, and the other 2 are statements that only a
`resultMap`'s nested `select` names. The 76 tables they name are all in
`mall.sql`. In mybatis/spring-boot-starter's samples, the 11 annotation
statements outside comments are read; 8 name `city`, and 3 hold the path
of a FreeMarker, Velocity or Thymeleaf template, which is not read.

On jmoiron/sqlx the Go rule reads 166 statements, every one with fixed
table names. A single-line `grep` for a query method followed by SQL finds
25 lines the tool links no table from: 7 are in comments, 12 are statements
that name no table (`SELECT 'null' AS raw`), and 6 pass the text through a
local alias of `Rebind` (`r := db.Rebind`), which is not followed. The tool
also reads the statements that span lines.

**Go facts from the type checker.** Go SQL calls and GORM table names are read from the Go type checker first.
`src/deepthought/analysis/adapters/languages/go/native/gofacts/main.go` type-checks every package of each Go
module from source with the standard library's `go/types`, and prints the
method calls (the package declaring each method, the packages of its
result types, the string value of its first arguments) and the `TableName`
methods returning a constant. It is built once per toolchain into
`~/.cache/deepthought` (or `DEEPTHOUGHT_CACHE`) with the `go` on `PATH` (or
`DEEPTHOUGHT_GO`). The Go toolchain is required: without it the analysis
raises `GoMissing` rather than reading Go another way. Packages outside the
module come from the standard library's source importer, which finds each
one where the go command does: gofacts asks `go list -deps -test ./...`
once for the directory of every package the module and its tests import,
and asks again only for a path that list does not name. go/build's module
mode ran `go list` for every import of every imported file, thousands of
times for a large module, which made up most of a run (Gitpod's blobserve:
104 s, now 9 s, with the same facts). gofacts imports those packages
itself, as the standard library's source importer does (function bodies
skipped, no package from one with a hard type error, cgo files checked
with `import "C"` unresolved), but it keeps every result, a failed check
included. The standard importer forgets a package whose check failed, so
every package importing it checks it again with everything below it: one
broken dependency (a stray copy of a file, a package needing a newer Go)
made a small vendored module run past 25 minutes and 10 GB; it now takes
5 s, and other modules give the same facts. Modules are
downloaded and checked side by side, one per CPU
(`DEEPTHOUGHT_GO_FACTS_WORKERS` overrides this). A run starts only while free
memory holds 2 GB more for each running one, and one may always run. Their
facts are read in module order, so the result does not depend on which run
finished first. A module already checked in the same process with the same
Go sources, `go.mod`, `go.sum` and `go.work` (same sizes and modification
times) is not checked again. The service-contracts and data-contracts tools
ask for the same modules in one `index` run, so each module is checked once
per run. Before the check,
the engine downloads what each module's packages and tests import (`go
list -e -deps -test ./...`, so only the modules providing imported
packages are fetched, not the whole module graph; with `GOTOOLCHAIN=auto`,
which also fetches the Go release the module asks for), against copies of
its `go.mod` and `go.sum` passed with `-modfile`, so the repository's files
are never written. The check itself builds and runs nothing of the
analyzed repository and reads dependencies only from the module cache:
`GOPROXY=off`, `-mod=readonly`, `GOTOOLCHAIN=local`, `GOWORK=off`. A
dependency the download could not fetch, or language features newer than
the toolchain, leave some calls untyped, and the package is reported as
partly checked. A module whose `go.mod` asks for a newer Go (its
`toolchain` line, else its `go` line) is checked with that release from
the module cache. The `toolchains` and `downloads` counts of the metric
say which ran and whether the download succeeded.

gofacts also prints keyed composite literals of struct types from other
packages, with each element's value, and gives a `[]string` literal's
element values and the call a local was assigned from (for `q.Name` after
`q, err := ch.QueueDeclare(...)`); the message destinations read these.

The tree-sitter rules (`go-sql`, `gorm-table-name`) read only what the type
checker could not: files of no module and calls it could not type in
partly checked packages. `TableName` string literals
in files importing a SQL package are still read everywhere. The
`go_type_facts` metric counts modules, checked, partly checked and
unchecked files (with the reason: `no_go_module`,
`gofacts_build_failed`, `gofacts_failed`, `gofacts_timeout`,
`not_checked` for files excluded by build constraints or not parsed).

Why not hand rules: the misses were name resolution, which the compiler
does exactly. A file that runs SQL through a field typed in another file
imports no SQL package (miniflux's storage, sqlc's `DBTX`), SQL text sits in
constants and locals, and `TableName` returns constants. `go/ssa` def-use
chains were considered for locals; instead gofacts follows each local string
through the function's statements itself, on the `go/types` objects and
constant values, which needs no module outside the standard library. Each
`=`, `:=` and `+=` sets the variable's texts on the current path; the paths
of an `if`, `switch` or `select` are merged as alternatives (a `break`,
`return` or `panic` ends its path); a variable assigned inside a loop, whose
address is taken or which a func literal assigns is unknown; a function
with `goto` or labels is not followed. More than 16 alternatives fold to
their common prefix and suffix around the unfixed text. A call is linked to
the tables of every alternative that is SQL, since any of those paths may
run: miniflux's `category.go` builds `UPDATE`/`SELECT` text with `+=`
under `if`, and `nav_metadata.go` picks a query in a `switch`.

Measured on four Go apps outside the corpora (Go 1.26.10, dependencies
downloaded, every package fully checked), against the tree-sitter rules
alone; no link was lost but two reads of `information_schema.columns`,
now left out as a catalog:

| App | SQL statements | Files with READS/WRITES | GORM `TableName` links |
|---|---|---|---|
| miniflux/v2 | 42 → 140 | 8 → 17 | 0 → 0 |
| techschool/simplebank (sqlc) | 0 → 20 | 0 → 6 | 0 → 0 |
| flipped-aurora/gin-vue-admin | 2 → 19 | 2 → 30 | 2 → 23 |
| gothinkster/golang-gin-realworld-example-app | unchanged | unchanged | unchanged |

Calls are read anywhere in a file, including the func literals of a
package variable (miniflux's migrations). With Go 1.24.7 on `PATH`,
miniflux and gin-vue-admin, which require Go 1.26, give the same result:
their `go mod download` left go1.26.0 and go1.26.10 in the module cache, and
those check them. Without those releases most of their packages are partly
checked and keep the tree-sitter rule at their untyped calls. gin-vue-admin's new
`TableName` links let 247 GORM calls through the existing `gorm-call` rule;
its other models get no default name, since it configures a
`NamingStrategy`. jmoiron/sqlx is unchanged: its statements are all in test
files.

On gothinkster/golang-gin-realworld-example-app the tool maps its 7 GORM
models (`user_models`, `follow_models`, `article_models`, ...) and links 32
calls. The default-name port gives GORM's own result for all 1,786 struct
and word names tried (the type names of several Go corpora and GORM itself,
and the camel-cased words of Rails' inflector cases), checked against
`schema.NamingStrategy{}.TableName` of gorm.io/gorm 1.25.12. A single-line
`grep` for the GORM methods outside tests finds 36 lines: the tool links
every one except two `Save(data)` calls whose argument is an
`interface{}`, two `Association` chains (`Replace`, and a `Find` into a
struct field) and `query := db.Model(...)`, whose chain continues in
another statement. Four grep lines are calls the tool reports at the line
where their chain starts, and it also links one chain that `grep` misses
because it spans lines.

On outline/outline `fd66b5e`, all 42 sequelize-typescript `@Table` models
are mapped. Their superclasses (`ParanoidModel`, `IdModel`, and a local
`Model` over sequelize-typescript's) resolve through relative imports and
the `@server/*` alias of `tsconfig.json`; a second `ParanoidModel` in the
frontend is never taken. The 41 tables (`Document` and `Template` share
`documents`) are all created by the baseline `schema.sql` or a
`createTable` migration. A single-line `grep` for the mapped class names
followed by a Sequelize method finds 1,854 lines, 821 of them outside the
test sources, and the tool links all 821; it links 837 calls in all, the
others split over lines or written with type arguments
(`Import.findAll<Import<any>>(`). The 96 calls not linked are on other
classes (`TextSelection.create`, `Metrics.count`, ...). On
TonyMckes/conduit-realworld-example-app `5e127d8` the 4 `Model.init` models
get their default names (`Users`, `Articles`, ...), and each is one its
migrations create; its 23 calls are the lines `grep` finds. In
cirosantilli/node-express-sequelize-nextjs-realworld-example-app `b7f8b80`,
the `define: { freezeTableName: true }` given to `new Sequelize` keeps the 6
`define` model names as tables, and its 65 calls are the lines `grep`
finds. The `through` tables of `belongsToMany`, instance methods, and
`beforeDefine` hooks are not read. The pluralization port gives the
inflection package's own result for all 45 `pluralize` and `underscore`
cases of its test suite.

On kimai/kimai `d46d79e` (ORM 2.20, attributes) the tool maps all 29
entities and 4 join tables, and every one of those 33 tables is one its
migrations create or alter. It links 193 repository and EntityManager
calls; one finder on a non-entity repository is not linked. On
symfony/demo `f42980c` (ORM 3.7) the 4 entities and the post-tag join table
are mapped. On partkeepr/PartKeepr `f6176c3` (docblock annotations, no
naming strategy) 48 entities take the default strategy's class names, and
the 4 tables its migrations alter (`Part`, `PartKeeprUser`, `PartParameter`,
`ProjectPart`) carry those names. wallabag/wallabag `5dcb21b` prefixes every
table in a `loadClassMetadata` subscriber, so its 16 entities are left
unresolved instead of named without the prefix. Sylius declares its models
as mapped superclasses that its resource bundle turns into entities at
run time; only their join tables are read. On PartKeepr the tool reads
the DQL of all 37 `createQuery` calls outside its tests, most of them
through `PartKeeprPartBundle:Part`-style aliases. Entities whose type is not
declared where they are persisted, PHP and YAML mapping drivers and custom
repository base classes are not read yet. Symfony's `Tests/` directories
are skipped with the other PHP test trees.

Node SQL text is read where a file imports a driver. On
dockersamples/example-voting-app the result service's
`SELECT ... FROM votes` is read. On mx-space `06e732e` it reads 22
statements in migrations, upgrade checks and scripts outside tests (22 more
than before), and links them to the same tables as the Drizzle schema
(`accounts`, `options`, `api_keys`). The 3 it leaves unfixed name their table
through a `${...}` substitution (`${table}`, `${MIGRATIONS_TABLE}`). Every
literal `query('SELECT|INSERT|UPDATE|DELETE ...')` line that a `grep` finds
in its pg-importing files outside tests is read, and those with no table
(`SELECT pg_advisory_lock($1)`) link nothing. vendure (2 load-test reads) and
openstatus (1 probe script) gain those edges only, and librechat, nest,
prisma-examples, awesome-compose, OneStopShop and mastodon are unchanged.

The MongoDB driver reader finds the collections that scripts and migrations
open by name, bypassing the models. On habitica it links 44 of the 80
`.collection('...')` lines `grep` finds outside tests, and the driver's
`users` lands on the same DbTable as the `User` model, so a migration that
rewrites users shows up in the model's impact. The other 36 are commented-out
lines and archived migrations whose handle is an untyped callback parameter
or a reassigned `let`, which the reader does not guess. On LibreChat it links
11 of 14. The other 3 are a template-string name and two scripts that take
`db` as an untyped parameter. hackathon-starter links 2 of 2, and novu,
mx-space, nest and builderbook give the same edges as before.

The verification suite's Mongoose corpora score every model with no wrong
or extra collection: electerious/Ackee 6 of 6, node-express-boilerplate 2
of 2 (`mongoose.Schema(...)` without `new`) and LibreChat 69 of 69 (models
returned by factories that take mongoose as a typed parameter). On nest's
samples the only new edge is the `cats` collection of the
`useFactory: (mongoose: Mongoose) => mongoose.model('Cat', CatSchema)`
provider, and novu, mx-space, habitica and builderbook give the same edges.

On HabitRPG/habitica `02edf1a` all 18 `mongoose.model` models and the 4
`Task` discriminators are mapped, and the default names of the 7 that the
repository's raw-driver migrations open by name (`users`, `groups`, `tasks`,
`challenges`, `coupons`, `emailunsubscriptions`, `inboxes`) are those names.
It links 447 calls. Of the lines a single-line `grep` finds for the model
bindings, the 14 the tool misses are raw-driver collections bound to a
model's name, `this.constructor` in an instance method, and archived
migrations whose relative imports no longer resolve because the files
moved. The extra lines it finds are calls split over
lines and calls in statics. On builderbook/builderbook `a71c72e`, 57 models
across the book's chapter copies map in each copy's own namespace, and the
tool links 317 of the 318 lines `grep` finds; the other is commented out.
On sahat/hackathon-starter `926460c` it links the 28 lines `grep` finds
outside the tests, plus one call in a static. Mongoose's own test suite
holds almost no pluralize cases, so the rule tables are checked against
these names. Instance methods (`doc.save()`), query chains held in
variables, Typegoose and the raw MongoDB driver are not read yet.

Repository classes are followed across files and across workspace
packages. An import of a sibling package by name (`@novu/dal`) resolves
when the importing file's nearest `package.json` depends on it through the
`workspace:` protocol (or, for a member of npm or Yarn `workspaces`, by a
version range its version satisfies) and exactly one `package.json` of the repository
carries the name. The package's entry points (`exports["."]`, `types`,
`main`, `module`) give its file, either directly or, for a built entry
under a tsconfig's `outDir` in the package's directory, as the source under
`rootDir` that the compiler writes it from (`dist/index.js` from
`src/index.ts`). `export * from` is followed, and a name that two star
exports both give is no export, as in ES modules. The Mongoose, Drizzle and Sequelize
readers resolve workspace packages; a subpath (`@scope/db/schema`) goes
through the package's `exports` map when it has one. On novuhq/novu `d688aea` the tool links
1,409 repository calls, where it linked none before. Of the 1,335
`this.<x>Repository.<base method>(` lines a single-line `grep` finds
outside the tests, 1,033 are linked. The others are methods the subclass
declares (116, whose bodies are linked), helpers that touch no collection
(52, such as `withTransaction`), and calls on classes that are not
Mongoose repositories here (130: wrappers that delegate to an injected
interface, and ClickHouse repositories), plus 4 whose repository comes from a factory
(`getEERepository<UserRepository>(...)`). All 68 `this.MongooseModel` and `this._model` calls in
the subclasses are linked, and a sample of 15 links named the repository's
own collection each time. TypeScript's `await x.f<T>(...)`, which
tree-sitter reads as a call of `await x.f`, is now read as a call of
`x.f`.

On brocoders/nestjs-boilerplate `9620f15` the 4 NestJS models are declared
by `forFeature`, without collections, so they take default names such as
`userschemaclasses`, and the tool links 19 calls. Every line a single-line
`grep` finds for `this.<injected model>.` is one of them; the other lines
`grep` finds for those method names are on services or TypeORM
repositories. On novuhq/novu `d688aea` all 44 models resolve, several
through schema options imported from a shared file. Its calls go through a
`BaseRepository` that holds the model in a field set by a subclass, so
none are linked yet. When several files declare a model of the same name
for the same collection, as NestJS feature modules do, it is one model.

JavaScript and TypeScript test sources (`test/`, `tests/`, `__tests__/`,
`spec/`, `*.test.*`, `*.spec.*`) are skipped by every script reader
(Prisma, TypeORM, Sequelize, Drizzle and Mongoose), as Ruby, PHP
and Go tests are. A test's fixture calls are not the application's data
access, and on outline/outline `fd66b5e` they were 1,047 of the 1,887
Sequelize call edges. On outline and prisma/prisma-examples every edge that
goes away comes from a test source, and on ten other JavaScript and
TypeScript corpora nothing changes.

On koel/koel `f0d5bc7` the tool maps 25 Eloquent models, and every table
they map is one its migrations create. One `Pivot` without `$table` is left
unresolved, and classes extending vendor bases other than Eloquent's are not
models. It links 317 static calls; the 375 static calls it does not link are
on facades and helpers (`Arr`, `Route`, `Cache`, ...). A single-line `grep`
for `Model::` calls on the mapped classes finds 313 lines, and the tool links
all of them, plus 2 calls through an aliased `use ... as Episode`. The
default-name port gives doctrine/inflector 2.0.10's own plural for all 351
English words of its `EnglishFunctionalTest` samples. Raw SQL in
`DB::select` and `DB::statement`, query builders held in variables and
relations are not read yet.

On Django 5.1.4's `django/contrib` apps (admin, auth, contenttypes, sessions,
sites, redirects, flatpages) the tool finds the 13 tables those apps create
in every Django database, and no others: `auth_group`,
`auth_group_permissions`, `auth_permission`, `auth_user`,
`auth_user_groups`, `auth_user_user_permissions`, `django_admin_log`,
`django_content_type`, `django_flatpage`, `django_flatpage_sites`,
`django_redirect`, `django_session` and `django_site`. These come from
9 concrete models. The abstract `AbstractUser`, `PermissionsMixin` and
`AbstractBaseSession` give none, and `auth_user_groups` comes from the
abstract `PermissionsMixin`'s field. 16 manager calls are linked, with none
unresolved. Over the whole repository, including Django's test apps, 1,580
models give 1,697 tables in 33 s. 3,578 manager calls are linked, and 7,472
are left unlinked because the class name is not a model or names several
models.

Manager calls are now read only through scip-python: the index resolves
the written model name to its class, so a name that several models share
resolves to the one imported. The metric `django_access_resolution` counts
`linked_scip`, `historical` (a data migration's `get_model` model),
`not_a_model`, `scip_no_reference` and `no_scip_index`. On
healthchecks/healthchecks `c1039ad` with its scip-python 0.6.8 index, the
754 READS/WRITES edges are exactly those the name rule made: 686 calls
resolve to a model class, 39 in data migrations to `get_model`'s model, and
the same 33 calls stay unlinked (their names are not models of the
repository, such as `django.contrib.auth`'s `User`). Without an index no
manager call is read and the run is partial.

On FreshRSS/FreshRSS `fa16ffd` the PHP rule reads 82 statements: 64 name
fixed tables (`_entry`, `_feed`, `_category`, `_tag`, `_entrytag`), 16 are
in a bundled SimplePie cache that joins a configured prefix to every name,
and 2 name no table (`SELECT 1`). A single-line `grep` for `->query(`,
`->prepare(`, `->exec(` and the other methods finds 127 lines, every one of
the 82 among them. Of the 45 the tool does not take, 12 are XPath queries
and the rest run DDL or session statements (`ALTER`, `CREATE`, `PRAGMA`,
`ANALYZE`, `SET`), or SQL that an application helper builds
(`sqlIgnoreConflict($sql)`, `str_replace`) or that arrives as a parameter.
On pixelfed and koel the 5 and 4 `DB::select`/`DB::statement` statements
with SQL verbs are read; their other `DB::statement` calls are DDL. Tables
qualified with a schema give the bare name, as everywhere in the SQL reader.

The SQL reader leaves out database system catalogs, which are the
database's tables, not the application's: any name in the
`information_schema`, `pg_catalog`, `sys` or `performance_schema` schema,
names starting `pg_` (PostgreSQL's catalog prefix) or `sqlite_` (reserved by
SQLite), and Oracle's `all_`, `user_` and `dba_` dictionary views by name
(`all_tables`, `user_tab_columns`, ...; `user_settings` stays a table).
Before, `information_schema.columns` became a table named `columns`, which
would join any real `columns` table; gin-vue-admin's code generator reads 27
such catalog names.

On Apache Superset's `superset/` package, outside its Alembic migrations,
the tool maps 39 classes through `__tablename__`. `grep` for
`__tablename__ =` finds 38; the extra one is the annotated
`__tablename__: str = ...` of the audit coordination model. `Table()` calls
resolve only where SQLAlchemy's `Table` is meant, so Superset's own `Table`
dataset class is not taken for a table declaration. 151 `query()` and
statement calls are linked to a table; 919 are left unlinked, mostly
`.query()` calls on names that are not mapped classes. Declarative
`__table__`, imperative mappers, `session.add`/`delete` on instances and
textual SQL are not read.

**Python model names through SCIP.** Where a scip-python index covers a
file (`scip_indexes`, the same pairs of ingested index and receipt digest
the tree-sitter tool takes), a model name written in `.query(...)`,
`select`/`insert`/`update`/`delete`, `Model.query`, `.get(Model, key)` or
`.select_from(Model)` links to the table of the class the index resolves
it to (`deepthought.analysis.tools.scip.calls.ScipReferences`), and to nothing when that
class is not mapped. Each access edge's `line` and `column` are where the
model name is written, which in a statement spanning lines can be after
the call's first line. A resolved declaration must carry the written name,
as in call binding. Files no index covers keep the name rules, which link
only when one mapped class of the repository has the name; `.get` and
`.select_from` are linked only through an index, since `get` is the
method of every mapping. An instance passed to a session (`session.add(user)`) is linked only
through the index: the method must resolve to one of SQLAlchemy's session
classes, and the variable to a local whose type scip-python documents
(`app.models.User`, as `Definition.value_type`), which names the class
through that class's own SCIP symbol. scip-python documents no type for
parameters or for values pyright infers as a union (`User | None`), so for
those the declared type is read where the index defines the variable: a
parameter's or annotated variable's annotation, or for `x = f(...)` the
return annotation of the function the index resolves `f` to, or the model
of SQLAlchemy's `Session.get(Model, key)`. `Annotated[T, ...]` and
`Optional[T]` (resolved to `typing`'s own symbols), `T | None` and a
module-level alias (`CurrentUser = Annotated[User, Depends(...)]`, as
FastAPI writes them) give `T`; every name in them is resolved through the
index. Types only inference gives (`db.exec(select(User)).first()`) are not
linked. The metric
`sqlalchemy_access_resolution` counts `linked`, `linked_scip`,
`not_a_mapped_class`, `scip_not_a_mapped_class`, and for instances
`instance_no_scip_index`, `instance_method_unresolved` (the index resolves
the method to nothing outside the file, as when the app's dependencies
were not installed for the indexer), `instance_not_session` and
`instance_type_unknown`, and under `generic` the lookups of
`sqlalchemy-generic-binding`.

A generic repository (`class Repo[M]` or `class Repo(Generic[M])`) takes its
model as a value (`__init__(self, model: type[M])`) and keeps it
(`self.model = model`), or declares it as a class attribute
(`model: type[M]`), and queries it (`select(self.model)`,
`session.query(self.model)`): the lookup names no model, so the rules above
give it no table. `data-contracts.sqlalchemy-generic-binding` (resolved)
links the place that names the model instead: each class binding the
parameter by extending the repository, directly or through generic bases
(`class Users(Scoped[User])` with `class Scoped[M](Repo[M])`), and each
function constructing it with a model argument (`Repo(session, User)`,
positional or keyword), READS (and WRITES) the mapped class's table for the
repository's read (and write) lookups, with the repository (`generic`) and
`bound_by` (`class` or `call`) on the edge. The attribute the lookup reads,
the classes in the bases and the model argument are all resolved through the
scip-python index; nothing is matched by name. `generic` counts `lookups`
(on a held model), `lookups_unbound` (repositories nothing binds),
`classes` and `calls`. On mealie (`RepositoryGeneric[Schema, Model]`), 6
lookups bind through 36 class bindings and 40 constructor calls: 74 edges,
each to the table of the model the call or class names. On polar
(`RepositoryBase[M]` with `model: type[M]`), 3 lookups give 105 repository
classes READS and WRITES of their model's table, each correct.

Why not hand rules: the misses were name resolution. Superset's migrations
redefine `Slice`, `Dashboard` and other models under the same names, so the
name rule found several classes and linked none, and Flask-SQLAlchemy
models are imported across modules. A type checker resolves both exactly.

Measured with scip-python 0.6.8, against main, on three apps outside the
corpora (the index built without installing the apps' dependencies; no
link made by name was lost or moved to another table):

| App | READS/WRITES links | Mapped classes |
|---|---|---|
| apache/superset | 428 → 2,984 | 238 → 238 |
| getredash/redash (Flask-SQLAlchemy) | 6 → 92 | 19 → 19 |
| fastapi/full-stack-fastapi-template (SQLModel) | 0 → 28 | 0 → 2 |

Without an index, Redash gets the same 92 links by name and the SQLModel
template 16 of its 28. 30 sampled new Superset links and every `get` call
whose receiver is not named like a session were read in the source and are
right. Still not read: `cls.query` in a model's class methods, and
Superset's index is 124 MB, past `ingest_scip`'s default 50 MB cap.

**Kysely.** Kysely queries name tables as string literals typed against
the database interface: `db.selectFrom('asset as a').innerJoin('user', ...)`,
`insertInto('album')`. A call counts only when the scip-typescript index
(the `scip_indexes` the SQLAlchemy reader takes) resolves the method to
Kysely's own (`scip-typescript npm kysely ... QueryCreator#selectFrom().`,
`SelectQueryBuilder#innerJoin().`, ...), so the compiler checks the
receiver. The index is required: in a file that imports `kysely` and that
no index covers, no call is read, the `kysely` metric counts the calls
under `no_scip_index`, and the run is `partial` with a warning naming the
missing index. Common table expressions are not tables: a read of a name
that a `with`, `withRecursive` (or `with((cte) => cte('name'), ...)`) of
the same statement declares is left out, except inside a non-recursive
CTE's own body, where the name is the table. A write always names a table,
since SQL writes no CTE. The metric also counts `calls_scip` and
`not_kysely` (a method the index resolves to another declaration).

Why not hand rules: whether `x.selectFrom` is Kysely's is a question of the
receiver's type, which the compiler answers; the table names themselves
are literals.

The TypeScript grammar fails on a tagged template whose type arguments
hold an object or array type (``sql<{ a: string }>`...` ``,
``sql<string[]>`...` ``), Kysely's raw SQL helper, and dropped the whole
file. `parse_source` now reads such type arguments as blanks (line breaks
kept, so every offset stays) on rows an error spans, and keeps that tree
when it has fewer errors, as it does for generic call signatures. On
immich-app/immich this parses 9 of the 11 TypeScript files that failed; the
other 2 fail for other reasons. Files still parsed only partly are read for
Kysely calls, since the index confirms each call.

On immich-app/immich (server, scip-typescript 0.6.2 with the workspace's
dependencies installed by `pnpm install --ignore-scripts`), main links no
Kysely query; the tool now links 754 calls in 45 files (542 READS, 212
WRITES), and every linked name is a table its schema declares (`@Table`) or
Kysely's own `kysely_migrations`. Not read: table names passed as variables
(`selectFrom(table)`, `db.dynamic.table(...)`), and test sources.

Columns. Kysely statements now read their columns through the same SQL
writer as Knex, and Kysely schema migrations declare their tables and
columns. On AirTrail (Kysely with `CamelCasePlugin`, tables from SQL
migrations) main links no Kysely column; the tool now links 902, every one
to a column the schema declares. On docmost, whose schema lives only in
Kysely migrations, main declares no table; the replay now declares 58
tables and 677 columns.

## Commit-linked snapshots

The original engine kept one mutable `last_commit` on the Repository node and
updated the graph in place. Here a snapshot is identified by its content and never
changes, so the commit is recorded beside it: the AnalysisSnapshot node lists every
commit it was analyzed at in `source_commits`. The same content analyzed at two
commits (for example when only a README changed) is one snapshot linked to both.
Links are outside the content fingerprint, so adding one never changes a snapshot.

`deepthought-graph index` names the snapshot by the source revision it read,
unless `--snapshot` gives one. Re-indexing the same source with a changed
engine reads different facts, and a complete snapshot never changes. So when the
revision is already published with other facts, the new facts are published
under their own identity: the SHA-256 of the revision and the facts'
fingerprint. The new snapshot sits next to the old one and, being the newest, is
the one reads pick by default. A `--snapshot` the caller chose is still refused
when it holds other facts.

`deepthought-graph index` reads HEAD before analysis and links the snapshot only
when:

- HEAD did not move while files were read;
- every analyzed file is tracked by Git (untracked and ignored files are not part
  of any commit);
- no analyzed file differs from that commit, staged or not.

Changes to files that were not analyzed do not matter. The index result reports
`source_revision` with the commit, whether it was linked and, if not, why
(`not_a_git_checkout`, `head_moved_during_analysis`, `untracked_files_analyzed`,
`uncommitted_changes`, `git_status_unavailable` or `no_analyzed_files`). An
unlinked snapshot may still equal some commit; it is just not claimed.

`list_snapshots(repo, commit=None)` (CLI `snapshots`, MCP `listSnapshots`) lists
complete snapshots, newest first, with their content hash, tool, counts and
commits; with a commit, only snapshots linked to it. Commit names must be full
lowercase hex. Queries still select one snapshot explicitly.

`describe_snapshot(repo, snapshot_id=...)` (CLI `snapshot`, MCP
`describeSnapshot`) gives one complete snapshot's own facts: its repository and
ID, scope, capabilities and analysis status, with one item holding its content
hash, tool, completion time and commits. Raw Cypher answers leave these out, so
a reader takes them from here once.

The item's `coverage` lists the snapshot's `EdgeCoverage` nodes, sorted by
family, protocol and language. TreeSitterTool writes one per analyzed language
and family, `CALLS` and `IMPORTS` (qualified name
`<repo>::edge-coverage::<family>::<language>`); the contract tool adds its own
families. Each says whether a deterministic resolver (a compiler-backed SCIP
index, pyright or the TypeScript compiler, named in `producer` on the edges)
decided the family's sites. The
compiler decides a JavaScript or TypeScript import it resolves
(`typescript.compiler-module`) or leaves unlinked (a `compiler_*` reason), and a
call bound through its exports (`typescript.*` rules, or a covered call whose
compiler link stands over the index):

| Field | Meaning |
|---|---|
| `status` | `linked` (every file of the language with such sites), `partial` (some), `not_linked` (none), `no_sites` (the language has none) |
| `reason` | `parser_rules` when not linked: the parser's name rules decided the rest, so their edges are `name_matched` and a source search may still be needed |
| `resolver` | the producers (`name@version`) that decided the sites, and `tree-sitter@<version>` for the parser's rules |
| `files`, `files_linked` | files of the language with such sites, and those a deterministic resolver decided wholly |
| `linked`, `ambiguous`, `unresolved` | the sites by outcome; `unresolved` leaves out `external` sites |
| `external` | sites a resolver placed outside the repository (`scip_external`, `pyright_external`, `compiler_external_module`): library and standard-library calls and imports. They are decided, and link to nothing here by design |
| `unresolved_reasons` | the reasons of the ambiguous and unresolved sites, by count (`unknown` when none was recorded), so a gap in the repository's own code (`scip_target_not_declaration`, `receiver_type_unknown`, ...) can be told apart from a site the index has no symbol for (`scip_no_occurrence`; Go builtins such as `len` are `go_builtin`, counted as external) |

`linked` therefore means that every site of the family was decided by a
deterministic resolver: linked to its declaration here, placed outside the
repository, or left unlinked for the reason it gives. It does not mean
`unresolved` is 0; read `unresolved_reasons` for what is left.

A file that failed to parse is not counted. Imports in other languages are
decided by the parser's rules here, so their `IMPORTS` is `not_linked` (or
`no_sites`). An empty
`resolver` list and the `unresolved_reasons` object are stored as JSON text
(`_dt_json_fields`) as other empty lists and objects are; `describeSnapshot`
decodes them.

## Incremental re-indexing

The original updater found changed files from Git history and patched one graph
in place. Here a re-index produces a complete new snapshot, but files whose bytes
have not changed keep the facts an earlier analysis recorded instead of being
parsed again. The result is byte-identical to a full analysis, so it has the same
snapshot ID and an unchanged re-index is reused at publication.

A file's facts are reused only when the earlier analysis:

- is a schema 3 tree-sitter analysis of the same repository identity by the same
  engine version (`deepthought-analysis-engine` is now recorded in
  `analyzer_versions`);
- recorded the same SHA-256 for the file, in the same language, parsed by the same
  tree-sitter and grammar package versions;
- fully parsed the file (`analyzed`, or `partial` with only syntax errors).

Every file is still read, hashed and checked against the limits. Import and call
resolution and the graph projection always run over the whole result, because
they cross files. The earlier artifact is trusted input, like a SCIP index: a
matching hash proves the file is unchanged, not that the recorded facts are right.

```sh
deepthought analyze . --repository-id public-project > before.json
deepthought analyze . --repository-id public-project --previous before.json > after.json
deepthought-graph index . --repository-id public-project --write-artifact before.json
deepthought-graph index . --repository-id public-project --previous-artifact before.json
```

`analyze --previous` prints reuse counts on stderr; `index` reports them under
`reuse`, with `previous_rejected` naming why a whole earlier analysis was not used.

`tools/benchmark_incremental.py WORKSPACE` times full against incremental analysis
on a copy of a workspace and fails if any artifact differs. Medians of 5 runs on a
4-CPU cloud container (Python 3.13), extraction only:

| Corpus | Parsed files | Changed | Full | Incremental |
|---|---|---|---|---|
| Django 5.1.4 sdist (Python) | 2,788 | none | 11.59 s | 0.47 s |
| | | 1 file | 11.23 s | 0.40 s |
| | | 279 files (10%) | 11.51 s | 1.55 s |
| rxjs 7.8.1 `src/` (TypeScript) | 251 | none | 0.31 s | 0.02 s |
| | | 1 file | 0.30 s | 0.02 s |
| | | 26 files (10%) | 0.27 s | 0.05 s |

End to end, indexing Django's `django/` package (879 files) took 4.0 s to analyze
and 5.8 s to publish to Neo4j; an incremental analysis took 1.3 s, and publishing
is unchanged because a snapshot is always written whole. These are single-machine
measurements, not a performance guarantee.

## Graph diff

`diff_snapshots(repo, base_snapshot_id=..., head_snapshot_id=...)` (CLI `diff`,
MCP `diffSnapshots`) compares two complete snapshots of one repository:

- Nodes are matched by qualified name. Declaration identities do not depend on
  source positions, so a declaration that only moved is `changed` (for example its
  `start_line`), not removed and added. A node is changed when its labels or any
  stored property differ; each changed node lists the differing properties with
  their base and head values.
- Edges are matched by `edge_id`, the content hash of their type, endpoints and
  properties. An edge whose properties changed, such as a call that moved to
  another line, is listed as removed and added.

Every category (`nodes.added`, `nodes.removed`, `nodes.changed`, `edges.added`,
`edges.removed`) is always counted in `summary`; `changes` (CLI: repeat
`--change`) selects which categories list items. Listings are ordered and bounded
by `limit` and the output byte budget; counts are not. Together with
`list_snapshots(commit=...)`, this compares the graphs of two commits.

## Edge queries

Callers, callees, imports and importers return each stored edge with its
properties, including `evidence_type`, `rule_id` and a stable `edge_id`. The
`edge_id` is the content hash the writer computes for the edge within its
snapshot; Neo4j's `element_id` is internal to one database and is not an identity.
Results are ordered by endpoint, line, column and `edge_id`, so the same snapshot
gives the same page.

Pass `evidence_types` (CLI: repeat `--evidence`) to keep only edges with those
evidence types, for example only `resolved` edges when name matches are not
good enough. An empty filtered result still reports `unsupported_or_unobserved`:
it shows what was stored, not that no such edge exists.

`explain_edge(edge_id)` (MCP `explainEdge`, CLI `explain-edge`) returns one edge
of the selected snapshot with:

- its source and target declarations or files;
- its location: the source file, plus the line and column the edge records (or
  the declaration's start line for DEFINES);
- its evidence type and what that type does and does not establish;
- its rule ID and the rule's description;
- `rule_status`: `registered`, `unregistered` (the installed version does not
  know the rule) or `conflicts_with_registry` (the stored evidence type differs
  from the one the rule now declares);
- a one-line `statement`, for example
  `CALLS from run to helper at main.py:15:11. Evidence: name_matched, by rule
  tree-sitter.call-imported-name: ...`.

Snapshots store the evidence type and rule ID, not the rule text. The description
comes from the rules registered by the installed version, which is why
`rule_status` is reported. An unknown `edge_id` gives status `not_found`.

Every stored node also carries the label `GraphNode`. It holds the identity
constraint on (`repo_url`, `snapshot_id`, `qualified_name`) across all node
kinds and the index that edge writes and whole-snapshot reads match on: Neo4j
constraints and indexes are per label, and the label set is open. It says
nothing about the node, so the labels that answers list (nodes returned by
Cypher, impact dependents, edge endpoints, snapshot diffs) leave it out.

## Provision and use

```sh
pip install '.[python,typescript,neo4j,mcp]'
export DEEPTHOUGHT_NEO4J_URI=bolt://localhost:7687
export DEEPTHOUGHT_NEO4J_USER=neo4j
export DEEPTHOUGHT_NEO4J_PASSWORD='your-local-database-password'
export DEEPTHOUGHT_NEO4J_DATABASE=neo4j

deepthought-graph index /path/to/public/checkout \
  --repository-id public-project --language python --include 'src/*.py'
```

Index initializes the required schema and returns the graph revision and actual
write statistics. Select that revision explicitly for subsequent operations:

```sh
deepthought-graph search --repository-id public-project --snapshot REVISION --query Service
deepthought-graph context --repository-id public-project --snapshot REVISION --file src/service.py --line 20
deepthought-graph structure --repository-id public-project --snapshot REVISION --file src
deepthought-graph importers --repository-id public-project --snapshot REVISION --file src/service.py
deepthought-graph callers --repository-id public-project --snapshot REVISION \
  --symbol QUALIFIED_NAME --evidence resolved
deepthought-graph explain-edge --repository-id public-project --snapshot REVISION --edge-id EDGE_ID
deepthought-graph snapshots --repository-id public-project --commit FULL_COMMIT_HASH
deepthought-graph diff --repository-id public-project --base BASE_REVISION --head HEAD_REVISION
```

Repeat `--tool NAME` for registered tool contributions and provide `--snapshot`
with the chosen graph revision. This port ships TreeSitterTool (declarations,
file imports, and name-matched calls and bases), the SCIP tool (TypeScript references
and file dependencies) and the components tool (build-manifest components); it does not pretend other original analyzers have already been
ported. The embedded Python API can
register tools through the existing registry.

For an agent, configure the stdio command `deepthought-mcp` with the same database
environment. The three original context/search/file tools and the edge tools
(`getFunctionCallers`, `getFunctionCalls`, `getBaseTypes`, `getSubtypes`, `getMembers`, `getOwner`, `getImpact`, `getBlastRadius`, `getFileImpact`, `getFileImports`, `getFileImporters`,
`findReferences`, `findImplementations`, `getSupertypes`, `getFileDependencies`, `getFileDependents`, `explainEdge`), the component tools (`listComponents`, `getFileComponents`, `getComponentFiles`, `getComponentDependencies`, `getComponentImpact`), `getSharedTables`, `getCallSites`, `listSnapshots`, `describeSnapshot` and `diffSnapshots` are available by default. CLI and MCP results carry actual stored facts and bounded relationships;
they do not dump the complete graph into the agent prompt.

Before the first call, the server tells the agent what the stored graph holds.
At startup it reads the latest complete snapshot of each repository (up to
three) and sends a map of a few hundred tokens as its MCP instructions
(`graph_map.py`; CLI `map` prints the same text). The map gives:
- the repository_id and snapshot_id;
- files by language and any not fully analysed;
- with `DEEPTHOUGHT_WORKSPACE`, the tracked files that are not in the graph,
  by extension;
- node and edge counts by type;
- how calls were linked per language, and which edge families are not
  compiler-linked;
- unresolved call sites by reason;
- components, contracts by kind, and the contract kinds that were not
  extracted;
- HTTP requests with a literal path called in the repository, and how many
  link to a route, are ambiguous or find none, apart from those sent to
  outside hosts and those whose whole URL is built at run time;
- entry-point counts;
- which tool to call for impact questions (getBlastRadius first).

Without that, an agent cannot tell an empty answer from a fact the graph never
had. If the graph cannot be read at startup, the server says why on stderr and
sends a short pointer to listSnapshots and describeSnapshot instead.

`searchCodeElements` (CLI `search`) queries the `code_search` fulltext index.
The index keeps a member's dotted name (`Command.Flags`) as one token, so a
query that is one identifier also returns, first and marked `name_match`, the
declarations named by it or by `.` and it. `Flags` finds `Command.Flags`; `lags`
and `Command.Flags` use only the index.

## Cypher scope and access

Arbitrary Cypher cannot be safely made repository-scoped by appending a filter.
Typed queries enforce repository/revision scope. The raw Cypher surface instead
requires explicit opt-in and verifies that the selected database contains only
the selected complete repository/revision. It rejects procedures, administration,
updates and multiple statements, checks the Neo4j EXPLAIN read-only query type,
bounds transaction time/result rows/serialized bytes, and always rolls back.
These restrictions are intentional; it is not unrestricted Neo4j administration.

The keyword check reads only the query's own clauses: quoted text, comments,
property keys (`s.set`, `{use: ...}`), parameters and the variables the query
binds (`r AS call`, `(set)`) are blanked first, so a read that names a variable
`call` is not refused. The EXPLAIN plan is also refused when any operator is a
procedure call or LOAD CSV, which the query type alone does not show. A read
the database times out is tried once more: the first reads after a start run on
a cold page cache, and the MCP server reads the whole graph once at startup to
warm it without making the first question wait.

An empty answer says why where it can, from the paths and code names the query
looks for (quoted literals and string parameters): `why_empty` in JSON, lines
under "No results." in text. A path no analyzed file has is named, with
whether the working copy has it and, when no file of its kind is analyzed at
all (`.vue`, `.proto`), the kinds that are; a code name that is declared says
the query's other conditions matched nothing, and one that is not says so.

**Database privileges or a read-only database configuration must enforce read-only
access for untrusted agents. Driver read routing is not access control.** See the
[Neo4j transaction documentation](https://neo4j.com/docs/python-manual/current/transactions/)
and [read-only database configuration](https://neo4j.com/docs/operations-manual/current/database-administration/standard-databases/configuration-parameters/).
Never point an agent at a privileged shared application database.

```sh
deepthought-graph cypher --repository-id public-project --snapshot REVISION \
  --allow-database-scope \
  --query 'MATCH (n:Symbol) WHERE n.name=$name RETURN n.name,n.file_path,n.start_line' \
  --parameters '{"name":"Service"}'
```

For MCP, enable `DEEPTHOUGHT_ALLOW_DATABASE_SCOPE_CYPHER=1` to advertise `queryGraph`.
The same dedicated-database checks and bounds apply. Reserved parameters
`repo_url`, `snapshot_id` and `fetch_limit` are supplied by the query service.
`$test_path_pattern` may be used without passing it: the regular expression
for test file paths that answers use to sort tests (`source_roles`).

The tool's description is `deepthought.query.query_guide.GUIDE`, a usage guide for
agents: use the graph for relationship questions (who uses a declaration in
every way, what lies between two declarations, everything up the callers),
read code with the shell, and keep replies to names and locations with a total
count. It works through what a change touches by kind (a type's users ranked
by how many of its fields they touch, callers up to twelve calls away with
the shortest chain to each and which are entry points, the call
chains and shared fields between two declarations, implementations including
test doubles, tests and what their helpers call, and what changing a
function's parameters or result, or removing it, forces) and carries those
eight queries; `tests/test_query_guide.py` runs each one on a graph.

Each `CALLS` link of a Python, JavaScript, TypeScript or Go call says what the
caller does with the call, read from the syntax around it (the resolver or
index still decides the target): `result_use` is `returned`, `stored` (in a
field or element), `assigned` (to a local), `passed` (to another call),
`dropped` or `used`, and `forwards` lists the caller's own parameters passed on
as arguments (`"0:opts"`, `"key=opts"`), only when the call is in the caller's
own body (not a function literal in it) and no declaration in the body names
the parameter again. Text answers say them in words ("returns its result,
passes on its parameter opts"). The "forced by" query follows them: every
direct caller and reference of a function whose parameters change, and further
callers while the calls in between pass their parameter on; for a new result,
callers while the calls in between return it as it is, leaving out callers that
drop it. A text answer's
check of the declarations a query anchors on pairs parameters by name
(`$from_file` with `$from_line`), so a two-ended query names its own ends.
A raw Cypher answer holds only `status`, `items`, `returned` and `truncated`,
and `analysis_status` when the snapshot's analysis did not wholly succeed
(`partial`, for example). It does not repeat the repository, snapshot, scope
and capabilities with every call; `describeSnapshot` (CLI `snapshot`) gives
them once.

Some MCP clients show only part of a long tool reply: past a size they keep
its start and end and drop the middle without saying so. Set
`DEEPTHOUGHT_REPLY_LIMIT` (bytes of compact JSON) to the size the client shows,
and `editPlan` and `checkPlan` keep each reply within it: the longest lists keep
their first lines (plans list the questions only the agent can answer first),
the reply ends with `more` (how many lines of which parts follow), and
`checkPlan(plan, more=true)` lists them in order. Unset, replies are whole.

`queryGraph` answers with JSON rows by default. With `format: "text"` on a call,
or `DEEPTHOUGHT_QUERY_FORMAT=text` for the server, it writes the same rows as
short sentences (`deepthought.query.result_text`): a declaration as `Name (file:line)`
(with its kind, such as `class` or `type alias`, unless it is a function or
method),
a link as `A (a.go:10) calls B (b.go:4) at line 12` from the verb its type has
in `RELATIONSHIP_SENTENCES` (`storage/graph/schema.py`), a path as
`A (a.go:3) calls B (b.go:8) at line 4, which calls C (c.go:2) at line 9`
(each item placed on its first mention, since a hop's line is in the calling
item's file), and other values as `name value` under the column name the query
chose. A column that is null in every row is said once (`signature none`); a
null in some rows only is left out of those rows. A link's evidence is shown
only when it is below `resolved` (`[name matched]`, `[pattern matched]`); its
rule id, a node's qualified name and its storage keys are left out, and JSON
rows (`format: "json"`, which keep their MCP structured content) still carry
them. What every row shares is
said once, repeating leading values become headings, rows that differ only in
a number merge (`at lines 195, 209`), and rows in test files follow under
`In tests:`. The text opens with the row count and whether the limit cut it, then, when the answer carries `freshness` with status `changed`, a line naming the files edited or removed since the snapshot (in text, freshness covers the files of the link ends looked up for the sentences as well as the rows' own); it
closes with a `Coverage:` line from the snapshot's `EdgeCoverage` records for
the link families in the result, for the result's languages and for every
other analyzed language where the family is not linked (`(none returned)`):
sites missing from the graph are missing from the result too. Link ends a query did not
return are looked up, and coverage is read, without journaling either as a
query. A multi-line value such as `source_code` follows its row as an
indented block, and a File with `generated_by` is marked `generated`. The byte
budget applies to the text. `tools/check_result_text.py` runs
queries in both forms on a dedicated database and reports any fact the text
lost.

A text answer that reads code without asking about links also says what
links the code it reads. When the result holds no links or chains, its
subjects are its Symbol items (at most three), else, for rows of plain
values such as `source_code`, the declarations the query anchors on by file
and line or names exactly (at most three). Each gets a `Links of Name
(file:line):` line before the coverage line: per relationship type, the
links into it and out of it, each with its count and first four items and
lines (`5 CALLS links into it (each calls it): decode (a.go:3) at line 9;
and 4 more`). A subject's `source_code` in the rows is numbered by its
lines in the file (`453| ...`), so it can be edited without reading the
file again.

With a working copy (`DEEPTHOUGHT_WORKSPACE`), a raw Cypher answer also says
whether a text search would find more than it does (`text_check` in JSON, a
`Text check of 'name'` line in text, `deepthought.analysis.tools.tree_sitter.text_check`). Its subject is
the declaration the result's links and chains end at (one or two names), else
the declaration the query anchors on by file and line, else declarations its
strings name. Every line of the analyzed files that names it as a whole
identifier, as the working copy holds them, is accounted for: a link in the
result; the declaration itself (its header up to the name); a link the graph
holds that the result leaves out, of any type (a function passed as a value,
a type use, a call past the limit), named with its source and line; an import;
a call no resolver linked, with its reason (calls a compiler index resolved
outside the repository are counted apart); a link to another declaration of
the same name; a comment or docstring; a string (listed, since code may look a
name up by text); and what is left, code the graph does not link (listed).
Whether a mention is code, a comment or a string comes from the file's
tree-sitter syntax tree. A link recorded once for several sites in one
declaration (`sites` > 1) accounts for every mention inside it. When nothing
is listed to read, the line ends "A text search for 'name' finds nothing more
than this"; otherwise "Every other line is accounted for". Files edited since
analysis are not read and are named. The check stops on a name more than 400
lines mention, and nothing is said without a working copy or a subject.
A mention is code, a comment or a string; a keyword spelled like the name
(`delete user.id`) is none of them. A declaration's header runs from its
recorded first line down to the first line at or after it that names it, read
from the file itself (a decorated Python function's recorded source starts at
its decorators, its first line is the `def`). A link at a line to the subject
accounts for it before anything else, so a string naming it (a variable read
as `getenv("HOST")`) or a line that also declares another name
(`HOST = getenv("HOST")`) is that link's use.

`getBlastRadius` answers carry the same accounting as `text_search`, a
sentence (`Text search for 'name' ...`), for a subject that is a declaration
(by the last part of its name), an environment variable or a message
destination (by its whole name). A link whose source is a place the walk
reached is a use by a place the answer reached; links the walk does not
follow are named with their type, source and line; with `exclude_tests`,
links from tests are counted as tests the answer leaves out. When nothing is
left to read, `completeness` ends "a text search for name finds nothing
more", so an agent need not search the text again. A group listing (`group`)
carries no text search.

## Verification and validation

Default tests never start/download databases or call models. Actual graph-port
integration tests opt in through the database environment above. They operate on
unique test-owned repositories and clean their records. Use a dedicated empty
test database: raw Cypher tests deliberately require a single selected snapshot.
The CI graph-port job supplies an isolated Neo4j service and tests the installed
wheel, actual imports/readback, rollback/idempotence/shared-tool merges, queries,
CLI journey and MCP stdio transport.

The public evaluation harness supports `prepare(..., tool_access={"command": ...,
"help": ...})` or `deepthought-eval prepare --tool-access descriptor.json`.
This retains extraction output privately and supplies only the query interface
to the treatment agent. The runner must independently verify database contents,
isolate oracle/source access and retain native agent/query receipts. The harness
does not certify the endpoint just because its descriptor is present.

The [completed public-agent validation](../evals/results/neo4j_query_deepagents_20261102/README.md)
retains exact answers, native/query receipts and failures. All four corrected
runs scored 78/78 and both treatment agents successfully queried Neo4j. Aggregate
total tokens increased 19.4%; this port has no demonstrated general efficiency
gain. Tests establish existing-query behaviour on supplied facts; declaration-only
TreeSitter output does not supply caller/callee or distributed-system semantics.

For AnalysisTool agent evaluations, prefer the verified Neo4j preparation in
[the evaluation guide](evaluation.md). A descriptor alone no longer qualifies a
run: actual query receipts must match the verified database/repository/snapshot.
Optional `DEEPTHOUGHT_EVAL_*` audit settings instrument this same CLI/MCP query
implementation without exposing credentials or the oracle to the actor.

### Requests to a route by its name, and web framework test clients

Tests often reach a route without writing its path: they ask the framework
for the path of a route by the name it was registered under
(`reverse("shop:item")` in Django, `app.url_path_for("articles:get-article")`
in Starlette and FastAPI), and send the request through the framework's own
test client (`self.client.get(...)`). Both are framework plugin
contributions to the service-contracts tool, matched on the SCIP symbol the
index gives the called name, so a call through any variable or fixture of
the right type counts and a same-named function of the repository does not:

- `URL_BUILDERS` (`UrlBuilder`): the builder function or method and where
  its route name argument is. The folder reads such a call as the marked
  route name; once every file's routes are read, the name becomes the path
  of the one route registered under it (`HttpRoute.registered_name`: the
  route decorator's `name=`, or Django's `path(..., name=)` behind the
  namespaces of the includes above it, `include(namespace=)` or the
  URLconf's `app_name`). A name no route, or more than one path, is
  registered under stays unknown text, so the request is not linked.
- `CLIENT_METHODS` (`ClientMethod`): client methods named after the HTTP
  method that take the URL first, such as Django's and Django REST
  framework's test clients and SuperTest's (`request(app).get("/users")`).
  Starlette's and FastAPI's test clients are httpx and requests clients,
  which the tool already reads. A `factory` pattern also names the
  function whose result the methods are called on, for when the index
  does not resolve the methods themselves (SuperTest's earlier types take
  them from superagent's, often not installed).

Go's `httptest.NewRequest` and `NewRequestWithContext` (standard library)
are read like `http.NewRequest`, as client `go-httptest`. A test that
hands such a request straight to one handler function, with a made-up
path, links to whatever route has that path, or to none; the handler it
calls is already linked through the call itself.

| App (untuned) | Before | After |
|---|---|---|
| fastapi-realworld-example-app (tests build URLs with `url_path_for`) | 0 test requests linked | 40 linked; the rest pass the route name in as a pytest parameter |
| djangoproject.com (`self.client`, `reverse`) | 0 test requests linked | 103 linked, 26 of the 36 `client.get(reverse(...))` sites among them. The other 10 name routes that the admin or third-party apps (registration, auth) register, use django-hosts' own `reverse`, or name routes the URLconf reader does not read |
| nestjs-boilerplate (SuperTest, types 7) | 0 | 47 linked |
| testing-nestjs (SuperTest, types 2) | 0 read | 44 read, none linked: every route of the workspace takes the `api` prefix two of its apps set, while the tests build their apps without it (one prefix per Node package; an Nx workspace's apps share one) |
| miniflux, shiori, jean (Go `httptest`) | 0 | 36, 4 and 1 linked; shiori's handler tests call handlers directly with made-up paths and stay unlinked |

### TypeScript compiler facts on large workspaces

The compiler facts run (`typescript/facts.collect`, native/tsfacts) builds
the programs of every JavaScript and TypeScript file at once. On a large
monorepo that can exceed Node's heap. A failed run is now run again alone,
with its heap sized to the memory free (as the shared literal-members run
is), and if that still fails it is split in halves, down to a 64th of the
files. Files no run can hold, or whose run times out, are left without
compiler facts. The service-contracts tool then reports them in a
`typescript_facts_unread` warning and the `typescript_facts_unread_files`
metric, and goes on with the rest. Before, the failed run stopped the
whole tool, so no routes, requests or messages were written.

### Table names after a configured prefix

Some applications put a configured prefix in front of every table name. In
code that looks like `Insert(s.tablePrefix + "blocks")` (Go query
builders), `f"SELECT ... FROM {prefix}users"` (SQL text in any language) or
`` knex(`${prefix}users`) ``. In migrations it is a template,
`CREATE TABLE {{.prefix}}users`. Before, both sides were dropped: the
migrations were not read at all, and a name holding unknown text named no
table.

- SQL files with template actions (Go text/template, Jinja `{{ }}` and
  `{% %}`) are read as their first branch renders: each action is
  dropped, so `{{.prefix}}users` declares `users`, and only the text
  before a conditional's first `else` is kept.
- A table name that is unknown text followed by a literal name is kept
  marked (SQL text read by the token reader, Go query builder table
  arguments, Knex table arguments written as a template). Once every
  declared table is known, a marked name links to the table of that name
  that the scope's schema, migrations or models declare (DECLARES or
  MAPS_TO), with `table_prefix_unknown` on the edge. A marked name no
  declared table matches makes no table. The metrics
  `prefixed_tables_resolved` and `prefixed_tables_undeclared` count both.
- Applications with a configured prefix often make their tables at start-up
  rather than in migrations: a CREATE TABLE in SQL text the code runs (a
  driver call, or SQL text written anywhere, in Python, JavaScript,
  TypeScript or Go) declares its table and columns
  (`data-contracts.code-create-table`, `data-contracts.code-column`), a
  name after a prefix by the name written. Text written anywhere counts only
  when the name is followed by a column list or `AS`, so "create table rows
  from the form" declares nothing. A file whose schema statements a
  migration reader already replays (Go's go-code, which applies drops) is
  left to it.
- Once every table a prefixed statement names is declared, the statement
  is read again by sqlglot without the prefixes, and its column reads and
  writes are linked (metric `prefixed_statements_columns_read`). Statements
  Go query builders build (squirrel, go-sqlbuilder, goqu) are read the same
  way: a marked table no longer drops the statement written out for its
  columns. A column list kept in a helper, a function or a concrete type's
  method with no parameters whose one statement returns a `[]string`
  literal (`Select(s.columns()...)`), is the clause's columns (gofacts).
  Knex queries read their columns the same way (`data-contracts.knex-query`,
  a table after a prefix included); Kysely queries do not yet.

| App (untuned) | Before | After |
|---|---|---|
| focalboard server (squirrel, templated migrations) | 71 READS/WRITES, 31 tables | 194, 46 tables; 84 prefixed links, 19 to names it never declares |
| mattermost-plugin-user-survey (squirrel, templated migrations) | 0 tables, 0 links | 2 tables, 16 links, all resolved |
| NexusTrader (Python, psycopg/asyncpg, tables made in code) | 0 tables, 32 prefixed names unmatched | 7 tables, 32 links all resolved, 107 column links |
| GamificationKit (TypeScript, pg, tables made in code) | 0 tables, 33 prefixed names unmatched | 5 tables, 33 links all resolved, 91 column links |
| mattermost-plugin-user-survey (squirrel, prefixed builder statements) | 0 column links | 43 column links |
| focalboard server (squirrel, prefixed builder statements) | 0 column links | 319 column links |
