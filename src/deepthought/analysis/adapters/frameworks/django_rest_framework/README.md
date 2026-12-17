# Django REST framework

Reads what a Django REST framework API's views take and return, from the
library's documented view, serializer and router behaviour.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | The serializer a view's standard actions read the request into and reply with (`serializer_class`), and the `results` page of a paginated list |
| `wire.py` | service-contracts | The fields a serializer writes and reads: declared fields, nested serializers and the `Meta.model` fields `Meta.fields` names, without write-only fields in replies or read-only ones in requests |
| `routers.py` | service-contracts (through the Django plugin) | The routes a router generates for each registered ViewSet, and the HTTP methods of class-based views |

`plugin.py` registers the payload reader and the serializer fields with the service-contracts tool.

## Sources

- [Serializers](https://www.django-rest-framework.org/api-guide/serializers/)
- [Generic views](https://www.django-rest-framework.org/api-guide/generic-views/)
- [ViewSets](https://www.django-rest-framework.org/api-guide/viewsets/)
- [Pagination](https://www.django-rest-framework.org/api-guide/pagination/)
- [Routers](https://www.django-rest-framework.org/api-guide/routers/)
