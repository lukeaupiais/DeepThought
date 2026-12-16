"""pyhumps' functions that convert a name between snake, camel, pascal and
kebab case, which serializers are told to call on field names (a pydantic
model's ``alias_generator=camelize``)."""

from deepthought.analysis.tools.service_contracts.contributions import NameConverters

CONVERTERS = NameConverters(
    "humps",
    tuple(
        f"humps.main.{name}"
        for name in (
            "camelize",
            "pascalize",
            "kebabize",
            "decamelize",
            "depascalize",
            "dekebabize",
        )
    ),
)
