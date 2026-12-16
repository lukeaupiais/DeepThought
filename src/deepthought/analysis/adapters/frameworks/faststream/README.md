# FastStream

Reads the message destinations of FastStream services, on every broker
FastStream supports (Kafka, Confluent, RabbitMQ, NATS, Redis), through the
SCIP index.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | Subscribers and publishers of brokers, routers and the FastAPI integration, publisher objects and direct sends, under router prefixes |

`plugin.py` registers the reader with the service-contracts tool. The
reader first reads every file's schema objects, router prefixes and
publisher objects, then each file's subscribers, publishers and sends.

## Sources

- [Subscription](https://faststream.ag2.ai/latest/getting-started/subscription/)
- [Publishing](https://faststream.ag2.ai/latest/getting-started/publishing/)

## Known limits

- A destination must fold to a literal.
