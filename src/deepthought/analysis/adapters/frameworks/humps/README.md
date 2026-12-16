# pyhumps

pyhumps converts names between snake, camel, pascal and kebab case. Models
are often told to run one of its functions on every field name (a pydantic
model's `alias_generator=camelize`), so the names those fields travel
under are the names the function gives.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `converters.py` | service-contracts | `camelize`, `pascalize`, `kebabize`, `decamelize`, `depascalize`, `dekebabize` as name converters |

`plugin.py` registers them with the tool. The functions run from the
installed pyhumps (a pinned dependency), under whichever module of the
package the code imports them from (`humps` or `humps.main`).

## Sources

- [pyhumps](https://github.com/nficano/humps)

## Known limits

- The functions are run on field names only; their dictionary forms
  (converting the keys of a payload at run time) are not followed.
