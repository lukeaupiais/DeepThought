"""Which prisma-schema-wasm build reads a project's schema
(prisma_schema.published_build)."""

import unittest
from unittest import mock

from deepthought.analysis.adapters.frameworks.prisma import schema as prisma_schema

PUBLISHED = ["4.17.0-18.a", "4.17.0-26.b", "5.0.0-1.c", "5.10.0-34.d"]


def _view(npm, spec, *fields, environ):
    if fields == ("versions",):
        return PUBLISHED
    version = spec.rpartition("@")[2]
    if version in PUBLISHED:
        return version
    raise RuntimeError(f"npm view {spec} failed: notarget")


class PublishedBuildTests(unittest.TestCase):
    def test_the_pinned_build_when_published(self):
        with mock.patch.object(prisma_schema, "npm_view", _view):
            self.assertEqual(
                prisma_schema.published_build("npm", "5.10.0-34.d", {}), "5.10.0-34.d"
            )

    def test_the_oldest_build_of_the_major_before_one_was_published(self):
        # Prisma 4.16 and earlier pin engines no wasm build was published for.
        with mock.patch.object(prisma_schema, "npm_view", _view):
            self.assertEqual(
                prisma_schema.published_build("npm", "4.16.1-1.x", {}), "4.17.0-18.a"
            )
            with self.assertRaises(RuntimeError):
                prisma_schema.published_build("npm", "3.15.2-1.y", {})


if __name__ == "__main__":
    unittest.main()
