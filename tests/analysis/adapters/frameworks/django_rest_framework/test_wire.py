"""The fields a Django REST framework serializer declares and takes
from its ``Meta``."""

import unittest

from deepthought.analysis.adapters.frameworks.django_rest_framework.wire import (
    declare,
)
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

SOURCE = b"""from django.db import models
from rest_framework import serializers


class Mapping(models.Model):
    name = models.CharField(max_length=10)
    expression = models.TextField()


class SamlMapping(Mapping):
    saml_name = models.CharField(max_length=10)
    friendly_name = models.CharField(max_length=10)


class MappingSerializer(serializers.ModelSerializer):
    class Meta:
        model = Mapping
        fields = ["name", "expression"]


class SamlMappingSerializer(MappingSerializer):
    class Meta:
        model = SamlMapping
        fields = MappingSerializer.Meta.fields + [
            "saml_name",
            "friendly_name",
        ]
        read_only_fields = ("friendly_name",) + ()


class Unknown(MappingSerializer):
    class Meta:
        model = SamlMapping
        fields = MappingSerializer.Meta.fields + names()
"""


class MetaFieldsTests(unittest.TestCase):
    def setUp(self):
        self.tree = make_parser("python", "").parse(SOURCE)
        self.lines = SOURCE.decode().splitlines()

    def line(self, text):
        return next(
            i for i, text_ in enumerate(self.lines, 1) if text_.startswith(text)
        )

    def resolve(self, node):
        """Each class of the source named like ``node``."""
        name = node.text.decode()
        return [
            (None, self.tree, SOURCE, i, self.resolve)
            for i, text in enumerate(self.lines, 1)
            if text.startswith(f"class {name}(")
        ]

    def names(self, cls, sending):
        found = declare(
            self.tree, SOURCE, self.line(f"class {cls}("), sending, self.resolve
        )
        return [name for name, _, _, _ in found]

    def test_fields_joined_with_another_serializers_fields(self):
        self.assertEqual(
            self.names("SamlMappingSerializer", True),
            ["name", "expression", "saml_name", "friendly_name"],
        )
        self.assertEqual(
            self.names("SamlMappingSerializer", False),
            ["name", "expression", "saml_name"],
        )

    def test_a_part_that_is_no_list_leaves_the_fields_unread(self):
        self.assertEqual(self.names("Unknown", True), [])


if __name__ == "__main__":
    unittest.main()
