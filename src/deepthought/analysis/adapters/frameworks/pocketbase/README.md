# PocketBase

Reads what a PocketBase application declares and sends across HTTP: the
routes it registers on its Go router, the bodies its handlers bind and
write, and the requests its frontend sends through the JavaScript SDK.
The router and event are known by the types the Go type checker gives,
and SDK calls by the symbol the SCIP index resolves, so names the code
gives them do not matter.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | Routes: `tools/router` `Router`/`RouterGroup` verbs, `Any`, `Route`, `Group` prefixes. Handler bodies: router `Event.BindBody` (request) and `Event.JSON` (reply), also promoted to `core.RequestEvent`. Requests: SDK `Client#send(path, options)`. |

`plugin.py` registers each reader with its tool.

## Sources

- [Go routing](https://pocketbase.io/docs/go-routing/)
- [JS SDK `send`](https://github.com/pocketbase/js-sdk#send)

## Known limits

- The library is published under `github.com/pocketbase/pocketbase` and
  `ganigeorgiev.com/pocketbase/pocketbase`; both are read.
- The SDK's record methods (`pb.collection(name).getList()`) reach
  PocketBase's built-in collection API, not the application's own routes,
  and are not read as requests.
