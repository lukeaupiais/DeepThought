# pydantic

pydantic models serialize a field under its alias when one is given, and
web frameworks built on it (FastAPI, Litestar) write replies by alias. A
client reads the reply by those names, so the names a model's fields
travel under come from pydantic's own rules, not from the attribute names.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `wire.py` | service-contracts | The name each field of a carried model travels under; pydantic's alias generators as name converters |

`plugin.py` registers the reader with its tool.

## What is read

- `Field(alias=..., serialization_alias=..., validation_alias=...)` with a
  literal string, as a field's default or inside `Annotated[...]`, where
  `Field` is imported from `pydantic` (or `pydantic.fields`) or from
  `sqlmodel`, whose `Field` passes them to pydantic. A model writes a
  field under `serialization_alias`, else `alias`; it reads it under
  `validation_alias`, else `alias`.
- An alias generator set on the model (`model_config = ConfigDict(...)`,
  a `model_config` dict, a `Config` class or a class keyword), or on a
  base model: any name converter a plugin contributes to the
  service-contracts tool (`NAME_CONVERTERS`), run from the installed
  library, under whatever module of its package the code imports it from,
  and `AliasGenerator` combining them for writing and reading. This plugin
  contributes pydantic's own `pydantic.alias_generators` functions
  (`to_camel`, `to_pascal`, `to_snake`).

## Sources

- [Aliases](https://docs.pydantic.dev/latest/concepts/alias/)
- [Alias generators](https://docs.pydantic.dev/latest/api/config/#pydantic.alias_generators)

## Known limits

- A generator that is no contributed name converter (a lambda, a
  function of the project) gives unknown names: those fields are left
  out rather than linked by attribute name.
