# Faust

Reads the Kafka topics Faust stream processors (`faust` and its
maintained fork `faust-streaming`) consume and send to, through the SCIP
index.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | `app.topic(...)`, `@app.agent(channel)` agents and their `sink`s, tables and their changelog topics, and the sends of topics, apps and agents |

`plugin.py` registers the reader with the service-contracts tool. The
reader first reads every file's apps, topics and agents, then each file's
agents and sends.

## Sources

- [Agents](https://faust-streaming.github.io/faust/userguide/agents.html)
- [Tables](https://faust-streaming.github.io/faust/userguide/tables.html)

## Known limits

- `app.channel()` is an in-memory channel, not a Kafka topic: an agent on
  one has no destination.
- A topic name must fold to a literal.
