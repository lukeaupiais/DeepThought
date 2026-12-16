# oapi-codegen

Reads the Go HTTP clients oapi-codegen generates from an OpenAPI spec of
the repository.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | `//go:generate` directives that run oapi-codegen with `client` among the kinds it generates, their flags and config file, and the spec: one request per operation, at the `New<Operation>Request` builder the generated file declares |

`plugin.py` registers the generator with the service-contracts tool. Its
operations replace the raw `net/http` requests in the generated files,
whose URLs are only known at run time.

## Sources

- [Generating API clients](https://github.com/oapi-codegen/oapi-codegen#generating-api-clients)
- [Usage](https://github.com/oapi-codegen/oapi-codegen#usage)

## Known limits

- Another generator or a fork, a name normalizer other than the default,
  a spec or output that is not a repository file, and an operation in a
  `$ref` path item are reported as unread.
- A bare `oapi-codegen` command counts only when its go.mod requires the
  generator's module.
