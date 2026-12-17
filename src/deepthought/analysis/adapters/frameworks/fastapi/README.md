# FastAPI

Reads what a FastAPI application's routes take and return, from the
library's documented endpoint API.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | The request body and reply types of each route: body parameters (not path, query, header or dependency parameters) and the `response_model` or return annotation |
| `dependencies.py` | tree-sitter | The dependencies an endpoint injects with `Depends` |

`plugin.py` registers the payload reader with the service-contracts tool.

## Sources

- [Request body](https://fastapi.tiangolo.com/tutorial/body/)
- [Response model](https://fastapi.tiangolo.com/tutorial/response-model/)
- [Dependencies](https://fastapi.tiangolo.com/tutorial/dependencies/)
