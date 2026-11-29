# AGENTS.md

Guidance for coding agents and contributors working in this repository.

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
