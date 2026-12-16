# GraphQL Code Generator

Registers graphql-codegen as a code generator with the refactor tool, so
that a changed GraphQL schema or document regenerates the typed code the
project's configuration produces from it.

| Part | Feeds | What it is |
| --- | --- | --- |
| `refactor.py` | refactor | Reads codegen.yml/.yaml/.json: schema and documents, top level and per output |

## Sources

- [codegen configuration reference](https://the-guild.dev/graphql/codegen/docs/config-reference/codegen-config)

## Known limits

- Configurations written as code (`codegen.ts`, `codegen.js`) are not read:
  reading them means running them.
- Schemas fetched from a URL are not contract files of the repository.
- It runs the project's installed `graphql-codegen`; without installed
  dependencies there is nothing to run.
