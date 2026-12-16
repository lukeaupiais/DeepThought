# AGENTS.md

Guidance for coding agents and contributors working in this repository.

## The first rule: never overfit

Every change to the engine, the planner, the answers or the tools must be
general. It must never be written for one task, benchmark, codebase,
language, framework, library or use case. This rule comes before every
other rule in this file.

- Engine code holds no names that belong to one codebase or one library:
  no decorator names, class-name suffixes, repository paths or package
  names chosen because one codebase uses them.
- A rule earns its place only if it works the same on codebases nobody
  tuned it on. Before building one, check it on at least one codebase
  outside the benchmark set, and drop it if it links wrong things there.
- Matching by naming convention (a string that looks like a class name, a
  suffix that marks a kind of class) is not general: it links unrelated
  code in other codebases.
- No business or domain words decide anything. Extraction, grouping, area
  and module naming, layer assignment, service detection, noise filters and
  linking never key on words such as "checkout", "payment", "user",
  "order", "auth", "api", "gateway" or "frontend", on name parts such as
  "-service" or "Worker", or on folder names such as `services/` or
  `controllers/`. A part is a service, an entry point, a data store,
  background work or noise because configuration, a compiler or indexer
  fact, or a declared contract says so. Names may be shown to people; they
  never decide. A documented language, library, generator or protocol fact
  (a framework's default table name, the type names a code generator
  writes) is allowed when it is anchored on resolved symbols and the rule
  says which documentation it follows.
- Describe a change as one rule across every kind of target it covers,
  never as a fix for one task. Fixing one benchmark task is not a goal.
- When code turns out to be tailored to one codebase, delete it and report
  the honest score. Never keep it to protect a benchmark result.

## Where code goes

The package layout is a contract: [architecture](docs/architecture.md). Read
it before adding or moving code. `tests/test_layout.py` enforces it.

- Layers import only downwards: `common`, `core`, `storage`, `analysis`
  (engine, plugin tools, adapters), `query`, `planning`, `apps`.
- Analysis tools (`analysis/tools/<tool>/tool.py`) are mechanisms that
  work across languages: they never name a language or a framework.
- Each language and each framework is a self-contained plugin in
  `analysis/adapters/languages/<language>/` or
  `analysis/adapters/frameworks/<framework>/`. When it loads, it registers
  what it contributes to the tools. Plugins depend on tools and core, never
  the other way round, and never on each other.
- No new modules at the package root. A module never sits beside a folder
  of the same name. Helper programs in other languages go in a `native/`
  folder of the package that runs them.
- One move or one change per pull request.

## Graph and planning tool answers

Every tool that answers from the graph, planning tools included, follows one
standard: asking the graph should feel as natural to an agent as read, grep or
edit. The agent asks a plain question, such as "what is impacted if this goes
down?" or "who reads this column?", and gets an answer it can use straight away.

An answer must:

- **Accept plain subjects.** A function, file, service, table, topic or
  configuration key, named as it appears in the code. Callers do not need to
  know node labels, edge types or Cypher.
- **Explain itself.** Name each place with its file and line, say what happens
  there and why ("takes the `token-refresh` lock: the start fails"), and give
  the link that connects it to the subject. Do not label every entry the same
  way.
- **Show where behaviour changes.** List the places where something happens
  (a direct use, a caught or swallowed error, an entry point such as an API,
  job or screen) and roll pass-through wrappers up into counts. Stop a failure
  walk where an error is caught and handled, and report that place as the
  consequence. Never return a flat list of transitive callers by depth.
- **Stay compact and complete.** Be more complete than text search in fewer
  tokens. State whether the answer is complete ("all 41 shown") and what was
  left out and why. Do not hide entries behind "+N" folds or silent page
  limits.
- **Point to the next question.** When there is a natural follow-up (another
  subject, a group to expand, a blind spot), name it in a form the agent can
  ask directly.

Agents should use the graph well because its answers are good, not because of
long instructions. When a tool needs a paragraph of guidance before agents use
it correctly, change the answer shape instead.

## Planning is refined in rounds

Neither a person nor an agent can list every function and line a change needs
in one pass, and the planner must never expect it to. Planning works the way a
developer thinks:

1. **Start from the intent, at any size.** The change can be one function,
   moving a feature between services, splitting a service, replacing a
   datastore or changing the language. The first version of a plan can be one
   step at the level the change is thought about.
2. **See the impact.** The graph shows what the plan reaches, coarse first
   (services, contracts, modules), and each round shows only what is new.
3. **Expand the plan.** Add the preparations the impact calls for (serve the
   new contract before removing the old one, copy the data first), the work
   for consumers in other services, and detail down to functions only where
   it is needed. A touched area that needs no work gets an explicit "not
   affected" decision with a reason.
4. **Repeat until the wider impact is covered.** New steps reach further, so
   each round shows the next ring. The planner decides when the plan is
   sufficient, but whatever the plan reaches without a decision stays listed,
   so stopping with open areas is a visible choice, never a silent drop.

The plan and every decision in it are kept in the graph, linked to the real
code nodes, so each round's impact is computed deterministically from the plan
itself rather than from a document the agent rewrites. Changes to a plan are
handled like code commits: one small recorded change at a time, append-only
history with diff and revert, pinned to a code snapshot, drafted on a branch
and merged by a person.

This is built as `editPlan` and `checkPlan` (`src/deepthought/planning/loop.py`).
Planner and plan-tool work must follow this shape. Do not add tools or
instructions that require the whole plan to be settled in one answer.

## Evaluating DeepThought

Evaluations and benchmarks of DeepThought must test the scenarios it is built
for. A benchmark that plain text search already solves cannot show whether the
graph adds value, so it is not a useful measurement.

### Test the scenarios where the graph is expected to win

Benchmark tasks must come from these areas:

- **Cross-service and cross-repository impact.** Changes whose consequences
  travel through a contract rather than through shared names: gRPC and
  Protocol Buffers, HTTP routes and OpenAPI specifications, message queues and
  event topics, shared database tables and columns, and deployment or runtime
  configuration.
- **System-level planning and impact analysis.** Large refactors and
  migrations, such as moving a feature between services, splitting or merging
  services, replacing a datastore or changing a contract that many consumers
  depend on.
- **Legacy and microservice systems.** Codebases where the structure is spread
  across many services, languages, generated code or configuration, and where
  the directory layout no longer reflects the real dependencies.

### Do not use single-repository symbol-change tasks

Do not build benchmarks from single-repository "find what this symbol change
breaks" tasks. The affected places in those tasks usually carry the changed
name, or the name of a sibling, so plain text search finds nearly all of them.
Such tasks measure search, not the graph.

### Screen every candidate task against plain search first

Before a task is used, run a plain-search baseline (the same agent with only
ordinary file, search and shell tools) on it. Keep the task only if that
baseline falls well short of the expected answer, for example finding fewer
than about 60% of the affected places. Discard tasks the baseline already
solves, and record the screening result with the task.

### Keep benchmark material private

Benchmark tasks, answer keys, agent transcripts and scores stay out of this
public repository. The public evaluation harness and its documentation
([evaluation](docs/evaluation.md), [evaluation validation](docs/evaluation-validation.md))
describe how evaluations run, not the private task sets or their results.
