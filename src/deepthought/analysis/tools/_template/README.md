# <Tool>

One paragraph: what the tool adds to the graph, and from which source of
truth (a parser, an indexer, a compiler, a manifest).

## Stages

| Stage | Module | Does |
| --- | --- | --- |
| extract | `extract/` | Reads facts from source through the plugins' readers |
| resolve | `resolve/` | Links facts by declared evidence rules |
| emit | `emit/` | Builds graph nodes and relationships |

## Contribution points

| Point | Interface | Contributed by |
| --- | --- | --- |
| `_template.readers` | `read(sources) -> [Fact]` | framework and language plugins |

## Known limits

- What the tool does not read, and why.
